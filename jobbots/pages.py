"""Read an ordinary careers page: find its hiring system, or the jobs on the page."""

from __future__ import annotations

import html
import json
import re
import time
from datetime import date, datetime
from html.parser import HTMLParser
from urllib.parse import urlencode, urljoin, urlsplit

from .boards import Board, find_boards
from .core import FetchError, Job, allowed, fetch, fetch_json, posted_date
from .screen import plain

_JOB_PATH = re.compile(
    r"/(?:jobs?|careers?|positions?|openings?|vacanc(?:y|ies)|roles?|opportunities)/(?:.*/)?"
    r"(?=[^/]*(?:\d|-))[^/]{4,}/?$",
    re.I,
)
_GROUP_PATH = re.compile(r"/(?:categor(?:y|ies)|departments?|teams?|locations?|tags?|types?)/", re.I)
_LISTING = re.compile(
    r"\b(?:open (?:roles|positions|jobs)|(?:view|see|browse|all|search|explore)\b.*"
    r"\b(?:jobs|roles|openings|positions|opportunities))\b",
    re.I,
)
_BUTTON = re.compile(r"^(?:apply|learn more|read more|view|see|details|more info)\b", re.I)


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self.data: list[str] = []
        self._href: str | None = None
        self._text: list[str] = []
        self._ld = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "a" and a.get("href"):
            self._href, self._text = a["href"], []
        elif tag == "script" and a.get("type") == "application/ld+json":
            self._ld = True
            self.data.append("")

    def handle_data(self, data: str) -> None:
        if self._ld:
            self.data[-1] += data
        elif self._href is not None and data.strip():
            self._text.append(data.strip())

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._ld = False
        elif tag == "a" and self._href is not None:
            self.links.append((self._href, " | ".join(self._text)))
            self._href = None


def _postings(node: object) -> list[dict]:
    if isinstance(node, list):
        return [p for item in node for p in _postings(item)]
    if not isinstance(node, dict):
        return []
    kind = node.get("@type")
    if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
        return [node]
    return [p for value in node.values() for p in _postings(value)]


def _structured(page: _Page, url: str, company: str) -> list[Job]:
    """The jobs that a page describes for search engines."""
    jobs = []
    for block in page.data:
        try:
            postings = _postings(json.loads(block, strict=False))
        except ValueError:
            continue
        for p in postings:
            org = p.get("hiringOrganization")
            spots = p.get("jobLocation") or []
            places = ["Remote"] if p.get("jobLocationType") == "TELECOMMUTE" else []
            for spot in spots if isinstance(spots, list) else [spots]:
                address = spot.get("address") if isinstance(spot, dict) else None
                if isinstance(address, dict):
                    keys = ("addressLocality", "addressRegion", "addressCountry")
                    places += [address[k] for k in keys if isinstance(address.get(k), str)]
                elif isinstance(address, str):
                    places.append(address)
            link = p.get("url") if isinstance(p.get("url"), str) else ""
            link = urljoin(url, link)
            name = org.get("name") if isinstance(org, dict) else org
            until = str(p.get("validThrough") or "")[:10]
            jobs.append(
                Job(html.unescape(str(p.get("title") or "")), html.unescape(str(name or company)),
                    ", ".join(dict.fromkeys(x for x in places if x)), link, link, "careers page",
                    str(p.get("datePosted") or ""), text=str(p.get("description") or ""),
                    note="closed" if re.fullmatch(r"\d{4}-\d\d-\d\d", until) and until < date.today().isoformat() else "")
            )
    return [j for j in jobs if j.title]


def _linked(page: _Page, url: str, company: str) -> list[Job]:
    jobs = []
    for href, text in page.links:
        link = urljoin(url, href)
        title, _, rest = text.partition(" | ")
        if (
            urlsplit(link).scheme in ("http", "https")
            and _JOB_PATH.search(urlsplit(link).path)
            and not _GROUP_PATH.search(urlsplit(link).path)
            and 4 <= len(title) <= 120
            and not _BUTTON.match(title)
            and not _LISTING.search(title)
        ):
            place = rest.replace(" | ", ", ")
            jobs.append(Job(title, company, place, link, link, "careers page"))
    return jobs


# Career sites made with SAP SuccessFactors share one layout: a search page, and postings with their facts in meta tags.
_SAP_ROW = re.compile(r'(?s)<tr class="data-row.*?</tr>')
_SAP_LINK = re.compile(r'(?s)<a\b(?=[^>]*class="jobTitle-link)[^>]*?href="([^"]+)"[^>]*>(.*?)</a>')
_SAP_PLACE = re.compile(r'(?s)<span class="jobLocation[^"]*">(.*?)(?:<small|</span>)')
_SAP_DAY = re.compile(r'(?s)<span class="jobDate[^"]*">(.*?)</span>')
_SAP_TEXT = re.compile(r'<span\b[^>]*class="jobdescription"[^>]*>')
_SAP_ROWS, _SAP_PAGES = 25, 3  # jobs on a page of results, and pages read for each search


def _sap_day(text: str) -> str:
    for form in ("%b %d, %Y", "%a %b %d %H:%M:%S UTC %Y"):
        try:
            return datetime.strptime(" ".join(text.split()), form).date().isoformat()
        except ValueError:
            continue
    return ""


def sap_jobs(address: str, searches: list[str], country: str, since: float) -> list[Job] | None:
    """Recent jobs that a SuccessFactors site's own search finds, newest first. None if it is another kind of site."""
    site, oldest = re.sub(r"/search/?$", "", address), date.fromtimestamp(since).isoformat()
    company = next(x for x in (urlsplit(site).hostname or "").split(".") if x not in ("www", "careers", "jobs"))
    jobs: dict[str, Job] = {}
    for search in searches:
        for number in range(_SAP_PAGES):
            order = {"sortColumn": "referencedate", "sortDirection": "desc", "startrow": number * _SAP_ROWS}
            markup, _ = _open(f"{site}/search/?" + urlencode({"q": search, "locationsearch": country, **order}))
            if "successfactors" not in markup and "jobTitle-link" not in markup:
                return None
            rows, day = _SAP_ROW.findall(markup), ""
            for row in rows:
                if not (found := _SAP_LINK.search(row)):
                    continue
                where, when = _SAP_PLACE.search(row), _SAP_DAY.search(row)
                link, title = urljoin(site, html.unescape(found[1])), plain(found[2]).strip()
                place, day = " ".join(plain(where[1]).split()) if where else "", _sap_day(when[1]) if when else ""
                jobs[link] = Job(title, company, place, link, link, "careers page", day)
            time.sleep(1)
            if len(rows) < _SAP_ROWS or (day and day < oldest):
                break
    return list(jobs.values())


def _sap_posting(markup: str, url: str) -> list[Job]:
    """The job on a SuccessFactors posting's page."""
    if not (start := _SAP_TEXT.search(markup)):
        return []
    depth, end = 1, len(markup)  # the description goes on until as many spans have ended as began
    for span in re.compile(r"<(/?)span\b").finditer(markup, start.end()):
        depth += -1 if span[1] else 1
        if not depth:
            end = span.start()
            break
    told: dict[str, str] = {}
    for name, value in re.findall(r'<meta itemprop="(\w+)" content="([^"]*)"', markup):
        told.setdefault(name, " ".join(html.unescape(value).split()))
    place = ", ".join(told[x] for x in ("addressLocality", "addressRegion", "addressCountry") if told.get(x))
    until = _sap_day(told.get("validThrough", ""))
    return [Job("", told.get("hiringOrganization", ""), place, url, url, "careers page", _sap_day(told.get("datePosted", "")), text=markup[start.end() : end],
                note="closed" if until and until < date.today().isoformat() else "")]


# Sites that forbid bots, or refuse them all, so that their postings can be neither read nor checked.
_CLOSED_SITES = re.compile(
    r"(?:^|\.)(?:linkedin|indeed|glassdoor|ziprecruiter|dice|builtin|wellfound|monster|careerbuilder|himalayas|"
    r"icims|myworkdayjobs)\.(?:com|app)$")
_GONE = re.compile(
    r"no longer (?:available|accepting|active|open|posted)|(?:position|job|role|posting|requisition) (?:has been|is|was) "
    r"(?:filled|closed|expired|removed)|(?:job|posting|position) has expired|(?:job|posting) (?:not found|expired)", re.I)


def readable(url: str) -> bool:
    """Whether the posting's site may let bots read it."""
    return not _CLOSED_SITES.search(urlsplit(url).hostname or "")


def _open(url: str, attempts: int = 2) -> tuple[str, _Page]:
    if not readable(url) or not allowed(url):
        raise FetchError(f"{urlsplit(url).netloc} does not allow bots on that page", 403)
    markup = fetch(url, timeout=15, attempts=attempts)
    page = _Page()
    page.feed(markup)
    return markup, page


def _workable_posting(job: Job, markup: str) -> str:
    """Workable's posting pages are drawn by a script, so the job is taken from Workable's data on it. A link such
    as /j/CODE leads to the company's own address, which the page shows."""
    code = job.job_url.rstrip("/").rsplit("/j/", 1)[-1]
    found = re.search(rf"apply\.workable\.com/([\w-]+)/j/{re.escape(code)}\b", f"{job.job_url} {markup}")
    if not found:
        return ""
    data = fetch_json(f"https://apply.workable.com/api/v2/accounts/{found[1]}/jobs/{code}")
    job.posted = min(filter(None, (job.posted, (data.get("published") or "")[:10])), default="")
    return f"{data.get('description') or ''}<p>Requirements:</p>{data.get('requirements') or ''}"


_TELLS_ALL = re.compile(r"(?is)(?=.*\bexperience\b)(?=.*\b(?:responsibilit|qualification|requirement))")


def is_open(url: str) -> bool | None:
    """Whether a posting is still up; None if its site does not let us look."""
    try:
        markup, page = _open(url, attempts=1)
    except FetchError as error:
        return False if error.status in (404, 410) else None
    if any(job.note == "closed" for job in _sap_posting(markup, url) or _structured(page, url, "")):
        return False
    return not _GONE.search(plain(markup))


# JazzHR describes its postings only to people, always with the same layout.
_JAZZHR = re.compile(
    r"""(?s)<div title="Location">(.*?)</div>.*?id="job-description">(.*?)<div [^>]*(?:apply-wrapper|application-form)""")
_JAZZHR_NAME = re.compile(r'(?s)"@type": "Organization",\s*"name": (".*?"),\n')


def read_posting(job: Job) -> str:
    """The description on a posting's page as HTML. Also fills in what the job's source left out."""
    markup, page = _open(job.job_url)
    if urlsplit(job.job_url).hostname == "apply.workable.com":
        return _workable_posting(job, markup)
    if job.source == "jazzhr" and (found := _JAZZHR.search(markup)):
        job.location = plain(found[1]).strip()
        if name := _JAZZHR_NAME.search(markup):
            job.company = json.loads(name[1])
        return found[2]
    told = next(iter(_sap_posting(markup, job.job_url) or _structured(page, job.job_url, "")), None)
    seen = "" if told else plain(markup)
    if told and told.note == "closed" or (seen and len(seen) < 3000 and _GONE.search(seen)):
        raise FetchError(f"{urlsplit(job.job_url).netloc} says that the job is gone", 410)
    if told is None:
        # Some sites describe a job only to people. Others need a browser to show anything.
        return markup if job.source == "careers page" or _TELLS_ALL.match(seen) else ""
    job.posted = min(filter(None, (job.posted, posted_date(told.posted, date.today()))), default="")
    job.location = job.location or told.location
    if told.company and job.company == job.company.lower():  # only the name in its address
        job.company = told.company
    return told.text


def read_page(url: str, follow: bool = True) -> tuple[list[Board], list[Job]]:
    """Boards the careers page uses, or, if it uses none we know, the jobs listed on it."""
    markup, page = _open(url)
    if boards := find_boards(markup):
        return boards, []
    host = urlsplit(url).hostname or url
    labels = [x for x in host.split(".") if x not in ("www", "careers", "jobs")]
    company = labels[0] if labels else host
    jobs = _structured(page, url, company) or _linked(page, url, company)
    if jobs or not follow:
        return [], jobs
    targets = dict.fromkeys(
        urljoin(url, href).split("#")[0] for href, text in page.links if _LISTING.search(text)
    )
    for target in [t for t in targets if t != url][:3]:
        direct = find_boards(target)
        if direct:
            return direct, []
        try:
            boards, jobs = read_page(target, follow=False)
        except FetchError:
            continue
        if boards or jobs:
            return boards, jobs
    return [], []
