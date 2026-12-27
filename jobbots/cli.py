"""Read every job source that is due and save what it has in the database given by DATABASE_URL."""

from __future__ import annotations

import argparse
import faulthandler
import os
import re
import sys
import time
from datetime import date
from pathlib import Path

import psycopg

from .bots import BOARD_BOTS, EVERY, UPKEEP, WHOLE, Part, place_of
from .gather import Run
from .reading import VERSION, read
from .scope import Scope, load_scope
from .store import GONE_DAYS, Store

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
    `part`: only this share of the boards (see Part). `gap`: nothing is done if these bots began a run more recently."""
    began_at = time.monotonic()
    step = lambda what: print(f"[{(time.monotonic() - began_at) / 60:4.1f} min] {what}", flush=True)  # noqa: E731
    if within:
        # Last resort: if anything still hangs 5 minutes past the limit, say exactly where and stop, before the
        # job's own cut-off (which would say nothing).
        faulthandler.dump_traceback_later(within + 300, exit=True)
    step("connecting to the database")
    store = Store(url, date.today(), scope, VERSION)
    try:
        mine = store.claim(team, EVERY, str(part))
        if busy := team - mine:
            print(f"another run is at work with: {', '.join(sorted(busy))}", file=sys.stderr)
        if not mine:
            return 2
        team = mine
        if gap and (ago := time.time() - store.last_began(team, str(part))) < gap:
            print(f"the last run began {ago / 60:.0f} minutes ago, so this one is not needed", flush=True)
            return 0
        begun = time.time()
        if UPKEEP in team:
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
        store.keep_run(team, {"began": begun, "ended": time.time(), "problems": notes, "places": totals, "megabytes": megabytes}, str(part))
        for place, (saved, fits) in sorted(totals.items()):
            print(f"{place:24} {saved:8,} saved {fits:6,} in the field")
        if public_log and notes:
            print(f"{len(notes)} notes, kept in the database (last_run)", file=sys.stderr)
        elif not public_log:
            for note in notes:
                print(f"note: {note}", file=sys.stderr)
        print(f"{sum(n for n, _ in totals.values()):,} jobs saved, after {(time.time() - begun) / 60:.0f} minutes", flush=True)
        print(f"the database takes {megabytes} MB" + (f" of the {limit} its plan allows" if limit else ""), flush=True)
        return 0
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jobbots", description=__doc__)
    parser.add_argument("--within", type=seconds, default=0, metavar="TIME", help="finish each run within this long, such as 50m; what is left waits for the next run")
    parser.add_argument("--every", type=seconds, metavar="TIME", help="keep running, and start again this long after each start, such as 2h")
    parser.add_argument("--bot", action="append", choices=EVERY, metavar="NAME", help=f"run only this bot; repeat for several: {', '.join(EVERY)}")
    parser.add_argument("--part", type=part, default=WHOLE, metavar="K/N", help="read only the K-th of N shares of the boards, such as 3/8, "
                        "while other runs read the others (company-board bots only)")
    parser.add_argument("--gap", type=seconds, default=0, metavar="TIME", help="do nothing if the same bots began a run less than this long ago, "
                        "such as 3h45m; for a schedule that tries more often than it needs to, so that a skipped turn is made up soon")
    parser.add_argument("--public-log", action="store_true", help="name no company or site in the log, only count the notes (for a public repository)")
    parser.add_argument("--scope", type=Path, default=HERE / "bots.toml", help="what to look for (default: bots.toml)")
    parser.add_argument("-c", "--companies", type=Path, default=HERE / "companies.txt", help="company names and careers pages (default: companies.txt)")
    args = parser.parse_args(argv)
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        parser.error("set DATABASE_URL to the address of the Postgres database")
    scope = load_scope(args.scope)
    text = args.companies.read_text(encoding="utf-8") if args.companies.exists() else ""
    lines = [s for x in text.splitlines() if (s := x.strip()) and not s.startswith("#")]
    team = set(args.bot or EVERY)
    if args.part.of > 1 and not team <= set(BOARD_BOTS):
        parser.error("--part shares company boards: give only --bot names of hiring systems, such as --bot workday")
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
