"""Rounds away from Neon (offline.py): the copy, a round's jobs, and the merge back into the first database."""

import sys
import time
from datetime import UTC, date, datetime
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest

from jobbots import offline
from jobbots.core import Job
from jobbots.portals import Found
from jobbots.scope import Scope
from jobbots.store import Store

SECURITY = Scope(titles=["security"], skip_days=21)


def job(number, title="Security Analyst", company="Acme", posted=""):
    url = f"https://a.co/{number}"
    return Job(title, company, "", url, url, "lever", posted or date.today().isoformat())


@pytest.fixture
def local(url):
    """A second empty database, beside the first (`url`, here Neon's part)."""
    parts = urlsplit(url)
    second = urlunsplit(parts._replace(path="/offline_local_test"))
    with psycopg.connect(urlunsplit(parts._replace(path="/postgres")), autocommit=True) as db:
        db.execute("DROP DATABASE IF EXISTS offline_local_test WITH (FORCE)")
        db.execute("CREATE DATABASE offline_local_test")
    return second


@pytest.fixture
def tool(monkeypatch, tmp_path):
    monkeypatch.setenv("PG_TOOL", "")
    monkeypatch.setenv("DUMP", str(tmp_path / "jobs.dump"))
    return tmp_path / "jobs.dump"


def rows(url, query):
    with psycopg.connect(url) as db:
        return db.execute(query).fetchall()


def test_the_first_copy_comes_from_neon_and_is_marked_then_the_cache_is_used(url, local, tool):
    store = Store(url, date.today(), SECURITY)
    store.save("x", Found([job(1), job(2, "Head Chef")]))
    store.close()
    assert offline.load(url, local, tool.parent / "missing.dump") == "copied"
    assert rows(local, "SELECT count(*) FROM offline_seed") == [(2,)]
    assert rows(local, "SELECT value ? 'seed_at' FROM notes WHERE name = 'offline'") == [(True,)]
    offline.save(local)
    with psycopg.connect(local, autocommit=True) as db:
        db.execute("DROP SCHEMA public CASCADE")
        db.execute("CREATE SCHEMA public")
    assert offline.load(url, local, tool) == "restored"
    assert rows(local, "SELECT count(*) FROM jobs") == [(2,)]
    assert rows(local, "SELECT count(*) FROM offline_seed") == [(2,)]


def test_the_merge_sends_neon_only_what_changed_and_matches_companies_by_name(url, local, tool):
    store = Store(url, date.today(), SECURITY)
    store.save("x", Found([job(1), job(2), job(3, company="Globex")]))
    store.close()
    offline.load(url, local, tool.parent / "missing.dump")
    # Meanwhile the portal adds a company and a job to Neon (addjob.py): its company takes the next number there.
    with psycopg.connect(url, autocommit=True) as db:
        db.execute("INSERT INTO companies (name, key) VALUES ('Initech', 'initech')")
        db.execute("""INSERT INTO jobs (job_url, title, company_id, location, posted, fits, source, origin, detail_url, first_seen, last_seen)
                      SELECT 'https://b.co/9', 'Security Engineer', id, '', '', true, 'lever', 'added', '', 1, 1 FROM companies WHERE key = 'initech'""")
    # The bots, here: a new job at a new company (whose number here is Initech's there), one changed, one deleted.
    here = Store(local, date.today(), SECURITY)
    here.save("y", Found([job(4, company="Umbrella")]))
    here.db.execute("UPDATE jobs SET title = 'Security Analyst II' WHERE job_url = 'https://a.co/2'")
    here.db.execute("DELETE FROM jobs WHERE job_url = 'https://a.co/3'")
    here.keep_log({"lever"}, "", time.time(), "done", {})
    here.close()
    counts = offline.merge(local, url)
    assert counts["jobs"] == 2 and counts["deleted"] == 1 and counts["companies"] == 1 and counts["runs"] == 1
    got = dict(rows(url, "SELECT job_url, title || ' at ' || name FROM jobs JOIN companies ON companies.id = company_id"))
    assert got == {"https://a.co/1": "Security Analyst at Acme", "https://a.co/2": "Security Analyst II at Acme",
                   "https://a.co/4": "Security Analyst at Umbrella", "https://b.co/9": "Security Engineer at Initech"}
    assert rows(url, "SELECT origin FROM reads ORDER BY origin") == [("x",), ("y",)]
    assert offline.merge(local, url) == {}  # once only


def test_the_merge_comes_once_the_month_has_turned(local, monkeypatch):
    with psycopg.connect(local, autocommit=True) as db:
        db.execute("CREATE TABLE notes (name TEXT PRIMARY KEY, value JSONB NOT NULL)")
        db.execute("INSERT INTO notes VALUES ('offline', '{\"seed_at\": %s}')" % datetime(2026, 12, 28, tzinfo=UTC).timestamp())
    assert not offline.merge_due(local, datetime(2026, 12, 31, 23, 59, tzinfo=UTC).timestamp())
    assert offline.merge_due(local, datetime(2027, 1, 1, 0, 1, tzinfo=UTC).timestamp())


def test_a_round_has_every_bot_with_work_but_the_paid_search(url):
    Store(url, date.today()).close()
    bots = {j["bot"] for j in offline.round_jobs(url, time.time())}
    assert "google" not in bots and {"workday", "greenhouse", "upkeep"} <= bots


def test_a_round_runs_its_jobs_side_by_side_within_its_time(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    fake = tmp_path / "fake.py"  # stands in for python: says which bot it was given, and fails for one
    fake.write_text("import sys\nprint('bot', sys.argv[sys.argv.index('--bot') + 1])\nsys.exit(1 if 'lever' in sys.argv else 0)\n")
    jobs = [{"bot": "workday", "part": "1/2", "within": "60m"}, {"bot": "workday", "part": "2/2", "within": "60m"},
            {"bot": "lever", "part": "", "within": "60m"}]
    (tmp_path / "run").write_text(f"#!/bin/sh\nshift 3\nexec {sys.executable} {fake} \"$@\"\n")  # past -u -m jobbots
    (tmp_path / "run").chmod(0o755)
    assert offline.run_round("unused", jobs, minutes=120, slots=2, python=str(tmp_path / "run")) == 1
    out = capsys.readouterr().out
    assert "workday 1/2 (exit 0)" in out and "bot workday" in out and "lever (exit 1)" in out
    # Too little time left for a job: none starts.
    assert offline.run_round("unused", jobs, minutes=10, slots=2, python=str(tmp_path / "run")) == 0
