"""The plan of a round on GitHub: which jobs to start, and in what order.

GitHub runs at most SLOTS jobs of a free account at once; the others wait for a slot. So the bots that take longest
start first, and the quick ones fill the slots as they come free. Workday, by far the slowest (it makes its readers
go slowly), is split in parts (see bots.Part): as many as make the whole round end soonest, which uses the slots that
the quick bots leave empty later in the round. How long each bot takes comes from the run log of earlier rounds, or
from a first guess while there is none.
"""

from __future__ import annotations

import heapq
import json
import statistics

from .bots import BOTS, UPKEEP

SLOTS = 20  # jobs GitHub runs at once for a free account
SETUP = 2.0  # minutes a job takes before its bot begins: a machine, the code, its packages
MOST_PARTS = 32  # Workday is never split in more parts than this
WITHIN = 340.0  # minutes a bot may read in one job (the workflow's --within)
_CLOSE = 1.02  # a round this much longer than the shortest is as good, if it needs fewer Workday parts

# Minutes of reading, before the run log knows better. For Workday, all of it: one bot alone reading every board.
GUESS = {"workday": 900.0, UPKEEP: 50.0, "paylocity": 40.0, "opendata": 30.0, "workable": 20.0, "greenhouse": 15.0,
         "ashby": 15.0, "lever": 10.0, "nlx": 10.0}
_OTHERWISE = 5.0
_SPLIT = "workday"


def expected(runs: list[dict]) -> dict[str, float]:
    """Minutes each bot is expected to take, from earlier runs (bots, part, seconds; the newest first). For a bot
    split in parts, the minutes one part took times their number: what the bot would take alone."""
    seen: dict[str, list[float]] = {}
    for r in runs:
        of = int(r["part"].split("/")[1]) if r["part"] else 1
        seen.setdefault(r["bots"], []).append(r["seconds"] / 60 * of)
    minutes = {bot: GUESS.get(bot, _OTHERWISE) for bot in (*BOTS, UPKEEP)}
    minutes.update({bot: statistics.median(m[:10]) for bot, m in seen.items() if bot in minutes})
    return minutes


def round_minutes(jobs: list[float], slots: int = SLOTS) -> float:
    """How long a round of jobs takes when each starts, in this order, as soon as one of the slots is free."""
    free = [0.0] * min(slots, len(jobs))
    end = 0.0
    for minutes in jobs:
        start = heapq.heappop(free)
        done = start + SETUP + min(minutes, WITHIN)
        end = max(end, done)
        heapq.heappush(free, done)
    return end


def plan(minutes: dict[str, float]) -> list[dict[str, str]]:
    """The round's jobs, the longest first, with Workday in the number of parts that ends the round soonest
    (or nearly so with fewer parts, which ask Workday from fewer machines)."""
    others = {bot: m for bot, m in minutes.items() if bot != _SPLIT}

    def jobs(parts: int) -> list[tuple[float, str, str]]:
        split = [(minutes[_SPLIT] / parts, _SPLIT, f"{k}/{parts}" if parts > 1 else "") for k in range(1, parts + 1)]
        return sorted([*split, *((m, bot, "") for bot, m in others.items())], key=lambda j: -j[0])

    ends = {n: round_minutes([m for m, _, _ in jobs(n)]) for n in range(1, MOST_PARTS + 1)}
    best = min(ends.values())
    parts = min(n for n, end in ends.items() if end <= best * _CLOSE)
    return [{"bot": bot, "part": part} for _, bot, part in jobs(parts)]


def matrix(runs: list[dict] | None) -> str:
    """The plan as GitHub's job matrix. Without the run log (the database cannot be reached), the first guesses."""
    return json.dumps({"include": plan(expected(runs or []))})
