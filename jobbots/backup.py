"""A second copy of the bots' database, in a Neon project of its own, brought up to date once a week. Nothing reads
it: it is there to switch to when the first one cannot be used (its month's allowance used up, say).

    DATABASE_URL=<the first> BACKUP_URL=<the copy> python -m jobbots.backup

Each run sends only what changed since the last one, so that it costs the first database little of its allowance:
the jobs that are new or that changed what a portal shows (the column `changed`), the jobs deleted there deleted
here, and the small tables whole (companies, lists read, boards, links too old, H-1B filings, notes). The first run
sends everything. A job's last_seen is not kept up to date between runs (it changes on every read); once the bots
work on the copy, their first round brings it up to date.
To switch the bots and the portal to the copy, run setup.sql there first, for the portal's login.
"""

from __future__ import annotations

import os
import sys
import time
from datetime import date

import psycopg

from .offline import _COLUMNS, _copy
from .store import Store

_NOTE = "backup"  # in the copy's notes: when the latest run read the first database (at)
_WHOLE = {"reads": "origin", "boards": "origin", "too_old": "job_url", "h1b": "key"}  # small: sent whole, by their key


def sync(main: str, copy: str) -> dict[str, int]:
    """Bring the copy up to date with the first database, in one transaction on the copy (all of it or none). The
    first database is read in one snapshot, so that what is sent fits together."""
    Store(copy, date.today()).close()  # the bots' tables, made there if it is new
    began = time.time()
    with psycopg.connect(main) as here, psycopg.connect(copy) as there:
        here.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        done = there.execute("SELECT value FROM notes WHERE name = %s", (_NOTE,)).fetchone()
        since = float(done[0]["at"]) - 3600 if done else 0.0  # an hour back: a save may have been under way then
        there.execute("SET statement_timeout = 0")
        there.execute("CREATE TEMP TABLE m_companies (id INTEGER, name TEXT, key TEXT) ON COMMIT DROP")
        _copy(here, "SELECT id, name, key FROM companies", there, "m_companies")
        counts = {"companies": there.execute(
            "INSERT INTO companies (name, key) SELECT name, key FROM m_companies ON CONFLICT (key) DO NOTHING").rowcount}
        there.execute("UPDATE companies SET name = m.name FROM m_companies m WHERE companies.key = m.key AND companies.name != m.name")
        there.execute("CREATE TEMP TABLE m_jobs (LIKE jobs) ON COMMIT DROP")
        there.execute("ALTER TABLE m_jobs DROP COLUMN id")
        _copy(here, f"SELECT {_COLUMNS} FROM jobs WHERE changed > {since} OR first_seen > {since}", there, f"m_jobs ({_COLUMNS})")
        sets = ", ".join(f"{c} = EXCLUDED.{c}" for c in _COLUMNS.split(", ") if c != "job_url")
        picked = ", ".join("c.id" if c == "company_id" else f"j.{c}" for c in _COLUMNS.split(", "))
        counts["jobs"] = there.execute(
            f"INSERT INTO jobs ({_COLUMNS}) SELECT {picked} FROM m_jobs j JOIN m_companies m ON m.id = j.company_id "
            f"JOIN companies c ON c.key = m.key ON CONFLICT ((md5(job_url)::uuid)) DO UPDATE SET {sets}").rowcount
        there.execute("CREATE TEMP TABLE m_keys (key UUID PRIMARY KEY) ON COMMIT DROP")
        _copy(here, "SELECT md5(job_url)::uuid FROM jobs", there, "m_keys")
        counts["deleted"] = there.execute(
            "DELETE FROM jobs WHERE NOT EXISTS (SELECT 1 FROM m_keys WHERE m_keys.key = md5(jobs.job_url)::uuid)").rowcount
        for table, key in _WHOLE.items():
            there.execute(f"CREATE TEMP TABLE m_{table} (LIKE {table}) ON COMMIT DROP")
            _copy(here, f"SELECT * FROM {table}", there, f"m_{table}")
            there.execute(f"DELETE FROM {table}")
            counts[table] = there.execute(f"INSERT INTO {table} SELECT * FROM m_{table}").rowcount
        there.execute("CREATE TEMP TABLE m_notes (LIKE notes) ON COMMIT DROP")
        _copy(here, f"SELECT * FROM notes WHERE name NOT IN ('schema', '{_NOTE}')", there, "m_notes")
        counts["notes"] = there.execute("INSERT INTO notes SELECT * FROM m_notes ON CONFLICT (name) DO UPDATE SET value = EXCLUDED.value").rowcount
        there.execute("INSERT INTO notes VALUES (%s, jsonb_build_object('at', %s::float8)) ON CONFLICT (name) DO UPDATE "
                      "SET value = EXCLUDED.value", (_NOTE, began))
        there.commit()
    print(("first copy: " if not since else "brought up to date: ") + ", ".join(f"{n:,} {what}" for what, n in counts.items()), flush=True)
    return counts


RECENT = 6 * 86_400  # a copy brought up to date this recently (by the offline rounds, say) needs no weekly run


def synced_at(copy: str) -> float:
    """When the copy was last brought up to date (0: never), read from the copy alone: nothing from the first."""
    try:
        with psycopg.connect(copy) as there:
            row = there.execute("SELECT (value->>'at')::float8 FROM notes WHERE name = %s", (_NOTE,)).fetchone()
        return float(row[0] or 0) if row else 0.0
    except psycopg.Error:
        return 0.0


def main() -> int:
    main_url, copy_url = os.environ.get("DATABASE_URL", ""), os.environ.get("BACKUP_URL", "")
    if not main_url or not copy_url:
        raise SystemExit("set DATABASE_URL (the first database) and BACKUP_URL (the copy)")
    if os.environ.get("BACKUP_IF_STALE") == "1":  # the weekly run: the offline rounds bring the copy up to date each time
        age = time.time() - synced_at(copy_url)
        if age < RECENT:
            print(f"the copy was brought up to date {age / 3600:.0f} h ago: nothing read from the first database", flush=True)
            return 0
    sync(main_url, copy_url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
