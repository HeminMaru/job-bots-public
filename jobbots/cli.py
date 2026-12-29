"""Read every job source that is due and save what it has in the database given by DATABASE_URL."""

from __future__ import annotations

import argparse
import faulthandler
import json
import os
import re
import sys
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path

import psycopg

from .bots import BOARD_BOTS, EVERY, SPLITTABLE, UPKEEP, WHOLE, Part, place_of
from .gather import Run
from . import plan
from .reading import read
from .rules_version import VERSION
from .scope import Scope, load_scope
from .store import GONE_DAYS, Store, received, received_by

HERE = Path(__file__).parent.parent
KEY_FILE = HERE / "serpapi.key"
SAVE_SECONDS = 60  # how often the new descriptions are worked through
_RETRY = 300


def serpapi_key() -> str:
    """The key from the SERPAPI_KEY variable, or from the private file that git ignores. Without one, Google is not searched."""
    key = os.environ.get("SERPAPI_KEY", "")
    if not key and KEY_FILE.exists():
        key = KEY_FILE.read_text(encoding="utf-8")
    return key.strip()


def seconds(text: str) -> int:
    """A time such as 30m, 2h or 1d."""
    if not (m := re.fullmatch(r"(\d+)([mhd])", text)) or int(m[1]) == 0:
        raise argparse.ArgumentTypeError("give a time such as 30m or 2h")
    return int(m[1]) * {"m": 60, "h": 3600, "d": 86_400}[m[2]]


def part(text: str) -> Part:
    """A part such as 3/8: the third of eight runs that share the boards."""
    if not (m := re.fullmatch(r"(\d+)/(\d+)", text)) or not 1 <= int(m[1]) <= int(m[2]) <= 64:
        raise argparse.ArgumentTypeError("give a part such as 3/8")
    return Part(int(m[1]), int(m[2]))


_WRAP_UP = 0.2  # of the time limit, kept by the upkeep for checking links and following them to the employer


def run(url: str, scope: Scope, lines: list[str], team: set[str], within: float = 0, public_log: bool = False,
        part: Part = WHOLE, gap: float = 0) -> int:
    """One run of the team's bots. 0 if it went well, 1 if every site failed, 2 if other runs are at work with all of them.
    `within` seconds from the start (0: no limit): reading stops then, the upkeep's earlier, in time to check links and
    follow them. A few minutes are left over for reads already going and for saving the summary.
    `public_log`: the notes, which name companies and sites, are only counted here (a public repository's logs can be
    read by anyone); they are kept in the database either way (the last_run view).
    `part`: only this share of the boards (see Part). `gap`: nothing is done if these bots began a run more recently.
    Every run, also one that does nothing or fails, goes into the run log (see run_stats and --history)."""
    began_at = time.monotonic()
    step = lambda what: print(f"[{(time.monotonic() - began_at) / 60:4.1f} min] {what}", flush=True)  # noqa: E731
    if within:
        # Last resort: if anything still hangs 5 minutes past the limit, say exactly where and stop, before the
        # job's own cut-off (which would say nothing).
        faulthandler.dump_traceback_later(within + 300, exit=True)
    step("connecting to the database")
    store = Store(url, date.today(), scope, VERSION, read)
    begun, work = time.time(), None
    # With the bytes the database sent this run: Neon's free plan sends 5 GB a month (see plan.py).
    log = lambda outcome, stats=None: store.keep_log(team, str(part), begun, outcome, {**(stats or _github()), "db_bytes": received(), "db_bytes_by": received_by()})  # noqa: E731
    try:
        mine = store.claim(team, EVERY, str(part))
        if busy := team - mine:
            print(f"another run is at work with: {', '.join(sorted(busy))}", file=sys.stderr)
        if not mine:
            log("busy")
            return 2
        team = mine
        if gap and (ago := time.time() - store.last_began(team, str(part), os.environ.get("GITHUB_RUN_ID", ""))) < gap:
            print(f"the last run began {ago / 60:.0f} minutes ago, so this one is not needed", flush=True)
            log("not needed")
            return 0
        if UPKEEP in team and part.number == 1:  # once a round, not by every part
            step("removing old jobs")
            if gone := store.forget_old():
                print(f"{gone:,} jobs older than {scope.skip_days} days deleted")
            if gone := store.forget_gone():
                print(f"{gone:,} jobs taken down (not seen for {GONE_DAYS} days) deleted")
        digest = lambda: store.digest(read, VERSION)  # noqa: E731
        digest()
        work = Run(scope, lines, store, team, serpapi_key(), part)
        end = began_at + within if within else float("inf")
        try:
            # Only the upkeep has work after the reading: the other bots read for all of their time.
            work.crew.deadline = end - within * _WRAP_UP if UPKEEP in team else end
            step("reading the job sites")
            work.start()
            work.crew.run(digest, SAVE_SECONDS)
            work.crew.deadline = end
            if UPKEEP in team:
                step("checking links and following them to the employer")
                work.check()
                work.follow()
                work.crew.run(digest, SAVE_SECONDS)
        finally:
            step("saving")
            work.finish()
        digest()
        faulthandler.cancel_dump_traceback_later()
        notes = list(dict.fromkeys(work.crew.notes))
        if work.crew.dropped:
            notes.append(f"out of time: {work.crew.dropped:,} reads left for the next run")
        totals: dict[str, list[int]] = {}
        for source, counts in store.saved().items():
            place = totals.setdefault(place_of(source), [0, 0])
            place[0], place[1] = place[0] + counts[0], place[1] + counts[1]
        megabytes, limit = store.size() // 2**20, store.limit() // 2**20
        store.keep_run(team, {"round": os.environ.get("GITHUB_RUN_ID", ""), "began": begun, "ended": time.time(), "problems": notes, "places": totals, "megabytes": megabytes}, str(part))
        stats = run_stats(work, store, team, notes, megabytes)
        log("done", stats)
        print_stats(stats)
        for place, (saved, fits) in sorted(totals.items()):
            print(f"{place:24} {saved:8,} saved {fits:6,} in the field")
        if public_log and notes:
            print(f"{len(notes)} notes, kept in the database (last_run, run_log)", file=sys.stderr)
        elif not public_log:
            for note in notes:
                print(f"note: {note}", file=sys.stderr)
        print(f"{sum(n for n, _ in totals.values()):,} jobs saved, after {(time.time() - begun) / 60:.0f} minutes", flush=True)
        print(f"the database takes {megabytes} MB" + (f" of the {limit} its plan allows" if limit else ""), flush=True)
        return 0
    except Exception as error:
        try:  # what was done until then, and the kind of error (its text may hold the database's address)
            stats = run_stats(work, store, team, list(dict.fromkeys(work.crew.notes)), 0) if work else _github()
            log(f"failed: {type(error).__name__}", stats)
        except Exception:  # noqa: BLE001, S110 - the database itself may be what failed; the error below says so
            pass
        raise
    finally:
        store.close()


def _github() -> dict:
    """Which GitHub run this is, and what started it (schedule, workflow_dispatch, ...), where it is one."""
    return {"github": {"run": os.environ.get("GITHUB_RUN_ID", ""), "event": os.environ.get("GITHUB_EVENT_NAME", "")}}


def run_stats(work: Run, store: Store, team: set[str], notes: list[str], megabytes: int) -> dict:
    """What a run did, for the run log. By place (a hiring system, portal, "postings", "checks", "follows"):
    due (boards it meant to read), read, unchanged (the same as last time), failed, refused (a site said: not so
    fast), listed (jobs in the lists it saved), new, new_fits (new and in the field), closed; and of the crew's work
    there, busy_seconds, left (not begun by the time limit) and errors. Then how far each hiring system's boards are in
    their turns (Store.turns), the reads still going at the limit, the notes, and the database's size."""
    places: dict[str, dict] = {name: {k: n for k, n in counts.items() if n} for name, counts in work.tally.items()}
    for name, seconds in work.crew.busy.items():
        places.setdefault(name, {})["busy_seconds"] = round(seconds)
    for name, n in work.crew.left.items():
        places.setdefault(name, {})["left"] = n
    for name, n in work.crew.errors.items():
        places.setdefault(name, {})["errors"] = n
    return {
        **_github(),
        "places": {name: counts for name, counts in places.items() if counts},
        "turns": store.turns(team & set(BOARD_BOTS) or [x for x in places if x in BOARD_BOTS]),
        "left_at_limit": work.crew.dropped - sum(work.crew.left.values()),
        "notes": len(notes),
        "problems": notes[:100],
        "megabytes": megabytes,
    }


_COLUMNS = ("due", "read", "unchanged", "failed", "refused", "new", "new_fits", "closed", "left", "errors")


def print_stats(stats: dict) -> None:
    """A run's counts by place, which name no company or site, so they can go in a public log."""
    print(f"{'place':16}" + "".join(f"{c:>10}" for c in _COLUMNS) + f"{'minutes':>9}")
    for name, counts in sorted(stats["places"].items()):
        print(f"{name:16}" + "".join(f"{counts.get(c, 0):>10,}" for c in _COLUMNS) + f"{counts.get('busy_seconds', 0) / 60:>9.0f}")
    for name, counts in sorted(stats["places"].items()):  # postings, checks, follows: counted their own way
        if other := {k: n for k, n in counts.items() if k not in (*_COLUMNS, "busy_seconds", "listed")}:
            print(f"{name:16} " + ", ".join(f"{k} {n:,}" for k, n in sorted(other.items())))
    for system, t in sorted(stats["turns"].items()):
        print(f"{system:16} {t['known']:,} boards: {t['never']:,} never read, {t['read_4h']:,} read in 4 hours, "
              f"{t['read_24h']:,} in 24 hours, the longest unread {t['oldest_hours'] or 0:.0f} hours ago")


def plan_round(url: str, sleep: Callable[[float], None] = time.sleep) -> None:
    """The next round, for GitHub (plan.py), as lines for $GITHUB_OUTPUT: matrix= (its jobs) and count= (how many;
    0 for none now). A round due within plan.LONGEST_WAIT is waited for, away from the database, which can sleep
    meanwhile. Every plan goes into the run log, as the "plan" bot."""
    began = time.time()
    try:
        store = Store(url, date.today())
    except (psycopg.Error, ValueError) as error:
        _planned([], f"no round: the database cannot be reached ({type(error).__name__})")
        return
    try:
        usage = plan.month_usage(store, began)
        gap = usage.gap()
        last = float((store.note("round") or {}).get("began", 0))
        wait = 0.0 if gap is None else max(0.0, last + gap * 60 - began)
        facts = {**_github(), "gap_minutes": gap and round(gap), "wait_minutes": round(wait / 60), "usage": usage.__dict__}
        if gap is None or wait > plan.LONGEST_WAIT * 60:
            why = ("no round: this month's database allowance is used up" if gap is None else
                   f"no round: the next is due in {wait / 3600:.1f} hours, so that the month's database allowance lasts")
            store.keep_log({"plan"}, "", began, "waiting", {**facts, "db_bytes": received()})
            _planned([], why)
            return
        runs, last_runs = store.durations(), store.last_runs()
    finally:
        store.close()
    if wait:
        print(f"the round is due in {wait / 60:.0f} minutes; waiting for it", file=sys.stderr, flush=True)
        sleep(wait)
    start = time.time()
    due = plan.due(last_runs, start)
    jobs, minutes = plan.matrix({bot: m for bot, m in plan.expected(runs).items() if bot in due})
    store = Store(url, date.today())
    try:
        store.keep_note("round", {"began": start, "jobs": len(jobs), "expected_minutes": round(minutes), **_github()})
        # From the round's start, not the plan's: the database slept while the plan waited (see Store.awake_hours).
        store.keep_log({"plan"}, "", start, "round", {**facts, "jobs": len(jobs), "expected_minutes": round(minutes), "db_bytes": received()})
    finally:
        store.close()
    _planned(jobs, f"a round of {len(jobs)} jobs, expected to take {minutes:.0f} minutes; rounds start {gap:.0f} minutes apart or more")


def _planned(jobs: list[dict[str, str]], why: str) -> None:
    """Print a plan for GitHub's outputs, and why, for people. With no jobs, a matrix GitHub accepts (for a job it skips)."""
    print(why, file=sys.stderr, flush=True)
    print(f"matrix={json.dumps({'include': jobs or [{'bot': 'none'}]})}")
    print(f"count={len(jobs)}", flush=True)


def keep_usage(url: str, figures: str) -> None:
    """Keep this month's use of the database as Neon shows it (data transfer in bytes, compute in CU-seconds), so that
    the plan counts on from there instead of guessing what the run log does not see."""
    sent, compute = (float(x) for x in figures.split(","))
    store = Store(url, date.today())
    try:
        now = time.time()
        store.keep_note("neon_usage", {"month": time.strftime("%Y-%m", time.gmtime(now)), "at": now, "bytes": sent, "cu_hours": compute / 3600})
    finally:
        store.close()
    print(f"kept: {sent / 1e9:.2f} GB sent and {compute / 3600:.1f} CU-hours used this month")


def history(url: str, days: float) -> None:
    """The run log of the last few days, by bot: how often each ran, did nothing or failed, how long it read, and
    what it found. Then how far each system's boards were in their turns at its latest run."""
    store = Store(url, date.today())
    try:
        runs = store.run_log(days)
    finally:
        store.close()
    if not runs:
        print(f"no runs in the last {days:g} days")
        return
    by: dict[str, list[dict]] = {}
    for r in runs:
        by.setdefault(" ".join(filter(None, (r["bots"], r["part"]))), []).append(r)
    print(f"the last {days:g} days, {len(runs):,} runs")
    print(f"{'bot':20}{'done':>6}{'skipped':>8}{'busy':>6}{'failed':>7}{'avg min':>8}{'read':>9}{'refused':>8}{'left':>8}{'new':>8}{'new fits':>9}")
    for name, rs in sorted(by.items()):
        done = [r for r in rs if r["outcome"] == "done"]
        total = lambda what: sum(c.get(what, 0) for r in done for c in r["stats"].get("places", {}).values())  # noqa: E731
        minutes = sum(r["ended"] - r["began"] for r in done) / 60 / max(len(done), 1)
        if name == "plan":  # the rounds planned, and the times it found none due
            waits = sum(r["outcome"] == "waiting" for r in rs)
            print(f"{name:20}{len(rs) - waits:>6}{waits:>8}   (rounds planned; skipped: none due yet)")
            continue
        print(f"{name:20}{len(done):>6}{sum(r['outcome'] == 'not needed' for r in rs):>8}{sum(r['outcome'] == 'busy' for r in rs):>6}"
              f"{sum(r['outcome'].startswith('failed') for r in rs):>7}{minutes:>8.0f}{total('read'):>9,}{total('refused'):>8,}"
              f"{total('left'):>8,}{total('new'):>8,}{total('new_fits'):>9,}")
    failures = [r for r in runs if r["outcome"].startswith("failed")]
    for r in failures[-10:]:
        print(f"failed {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['began']))} {r['bots']} {r['part']}: {r['outcome'][8:]}")
    latest: dict[str, dict] = {}
    for r in runs:
        latest.update(r["stats"].get("turns", {}))
    for system, t in sorted(latest.items()):
        print(f"{system:16} {t['known']:,} boards: {t['never']:,} never read, {t['read_24h']:,} read in 24 hours, "
              f"the longest unread {t['oldest_hours'] or 0:.0f} hours ago")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jobbots", description=__doc__)
    parser.add_argument("--within", type=seconds, default=0, metavar="TIME", help="finish each run within this long, such as 50m; what is left waits for the next run")
    parser.add_argument("--every", type=seconds, metavar="TIME", help="keep running, and start again this long after each start, such as 2h")
    parser.add_argument("--bot", action="append", choices=EVERY, metavar="NAME", help=f"run only this bot; repeat for several: {', '.join(EVERY)}")
    parser.add_argument("--part", type=part, default=WHOLE, metavar="K/N", help="do only the K-th of N shares of the work, such as 3/8, "
                        "while other runs do the others (hiring systems, portals and the upkeep only)")
    parser.add_argument("--gap", type=seconds, default=0, metavar="TIME", help="do nothing if the same bots began a run less than this long ago, "
                        "such as 3h45m; for a schedule that tries more often than it needs to, so that a skipped turn is made up soon")
    parser.add_argument("--plan", action="store_true", help="plan the next round for GitHub (when it is due, its jobs the longest first, the "
                        "longest in parts), print it as lines for $GITHUB_OUTPUT and stop")
    parser.add_argument("--neon-usage", metavar="BYTES,CU_SECONDS", help="keep this month's data transfer and compute as Neon shows them "
                        "(neon projects get), for the plan, and stop")
    parser.add_argument("--history", type=float, metavar="DAYS", help="show the run log of the last DAYS days and stop")
    parser.add_argument("--public-log", action="store_true", help="name no company or site in the log, only count the notes (for a public repository)")
    parser.add_argument("--scope", type=Path, default=HERE / "bots.toml", help="what to look for (default: bots.toml)")
    parser.add_argument("-c", "--companies", type=Path, default=HERE / "companies.txt", help="company names and careers pages (default: companies.txt)")
    args = parser.parse_args(argv)
    url = os.environ.get("DATABASE_URL", "")
    if args.plan:
        plan_round(url)
        return 0
    if not url:
        parser.error("set DATABASE_URL to the address of the Postgres database")
    if args.neon_usage:
        keep_usage(url, args.neon_usage)
        return 0
    if args.history:
        history(url, args.history)
        return 0
    scope = load_scope(args.scope)
    text = args.companies.read_text(encoding="utf-8") if args.companies.exists() else ""
    lines = [s for x in text.splitlines() if (s := x.strip()) and not s.startswith("#")]
    team = set(args.bot or EVERY)
    if args.part.of > 1 and not team <= set(SPLITTABLE):
        parser.error("--part shares boards, postings or searches: give only --bot names of hiring systems, portals, or upkeep")
    while True:
        begun = time.time()
        try:
            code = run(url, scope, lines, team, args.within, args.public_log, args.part, args.gap)
        except psycopg.OperationalError as error:
            # The address holds a password, so only the kind of trouble is told.
            print(f"the database cannot be reached ({type(error).__name__})", file=sys.stderr, flush=True)
            code = 1
        if not args.every:
            return code
        # No connection is held meanwhile, so that a database that sleeps when idle can do so.
        time.sleep(max(begun + args.every - time.time(), _RETRY if code else 60))
