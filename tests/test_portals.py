import gzip
import json
import time
from datetime import UTC, datetime

import pytest

from jobbots import core, portals
from jobbots.boards import Board
from jobbots.core import FetchError, name_key
from jobbots.portals import DAY, NEW_GRAD_LISTS, Ask, Lead, exchange_searches, nearby_searches, read_portal
from jobbots.scope import Scope

SECURITY = Scope(titles=["security"], exclude=["senior"])


def ask(days=21, **more):
    return Ask(SECURITY, time.time() - days * DAY, **more)


def moment(days_old):
    return datetime.fromtimestamp(time.time() - days_old * DAY, UTC).isoformat()


@pytest.fixture(autouse=True)
def hurry(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)


@pytest.fixture
def answers(monkeypatch):
    """Lets a test say what a site answers, and lists what it was asked."""

    def give(answer):
        asked = []

        def send(url, data, headers, timeout):
            asked.append(url)
            reply = answer(url)
            if isinstance(reply, int):
                return reply, {}, b""
            return 200, {"ETag": "v1"}, reply if isinstance(reply, bytes) else (reply if isinstance(reply, str) else json.dumps(reply)).encode()

        monkeypatch.setattr(core, "_send", send)
        return asked

    return give


def exchange_job(number, days_old, **more):
    return {"guid": f"g{number}", "title_exact": "Security Analyst", "company_exact": "Acme", "location_exact": "Austin, TX",
            "title_slug": "security-analyst", "date_new": moment(days_old), "description": "**NIST**\n* audits", **more}


def test_the_labor_exchange_is_read_back_to_the_last_time(answers):
    def page(url):
        number = int(url.split("page=")[1].split("&")[0])
        return {"jobs": [exchange_job(number, number, other='{"application_link": "https://acme.example/1"}')],
                "pagination": {"has_more_pages": True}}

    asked = answers(page)
    found = read_portal("nlx", "title:(security)", ask(days=2.5))
    assert (len(asked), len(found.jobs), found.complete) == (3, 3, True)
    first = found.jobs[0]
    assert (first.apply_url, first.direct) == ("https://acme.example/1", False)
    assert first.job_url == "https://usnlx.com/austin-tx/security-analyst/g1/job/"
    assert first.text == "NIST\naudits"


def test_the_labor_exchange_keeps_what_it_read_before_an_error(answers):
    answers(lambda url: {"jobs": [exchange_job(1, 0, other="[]")], "pagination": {"has_more_pages": True}} if "page=1" in url else 404)
    found = read_portal("nlx", "x", ask())
    assert (len(found.jobs), found.complete, bool(found.note)) == (1, False, True)
    assert found.jobs[0].apply_url == "https://nlx.jobsyn.org/g11"


def test_exchange_searches_cover_every_title_and_stay_short():
    profile = Scope(titles=["cyber", "it audit", "security analyst", "security engineer", "third party risk", "cyber risk"], exclude=["senior", "sr"])
    searches = exchange_searches(profile)
    assert all(len(s) < 500 for s in searches)
    assert "cyber" in searches[0] and "(security AND (analyst OR engineer))" in searches[0] and "third AND party" in searches[0]
    assert "title:(audit)" in searches[-1] and "ITGC" in searches[-1]  # it does not know the word IT
    assert all("NOT title:(senior OR sr)" in s for s in searches)


def test_the_exchange_is_also_searched_for_the_fields_next_to_the_scope():
    profile = Scope(titles=["cyber"], exclude=["senior"], nearby_titles=["Software Engineer", "data analyst", "IT support", "DevOps"])
    searches = exchange_searches(profile)
    assert searches[0] == "title:(cyber) NOT title:(senior)"
    # The exchange does not know the word IT: "support" alone would bring every kind of support job.
    assert searches[-1] == 'title:("software engineer" OR "data analyst" OR devops)'
    assert nearby_searches(profile) == searches[-1:]
    many = nearby_searches(Scope(nearby_titles=[f"kind of work {n}" for n in range(40)]))
    assert len(many) > 1 and all(len(s) <= 300 for s in many)


def test_which_exchange_jobs_are_still_listed(answers):
    answers(lambda url: {"jobs": [{"guid": "a1"}]})
    links = ["https://usnlx.com/austin-tx/x/a1/job/", "https://usnlx.com/austin-tx/x/b2/job/"]
    assert portals.nlx_open(links) == {links[0]}


def test_himalayas(answers):
    row = {"title": "Security Analyst", "companyName": "Acme", "applicationLink": "https://h.app/1?utm", "guid": "https://h.app/1",
           "pubDate": time.time(), "description": "<p>Hi</p>", "currency": "USD", "minSalary": 90000, "maxSalary": 120000,
           "salaryPeriod": "annual"}
    rows = [{**row, "locationRestrictions": ["Canada", "United States"]},
            {**row, "guid": "2", "locationRestrictions": ["Germany"]}, {**row, "guid": "3", "title": "Chef"}]
    answers(lambda url: {"jobs": rows, "totalCount": 3})
    found, _, chef = read_portal("himalayas", "x", ask()).jobs
    assert chef.title == "Chef"
    assert (found.job_url, found.location, found.direct) == ("https://h.app/1", "Remote, United States", False)
    assert "$90000 - $120000 per year" in found.text


def test_jazzhr_gives_every_fitting_link(answers):
    links = ["https://acme.applytojob.com/apply/AbC/Security-Analyst", "https://acme.applytojob.com/apply/AbD/Head-Chef",
             "https://b.applytojob.com/apply/AbE/Senior-Security-Analyst"]
    answers(lambda url: "".join(f"<url><loc>{x}</loc></url>" for x in links) if url.endswith("/0") else "")
    found = read_portal("jazzhr", "", ask())
    assert found.full and [(j.title, j.company, j.posted) for j in found.jobs] == [("Security Analyst", "acme", "")]


def test_isaca(answers):
    item = (f"<item><title>IT Auditor &amp;amp; Analyst | Acme, Inc.</title><link>https://jobs.isaca.org/1</link>"
            f"<pubDate>{datetime.now(UTC):%a, %d %b %Y %H:%M:%S} GMT</pubDate><description>Austin, Texas,  &lt;p&gt;Audit&lt;/p&gt;</description></item>")
    answers(lambda url: f"<rss>{item}</rss>")
    (found,) = read_portal("isaca", "", ask()).jobs
    assert (found.title, found.company, found.location) == ("IT Auditor &amp; Analyst", "Acme, Inc.", "Austin, Texas")


def test_smartrecruiters_asks_for_every_word(answers):
    row = {"name": "Security Analyst", "id": 7, "location": {"country": "us", "city": "Austin"}, "company": {"identifier": "Acme", "name": "Acme Inc"},
           "releasedDate": moment(1)}
    asked = answers(lambda url: {"content": [row]})
    (found,) = read_portal("smartrecruiters", "IT audit", ask()).jobs
    assert "%2Bit+%2Baudit" in asked[0]
    assert (found.location, found.job_url) == ("Austin, United States", "https://jobs.smartrecruiters.com/Acme/7")


def posting(**changes):
    return {"title": "Security Analyst", "url": "https://jobs.lever.co/acme/1?utm_source=x", "company_name": "Acme Inc",
            "locations": ["Austin, TX"], "active": True, "is_visible": True, "date_posted": time.time() - DAY, **changes}


def test_new_grad_lists_give_jobs_and_boards(answers):
    answers(lambda url: [
        posting(),
        posting(url="https://jobs.lever.co/acme/2", active=False),
        posting(url="https://acme.wd1.myworkdayjobs.com/en-US/Jobs/job/Austin/Analyst_R1", locations=["Toronto, Canada"]),
        posting(title="Chef", url="https://boards.greenhouse.io/diner/jobs/3"),
        posting(url="https://ab.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/5", company_name="Globex ", active=False),
        {"role": "SOC Security Analyst", "company": "Globex", "url": "https://globex.example/4", "location": "Remote", "date_added": "2026-12-18"},
    ])
    found = read_portal("newgrad", NEW_GRAD_LISTS[0], ask())
    # Every open job, whatever its title or place.
    assert [j.job_url for j in found.jobs] == [
        "https://jobs.lever.co/acme/1", "https://acme.wd1.myworkdayjobs.com/en-US/Jobs/job/Austin/Analyst_R1",
        "https://boards.greenhouse.io/diner/jobs/3", "https://globex.example/4"]
    # A closed job still shows where its company posts.
    assert {(x.board.system, x.board.slug, x.company, x.interest) for x in found.leads} == {
        ("lever", "acme", "Acme Inc", 1), ("workday", "Jobs", "Acme Inc", 1), ("greenhouse", "diner", "Acme Inc", 0), ("oracle", "CX_1", "Globex", 0)}
    assert (found.full, found.tag) == (True, "v1")


def test_an_unchanged_list_is_not_read_again(monkeypatch):
    def send(url, data, headers, timeout):
        assert headers["If-None-Match"] == "v1"
        return 304, {}, b""

    monkeypatch.setattr(core, "_send", send)
    assert read_portal("newgrad", NEW_GRAD_LISTS[0], ask(tag="v1")).jobs is None


def test_open_data_gives_recent_us_jobs_and_the_boards_worth_reading(answers):
    def row(ats, company, title, url, days_old=1, place="Austin, TX", **more):
        return {"ats": ats, "company": company, "title": title, "location": place, "url": url, "updated_at": moment(days_old),
                "first_seen": moment(days_old), "scraped_at": moment(0), **more}

    rows = [
        row("Greenhouse", "acme", "Security Analyst", "https://boards.greenhouse.io/acme/jobs/1"),
        row("Greenhouse", "diner", "Chef", "https://boards.greenhouse.io/diner/jobs/2"),
        row("Greenhouse", "read", "Chef", "https://boards.greenhouse.io/read/jobs/3"),
        row("iCIMS", "globex", "It Security Analyst Ii", "https://careers-globex.icims.com/jobs/4/x/job"),
        row("iCIMS", "globex", "Old Security Analyst", "https://careers-globex.icims.com/jobs/5/x/job", days_old=40),
        row("iCIMS", "globex", "Security Analyst", "https://careers-globex.icims.com/jobs/6/x/job", place="Toronto, Canada"),
        row("Join", "euro", "Security Analyst", "https://join.com/7", place="Not specified"),
        row("iCIMS", "stale", "Chef", "https://careers-stale.icims.com/jobs/8/x/job", scraped_at=moment(5)),  # not read again since
    ]
    answers(lambda url: {"chunks": ["1.gz"]} if url.endswith(".json") else gzip.compress(json.dumps(rows).encode()))
    read = Lead(Board("greenhouse", "read")).origin
    found = read_portal("opendata", "", ask(direct=frozenset({read})))
    # Boards with a fitting job, and those read before, are read directly instead.
    assert [j.job_url.split("/")[-1] for j in found.jobs] == ["2", "job"]
    assert found.jobs[1].title == "IT Security Analyst II"
    assert found.jobs[1].seen == pytest.approx(time.time(), abs=5)
    assert {(x.board.slug, x.interest) for x in found.leads} == {("acme", 1), ("diner", 0), ("read", 0)}


def test_open_data_finds_bamboohr_boards_by_their_links_and_others_by_company(answers):
    def row(ats, company, title, url):
        return {"ats": ats, "company": company, "title": title, "location": "Austin, TX", "url": url, "updated_at": moment(1),
                "first_seen": moment(1), "scraped_at": moment(0)}

    rows = [
        row("BambooHR", "acme", "Security Analyst", "https://acme.bamboohr.com/careers/1"),
        row("BambooHR", "diner", "Chef", "https://diner.bamboohr.com/careers/2"),
        row("Paylocity", "10,000 Degrees", "Security Analyst", "https://recruiting.paylocity.com/recruiting/Jobs/Details/3"),
        row("Paylocity", "Globex", "Chef", "https://recruiting.paylocity.com/recruiting/Jobs/Details/4"),  # its board is not known yet
        row("Workable", "Saalex", "Chef", "https://apply.workable.com/j/AB12"),
    ]
    answers(lambda url: {"chunks": ["1.gz"]} if url.endswith(".json") else gzip.compress(json.dumps(rows).encode()))
    named = {("paylocity", name_key("10,000 Degrees")): Board("paylocity", "g1"), ("workable", name_key("Saalex")): Board("workable", "saalex")}
    found = read_portal("opendata", "", ask(direct=frozenset({Lead(Board("workable", "saalex")).origin}), named=named))
    # Boards with a fitting job, and those read before, are read directly instead.
    assert [j.job_url.rsplit("/", 1)[-1] for j in found.jobs] == ["2", "4"]
    assert found.jobs[0].detail_url == "https://diner.bamboohr.com/careers/2/detail"
    assert {(x.board.system, x.board.slug, x.interest) for x in found.leads} == {
        ("bamboohr", "acme", 1), ("bamboohr", "diner", 0), ("paylocity", "g1", 1), ("workable", "saalex", 0)}


def test_a_portal_that_changed_its_answers_stops_nothing(answers):
    answers(lambda url: {"surprise": 1})
    found = read_portal("jobicy", "x", ask())
    assert (found.jobs, found.complete) == ([], True)
    found = read_portal("himalayas", "x", ask())
    assert (found.jobs, found.complete) == ([], False) and "unexpected answer" in found.note


def test_a_site_that_keeps_failing_is_left_alone(answers):
    asked = answers(lambda url: 503)
    for _ in range(5):
        with pytest.raises(FetchError):
            core.fetch("https://a.slow.example/1", attempts=1)
    assert len(asked) == core.PATIENCE
    answers(lambda url: "fine")
    assert core.fetch("https://other.example/") == "fine"


def test_one_companys_failing_workday_site_leaves_the_others_open(answers):
    """Workday gives each company a site of its own: several broken ones in a row don't stop the rest of the run."""
    answers(lambda url: 503 if "broken" in url else "fine")
    for n in range(core.PATIENCE + 2):
        with pytest.raises(FetchError):
            core.fetch(f"https://broken{n}.wd5.myworkdayjobs.com/wday/cxs/x/jobs", attempts=1)
    assert core.fetch("https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/jobs") == "fine"


@pytest.mark.parametrize(("wait", "requests"), [("600", 1), ("30", core.ATTEMPTS), ("", core.ATTEMPTS)])
def test_a_site_that_asks_for_fewer_requests_is_left_alone(monkeypatch, wait, requests):
    asked, naps = [], []
    monkeypatch.setattr(core, "_send", lambda url, *_: asked.append(url) or (429, {"Retry-After": wait}, b""))
    monkeypatch.setattr(time, "sleep", naps.append)
    for _ in range(3):
        found = read_portal("workable", "x", ask())
        assert not found.complete
    assert len(asked) == requests
    assert naps == {"600": [], "30": [30, 30, 30], "": [5, 10, 20]}[wait]
    core.trouble.clear()
    assert "asks for fewer requests" in read_portal("workable", "x", ask()).note


def test_workable_turning_its_search_readers_away_leaves_its_boards_open(monkeypatch):
    monkeypatch.setattr(core, "_send", lambda url, *_: (429, {"Retry-After": "600"}, b"") if "//jobs." in url else (200, {}, b"fine"))
    assert "asks for fewer requests" in read_portal("workable", "x", ask()).note
    assert "left alone" in read_portal("workable", "x", ask()).note  # the search waits for the next run
    assert core.fetch("https://apply.workable.com/api/v1/widget/accounts/acme") == "fine"  # the boards do not


def test_one_broken_oracle_server_does_not_stop_the_others(answers):
    answers(lambda url: 503 if "//bad" in url else "fine")
    for number in range(5):
        with pytest.raises(FetchError):
            core.fetch(f"https://bad{number}.fa.oraclecloud.com/", attempts=1)
    assert core.fetch("https://good.fa.oraclecloud.com/") == "fine"


def test_a_page_instead_of_data_is_named_in_the_note(answers):
    answers(lambda url: b"<html><head><title>Request blocked</title></head><body>...</body></html>")
    found = read_portal("nlx", "x", ask())
    assert "did not answer with JSON but: 'Request blocked'" in found.note
