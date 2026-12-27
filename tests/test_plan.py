"""The round's plan: the longest bots first, and Workday in as many parts as make the round end soonest."""

import json

from jobbots import plan
from jobbots.bots import BOTS, UPKEEP


def test_the_longest_start_first_and_every_bot_has_a_job():
    jobs = plan.plan(plan.expected([]))
    assert {j["bot"] for j in jobs} == {*BOTS, UPKEEP}
    minutes = plan.expected([])
    took = [minutes[j["bot"]] / (int(j["part"].split("/")[1]) if j["part"] else 1) for j in jobs]
    assert took == sorted(took, reverse=True)


def test_workday_takes_the_slots_the_quick_bots_leave_empty():
    """Split, Workday ends with the slowest other bot rather than hours after it; never in more parts than help."""
    minutes = plan.expected([])
    parts = sum(j["bot"] == "workday" for j in plan.plan(minutes))
    assert 1 < parts <= plan.MOST_PARTS
    alone = plan.round_minutes(sorted([minutes["workday"], *(m for b, m in minutes.items() if b != "workday")], reverse=True))
    split = plan.round_minutes(sorted([minutes["workday"] / parts] * parts + [m for b, m in minutes.items() if b != "workday"], reverse=True))
    assert split < alone / 3
    assert plan.plan({**minutes, "workday": 1.0})[0]["part"] == ""  # a quick Workday is not split at all


def test_the_run_log_teaches_the_plan():
    """A bot found to take long moves to the front. A part's minutes count for the whole bot, times the parts."""
    runs = [{"bots": "jobicy", "part": "", "seconds": 200 * 60}, {"bots": "workday", "part": "1/10", "seconds": 30 * 60}]
    minutes = plan.expected(runs)
    assert (minutes["jobicy"], minutes["workday"]) == (200, 300)
    jobs = plan.plan(minutes)
    assert jobs[0]["bot"] == "jobicy" or jobs[0]["bot"] == "workday"
    assert jobs.index({"bot": "jobicy", "part": ""}) < jobs.index({"bot": "greenhouse", "part": ""})


def test_the_matrix_is_what_github_reads():
    assert json.loads(plan.matrix(None))["include"][0]["bot"] == "workday"
