"""Add one job posting that the JobBot Chrome extension saw on a tested job board, if the master dataset lacks it.

    python -m jobbots.addjob  <  {"url", "title", "company", "location", "posted"}

The same rules as the bots' own collecting (bots.toml): nothing older than skip_days (21 days), only places the scope
covers, links in too_old never again. Before anything is added the posting is checked to be real, from the job site
itself and not from what the browser page said (see verify). It then looks for the posting in the master dataset (by its
link, the employer's link the bots found for it, or the same company with the same title still open); only if none is
there is it added. Nothing already saved is ever changed.
Prints {"ok", "added" | "exists": id | "rejected": why}. The database's address comes from this repository's .env."""

from __future__ import annotations

import html
import json
import os
import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from psycopg.rows import dict_row

from .boards import _ask_workday, detail_address
from .core import FetchError, company_key, posted_date, posted_moment, same_company, words
from .pages import _GONE, _open, _structured, readable
from .scope import Scope, load_scope
from .screen import plain
from .store import SAVE_LOCK

ROOT = Path(__file__).resolve().parent.parent
# Where bots.toml and .env are: this folder (a GitHub run copies them in), or the private settings folder the
# caller names (the job portal on your own computer runs this code with your settings).
SETTINGS = Path(os.environ.get("JOBBOTS_SETTINGS") or ROOT)
# The job boards JobBot has tested, by their own domains (a look-alike such as greenhouse.io.example.com is not one).
_HOSTS = {"greenhouse.io": "greenhouse", "lever.co": "lever", "ashbyhq.com": "ashby", "workable.com": "workable",
          "smartrecruiters.com": "smartrecruiters", "myworkdayjobs.com": "workday", "oraclecloud.com": "oracle",
          "icims.com": "icims", "paylocity.com": "paylocity", "bamboohr.com": "bamboohr", "applytojob.com": "jazzhr",
          "amazon.jobs": "amazon", "eightfold.ai": "companies", "rippling.com": "companies", "dover.io": "companies",
          "dover.com": "companies", "dayforcehcm.com": "companies", "ultipro.com": "companies", "ukg.net": "companies",
          "paycomonline.net": "companies", "adp.com": "companies", "ey.com": "companies"}
# What fake postings ask for: money up front, chat apps instead of an application, a check to deposit.
_SCAM = re.compile(r"(pay|send|deposit|wire)\w* (us |a )?(fee|money|payment|deposit) (for|to (start|begin))|registration fee|"
                   r"training fee|starter kit fee|(buy|purchase|send|pay( us)? (with|in))( \w+){0,2} gift ?cards?|(contact|message|text) (us |me )?(on|via) (telegram|whatsapp|signal)|"
                   r"\b(telegram|whatsapp)\b.{0,40}\b(interview|recruiter|hr)\b|deposit (the|a) check|cashier'?s check|"
                   r"(send|pay|deposit|transfer)\w*( \w+){0,3} (in |via |with |to )?(a )?(bitcoin|crypto(currency)?)( wallet)?\b", re.I)


def _board(url: str) -> str | None:
    host = (urlsplit(url).hostname or "").lower()
    return next((name for d, name in _HOSTS.items() if host == d or host.endswith("." + d)), None)


def _scope() -> Scope:
    path = SETTINGS / "bots.toml"
    return load_scope(path) if path.is_file() else Scope()


def _same_title(one: str, other: str) -> bool:
    a, b = set(words(one)), set(words(other))
    return bool(a and b) and len(a & b) >= 0.6 * min(len(a), len(b))


def verify(sent: dict, scope: Scope) -> tuple[str | None, dict]:
    """Whether a posting is real and wanted: (why not, or None; what the site itself says about it).
    Read from the job site directly. A site that lets bots read it must show the posting open, with the same title and
    company; a site that doesn't (Workday, iCIMS) must at least give a posting date inside the limit."""
    url = sent["url"]
    if urlsplit(url).scheme != "https" or _board(url) is None:
        return "not a link on one of the tested job boards", {}
    facts = {"title": sent["title"], "company": sent["company"], "location": sent.get("location", ""), "posted": sent.get("posted", "")}
    checked = False
    if readable(url):
        try:
            markup, page = _open(url, attempts=1)
        except FetchError as e:
            if e.status in (404, 410):
                return "the job site says the posting doesn't exist (gone)", {}
            markup, page = "", None
        if page is not None:
            told = next(iter(_structured(page, url, "")), None)
            text = plain(markup)
            if told is not None:
                if told.note == "closed":
                    return "the posting's closing date has passed", {}
                if told.title and not _same_title(told.title, sent["title"]):
                    return f"the job site names a different job ({told.title[:60]})", {}
                if told.company and not same_company(told.company, sent["company"]):
                    return f"the job site names a different company ({told.company[:60]})", {}
                facts.update({k: v for k, v in (("title", told.title), ("location", told.location), ("posted", told.posted)) if v})
                text = plain(told.text) or text
                checked = True
            elif text and _same_title(sent["title"], " ".join(text.split()[:400])):
                checked = True  # no structured data, but the page itself shows the job
            if text and len(text) < 3000 and _GONE.search(text):
                return "the job site says the posting is closed", {}
            if _SCAM.search(text):
                return "the posting asks for money, gift cards or a chat app: a known sign of a fake job", {}
    elif _board(url) == "workday" and detail_address(url):
        # Workday's pages don't let bots read them, but its own data feed (the one the bots collect from) does
        try:
            data = _ask_workday(detail_address(url))
        except FetchError as e:
            if e.status in (404, 410):
                return "the job site says the posting doesn't exist (gone)", {}
            data = {}
        info = data.get("jobPostingInfo") or {}
        if info:
            if info.get("canApply") is False or info.get("posted") is False:
                return "the job site says the posting is closed", {}
            if info.get("title") and not _same_title(info["title"], sent["title"]):
                return f"the job site names a different job ({str(info['title'])[:60]})", {}
            facts.update({k: str(v) for k, v in (("title", info.get("title")), ("location", info.get("location")),
                                                  ("posted", info.get("startDate"))) if v})
            country = str((info.get("country") or {}).get("descriptor") or "").strip()
            if country and country.lower() not in facts["location"].lower():
                # "Remote" says nowhere: the country the job belongs to does ("Remote, India" is outside the places)
                facts["location"] = f"{facts['location']}, {country}" if facts["location"] else country
            if _SCAM.search(plain(info.get("jobDescription") or "")):
                return "the posting asks for money, gift cards or a chat app: a known sign of a fake job", {}
            checked = True
    day = posted_date(facts["posted"], date.today()) if facts["posted"] else ""
    if scope.skip_days and day and day[:10] < (date.today() - timedelta(days=scope.skip_days)).isoformat():
        return f"posted {day[:10]}, more than {scope.skip_days} days ago", {}
    if not checked and not day:
        return "the job site couldn't be read to confirm the posting, and it gives no posting date", {}
    if not scope.covers(facts["location"]):
        return f"outside the places the bots collect ({facts['location'][:60]})", {}
    return None, facts


def _database_url() -> str:
    """The bots' own login (it may add jobs), from the settings folder's .env first: a caller's DATABASE_URL may be another
    app's read-only one (the portal's)."""
    env = SETTINGS / ".env"
    if env.is_file():
        for line in env.read_text().splitlines():
            m = re.match(r"\s*DATABASE_URL\s*=\s*['\"]?([^'\"\s]+)", line)
            if m:
                return m.group(1)
    return os.environ.get("DATABASE_URL", "")


def _tidy(text: object, most: int) -> str:
    return " ".join(html.unescape(str(text or "")).replace("\0", "").split())[:most]


def add(db: psycopg.Connection, sent: dict) -> dict:
    url = _tidy(sent.get("url"), 2000).split("#")[0]
    title, company = _tidy(sent.get("title"), 300), _tidy(sent.get("company"), 200)
    company = re.sub(r"^(\d{2}-\d{7}|\d{3,})\s+", "", company)  # Workday's legal entity: "22-2640844 BR Securities…"
    if not url.startswith("https://") or not title or not company:
        return {"ok": False, "error": "a job needs its link, title and company"}
    if url in {r["job_url"] for r in db.execute("SELECT job_url FROM too_old WHERE job_url = %s", (url,))}:
        return {"ok": True, "rejected": "the bots already set this link aside (too old, or a place they don't collect)"}
    key = company_key(company)
    found = db.execute(
        """SELECT jobs.id FROM jobs JOIN companies ON companies.id = company_id
           WHERE md5(job_url)::uuid = md5(%(url)s::text)::uuid OR employer_url = %(url)s OR apply_url = %(url)s
              OR (companies.key = %(key)s AND lower(title) = lower(%(title)s) AND closed IS NULL)
           LIMIT 1""", {"url": url, "key": key, "title": title}).fetchone()
    if found:
        return {"ok": True, "exists": found["id"]}
    scope = _scope()
    why, facts = verify({**sent, "url": url, "title": title, "company": company}, scope)
    if why:
        return {"ok": True, "rejected": why}
    title = _tidy(facts["title"], 300) or title
    sent = {**sent, "location": facts["location"], "posted": facts["posted"]}
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(%s)", (SAVE_LOCK,))  # the bots' saves write companies and jobs too
        db.execute("INSERT INTO companies (name, key) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING", (company, key))
        cid = db.execute("SELECT id FROM companies WHERE key = %s", (key,)).fetchone()["id"]
        day, moment = posted_moment(_tidy(sent.get("posted"), 40), date.today())
        now = time.time()
        row = db.execute(
            """INSERT INTO jobs (job_url, title, company_id, location, posted, posted_at, fits, source, origin, detail_url, first_seen, last_seen)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'extension', %s, %s, %s)
               ON CONFLICT ((md5(job_url)::uuid)) DO NOTHING RETURNING id""",
            (url, title, cid, _tidy(sent.get("location"), 300), day, moment, scope.wants(title), _board(url), url, now, now)).fetchone()
    return {"ok": True, "added": row["id"]} if row else {"ok": True, "exists": None}


def main() -> int:
    try:
        sent = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        sent = {}
    url = _database_url()
    if not url:
        print(json.dumps({"ok": False, "error": "no DATABASE_URL"}))
        return 1
    try:
        with psycopg.connect(url, autocommit=True, row_factory=dict_row, connect_timeout=20) as db:
            db.execute("SET statement_timeout = '30s'")
            out = add(db, sent)
    except psycopg.Error as e:
        out = {"ok": False, "error": type(e).__name__}  # never the connection details
    print(json.dumps(out))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
