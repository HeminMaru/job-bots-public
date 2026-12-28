"""Rounds away from Neon, for the rest of a month whose allowance is used up (see plan.py): the bots work on a database
of their own on the GitHub machine, and on the first of the next month all they found goes into Neon.

    python -m jobbots.offline load     the copy: from GitHub's cache, or, the first time, from Neon
    python -m jobbots.offline go       a round, or, once the month has turned, the merge into Neon; prints what it did
    python -m jobbots.offline save     the copy, for GitHub's cache

Addresses: DATABASE_URL is Neon's, LOCAL_URL the machine's own database. The copy is a pg_dump file; PG_TOOL is
what runs Postgres' own programs (the database's container, whose pg_dump matches Neon's version) and DUMP the
file's name as that sees it.

The first copy is marked (offline_seed: a fingerprint of every job), so that the merge sends Neon only the jobs
that changed or are new, and deletes only those the bots deleted here. Companies are matched by their key, never
by number: the portal may add jobs and companies to Neon meanwhile (addjob.py). The Google bot is left out: it pays
for each search, and keeps count of them in Neon.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path

import psycopg

from . import plan
from .store import Store

LEFT_OUT = {"google"}  # pays for each search; its count of them is in Neon
SLOTS = 20  # bots at work at once on the machine, as many as GitHub's own slots
ROUND_MINUTES = 300.0  # the whole round, within GitHub's 360 for a job: loading and saving the copy take the rest
LEAST_GAP = plan.LEAST_GAP  # minutes between the starts of two rounds
_NOTE = "offline"  # in notes: when the copy was made (seed_at), when the latest round began (round_at)
# Every column of jobs but its id, which each database numbers itself.
_COLUMNS = ("job_url, title, company_id, location, posted, posted_at, fits, apply_url, source, origin, detail_url, "
            "description, first_seen, last_seen, link_day, closed, reading, reading_version, changed, employer_url")
_SMALL = {"reads": "origin", "boards": "origin", "too_old": "job_url"}  # tables only the bots write, by their key


def _tool(*args: str, strict: bool = True) -> None:
    """Run one of Postgres' own programs, as PG_TOOL says. The command is not printed: an address holds a password."""
    command = [*shlex.split(os.environ.get("PG_TOOL", "")), *args]
    if subprocess.run(command, check=False).returncode and strict:
        raise SystemExit(f"{args[0]} failed")


def _dump_file() -> str:
    return os.environ.get("DUMP", "jobs.dump")


def load(neon: str, local: str, cached: Path) -> str:
    """The machine's database: restored from the cached copy (`cached`, the same file as DUMP), or else copied from
    Neon once and marked. Returns which."""
    if cached.is_file() and cached.stat().st_size:
        _tool("pg_restore", "--no-owner", "--no-privileges", "--exit-on-error", "-d", local, _dump_file())
        return "restored"
    print("no copy yet: copying the database from Neon, once", flush=True)
    _tool("pg_dump", "--format=custom", "--no-owner", "--no-privileges", "-f", _dump_file(), neon)
    # Neon's own parts (its schema for the portal's login, say) may not restore here; the bots' tables must.
    _tool("pg_restore", "--no-owner", "--no-privileges", "-d", local, _dump_file(), strict=False)
    with psycopg.connect(local) as db:
        if not db.execute("SELECT count(*) FROM jobs").fetchone()[0]:
            raise SystemExit("the copy from Neon has no jobs")
    mark(local)
    return "copied"


def mark(local: str) -> None:
    """Fingerprint every job as copied, so that the merge sends only what the bots changed."""
    with psycopg.connect(local, autocommit=True) as db, db.transaction():
        db.execute("CREATE TABLE offline_seed AS SELECT md5(job_url)::uuid AS key, md5(jobs::text) AS print FROM jobs")
        db.execute("ALTER TABLE offline_seed ADD PRIMARY KEY (key)")
        db.execute("INSERT INTO notes VALUES (%s, jsonb_build_object('seed_at', %s::float8)) ON CONFLICT (name) DO UPDATE "
                   "SET value = notes.value || EXCLUDED.value", (_NOTE, time.time()))


def save(local: str) -> None:
    """The machine's database, into DUMP, for GitHub's cache."""
    _tool("pg_dump", "--format=custom", "--no-owner", "--no-privileges", "-f", _dump_file(), local)


def _note(db: psycopg.Connection) -> dict:
    row = db.execute("SELECT value FROM notes WHERE name = %s", (_NOTE,)).fetchone()
    return row[0] if row else {}


def merge_due(local: str, now: float) -> bool:
    """Whether the month has turned since the copy was made, so that Neon has a new allowance."""
    with psycopg.connect(local) as db:
        seed_at = float(_note(db).get("seed_at", now))
    month = lambda t: datetime.fromtimestamp(t, UTC).strftime("%Y-%m")  # noqa: E731
    return month(now) != month(seed_at)


def round_jobs(local: str, now: float) -> list[dict[str, str]]:
    """The round's jobs, as plan.py makes them for GitHub's slots, but for every bot that has work, without the
    bots left out (LEFT_OUT) and without asking how much of Neon's allowance is left."""
    store = Store(local, date.today())
    try:
        runs, last = store.durations(), store.last_runs()
    finally:
        store.close()
    due = [b for b in plan.due(last, now) if b not in LEFT_OUT]
    jobs, _ = plan.matrix({bot: m for bot, m in plan.expected(runs).items() if bot in due})
    return jobs


def run_round(local: str, jobs: list[dict[str, str]], minutes: float = ROUND_MINUTES, slots: int = SLOTS,
              python: str = sys.executable) -> int:
    """Run the round's jobs on this machine, `slots` at a time, the longest first, each within its own limit and all
    within `minutes`; a job that would get less than plan.SHORTEST minutes is left for the next round. Each bot's
    log is printed whole when it ends (the logs name no company or site: --public-log). Returns how many failed."""
    end = time.monotonic() + minutes * 60
    waiting, going, failed = list(jobs), [], 0
    logs = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "offline-logs"
    logs.mkdir(parents=True, exist_ok=True)
    while waiting or going:
        left = (end - time.monotonic()) / 60
        while waiting and len(going) < slots and left >= plan.SHORTEST:
            job = waiting.pop(0)
            within = min(float(job["within"].rstrip("m")), left - 5)
            name = " ".join(filter(None, (job["bot"], job["part"])))
            args = [python, "-u", "-m", "jobbots", "--bot", job["bot"], "--within", f"{max(1, int(within))}m", "--public-log"]
            if job["part"]:
                args += ["--part", job["part"]]
            log = logs / f"{name.replace('/', '-').replace(' ', '_')}.log"
            with log.open("w") as out:
                going.append((name, log, subprocess.Popen(args, stdout=out, stderr=subprocess.STDOUT,
                                                          env={**os.environ, "DATABASE_URL": local})))
        if waiting and left < plan.SHORTEST and not going:
            print(f"{len(waiting)} jobs left for the next round: out of time", flush=True)
            waiting = []
        for item in [g for g in going if g[2].poll() is not None]:
            going.remove(item)
            name, log, proc = item
            failed += proc.returncode == 1
            print(f"::group::{name} (exit {proc.returncode})\n{log.read_text(errors='replace')}::endgroup::", flush=True)
        time.sleep(2)
    return failed


def go(neon: str, local: str, now: float | None = None) -> str:
    """A round, or the merge once the month has turned. "merged", "round", or "waiting" (the latest round began less
    than LEAST_GAP minutes ago)."""
    now = now or time.time()
    if merge_due(local, now):
        merge(local, neon)
        return "merged"
    with psycopg.connect(local, autocommit=True) as db:
        since = (now - float(_note(db).get("round_at", 0))) / 60
        if since < LEAST_GAP:
            print(f"the latest round began {since:.0f} minutes ago; the next waits for {LEAST_GAP:.0f}", flush=True)
            return "waiting"
        db.execute("UPDATE notes SET value = value || jsonb_build_object('round_at', %s::float8) WHERE name = %s", (now, _NOTE))
    jobs = round_jobs(local, now)
    print(f"a round of {len(jobs)} jobs on this machine, {SLOTS} at a time", flush=True)
    failed = run_round(local, jobs)
    print(f"round done: {failed} of {len(jobs)} jobs failed", flush=True)
    return "round"


def _copy(src: psycopg.Connection, query: str, dst: psycopg.Connection, into: str) -> None:
    """Stream rows from one database into a table of the other."""
    with src.cursor().copy(f"COPY ({query}) TO STDOUT") as out, dst.cursor().copy(f"COPY {into} FROM STDIN") as inn:
        for chunk in out:
            inn.write(chunk)


def merge(local: str, neon: str) -> dict[str, int]:
    """All the bots did here, into Neon, in one transaction: new companies; the jobs that changed or are new (matched
    by link, their company by key); the jobs deleted here deleted there; the lists read, boards and links too old as
    they are here; the notes; the run log since the copy. Done once: Neon keeps a note of it."""
    with psycopg.connect(local) as here, psycopg.connect(neon) as there:
        seed_at = float(_note(here).get("seed_at", 0))
        done = there.execute("SELECT value FROM notes WHERE name = 'offline_merged'").fetchone()
        if done and float(done[0].get("seed_at", -1)) == seed_at:
            print("already merged", flush=True)
            return {}
        there.execute("SET statement_timeout = 0")
        there.execute("SET lock_timeout = '10min'")
        there.execute("SELECT pg_advisory_xact_lock(7205917)")  # store.SAVE_LOCK: no save of the portal's (addjob) meanwhile
        there.execute("CREATE TEMP TABLE m_companies (id INTEGER, name TEXT, key TEXT) ON COMMIT DROP")
        _copy(here, "SELECT id, name, key FROM companies", there, "m_companies")
        there.execute("CREATE TEMP TABLE m_jobs (LIKE jobs) ON COMMIT DROP")
        there.execute("ALTER TABLE m_jobs DROP COLUMN id")
        changed = ("SELECT " + ", ".join(f"jobs.{c}" for c in _COLUMNS.split(", ")) +
                   " FROM jobs LEFT JOIN offline_seed s ON s.key = md5(jobs.job_url)::uuid WHERE s.print IS DISTINCT FROM md5(jobs::text)")
        _copy(here, changed, there, f"m_jobs ({_COLUMNS})")
        there.execute("CREATE TEMP TABLE m_gone (key UUID) ON COMMIT DROP")
        _copy(here, "SELECT key FROM offline_seed EXCEPT SELECT md5(job_url)::uuid FROM jobs", there, "m_gone")
        counts = {"companies": there.execute(
            "INSERT INTO companies (name, key) SELECT name, key FROM m_companies ON CONFLICT (key) DO NOTHING").rowcount}
        there.execute("UPDATE companies SET name = m.name FROM m_companies m WHERE companies.key = m.key AND companies.name != m.name")
        sets = ", ".join(f"{c} = EXCLUDED.{c}" for c in _COLUMNS.split(", ") if c != "job_url")
        picked = ", ".join("c.id" if c == "company_id" else f"j.{c}" for c in _COLUMNS.split(", "))
        counts["jobs"] = there.execute(
            f"INSERT INTO jobs ({_COLUMNS}) SELECT {picked} FROM m_jobs j JOIN m_companies m ON m.id = j.company_id "
            f"JOIN companies c ON c.key = m.key ON CONFLICT ((md5(job_url)::uuid)) DO UPDATE SET {sets}").rowcount
        counts["deleted"] = there.execute("DELETE FROM jobs WHERE md5(job_url)::uuid IN (SELECT key FROM m_gone)").rowcount
        for table, key in _SMALL.items():
            there.execute(f"CREATE TEMP TABLE m_{table} (LIKE {table}) ON COMMIT DROP")
            _copy(here, f"SELECT * FROM {table}", there, f"m_{table}")
            there.execute(f"DELETE FROM {table} WHERE {key} NOT IN (SELECT {key} FROM m_{table})")
            cols = [r[0] for r in there.execute("SELECT column_name FROM information_schema.columns WHERE table_name = %s "
                                                "AND table_schema = 'public' ORDER BY ordinal_position", (table,))]
            counts[table] = there.execute(
                f"INSERT INTO {table} SELECT * FROM m_{table} ON CONFLICT ({key}) DO UPDATE SET "
                + ", ".join(f"{c} = EXCLUDED.{c}" for c in cols if c != key)).rowcount
        there.execute("CREATE TEMP TABLE m_notes (LIKE notes) ON COMMIT DROP")
        _copy(here, f"SELECT * FROM notes WHERE name NOT IN ('neon_usage', 'schema', '{_NOTE}')", there, "m_notes")
        counts["notes"] = there.execute("INSERT INTO notes SELECT * FROM m_notes ON CONFLICT (name) DO UPDATE SET value = EXCLUDED.value").rowcount
        there.execute("CREATE TEMP TABLE m_log (LIKE run_log) ON COMMIT DROP")
        there.execute("ALTER TABLE m_log DROP COLUMN id")
        _copy(here, f"SELECT bots, part, began, ended, outcome, stats FROM run_log WHERE began > {seed_at}", there, "m_log (bots, part, began, ended, outcome, stats)")
        counts["runs"] = there.execute("INSERT INTO run_log (bots, part, began, ended, outcome, stats) SELECT * FROM m_log").rowcount
        there.execute("INSERT INTO notes VALUES ('offline_merged', jsonb_build_object('seed_at', %s::float8, 'at', %s::float8)) "
                      "ON CONFLICT (name) DO UPDATE SET value = EXCLUDED.value", (seed_at, time.time()))
        there.commit()
    print("merged into Neon: " + ", ".join(f"{n:,} {what}" for what, n in counts.items()), flush=True)
    return counts


def main(argv: list[str] | None = None) -> int:
    what = (argv or sys.argv[1:] or [""])[0]
    neon, local = os.environ.get("DATABASE_URL", ""), os.environ.get("LOCAL_URL", "")
    if not local or (what in ("load", "go") and not neon):
        raise SystemExit("set LOCAL_URL (and DATABASE_URL for load and go)")
    if what == "load":
        print(load(neon, local, Path(os.environ.get("DUMP_HERE", "dump/jobs.dump"))), flush=True)
    elif what == "go":
        did = go(neon, local)
        if out := os.environ.get("GITHUB_OUTPUT"):
            with open(out, "a") as f:
                f.write(f"did={did}\n")
    elif what == "save":
        save(local)
    else:
        raise SystemExit(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
