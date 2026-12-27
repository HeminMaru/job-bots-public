"""Adding a posting the JobApplyMate extension saw: what it is checked against before it may join the master dataset."""
from datetime import date

from jobbots import addjob
from jobbots.core import FetchError
from jobbots.scope import Scope

URL = "https://acme.wd1.myworkdayjobs.com/en-US/careers/job/Security-Analyst_R123"


def _feed(monkeypatch, answer):
    def ask(address, body=None):
        assert "/wday/cxs/acme/careers/job/Security-Analyst_R123" in address
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(addjob, "_ask_workday", ask)


def _sent(**more):
    return {"url": URL, "title": "Security Analyst", "company": "Acme", "location": "", "posted": "", **more}


def test_a_workday_posting_is_confirmed_from_its_data_feed(monkeypatch):
    _feed(monkeypatch, {"jobPostingInfo": {"title": "Security Analyst", "location": "Seattle, WA", "canApply": True,
                                           "startDate": date.today().isoformat(), "jobDescription": "Protect our systems."}})
    why, facts = addjob.verify(_sent(), Scope())
    assert why is None
    assert facts["location"] == "Seattle, WA" and facts["posted"] == date.today().isoformat()


def test_a_closed_or_different_workday_posting_is_refused(monkeypatch):
    _feed(monkeypatch, {"jobPostingInfo": {"title": "Security Analyst", "canApply": False}})
    assert "closed" in addjob.verify(_sent(), Scope())[0]
    _feed(monkeypatch, {"jobPostingInfo": {"title": "Forklift Driver", "canApply": True, "startDate": date.today().isoformat()}})
    assert "different job" in addjob.verify(_sent(), Scope())[0]
    _feed(monkeypatch, FetchError("gone", 404))
    assert "doesn't exist" in addjob.verify(_sent(), Scope())[0]


def test_a_workday_feed_that_cant_be_read_needs_a_posting_date(monkeypatch):
    _feed(monkeypatch, FetchError("busy", 429))
    assert "no posting date" in addjob.verify(_sent(), Scope())[0]


def test_scam_signs_are_asks_not_mentions():
    for scam in ("You will need to buy two gift cards for training", "Please send the deposit in bitcoin",
                 "contact us on telegram for the interview", "a registration fee is required"):
        assert addjob._SCAM.search(scam), scam
    for fine in ("stored value products such as gift cards, and eligible credit card rewards",
                 "experience with cryptocurrencies and bitcoin payments is a plus"):
        assert not addjob._SCAM.search(fine), fine
