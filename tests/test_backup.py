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
