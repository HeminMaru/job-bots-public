"""The Postgres database: every job ever found, which lists were read when, and what the bots remember."""

from __future__ import annotations

import hashlib
import html
import inspect
import json
import random
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta

import psycopg
from psycopg import pq
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import core
from .boards import Board
from .bots import WHOLE, Part
from .core import Job, company_key, name_key, neatness, posted_moment
from .portals import DAY, Found, Lead
from .scope import Scope
from .screen import plain

HOUR = 3600
ACTIVE_DAYS = 3  # a job not seen for longer counts as closed until its link has been checked
GONE_DAYS = 7  # a job not seen for longer, though its list was read since, is deleted (forget_gone)
DAILY = 20 * HOUR
# Every run reads every board of its systems, as many as its time allows. A board read this recently is left out: it
# was read in this same round by another bot (the companies bot reads the boards its file names, of every system).
AGAIN = HOUR
_SEEN_AGAIN = 6 * HOUR  # a job seen again sooner than this is not written again
_TRIES = 3  # a save that two runs collide on is tried this often
LOG_DAYS = 90  # how long the run log keeps each run

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS companies (  -- kept for good, so that facts about a company can refer to its id
    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name TEXT NOT NULL,
    key TEXT NOT NULL UNIQUE  -- the same for all spellings of the name; see company_key
);
CREATE TABLE IF NOT EXISTS jobs (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_url TEXT NOT NULL,                -- unique; see the index jobs_url
    title TEXT NOT NULL,
    company_id INTEGER NOT NULL REFERENCES companies,
    location TEXT NOT NULL,
    posted TEXT NOT NULL,                 -- the day, as 2026-12-31; empty if not known
    posted_at DOUBLE PRECISION,           -- the moment, if the site gives one; all moments are Unix seconds
    fits BOOLEAN NOT NULL,                -- whether the title is in the field that the bots look for
    apply_url TEXT,                       -- NULL if it is the same as job_url, as for most jobs
    source TEXT NOT NULL,
    origin TEXT NOT NULL,                 -- the job list that it was last seen on
    detail_url TEXT NOT NULL,
    description TEXT,                     -- NULL until it has been read; empty once worked out (reading), or if its site refuses bots
    first_seen DOUBLE PRECISION NOT NULL,
    last_seen DOUBLE PRECISION NOT NULL,  -- when it was last known to be open or, if closed, found closed
    link_day TEXT,                        -- when its link was last opened to check that
    closed TEXT,                          -- the day the job disappeared
    reading JSONB,                        -- what the description asks for and offers; see reading.py
    reading_version TEXT,
    changed DOUBLE PRECISION NOT NULL DEFAULT extract(epoch FROM clock_timestamp()),  -- anything that a portal shows
    employer_url TEXT                     -- the employer's own page past a job board's link; '' if none; see links.py
);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS employer_url TEXT;
-- Links are long, so the index holds a fingerprint of each. Look jobs up by it: see _AT.
CREATE UNIQUE INDEX IF NOT EXISTS jobs_url ON jobs ((md5(job_url)::uuid));
CREATE INDEX IF NOT EXISTS jobs_company ON jobs (company_id);
CREATE INDEX IF NOT EXISTS jobs_origin ON jobs (origin);
CREATE INDEX IF NOT EXISTS jobs_fits ON jobs (last_seen) WHERE fits AND closed IS NULL;
CREATE TABLE IF NOT EXISTS reads (  -- every job list read
    origin TEXT PRIMARY KEY,
    at DOUBLE PRECISION NOT NULL,       -- when
    back_at DOUBLE PRECISION NOT NULL,  -- when it was last read all the way back to the age limit
    tag TEXT NOT NULL                   -- what its site calls that version of it
);
CREATE TABLE IF NOT EXISTS notes (name TEXT PRIMARY KEY, value JSONB NOT NULL);
CREATE TABLE IF NOT EXISTS run_log (  -- every run of every bot, kept {LOG_DAYS} days, to see over weeks what each one does
    id BIGSERIAL PRIMARY KEY, bots TEXT NOT NULL, part TEXT NOT NULL DEFAULT '', began FLOAT8 NOT NULL, ended FLOAT8 NOT NULL,
    outcome TEXT NOT NULL,  -- done, not needed (--gap), busy (another run has the bots), failed: <kind of error>
    stats JSONB NOT NULL  -- see cli.run_stats
);
CREATE INDEX IF NOT EXISTS run_log_began ON run_log (began);
CREATE TABLE IF NOT EXISTS searches (  -- every paid search made
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    day TEXT NOT NULL, title TEXT NOT NULL, found INTEGER
);
CREATE TABLE IF NOT EXISTS boards (  -- company job boards that the bots have found
    origin TEXT PRIMARY KEY, system TEXT NOT NULL, slug TEXT NOT NULL, host TEXT NOT NULL,
    company TEXT NOT NULL, interest INTEGER NOT NULL,
    seen DOUBLE PRECISION NOT NULL DEFAULT 0  -- when a list last covered all its jobs
);
DROP TABLE IF EXISTS sponsors CASCADE;  -- h1b's first form, of December 2026; open_jobs is made again below
CREATE TABLE IF NOT EXISTS h1b (  -- H-1B visa filings that a company's name leads to, in the year in notes 'h1b'; see sponsors.py
    key TEXT PRIMARY KEY,      -- as companies.key, so that companies found later match too
    name TEXT,                 -- the employer as it filed, if its name is not the key's
    how TEXT,                  -- how the key leads to it, if not by its own name: trade, start or initials
    filings INTEGER NOT NULL,
    security INTEGER NOT NULL, -- for security, IT audit and GRC jobs
    junior INTEGER NOT NULL,   -- at the two lowest wage levels
    new_hires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS too_old (  -- links of jobs past the age limit or in other places, so that they are not opened again
    job_url TEXT PRIMARY KEY, day TEXT NOT NULL
);

CREATE OR REPLACE FUNCTION mark_changed() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN
    IF (OLD.title, OLD.company_id, OLD.location, OLD.posted, OLD.posted_at, OLD.apply_url, OLD.employer_url, OLD.reading)
       IS DISTINCT FROM (NEW.title, NEW.company_id, NEW.location, NEW.posted, NEW.posted_at, NEW.apply_url, NEW.employer_url, NEW.reading) THEN
        NEW.changed = extract(epoch FROM clock_timestamp());
    END IF;
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER jobs_changed BEFORE UPDATE ON jobs FOR EACH ROW EXECUTE FUNCTION mark_changed();

-- What portals may read. They rely on these columns and on nothing else here.
CREATE OR REPLACE VIEW open_jobs AS
    SELECT jobs.id, job_url, title, companies.name AS company, location, posted, posted_at, coalesce(nullif(employer_url, ''), apply_url, job_url) AS apply_url, source, first_seen, changed, reading,
        (SELECT jsonb_strip_nulls(to_jsonb(h) - 'key') || (SELECT value FROM notes WHERE name = 'h1b') FROM h1b AS h WHERE h.key = companies.key) AS sponsor
    FROM jobs JOIN companies ON companies.id = company_id
    WHERE fits AND closed IS NULL AND last_seen > extract(epoch FROM now()) - {ACTIVE_DAYS * DAY};
-- Every open job, whatever its title, and whether its title is among the bots' (fits): the portal picks from these itself.
CREATE OR REPLACE VIEW listed_jobs AS
    SELECT jobs.id, job_url, title, companies.name AS company, location, posted, posted_at, coalesce(nullif(employer_url, ''), apply_url, job_url) AS apply_url, source, first_seen, changed, reading,
        (SELECT jsonb_strip_nulls(to_jsonb(h) - 'key') || (SELECT value FROM notes WHERE name = 'h1b') FROM h1b AS h WHERE h.key = companies.key) AS sponsor, fits
    FROM jobs JOIN companies ON companies.id = company_id
    WHERE closed IS NULL AND last_seen > extract(epoch FROM now()) - {ACTIVE_DAYS * DAY};
CREATE OR REPLACE VIEW last_run AS SELECT value FROM notes WHERE name = 'last_run';
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'portal') THEN GRANT SELECT ON open_jobs, listed_jobs, last_run TO portal; END IF;
END $$;
"""
# Applied again only when this code changes it (see Store.__init__): its statements lock the jobs table hard even when
# there is nothing to do, and would hold up, or deadlock with, the saves of bots already at work and the portal's reads.
_SCHEMA_PRINT = hashlib.sha256(_SCHEMA.encode()).hexdigest()[:16]
_AT = "md5(job_url)::uuid = md5(%s::text)::uuid"  # the job with this link
_LOCK = 7_205_914  # held by whoever changes what every run shares (the schema, companies, the run summary)
UNREAD = 20_000  # descriptions asked for in one run, newest first; the rest wait for later runs
PER_LIST = 400  # of them, from one list just saved: a list of thousands (a whole state's job feed) is read a share a run
_BOT_LOCKS = 7_205_916  # with a bot's number: held while that bot works, so that one bot never runs twice at once
# Held by a write that touches many jobs, or companies and jobs, until it ends: such writes take turns, so two can
# never wait on each other (a deadlock). Each lasts seconds; the bots' slow part, reading the sites, still runs side by side.
SAVE_LOCK = 7_205_917


@dataclass(frozen=True)
class Read:
    """When a job list was last read. Zero means never."""

    at: float = 0
    back_at: float = 0
    tag: str = ""


def _clean(text: str) -> str:
    """Without the characters that Postgres refuses."""
    return text.replace("\0", "").encode("utf-8", "replace").decode()


_received = 0  # bytes the database has sent this process, about (see received)


class _Counted(psycopg.Cursor):
    """A cursor that counts the bytes of what the database sends back. Neon's free plan sends 5 GB a month, and the
    round's plan (plan.py) paces the rounds by what the bots take."""

    def execute(self, query, params=None, **options):  # noqa: ANN001, ANN201, ANN003 - as psycopg's own
        global _received  # noqa: PLW0603 - one count for the process: one store at a time, used from one thread
        super().execute(query, params, **options)
        if (result := self.pgresult) is not None and (rows := result.ntuples):
            fields = result.nfields
            # Each row comes with a header of 7 bytes and 4 more for each field.
            value = result.get_value
            got = sum(len(value(r, c) or b"") for r in range(rows) for c in range(fields)) + rows * (7 + 4 * fields)
            _received += got
            _by_query[_query_name(query)] += got
        return self


def received() -> int:
    """Bytes the database has sent this process so far, about: the values of every row, with their headers."""
    return _received


_by_query: Counter[str] = Counter()


def _query_name(query: object) -> str:
    """A query's first words, enough to tell which of the store's queries it is."""
    text = query.as_string() if hasattr(query, "as_string") else query.decode() if isinstance(query, bytes) else str(query)
    return " ".join(text.split())[:60]


def received_by() -> dict[str, int]:
    """Of the bytes received, the most by query: which queries to make smaller (in the run log, db_bytes_by)."""
    return dict(_by_query.most_common(6))


@dataclass(frozen=True)
class Saved:
    """What one save did, for the run log: jobs in the list, new ones, new ones in the field, and jobs closed."""

    listed: int = 0
    new: int = 0
    new_fits: int = 0
    closed: int = 0




def _run_name(bots: Iterable[str], part: str) -> str:
    """The note that keeps the summary of the latest run of these bots."""
    return " ".join(["run", *sorted(bots), *([part] if part else [])])


class Store:
    """Used from one thread only. Each method is one transaction."""

    def __init__(self, url: str, today: date, scope: Scope | None = None, version: str = "",
                 read: Callable[[str, str, str], dict] | None = None) -> None:
        """`version`: of the rules that work out what a description says (reading.VERSION). A job worked out by older
        rules is read again, after the jobs not read at all, since its text is not kept. `read` (reading.read): works
        out each description as it is saved, so that its text is never sent back by the database (see digest)."""
        self.scope = scope or Scope()
        self.version = version
        self.read = read
        self._incoming = False  # whether this connection's table for lists being saved exists (see _ready)
        self.oldest = (today - timedelta(days=self.scope.skip_days)).isoformat() if self.scope.skip_days else ""
        self.today = today
        self.last_save = Saved()
        # No single statement may hang a run: a lock waited on for 2 minutes, or a query over 15, is an error instead.
        self.db = psycopg.connect(url, autocommit=True, row_factory=dict_row, connect_timeout=30, cursor_factory=_Counted)
        self.db.execute("SET lock_timeout = '2min'")
        self.db.execute("SET statement_timeout = '15min'")
        self.db.execute("SET client_min_messages = warning")
        with self.db.transaction():
            self.db.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK + 1,))  # two may start at once
            if self._applied() != _SCHEMA_PRINT:
                self.db.execute("SELECT pg_advisory_xact_lock(%s)", (SAVE_LOCK,))  # no save may be half done meanwhile
                self.db.execute(_SCHEMA)
                self.keep_note("schema", _SCHEMA_PRINT)
        if scope:
            self._mark_titles()
            self._merge_companies()

    def claim(self, team: Iterable[str], every: Iterable[str], part: str = "") -> set[str]:
        """Those of the team's bots that no other run is working with, now claimed for this one. Bots of different
        job boards can work side by side (one GitHub job each); the same bot never twice at once, though each part
        of a bot split in parts ("3/8") works beside the others. A claim ends when the store is closed. `every` is
        the list of all bots, which gives each its lock number."""
        number = {name: n for n, name in enumerate(every)}
        if part:
            k, n = map(int, part.split("/"))
            number = {name: 1000 + x * 64 + k for name, x in number.items()}
        sql = "SELECT pg_try_advisory_lock(%s, %s) AS mine"
        return {name for name in sorted(team) if self.db.execute(sql, (_BOT_LOCKS, number[name])).fetchone()["mine"]}

    def last_began(self, bots: Iterable[str], part: str = "", round_id: str = "") -> float:
        """When the latest run of these bots began, or 0. For a part, the latest of any part of them: the number of
        parts may change from one round to the next (plan.py), while together they read all the boards each time.
        Parts of the same round (`round_id`, GitHub's run) do not count: one may wait for a slot while others are done."""
        whole = _run_name(bots, "")
        row = self.db.execute(
            """SELECT max((value->>'began')::float8) AS began FROM notes
               WHERE (name = %s OR (%s AND name LIKE %s)) AND (%s = '' OR coalesce(value->>'round', '') != %s)""",
            (whole, bool(part), whole + " %/%", round_id, round_id)).fetchone()
        return row["began"] or 0.0

    @contextmanager
    def _writing(self) -> Iterator[None]:
        """A transaction that waits its turn among the writes that touch many jobs (see SAVE_LOCK)."""
        with self.db.transaction():
            self._turn()
            yield

    @contextmanager
    def _at_once(self) -> Iterator[None]:
        """A transaction sent to the database in one go (a pipeline): all of it done, or none, after one trip across
        the network instead of one for each statement. The results of its statements can be read after the block."""
        try:
            with self.db.pipeline():
                self.db.execute("BEGIN")
                try:
                    yield
                except BaseException:
                    self.db.execute("ROLLBACK")
                    raise
                self.db.execute("COMMIT")
        finally:
            if self.db.info.transaction_status == pq.TransactionStatus.INERROR:  # the database undid it (a deadlock, say)
                self.db.execute("ROLLBACK")

    def _turn(self) -> None:
        """Wait, in a transaction, for its turn among the writes that touch many jobs (see SAVE_LOCK); it lasts until
        the transaction ends."""
        self.db.execute("SELECT pg_advisory_xact_lock(%s)", (SAVE_LOCK,))

    def _mark_titles(self) -> None:
        """When the field changes, look again at every saved job, and read again the lists that depend on titles."""
        scope = self.scope
        wanted = [scope.titles, scope.exclude, scope.locations, scope.workday_searches, scope.workday_quick]
        if self.note("wanted") == wanted:
            return
        with self.db.transaction():
            self.db.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))  # another run may be at the same change
            self.db.execute("SELECT pg_advisory_xact_lock(%s)", (SAVE_LOCK,))  # and the jobs change: wait for saves
            if (before := self.note("wanted")) == wanted:
                return
            changed = [(r["id"], not r["fits"]) for r in self.db.execute("SELECT id, title, fits FROM jobs") if scope.wants(r["title"]) != r["fits"]]
            for fits in (True, False):
                self.db.execute("UPDATE jobs SET fits = %s WHERE id = ANY(%s)", (fits, [i for i, now in changed if now == fits]))
            if not before or before[2:] != wanted[2:]:
                self.db.execute("DELETE FROM reads")
            elif before[0] != wanted[0] or not set(before[1]) <= set(wanted[1]):
                # All jobs on company boards are saved already, whatever their title. The exchange is asked
                # for the titles themselves, so a new one makes a new search.
                self.db.execute("""DELETE FROM reads WHERE origin NOT LIKE 'bot opendata%' AND origin NOT LIKE 'bot nlx%'
                                   AND origin NOT IN (SELECT origin FROM boards WHERE system != 'workday')""")
            self.keep_note("wanted", wanted)

    def _merge_companies(self) -> None:
        """When the rule for telling companies apart changes, go through all that are saved."""
        rule = [sorted(core._LEGAL), *(inspect.getsource(f) for f in (core.company_words, company_key, neatness))]
        if self.note("companies") == rule:
            return
        with self.db.transaction():
            self.db.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))  # another run may be at the same change
            self.db.execute("SELECT pg_advisory_xact_lock(%s)", (SAVE_LOCK,))  # and the jobs change: wait for saves
            if self.note("companies") == rule:
                return
            alike: dict[str, list[dict]] = defaultdict(list)
            for row in self.db.execute("SELECT id, name FROM companies ORDER BY id"):
                alike[company_key(row["name"])].append(row)
            best = {key: max(rows, key=lambda r: neatness(r["name"])) for key, rows in alike.items()}
            others = [(r["id"], best[key]["id"]) for key, rows in alike.items() for r in rows if r is not best[key]]
            lists = [i for i, _ in others], [i for _, i in others]
            self.db.execute("UPDATE jobs SET company_id = x.best FROM unnest(%s::int[], %s::int[]) x(id, best) WHERE company_id = x.id", lists)
            self.db.execute("DELETE FROM companies WHERE id = ANY(%s)", (lists[0],))
            self.db.execute("UPDATE companies SET key = 'old ' || id")  # a key may pass from one to another
            self.db.execute("UPDATE companies SET key = x.key FROM unnest(%s::int[], %s::text[]) x(id, key) WHERE companies.id = x.id",
                            ([r["id"] for r in best.values()], list(best)))
            self.keep_note("companies", rule)

    def _company_ids(self, names: set[str], renames: list[tuple[int, str]] | None = None) -> dict[str, int]:
        """The company that each name stands for. New ones are added, and a neater spelling replaces a name: at once,
        or, given `renames`, later, by the caller (_rename), in its turn to change jobs."""
        spelled = {name: " ".join(html.unescape(_clean(name)).split()) for name in names}
        best: dict[str, str] = {}
        for name in sorted(spelled.values()):
            if (key := company_key(name)) not in best or neatness(name) > neatness(best[key]):
                best[key] = name
        known = {r["key"]: r for r in self.db.execute("SELECT id, name, key FROM companies WHERE key = ANY(%s)", (list(best),))}
        ids = {key: r["id"] for key, r in known.items()}
        if new := [key for key in best if key not in known]:
            # Another run may add the same company meanwhile: then its row is taken.
            self.db.execute("INSERT INTO companies (name, key) SELECT * FROM unnest(%s::text[], %s::text[]) ORDER BY 2 ON CONFLICT (key) DO NOTHING",
                            ([best[k] for k in new], new))
            ids |= {r["key"]: r["id"] for r in self.db.execute("SELECT id, key FROM companies WHERE key = ANY(%s)", (new,))}
        for key, row in known.items():
            if neatness(best[key]) > neatness(row["name"]):
                if renames is None:
                    self._rename(row["id"], best[key])
                else:
                    renames.append((row["id"], best[key]))
        return {name: ids[company_key(tidy)] for name, tidy in spelled.items()}

    def _rename(self, company: int, name: str) -> None:
        """Give a company a neater name; the portal sees its jobs as changed."""
        self.db.execute("UPDATE companies SET name = %s WHERE id = %s", (name, company))
        self.db.execute("UPDATE jobs SET changed = extract(epoch FROM clock_timestamp()) WHERE company_id = %s AND fits", (company,))

    def close(self) -> None:
        self.db.close()

    def _applied(self) -> object:
        """The fingerprint of the layout that the database has, if any (see _SCHEMA_PRINT)."""
        if self.db.execute("SELECT to_regclass('notes') IS NOT NULL AS made").fetchone()["made"]:
            return self.note("schema")
        return None

    def note(self, name: str, default: object = None) -> object:
        """Something remembered between runs."""
        row = self.db.execute("SELECT value FROM notes WHERE name = %s", (name,)).fetchone()
        return row["value"] if row else default

    def keep_note(self, name: str, value: object) -> None:
        self.db.execute("INSERT INTO notes VALUES (%s, %s) ON CONFLICT (name) DO UPDATE SET value = excluded.value", (name, Jsonb(value)))

    def keep_run(self, bots: Iterable[str], summary: dict, part: str = "") -> None:
        """Keep this run's summary, and make last_run (which the portal reads) the sum of the latest run of each set
        of bots: the latest end, the problems of all, and the totals as they are now."""
        with self.db.transaction():
            self.db.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK,))
            self.keep_note(_run_name(bots, part), summary)
            # Sets of bots that have not run for two days (a changed schedule) no longer count.
            runs = [r["value"] for r in self.db.execute("SELECT value FROM notes WHERE name LIKE 'run %%'")
                    if r["value"]["ended"] > time.time() - 2 * DAY]
            self.keep_note("last_run", {
                "began": max(r["began"] for r in runs), "ended": max(r["ended"] for r in runs),
                "problems": list(dict.fromkeys(p for r in runs for p in r["problems"])), "places": summary["places"]})

    def keep_log(self, bots: Iterable[str], part: str, began: float, outcome: str, stats: dict) -> None:
        """Add a run to the run log, and forget runs older than LOG_DAYS."""
        self.db.execute("INSERT INTO run_log (bots, part, began, ended, outcome, stats) VALUES (%s, %s, %s, %s, %s, %s)",
                        (" ".join(sorted(bots)), part, began, time.time(), outcome, Jsonb(stats)))
        self.db.execute("DELETE FROM run_log WHERE began < %s", (time.time() - LOG_DAYS * DAY,))

    def run_log(self, days: float) -> list[dict]:
        """The runs of the last few days, oldest first."""
        return self.db.execute("SELECT * FROM run_log WHERE began > %s ORDER BY began", (time.time() - days * DAY,)).fetchall()

    def durations(self) -> list[dict]:
        """How long the latest finished runs of each bot (or part) took, the newest first, with how many of its boards
        were due and how many it read (a run that ran out of time read fewer). A few small rows for each bot."""
        return self.db.execute(
            """SELECT bots, part, seconds, due, read FROM (
                   SELECT bots, part, ended - began AS seconds, (stats->'places'->bots->>'due')::float8 AS due,
                          (stats->'places'->bots->>'read')::float8 AS read, row_number() OVER (PARTITION BY bots ORDER BY began DESC) AS n
                   FROM run_log WHERE outcome = 'done' AND began > %s) x
               WHERE n <= 40 ORDER BY bots, n""", (time.time() - 14 * DAY,)).fetchall()

    def last_runs(self) -> dict[str, float]:
        """When the latest run of each bot began, of any of its parts (from the run summaries)."""
        began: dict[str, float] = {}
        for r in self.db.execute("SELECT name, (value->>'began')::float8 AS began FROM notes WHERE name LIKE 'run %%'"):
            for bot in r["name"].split()[1:]:
                if "/" not in bot:
                    began[bot] = max(began.get(bot, 0.0), r["began"] or 0.0)
        return began

    def awake_hours(self, since: float) -> float:
        """Hours the database was kept awake by the bots since then, by the run log: the time covered by their runs,
        each with the 5 minutes after it that Neon waits before it lets the database sleep."""
        row = self.db.execute(
            """WITH s AS (SELECT began, ended + 300 AS ended FROM run_log WHERE ended > %s),
                    g AS (SELECT began, ended, CASE WHEN began > max(ended) OVER (ORDER BY began, ended ROWS BETWEEN UNBOUNDED PRECEDING
                                                                                  AND 1 PRECEDING) THEN 1 ELSE 0 END AS new FROM s),
                    i AS (SELECT began, ended, sum(new) OVER (ORDER BY began, ended) AS island FROM g)
               SELECT coalesce(sum(e - b), 0) / 3600 AS hours FROM (SELECT min(began) AS b, max(ended) AS e FROM i GROUP BY island) x""",
            (since,)).fetchone()
        return float(row["hours"])

    def bytes_sent(self, since: float) -> float:
        """Bytes the database sent the bots since then, about, by the run log."""
        row = self.db.execute("SELECT coalesce(sum((stats->>'db_bytes')::float8), 0) AS b FROM run_log WHERE began > %s", (since,)).fetchone()
        return float(row["b"])

    def round_costs(self) -> list[dict]:
        """For the latest rounds (GitHub runs), the bytes the database sent and how long they took, the newest first."""
        return self.db.execute(
            """SELECT stats->'github'->>'run' AS round, sum((stats->>'db_bytes')::float8) AS bytes, max(ended) - min(began) AS seconds
               FROM run_log WHERE began > %s AND coalesce(stats->'github'->>'run', '') != '' AND outcome = 'done'
               GROUP BY 1 ORDER BY max(ended) DESC LIMIT 10""", (time.time() - 14 * DAY,)).fetchall()

    def turns(self, systems: Iterable[str]) -> dict[str, dict]:
        """How far each system's boards are in their turns: known, never read, read in the last 4 and 24 hours, and how
        many hours ago the longest unread was read."""
        rows = self.db.execute(
            """SELECT system, count(*) AS known, count(*) FILTER (WHERE r.at IS NULL) AS never,
                      count(*) FILTER (WHERE r.at > %(now)s - 4 * 3600) AS read_4h, count(*) FILTER (WHERE r.at > %(now)s - 86400) AS read_24h,
                      round(((%(now)s - min(r.at)) / 3600)::numeric, 1)::float8 AS oldest_hours
               FROM boards b LEFT JOIN reads r USING (origin) WHERE system = ANY(%(systems)s) GROUP BY system""",
            {"now": time.time(), "systems": list(systems)})
        return {r.pop("system"): r for r in rows}

    def forget_old(self) -> int:
        """Delete jobs past the age limit. Says how many. One without a date is past it once first seen that long ago."""
        if not self.oldest:
            return 0
        noon = time.mktime(date.fromisoformat(self.oldest).timetuple())
        old = "CASE WHEN posted = '' THEN first_seen < %s ELSE left(posted, 10) < %s END"
        with self._writing():
            # Lists that give no dates would otherwise bring these back as new jobs.
            self.db.execute(f"INSERT INTO too_old SELECT job_url, %s FROM jobs WHERE posted = '' AND {old} ON CONFLICT DO NOTHING",
                            (self.today.isoformat(), noon, self.oldest))
            return self.db.execute(f"DELETE FROM jobs WHERE {old}", (noon, self.oldest)).rowcount

    def forget_gone(self) -> int:
        """Delete jobs not seen for GONE_DAYS though their list has been read since: taken down. Says how many. A job
        whose list has not been read since (a site that stopped answering) is kept until its age limit."""
        with self._writing():
            return self.db.execute(
                """DELETE FROM jobs j USING reads r
                   WHERE r.origin = j.origin AND j.last_seen < %s AND r.at > j.last_seen + 3600""",
                (time.time() - GONE_DAYS * DAY,)).rowcount

    # Which lists to read.

    def last_read(self, origin: str) -> Read:
        row = self.db.execute("SELECT at, back_at, tag FROM reads WHERE origin = %s", (origin,)).fetchone()
        return Read(**row) if row else Read()

    def boards_read(self) -> frozenset[str]:
        """The company boards that have been read directly."""
        return frozenset(r["origin"] for r in self.db.execute("SELECT origin FROM boards JOIN reads USING (origin)"))

    def add_leads(self, leads: Iterable[Lead]) -> None:
        # One statement may not touch the same row twice.
        one: dict[str, Lead] = {}
        for x in leads:
            if (old := one.get(x.origin)) is None or (x.interest, x.seen, bool(x.company)) > (old.interest, old.seen, bool(old.company)):
                one[x.origin] = x
        if not one:
            return
        # An upsert locks every row it meets, even one it leaves as it is: two bots' lists name many of the same boards,
        # so each waits its turn and goes through them in the same order. Otherwise each may hold a row the other needs.
        rows = sorted((x.origin, x.board.system, x.board.slug, x.board.host, _clean(x.company), x.interest, float(x.seen)) for x in one.values())
        with self._writing():
            self.db.execute(
                """INSERT INTO boards (origin, system, slug, host, company, interest, seen)
                   SELECT * FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::int[], %s::float8[]) ORDER BY 1
                   ON CONFLICT (origin) DO UPDATE SET interest = greatest(boards.interest, excluded.interest), seen = greatest(boards.seen, excluded.seen),
                       company = CASE WHEN boards.company = '' THEN excluded.company ELSE boards.company END
                   WHERE excluded.interest > boards.interest OR excluded.seen > boards.seen OR (boards.company = '' AND excluded.company != '')""",
                [list(column) for column in zip(*rows, strict=True)],
            )

    def leads(self, system: str, part: Part = WHOLE, origins: Iterable[str] | None = None) -> list[Lead]:
        """The boards of one system to read now, in strict turns: the never read first (most promising first), then
        the longest unread. A board comes up again only once every other board of its system has been read since,
        and a run that cannot read them all leaves the rest at the front for the next one. Those read within the
        hour are left out. Only this part's boards, or only these (`origins`): the database picks them."""
        where, values = part.where("b.origin")
        chosen = None if origins is None else list(origins)
        rows = self.db.execute(
            f"""SELECT b.slug, b.host, b.company, b.interest, b.seen, r.at, r.tag FROM boards b LEFT JOIN reads r USING (origin)
                WHERE b.system = %s AND (r.at IS NULL OR r.at < %s) AND {where} AND (%s::text[] IS NULL OR b.origin = ANY(%s::text[]))
                ORDER BY r.at NULLS FIRST, b.interest DESC, b.origin""",
            [system, time.time() - AGAIN, *values, chosen, chosen],
        )
        return [Lead(Board(system, r["slug"], r["host"]), r["company"], r["interest"], r["seen"], r["tag"] or "", r["at"] or 0) for r in rows]

    def boards_by_company(self, systems: Iterable[str]) -> dict[tuple[str, str], Board]:
        """The known boards of these systems, by system and the key of their company's name."""
        rows = self.db.execute("SELECT system, slug, host, company FROM boards WHERE system = ANY(%s) AND company != ''", (list(systems),))
        return {(r["system"], name_key(r["company"])): Board(r["system"], r["slug"], r["host"]) for r in rows}

    def one_job_each(self, source: str, address: str) -> list[Job]:
        """An open job of each company that has some from this source at this address, those with jobs in the field
        first. Which of a company's jobs is chance, so that one whose page does not help is not the one tried every time."""
        return self._jobs("""jobs.id IN (SELECT DISTINCT ON (company_id) id FROM jobs
                                          WHERE source = %s AND starts_with(job_url, %s) AND closed IS NULL
                                          ORDER BY company_id, fits DESC, random())
                             ORDER BY fits DESC, random()""", source, address, every=True)

    def size(self) -> int:
        """How many bytes the database takes up."""
        return self.db.execute("SELECT pg_database_size(current_database()) AS n").fetchone()["n"]

    def limit(self) -> int:
        """How many bytes the database may take, as Neon sets it for the plan (1 GB on the free plan since October
        2026), or 0 where no limit is set."""
        n = self.db.execute("SELECT pg_size_bytes(current_setting('neon.max_cluster_size', true)) AS n").fetchone()["n"]
        return max(n or 0, 0)

    def companies(self) -> set[str]:
        """Names of the companies whose boards are known."""
        return {name_key(x) for row in self.db.execute("SELECT slug, company FROM boards") for x in row.values()}

    def coverage(self) -> dict[str, tuple[int, int]]:
        """For each hiring system, how many boards are known and how many have been read."""
        rows = self.db.execute("SELECT system, count(*) AS known, count(r.at) AS read FROM boards LEFT JOIN reads r USING (origin) GROUP BY system")
        return {r["system"]: (r["known"], r["read"]) for r in rows}

    # Paid searches.

    def searches_since(self, days: int) -> int:
        """Paid searches made today and on this many days before it."""
        first = (self.today - timedelta(days=days)).isoformat()
        return self.db.execute("SELECT count(*) AS n FROM searches WHERE day >= %s", (first,)).fetchone()["n"]

    def take_search(self, title: str, per_day: int, per_month: int) -> int | None:
        """Record a paid search before it is made, or say None if none is left. Safe if two runs ask at once."""
        with self.db.transaction():
            self.db.execute("LOCK TABLE searches IN EXCLUSIVE MODE")
            if self.searches_since(0) >= per_day or self.searches_since(30) >= per_month:
                return None
            return self.db.execute("INSERT INTO searches (day, title) VALUES (%s, %s) RETURNING id", (self.today.isoformat(), title)).fetchone()["id"]

    def search_found(self, number: int, new: int) -> None:
        self.db.execute("UPDATE searches SET found = %s WHERE id = %s", (new, number))

    def next_searches(self, titles: list[str]) -> list[str]:
        """The titles, those never searched for or longest ago first."""
        last = {r["title"]: r["day"] for r in self.db.execute("SELECT title, max(day) AS day FROM searches GROUP BY title")}
        return sorted(titles, key=lambda t: last.get(t, ""))

    # Jobs.

    def save(self, origin: str, found: Found, back: bool = True) -> int:
        """Add new jobs, note the known ones as still open, and close those that are gone. Says how many are new.

        `back` tells that the list was read all the way back to the age limit.
        """
        now, before = time.time(), self.last_read(origin)
        self.last_save = Saved()
        # A list that gives no dates: what it did not have last time was posted since then.
        since = date.fromtimestamp(before.at).isoformat() if before.at else ""
        # Bots that work side by side may lock the same jobs or companies in a different order. Postgres then
        # undoes one of the saves whole (DeadlockDetected), so it is simply made again, after a short random wait.
        for tried in range(1, _TRIES + 1):
            try:
                return self._save(origin, found, back, now, before, since)
            except psycopg.errors.DeadlockDetected:
                if tried == _TRIES:
                    raise
                time.sleep(random.uniform(1, 5) * tried)
        raise AssertionError("not reached")

    def _save(self, origin: str, found: Found, back: bool, now: float, before: Read, since: str) -> int:
        """`save`. The list is first made ready in a table of this connection's own (incoming), while other runs save
        theirs. Then what changes jobs is one transaction, all of it saved or none, sent to the database in one go
        (a pipeline): every bot of every job waits for the same turn to change jobs (SAVE_LOCK), so a turn must last
        only as long as the database takes to run it, not the trips across the network between its statements."""
        listed = None if found.jobs is None else [j for j in found.jobs if self.scope.covers(j.location)]
        close = found.complete and found.full
        ready = self._ready(listed, now) if listed is not None and (listed or close) else None
        if ready is None and not found.full and not found.complete:
            return 0
        one, renames = ready or ({}, [])
        values = {"origin": origin, "now": now, "since": since, "oldest": self.oldest, "again": _SEEN_AGAIN, "version": self.version}
        counted = closing = None
        with self._at_once():
            self._turn()
            for company, name in renames:
                self._rename(company, name)
            if listed is None:
                if found.full:
                    self.db.execute("UPDATE jobs SET last_seen = %s WHERE origin = %s AND closed IS NULL AND last_seen < %s",
                                    (now, origin, now - _SEEN_AGAIN))
            elif ready is not None:
                # An employer's own date shows that a list had it wrong.
                self.db.execute("DELETE FROM jobs USING incoming i WHERE i.old AND i.sure AND md5(jobs.job_url)::uuid = i.key")
                self.db.execute("UPDATE jobs SET last_seen = i.seen, closed = NULL FROM incoming i WHERE i.old AND md5(jobs.job_url)::uuid = i.key")
                # A job keeps its first date, and its place once the description has been read.
                counted = self.db.execute(
            """WITH saved AS (
                INSERT INTO jobs (job_url, title, company_id, location, posted, posted_at, fits, apply_url, source, origin, detail_url, description,
                                  first_seen, last_seen, reading, reading_version)
                SELECT * FROM (
                    SELECT i.job_url, i.title, i.company_id, i.location,
                           CASE WHEN i.posted = '' AND k.job_url IS NULL THEN %(since)s ELSE i.posted END AS posted, i.posted_at,
                           i.fits, i.apply_url, i.source, %(origin)s, i.detail_url, CASE WHEN i.reading IS NULL THEN i.description ELSE '' END,
                           %(now)s::float8, i.seen, i.reading::jsonb, CASE WHEN i.reading IS NOT NULL THEN %(version)s END
                    FROM incoming i LEFT JOIN jobs k ON md5(k.job_url)::uuid = i.key WHERE NOT i.old ORDER BY i.key) x
                WHERE posted = '' OR left(posted, 10) >= %(oldest)s
                ON CONFLICT ((md5(job_url)::uuid)) DO UPDATE SET title = excluded.title, fits = excluded.fits,
                    company_id = CASE WHEN jobs.description IS NULL THEN excluded.company_id ELSE jobs.company_id END,
                    location = CASE WHEN jobs.description IS NULL AND excluded.location != '' THEN excluded.location ELSE jobs.location END,
                    posted = CASE WHEN jobs.posted = '' OR (jobs.posted_at IS NULL AND excluded.posted_at IS NOT NULL)
                             THEN excluded.posted ELSE jobs.posted END,
                    posted_at = coalesce(jobs.posted_at, excluded.posted_at),
                    description = CASE WHEN jobs.reading_version = %(version)s THEN jobs.description  -- worked out already
                                       WHEN excluded.reading IS NOT NULL AND coalesce(jobs.description, '') = '' THEN ''  -- just now
                                       ELSE coalesce(nullif(jobs.description, ''), excluded.description, jobs.description) END,
                    reading = CASE WHEN jobs.reading_version IS DISTINCT FROM %(version)s AND excluded.reading IS NOT NULL
                                        AND coalesce(jobs.description, '') = '' THEN excluded.reading ELSE jobs.reading END,
                    reading_version = CASE WHEN jobs.reading_version IS DISTINCT FROM %(version)s AND excluded.reading IS NOT NULL
                                           AND coalesce(jobs.description, '') = '' THEN excluded.reading_version ELSE jobs.reading_version END,
                    apply_url = excluded.apply_url, origin = excluded.origin, detail_url = excluded.detail_url,
                    closed = CASE WHEN excluded.last_seen > jobs.last_seen THEN NULL ELSE jobs.closed END,
                    last_seen = greatest(jobs.last_seen, excluded.last_seen)
                WHERE excluded.last_seen > jobs.last_seen + %(again)s OR (jobs.closed IS NOT NULL AND excluded.last_seen > jobs.last_seen)
                   OR (jobs.title, jobs.fits, jobs.origin, jobs.apply_url, jobs.detail_url)
                      IS DISTINCT FROM (excluded.title, excluded.fits, excluded.origin, excluded.apply_url, excluded.detail_url)
                   OR (jobs.posted_at IS NULL AND excluded.posted_at IS NOT NULL) OR (jobs.posted = '' AND excluded.posted != '')
                   OR (coalesce(jobs.description, '') = '' AND jobs.reading_version IS DISTINCT FROM %(version)s AND excluded.description IS NOT NULL)
                RETURNING xmax = 0 AS new, fits)
               SELECT count(*) FILTER (WHERE new) AS n, count(*) FILTER (WHERE new AND fits) AS fits FROM saved""",
                    values)
                if close:
                    closing = self.db.execute(
                        """UPDATE jobs SET closed = %s, last_seen = %s WHERE origin = %s AND closed IS NULL
                           AND NOT EXISTS (SELECT 1 FROM incoming i WHERE i.key = md5(jobs.job_url)::uuid)""", (self.today.isoformat(), now, origin))
            if found.complete:
                self.db.execute(
                    """INSERT INTO reads VALUES (%s, %s, %s, %s)
                       ON CONFLICT (origin) DO UPDATE SET at = excluded.at, back_at = excluded.back_at, tag = excluded.tag""",
                    (origin, now, now if back else before.back_at, found.tag))
        if counted is None:
            return 0
        row = counted.fetchone()
        self.last_save = Saved(len(one), row["n"], row["fits"], closing.rowcount if closing else 0)
        return row["n"]

    def _ready(self, jobs: list[Job], now: float) -> tuple[dict[str, Job], list[tuple[int, str]]] | None:
        """Make a list ready to save, in this connection's own table (incoming), without waiting for a turn: each job
        once, past the age limit or not, with its company, and its description worked out (see _work_out). None if
        there is nothing to save. Also the companies to give neater names, in the turn."""
        one: dict[str, Job] = {}
        for j in jobs:
            if j.job_url not in one or j.text or not one[j.job_url].text:
                one[j.job_url] = j
        if not self._incoming:
            self.db.execute("""CREATE TEMP TABLE IF NOT EXISTS incoming (job_url TEXT, title TEXT, company_id INTEGER, location TEXT, posted TEXT,
                               posted_at FLOAT8, fits BOOLEAN, apply_url TEXT, source TEXT, detail_url TEXT, description TEXT, seen FLOAT8,
                               sure BOOLEAN, old BOOLEAN, reading TEXT, key UUID PRIMARY KEY GENERATED ALWAYS AS (md5(job_url)::uuid) STORED)""")
            self._incoming = True
        self.db.execute("TRUNCATE incoming")
        renames: list[tuple[int, str]] = []
        companies = self._company_ids({j.company for j in one.values()}, renames)
        with self.db.cursor().copy("COPY incoming (job_url, title, company_id, location, posted, posted_at, fits, apply_url, source, detail_url, "
                                   "description, seen, sure, old, reading) FROM STDIN") as copy:
            for j in one.values():
                title = _clean(" ".join(html.unescape(j.title).split()))
                day, moment = posted_moment(j.posted, self.today)
                fits = self.scope.wants(title)
                link, apply = _clean(j.job_url), _clean(j.apply_url)
                # Every job's description is worked out (digest), then only what it says is kept: the text of all would
                # make the database many times larger.
                copy.write_row((
                    link, title, companies[j.company], _clean(j.location), day, moment, fits, apply if apply != link else None, j.source,
                    _clean(j.detail_url), _clean(plain(j.text)) if j.text else None, j.seen or now,
                    j.direct and j.seen is None, bool(day) and day[:10] < self.oldest, None))
        # Jobs past the age limit or elsewhere, which are not saved again: the database knows them, no run needs to.
        self.db.execute("DELETE FROM incoming i USING too_old t WHERE t.job_url = i.job_url")
        if self.read:
            self._work_out(one)
        self.db.execute("ANALYZE incoming")
        return one, renames

    def _work_out(self, one: dict[str, Job]) -> None:
        """Work out what the descriptions of a list say, here, for the jobs that need it (new, or worked out by older
        rules): the database sends back only their links, not their text."""
        due = self.db.execute(
            """SELECT i.job_url FROM incoming i LEFT JOIN jobs k ON md5(k.job_url)::uuid = i.key
               WHERE i.description IS NOT NULL AND NOT i.old
                 AND (k.id IS NULL OR (coalesce(k.description, '') = '' AND k.reading_version IS DISTINCT FROM %s))""",
            (self.version,)).fetchall()
        links, readings = [], []
        for r in due:
            j = one[r["job_url"]]
            title = _clean(" ".join(html.unescape(j.title).split()))
            links.append(r["job_url"])
            readings.append(json.dumps(self.read(title, _clean(j.location), _clean(plain(j.text)))))
        if links:
            self.db.execute("UPDATE incoming SET reading = x.reading FROM unnest(%s::text[], %s::text[]) x(link, reading) WHERE job_url = x.link",
                            (links, readings))

    def _jobs(self, where: str, *values: object, every: bool = False) -> list[Job]:
        """Open jobs in the field (every open job with `every`) that meet `where`."""
        rows = self.db.execute(
            f"""SELECT title, companies.name AS company, location, coalesce(apply_url, job_url) AS apply_url, job_url, source, posted, posted_at, detail_url, last_seen
                FROM jobs JOIN companies ON companies.id = company_id WHERE {"" if every else "fits AND "}closed IS NULL AND {where}""", values)
        return [Job(r["title"], r["company"], r["location"], r["apply_url"], r["job_url"], r["source"], r["posted"],
                    posted_at=r["posted_at"], detail_url=r["detail_url"], seen=r["last_seen"]) for r in rows]

    def unread(self, origin: str = "", most: int = UNREAD, part: Part = WHOLE) -> list[Job]:
        """Jobs whose description has not been read, on one list or on all: every job, since the portal filters
        them. The newest first, and at most `most`, so that a run asks for no more than it can get through. Of all
        lists, only this part's jobs.

        Only what working with a posting needs comes back (Neon's free plan sends 5 GB a month): its apply link and
        addresses, not its dates."""
        due = "(description IS NULL OR (description = '' AND reading IS NOT NULL AND reading_version IS DISTINCT FROM %s))"
        where = f"{due} AND origin = %s" if origin else f"{due} AND %s = ''"
        mine, values = part.where("job_url")
        rows = self.db.execute(
            f"""SELECT title, companies.name AS company, location, coalesce(apply_url, job_url) AS apply_url, job_url, source,
                       posted, detail_url
                FROM jobs JOIN companies ON companies.id = company_id
                WHERE closed IS NULL AND {where} AND {mine} ORDER BY description IS NULL DESC, jobs.id DESC LIMIT %s""",
            (self.version, origin, *values, most))
        return [Job(r["title"], r["company"], r["location"], r["apply_url"], r["job_url"], r["source"],
                    r["posted"], detail_url=r["detail_url"]) for r in rows]

    def described(self, job: Job) -> None:
        """Keep a description, and what else the posting told, for good. Reading it also showed that the job is open."""
        day, moment = posted_moment(job.posted, self.today)
        if (day and day[:10] < self.oldest) or not self.scope.covers(job.location):
            with self._at_once():
                self.db.execute("INSERT INTO too_old VALUES (%s, %s) ON CONFLICT DO NOTHING", (job.job_url, self.today.isoformat()))
                self.db.execute(f"DELETE FROM jobs WHERE {_AT}", (job.job_url,))
            return
        renames: list[tuple[int, str]] = []
        company = self._company_ids({job.company}, renames)[job.company]
        text, location = _clean(job.text), _clean(job.location)
        # Worked out here, so that the text never has to come back from the database (see digest).
        reading = json.dumps(self.read(job.title, location, text)) if self.read and text else None
        # One job changes, which needs no turn among the saves; a neater company name changes all its jobs, which does.
        with self._at_once():
            if renames:
                self._turn()
                for company_id, name in renames:
                    self._rename(company_id, name)
            self.db.execute(
                f"""UPDATE jobs SET description = %s, company_id = %s, location = %s, posted = %s, last_seen = %s,
                       posted_at = CASE WHEN posted = %s THEN coalesce(posted_at, %s) ELSE %s END,
                       reading = coalesce(%s::jsonb, reading), reading_version = CASE WHEN %s::text IS NULL THEN reading_version ELSE %s END
                   WHERE {_AT}""",
                ("" if reading else text, company, location, day, time.time(), day, moment, moment, reading, reading, self.version, job.job_url),
            )

    def to_follow(self, sources: Iterable[str], most: int, part: Part = WHOLE) -> list[Job]:
        """Open jobs in the field, from job boards that only pass visitors on, whose employer's page isn't known yet.
        Only this part's."""
        mine, values = part.where("job_url")
        return self._jobs(f"fits AND closed IS NULL AND employer_url IS NULL AND source = ANY(%s) AND {mine} ORDER BY first_seen DESC LIMIT %s",
                          list(sources), *values, most)

    def follow_twins(self, sources: Iterable[str], same: Callable[[str], str]) -> int:
        """Give jobs from these job boards the employer's link when the employer's own board has the same job saved."""
        aggregators = list(core._AGGREGATORS)
        rows = self.db.execute(
            """SELECT a.id, a.title, b.title AS twin, coalesce(b.apply_url, b.job_url) AS link FROM jobs a
               JOIN jobs b ON b.company_id = a.company_id AND b.closed IS NULL AND NOT b.source LIKE ANY(%s)
               WHERE a.fits AND a.closed IS NULL AND a.employer_url IS NULL AND a.source = ANY(%s) ORDER BY b.last_seen DESC""",
            ([f"{s}%" for s in aggregators], list(sources))).fetchall()
        found: dict[int, str] = {}
        for r in rows:
            if r["id"] not in found and same(r["title"]) == same(r["twin"]):
                found[r["id"]] = r["link"]
        if found:
            with self._writing():
                self.db.execute("UPDATE jobs SET employer_url = x.link FROM unnest(%s::bigint[], %s::text[]) x(id, link) WHERE jobs.id = x.id",
                                (list(found), [_clean(v) for v in found.values()]))
        return len(found)

    def known_boards(self, company: str) -> list[tuple[str, str, str]]:
        """(system, slug, host) of the boards already found for a company of this name (read once per run)."""
        if getattr(self, "_boards_by_name", None) is None:
            self._boards_by_name: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
            for r in self.db.execute("SELECT system, slug, host, company FROM boards WHERE company != ''"):
                self._boards_by_name[core.name_key(r["company"])].append((r["system"], r["slug"], r["host"] or ""))
        return self._boards_by_name.get(core.name_key(company), []) if core.name_key(company) else []

    def followed(self, job: Job, link: str) -> None:
        """Keep the employer's own page for the job ('' if there is none), so that it is looked for only once."""
        self.db.execute(f"UPDATE jobs SET employer_url = %s WHERE {_AT}", (_clean(link), job.job_url))

    def not_direct(self, job: Job) -> None:
        """The job's link ends on another job site's page, not the employer's own application: it goes, for good."""
        with self._at_once():
            self.db.execute("INSERT INTO too_old VALUES (%s, %s) ON CONFLICT DO NOTHING", (job.job_url, self.today.isoformat()))
            self.db.execute(f"DELETE FROM jobs WHERE {_AT}", (job.job_url,))

    def unreadable(self, job: Job) -> None:
        """Note that a posting's site does not let bots read it, so that it is not asked again."""
        self.db.execute(f"UPDATE jobs SET description = '' WHERE {_AT}", (job.job_url,))

    def digest(self, read: Callable[[str, str, str], dict], version: str) -> int:
        """Work out what each new description says, then forget its text (description becomes ''): only what it says
        is kept. Jobs worked out by older rules keep those until they close (21 days at most). A store given `read`
        works out descriptions as it saves them; this is left for the text saved without it, by older runs."""
        done = 0
        while True:
            with self.db.transaction():  # rows another run is working out are left to it (SKIP LOCKED)
                rows = self.db.execute(
                    """SELECT id, title, location, description FROM jobs WHERE closed IS NULL AND description != ''
                       ORDER BY id LIMIT 200 FOR UPDATE SKIP LOCKED""").fetchall()
                if not rows:
                    return done
                found = [(json.dumps(read(r["title"], r["location"], r["description"])), r["id"]) for r in rows]
                self.db.execute("UPDATE jobs SET reading = x.reading::jsonb, reading_version = %s, description = '' FROM unnest(%s::text[], %s::bigint[]) x(reading, id) WHERE jobs.id = x.id",
                                (version, [f for f, _ in found], [i for _, i in found]))
            done += len(rows)

    # Whether jobs are still open.

    def to_check(self, unsure: Iterable[str], most: int, part: Part = WHOLE) -> list[Job]:
        """Jobs to open once a day: those no list has shown lately, and those from lists that keep closed jobs.
        Only this part's."""
        mine, values = part.where("job_url")
        return self._jobs(f"""(source = ANY(%s) OR last_seen < %s) AND link_day IS DISTINCT FROM %s AND {mine}
                              ORDER BY link_day NULLS FIRST, first_seen DESC LIMIT %s""",
                          list(unsure), time.time() - DAILY, self.today.isoformat(), *values, most)

    def checked(self, job: Job, is_open: bool | None) -> None:
        """Note what opening a posting showed. None means its site would not tell."""
        with self.db.transaction():
            self.db.execute(f"UPDATE jobs SET link_day = %s WHERE {_AT}", (self.today.isoformat(), job.job_url))
            if is_open:
                self.db.execute(f"UPDATE jobs SET last_seen = %s WHERE {_AT}", (time.time(), job.job_url))
            elif is_open is False:
                self.gone(job)

    def gone(self, job: Job) -> None:
        self.db.execute(f"UPDATE jobs SET closed = %s, last_seen = %s WHERE {_AT}", (self.today.isoformat(), time.time(), job.job_url))

    def saved(self) -> dict[str, tuple[int, int]]:
        """For each source, how many jobs are saved and how many of them are in the field."""
        rows = self.db.execute("SELECT source, count(*) AS n, count(*) FILTER (WHERE fits) AS fits FROM jobs GROUP BY source")
        return {r["source"]: (r["n"], r["fits"]) for r in rows}
