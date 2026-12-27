"""Whole runs of the bots against pretend sites."""

import threading
import time
from dataclasses import replace
from datetime import date

import pytest
from conftest import visible

from jobbots import boards, bots, cli, gather, pages, reading, search
from jobbots.boards import Board
from jobbots.bots import EVERY, Crew, Part, read_lead
from jobbots.core import FetchError, Job, name_key
from jobbots.gather import Run
from jobbots.portals import Found, Lead
from jobbots.scope import Scope
from jobbots.store import Store


def test_nothing_is_read_twice(site, clock):
    site.add("1", "Security Analyst", 5)
    site.add("2", "Security Guard", 4)
    site.add("3", "Senior Security Engineer", 3, "5+ years of experience")
    assert site.run() == ["Security Analyst", "Senior Security Engineer"]  # seniority is for the portal to judge
    assert (site.lists, sorted(site.opened)) == (1, ["1", "2", "3"])  # every job's description, whatever its title
    assert len(site.run()) == 2
    assert (site.lists, len(site.opened)) == (1, 3)
    clock.later(days=1)
    site.add("4", "Security Specialist", 0)
    assert len(site.run()) == 3
    assert (site.lists, site.opened[3:]) == (2, ["4"])


def test_a_run_leaves_what_the_portal_needs(site):
    site.add("1", "Security Analyst", 5, "Requirements:</p><p>2+ years of experience</p><p>NIST")
    site.run()
    (row,) = site.rows("SELECT title, company, reading FROM open_jobs")
    assert (row["company"], row["reading"]["years"], row["reading"]["asks"]) == ("Acme", 2, [[1.0, ["NIST"]]])
    (run,) = site.rows("SELECT value FROM last_run")
    assert run["value"]["places"] == {"Lever": [1, 1]} and run["value"]["ended"] >= run["value"]["began"]


def test_new_rules_read_the_saved_postings_again(site, monkeypatch):
    site.add("1", "Security Analyst", 5)
    site.run()
    monkeypatch.setattr(cli, "VERSION", "next")
    monkeypatch.setattr(cli, "read", lambda *_: {"years": 9})
    site.run()
    # The text is not kept, so the posting is opened again to work it out by the new rules.
    assert site.rows("SELECT reading FROM open_jobs") == [{"reading": {"years": 9}}] and site.opened == ["1", "1"]


def test_a_description_that_could_not_be_read_is_tried_again(site, monkeypatch):
    site.add("1", "Security Analyst", 5)
    monkeypatch.setattr(gather, "describe", lambda job: (_ for _ in ()).throw(FetchError("busy", 503)))
    site.run()
    assert site.rows("SELECT description FROM jobs") == [{"description": None}]
    monkeypatch.setattr(gather, "describe", site.describe)
    site.run()
    assert site.opened == ["1"] and site.lists == 1


def test_every_job_is_saved_and_a_wider_field_finds_it(site):
    site.add("1", "Head Chef", 2)
    site.add("2", "Security Analyst", 22)
    assert site.run() == [] and site.rows("SELECT title FROM jobs") == [{"title": "Head Chef"}]
    (site.out / "s.toml").write_text('titles = ["chef"]\nskip_days = 21')
    assert site.run() == ["Head Chef"] and site.opened == ["1"]


def test_closed_and_busy(site, clock):
    site.add("1", "Security Analyst", 2)
    site.add("2", "Security Engineer", 2)
    site.run()
    clock.later(days=1)
    site.down = True
    assert len(site.run()) == 2  # a busy site closes nothing
    del site.jobs["2"]
    assert site.rows("SELECT value FROM last_run")[0]["value"]["problems"]
    site.down = False
    assert site.run() == ["Security Analyst"] and len(site.rows("SELECT 1 FROM jobs")) == 2


def test_bots_of_different_boards_work_side_by_side_but_one_bot_never_twice(site, url, capsys):
    other = Store(url, date.today())
    assert other.claim({"companies"}, EVERY) == {"companies"}
    site.add("1", "Security Analyst", 2)
    scope = Scope(titles=["security"])
    assert cli.run(url, scope, [], {"companies"}) == 2  # that bot is at work elsewhere
    assert "another run is at work with: companies" in capsys.readouterr().err
    assert cli.run(url, scope, [], {"lever", "companies"}) == 0  # the free one goes ahead alone
    other.close()
    assert cli.run(url, scope, [], {"companies"}) == 0


def test_only_the_upkeep_deletes_old_jobs_and_checks_links(site, clock):
    site.add("1", "Security Analyst", 2)
    site.run()
    clock.later(days=30)  # the job is past the age limit
    args = ["-c", str(site.out / "c.txt"), "--scope", str(site.out / "s.toml")]
    site.down = True  # so that the board's own list does not touch it
    assert cli.main(["--bot", "lever", *args]) == 0
    assert len(site.rows("SELECT 1 FROM jobs")) == 1
    assert cli.main(["--bot", "upkeep", *args]) == 0
    assert site.rows("SELECT 1 FROM jobs") == []


def test_last_run_joins_the_latest_run_of_each_set_of_bots(site, url):
    store = Store(url, date.today())
    store.keep_run({"lever"}, {"began": 1, "ended": time.time() - 60, "problems": ["Lever: busy"], "places": {}})
    store.keep_run({"nlx"}, {"began": 2, "ended": time.time(), "problems": ["Exchange: slow"], "places": {"x": [1, 0]}})
    store.keep_run({"lever"}, {"began": 3, "ended": time.time() - 30, "problems": [], "places": {"x": [2, 0]}})
    joined = site.rows("SELECT value FROM last_run")[0]["value"]
    assert joined["problems"] == ["Exchange: slow"]  # Lever's newer run went well
    assert joined["ended"] > time.time() - 5 and joined["places"] == {"x": [2, 0]}
    store.close()


def test_the_address_of_the_database_is_never_shown(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("DATABASE_URL", "postgresql://bots:hidden-word@127.0.0.1:1/x")
    (tmp_path / "s.toml").write_text('titles = ["security"]')  # the real one is in the private repository
    assert cli.main(["--scope", str(tmp_path / "s.toml")]) == 1
    assert "hidden-word" not in "".join(capsys.readouterr())


def test_time_between_runs():
    assert [cli.seconds(x) for x in ("30m", "2h", "1d")] == [1800, 7200, 86_400]


def test_a_reading_has_every_name_the_portal_uses():
    found = reading.read("Security Analyst", "Austin, TX", "Entry-level position.\nRequirements:\nNIST\nMust be a U.S. citizen\nCurrently enrolled in a degree program\nPaid per accepted task")
    assert found["beginner"] and found["students"] and found["gig"] and found["clearance"] and not found["graduates"]
    assert set(found) == {"years", "years_text", "years_firm", "years_wished", "beginner", "seasoned", "students", "graduates", "gig", "clearance", "guarding",
                          "asks", "pay_min", "pay_max", "setting", "kind", "sponsors", "degree", "shifts", "travel", "reports_to", "contact", "contact_is"}


# The crew.


def test_urgent_work_goes_first_and_a_failure_stops_nothing(monkeypatch):
    monkeypatch.setitem(bots.AT_ONCE, "a", 1)
    crew, gate, order = Crew(), threading.Event(), []
    crew.add("a", order.append, lambda: gate.wait(5) and "first")
    crew.add("a", order.append, lambda: "boards")
    crew.add("a", order.append, lambda: 1 / 0)
    crew.add("a", lambda x: crew.add("b", order.append, lambda: x + " led on"), lambda: "posting", urgent=True)
    gate.set()
    crew.run(lambda: None, 60)
    crew.stop()
    assert sorted(order) == ["boards", "first", "posting led on"] and "ZeroDivisionError" in crew.notes[0]
    assert order.index("first") < order.index("boards")


def test_the_page_is_updated_while_the_crew_works():
    crew, shown = Crew(), []
    crew.add("a", lambda _: None, time.sleep, 0.3)
    crew.run(lambda: shown.append(1), 0.1)
    crew.stop()
    assert len(shown) >= 2


def test_work_not_begun_by_the_deadline_is_left_for_the_next_run():
    crew, done = Crew(), []
    for i in range(6):
        crew.add("a", done.append, time.sleep, 0.05)
    crew.deadline = time.monotonic() + 0.08
    crew.run(lambda: None, 1)
    crew.stop()
    assert 1 <= len(done) < 6 and len(done) + crew.dropped == 6


def test_a_board_that_is_gone_is_an_answer_and_one_that_fails_is_not(monkeypatch):
    def read(board, tag):
        if board.slug == "gone":
            raise FetchError("no", 404)
        if board.slug == "busy":
            raise FetchError("later", 429)
        return [Job("Security Analyst", "fine", "", "u", "u", "lever")], "v2"

    monkeypatch.setattr(bots, "read_if_changed", read)
    gone, busy, fine = (read_lead(Lead(Board("lever", name), "Acme Inc"), []) for name in ("gone", "busy", "fine"))
    assert (gone.complete, gone.full, gone.jobs) == (True, True, [])
    assert (busy.complete, busy.note) == (False, "later")
    assert (fine.jobs[0].company, fine.tag) == ("Acme Inc", "v2")


def test_a_careers_page_without_dates_is_dated_by_its_postings(url, monkeypatch, clock):
    def read(job):
        job.posted = clock.ago(int(job.title[-1]))
        return "NIST"

    page = "https://careers.ey.example/search/"
    found = [Job(f"Security Analyst {n}", "ey", "", f"https://careers.ey.example/{n}", f"https://careers.ey.example/{n}", "careers page") for n in (1, 2)]
    found.append(Job("Security Analyst 3", "ey", "", "https://x.applytojob.com/3", "https://x.applytojob.com/3", "jazzhr"))  # these never tell
    asked = []
    monkeypatch.setattr(gather, "sap_jobs", lambda *a: asked.append(a) or found)
    monkeypatch.setattr(gather, "read_posting", read)
    scope = Scope(titles=["security"], locations=["United States"], portal_searches=["cyber"], skip_days=21)
    store = Store(url, date.fromisoformat(clock.ago(0)), scope)
    for _ in range(2):
        run = Run(scope, [page], store, {"companies"}, "")
        run.start()
        run.crew.run(lambda: None, 60)
        run.finish()
    assert [a[:3] for a in asked] == [(page, ["cyber"], "United States")]  # once a day is enough
    assert {(j.title[-1], j.posted, j.description) for j in visible(store)} == {("1", clock.ago(1), "NIST"), ("2", clock.ago(2), "NIST"), ("3", "", None)}


def run_once(store, scope, team):
    run = Run(scope, [], store, team, "")
    run.start()
    run.crew.run(lambda: None, 60)
    run.finish()
    return run


def test_every_known_board_of_each_system_is_read_in_turn(url, monkeypatch, clock):
    read = []
    monkeypatch.setattr(gather, "read_lead", lambda lead, *_: read.append(lead.board.system) or Found([], full=True))
    scope = Scope(titles=["security"], skip_days=21)
    store = Store(url, date.fromisoformat(clock.ago(0)), scope)
    systems = ("workable", "smartrecruiters", "bamboohr", "paylocity")
    store.add_leads([Lead(Board(system, "acme")) for system in systems])  # none of them in the companies file
    run_once(store, scope, set(systems))
    assert sorted(read) == sorted(systems)


def test_bamboohr_jobs_are_dated_by_their_postings(url, monkeypatch, clock):
    def posting(n):
        link = f"https://acme.bamboohr.com/careers/{n}"
        return Job(f"Security Analyst {n}", "acme", "Austin, TX", link, link, "bamboohr", detail_url=f"{link}/detail")

    def describe(job):
        job.posted = clock.ago(int(job.title.split()[-1]))
        return "NIST"

    monkeypatch.setattr(bots, "read_if_changed", lambda board, tag: ([posting(1), posting(40)], ""))  # the list gives no dates
    monkeypatch.setattr(gather, "describe", describe)
    scope = Scope(titles=["security"], locations=["United States"], skip_days=21)
    store = Store(url, date.fromisoformat(clock.ago(0)), scope)
    store.add_leads([Lead(Board("bamboohr", "acme"), interest=1)])
    run_once(store, scope, {"bamboohr"})
    assert [(j.title, j.posted) for j in visible(store)] == [("Security Analyst 1", clock.ago(1))]  # the other is past the age limit
    too_old = [r["job_url"] for r in store.db.execute("SELECT job_url FROM too_old")]
    assert too_old == ["https://acme.bamboohr.com/careers/40"]  # so that its posting is not opened again


def test_a_posting_shows_the_board_its_link_does_not_name(url, monkeypatch, clock):
    scope = Scope(titles=["security"], skip_days=21)
    store = Store(url, date.fromisoformat(clock.ago(0)), scope)
    link = "https://recruiting.paylocity.com/recruiting/Jobs/Details/3"
    search = "https://jobs.workable.com/view/AbC/security-analyst"  # the pages of Workable's job search name no board
    store.save("bot opendata", Found([Job("Security Analyst", "10,000 Degrees", "Austin, TX", link, link, "paylocity", clock.ago(1),
                                          seen=time.time() - 3600)]))
    store.save("bot workable", Found([Job("Security Analyst", "Acme", "Austin, TX", search, search, "workable", clock.ago(1))]))
    opened, read = [], []
    monkeypatch.setattr(gather, "read_page", lambda url, follow: opened.append(url) or ([Board("paylocity", "g1")], []))
    monkeypatch.setattr(gather, "read_lead", lambda lead, *_: read.append(lead.board.slug) or Found([]))
    monkeypatch.setattr(gather, "read_portal", lambda *_: Found([]))
    for _ in range(2):
        run_once(store, scope, {"paylocity", "workable"})
    assert opened == [link]  # once known, the board is not looked for again
    assert store.boards_by_company(["paylocity"]) == {("paylocity", name_key("10,000 Degrees")): Board("paylocity", "g1")}
    assert read == ["g1"]  # read too, though the open data showed its jobs: once, as the second run is within the hour


@pytest.mark.parametrize(("team", "minutes"), [({"greenhouse"}, 50), ({"greenhouse", "upkeep"}, 40)])
def test_only_the_upkeep_stops_reading_early(url, monkeypatch, team, minutes):
    """The upkeep keeps the end of its time for checking links; the other bots read for all of theirs."""
    left = []
    monkeypatch.setattr(cli.faulthandler, "dump_traceback_later", lambda *_, **__: None)
    monkeypatch.setattr(Run, "start", lambda self: left.append((self.crew.deadline - time.monotonic()) / 60))
    assert cli.run(url, Scope(titles=["security"]), [], team, within=50 * 60) == 0
    assert minutes - 1 < left[0] <= minutes


def test_jobs_outside_the_field_wait_while_the_database_is_nearly_full(url, monkeypatch, clock):
    asked, back = [], {}
    monkeypatch.setattr(gather, "read_portal", lambda name, part, ask: asked.append(part) or back.update({part: ask.since}) or Found([]))
    scope = Scope(titles=["cyber"], nearby_titles=["software engineer"], skip_days=21)
    store = Store(url, date.fromisoformat(clock.ago(0)), scope)
    assert store.size() > 0 and store.limit() == 0  # no limit is set here; Neon sets its plan's
    monkeypatch.setattr(Store, "limit", lambda self: 1024 * 2**20)
    monkeypatch.setattr(Store, "size", lambda self: 800 * 2**20)
    assert run_once(store, scope, {"nlx"}).crew.notes == []
    assert asked == ["title:(cyber)", 'title:("software engineer")']
    assert back["title:(cyber)"] == back['title:("software engineer")'] < time.time() - 20 * 86_400  # both to the age limit
    clock.later(hours=2)
    monkeypatch.setattr(Store, "size", lambda self: 900 * 2**20)  # past four fifths of it
    run = run_once(store, scope, {"nlx"})
    assert asked[2:] == ["title:(cyber)"] and "nearly full (900 of 1024 MB)" in run.crew.notes[0]


def test_the_parts_of_a_portal_share_its_searches(url, monkeypatch, clock):
    """Split in parts (plan.py), a portal's searches are shared between them: each asked once, by one part."""
    asked, every = [], [f"title:(search {n})" for n in range(10)]  # long lists of titles make several searches
    monkeypatch.setattr(gather, "read_portal", lambda name, part, ask: asked.append(part) or Found([]))
    monkeypatch.setitem(gather.PORTALS, "nlx", replace(gather.PORTALS["nlx"], parts=lambda scope: every))
    scope = Scope(titles=["cyber"], skip_days=21)
    store = Store(url, date.fromisoformat(clock.ago(0)), scope)
    shares = []
    for k in (1, 2):
        asked.clear()
        run = Run(scope, [], store, {"nlx"}, "", bots.Part(k, 2))
        run.start()
        run.crew.run(lambda: None, 60)
        shares.append(list(asked))
    assert sorted(shares[0] + shares[1]) == sorted(every) and all(shares) and not set(shares[0]) & set(shares[1])


# Runs with Google.


@pytest.fixture
def google(monkeypatch, url, clock):
    """A pretend SerpApi, and a run that has only the Google bot."""
    made = []

    def serpapi(key, path="search.json", **params):
        if path == "account.json":
            return {"total_searches_left": google.left}
        made.append(params["q"])
        link = "https://www.linkedin.com/jobs/view/1"
        return {"jobs_results": [{"title": "Security Analyst", "company_name": "Acme", "location": "Austin, TX", "description": "NIST",
                                  "detected_extensions": {"posted_at": "2 days ago"}, "apply_options": [{"link": link}]}]}

    def start(**settings):
        scope = Scope(titles=["security"], locations=["United States"], skip_days=21, google_titles=["a", "b", "c"], **settings)
        store = Store(url, date.fromisoformat(clock.ago(0)), scope)
        run = Run(scope, [], store, {"google"}, "key")
        run.start()
        run.crew.run(lambda: None, 60)
        run.finish()
        return run, store

    google = type("Google", (), {"left": 250, "made": made, "start": staticmethod(start)})
    monkeypatch.setattr(search, "_serpapi", serpapi)
    monkeypatch.setattr(gather, "read_if_changed", lambda board, tag: ([], ""))
    return google


def test_google_searches_take_turns_and_stop_at_the_days_limit(google, clock):
    google.start(google_per_day=2, google_when="in the last 3 days")
    assert google.made == ["a United States in the last 3 days", "b United States in the last 3 days"]
    _, store = google.start(google_per_day=2)
    assert len(google.made) == 2  # starting again the same day uses none
    assert [tuple(r.values()) for r in store.db.execute("SELECT title, found FROM searches ORDER BY id")] == [("a", 1), ("b", 0)]
    clock.later(days=1)
    google.start(google_per_day=2)
    assert [q[0] for q in google.made] == ["a", "b", "c", "a"]


def test_google_stops_when_the_account_is_empty(google):
    google.left = 1
    google.start(google_per_day=7)
    assert len(google.made) == 1


def test_a_failed_search_is_counted_and_not_repeated(google, monkeypatch):
    def broken(url, *_, **__):
        if "account" in url:
            return {"total_searches_left": 250}
        raise FetchError("down", 503)

    monkeypatch.undo()
    monkeypatch.setattr(search, "fetch_json", broken)
    _, store = google.start(google_per_day=1)
    assert store.searches_since(0) == 1


def test_a_linkedin_posting_leads_to_the_companys_own_board(google, monkeypatch):
    read = []

    def board(board, tag):
        read.append(board)
        if board != Board("lever", "acme"):
            raise FetchError("none", 404)
        return [Job("Security Analyst", "acme", "Austin, TX", "https://a.co/1", "https://a.co/1", "lever", "2 days ago", text="NIST")], ""

    monkeypatch.setattr(gather, "read_if_changed", board)
    monkeypatch.setattr(bots, "read_if_changed", board)
    _, store = google.start(google_per_day=1)
    assert {j.source for j in visible(store)} == {"linkedin (via google)", "lever"}


# Checks of single links.


def test_links_that_no_list_has_shown_lately_are_checked_daily(url, monkeypatch, clock):
    answers = {"https://a.co/1": True, "https://a.co/2": False, "https://a.co/3": None}
    asked = []
    monkeypatch.setattr(gather, "is_open", lambda url: asked.append(url) or answers[url])
    scope = Scope(titles=["security"], skip_days=21)
    store = Store(url, date.fromisoformat(clock.ago(0)), scope)
    store.save("google", Found([Job(f"Security {n}", "Acme", "", u, u, "google jobs", clock.ago(1), text="x") for n, u in enumerate(answers)]))

    def check():
        run = Run(scope, [], store, set(), "")
        run.check()
        run.crew.run(lambda: None, 60)
        run.finish()
        return [j.title for j in visible(store)]

    assert check() == ["Security 0", "Security 2"]
    assert check() == ["Security 0", "Security 2"] and len(asked) == 3
    store.db.execute("UPDATE jobs SET last_seen = 1, link_day = NULL")
    assert check() == ["Security 0"]  # days later, only the one that can be confirmed is still shown


@pytest.mark.parametrize(("answer", "expected"), [
    ({"content": {"sections": {"jobDescription": {"title": "Job", "text": "NIST"}}}}, True),
    ({"jobAd": {"sections": {"jobDescription": {"title": "Job", "text": "NIST"}}}}, True),  # the address an earlier version saved
    ({"surprise": 1}, None), ([], None), (FetchError("gone", 404), False), (FetchError("busy", 503), None),
])
def test_still_open_takes_only_a_clear_answer_for_closed(monkeypatch, answer, expected):
    def fetch_json(url):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(boards, "fetch_json", fetch_json)
    assert gather.still_open(Job("A", "Acme", "", "u", "u", "smartrecruiters", detail_url="https://sr.example/1")) is expected


@pytest.mark.parametrize(("page", "answer"), [
    ("<p>Join us</p>", True),
    ("<p>This job is no longer available.</p>", False),
    ('<script type="application/ld+json">{"@type": "JobPosting", "title": "A", "validThrough": "2020-01-01"}</script>', False),
])
def test_is_open(monkeypatch, page, answer):
    monkeypatch.setattr(pages, "allowed", lambda url: True)
    monkeypatch.setattr(pages, "fetch", lambda url, **_: page)
    assert pages.is_open("https://acme.example/1") is answer
    assert pages.is_open("https://www.linkedin.com/jobs/view/1") is None


def test_a_read_that_never_ends_cannot_hold_the_run(monkeypatch):
    """Past the time limit (and a short grace), reads still going are left for the next run: the run ends on time."""
    import threading
    monkeypatch.setattr(bots, "GRACE", 0.3)
    crew = bots.Crew()
    stuck = threading.Event()
    got = []
    crew.add("slow-site", got.append, lambda: stuck.wait(30) and "late")  # never answers in time
    crew.add("fast-site", got.append, lambda: "quick")
    crew.deadline = time.monotonic() + 0.2
    began = time.monotonic()
    crew.run(lambda: None, 60)
    stuck.set()
    assert time.monotonic() - began < 3
    assert got == ["quick"]
    assert crew.dropped == 1
    assert any("left for the next run" in n for n in crew.notes)


def test_a_public_log_names_no_company_or_site(site, capsys):
    """A public repository's logs can be read by anyone: with --public-log the notes are only counted there, and
    kept in the database as before."""
    site.add(1, "Security Analyst", 1)
    site.down = True  # gives a note that names the company's board
    args = ["--bot", "companies", "-c", str(site.out / "c.txt"), "--scope", str(site.out / "s.toml")]
    assert cli.main([*args, "--public-log"]) == 0
    said = capsys.readouterr()
    assert "acme" not in (said.out + said.err).lower()
    assert "notes, kept in the database" in said.err
    kept = site.rows("SELECT value FROM notes WHERE name = 'last_run'")[0]["value"]
    assert any("acme" in note for note in kept["problems"])
    site.clock.later(days=1)
    assert cli.main(args) == 0  # without it, as on a private repository or a server
    assert "acme is busy" in capsys.readouterr().err


def test_only_what_a_description_says_is_kept(site):
    site.add("1", "Head Chef", 2, "Requirements:</p><p>3+ years in a busy kitchen")
    site.run()
    (row,) = site.rows("SELECT fits, description, reading FROM jobs")
    assert (row["fits"], row["description"], row["reading"]["years"]) == (False, "", 3)  # read, though not in the field


def test_a_posting_keeps_the_skills_each_line_names_not_its_text():
    from jobbots.reading import read, skills_named
    assert skills_named("Experience with Splunk or QRadar, and penetration tests") == ["Splunk", "QRadar", "penetration testing"]
    assert skills_named("We value it here") == []  # "IT" only when written in capitals
    said = read("Analyst", "", "Requirements:\nHands-on Splunk and SIEM work\nGreat communication skills")
    assert said["asks"] == [[1.0, ["Splunk", "SIEM"]]]  # the line without a skill is not kept


def test_the_portal_may_list_every_open_job(site):
    site.add("1", "Security Analyst", 0)
    site.add("2", "Head Chef", 0)
    site.run()
    assert site.rows("SELECT title, fits FROM listed_jobs ORDER BY title") == [
        {"title": "Head Chef", "fits": False}, {"title": "Security Analyst", "fits": True}]
    assert [r["title"] for r in site.rows("SELECT title FROM open_jobs")] == ["Security Analyst"]  # as before


def test_the_workday_bot_on_its_own_works_through_every_due_site(url, monkeypatch, clock):
    """In a run of its own the Workday bot reads sites for all of its time; sharing a run, only for a short while.
    One site whose reading goes wrong in any way does not stop the others."""
    read = []

    def read_lead(lead, *_):
        read.append(lead.board.host)
        if lead.board.host.startswith("odd"):
            raise RuntimeError("an answer nobody expected")
        return Found([])

    monkeypatch.setattr(gather, "read_lead", read_lead)
    monkeypatch.setattr(gather, "_WORKDAY_SECONDS", 0)  # sharing a run, no time for them at all
    scope = Scope(titles=["security"], skip_days=21)
    store = Store(url, date.fromisoformat(clock.ago(0)), scope)
    hosts = ["odd.wd1.myworkdayjobs.com", "acme.wd1.myworkdayjobs.com", "beta.wd5.myworkdayjobs.com"]
    store.add_leads([Lead(Board("workday", "Ext", host), interest=1) for host in hosts])
    run_once(store, scope, {"workday", "greenhouse"})
    assert read == []
    store.db.execute("DELETE FROM reads WHERE origin = 'bot workday'")
    run_once(store, scope, {"workday"})
    assert sorted(read) == sorted(hosts)


def test_the_parts_of_a_split_bot_share_its_boards_and_work_side_by_side(url, monkeypatch, clock):
    """Each board falls to exactly one part, the same every run, and the parts' runs never stop one another."""
    parts = [Part(k, 8) for k in range(1, 9)]
    origins = [f"bot workday host{n}.wd1.myworkdayjobs.com Ext" for n in range(400)]
    assert all(sum(p.holds(o) for p in parts) == 1 for o in origins)
    assert min(sum(p.holds(o) for o in origins) for p in parts) > 20  # roughly even

    store = Store(url, date.fromisoformat(clock.ago(0)))
    assert store.claim({"workday"}, EVERY, "1/8") == {"workday"}
    other = Store(url, date.fromisoformat(clock.ago(0)))
    assert other.claim({"workday"}, EVERY, "2/8") == {"workday"}  # another part goes ahead
    assert other.claim({"workday"}, EVERY, "1/8") == set()  # the same part never twice
    other.close()

    read = []
    monkeypatch.setattr(gather, "read_lead", lambda lead, *_: read.append(lead.board.host) or Found([]))
    scope = Scope(titles=["security"], skip_days=21)
    hosts = [f"c{n}.wd1.myworkdayjobs.com" for n in range(40)]
    store.add_leads([Lead(Board("workday", "Ext", h), interest=1) for h in hosts])
    for p in (Part(1, 2), Part(2, 2)):
        run = Run(scope, [], store, {"workday"}, "", p)
        run.start()
        run.crew.run(lambda: None, 60)
        run.finish()
    assert sorted(read) == sorted(hosts)  # every board once, by one part or the other


def test_a_run_too_soon_after_the_last_does_nothing(site, url, capsys):
    """The schedule tries every hour; a bot works only when its last run began long enough ago."""
    scope = Scope(titles=["security"])
    assert cli.run(url, scope, [], {"companies"}, gap=3600) == 0
    assert "not needed" not in capsys.readouterr().out
    assert cli.run(url, scope, [], {"companies"}, gap=3600) == 0
    assert "so this one is not needed" in capsys.readouterr().out
    assert cli.run(url, scope, [], {"workday"}, gap=3600, part=Part(1, 2)) == 0
    assert "not needed" not in capsys.readouterr().out
    assert cli.run(url, scope, [], {"workday"}, gap=3600, part=Part(3, 4)) == 0  # a part of another split: too soon too
    assert "not needed" in capsys.readouterr().out


def test_parts_of_one_round_never_hold_each_other_back(site, url, capsys, monkeypatch):
    """A part that waited for a slot still works, though other parts of its round are done already."""
    scope = Scope(titles=["security"])
    monkeypatch.setenv("GITHUB_RUN_ID", "41")
    assert cli.run(url, scope, [], {"workday"}, gap=3600, part=Part(1, 2)) == 0
    assert cli.run(url, scope, [], {"workday"}, gap=3600, part=Part(2, 2)) == 0
    assert "not needed" not in capsys.readouterr().out
    monkeypatch.setenv("GITHUB_RUN_ID", "42")  # the next hour's try
    assert cli.run(url, scope, [], {"workday"}, gap=3600, part=Part(2, 2)) == 0
    assert "not needed" in capsys.readouterr().out


def test_only_company_board_bots_can_be_split():
    with pytest.raises(SystemExit):
        cli.main(["--bot", "google", "--part", "1/2"])
    with pytest.raises(SystemExit):
        cli.main(["--bot", "workday", "--part", "3/2"])


def test_every_run_goes_into_the_run_log(site, url, capsys):
    """What each run read and found is kept, also for a run that was not needed or found its bots busy, so that the
    bots can be tuned over weeks (--history)."""
    site.add("1", "Security Analyst", 2)
    site.add("2", "Chef", 2)
    assert site.run() == ["Security Analyst"]
    (done,) = site.rows("SELECT * FROM run_log")
    assert (done["bots"], done["outcome"]) == ("companies upkeep", "done")
    lever = done["stats"]["places"]["lever"]
    assert (lever["due"], lever["read"], lever["new"], lever["new_fits"], lever.get("failed", 0)) == (1, 1, 2, 1, 0)
    assert "greenhouse" not in done["stats"]["places"]  # nothing happened there
    assert done["stats"]["places"]["postings"]["described"] >= 1
    assert done["stats"]["turns"]["lever"]["known"] == 1
    out = capsys.readouterr().out
    assert "lever" in out and "new_fits" in out and "described" in out  # the counts in the log, which name no company

    scope = Scope(titles=["security"])
    assert cli.run(url, scope, [], {"companies"}, gap=3600) == 0  # the last run of these bots, alone, is not known yet
    assert cli.run(url, scope, [], {"companies"}, gap=3600) == 0
    other = Store(url, date.today())
    other.claim({"companies"}, EVERY)
    assert cli.run(url, scope, [], {"companies"}) == 2
    other.close()
    assert [r["outcome"] for r in site.rows("SELECT outcome FROM run_log ORDER BY id")] == ["done", "done", "not needed", "busy"]

    site.down = True
    site.clock.later(hours=2)
    site.run()
    last = site.rows("SELECT stats FROM run_log ORDER BY id DESC LIMIT 1")[0]["stats"]["places"]["lever"]
    assert (last["read"], last["failed"]) == (1, 1)

    capsys.readouterr()
    assert cli.main(["--history", "7"]) == 0
    out = capsys.readouterr().out
    assert "6 runs" in out or "5 runs" in out
    assert "companies upkeep" in out and "lever" in out


def test_a_workday_part_that_was_turned_away_rests_alone(url, monkeypatch, clock):
    """After Workday refused one part, only that part rests for a while; the other parts read as usual."""
    read = []
    monkeypatch.setattr(gather, "read_lead", lambda lead, *_: read.append(lead.board.host) or Found([]))
    scope = Scope(titles=["security"], skip_days=21)
    store = Store(url, date.fromisoformat(clock.ago(0)), scope)
    store.add_leads([Lead(Board("workday", "Ext", f"c{n}.wd1.myworkdayjobs.com"), interest=1) for n in range(40)])
    store.keep_note("workday_refused 1/2", time.time())
    for p in (Part(1, 2), Part(2, 2)):
        boards._workday_blocked.clear()
        run = Run(scope, [], store, {"workday"}, "", p)
        run.start()
        run.crew.run(lambda: None, 60)
        run.finish()
        assert boards.workday_blocked() is (p.number == 1)
    assert read and all(Part(2, 2).holds(Lead(Board("workday", "Ext", h)).origin) for h in read)
