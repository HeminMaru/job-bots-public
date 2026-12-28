"""Following a job board's link to the employer's own page."""

from datetime import date

from conftest import visible

from jobbots import core
from jobbots.core import FetchError, Job
from jobbots.links import employer_link, on_own_board, same_title
from jobbots.portals import Found
from jobbots.scope import Scope
from jobbots.store import Store

GUID = "6F202C58D5614823A16739AFE3A4B262"
TRACKER = ("https://jsv3.recruitics.com/redirect?rx_cid=1&rx_url=https%3A%2F%2Fjobs.northropgrumman.com%2Fcareers%2Fjob%2F134"
           "%3Fcode%3DJB-1")
SITES = {
    f"https://rr.jobsyn.org/{GUID}10": "https://www.metlifecareers.com/ml/JobDetail/21896",
    "https://rr.jobsyn.org/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA10": TRACKER,
    "https://ipc.us/t/C065": "https://careers.example.com/job/7",
}


def step(url):
    return SITES.get(url, "")


def test_the_exchange_leads_to_the_employer():
    for link in (f"https://nlx.jobsyn.org/{GUID}1", f"https://usnlx.com/whippany-nj/it-auditor/{GUID}/job/",
                 f"https://metlife.dejobs.org/whippany-nj/it-auditor/{GUID}/job/?vs=1"):
        assert employer_link(link, step) == "https://www.metlifecareers.com/ml/JobDetail/21896"


def test_an_ad_tracker_is_seen_through():
    link = employer_link("https://nlx.jobsyn.org/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA1", step)
    assert link == "https://jobs.northropgrumman.com/careers/job/134?code=JB-1"
    assert employer_link("https://ipc.us/t/C065", step) == "https://careers.example.com/job/7"


def test_a_page_that_leads_nowhere_else_has_no_employer_page():
    assert employer_link("https://jobs.utah.gov/jsp/utjobs/single-job?j=1", step) == ""  # never asked
    assert employer_link("https://ipc.us/t/GONE", step) == ""


def test_a_site_that_does_not_answer_is_asked_again_later():
    def down(url):
        raise FetchError("rr.jobsyn.org: TimeoutError")

    assert employer_link(f"https://nlx.jobsyn.org/{GUID}1", down) is None


def test_only_one_request_per_hop_and_robots_is_obeyed(monkeypatch):
    asked = []
    monkeypatch.setattr(core, "allowed", lambda url: "ipc.us" not in url)

    def send(url, data, headers, timeout):
        asked.append(url)
        return 302, {"Location": SITES[url]}, b""

    monkeypatch.setattr(core, "_send", send)
    assert employer_link(f"https://nlx.jobsyn.org/{GUID}1") == "https://www.metlifecareers.com/ml/JobDetail/21896"
    assert asked == [f"https://rr.jobsyn.org/{GUID}10"]  # the employer's page itself is not opened
    assert employer_link("https://ipc.us/t/C065") == ""


def test_the_portal_sees_the_employer_page_and_lists_do_not_undo_it(url, clock):
    store = Store(url, date.fromisoformat(clock.ago(0)), Scope(titles=["auditor"], skip_days=21))
    exchange = Job("IT Auditor", "MetLife", "", f"https://nlx.jobsyn.org/{GUID}1",
                   f"https://usnlx.com/whippany-nj/it-auditor/{GUID}/job/", "nlx", clock.ago(1))
    store.save("bot nlx", Found([exchange]))
    [waiting] = store.to_follow(["nlx"], 10)
    store.followed(waiting, "https://www.metlifecareers.com/ml/JobDetail/21896")
    assert store.to_follow(["nlx"], 10) == []
    clock.later(days=1)
    store.save("bot nlx", Found([exchange]))  # the list shows it again, with its own link
    row = store.db.execute("SELECT apply_url FROM open_jobs").fetchone()
    assert row["apply_url"] == "https://www.metlifecareers.com/ml/JobDetail/21896"
    assert [j.apply_url for j in visible(store)] == [f"https://nlx.jobsyn.org/{GUID}1"]  # kept as the list gave it


def test_none_found_is_not_looked_for_again(url, clock):
    store = Store(url, date.fromisoformat(clock.ago(0)), Scope(titles=["auditor"], skip_days=21))
    store.save("bot nlx", Found([Job("IT Auditor", "Utah", "", "https://jobs.utah.gov/j?j=1",
                                     f"https://usnlx.com/x/it-auditor/{'B' * 32}/job/", "nlx", clock.ago(1))]))
    [job] = store.to_follow(["nlx"], 10)
    store.followed(job, "")
    assert store.to_follow(["nlx"], 10) == []
    assert store.db.execute("SELECT apply_url FROM open_jobs").fetchone()["apply_url"] == "https://jobs.utah.gov/j?j=1"


def test_a_hidden_job_is_found_on_the_employers_board():
    def read(board):
        if (board.system, board.slug) == ("ashby", "latent"):
            return [Job("Security Engineer", "Latent", "", "https://jobs.ashbyhq.com/latent/64e0/application", "", "ashby")]
        raise FetchError("no such board", 404)

    assert on_own_board("Latent", "Security Engineer (Remote)", read) == "https://jobs.ashbyhq.com/latent/64e0/application"
    assert on_own_board("Latent", "Security Engineer II", read) == ""  # only the same title counts

    def busy(board):
        raise FetchError("busy", 503)

    assert on_own_board("Latent", "Security Engineer", busy) is None


def test_a_hidden_job_takes_its_twins_link(url, clock):
    store = Store(url, date.fromisoformat(clock.ago(0)), Scope(titles=["security"], skip_days=21))
    store.save("bot himalayas", Found([
        Job("Security Engineer - Remote", "Latent", "", "https://himalayas.app/companies/latent/jobs/se?utm_source=api",
            "https://himalayas.app/companies/latent/jobs/se", "himalayas", clock.ago(1)),
        Job("Security Analyst", "Latent", "", "https://himalayas.app/companies/latent/jobs/sa",
            "https://himalayas.app/companies/latent/jobs/sa", "himalayas", clock.ago(1))]))
    store.save("ashby latent", Found([Job("Security Engineer", "Latent", "", "https://jobs.ashbyhq.com/latent/1/application",
                                          "https://jobs.ashbyhq.com/latent/1", "ashby", clock.ago(1))]))
    assert store.follow_twins(["himalayas"], same_title) == 1
    [left] = store.to_follow(["himalayas"], 10)
    assert left.title == "Security Analyst"
    links = {r["title"]: r["apply_url"] for r in store.db.execute("SELECT title, apply_url FROM open_jobs")}
    assert links["Security Engineer - Remote"] == "https://jobs.ashbyhq.com/latent/1/application"


def test_known_boards_come_before_guesses():
    from jobbots.links import on_own_board
    asked = []

    def read(board):
        asked.append((board.system, board.slug))
        if board.slug == "Careers":
            return [Job("Cybersecurity Technical Analyst II", "bannerhealth", "", "https://x/apply", "https://x", "workday", "")]
        return []

    link = on_own_board("Banner Health", "Cybersecurity Technical Analyst II", read=read,
                        known=[("workday", "Careers", "bannerhealth.wd108.myworkdayjobs.com"), ("oracle", "x", "y")])
    assert link == "https://x/apply" and asked == [("workday", "Careers")]


def test_a_link_that_ends_on_another_job_site_takes_the_job_away_for_good(url, clock):
    store = Store(url, date.fromisoformat(clock.ago(0)), Scope(titles=["auditor"], skip_days=21))
    exchange = Job("IT Auditor", "Acme", "", f"https://nlx.jobsyn.org/{GUID}1",
                   f"https://usnlx.com/x/it-auditor/{GUID}/job/", "nlx", clock.ago(1))
    store.save("bot nlx", Found([exchange]))
    [job] = store.to_follow(["nlx"], 10)
    store.not_direct(job)
    assert store.db.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 0
    clock.later(days=1)
    store.save("bot nlx", Found([exchange]))  # the list shows it again: it stays away
    assert store.db.execute("SELECT count(*) AS n FROM jobs").fetchone()["n"] == 0
