"""Read the public job feeds of common hiring systems."""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime
from urllib.parse import quote, unquote, urlencode

from .core import (
    FetchError,
    Job,
    allowed,
    fetch_if_changed,
    fetch_json,
    location_matches,
    posted_date,
    read_json,
)
from .places import in_us

WORKDAY_PAGE = 20
WORKDAY_PAUSE = 2.5  # seconds between requests; Workday blocks faster readers
_MANY = re.compile(r"\d+ Locations")
WORKDAY_MAX = 2000  # Workday itself stops counting here
BROAD_MAX = 40  # results to read for each of a profile's broad searches
_ORACLE_PAGE = 200  # the most that Oracle gives at once

WORKDAY_COOL = 30  # seconds of quiet after a Workday site turns the bots away, before the next request
BROAD_REFUSAL = 10  # Workday sites turning the bots away back to back, with no normal answer between: Workday itself is

_workday_turn = threading.Lock()
_workday_blocked = threading.Event()
_workday_refused: set[str] = set()  # Workday sites that turned the bots away during this run
_workday_streak = 0  # refusals since the last normal answer from Workday


def rest_workday() -> None:
    """Ask Workday for nothing more during this run."""
    _workday_blocked.set()


def workday_blocked() -> bool:
    return _workday_blocked.is_set()


def _ask_workday(url: str, body: dict | None = None) -> dict:
    """One request at a time for all Workday sites, which share one limit. A site that turns the bots away is left
    alone for the rest of the run (one company may guard its site more than others do); when BROAD_REFUSAL sites do
    back to back, with no normal answer between, Workday itself is refusing, and the run asks it nothing more. After
    each refusal it waits a while."""
    global _workday_streak  # noqa: PLW0603 - shared by all Workday requests of the run, like the lock
    host = url.split("/")[2]
    with _workday_turn:
        if _workday_blocked.is_set():
            raise FetchError(f"{host} not read: Workday is blocking bots, try later", 429)
        if host in _workday_refused:
            raise FetchError(f"{host} not read: it turned the bots away earlier in this run", 429)
        time.sleep(WORKDAY_PAUSE)
        try:
            answer = fetch_json(url, body)
        except FetchError as error:
            if "blocking bots" in str(error):
                _workday_refused.add(host)
                _workday_streak += 1
                if _workday_streak >= BROAD_REFUSAL:
                    _workday_blocked.set()
                time.sleep(WORKDAY_COOL)
            raise
        _workday_streak = 0
        return answer


@dataclass(frozen=True)
class Board:
    system: str
    slug: str
    host: str = ""  # Workday and Oracle only


_PATTERNS = [
    ("greenhouse", r"boards-api\.greenhouse\.io/v1/boards/([\w-]+)"),
    ("greenhouse", r"greenhouse\.io/embed/job_(?:board|app)(?:/js)?\?(?:[^\"'\s]*?&)?for=([\w-]+)"),
    ("greenhouse", r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?!embed\b|v1\b)([\w-]+)"),
    ("lever", r"jobs\.lever\.co/([\w.-]+)"),
    ("lever", r"api\.lever\.co/v0/postings/([\w.-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/(?!api\b|_next\b)([\w.%-]+)"),
    ("ashby", r"api\.ashbyhq\.com/posting-api/job-board/([\w.%-]+)"),
    ("smartrecruiters", r"(?:jobs|careers)\.smartrecruiters\.com/(?!oneclick-ui\b)([\w-]+)"),
    ("workable", r"apply\.workable\.com/(?!api\b|j/|assets\b)([\w-]+)"),
    ("bamboohr", r"(?<![\w-])(?!www\.)([\w-]+)\.bamboohr\.com/(?:careers|jobs)\b"),
    # Paylocity's job links do not say whose board a job is on, but each posting's page links to the board.
    ("paylocity", r"(?i)recruiting\.paylocity\.com/recruiting/jobs/all/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"),
]
_WORKDAY = re.compile(
    r"([\w-]+\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?(?!wday\b)([\w-]+)"
)
_ORACLE = re.compile(r"([\w.-]+\.oraclecloud\.com)/hcmUI/CandidateExperience/(?:[\w-]+/)?sites?/([\w-]+)")


def find_boards(text: str) -> list[Board]:
    """Every hiring-system board linked from a URL or a page's HTML, without repeats."""
    text = text.replace("\\/", "/").replace("&amp;", "&")
    found = {
        Board(system, unquote(slug)): None
        for system, pattern in _PATTERNS
        for slug in re.findall(pattern, text)
    }
    found |= {Board("workday", site, host): None for host, site in _WORKDAY.findall(text)}
    found |= {Board("oracle", site, host): None for host, site in _ORACLE.findall(text)}
    return list(found)


def detail_address(url: str) -> str:
    """Where the details of a Workday or Oracle posting can be read, or an empty string for other links."""
    if m := re.match(rf"https://{_WORKDAY.pattern}(/(?:job|details)/[^?#]+)", url):
        path = re.sub(r"^/details/", "/job/", m[3]).removesuffix("/apply")
        return f"https://{m[1]}/wday/cxs/{m[1].split('.')[0]}/{m[2]}{path}"
    if m := re.match(rf"https://{_ORACLE.pattern}/(?:requisitions/)?(?:job|preview)/(\d+)", url):
        return _oracle_address(m[1], "Details", "all", f'ById;Id="{m[3]}",siteNumber={m[2]}')
    return ""


def guess_boards(name: str) -> list[Board]:
    """Boards a company of this name might have."""
    joined = re.sub(r"[^a-z0-9]", "", name.lower())
    dashed = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    slugs = [s for s in dict.fromkeys([joined, dashed]) if s]
    return [Board(s, g) for g in slugs for s in ("greenhouse", "lever", "ashby", "workable")]


def _day(value: object) -> str:
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value / 1000, UTC).isoformat()
    return str(value or "")


def _place(*parts: object) -> str:
    return ", ".join(dict.fromkeys(str(p) for p in parts if p))


def _greenhouse(board: Board, data: dict) -> list[Job]:
    slug = quote(board.slug)
    return [
        Job(
            j["title"],
            j.get("company_name") or board.slug,
            (j.get("location") or {}).get("name") or "",
            f"https://boards.greenhouse.io/embed/job_app?for={slug}&token={j['id']}",
            j["absolute_url"],
            "greenhouse",
            _day(j.get("first_published") or j.get("updated_at")),
            detail_url=f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{j['id']}",
        )
        for j in data["jobs"]
    ]


def _lever_text(j: dict) -> str:
    lists = [f"{x.get('text')}<br>{x.get('content')}" for x in j.get("lists") or []]
    return "<br>".join([j.get("description") or "", *lists, j.get("additional") or ""])


def _lever(board: Board, data: list) -> list[Job]:
    jobs = []
    for j in data:
        c = j.get("categories") or {}
        remote = "Remote" if j.get("workplaceType") == "remote" else ""
        place = _place(*(c.get("allLocations") or [c.get("location")]), remote)
        jobs.append(
            Job(j["text"], board.slug, place, j["applyUrl"], j["hostedUrl"], "lever",
                _day(j.get("createdAt")), text=_lever_text(j))
        )
    return jobs


def _ashby(board: Board, data: dict) -> list[Job]:
    jobs = []
    for j in data["jobs"]:
        if j.get("isListed") is False:
            continue
        others = [s.get("location") for s in j.get("secondaryLocations") or []]
        place = _place(j.get("location"), *others, "Remote" if j.get("isRemote") else "")
        jobs.append(
            Job(j["title"], board.slug, place, j["applyUrl"], j["jobUrl"], "ashby",
                _day(j.get("publishedAt")), text=j.get("descriptionHtml") or "")
        )
    return jobs


def _workable(board: Board, data: dict) -> list[Job]:
    return [
        Job(
            j["title"],
            data.get("name") or board.slug,
            _place(j.get("city"), j.get("state"), j.get("country"),
                   "Remote" if j.get("telecommuting") else ""),
            j["application_url"],
            j["url"],
            "workable",
            _day(j.get("published_on")),
            text=j.get("description") or "",
        )
        for j in data["jobs"]
    ]


def _bamboohr(board: Board, data: dict) -> list[Job]:
    """BambooHR's list gives no dates: a posting's details do (see _description)."""
    jobs = []
    for j in data["result"]:
        told, where = j.get("location") or {}, j.get("atsLocation") or {}
        url = f"https://{board.slug}.bamboohr.com/careers/{j['id']}"
        place = _place(where.get("city") or told.get("city"), where.get("state") or where.get("province") or told.get("state"),
                       where.get("country"), "Remote" if j.get("isRemote") else "")
        jobs.append(Job(j["jobOpeningName"].strip(), board.slug, place, url, url, "bamboohr", detail_url=f"{url}/detail"))
    return jobs


def _paylocity(board: Board, data: dict) -> list[Job]:
    jobs = []
    for j in data["Jobs"]:
        if j.get("IsInternal"):
            continue  # for the company's own staff
        where = j.get("JobLocation") or {}
        country = "United States" if where.get("Country") in ("USA", "US") else where.get("Country")
        place = _place(where.get("City") or j.get("LocationName"), where.get("State"), country, "Remote" if j.get("IsRemote") else "")
        url = f"https://recruiting.paylocity.com/recruiting/Jobs/Details/{j['JobId']}"  # as the open data has it
        jobs.append(Job(j["JobTitle"], data.get("ModuleTitle") or board.slug, place, url, url, "paylocity", j.get("PublishedDate") or ""))
    return jobs


_PAGE_DATA = re.compile(r"window\.pageData\s*=\s*(\{.*?\});\s*</script>", re.S)


def _page_data(text: str, url: str) -> dict:
    """What a page hands its own script, where a site puts its job list there instead of offering it as JSON."""
    if found := _PAGE_DATA.search(text):
        return read_json(found[1], url)
    raise FetchError(f"{url.split('/')[2]}: no job list in the page")


def smartrecruiters_jobs(**wanted: object) -> list[Job]:
    """The newest jobs, at most 100, that match a search across every company on SmartRecruiters."""
    data = fetch_json("https://jobs.smartrecruiters.com/sr-jobs/search?" + urlencode({"limit": 100, **wanted}))
    jobs = []
    for j in data["content"]:
        at, company = j.get("location") or {}, j["company"]
        country = "United States" if at.get("country") == "us" else (at.get("country") or "").upper()
        place = _place(at.get("city"), at.get("region"), country, "Remote" if at.get("remote") else "")
        url = f"https://jobs.smartrecruiters.com/{quote(company['identifier'])}/{j['id']}"
        jobs.append(
            Job(j["name"], company.get("name") or company["identifier"], place, j.get("applyUrl") or url, url, "smartrecruiters",
                _day(j.get("releasedDate")), detail_url=url)
        )
    return jobs


def _oracle_address(host: str, what: str, parts: str, finder: str) -> str:
    """Where Oracle's own career pages get their jobs from."""
    return (f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisition{what}?onlyData=true"
            f"&expand={parts}&finder={quote(finder, safe=';,=')}")


def oracle_jobs(board: Board, since: float) -> list[Job]:
    """A company's jobs on Oracle's hiring system, newest first, so that only those since last time are read.

    Most of its customers work in many countries, so jobs that are surely elsewhere are left out.
    """
    jobs: list[Job] = []
    start, oldest = 0, date.fromtimestamp(since).isoformat()
    while True:
        finder = f"findReqs;siteNumber={board.slug},limit={_ORACLE_PAGE},offset={start},sortBy=POSTING_DATES_DESC"
        address = _oracle_address(board.host, "s", "requisitionList.secondaryLocations", finder)
        if not allowed(address):
            return []  # its owner does not want bots
        try:
            rows = fetch_json(address)["items"][0]["requisitionList"]
            for j in rows:
                url = f"https://{board.host}/hcmUI/CandidateExperience/en/sites/{board.slug}/job/{j['Id']}"
                others = [x.get("Name") for x in j.get("secondaryLocations") or []]
                place = _place(j.get("PrimaryLocation"), *others, "Remote" if j.get("WorkplaceType") == "Remote" else "")
                if in_us(place) is not False:
                    jobs.append(Job(j["Title"], board.host.split(".")[0], place, url, url, "oracle", j.get("PostedDate") or "",
                                    detail_url=detail_address(url)))
        except (KeyError, IndexError, TypeError, AttributeError) as error:
            raise FetchError(f"{board.host}: unexpected answer ({error!r})") from None
        if len(rows) < _ORACLE_PAGE or (rows[-1].get("PostedDate") or oldest) < oldest:
            return jobs
        start += len(rows)
        time.sleep(0.5)


def _place_filters(facets: list[dict], places: list[str]) -> list[dict] | None:
    """Workday filters for the wanted places, one search each; None if it offers none."""
    offered, wanted = False, {}

    def walk(nodes: list[dict], in_places: bool) -> None:
        nonlocal offered
        for node in nodes:
            name = node.get("facetParameter") or ""
            inside = in_places or bool(re.search("location|country", name, re.I))
            values = node.get("values") or []
            walk([v for v in values if v.get("facetParameter")], inside)
            choices = [v for v in values if v.get("id")]
            if not inside or not choices:
                continue
            offered = True
            ids = [v["id"] for v in choices if location_matches(v.get("descriptor") or "", places)]
            if ids:
                wanted[name] = ids

    walk(facets, False)
    # A country filter covers every place in it, so it needs no second search.
    countries = {name: ids for name, ids in wanted.items() if "country" in name.lower()}
    return [{name: ids} for name, ids in (countries or wanted).items()] if offered else None


def _workday(
    board: Board, queries: list[str], places: list[str], notes: list[str], broad: list[str]
) -> list[Job]:
    tenant = board.host.split(".")[0]
    limit = BROAD_MAX if broad else WORKDAY_MAX
    jobs: dict[str, Job] = {}

    def ask(query: str, facets: dict, offset: int) -> dict:
        return _ask_workday(
            f"https://{board.host}/wday/cxs/{tenant}/{board.slug}/jobs",
            {"appliedFacets": facets, "limit": WORKDAY_PAGE, "offset": offset, "searchText": query},
        )

    def keep(rows: list[dict], filtered: bool) -> None:
        for j in rows:
            path, place = j.get("externalPath"), j.get("locationsText") or ""
            if not path or not j.get("title"):
                continue
            if filtered and _MANY.fullmatch(place):
                place += f", including {' or '.join(places)}"
            url = f"https://{board.host}/{board.slug}{path}"
            posted = (j.get("postedOn") or "").removeprefix("Posted ")
            jobs.setdefault(
                path,
                Job(j["title"], tenant, place, f"{url}/apply", url, "workday", posted,
                    detail_url=f"https://{board.host}/wday/cxs/{tenant}/{board.slug}{path}"),
            )

    def read(query: str, facets: dict, page: dict) -> None:
        total, offset = page["total"], 0  # only the first page reports the total
        while True:
            keep(page["jobPostings"], bool(facets))
            offset += WORKDAY_PAGE
            if not page["jobPostings"] or offset >= min(total, limit):
                break
            page = ask(query, facets, offset)
        if total >= WORKDAY_MAX and not broad:
            notes.append(
                f"{tenant}: Workday shows only {WORKDAY_MAX} results for '{query or 'all'}', "
                "so a narrower title may find more"
            )

    try:
        filters: list[dict] | None = None
        for query in broad or queries or [""]:
            if not filters:
                first = ask(query, {}, 0)
                filters = _place_filters(first.get("facets") or [], places) if places else None
            if filters is None:
                read(query, {}, first)
            else:
                for facets in filters:
                    read(query, facets, ask(query, facets, 0))
    except FetchError as error:
        if not jobs:
            raise
        notes.append(f"{tenant}: stopped early, some jobs are missing ({error})")
    return list(jobs.values())


# Systems that give a company's whole list in one answer: where, and how to read it.
_PAGES = {
    "greenhouse": ("https://boards-api.greenhouse.io/v1/boards/{}/jobs", _greenhouse),
    "lever": ("https://api.lever.co/v0/postings/{}?mode=json", _lever),
    "ashby": ("https://api.ashbyhq.com/posting-api/job-board/{}", _ashby),
    "workable": ("https://apply.workable.com/api/v1/widget/accounts/{}?details=true", _workable),
    "bamboohr": ("https://{}.bamboohr.com/careers/list", _bamboohr),
    "paylocity": ("https://recruiting.paylocity.com/recruiting/jobs/All/{}", _paylocity),
}


def read_if_changed(board: Board, tag: str) -> tuple[list[Job] | None, str]:
    """The jobs on such a board and the tag of its page. The jobs are None if the page still has the given tag."""
    address, parse = _PAGES[board.system]
    url = address.format(quote(board.slug))
    text, tag = fetch_if_changed(url, tag)
    if text is None:
        return None, tag
    try:
        return parse(board, _page_data(text, url) if board.system == "paylocity" else read_json(text, url)), tag
    except (KeyError, TypeError, AttributeError) as error:
        raise FetchError(f"{board.system}/{board.slug}: unexpected answer ({error!r})") from None


def read_board(
    board: Board, queries: list[str], places: list[str], notes: list[str], broad: list[str] | None = None
) -> list[Job]:
    """The board's open jobs, whatever their title. Workday is asked only for the searches and places given."""
    if board.system in _PAGES:
        return read_if_changed(board, "")[0] or []
    try:
        if board.system == "workday":
            return _workday(board, queries, places, notes, broad or [])
        # Only the newest 100 jobs come back, so a large company is asked for those in the United States.
        return smartrecruiters_jobs(company=board.slug, keyword='"United States"')
    except (KeyError, TypeError, AttributeError) as error:
        raise FetchError(f"{board.system}/{board.slug}: unexpected answer ({error!r})") from None


def describe(job: Job) -> str:
    """The posting's description as HTML. Also fills in what the job's source left out."""
    workday, oracle = "myworkdayjobs.com/" in job.detail_url, "oraclecloud.com/" in job.detail_url
    if oracle and not allowed(job.detail_url):
        raise FetchError(f"{job.detail_url.split('/')[2]} does not allow bots", 403)
    data = (_ask_workday if workday else fetch_json)(job.detail_url)
    try:
        if oracle:
            return _oracle_description(job, data)
        return _description(job, data, workday)
    except (KeyError, TypeError, AttributeError) as error:
        raise FetchError(f"{job.source}: unexpected answer ({error!r})") from None


def _oracle_description(job: Job, data: dict) -> str:
    if not data["items"]:
        raise FetchError(f"{job.detail_url.split('/')[2]} does not have that job any more", 404)
    told = data["items"][0]
    job.posted = told.get("ExternalPostedStartDate") or job.posted
    job.location = job.location or told.get("PrimaryLocation") or ""
    return (f"{told.get('ExternalDescriptionStr') or ''}<p>{told.get('ExternalResponsibilitiesStr') or ''}</p>"
            f"<p>Qualifications:</p>{told.get('ExternalQualificationsStr') or ''}")


def _description(job: Job, data: dict, workday: bool) -> str:
    if workday:
        info = data.get("jobPostingInfo") or {}
        country = (info.get("country") or {}).get("descriptor")
        if _MANY.match(job.location) or not job.location:
            job.location = _place(info.get("location"), *(info.get("additionalLocations") or []), country)
        job.posted = _older(job.posted, info.get("postedOn"))
        return info.get("jobDescription") or ""
    if job.source == "smartrecruiters":
        # Jobs saved by an earlier version have the address of SmartRecruiters' other feed, which says jobAd.
        sections = (data.get("content") or data.get("jobAd") or {}).get("sections") or {}
        return "<br>".join(f"{s.get('title')}<br>{s.get('text') or ''}" for s in sections.values() if isinstance(s, dict))
    if job.source == "bamboohr":
        opening = data["result"]["jobOpening"]
        job.posted = _older(job.posted, opening.get("datePosted"))
        return f"{opening.get('description') or ''}<br>Pay: {opening.get('compensation') or ''}"
    if in_us(job.location) is None:
        # "Hybrid" says nothing, but the offices attached to the posting do.
        offices = [o.get("location") or o.get("name") for o in data.get("offices") or []]
        job.location = _place(job.location, *offices)
    return data.get("content") or ""


def _older(known: str, told: object) -> str:
    """The earlier of two days, since a site may show the day of the last change instead."""
    return min(filter(None, (known, posted_date(str(told or ""), date.today()))), default="")
