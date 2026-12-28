"""One run of the bots: work out which job lists are due, read them all at once, and save what each one gives."""

from __future__ import annotations

import math
import random
import re
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from functools import cached_property, partial
from urllib.parse import urlsplit

from . import search
from .boards import Board, describe, find_boards, guess_boards, read_if_changed, rest_workday, workday_blocked
from .bots import PLACES, UPKEEP, WHOLE, Crew, Part, read_lead
from .core import FetchError, Job, name_key
from .links import GUID, employer_link, on_own_board, same_title
from .pages import is_open, read_page, read_posting, sap_jobs
from .portals import (
    BY_COMPANY,
    DAY,
    LISTS,
    PORTALS,
    Ask,
    Found,
    Lead,
    nearby_searches,
    nlx_open,
    oldest_moment,
    portal_searches,
    read_portal,
)
from .scope import Scope
from .screen import plain
from .store import AGAIN, DAILY, HOUR, PER_LIST, Saved, Store

GOOGLE = "google:"
_OVERLAP = 3 * HOUR  # jobs can show up on a portal a little after their time of posting
_WORKDAY_SECONDS = 10 * 60  # spent on the other Workday sites when Workday shares a run with other bots
_WORKDAY_EVERY = 5 * HOUR  # between such sessions
# How long to leave Workday alone after it refused several sites in a run. Short: the next run is on a new machine,
# and the rounds are 4 hours apart, so it is mostly for a run started by hand soon after.
_WORKDAY_REST = 3 * HOUR
# Every known board on these is read in turn, whatever its jobs: the bots collect the whole job market. A run reads
# as many as its time allows, the most promising first, and those it has no time for wait for the next run.
_READ_ALL = ("greenhouse", "lever", "ashby", "workable", "smartrecruiters", "bamboohr", "paylocity", "oracle")
# Past this share of the space the database may take (its plan's limit), the searches for jobs outside the field
# stop, so that there is always room for the jobs in it.
FULL = 0.8
_CHECKS = 600  # links opened in one run; the longest unchecked come first
# Postings that earlier runs could not read, asked for by the upkeep in one round (its parts share them): no more than
# a round gets through, since every row asked for is sent by the database (Neon's free plan sends 5 GB a month).
_UNREAD_ROUND = 6000
_FOLLOWS = 800  # job-board links followed to the employer in one run; the newest jobs first
_FOLLOWED = ("nlx",)  # job boards whose links lead on to the employer's own page; see links.py
_HIDDEN = ("himalayas", "jobicy")  # job boards that hide the employer's link; their jobs are looked for on the employer's board
_REFUSED = re.compile(r"blocking bots|turned the bots away|fewer requests")  # a site's way of saying: not so fast
_MAYBE_CLOSED = ("google jobs", "newgrad", "careers page")  # lists that keep closed jobs


def origins(line: str) -> list[str]:
    """What the database calls the job lists that one line of the companies file names."""
    return [Lead(b).origin for b in find_boards(line)] or [line]


def read_site(line: str, searches: list[str], place: str, since: float) -> Found:
    """Jobs for a company name, or on a careers page that uses no hiring system in its address."""
    if "://" not in line and "." not in line:
        leads = boards_of(line)
        return Found([], leads=leads, note="" if leads else f"{line}: no open jobs found under that name, try its careers page URL")
    url = line if "://" in line else f"https://{line}"
    try:
        if urlsplit(url).path.rstrip("/").endswith("/search") and (found := sap_jobs(url, searches, place, since)) is not None:
            return Found(found)
        boards, jobs = read_page(url)
    except FetchError as error:
        return Found([], complete=False, note=str(error))
    nothing = "" if boards or jobs else f"{urlsplit(url).netloc}: no jobs found in the page (it may need a browser to load)"
    return Found(jobs, leads=[Lead(b, interest=1) for b in boards], note=nothing)


def boards_of(name: str) -> list[Lead]:
    """The job boards with open jobs that a company of this name has."""
    found = []
    for board in guess_boards(name):
        try:
            if read_if_changed(board, "")[0]:
                found.append(Lead(board, name, interest=1))
        except FetchError:
            continue
    return found


def board_of_posting(job: Job) -> list[Lead]:
    """The board that a posting's page links to, for a system whose job links do not say whose board they are on."""
    try:
        boards = read_page(job.job_url, follow=False)[0]
    except FetchError:
        return []  # most likely the job has closed; another of the company's jobs is tried next run
    # The list that showed the job covered the board then, so it need not be read before that list goes quiet.
    return [Lead(b, job.company, seen=job.seen or 0) for b in boards if b.system == job.source]


def read_description(job: Job) -> FetchError | None:
    """Fill in the job's description, or say what went wrong."""
    try:
        job.text = plain(describe(job) if job.detail_url else read_posting(job))
    except FetchError as error:
        return error
    return None


def still_open(job: Job) -> bool | None:
    """Whether a posting is still up; None if its site does not tell."""
    if not job.detail_url:
        return is_open(job.apply_url)
    try:
        return True if describe(replace(job)) else None
    except FetchError as error:
        return False if error.status in (404, 410) else None


class Run:
    """What is wanted, who is working on it, and what is still to be done."""

    def __init__(self, scope: Scope, lines: list[str], store: Store, team: set[str], key: str, part: Part = WHOLE) -> None:
        self.scope, self.lines, self.store, self.team, self.key = scope, lines, store, team, key
        self.part = part  # of the boards, when several runs share them
        self._mark = f" {part}" if part.of > 1 else ""  # in the names of what each part remembers for itself
        # For the run log: by place (a hiring system, portal, "postings", ...), how many of each thing happened.
        self.tally: defaultdict[str, Counter[str]] = defaultdict(Counter)
        self.crew = Crew()
        self.oldest = oldest_moment(scope.skip_days)
        self.nearby = set(nearby_searches(scope))  # the exchange's searches for jobs outside the field
        self._lists = 0  # still being read
        self._opened: set[str] = set()
        self._noted: set[str] = set()
        self._listed: list[Lead] = []  # boards named in the companies file
        self._sites: list[tuple[Lead, list[str]]] = []  # Workday sites, each with what to search for
        self._deadline = 0.0
        # Kept in the database, since a hosted run may start on a fresh disk.
        self._refused = float(store.note("workday_refused" + self._mark, 0))  # each part rests only for itself
        if time.time() - self._refused < _WORKDAY_REST:
            rest_workday()

    @cached_property
    def direct(self) -> frozenset[str]:
        """The company boards read directly: only the portals' lists need to know them (Ask), so only they ask."""
        return self.store.boards_read()

    @cached_property
    def named(self) -> dict:
        """The known boards of the systems whose boards are found by company name (Ask), for the portals' lists."""
        return self.store.boards_by_company(BY_COMPANY)

    def _share(self, most: int) -> int:
        """This part's share of so many: the parts together do as much as the whole bot would."""
        return math.ceil(most / self.part.of)

    def start(self) -> None:
        """Set the team to work on whatever is due. Results may add more work."""
        if UPKEEP in self.team:
            self._read_new()  # what an earlier run could not read
        self._companies()
        if "google" in self.team and self.key and self.store.searches_since(0) < self.scope.google_per_day:
            self.crew.add("google", self._google, search.searches_left, self.key)
        crowded = self._no_room()
        for name in PORTALS:
            if name in self.team:
                for part in PORTALS[name].parts(self.scope):
                    # A portal split in parts (plan.py) shares its searches between them, as a system its boards.
                    if part not in crowded and self.part.holds(f"{name} {part}"):
                        self._portal(name, part)
        if not self._lists:
            self._boards()

    def _no_room(self) -> set[str]:
        """The searches for jobs outside the field, if the database is nearly full: those in it come first."""
        if not self.nearby or "nlx" not in self.team:
            return set()
        size, limit = self.store.size(), self.store.limit()
        if not limit or size < FULL * limit:
            return set()
        self.crew.notes.append(f"{PLACES['nlx']}: the database is nearly full ({size // 2**20} of {limit // 2**20} MB), "
                               "so jobs outside the field are not searched for")
        return self.nearby

    def finish(self) -> None:
        self.crew.stop()
        if workday_blocked() and time.time() - self._refused >= _WORKDAY_REST:
            self.store.keep_note("workday_refused" + self._mark, time.time())

    def _due(self, origin: str, seconds: float = DAILY) -> bool:
        return time.time() - self.store.last_read(origin).at > seconds

    def _count(self, place: str, found: Found, saved: bool) -> None:
        """Count one list read, for the run log: how it went and what its save did."""
        t = self.tally[place]
        t["read"] += 1
        if not found.complete:
            t["failed"] += 1
            if _REFUSED.search(found.note):
                t["refused"] += 1
        elif found.jobs is None:
            t["unchanged"] += 1
        s = self.store.last_save if saved else Saved()
        t["listed"] += s.listed
        t["new"] += s.new
        t["new_fits"] += s.new_fits
        t["closed"] += s.closed

    def _note(self, name: str, problem: str) -> None:
        """Report a site's first problem; the others are mostly the same."""
        if problem and name not in self._noted:
            self._noted.add(name)
            self.crew.notes.append(f"{PLACES.get(name, name)}: {problem}")

    # Portals.

    def _portal(self, name: str, part: str) -> None:
        portal, origin, now = PORTALS[name], f"bot {name} {part}".strip(), time.time()
        last = self.store.last_read(origin)
        if now - last.at < portal.hours * HOUR:
            return
        back = now - last.back_at > portal.full_days * DAY
        since = self.oldest if back else max(self.oldest, last.at - _OVERLAP)
        self._lists += name in LISTS
        self.crew.add(name, partial(self._portal_read, name, origin, back), read_portal, name, part,
                      Ask(self.scope, since, last.tag, self.direct, self.named))

    def _portal_read(self, name: str, origin: str, back: bool, found: Found) -> None:
        self._note(name, found.note)
        self._save(origin, found, back)
        self._count(name, found, True)
        if name in LISTS:
            self._lists -= 1
            if not self._lists:
                self._boards()

    def _save(self, origin: str, found: Found, back: bool = True) -> int:
        self.store.add_leads(found.leads)
        new = self.store.save(origin, found, back)
        self._read_new(origin)
        return new

    # Company boards.

    def _companies(self) -> None:
        """Each line of the companies file names a board, a careers page or just a company."""
        for line in self.lines:
            boards = find_boards(line)
            self._listed += [Lead(b, interest=1) for b in boards]
            if not boards and "companies" in self.team and self._due(line):
                since = max(self.oldest, self.store.last_read(line).at - _OVERLAP)
                self.crew.add("companies", partial(self._site_read, line), read_site, line, portal_searches(self.scope),
                              " ".join(self.scope.locations[:1]), since)
        self.store.add_leads(self._listed)

    def _wanted(self, lead: Lead) -> bool:
        return lead.board.system in self.team or ("companies" in self.team and lead in self._listed)

    def _site_read(self, line: str, found: Found) -> None:
        if found.note:
            self.crew.notes.append(found.note)
        self._save(line, found)
        self._count("companies", found, True)

    def _board(self, lead: Lead, searches: list[str] | None = None, then: Callable | None = None) -> None:
        system = lead.board.system
        lead = replace(lead, since=max(self.oldest, lead.since - _OVERLAP))
        self.crew.add(system, then or partial(self._board_read, lead), read_lead, lead, self.scope.locations, searches)

    def _board_read(self, lead: Lead, found: Found) -> None:
        self._note(lead.board.system, found.note)
        if saved := bool(found.complete or found.jobs):
            self._save(lead.origin, found)
        self._count(lead.board.system, found, saved)

    def _boards(self) -> None:
        """Read the company boards, now that the lists have shown which are worth it."""
        listed = {x.origin: x for x in self._listed}
        for system in _READ_ALL:
            # Only the boards this run reads are asked for: a system's own bot (or this part of it) reads them all;
            # the companies bot only those its file names.
            if system in self.team:
                due = self.store.leads(system, self.part)
            elif "companies" in self.team and (named := [o for o, x in listed.items() if x.board.system == system]):
                due = self.store.leads(system, origins=named)
            else:
                continue
            self.tally[system]["due"] += len(due)
            for lead in due:
                self._board(lead)
        for system in BY_COMPANY:
            if system in self.team and self.part.number == 1:  # once a round, not by every part
                self._find_boards(system)
        if workday_blocked():
            return
        mine = [x for x in listed.values()
                if x.board.system == "workday" and self.part.holds(x.origin) and self._wanted(x) and self._due(x.origin, AGAIN)]
        random.shuffle(mine)  # so that after a refusal the same ones are not always left
        self._sites = [(x, self.scope.workday_searches or self.scope.titles) for x in mine]
        alone = self.team <= {"workday"}  # the Workday bot in a run of its own (each bot is its own job)
        if "workday" in self.team and (alone or self._due("bot workday" + self._mark, _WORKDAY_EVERY)):
            # The other Workday sites, those with jobs in the field and the most promising first (store.leads). On its
            # own, the bot works through them for all of its run, at Workday's slow pace; sharing a run, for a while.
            quick = self.scope.workday_quick or self.scope.titles
            self._sites += [(x, quick) for x in self.store.leads("workday", self.part) if x.origin not in listed]
            self._deadline = self.crew.deadline if alone else time.monotonic() + _WORKDAY_SECONDS
            self.store.save("bot workday" + self._mark, Found([]))
        self.tally["workday"]["due"] += len(self._sites)
        self._next_site()

    def _find_boards(self, system: str) -> None:
        """Open a posting of each company whose board on this system is not known yet: its page links to the board.
        As many as the run's time allows; the others are looked for next run."""
        known = self.store.boards_by_company([system])
        for job in self.store.one_job_each(system, BY_COMPANY[system]):
            if (system, name_key(job.company)) not in known:
                self.crew.add(system, self.store.add_leads, board_of_posting, job)

    def _next_site(self) -> None:
        """One Workday site after the other. Postings found meanwhile are read in between."""
        if self._sites and (self._sites[0][0] in self._listed or time.monotonic() < self._deadline):
            lead, searches = self._sites.pop(0)
            lead = replace(lead, since=max(self.oldest, lead.since - _OVERLAP))
            self.crew.add("workday", partial(self._site_done, lead), _read_on, lead, self.scope.locations, searches)

    def _site_done(self, lead: Lead, found: Found) -> None:
        self._board_read(lead, found)
        if not workday_blocked():
            self._next_site()

    # Google.

    def _google(self, left: int) -> None:
        """A few paid searches a day, taking turns through the titles. Stays inside the SerpApi plan."""
        place = " ".join(self.scope.locations[:1])
        for title in self.store.next_searches(self.scope.google_titles or self.scope.titles)[:left]:
            # This records it before it is made, so that no search can go uncounted.
            number = self.store.take_search(title, self.scope.google_per_day, search.PER_MONTH)
            if number is None:
                break
            query = " ".join(filter(None, (title, place, self.scope.google_when)))
            self.crew.add("google", partial(self._google_read, number), search.google_jobs, self.key, query)

    def _google_read(self, number: int, result: tuple[list[Job], dict[Board, str]]) -> None:
        jobs, boards = result
        found = Found(jobs, leads=[Lead(b, name, interest=1) for b, name in boards.items()])
        self.store.search_found(number, self._save(GOOGLE, found))
        self._count("google", found, True)
        # LinkedIn may be the only link Google has, while the company has a board of its own.
        known = self.store.companies()
        for name in {j.company for j in jobs if j.source.startswith("linkedin") and name_key(j.company) not in known}:
            self.crew.add("companies", self._found_boards, boards_of, name)

    def _found_boards(self, leads: list[Lead]) -> None:
        self.store.add_leads(leads)
        for lead in leads:
            self._board(lead)

    # Single postings.

    def _read_new(self, origin: str = "") -> None:
        """Open the postings that have a fitting title, place and date, to see what they ask for. Those of one list
        just saved, or (the upkeep's) this part's share of all that earlier runs could not read."""
        unread = self.store.unread(origin, PER_LIST) if origin else self.store.unread("", self._share(_UNREAD_ROUND), self.part)
        for job in unread:
            # A careers page or BambooHR's list may not say when a job was posted, while the posting itself does.
            undated = not job.posted and job.source in ("careers page", "bamboohr")
            if job.job_url in self._opened or (age_problem(job, self.scope) and not undated) or not place_fits(job, self.scope):
                continue
            self._opened.add(job.job_url)
            self.crew.add(_site(job), partial(self._posting_read, job), read_description, job, urgent=True)

    def _posting_read(self, job: Job, error: FetchError | None) -> None:
        if error is None:
            self.store.described(job)
            self.tally["postings"]["described"] += 1
        elif error.status in (404, 410):
            self.store.gone(job)
            self.tally["postings"]["gone"] += 1
        elif error.status in (401, 403, 406, 451) and "blocking bots" not in str(error):
            self.store.unreadable(job)
            self.tally["postings"]["unreadable"] += 1
        else:  # the site was busy, and the next run tries again
            self.tally["postings"]["busy"] += 1

    def check(self) -> None:
        """See whether jobs are still open that no list has shown lately, or whose list may be wrong."""
        stale = self.store.to_check(_MAYBE_CLOSED, self._share(_CHECKS), self.part)
        exchange = [j for j in stale if j.source == "nlx"]
        for start in range(0, len(exchange), 15):
            part = exchange[start : start + 15]
            self.crew.add("nlx", partial(self._exchange_told, part), nlx_open, [j.job_url for j in part])
        for job in stale:
            if job.source != "nlx":
                self.crew.add(_site(job), partial(self._checked, job), still_open, job)

    def _checked(self, job: Job, is_open: bool | None) -> None:
        self.store.checked(job, is_open)
        self.tally["checks"]["open" if is_open else "unknown" if is_open is None else "closed"] += 1

    def follow(self) -> None:
        """Find the employer's own page for jobs that a job board only passes along, once for each job."""
        if self.part.number == 1:  # once a round, not by every part
            self.store.follow_twins(_HIDDEN, same_title)
        # Each kind gets its own turn: the exchange's thousands of links must not crowd out the hidden boards' jobs.
        most = self._share(_FOLLOWS)
        for job in self.store.to_follow(_HIDDEN, most, self.part) + self.store.to_follow(_FOLLOWED, most, self.part):
            # Guessed boards are one at a time: Workable turns away quick readers.
            find = partial(employer_of, known=self.store.known_boards(job.company)) if job.source in _HIDDEN else employer_of
            self.crew.add("guesses" if job.source in _HIDDEN else "links", partial(self._followed, job), find, job)

    def _followed(self, job: Job, link: str | None) -> None:
        if link and search._job_site(link):  # it ends on another job site's page, not the employer's application
            self.store.not_direct(job)
        elif link is not None:  # None: a site didn't answer, so the next run tries again
            self.store.followed(job, link)
        self.tally["follows"]["no answer" if link is None else "found" if link else "none"] += 1

    def _exchange_told(self, jobs: list[Job], still: set[str]) -> None:
        for job in jobs:
            self._checked(job, job.job_url in still)


def _read_on(lead: Lead, places: list[str], searches: list[str]) -> Found:
    """A Workday site in the chain of them: whatever goes wrong with this one, the chain goes on to the next."""
    try:
        return read_lead(lead, places, searches)
    except Exception as error:  # noqa: BLE001 - one odd site must not end the run's Workday reading
        return Found([], complete=False, note=f"{lead.board.host}: {error!r}")


def employer_of(job: Job, known=()) -> str | None:
    """The employer's page, from the exchange's id in the job's link if it has one, else from its apply link."""
    if job.source in _HIDDEN:
        return on_own_board(job.company, job.title, known=known)
    return employer_link(job.job_url if GUID.match(job.job_url) else job.apply_url)


def _site(job: Job) -> str:
    """Whose pace applies to reading a posting."""
    link = job.detail_url or job.apply_url
    for system, host in (("workday", "myworkdayjobs.com/"), ("oracle", "oraclecloud.com/")):
        if host in link:
            return system
    return job.source if job.detail_url else ".".join((urlsplit(link).hostname or "").split(".")[-2:])


def place_fits(job: Job, scope: Scope) -> bool:
    """Whether the job is in a wanted place, or does not say where it is."""
    return scope.covers(job.location)


def age_problem(job: Job, scope: Scope) -> str:
    """Why the job's age rules it out, or an empty string."""
    if scope.skip_days and not job.posted:
        return "does not say when it was posted"
    if scope.skip_days and job.posted[:10] < (date.today() - timedelta(days=scope.skip_days)).isoformat():
        return f"posted over {scope.skip_days} days ago, on {job.posted[:10]}"
    return ""
