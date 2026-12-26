"""Bots for whole job portals: each reads or searches one place that lists many companies' jobs.

A portal is asked about in parts, such as one search at a time, so that each part is saved as soon
as it is read. Only portals whose rules allow programs to read them are here.
"""

from __future__ import annotations

import gzip
import html
import json
import re
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import unquote, urlencode, urlsplit

from .boards import Board, detail_address, find_boards, smartrecruiters_jobs
from .core import (
    USER_AGENT,
    FetchError,
    Job,
    fetch,
    fetch_bytes,
    fetch_if_changed,
    fetch_json,
    name_key,
    read_json,
    words,
)
from .places import in_us
from .scope import Scope

DAY = 86_400
_FRESH_DAYS = 3  # the open data's rows collected longer ago are left out: it may have stopped reading a system
NEVER = 10_000  # days


@dataclass(frozen=True)
class Lead:
    """A company job board to read."""

    board: Board
    company: str = ""
    interest: int = 0  # recent fitting jobs that some list has shown for it
    seen: float = 0  # when a list last covered all its jobs
    tag: str = ""  # stands for the board as it was when last read
    since: float = 0  # older jobs on it were read before, or are too old

    @property
    def origin(self) -> str:
        return " ".join(("bot", self.board.system, self.board.host, self.board.slug))


@dataclass
class Found:
    """What reading one job list led to."""

    jobs: list[Job] | None  # None if the list is the same as last time
    complete: bool = True  # False if it could not be read in full, so it is tried again
    full: bool = False  # whether it names every open job, so that one missing from it has closed
    tag: str = ""  # stands for this state of the list
    leads: list[Lead] = field(default_factory=list)  # company boards it revealed
    note: str = ""  # what went wrong


@dataclass(frozen=True)
class Ask:
    """What a portal is asked for."""

    scope: Scope
    since: float  # jobs posted before this moment are too old, or were read last time
    tag: str = ""  # of the list as it was last time
    direct: frozenset[str] = frozenset()  # boards that are read directly
    # Boards that job links do not name (see BY_COMPANY), by system and the key of their company's name.
    named: Mapping[tuple[str, str], Board] = field(default_factory=dict)

    @property
    def since_day(self) -> str:
        return date.fromtimestamp(self.since).isoformat()


def _moment(seconds: object) -> str:
    return datetime.fromtimestamp(int(seconds), UTC).isoformat()


def _stamp(moment: str) -> float:
    """Seconds for a moment such as 2026-12-19T15:22:21Z."""
    when = datetime.fromisoformat(moment)
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp()


def _salary(low: object, high: object, period: object) -> str:
    """Pay from a feed's own fields, worded so that it is read like pay in a posting."""
    unit = {"hourly": "per hour", "monthly": "per month"}.get(str(period), "per year")
    return f"<p>Salary: ${low} - ${high} {unit}</p>" if low and high and period in ("annual", "yearly", "hourly", "monthly") else ""


# The National Labor Exchange: jobs from employers' own sites and every state's job bank.

_EXCHANGE = "https://usnlx.com/api/v1/solr/search?"
_LONGEST = 290  # it refuses long searches
_ABOUT_IT = 'AND (cybersecurity OR "information security" OR ITGC OR "general controls")'


def exchange_searches(scope: Scope) -> list[str]:
    """The scope's titles as searches for the exchange, which knows AND, OR and NOT but ignores the word IT."""
    single, vague, groups = [], [], defaultdict(list)
    phrases = [words(title) for title in scope.titles]
    alone = {p[0] for p in phrases if len(p) == 1}
    common = Counter(w for p in phrases for w in p)
    for phrase in phrases:
        rest = [w for w in phrase if w != "it"]
        if len(phrase) == 1:
            single.append(rest[0])
        elif len(rest) == 1:
            vague.append(rest[0])  # "IT audit" can only be asked for as "audit"
        elif not alone & set(rest):
            key = max(rest, key=lambda w: common[w])
            others = [w for w in rest if w != key]
            groups[key].append(others[0] if len(others) == 1 else f"({' AND '.join(others)})")
    vague = [w for w in dict.fromkeys(vague) if w not in alone and w != "security"]  # "security X" covers that one
    clauses = list(dict.fromkeys(single))
    for key, others in groups.items():
        for part in _fill(dict.fromkeys(others), _LONGEST - len(key) - 20):
            clauses.append(f"({key} AND ({part}))" if " OR " in part else f"({key} AND {part})")
    skip = next(iter(_fill([w for w in scope.exclude if len(words(w)) == 1], 150)), "")
    without = f" NOT title:({skip})" if skip else ""
    searches = [f"title:({part}){without}" for part in _fill(clauses, _LONGEST)]
    return searches + [f"title:({part}) {_ABOUT_IT}{without}" for part in _fill(vague, _LONGEST)] + nearby_searches(scope)


def nearby_searches(scope: Scope) -> list[str]:
    """Searches for the titles of the fields next to the scope's, so that jobs a little outside it are collected too.
    Titles with the word IT are left out: without it, "IT support" would bring every kind of support job."""
    phrases = [words(title) for title in scope.nearby_titles]
    quoted = [" ".join(p) if len(p) == 1 else f'"{" ".join(p)}"' for p in phrases if p and "it" not in p]
    return [f"title:({part})" for part in _fill(dict.fromkeys(quoted), _LONGEST)]


def _fill(items: Iterable[str], longest: int) -> list[str]:
    """The items joined by OR, in as few texts of that length as it takes."""
    texts: list[str] = []
    for item in items:
        if texts and len(texts[-1]) + len(item) + 4 <= longest:
            texts[-1] += f" OR {item}"
        else:
            texts.append(item)
    return texts


def _markdown(text: str) -> str:
    """The exchange's Markdown as plain lines."""
    text = re.sub(r"\*\*|__|^#{1,6}\s+|^\s*\* \* \*\s*$", "", text, flags=re.M)
    return re.sub(r"^\s*[*+•-]\s+", "", text, flags=re.M)


def _exchange_job(j: dict) -> Job:
    place = j.get("location_exact") or "United States"
    city = re.sub(r"[^a-z0-9]+", "-", place.lower()).strip("-")
    try:
        other = json.loads(j.get("other") or "{}")
    except ValueError:
        other = {}
    link = str(other.get("application_link") or "") if isinstance(other, dict) else ""
    return Job(
        j["title_exact"], j["company_exact"], place if in_us(place) else f"{place}, United States",
        link if link.startswith("http") else f"https://nlx.jobsyn.org/{j['guid']}1",
        f"https://usnlx.com/{city}/{j['title_slug']}/{j['guid']}/job/", "nlx", j["date_new"],
        text=_markdown(j.get("description") or ""),
    )


def nlx(search: str, ask: Ask) -> Found:
    """New jobs for one search, newest first, so that only those since last time are read."""
    jobs: dict[str, Job] = {}
    page = 1
    while True:
        try:
            data = fetch_json(_EXCHANGE + urlencode({"q": search, "page": page, "sort": "date"}))
        except FetchError as error:
            return Found(list(jobs.values()), complete=False, note=str(error))  # keep what was read so far
        for j in data["jobs"]:
            jobs[j["guid"]] = _exchange_job(j)
        if not data["pagination"]["has_more_pages"] or _stamp(data["jobs"][-1]["date_new"]) < ask.since:
            return Found(list(jobs.values()))
        page += 1
        time.sleep(1)  # it turned away a reader twice as fast


def nlx_open(links: list[str]) -> set[str]:
    """Those of the exchange's links whose jobs it still lists. One request answers for 15."""
    still = set()
    by_id = {link.split("/")[-3]: link for link in links}
    ids = list(by_id)
    for start in range(0, len(ids), 15):
        data = fetch_json(_EXCHANGE + urlencode({"q": f"guid:({' OR '.join(ids[start : start + 15])})", "page": 1}))
        still |= {by_id[j["guid"]] for j in data["jobs"] if j["guid"] in by_id}
        time.sleep(1)
    return still


# Portals that can be searched for words.


def himalayas(search: str, ask: Ask) -> Found:
    """Remote jobs from Himalayas' public search, for entry and mid levels."""
    jobs: dict[str, Job] = {}
    for level in ("Entry-level", "Mid-level"):
        for page in range(1, 11):
            query = urlencode({"q": search, "country": "US", "seniority": level, "sort": "recent", "page": page})
            data = fetch_json(f"https://himalayas.app/jobs/api/search?{query}")
            rows = data["jobs"]
            for j in rows:
                if int(j.get("expiryDate") or time.time() + 1) < time.time():
                    continue
                countries = j.get("locationRestrictions") or []
                where = "Remote, " + ("United States" if "United States" in countries else ", ".join(countries) or "Worldwide")
                pay = _salary(j.get("minSalary"), j.get("maxSalary"), j.get("salaryPeriod")) if j.get("currency") == "USD" else ""
                jobs[j["guid"]] = Job(j["title"], j["companyName"], where, j["applicationLink"], j["guid"],
                                      "himalayas", _moment(j["pubDate"]), text=(j.get("description") or "") + pay)
            time.sleep(1)
            # The order is only roughly by date, so stop once most of a page is too old.
            if page * 20 >= data["totalCount"] or sum(int(j["pubDate"]) < ask.since for j in rows) * 2 > len(rows):
                break
    return Found(list(jobs.values()))


def jobicy(search: str, ask: Ask) -> Found:
    """Remote jobs from Jobicy's public feed."""
    jobs = []
    for j in fetch_json("https://jobicy.com/api/jobs?" + urlencode({"count": 100, "geo": "usa", "tag": search})).get("jobs") or []:
        pay = _salary(j.get("salaryMin"), j.get("salaryMax"), j.get("salaryPeriod")) if j.get("salaryCurrency") == "USD" else ""
        jobs.append(Job(j["jobTitle"], j["companyName"], f"Remote, {j['jobGeo']}", j["url"], j["url"],
                        "jobicy", str(j["pubDate"]), text=(j.get("jobDescription") or "") + pay))
    time.sleep(1)
    return Found(jobs)


def smartrecruiters(search: str, ask: Ask) -> Found:
    """The newest U.S. jobs of every company on SmartRecruiters."""
    return Found(smartrecruiters_jobs(keyword=" ".join(f"+{w}" for w in words(search)) + ' +"United States"'))


def workable(search: str, ask: Ask) -> Found:
    """U.S. jobs of every company on Workable."""
    jobs, token = [], ""
    days = int((time.time() - ask.since) / DAY) + 1
    while True:
        query = {"query": search, "location": "United States", "day_range": days} | ({"pageToken": token} if token else {})
        data = fetch_json("https://jobs.workable.com/api/v1/jobs?" + urlencode(query))
        for j in data["jobs"]:
            places = ["Remote" if p == "TELECOMMUTE" else p for p in j.get("locations") or []]
            text = "<br>".join(j.get(part) or "" for part in ("description", "requirementsSection", "benefitsSection"))
            jobs.append(Job(j["title"], j["company"]["title"], "; ".join(places), j["url"], j["url"], "workable", j["created"], text=text))
        token = data.get("nextPageToken")
        if not token or not data["jobs"]:
            return Found(jobs)
        time.sleep(1)


def amazon(search: str, ask: Ask) -> Found:
    """Amazon's U.S. jobs."""
    jobs: list[Job] = []
    while True:
        query = {"base_query": search, "country": "USA", "sort": "recent", "result_limit": 100, "offset": len(jobs)}
        data = fetch_json("https://www.amazon.jobs/en/search.json?" + urlencode(query))
        days = []
        for j in data["jobs"]:
            days.append(datetime.strptime(j["posted_date"], "%B %d, %Y").date().isoformat())
            link = f"https://www.amazon.jobs{j['job_path']}"
            text = (f"{j.get('description') or ''}<p>Basic qualifications</p>{j.get('basic_qualifications') or ''}"
                    f"<p>Preferred qualifications</p>{j.get('preferred_qualifications') or ''}")
            jobs.append(Job(j["title"], "Amazon", j.get("normalized_location") or j["location"], link, link, "amazon", days[-1], text=text))
        # The order is only roughly by date.
        if len(jobs) >= min(data["hits"], 1000) or not days or max(days) < ask.since_day:
            return Found(jobs)
        time.sleep(0.5)


# Lists that are read whole.


def isaca(_: str, ask: Ask) -> Found:
    """The job board of ISACA, the association of IT auditors and security managers."""
    jobs: list[Job] = []
    for page in range(1, 6):
        feed = fetch("https://jobs.isaca.org/jobs/?" + urlencode({"display": "rss", "resultsPerPage": 200, "page": page}))
        days = []
        for item in re.findall(r"<item>.*?</item>", feed, re.S):
            title, link, posted, text = (
                html.unescape((re.search(rf"<{name}>(.*?)</{name}>", item, re.S) or ["", ""])[1]).strip()
                for name in ("title", "link", "pubDate", "description")
            )
            title, _, company = title.rpartition(" | ")
            place = re.match(r"([^<\n]{2,60}?),\s{2}", text)  # the text starts with the place
            days.append(parsedate_to_datetime(posted))
            jobs.append(Job(title, company, place[1] if place else "", link, link, "isaca", days[-1].isoformat(), text=text))
        if len(days) < 200 or days[-1].timestamp() < ask.since:
            break
        time.sleep(1)
    return Found(jobs)


def jazzhr(_: str, ask: Ask) -> Found:
    """Fitting jobs on JazzHR's list of every customer's postings. It gives no dates, only the links."""
    jobs = {}
    for part in range(5):
        for link in re.findall(r"<loc>(https://[\w.-]+\.applytojob\.com/apply/[^<?]+)", fetch(f"http://app.jazz.co/feeds/google/xml/{part}")):
            title = " ".join(unquote(link.rsplit("/", 1)[-1]).split("-"))
            if ask.scope.wants(title):
                jobs[link] = Job(title, (urlsplit(link).hostname or "").split(".")[0], "", link, link, "jazzhr")
    return Found(list(jobs.values()), full=True)


# Public lists of new-graduate jobs. Their links also reveal company job boards.
NEW_GRAD_LISTS = (
    "https://raw.githubusercontent.com/vanshb03/New-Grad-2027/dev/.github/scripts/listings.json",
    "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json",
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/.github/scripts/listings.json",
    "https://raw.githubusercontent.com/HackedRico/2027-cyber-jobs/HEAD/listings.json",  # only cybersecurity
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_: object) -> None:
        return None


def _resolve(url: str) -> str:
    """Where a short link leads, without opening the page it leads to."""
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        opener.open(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=15).close()
    except urllib.error.HTTPError as error:
        target = error.headers.get("Location") or ""
        return target if target.startswith(("https://", "http://")) else url
    except (OSError, ValueError):
        pass
    return url


def _clean(url: str) -> str:
    """The link without the tags that say which list it came from."""
    parts = urlsplit(url)
    kept = [x for x in parts.query.split("&") if x and not x.lower().startswith(("utm_", "ref=", "src=", "source="))]
    return parts._replace(query="&".join(kept), fragment="").geturl()


def newgrad(address: str, ask: Ask) -> Found:
    """Open jobs on a new-graduate list, and the company boards that it has ever linked to."""
    text, tag = fetch_if_changed(address, ask.tag)
    if text is None:
        return Found(None, full=True, tag=tag)
    jobs: dict[str, Job] = {}
    leads: dict[str, Lead] = {}
    for row in read_json(text, address):
        if "role" in row:  # the cybersecurity list names things differently
            is_open, title, company = not row.get("closed"), row["role"], row["company"]
            posted, where = row["date_added"], row["location"]
        else:
            is_open, title, company = row.get("active") and row.get("is_visible", True), row["title"], row["company_name"]
            posted, where = _moment(row["date_posted"]), "; ".join(row.get("locations") or [])
        url, company = row.get("url") or "", company.strip()
        if is_open and urlsplit(url).hostname == "go.vansh.nyc" and ask.scope.wants(title):
            url = _resolve(url)
        recent = is_open and posted[:10] >= ask.since_day and ask.scope.wants(title)
        for board in find_boards(url):
            lead = Lead(board, company)
            leads[lead.origin] = Lead(board, company, leads.get(lead.origin, lead).interest + bool(recent))
        if not is_open or not url:
            continue
        url = _clean(url)
        jobs.setdefault(url, Job(title, company, where, url, url, "newgrad", posted, detail_url=detail_address(url)))
    return Found(list(jobs.values()), full=True, tag=tag, leads=list(leads.values()))


# Every open job on 23,000 company sites, collected daily by an open project:
# https://github.com/Riley-Dorrington/job-board-aggregator
_OPEN_DATA = "https://riley-dorrington.github.io/job-board-data/data/chunks/"
_SLUGGED = ("greenhouse", "lever", "ashby")  # the open data names these companies by their board's address
# Job links on these do not name the board, so the open data's rows are matched to known boards by company.
# The bots learn the boards from the pages of postings at these addresses (see gather.board_of_posting); the pages
# of Workable's own job search name no board.
BY_COMPANY = {"workable": "https://apply.workable.com/", "paylocity": "https://recruiting.paylocity.com/"}
# These tell more when asked themselves: dates, descriptions or which jobs have closed. On boards that are read
# directly, the open data's copies of their jobs are left out, so that two lists do not keep taking the jobs in turn.
_READ_DIRECTLY = (*_SLUGGED, *BY_COMPANY, "bamboohr")


# The list takes iCIMS titles from the links, which have no capital letters.
_CAPITALS = re.compile(
    r"\b(?:ai|avp|aws|ciso|cmmc|dfir|dlp|dod|edr|gcp|grc|hipaa|iam|ii|iii|iso|isse|isso|it|iv|nist|noc|ot|pci|pki|qa|rmf|sap|sci|"
    r"siem|sme|soc|sox|sql|ts|vp|xdr)\b", re.I)


def _open_board(row: dict, named: Mapping[tuple[str, str], Board]) -> Board | None:
    """The company board that a row comes from, where its link or its company's name tells."""
    system = row["ats"].lower()
    if system in _SLUGGED:
        return Board(system, row["company"])
    if system in BY_COMPANY:
        return named.get((system, name_key(row["company"])))
    return next(iter(find_boards(row["url"])), None) if system in ("workday", "bamboohr") else None


def opendata(_: str, ask: Ask) -> Found:
    """Recent U.S. jobs on company sites, and the company boards worth reading directly."""
    text, tag = fetch_if_changed(f"{_OPEN_DATA}jobs_manifest.json", ask.tag)
    if text is None:
        return Found(None, tag=tag)
    oldest = ask.since_day
    jobs, fitting, covered = [], Counter(), {}
    for name in read_json(text, _OPEN_DATA)["chunks"]:
        for row in json.loads(gzip.decompress(fetch_bytes(_OPEN_DATA + name))):
            system, title, place = row["ats"].lower(), row["title"], row["location"] or ""
            if system == "join":  # used in Europe; the few jobs that seem to be elsewhere are not
                continue
            if place == "Not specified":
                place = ""
            if system == "icims":
                title = _CAPITALS.sub(lambda m: m[0].upper(), title)
            # The site's own date can be that of the last edit, but a job is at least as old as its first sighting.
            day = min(x[:10] for x in (row.get("updated_at"), row["first_seen"]) if x)
            here = in_us(place) is not False
            board = _open_board(row, ask.named) if here else None
            if board:
                covered[board] = max(covered.get(board, ""), row["scraped_at"])
            # Workday gives no date for jobs over 30 days old.
            if not here or day < oldest or (system == "workday" and not row.get("updated_at")):
                continue
            # In December 2026 it stopped reading iCIMS for good; such a job may long be gone.
            if _stamp(row["scraped_at"]) < time.time() - _FRESH_DAYS * DAY:
                continue
            if board and ask.scope.wants(title):
                fitting[board] += 1
            detail = {"workday": detail_address, "bamboohr": lambda u: f"{u}/detail"}.get(system, lambda u: "")(row["url"])
            job = Job(html.unescape(title), row["company"], place, row["url"], row["url"], system, day,
                      detail_url=detail, seen=_stamp(row["scraped_at"]))
            jobs.append((board, job))
    leads = {board: Lead(board, "", fitting[board], _stamp(seen)) for board, seen in covered.items()}
    # Boards with a fitting job are read directly instead, which tells more.
    direct = {b for b, lead in leads.items() if b.system in _READ_DIRECTLY and (fitting[b] or lead.origin in ask.direct)}
    return Found([job for board, job in jobs if board not in direct], tag=tag, leads=list(leads.values()))


# More company boards, found by another open project: https://github.com/ElliotGbaum/upstreamit
_BOARD_LISTS = "https://raw.githubusercontent.com/ElliotGbaum/upstreamit/HEAD/data/slugs/{}-live.txt"


def boardlists(_: str, ask: Ask) -> Found:
    """Boards that the open data lacks. Few of them have U.S. security jobs, so they are read less often."""
    leads = [
        Lead(Board(system, slug))
        for system in _SLUGGED
        for slug in fetch(_BOARD_LISTS.format(system)).split()
        if re.fullmatch(r"[\w.%-]+", slug)
    ]
    return Found([], leads=leads)


@dataclass(frozen=True)
class Portal:
    """How a portal is read."""

    read: Callable[[str, Ask], Found]
    parts: Callable[[Scope], Iterable[str]]  # what to ask for, one after the other
    hours: float = 6  # how long until it is worth asking again
    full_days: float = 2  # how often to read back to the age limit, where links do not show which jobs have closed


def portal_searches(scope: Scope) -> list[str]:
    """What to type into the search of a portal or a careers site."""
    return scope.portal_searches or scope.titles


PORTALS = {
    "opendata": Portal(opendata, lambda p: [""], hours=1),
    "boardlists": Portal(boardlists, lambda p: [""], hours=160),
    "newgrad": Portal(newgrad, lambda p: NEW_GRAD_LISTS, hours=3),
    "nlx": Portal(nlx, exchange_searches, hours=1, full_days=NEVER),
    "smartrecruiters": Portal(smartrecruiters, portal_searches),
    "workable": Portal(workable, portal_searches, full_days=NEVER),
    "isaca": Portal(isaca, lambda p: [""]),
    "amazon": Portal(amazon, portal_searches),
    "jazzhr": Portal(jazzhr, lambda p: [""], hours=10),
    "himalayas": Portal(himalayas, portal_searches),
    "jobicy": Portal(jobicy, portal_searches),
}
LISTS = ("opendata", "boardlists", "newgrad")  # these come first, since they say which boards to read


def oldest_moment(days: int) -> float:
    """The start of the first day that is recent enough."""
    return datetime.combine(date.today() - timedelta(days=days or 30), datetime.min.time()).timestamp()


def read_portal(name: str, part: str, ask: Ask) -> Found:
    """One part of a portal, or what went wrong."""
    try:
        return PORTALS[name].read(part, ask)
    except FetchError as error:
        return Found([], complete=False, note=str(error))
    except Exception as error:  # noqa: BLE001 - a site that has changed must not stop the others
        return Found([], complete=False, note=f"unexpected answer ({error!r})")
