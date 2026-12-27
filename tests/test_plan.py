"""The plan of the rounds: when the next is due, so that the database's free allowance lasts the month; its jobs, the
longest first; and the bots that would end the round last split in parts, as far as that helps and their sites allow."""

import json
import time
from datetime import date

import pytest

from jobbots import cli, plan
from jobbots.bots import BOTS, UPKEEP
from jobbots.store import Store


def took(job, minutes):
    return minutes[job["bot"]] / (int(job["part"].split("/")[1]) if job["part"] else 1)


def test_the_longest_start_first_and_every_bot_has_a_job():
    minutes = plan.expected([])
    jobs, _ = plan.matrix(minutes)
    assert {j["bot"] for j in jobs} == {*BOTS, UPKEEP}
    order = [took(j, minutes) for j in jobs]
    assert order == sorted(order, reverse=True)


def test_the_bot_that_would_end_the_round_last_is_split():
    """Split, Workday ends about when the other bots do, rather than hours after them; a quick bot is not split."""
    minutes = plan.expected([])
    jobs, end = plan.matrix(minutes)
    parts = sum(j["bot"] == "workday" for j in jobs)
    assert 1 < parts <= plan.MOST_PARTS["workday"]
    assert end < minutes["workday"] / 5
    assert all(j["part"] == "" for j in jobs if j["bot"] in ("google", "jobicy", "companies"))
    quick, _ = plan.matrix({**minutes, "workday": 1.0})
    assert [j["part"] for j in quick if j["bot"] == "workday"] == [""]


def test_a_system_that_serves_every_company_from_one_site_gets_two_parts_at_most():
    minutes = {**plan.expected([]), "greenhouse": 2000.0, "workday": 10.0}
    jobs, _ = plan.matrix(minutes)
    assert sum(j["bot"] == "greenhouse" for j in jobs) == plan.MOST_PARTS["greenhouse"] == 2


def test_every_job_may_take_longer_than_planned_but_not_hours_longer():
    jobs, end = plan.matrix(plan.expected([]))
    limit = float(jobs[0]["within"].removesuffix("m"))
    assert {j["within"] for j in jobs} == {jobs[0]["within"]} and end < limit <= max(plan.SHORTEST, end * plan.SLACK) + 1


def test_the_run_log_teaches_the_plan():
    """A part's minutes count for the whole bot, times the parts; a run that read only half of what was due counts
    as twice as long, since that is what all of it would have needed."""
    runs = [{"bots": "jobicy", "part": "", "seconds": 200 * 60, "due": None, "read": None},
            {"bots": "workday", "part": "1/10", "seconds": 30 * 60, "due": 400, "read": 200},
            {"bots": "lever", "part": "", "seconds": 10 * 60, "due": 50, "read": 0}]
    minutes = plan.expected(runs)
    assert (minutes["jobicy"], minutes["workday"], minutes["lever"]) == (200, 600, 10)
    jobs, _ = plan.matrix(minutes)
    assert [j["bot"] for j in jobs].index("jobicy") < [j["bot"] for j in jobs].index("greenhouse")


def test_a_portal_read_lately_waits_for_its_hours():
    now = time.time()
    due = plan.due({"boardlists": now - 3600, "jazzhr": now - 11 * 3600, "workable": now - 60}, now)
    assert "boardlists" not in due and {"jazzhr", "opendata", "workday", UPKEEP} <= set(due)
    assert "workable" in due  # it reads company boards too


def test_rounds_are_spaced_so_that_the_allowance_lasts_the_month():
    fresh = plan.Usage(bytes=0, cu_hours=0, days_left=30, round_bytes=5e6, round_hours=1.2)
    awake = plan.Usage(bytes=0, cu_hours=60, days_left=30, round_bytes=5e6, round_hours=1.2)
    assert fresh.gap() < awake.gap()  # rounds this size: the hours awake run out first
    costly = plan.Usage(bytes=0, cu_hours=0, days_left=30, round_bytes=20e6, round_hours=0.5)
    spent = plan.Usage(bytes=2.5e9, cu_hours=0, days_left=30, round_bytes=20e6, round_hours=0.5)
    assert costly.gap() < spent.gap()  # these: the bytes
    # Late in a month, what is left is spread over the days left: December 2026 had 0.8 GB left for 4.5 days.
    december = plan.Usage(bytes=4.17e9, cu_hours=16, days_left=4.5, round_bytes=5e6, round_hours=1.2)
    assert plan.LEAST_GAP <= december.gap() < 120
    assert plan.Usage(bytes=0, cu_hours=0, days_left=30, round_bytes=1, round_hours=0.01).gap() == plan.LEAST_GAP
    assert plan.Usage(bytes=4.9e9, cu_hours=0, days_left=3).gap() is None  # nothing left this month
    # What each allowance allows: rounds of 5 MB and 1.2 hours, 30 days from the month's start.
    rounds = 30 * 24 * 60 / fresh.gap()
    assert rounds * 5e6 <= plan.MONTH_BYTES and rounds * 1.2 * plan.CU <= plan.MONTH_CU_HOURS


def test_the_database_is_awake_while_any_run_works_and_five_minutes_after(url, clock):
    store = Store(url, date.today())
    t = time.time() - 10 * 3600
    for began, ended in [(t, t + 3600), (t + 1800, t + 5400), (t + 7200, t + 7300)]:  # two overlap
        store.db.execute("INSERT INTO run_log (bots, part, began, ended, outcome, stats) VALUES ('x', '', %s, %s, 'done', '{}')", (began, ended))
    assert store.awake_hours(t - 1) == pytest.approx((5400 + 300 + 100 + 300) / 3600)


def outputs(capsys):
    lines = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    return json.loads(lines["matrix"])["include"], int(lines["count"])


def test_a_round_is_planned_when_due_and_the_next_waits_its_turn(url, clock, capsys):
    """The first plan starts a round at once. The next, asked right after, waits for its time, away from the
    database, then starts one. Each plan goes into the run log."""
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        clock.later(hours=seconds / 3600)

    cli.plan_round(url, sleep)
    jobs, count = outputs(capsys)
    assert count == len(jobs) > len(BOTS) and not slept
    cli.plan_round(url, sleep)
    assert outputs(capsys)[1] == count and slept and slept[0] >= plan.LEAST_GAP * 60 - 5
    store = Store(url, date.today())
    assert [r["outcome"] for r in store.run_log(1)] == ["round", "round"]
    assert store.note("round")["jobs"] == count
    assert store.awake_hours(0) < 0.2  # the hour waited is not counted as the database's


def test_no_round_once_the_month_allowance_is_spent(url, clock, capsys, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", url)
    assert cli.main(["--neon-usage", "4950000000,0"]) == 0
    capsys.readouterr()
    cli.plan_round(url, lambda _: pytest.fail("waited"))
    jobs, count = outputs(capsys)
    assert count == 0 and jobs == [{"bot": "none"}]
    assert [r["outcome"] for r in Store(url, date.today()).run_log(1)] == ["waiting"]


def test_no_round_without_the_database(capsys):
    cli.plan_round("postgresql://nobody@127.0.0.1:1/none")
    assert outputs(capsys)[1] == 0


def test_the_run_log_tells_each_bots_time_and_each_rounds_cost(url, clock):
    store = Store(url, date.today())
    t = time.time() - 3600
    stats = lambda bot, run, sent: {"places": {bot: {"due": 10, "read": 5}}, "github": {"run": run, "event": "schedule"}, "db_bytes": sent}  # noqa: E731
    for bots, part, run, sent in [("lever", "", "7", 2e6), ("workday", "1/2", "7", 1e6), ("workday", "2/2", "7", 1e6), ("lever", "", "8", 4e6)]:
        store.keep_log({bots}, part, t, "done", stats(bots, run, sent))
    store.keep_log({"plan"}, "", t, "round", {"github": {"run": "8"}, "db_bytes": 9e9})  # not a bot's run
    assert {(r["bots"], r["part"], r["due"], r["read"]) for r in store.durations()} == {
        ("lever", "", 10, 5), ("workday", "1/2", 10, 5), ("workday", "2/2", 10, 5)}
    assert {r["round"]: r["bytes"] for r in store.round_costs()} == {"7": 4e6, "8": 4e6}
    assert store.bytes_sent(t - 1) == 8e6 + 9e9
    store.keep_run({"workday"}, {"began": t, "ended": t + 60, "problems": [], "places": {}}, "1/2")
    store.keep_run({"lever", "ashby"}, {"began": t + 5, "ended": t + 60, "problems": [], "places": {}})
    assert store.last_runs() == {"workday": t, "lever": t + 5, "ashby": t + 5}
