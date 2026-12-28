"""The weekly copy (backup.py): everything the first time, then only what changed."""

import time
from datetime import date

import psycopg
from test_offline import job, local, rows  # noqa: F401 - the fixture `local`: a second empty database

from jobbots import backup
from jobbots.portals import Found
from jobbots.scope import Scope
from jobbots.store import Store

SECURITY = Scope(titles=["security"], skip_days=21)


def test_the_copy_gets_everything_then_only_what_changed(url, local):  # noqa: F811
    main = Store(url, date.today(), SECURITY)
    main.save("x", Found([job(1), job(2), job(3, company="Globex")]))
    counts = backup.sync(url, local)
    assert counts["jobs"] == 3 and counts["companies"] == 2 and counts["reads"] == 1
    assert rows(local, "SELECT count(*) FROM jobs") == [(3,)]
    # A week later: a new job at a new company, one renamed, one deleted, and one only seen again.
    main.save("y", Found([job(4, company="Umbrella")]))
    main.db.execute("UPDATE jobs SET title = 'Security Analyst II' WHERE job_url = 'https://a.co/2'")
    main.db.execute("DELETE FROM jobs WHERE job_url = 'https://a.co/3'")
    main.db.execute("UPDATE jobs SET last_seen = %s WHERE job_url = 'https://a.co/1'", (time.time(),))
    main.close()
    with psycopg.connect(local, autocommit=True) as db:  # as if the last copy were a day old
        db.execute("UPDATE notes SET value = jsonb_build_object('at', %s::float8) WHERE name = 'backup'", (time.time() - 86_400 - 3600,))
        db.execute("UPDATE jobs SET changed = 0, first_seen = 0")
    with psycopg.connect(url, autocommit=True) as db:
        db.execute("ALTER TABLE jobs DISABLE TRIGGER jobs_changed")
        db.execute("UPDATE jobs SET changed = %s, first_seen = %s WHERE job_url = 'https://a.co/1'", (time.time() - 86_400 * 3,) * 2)
        db.execute("ALTER TABLE jobs ENABLE TRIGGER jobs_changed")
    counts = backup.sync(url, local)
    assert counts["jobs"] == 2 and counts["deleted"] == 1 and counts["companies"] == 1  # a.co/2 and a.co/4, not a.co/1
    got = dict(rows(local, "SELECT job_url, title || ' at ' || name FROM jobs JOIN companies ON companies.id = company_id"))
    assert got == {"https://a.co/1": "Security Analyst at Acme", "https://a.co/2": "Security Analyst II at Acme",
                   "https://a.co/4": "Security Analyst at Umbrella"}
    assert rows(local, "SELECT origin FROM reads ORDER BY origin") == [("x",), ("y",)]


def test_the_weekly_run_reads_nothing_when_the_copy_is_recent(url, local, monkeypatch):  # noqa: F811
    """The offline rounds bring the copy up to date each time: the timed weekly run then reads nothing from the
    first database; one started by hand, or with the copy older than 6 days, still does."""
    Store(url, date.today(), SECURITY).close()
    ran = []
    monkeypatch.setattr(backup, "sync", lambda main, copy: ran.append(1))
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("BACKUP_URL", local)
    monkeypatch.setenv("BACKUP_IF_STALE", "1")
    assert backup.synced_at(local) == 0.0  # never: the notes table isn't even there yet
    backup.main()
    assert ran == [1]
    Store(local, date.today()).close()
    with psycopg.connect(local, autocommit=True) as db:
        db.execute("INSERT INTO notes VALUES ('backup', jsonb_build_object('at', %s::float8)) ON CONFLICT (name) DO UPDATE "
                   "SET value = EXCLUDED.value", (time.time() - 3600,))
    backup.main()
    assert ran == [1]  # an hour old: skipped
    monkeypatch.setenv("BACKUP_IF_STALE", "")
    backup.main()
    assert ran == [1, 1]  # started by hand: always
    with psycopg.connect(local, autocommit=True) as db:
        db.execute("UPDATE notes SET value = jsonb_build_object('at', %s::float8) WHERE name = 'backup'", (time.time() - 7 * 86_400,))
    monkeypatch.setenv("BACKUP_IF_STALE", "1")
    backup.main()
    assert ran == [1, 1, 1]  # a week old: brought up to date
