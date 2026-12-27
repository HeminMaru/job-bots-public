"""The team: what each bot is called, how it reads company boards, and how all of them work at once.

Only portals that let programs read them have a bot. LinkedIn, Indeed, Built In, Wellfound, Y Combinator,
Dice and ZipRecruiter forbid bots, so none of them does.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from queue import Empty, PriorityQueue, SimpleQueue

from .boards import oracle_jobs, read_board, read_if_changed
from .core import FetchError
from .portals import PORTALS, Found, Lead

# Where jobs come from, as the page names it. Names are those of a job's source.
PLACES = {
    "greenhouse": "Greenhouse",
    "lever": "Lever",
    "ashby": "Ashby",
    "workable": "Workable",
    "smartrecruiters": "SmartRecruiters",
    "workday": "Workday",
    "oracle": "Oracle Cloud",
    "icims": "iCIMS",
    "paylocity": "Paylocity",
    "bamboohr": "BambooHR",
    "jazzhr": "JazzHR",
    "nlx": "National Labor Exchange",
    "isaca": "ISACA",
    "amazon": "Amazon",
    "newgrad": "New-grad lists",
    "himalayas": "Himalayas",
    "jobicy": "Jobicy",
    "google": "Google and LinkedIn",
    "companies": "Company sites",
}
FULL_BOARDS = ("greenhouse", "lever", "ashby", "workable", "bamboohr", "paylocity")  # these show a company's whole list at once
BOARD_BOTS = (*FULL_BOARDS, "smartrecruiters", "workday", "oracle")
BOTS = tuple(dict.fromkeys((*BOARD_BOTS, *PORTALS, "google", "companies")))
# Not a job board: deletes jobs past the age limit, opens the descriptions earlier runs could not, checks which jobs
# closed and follows job-board links to the employer. One run at a time does it, whatever the bots beside it.
UPKEEP = "upkeep"
EVERY = (*BOTS, UPKEEP)  # what --bot may name; a run without --bot does all of it
# How many requests at once each site gets, if not two, and how many seconds apart each of them is.

@dataclass(frozen=True)
class Part:
    """One of several GitHub jobs that share a bot's work between them, so that together they get through it sooner:
    a hiring system's boards, or the upkeep's postings. Each board or posting falls to one part, the same one every
    run, by a hash of its address. The database picks a part's rows itself (`where`), so that no job is sent the
    rows of the others."""

    number: int = 1
    of: int = 1

    def holds(self, key: str) -> bool:
        return self.of == 1 or int(hashlib.md5(key.encode()).hexdigest()[:15], 16) % self.of == self.number - 1

    def where(self, column: str) -> tuple[str, list[int]]:
        """`holds` in SQL, on a text column, with the values it needs; TRUE for the whole of a bot."""
        if self.of == 1:
            return "TRUE", []
        return f"('x' || substr(md5({column}), 1, 15))::bit(60)::bigint %% %s = %s", [self.of, self.number - 1]

    def __str__(self) -> str:
        return f"{self.number}/{self.of}" if self.of > 1 else ""


WHOLE = Part()
SPLITTABLE = (*BOARD_BOTS, UPKEEP, *PORTALS)  # bots whose work can be shared by parts: boards, postings, searches

AT_ONCE = {"links": 2, "guesses": 1, "lever": 4, "ashby": 4, "oracle": 4, "workday": 1, "nlx": 1, "workable": 1, "himalayas": 1, "jobicy": 1,
           "bamboohr": 3, "companies": 6}
# Workable turns away quick readers. Every Paylocity board is on one site.
PAUSE = {"greenhouse": 0.25, "oracle": 0.25, "links": 0.5, "guesses": 1.5, "workable": 1, "paylocity": 0.5}


def place_of(source: str) -> str:
    """What the page calls the place a job was found."""
    if source.startswith(("google", "linkedin")):
        return PLACES["google"]
    return PLACES.get(source, PLACES["companies"])


def read_lead(lead: Lead, places: list[str], searches: list[str] | None = None) -> Found:
    """The jobs on a company's board. Large Workday sites are only asked for the searches."""
    notes: list[str] = []
    try:
        if lead.board.system in FULL_BOARDS:
            jobs, tag = read_if_changed(lead.board, lead.tag)
            found = Found(jobs, full=True, tag=tag)
        elif lead.board.system == "oracle":
            found = Found(oracle_jobs(lead.board, lead.since))
        else:
            found = Found(read_board(lead.board, [], places, notes, searches))
            found.complete = not any("stopped early" in n for n in notes)
    except FetchError as error:
        if error.status is not None and 400 <= error.status < 500 and error.status not in (403, 408, 429):
            return Found([], full=True)  # the board is gone, which is an answer
        return Found([], complete=False, note=str(error))
    for job in found.jobs or []:
        if lead.company and job.company in (lead.board.slug, lead.board.host.split(".")[0]):
            job.company = lead.company
    return found


GRACE = 120  # seconds a read already going gets past the deadline before it is left for the next run

class Crew:
    """Does slow work for many sites at once, each at its own pace.

    Results are handed to the thread that calls `run`, since only one thread may use the database.
    """

    def __init__(self) -> None:
        self.notes: list[str] = []
        self._todo: dict[str, PriorityQueue] = {}
        self._done: SimpleQueue[Callable[[], object]] = SimpleQueue()
        self._open = 0
        self._added = 0
        self.deadline = float("inf")  # time.monotonic() after which work not yet begun is dropped (read next run)
        self.dropped = 0
        # For the run log (see cli.run): by site, the seconds spent working, the work left at the deadline, the errors.
        self.busy: Counter[str] = Counter()
        self.left: Counter[str] = Counter()
        self.errors: Counter[str] = Counter()

    def add(self, site: str, then: Callable, work: Callable, *args: object, urgent: bool = False) -> None:
        """Call `work` soon, and then `then` with its result. Urgent work goes before the site's other work."""
        if site not in self._todo:
            self._todo[site] = PriorityQueue()
            for _ in range(AT_ONCE.get(site, 2)):
                threading.Thread(target=self._serve, args=(site, self._todo[site], PAUSE.get(site, 0)), daemon=True).start()
        self._open += 1
        self._added += 1
        self._todo[site].put((not urgent, self._added, then, work, args))

    def _serve(self, site: str, todo: PriorityQueue, pause: float) -> None:
        while True:
            *_, then, work, args = todo.get()
            if work is None:
                return
            if time.monotonic() >= self.deadline:
                self._done.put(partial(self._drop, site))  # out of time: left for the next run
                continue
            began = time.monotonic()
            try:
                result = partial(then, work(*args))
            except Exception as error:  # noqa: BLE001 - one odd answer must not stop everything else
                result = partial(self._failed, site, str(error) if isinstance(error, FetchError) else repr(error))
            self._done.put(partial(self._spent, site, time.monotonic() - began, result))
            time.sleep(pause)

    def run(self, meanwhile: Callable[[], object], seconds: float) -> None:
        """Work until nothing is left, which includes what the results add. Calls `meanwhile` every so often.
        Past the deadline, reads already going get GRACE seconds more; any still going then are left (read next
        run), so one slow or endless site can never hold the whole run past its time."""
        pause = time.monotonic() + seconds
        while self._open > 0:
            now = time.monotonic()
            if now >= self.deadline + GRACE:
                self.dropped += self._open
                self.notes.append(f"{self._open:,} reads still going at the time limit were left for the next run")
                self._open = 0
                return
            if now >= pause:
                meanwhile()
                pause = time.monotonic() + seconds
            try:
                done = self._done.get(timeout=max(0.0, min(pause, self.deadline + GRACE) - time.monotonic()))
            except Empty:
                continue
            self._open -= 1
            done()

    def _drop(self, site: str) -> None:
        self.dropped += 1
        self.left[site] += 1

    def _failed(self, site: str, problem: str) -> None:
        self.errors[site] += 1
        self.notes.append(problem)

    def _spent(self, site: str, seconds: float, then: Callable[[], object]) -> None:
        self.busy[site] += seconds
        then()

    def stop(self) -> None:
        for site, todo in self._todo.items():
            for _ in range(AT_ONCE.get(site, 2)):
                todo.put((False, 0, None, None, None))  # goes before everything else
