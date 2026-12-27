"""The plan of the rounds on GitHub: when the next round starts, which jobs it has, and in what order.

When. The bots keep their jobs in a database on Neon's free plan, which gives a project 5 GB of data sent out and 100
CU-hours of compute a month; reaching either stops the database until the month ends. Every round costs some of each:
the database is awake while any bot works (and 5 minutes more), and it sends each bot its work. So rounds come as
often as what is left of the month's allowance lasts to its end, by what the latest rounds cost (the run log keeps
each run's bytes and times), and never less than LEAST_GAP apart: a board read within the hour is not read again. The
portal reads the same database, so a share of each allowance is left to it (OTHERS_*), and a little more for safety.
When the next round is due within a few hours, the plan job waits for it, away from the database, so that the
database can sleep meanwhile; GitHub keeps the next timed run waiting behind it.

What. GitHub runs at most SLOTS jobs of a free account at once; the others wait for a slot. So the bots that take
longest start first, and the quick ones fill the slots as they come free. A bot that would still be working when the
others are done is split in parts (bots.Part), each with its own share of the work on a machine of its own, for as
long as that ends the round sooner: Workday most (it makes each reader go slowly); the systems that serve every
company from one site at most two, since each part asks the same site. How long each bot takes comes from its latest
runs (one that ran out of time counts as long as it would have needed), or from a first guess while there are none.
"""

from __future__ import annotations

import heapq
import statistics
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from .bots import BOARD_BOTS, BOTS, UPKEEP
from .portals import PORTALS

if TYPE_CHECKING:
    from .store import Store

SLOTS = 20  # jobs GitHub runs at once for a free account
SETUP = 2.0  # minutes a job takes before its bot begins: a machine, the code, its packages
WITHIN = 340.0  # minutes a job may take at the most (GitHub stops it at 360)
SHORTEST = 30.0  # minutes a job may take at the least
SLACK = 1.5  # a job may take this many times the round's expected length; it ends sooner when its work is done
LEAST_GAP = 60.0  # minutes between the starts of two rounds, at the least
LONGEST_WAIT = 300.0  # minutes the plan job waits for a round that is due soon (its own limit is 330)
_GAIN = 0.02  # another part must shorten the round by this much of its length, to be worth another machine

# How many parts a bot may be split in. Workday makes each reader go slowly, and each company has a site of its own;
# Oracle and BambooHR too. The other systems serve every company from one site, which each part would ask at once;
# so does a portal, whose parts share its searches (the exchange, nlx) or lists (newgrad).
MOST_PARTS = {"workday": 32, "oracle": 4, "bamboohr": 4, UPKEEP: 3, "greenhouse": 2, "lever": 2, "ashby": 2,
              "workable": 2, "smartrecruiters": 2, "paylocity": 2, "nlx": 2, "newgrad": 2}

# Minutes of work, before the run log knows better: what each bot would take alone to read all its boards.
GUESS = {"workday": 900.0, "greenhouse": 120.0, "ashby": 90.0, "paylocity": 90.0, "lever": 60.0, UPKEEP: 60.0,
         "nlx": 60.0, "companies": 45.0, "opendata": 40.0, "newgrad": 40.0, "smartrecruiters": 40.0, "bamboohr": 40.0,
         "workable": 30.0, "oracle": 30.0, "jobicy": 15.0, "jazzhr": 15.0}
_OTHERWISE = 5.0
_BEHIND = 4.0  # a run that ran out of time counts as needing at most this many times as long

# Neon's free plan, a month: https://neon.com/docs/introduction/plans
MONTH_BYTES = 5e9  # sent out of the database
MONTH_CU_HOURS = 100.0
CU = 0.3  # compute units the database uses while awake: 0.25 at the least; 0.27 on average in December 2026
TAIL = 5 / 60  # hours the database stays awake after its last query
OTHERS_BYTES = 30e6  # a day, left to the portal and to what the run log does not see
OTHERS_HOURS = 1.5  # hours awake a day, the same
SAFETY = 0.05  # of each allowance, never planned on
ROUND_GUESS = (15e6, 1.5)  # bytes sent and hours awake for a round, before the run log knows better
DAY = 86_400.0


def expected(runs: list[dict]) -> dict[str, float]:
    """Minutes each bot would take alone to do all its work, from its latest runs (bots, part, seconds, due, read;
    the newest first): for a part, its time times the number of parts; for a run that read only some of the boards
    due, the time it would have needed for all of them at the same pace."""
    seen: dict[str, list[float]] = {}
    for r in runs:
        of = int(r["part"].split("/")[1]) if r["part"] else 1
        due, read = r.get("due") or 0, r.get("read") or 0
        behind = min(due / read, _BEHIND) if 0 < read < due else 1.0
        seen.setdefault(r["bots"], []).append(r["seconds"] / 60 * of * behind)
    minutes = {bot: GUESS.get(bot, _OTHERWISE) for bot in (*BOTS, UPKEEP)}
    minutes.update({bot: statistics.median(m[:10]) for bot, m in seen.items() if bot in minutes})
    return minutes


def round_minutes(jobs: list[float], slots: int = SLOTS) -> float:
    """How long a round of jobs takes when each starts, in this order, as soon as one of the slots is free, and does
    all its work (a job that cannot do it within WITHIN leaves the rest for the next round)."""
    free = [0.0] * min(slots, len(jobs))
    end = 0.0
    for minutes in jobs:
        start = heapq.heappop(free)
        done = start + SETUP + minutes
        end = max(end, done)
        heapq.heappush(free, done)
    return end


def jobs(minutes: dict[str, float], parts: dict[str, int]) -> list[tuple[float, str, str]]:
    """The jobs of a round, the longest first: (minutes, bot, part); the part is "" for a bot not split."""
    every = [(m / parts[bot], bot, f"{k}/{parts[bot]}" if parts[bot] > 1 else "") for bot, m in minutes.items()
             for k in range(1, parts[bot] + 1)]
    return sorted(every, key=lambda j: (-j[0], j[1], j[2]))


def split(minutes: dict[str, float]) -> dict[str, int]:
    """How many parts each bot is split in: one, and one more for whichever bot shortens the round most, for as long
    as that shortens it by at least _GAIN."""
    parts = {bot: 1 for bot in minutes}
    end = round_minutes([m for m, _, _ in jobs(minutes, parts)])
    while tries := {bot: parts | {bot: n + 1} for bot, n in parts.items() if n < MOST_PARTS.get(bot, 1)}:
        ends = {bot: round_minutes([m for m, _, _ in jobs(minutes, p)]) for bot, p in tries.items()}
        bot = min(ends, key=lambda b: (ends[b], b))
        if ends[bot] > end * (1 - _GAIN):
            break
        parts, end = tries[bot], ends[bot]
    return parts


def due(last_runs: dict[str, float], now: float) -> list[str]:
    """The bots with work in a round: all, but the portals that were read too lately to be worth asking again
    (some lists change once a week); a bot that also reads company boards always has work. A run begins some minutes
    into a round, so 15 minutes early is not too early."""
    return [bot for bot in (*BOTS, UPKEEP)
            if bot not in PORTALS or bot in BOARD_BOTS or now - last_runs.get(bot, 0.0) >= PORTALS[bot].hours * 3600 - 900]


def matrix(minutes: dict[str, float]) -> tuple[list[dict[str, str]], float]:
    """The round's jobs for GitHub, the longest first, each with its time limit; and how long the round should take."""
    parts = split(minutes)
    planned = jobs(minutes, parts)
    end = round_minutes([m for m, _, _ in planned])
    within = f"{max(SHORTEST, min(WITHIN, round(end * SLACK))):.0f}m"
    return [{"bot": bot, "part": part, "within": within} for _, bot, part in planned], end


@dataclass(frozen=True)
class Usage:
    """What the bots' database has used of this month's allowance, as far as is known, and what a round costs."""

    bytes: float  # sent out
    cu_hours: float
    days_left: float  # until the month ends
    round_bytes: float = ROUND_GUESS[0]
    round_hours: float = ROUND_GUESS[1]  # awake

    def gap(self) -> float | None:
        """Minutes between the starts of rounds, so that what is left of the allowance lasts to the end of the month;
        None if nothing is left for another round."""
        bytes_left = MONTH_BYTES * (1 - SAFETY) - self.bytes - OTHERS_BYTES * self.days_left
        hours_left = (MONTH_CU_HOURS * (1 - SAFETY) - self.cu_hours) / CU - OTHERS_HOURS * self.days_left
        rounds = min(bytes_left / self.round_bytes, hours_left / self.round_hours)
        if rounds < 1:
            return None
        return max(LEAST_GAP, self.days_left * 24 * 60 / rounds)


def month_usage(store: Store, now: float) -> Usage:
    """This month's use of the database's allowance, as far as is known: from the figures Neon showed last (kept with
    --neon-usage), or else from the month's start, plus what the run log has seen since and the share left to others."""
    today = datetime.fromtimestamp(now, UTC)
    start = datetime(today.year, today.month, 1, tzinfo=UTC)
    end = datetime(today.year + today.month // 12, today.month % 12 + 1, 1, tzinfo=UTC)
    known = store.note("neon_usage") or {}
    if known.get("month") == start.strftime("%Y-%m"):
        since, sent, cu_hours = float(known["at"]), float(known["bytes"]), float(known["cu_hours"])
    else:
        since, sent, cu_hours = start.timestamp(), 0.0, 0.0
    days = (now - since) / DAY
    sent += store.bytes_sent(since) + OTHERS_BYTES * days
    cu_hours += (store.awake_hours(since) + OTHERS_HOURS * days) * CU
    round_bytes, round_hours = costs(store.round_costs())
    return Usage(sent, cu_hours, (end.timestamp() - now) / DAY, round_bytes, round_hours)


def costs(rounds: list[dict]) -> tuple[float, float]:
    """Bytes sent and hours awake for a round, from the latest rounds (round, bytes, seconds; the newest first)."""
    known = [r for r in rounds[:5] if r["bytes"]]
    if not known:
        return ROUND_GUESS
    return statistics.median(r["bytes"] for r in known), statistics.median(r["seconds"] for r in known) / 3600 + TAIL
