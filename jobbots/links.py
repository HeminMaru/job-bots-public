"""The employer's own page for a job that a job board only passes along.

The National Labor Exchange lists jobs with links such as nlx.jobsyn.org/<id>1, which go through its own job pages
(metlife.dejobs.org, northropgrumman.jobs) to an Apply button at rr.jobsyn.org/<id>10, and from there, sometimes past an
ad tracker, to the employer: www.metlifecareers.com/ml/JobDetail/21896. Only the sites that pass visitors on are asked
(one request each, and their robots.txt is obeyed); the employer's page itself is never opened here.
"""

from __future__ import annotations

import http.client
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from . import core
from .core import USER_AGENT, FetchError

# Sites whose links only send a visitor on to another site.
_PASSES_ON = re.compile(r"(^|\.)(rr\.jobsyn\.org|nlx\.jobsyn\.org|ipc\.us|recruitics\.com|appcast\.io|jobsyn\.org)$")
# The exchange's id for a job, in its own links and on its job pages (dejobs.org and the .jobs sites).
GUID = re.compile(r"^https?://(?:nlx\.jobsyn\.org/([0-9A-F]{32})1?/?$|[^/]+/(?:.*/)?([0-9A-F]{32})/job/?)", re.I)
# Where ad trackers keep the address they send the visitor to.
_WRAPPED = ("rx_url", "url", "u", "dest", "destination", "redirect", "target")
_HOPS = 6


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def passes_on(url: str) -> bool:
    """Whether the link is to a site that only sends visitors elsewhere."""
    return bool(_PASSES_ON.search(_host(url))) or bool(GUID.match(url))


def _unwrapped(url: str) -> str:
    """The address a tracker's link carries, if it carries one."""
    if not _PASSES_ON.search(_host(url)):
        return url
    query = parse_qs(urlsplit(url).query)
    for name in _WRAPPED:
        inner = (query.get(name) or [""])[0]
        if inner.startswith(("https://", "http://")):
            return inner
    return url


def _next(url: str) -> str:
    """Where one request to the link sends the visitor; empty if it doesn't send them on."""
    if not core.allowed(url):
        return ""
    status, answer, _ = core._send(url, None, {"User-Agent": USER_AGENT, "Accept": "text/html"}, 20)
    where = answer.get("Location") or ""
    return urljoin(url, where) if status in (301, 302, 303, 307, 308) and where else ""


def employer_link(url: str, step=_next) -> str | None:
    """The employer's own page for the job; "" if there is none past the job board; None if a site didn't answer."""
    guid = GUID.match(url)
    here = f"https://rr.jobsyn.org/{guid.group(1) or guid.group(2)}10" if guid else url
    try:
        for _ in range(_HOPS):
            here = _unwrapped(here)
            if not passes_on(here):
                break
            onward = step(here)
            if not onward:
                break
            here = onward
    except (FetchError, OSError, ValueError, http.client.HTTPException):
        return None  # tried again on a later run
    here = _unwrapped(here)
    return "" if passes_on(here) or here == url or not here.startswith(("https://", "http://")) else here


# Job boards that hide the employer's link (Himalayas behind a bot check, Jobicy behind a sign-up) are not opened.
# Their jobs are found instead on the employer's own board: one already in the database, or one its name suggests.
_NOISE = re.compile(r"\(.*?\)|\b(remote|fully|hybrid|us|usa)\b|[^a-z0-9]+")


def same_title(title: str) -> str:
    """A title without what differs between a job board's copy and the employer's: places, brackets, punctuation."""
    return " ".join(_NOISE.sub(" ", title.lower()).split())


def on_own_board(company: str, title: str, read=None, known=()) -> str | None:
    """The job with this title on the company's own board: first the boards already found for the company, then boards
    its name suggests. "" if none has it; None if a board didn't answer."""
    from .boards import Board, guess_boards, read_board, read_if_changed

    def default_read(board):
        if board.system in ("workday", "smartrecruiters"):
            return read_board(board, [title], [], [])  # searched by the title: big boards aren't read whole
        return read_if_changed(board, "")[0] or []

    read = read or default_read
    wanted, unsure = same_title(title), False
    boards = [Board(sy, sl, h) for sy, sl, h in known if sy in ("greenhouse", "lever", "ashby", "workable", "workday", "smartrecruiters")]
    for board in boards + [b for b in guess_boards(company) if b not in boards]:
        try:
            jobs = read(board)
        except FetchError as error:
            unsure |= error.status not in (403, 404, 410)  # no such board, as most guesses are
            continue
        for job in jobs:
            if same_title(job.title) == wanted:
                return job.apply_url
    return None if unsure else ""
