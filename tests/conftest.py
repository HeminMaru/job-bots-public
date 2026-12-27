"""What the tests share: a clock that can jump ahead, a pretend hiring system, and no way out to the network."""

import os
import time
from datetime import date, timedelta
from types import SimpleNamespace
from urllib.parse import urlsplit

import psycopg
import pytest
from psycopg.rows import dict_row

from jobbots import boards, bots, cli, core, gather, pages, portals
from jobbots.core import FetchError, Job

SCOPE = """
titles = ["security"]
exclude = ["guard"]
skip_days = 21
"""
TEST_DATABASE = os.environ.get("TEST_DATABASE_URL", "postgresql://tester@127.0.0.1:55432/jobs_test")


def visible(store):
    """What a portal would show."""
    rows = store.db.execute("SELECT jobs.*, name AS company, coalesce(apply_url, job_url) AS apply_url FROM jobs JOIN companies ON companies.id = company_id WHERE fits AND closed IS NULL AND last_seen > %s ORDER BY title, job_url", (time.time() - 3 * 86_400,))
    return [SimpleNamespace(**r) for r in rows]


@pytest.fixture
def url():
    """An empty database. Its name must end in _test, because everything in it is deleted."""
    if not urlsplit(TEST_DATABASE).path.endswith("_test"):
        raise RuntimeError("TEST_DATABASE_URL must name a database ending in _test")
    with psycopg.connect(TEST_DATABASE, autocommit=True) as db:
        db.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database() AND pid != pg_backend_pid()")
        db.execute("DROP SCHEMA public CASCADE")
        db.execute("CREATE SCHEMA public")
    return TEST_DATABASE


@pytest.fixture(autouse=True)
def alone(monkeypatch):
    """No test may reach a real site, and none sees what another one left behind."""

    def send(url, *_):
        raise AssertionError(f"tried to open {url}")

    monkeypatch.setattr(core, "_send", send)
    monkeypatch.delenv("SERPAPI_KEY", raising=False)
    monkeypatch.setattr(cli, "KEY_FILE", SimpleNamespace(exists=lambda: False))
    core.trouble.clear()
    core._robots.clear()
    boards._workday_blocked.clear()
    boards._workday_refused.clear()
    boards._workday_streak = 0


@pytest.fixture
def clock(monkeypatch):
    """Time that moves on when told to."""
    state = SimpleNamespace(shift=0.0, real=time.time)

    class Day(date):
        @classmethod
        def today(cls):
            return date.fromtimestamp(time.time())

    monkeypatch.setattr(time, "time", lambda: state.real() + state.shift)
    for module in (cli, gather, pages, portals):
        monkeypatch.setattr(module, "date", Day)

    def later(days=0.0, hours=0.0):
        state.shift += (days * 24 + hours) * 3600

    state.later = later
    state.ago = lambda days: (date.fromtimestamp(time.time()) - timedelta(days=days)).isoformat()
    return state


class Site:
    """A pretend Lever board that counts how often it is read."""

    def __init__(self, monkeypatch, tmp_path, clock, url):
        self.out, self.clock, self.url = tmp_path, clock, url
        self.jobs, self.down = {}, False
        self.lists, self.opened = 0, []
        (tmp_path / "c.txt").write_text("https://jobs.lever.co/acme")
        (tmp_path / "s.toml").write_text(SCOPE)
        monkeypatch.setenv("DATABASE_URL", url)
        monkeypatch.setattr(bots, "read_if_changed", self.read)
        monkeypatch.setattr(gather, "describe", self.describe)

    def add(self, number, title, days_old, text="NIST"):
        self.jobs[number] = (title, self.clock.ago(days_old) if days_old is not None else "", text)

    def read(self, board, tag):
        self.lists += 1
        if self.down:
            raise FetchError("acme is busy", 503)
        return [
            Job(title, "Acme", "", f"https://a.co/{n}/apply", f"https://a.co/{n}", "lever", posted, detail_url=str(n))
            for n, (title, posted, _) in self.jobs.items()
        ], "tag"

    def describe(self, found):
        if found.detail_url not in self.jobs:
            raise FetchError("gone", 404)
        self.opened.append(found.detail_url)
        return f"<p>{self.jobs[found.detail_url][2]}</p>"

    def rows(self, query):
        with psycopg.connect(self.url, row_factory=dict_row) as db:
            return db.execute(query).fetchall()

    def run(self):
        """The titles in the field that are open, after a run of the company bot with the upkeep, as each scheduled
        run has them."""
        assert cli.main(["--bot", "companies", "--bot", "upkeep", "-c", str(self.out / "c.txt"), "--scope", str(self.out / "s.toml")]) == 0
        return [r["title"] for r in self.rows("SELECT title FROM jobs WHERE fits AND closed IS NULL ORDER BY title")]


@pytest.fixture
def site(monkeypatch, tmp_path, clock, url):
    return Site(monkeypatch, tmp_path, clock, url)
