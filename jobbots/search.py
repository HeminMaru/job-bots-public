"""Find postings through Google's jobs panel, using SerpApi (https://serpapi.com).

The panel gathers postings from LinkedIn and many other job sites. LinkedIn forbids bots on its
own site, so its postings are found here and never by opening linkedin.com.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode, urlsplit

from .boards import Board, find_boards
from .core import FetchError, Job, fetch_json

PER_MONTH = 240  # never more than this in any 31 days; SerpApi's free plan allows 250


def _serpapi(key: str, path: str = "search.json", **params: str) -> dict:
    try:
        # Never retried, because a search that fails late may still be charged.
        data = fetch_json(f"https://serpapi.com/{path}?" + urlencode({**params, "api_key": key}), attempts=1)
    except FetchError as error:
        if error.status == 401:
            raise FetchError("SerpApi rejected SERPAPI_KEY", 401) from None
        raise
    error = data.get("error")
    if error and "hasn't returned any results" not in error:
        raise FetchError(f"SerpApi: {error}")
    return data


def _is_linkedin(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    return host == "linkedin.com" or host.endswith(".linkedin.com")


# Job sites that list other employers' jobs. Google offers their links next to the employer's own.
_JOB_SITES = re.compile(
    r"(^|\.)(indeed|ziprecruiter|glassdoor|monster|simplyhired|talent|jooble|careerbuilder|dice|builtin|lensa|jobright|adzuna|"
    r"snagajob|salary|bebee|theladders|ladders|jobgether|learn4good|recruit\.net|wellfound|getwork|jobleads|tealhq|"
    r"clearancejobs|whatjobs|joblist|teal|himalayas|jobicy|remoterocketship|ycombinator|careerjet|neuvoo|trabajo|"
    r"efinancialcareers|workintexas|isaca|doubleclick)\.[a-z]{2,6}(\.[a-z]{2})?$", re.I)  # the site itself: talent.lowes.com is Lowe's own


def _job_site(url: str) -> bool:
    return bool(_JOB_SITES.search(urlsplit(url).hostname or ""))


def searches_left(key: str) -> int:
    """Searches left on the SerpApi account. Asking this is free."""
    return int(_serpapi(key, path="account.json").get("total_searches_left") or 0)


def google_jobs(key: str, query: str) -> tuple[list[Job], dict[Board, str]]:
    """Postings from Google's jobs panel, and the hiring-system boards they point to with their companies. One search."""
    jobs: list[Job] = []
    boards: dict[Board, str] = {}
    for j in _serpapi(key, engine="google_jobs", q=query).get("jobs_results", []):
        links = [o["link"] for o in j.get("apply_options", []) if o.get("link")]
        for link in links:
            boards |= dict.fromkeys(find_boards(link), j.get("company_name", ""))
        # Only the employer's own application: a job site that lists other employers' jobs (learn4good, lensa...)
        # sends the person to its own pages (a sign-up, its home page), never to the application.
        links = [u for u in links if not _job_site(u)]
        if not links or not j.get("title"):
            continue
        # Prefer a hiring system's own link, then the employer's site, and LinkedIn last.
        best = min(links, key=lambda u: (not find_boards(u), _is_linkedin(u)))
        jobs.append(
            Job(j["title"], j.get("company_name", ""), j.get("location", ""), best, best,
                "linkedin (via google)" if _is_linkedin(best) else "google jobs",
                (j.get("detected_extensions") or {}).get("posted_at", ""),
                text=j.get("description") or "")
        )
    return jobs, boards
