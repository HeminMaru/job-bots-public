"""The Job record, HTTP helpers, filtering and de-duplication."""

from __future__ import annotations

import http.client
import json
import re
import ssl
import threading
import time
import unicodedata
import urllib.robotparser
import zlib
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from email.message import Message
from functools import cache, lru_cache
from urllib.parse import quote, urljoin, urlsplit

from .places import in_us

USER_AGENT = "Mozilla/5.0 (compatible; jobbots/0.1)"
MAX_BYTES = 60_000_000
ATTEMPTS = 4
LONGEST_WAIT = 60  # seconds that a site may ask us to wait; if it wants more, we come back another time


class FetchError(Exception):
    """A page could not be read. The message never contains the query string."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


# These show other sites' jobs. All other sources are the employer's own pages.
_AGGREGATORS = ("linkedin", "google", "newgrad", "himalayas", "jobicy", "nlx", "isaca")


@dataclass(slots=True)
class Job:
    title: str
    company: str
    location: str
    apply_url: str
    job_url: str
    source: str
    posted: str = ""  # a day once saved; until then whatever the site says
    posted_at: float | None = None  # the moment, if the site gives one
    note: str = ""  # "closed" if the posting says so
    text: str = ""  # the description, when already known
    read: bool = False  # whether the description has been read
    detail_url: str = ""  # where the description can be read
    seen: float | None = None  # when it was last known to be open; None means just now

    @property
    def direct(self) -> bool:
        """Whether the link goes to the employer rather than a job aggregator."""
        return not self.source.startswith(_AGGREGATORS)


@cache
def _tls() -> ssl.SSLContext:
    return ssl.create_default_context()


# Connections that are open and free, by site. Using one again saves setting up a new one.
_idle: dict[tuple[str, str], list[http.client.HTTPConnection]] = {}
_idle_lock = threading.Lock()


def _send(url: str, data: bytes | None, headers: dict[str, str], timeout: int) -> tuple[int, Message, bytes]:
    """One request, over an open connection if there is one."""
    parts = urlsplit(url)
    site = (parts.scheme, parts.netloc)
    with _idle_lock:
        free = _idle.setdefault(site, [])
        kept = free.pop() if free else None
    for connection in (kept, None) if kept else (None,):
        fresh = connection is None
        if connection is None:
            # A site can have several addresses, and each of them gets this long to pick up.
            connection = (
                http.client.HTTPSConnection(parts.netloc, timeout=min(timeout, 8), context=_tls())
                if parts.scheme == "https"
                else http.client.HTTPConnection(parts.netloc, timeout=min(timeout, 8))
            )
        try:
            if connection.sock is None:
                connection.connect()
            connection.sock.settimeout(timeout)
            target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            connection.request("GET" if data is None else "POST", target, data, headers)
            response = connection.getresponse()
            body = response.read(MAX_BYTES)
        except (OSError, http.client.HTTPException):
            connection.close()
            if fresh:
                raise
            continue  # the site closed it while it was idle
        if response.will_close or not response.isclosed():
            connection.close()
        else:
            with _idle_lock:
                free.append(connection)
        return response.status, response.headers, body
    raise AssertionError("unreachable")


PATIENCE = 3
trouble: Counter[str] = Counter()  # failures in a row, by site


# Hosting services whose customers each have a site of their own, which can fail alone: one company's broken or
# closed Workday site says nothing about the next company's. (Workday turning the bots away everywhere is noticed
# apart from this, in boards.py.)
_OWN_SITES = (".oraclecloud.com", ".myworkdayjobs.com", ".myworkdaysite.com")


def _site(url: str) -> str:
    """Whom a failure is blamed on. A company with a site of its own on a hosting service (Oracle, Workday) is blamed
    alone, and Workable's job search turns readers away while its companies' boards still let them in."""
    host = urlsplit(url).hostname or ""
    return host if host.endswith(_OWN_SITES) or host == "jobs.workable.com" else ".".join(host.split(".")[-2:])


def _ask(url: str, body: dict | None, timeout: int, attempts: int, tag: str = "") -> tuple[bytes | None, str]:
    """The page and its tag. The page is None if it is still the one that the given tag stands for.

    A site that keeps failing is left alone for the rest of the run, and one that asks for fewer requests at once.
    """
    site = _site(url)
    if trouble[site] >= PATIENCE:
        raise FetchError(f"{site} kept failing, so it is left alone for now")
    try:
        answer = _keep_asking(url, body, timeout, attempts, tag)
    except FetchError as error:
        if error.status == 429:
            trouble[site] = PATIENCE
        else:
            trouble[site] = trouble[site] + 1 if error.status is None or error.status >= 500 else 0
        raise
    trouble[site] = 0
    return answer


def _keep_asking(url: str, body: dict | None, timeout: int, attempts: int, tag: str) -> tuple[bytes | None, str]:
    url = quote(url.split("#")[0], safe="%/:=&?~+!$,;'@()*[]|")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise FetchError(f"not a web address: {url}")
    where = f"{parts.netloc}{parts.path}"
    headers = {
        "User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.9, */*;q=0.5", "Accept-Encoding": "gzip",
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if tag:
        headers["If-None-Match"] = tag
    failures = hops = 0
    while True:
        try:
            status, answer, content = _send(url, data, headers, timeout)
            if answer.get("Content-Encoding") == "gzip":
                content = zlib.decompressobj(31).decompress(content, MAX_BYTES)
        except (OSError, ValueError, http.client.HTTPException, zlib.error) as error:
            failures += 1
            if failures >= min(3, attempts):
                raise FetchError(f"{where}: {type(error).__name__}") from None
            time.sleep(2 ** (failures - 1))
            continue
        if status in (301, 302, 303, 307, 308) and answer.get("Location") and hops < 5:
            hops += 1
            url = quote(urljoin(url, answer["Location"]).split("#")[0], safe="%/:=&?~+!$,;'@()*[]|")
            if urlsplit(url).scheme not in ("http", "https"):
                raise FetchError(f"{where} leads to something other than a page")
            if status <= 303:
                data = None
            continue
        if status == 304:
            return None, tag
        if status < 300:
            return content, answer.get("ETag") or ""
        if answer.get("cf-mitigated") == "challenge":
            raise FetchError(f"{parts.netloc} is blocking bots, try later", status)
        failures += 1
        after = answer.get("Retry-After") or ""
        wait = int(after) if after.isdigit() else 0
        if status == 429 and (failures >= attempts or wait > LONGEST_WAIT):
            raise FetchError(f"{parts.netloc} asks for fewer requests, so the rest waits for the next check", status)
        if status not in (429, 500, 502, 503, 504) or failures >= attempts:
            raise FetchError(f"{where} answered HTTP {status}", status)
        time.sleep(max((5 if status == 429 else 1) * 2 ** (failures - 1), min(wait, LONGEST_WAIT)))


def fetch_bytes(url: str) -> bytes:
    return _ask(url, None, 60, ATTEMPTS)[0] or b""


def fetch(url: str, body: dict | None = None, timeout: int = 30, attempts: int = ATTEMPTS) -> str:
    """GET a URL, or POST JSON to it, retrying when the server is busy."""
    return (_ask(url, body, timeout, attempts)[0] or b"").decode("utf-8", "replace")


def fetch_if_changed(url: str, tag: str) -> tuple[str | None, str]:
    """The page and its tag, or None for the page if it has not changed since it had the given tag."""
    content, tag = _ask(url, None, 30, ATTEMPTS, tag)
    return None if content is None else content.decode("utf-8", "replace"), tag


def read_json(text: str, url: str):
    try:
        return json.loads(text)
    except ValueError:
        # What came instead, such as a page that turns away programs, in a few words.
        title = re.search(r"<title[^>]*>([^<]{1,80})", text, re.I)
        said = title[1].strip() if title else " ".join(text.split())[:60]
        raise FetchError(f"{urlsplit(url).netloc} did not answer with JSON but: {said!r}") from None


def fetch_json(url: str, body: dict | None = None, attempts: int = ATTEMPTS):
    return read_json(fetch(url, body, attempts=attempts), url)


_robots: dict[str, urllib.robotparser.RobotFileParser | FetchError] = {}


def _read_robots(site: str) -> urllib.robotparser.RobotFileParser | FetchError:
    rules = urllib.robotparser.RobotFileParser()
    try:
        rules.parse(fetch(f"{site}/robots.txt", timeout=15, attempts=2).splitlines())
    except FetchError as error:
        if error.status is None or error.status == 429 or error.status >= 500:
            return error
        rules.allow_all = True  # it has none, so there are no rules
    return rules


def allowed(url: str) -> bool:
    """Whether the site's robots.txt lets us read this page. A FetchError if it cannot be read now, which means stay away."""
    parts = urlsplit(url)
    site = f"{parts.scheme}://{parts.netloc}"
    if site not in _robots:
        _robots[site] = _read_robots(site)  # two threads may both do this, which is harmless
    rules = _robots[site]
    if isinstance(rules, FetchError):
        raise FetchError(str(rules), rules.status)
    return rules.can_fetch(USER_AGENT, url)


def words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+(?:[+#]+)?", text.lower())


@lru_cache(maxsize=64)
def _by_word(queries: tuple[str, ...]) -> dict[str, list[frozenset[str]]]:
    """Each query under its first word, so that a title is compared only with those it may match."""
    index: dict[str, list[frozenset[str]]] = {}
    for query in queries:
        if parts := words(query):
            index.setdefault(parts[0], []).append(frozenset(parts))
    return index


def title_matches(title: str, queries: list[str]) -> bool:
    """True if every word of at least one query is a word of the title."""
    if not queries:
        return True
    index, have = _by_word(tuple(queries)), set(words(title))
    return any(query <= have for word in have for query in index.get(word, ()))


def location_matches(location: str, wanted: list[str]) -> bool:
    """True if a wanted place appears in the location as whole words."""
    if any(words(w) in (["united", "states"], ["usa"], ["us"]) for w in wanted):
        # Postings that do not say where they are get a closer look later.
        if in_us(location) is not False:
            return True
    have = f" {' '.join(words(location))} "
    return not wanted or any(f" {' '.join(words(w))} " in have for w in wanted)


def posted_date(text: str, today: date) -> str:
    """Turn "3 Days Ago" into a date, so that postings from every site sort together."""
    low = text.lower()
    if re.match(r"\d{4}-\d\d-\d\d", low):
        return low if low.endswith("or earlier") else low[:10]
    if "today" in low or "just" in low or re.search(r"\b(?:hour|minute)", low):
        return today.isoformat()
    if "yesterday" in low:
        return (today - timedelta(days=1)).isoformat()
    if m := re.search(r"(\d+)(\+?)\s*(day|week|month)", low):
        days = int(m[1]) * {"day": 1, "week": 7, "month": 30}[m[3]]
        day = (today - timedelta(days=days)).isoformat()
        return f"{day} or earlier" if m[2] else day
    return ""


def posted_moment(text: str, today: date) -> tuple[str, float | None]:
    """The local day a job was posted, and the moment if the site is that exact."""
    if re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d", text):
        try:
            when = datetime.fromisoformat(text)
        except ValueError:
            return text[:10], None
        if (when.hour, when.minute, when.second) == (0, 0, 0):
            return text[:10], None  # a day written as a time
        when = (when if when.tzinfo else when.replace(tzinfo=UTC)).astimezone()
        return when.date().isoformat(), when.timestamp()
    if m := re.search(r"\b(\d+)\+?\s*(minute|min|hour|hr)s?\b", text.lower()):
        when = datetime.now() - timedelta(minutes=int(m[1]) * (60 if m[2] in ("hour", "hr") else 1))
        return when.date().isoformat(), when.timestamp()
    return posted_date(text, today), None


def name_key(text: str) -> str:
    text = re.sub(r"^\s*the\b|\b(?:inc|llc|ltd|corp|corporation|gmbh|plc)\b\.?", "", text.lower())
    return "".join(re.findall(r"[^\W_]+", text))


_LEGAL = frozenset("inc incorporated llc ltd limited corp corporation co company plc lp llp pllc gmbh".split())


def company_words(name: str) -> list[str]:
    """The words that tell a company from others: no case, accents or punctuation, no "The", "and" or "Inc."."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", name.lower()) if not unicodedata.combining(c))
    every = re.findall(r"[^\W_]+", re.sub(r"[.'’]", "", plain))
    left = [w for w in every if w != "and"]
    if len(left) > 1 and left[0] == "the":
        left = left[1:]
    while len(left) > 1 and left[-1] in _LEGAL:
        left.pop()
    return left or every


def company_key(name: str) -> str:
    """The same for all spellings of one company, such as acme-widgets, ACME Widgets and The Acme Widgets Co."""
    return "".join(company_words(name)) or name.strip().lower()


def neatness(name: str) -> int:
    """How much a spelling looks like the one a company uses itself. Addresses of job boards give names like acmewidgets."""
    cased = 2 if name != name.lower() and (name != name.upper() or len(name) <= 5) else 1 if name != name.lower() else 0
    return 2 * cased + (len(company_words(name)) > 1)


@lru_cache(maxsize=65536)
def same_company(one: str, other: str) -> bool:
    """Whether two names stand for one company, such as Acme Inc. and Acme, a Globex company, or GDIT and its full name."""
    a, b = sorted((name_key(one), name_key(other)), key=len)
    if a == b or (len(a) >= 4 and b.startswith(a)):
        return True
    return len(a) >= 3 and any(a == "".join(w[0] for w in words(name) if w not in ("of", "and", "the")) for name in (one, other))


