import threading
from datetime import date

import psycopg
import pytest
from conftest import visible

from jobbots.boards import Board
from jobbots.bots import Part
from jobbots.core import Job, company_key
from jobbots.portals import Found, Lead
from jobbots.scope import Scope
from jobbots.store import Store, received_by

SECURITY = Scope(titles=["security"], skip_days=21)


def job(number=1, title="Security Analyst", posted="", **more):
    url = f"https://a.co/{number}"
    return Job(title, more.pop("company", "Acme"), "", url, url, more.pop("source", "lever"), posted, **more)


@pytest.fixture
def opened(url, clock):
    return lambda profile=SECURITY: Store(url, date.fromisoformat(clock.ago(0)), profile)


def titles(store):
    return [j.title for j in visible(store)]


def test_every_job_is_saved_whatever_its_title(opened, clock):
    store = opened()
    assert store.save("x", Found([job(1, posted=clock.ago(1)), job(2, "Head  Chef", clock.ago(1))])) == 2
    assert store.save("x", Found([job(1, posted=clock.ago(1))])) == 0
    assert store.saved() == {"lever": (2, 1)} and titles(store) == ["Security Analyst"]
    # New wishes find it among the saved jobs.
    assert titles(opened(Scope(titles=["chef"], skip_days=21))) == ["Head Chef"]


def test_a_full_list_shows_which_jobs_have_closed(opened, clock):
    store = opened()
    store.save("x", Found([job(1, posted=clock.ago(1)), job(2, posted=clock.ago(1))], full=True))
    clock.later(days=1)
    store.save("x", Found([job(1, posted=clock.ago(2))], full=True))
    assert len(titles(store)) == 1
    clock.later(days=1)
    store.save("x", Found(None, full=True))  # the list has not changed
    assert visible(store)[0].last_seen > clock.real() + 86_000


def test_a_list_read_in_part_closes_nothing(opened, clock):
    store = opened()
    store.save("x", Found([job(1, posted=clock.ago(1))], full=True))
    clock.later(days=1)
    store.save("x", Found([], complete=False, full=True))
    assert len(titles(store)) == 1
    assert store.last_read("x").at < clock.real() + 60  # so it is tried again


def test_a_list_without_dates_dates_what_is_new_on_it(opened, clock):
    store = opened()
    store.save("x", Found([job(1)], full=True))
    clock.later(days=2)
    store.save("x", Found([job(1), job(2)], full=True))
    assert {j.job_url[-1]: j.posted for j in visible(store)} == {"1": "", "2": clock.ago(2)}


def test_old_jobs_are_deleted_for_good(opened, clock):
    store = opened()
    store.save("x", Found([job(1), job(2, posted=clock.ago(20)), job(3, "Security Engineer", clock.ago(20)), job(4, posted=clock.ago(22))]))
    assert store.saved() == {"lever": (3, 3)}  # one was too old to begin with
    clock.later(days=2)
    store = opened()
    assert store.forget_old() == 2
    clock.later(days=20)
    store = opened()
    assert store.forget_old() == 1
    store.save("x", Found([job(1), job(2, posted=clock.ago(42))]))  # still on a site that gives no dates
    assert [r["job_url"][-1] for r in store.db.execute("SELECT job_url FROM jobs")] == []


def test_the_employer_knows_best_how_old_a_job_is(opened, clock):
    store = opened()
    store.save("list", Found([job(1, posted=clock.ago(1), source="newgrad")]))
    store.save("board", Found([job(1, posted=clock.ago(90))], full=True))
    assert store.saved() == {}


def test_a_description_is_read_once(opened, clock):
    store = opened()
    store.save("x", Found([job(1, posted=clock.ago(1)), job(2, posted=clock.ago(1), text="<li>NIST</li>")]))
    (unread,) = store.unread("x")
    assert store.unread() == [unread] and store.unread("y") == []
    unread.text, unread.location = "SOC 2", "Austin"
    store.described(unread)
    assert store.unread() == []
    store.save("x", Found([job(1, posted=clock.ago(1))]))
    assert {(j.description.strip(), j.location) for j in visible(store)} == {("SOC 2", "Austin"), ("NIST", "")}


def test_a_text_replaces_the_note_that_there_was_none_to_read(opened, clock):
    store = opened()
    store.save("x", Found([job(1, posted=clock.ago(1))]))
    store.unreadable(store.unread()[0])
    assert store.unread() == [] and not visible(store)[0].description
    store.save("x", Found([job(1, posted=clock.ago(1))]))
    assert store.unread() == []
    store.save("x", Found([job(1, posted=clock.ago(1), text="NIST")]))
    assert visible(store)[0].description == "NIST"


def test_only_lists_that_depend_on_titles_are_read_again_when_those_change(opened, clock):
    def read():
        return [name for name in ("x", boarded.origin) if store.last_read(name).at]

    boarded = board("acme")
    store = opened(Scope(titles=["security"], exclude=["senior"], skip_days=21))
    store.add_leads([boarded])
    store.save("x", Found([job(1, posted=clock.ago(1)), job(2, "Security Guard", clock.ago(1)), job(3, "Chef", clock.ago(1))]))
    store.save(boarded.origin, Found([]))
    store = opened(Scope(titles=["security"], exclude=["senior", "guard"], skip_days=21))
    assert titles(store) == ["Security Analyst"] and read() == ["x", boarded.origin]
    store = opened(Scope(titles=["security", "chef"], exclude=["senior", "guard"], skip_days=21))
    assert titles(store) == ["Chef", "Security Analyst"] and read() == [boarded.origin]
    store.save("x", Found([]))
    store = opened(Scope(titles=["security", "chef"], exclude=["guard"], skip_days=21))
    assert read() == [boarded.origin]
    store = opened(Scope(titles=["security", "chef"], exclude=["guard"], locations=["Austin"], skip_days=21))
    assert read() == []


def test_a_job_unseen_for_days_needs_a_check(opened, clock):
    store = opened()
    store.save("x", Found([job(1, posted=clock.ago(1)), job(2, posted=clock.ago(1))]))
    clock.later(days=4)
    store = opened()
    assert visible(store) == []
    first, second = store.to_check([], 9)
    assert store.to_check([], 1) == [first]
    store.checked(first, True)
    store.checked(second, False)
    assert [j.job_url for j in visible(store)] == [first.job_url]
    assert store.to_check(["lever"], 9) == []  # once a day is enough


def board(slug, system="lever", **more):
    return Lead(Board(system, slug), "Acme Inc", **more)


def slugs(store, system="lever"):
    return [x.board.slug for x in store.leads(system)]


def test_boards_are_read_in_strict_turns(opened, clock):
    """Every board of a system is read before any is read again: the never read first, most promising first, then
    the longest unread. Only one read within the hour (by another bot in the same round) is left out."""
    store = opened()
    now = clock.real()
    store.add_leads([board("plain"), board("keen", interest=3), board("listed", seen=now), board("good", seen=now, interest=1)])
    assert slugs(store) == ["keen", "good", "listed", "plain"]
    store.save(board("good").origin, Found([job(1, posted=clock.ago(1))], full=True))
    store.save(board("plain").origin, Found([], full=True))
    store.save(board("keen").origin, Found([], complete=False))
    assert slugs(store) == ["keen", "listed"]  # "keen" could not be read; the others were just read
    clock.later(hours=1.1)
    assert slugs(store) == ["keen", "listed", "good", "plain"]  # a job in the field does not jump the queue
    store.save(board("listed").origin, Found([], full=True))
    clock.later(hours=1.1)
    assert slugs(store) == ["keen", "good", "plain", "listed"]
    assert store.coverage() == {"lever": (4, 3)}
    assert store.boards_read() == {board("good").origin, board("plain").origin, board("listed").origin}


def test_the_database_gives_each_part_the_boards_it_holds(opened):
    """A part's boards are picked by the database, so that no run is sent the boards of the others: it must pick the
    same ones as Part.holds, and the parts together must have every board once."""
    store = opened()
    store.add_leads([board(f"co{n}") for n in range(60)])
    every = {x.origin for x in store.leads("lever")}
    shares = [{x.origin for x in store.leads("lever", Part(k, 4))} for k in range(1, 5)]
    assert all(share == {o for o in every if Part(k, 4).holds(o)} for k, share in enumerate(shares, 1))
    assert sorted(o for share in shares for o in share) == sorted(every)
    assert all(shares)
    named = [board("co3").origin, board("co7").origin]
    assert {x.origin for x in store.leads("lever", origins=named)} == set(named)


def test_the_upkeep_parts_share_the_postings(opened):
    """Each part of the upkeep opens its own share of the postings that are not read yet."""
    store = opened()
    store.save(board("acme").origin, Found([job(n) for n in range(1, 41)], full=True))
    every = {j.job_url for j in store.unread()}
    shares = [{j.job_url for j in store.unread("", 1000, Part(k, 3))} for k in range(1, 4)]
    assert sorted(u for share in shares for u in share) == sorted(every) and len(every) == 40
    assert all(shares)


def test_descriptions_are_worked_out_as_they_are_saved(url, clock):
    """A store given the reading rules works out each description as it saves it, so that the database never has to
    send the text back. Only jobs that need it are worked out: new ones, or those worked out by older rules."""
    worked = []

    def read(title, location, text):
        worked.append(title)
        return {"words": len(text.split())}

    today = date.fromisoformat(clock.ago(0))
    store = Store(url, today, SECURITY, "v1", read)
    listed = Found([job(1, posted=clock.ago(1), text="<p>Ten years of NIST</p>"), job(2, posted=clock.ago(1))])
    store.save("x", listed)
    rows = store.db.execute("SELECT job_url, description, reading, reading_version FROM jobs ORDER BY job_url").fetchall()
    assert [(r["description"], r["reading"], r["reading_version"]) for r in rows] == [("", {"words": 4}, "v1"), (None, None, None)]
    clock.later(hours=1.1)
    store.save("x", listed)
    assert worked == ["Security Analyst"]  # known, and worked out by these rules
    assert store.digest(read, "v1") == 0
    newer = Store(url, today, SECURITY, "v2", read)
    newer.save("x", listed)
    assert worked == ["Security Analyst"] * 2
    assert newer.db.execute("SELECT reading_version FROM jobs WHERE reading IS NOT NULL").fetchall() == [{"reading_version": "v2"}]
    # A posting opened later is worked out at once too.
    (unread,) = newer.unread()
    newer.described(Job(unread.title, "Acme", "Austin, TX", unread.apply_url, unread.job_url, "lever", clock.ago(1), text="Two words"))
    assert newer.db.execute("SELECT description, reading FROM jobs WHERE job_url = %s", (unread.job_url,)).fetchone() == {
        "description": "", "reading": {"words": 2}}


def test_oracle_boards_are_read_daily(opened, clock):
    store = opened()
    store.add_leads([board("CX_1", "oracle")])
    store.save(board("CX_1", "oracle").origin, Found([]))
    read = store.last_read(board("CX_1", "oracle").origin).at
    assert slugs(store, "oracle") == []
    clock.later(days=1)
    (lead,) = store.leads("oracle")
    assert (lead.since, lead.company) == (read, "Acme Inc")


def test_workday_boards_take_their_turn_like_any_other(opened, clock):
    store = opened()
    store.add_leads([board("a", "workday"), board("b", "workday")])
    store.save(board("a", "workday").origin, Found([job(1, posted=clock.ago(1))]))
    store.save(board("b", "workday").origin, Found([]))
    clock.later(hours=2)
    assert slugs(store, "workday") == ["a", "b"]


def test_paid_searches_stay_inside_the_plan(opened, clock):
    names = [f"t{n}" for n in range(10)]
    spent, made = [], []
    for _ in range(62):
        store = opened()
        today = 0
        for _ in range(3):  # checking again the same day, or starting the server again, costs nothing
            for name in store.next_searches(names)[:7]:
                if store.take_search(name, 7, 240) is not None:
                    today += 1
                    made.append(name)
        spent.append(today)
        store.close()
        clock.later(days=1)
    assert set(spent) == {7}
    assert max(sum(spent[n:n + 31]) for n in range(31)) == 217
    assert len(set(made[:10])) == 10  # every title gets its turn before any repeats
    assert all(len(set(made[n:n + 14])) == 10 for n in range(0, 400, 14))


def test_a_higher_daily_number_still_cannot_pass_the_monthly_limit(opened, clock):
    made = 0
    for _ in range(20):
        store = opened()
        made += sum(store.take_search(f"t{n}", 50, 240) is not None for n in range(50))
        store.close()
        clock.later(days=1)
    assert made == 240


def test_two_runs_at_once_cannot_take_the_same_search(opened):
    opened().close()
    taken = []

    def run():
        store = opened()
        taken.extend(store.take_search(f"t{n}", 7, 240) for n in range(20))
        store.close()

    threads = [threading.Thread(target=run) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(number is not None for number in taken) == 7

def test_a_job_changes_only_when_what_is_shown_does(opened, clock):
    store = opened()
    def changed():
        return visible(store)[0].changed
    store.save("x", Found([job(1, posted=clock.ago(1))]))
    before = changed()
    clock.later(days=1)
    store.save("x", Found([job(1, posted=clock.ago(2))]))
    assert changed() == before
    store.save("x", Found([job(1, "Security Engineer", clock.ago(2))]))
    assert changed() > before


def test_one_list_may_name_a_job_twice_and_hold_odd_characters(opened, clock):
    store = opened()
    assert store.save("x", Found([job(1, posted=clock.ago(1), text="NIST\0\ud800"), job(1, posted=clock.ago(1))])) == 1
    assert visible(store)[0].description == "NIST?"


def test_the_view_for_portals_shows_open_jobs_of_the_field(opened, clock):
    store = opened()
    store.save("x", Found([job(1, posted=clock.ago(1)), job(2, "Chef", clock.ago(1)), job(3, posted=clock.ago(1))]))
    store.gone(job(3))
    assert [r["job_url"] for r in store.db.execute("SELECT job_url FROM open_jobs")] == ["https://a.co/1"]


def test_jobs_in_other_countries_are_not_saved(opened, clock):
    store = opened(Scope(titles=["security"], locations=["United States"], skip_days=21))
    places = ("Austin, TX", "Paris, France", "", "London, UK; New York, NY", "Remote")
    jobs = [Job("Security Analyst", "Acme", place, f"https://a.co/{n}", f"https://a.co/{n}", "lever", clock.ago(1)) for n, place in enumerate(places)]
    assert store.save("x", Found(jobs)) == 4
    jobs[2].location, jobs[2].text = "Berlin, Germany", "NIST"
    store.described(jobs[2])  # only its own page told where it is
    assert {j.location for j in visible(store)} == {"Austin, TX", "London, UK; New York, NY", "Remote"}
    jobs[2].location = ""
    assert store.save("x", Found(jobs)) == 0  # and it is not read again


def test_the_apply_link_is_stored_only_if_it_differs(opened, clock):
    store = opened()
    same, other = (Job("Security Analyst", "Acme", "", f"https://a.co/{n}{end}", f"https://a.co/{n}", "lever", clock.ago(1)) for n, end in ((1, ""), (2, "/apply")))
    assert store.save("x", Found([same, other])) == 2
    assert store.save("x", Found([same, other])) == 0
    assert [r["apply_url"] for r in store.db.execute("SELECT apply_url FROM jobs ORDER BY job_url")] == [None, "https://a.co/2/apply"]
    links = ["https://a.co/1", "https://a.co/2/apply"]
    assert [r["apply_url"] for r in store.db.execute("SELECT apply_url FROM open_jobs ORDER BY job_url")] == links
    assert sorted(j.apply_url for j in store.unread()) == links


def test_a_list_just_saved_is_read_a_share_at_a_time(opened, clock):
    """A list of thousands (a whole state's job feed) gives a run only a share of its postings to read, newest first,
    each with its apply link."""
    store = opened()
    jobs = [Job("Security Analyst", "Acme", "", f"https://a.co/{n}/apply", f"https://a.co/{n}", "lever", clock.ago(1),
                detail_url=f"https://a.co/{n}.json") for n in range(5)]
    store.save("x", Found(jobs))
    got = store.unread("x", 2)
    assert len(got) == 2 and len(store.unread("x")) == 5
    assert all(j.apply_url == j.job_url + "/apply" and j.detail_url == j.job_url + ".json" for j in got)
    assert received_by() and all(isinstance(n, int) for n in received_by().values())


def test_each_company_is_kept_once_and_for_good(opened, clock):
    store = opened(Scope(titles=["security"], skip_days=21))
    jobs = [Job("Security Analyst", name, "", f"https://a.co/{n}", f"https://a.co/{n}", "lever", clock.ago(1)) for n, name in enumerate(("Acme", "Acme", "Globex"))]
    names = lambda s: [r["name"] for r in s.db.execute("SELECT name FROM companies ORDER BY name")]  # noqa: E731
    assert store.save("x", Found(jobs)) == 3 and store.save("x", Found(jobs)) == 0
    assert names(store) == ["Acme", "Globex"]
    jobs[2].company, jobs[2].text = "Initech", "NIST"
    store.described(jobs[2])  # the posting itself names another employer
    assert sorted(j.company for j in visible(store)) == ["Acme", "Acme", "Initech"]
    ids = "SELECT id, name FROM companies ORDER BY id"
    before = store.db.execute(ids).fetchall()
    clock.later(days=30)
    later = opened(Scope(titles=["security"], skip_days=21))
    assert later.forget_old() == 3 and later.db.execute(ids).fetchall() == before
    later.save("x", Found([Job("Security Analyst", "ACME Inc.", "", "https://a.co/9", "https://a.co/9", "lever", clock.ago(1))]))
    assert later.db.execute("SELECT company_id FROM jobs").fetchone()["company_id"] == next(r["id"] for r in before if r["name"] == "Acme")


@pytest.mark.parametrize(("one", "other", "same"), [
    ("acme-widgets", "ACME Widgets, Inc.", True), ("The Acme Widgets Co.", "acmewidgets", True), ("Johnson & Johnson", "Johnson and Johnson", True),
    ("Nestl\u00e9 USA", "Nestle USA", True), ("Globex L.L.C.", "Globex", True), ("Domino's", "Dominos", True), ("The Company", "Company", True),
    ("Delta Air Lines", "Delta Dental", False), ("Acme", "Acme Federal", False), ("General Dynamics", "General Dynamics Mission Systems", False),
    ("Limited", "Inc", False), ("Unidos US", "Unidos", False),
])
def test_spellings_of_one_company(one, other, same):
    assert (company_key(one) == company_key(other)) is same


def test_spellings_are_merged_as_they_come(opened, clock):
    store = opened(Scope(titles=["security"], skip_days=21))
    at = lambda n, name: Job("Security Analyst", name, "", f"https://a.co/{n}", f"https://a.co/{n}", "lever", clock.ago(1))  # noqa: E731
    store.save("x", Found([at(1, "acmewidgets")]))
    was = store.db.execute("SELECT changed FROM open_jobs").fetchone()["changed"]
    store.save("y", Found([at(2, "Acme Widgets, Inc."), at(3, "ACME WIDGETS"), at(4, "Globex")]))
    store.save("z", Found([at(5, "acme-widgets")]))
    assert [(r["name"], r["n"]) for r in store.db.execute("SELECT name, count(*) AS n FROM jobs JOIN companies c ON c.id = company_id GROUP BY name ORDER BY name")] == [("Acme Widgets, Inc.", 4), ("Globex", 1)]
    assert store.db.execute("SELECT min(changed) AS c FROM open_jobs").fetchone()["c"] > was  # so that portals fetch the new name


def test_saved_companies_are_merged_when_the_rule_changes(opened, clock):
    scope = Scope(titles=["security"], skip_days=21)
    store = opened(scope)
    store.save("x", Found([Job("Security Analyst", name, "", f"https://a.co/{name}", f"https://a.co/{name}", "lever", clock.ago(1)) for name in ("a", "b", "c")]))
    for old, name in (("a", "globex"), ("b", "Globex Corp"), ("c", "Initech")):
        store.db.execute("UPDATE companies SET name = %s WHERE name = %s", (name, old))
    store.keep_note("companies", "another rule")
    again = opened(scope)
    assert sorted(j.company for j in visible(again)) == ["Globex Corp", "Globex Corp", "Initech"]
    assert [r["key"] for r in again.db.execute("SELECT key FROM companies ORDER BY key")] == ["globex", "initech"]


def test_jobs_taken_down_are_deleted_but_not_those_of_a_list_that_stopped_answering(opened, clock):
    store = opened()
    store.save("x", Found([job(1), job(2)]))
    store.save("y", Found([job(3)]))
    clock.later(days=8)
    store = opened()
    store.save("x", Found([job(1)]))  # 2 is gone (a list that cannot close jobs itself); y could not be read since
    assert store.forget_gone() == 1
    assert sorted(r["job_url"][-1] for r in store.db.execute("SELECT job_url FROM jobs")) == ["1", "3"]



def test_a_save_undone_by_a_deadlock_is_made_again_whole(opened, clock, monkeypatch):
    store = opened()
    store.save("x", Found([job(1, posted=clock.ago(1))]))
    monkeypatch.setattr("jobbots.store.time.sleep", lambda seconds: None)
    real, collided = store._turn, []

    def collides_once():
        real()  # its turn comes, then Postgres undoes the save
        if not collided:
            collided.append(True)
            raise psycopg.errors.DeadlockDetected("deadlock detected")

    monkeypatch.setattr(store, "_turn", collides_once)
    assert store.save("x", Found([job(1, posted=clock.ago(1)), job(2, posted=clock.ago(1))], full=True)) == 1
    assert collided and sorted(j.job_url for j in visible(store)) == ["https://a.co/1", "https://a.co/2"]


def test_a_save_that_keeps_colliding_is_given_up(opened, clock, monkeypatch):
    store = opened()
    monkeypatch.setattr("jobbots.store.time.sleep", lambda seconds: None)

    def collides():
        raise psycopg.errors.DeadlockDetected("deadlock detected")

    monkeypatch.setattr(store, "_turn", collides)
    with pytest.raises(psycopg.errors.DeadlockDetected):
        store.save("x", Found([job(1, posted=clock.ago(1))]))
    assert visible(store) == [] and store.last_read("x").at == 0


def test_a_save_the_database_stops_halfway_leaves_nothing_behind(opened, clock, monkeypatch):
    """What changes jobs goes to the database in one go: if the database stops it halfway, none of it is kept, and
    the next save works as usual."""
    store = opened()
    real = store._turn

    def fails_in_the_database():
        real()
        store.db.execute("UPDATE jobs SET title = 'changed'")
        store.db.execute("SELECT 1 / 0")

    store.save("x", Found([job(1, posted=clock.ago(1))]))
    monkeypatch.setattr(store, "_turn", fails_in_the_database)
    with pytest.raises(psycopg.errors.DivisionByZero):
        store.save("x", Found([job(2, posted=clock.ago(1))], full=True))
    monkeypatch.setattr(store, "_turn", real)
    assert titles(store) == ["Security Analyst"] and store.last_read("x").at > 0
    assert store.save("x", Found([job(1, posted=clock.ago(1)), job(2, posted=clock.ago(1))], full=True)) == 1


def test_saves_of_bots_working_side_by_side_take_turns(opened, clock):
    one, other = opened(), opened()
    done = threading.Event()

    def save():
        other.save("y", Found([job(2, posted=clock.ago(1))]))
        done.set()

    with one._writing():  # one bot is in the middle of a save
        one.db.execute("UPDATE jobs SET title = title")
        waiting = threading.Thread(target=save)
        waiting.start()
        assert not done.wait(1)  # the other waits its turn instead of writing alongside
    waiting.join(10)
    assert done.is_set() and titles(one) == ["Security Analyst"]


def test_bots_recording_the_same_boards_take_turns(opened):
    one, other = opened(), opened()
    done = threading.Event()

    def record():
        other.add_leads([board("b"), board("a")])
        done.set()

    with one._writing():  # one bot is recording boards, or saving jobs
        waiting = threading.Thread(target=record)
        waiting.start()
        assert not done.wait(1)  # the other waits its turn: two upserts over the same rows could each hold one the other needs
    waiting.join(10)
    assert done.is_set() and sorted(slugs(one)) == ["a", "b"]


def test_a_bot_starting_does_not_wait_for_a_save_at_work(opened, url):
    opened().close()
    with psycopg.connect(url) as busy:  # a save at work holds the jobs table until it ends
        busy.execute("LOCK TABLE jobs IN ROW EXCLUSIVE MODE")
        started = threading.Event()
        threading.Thread(target=lambda: (opened().close(), started.set()), daemon=True).start()
        assert started.wait(5)  # the layout is there already, so the table is left alone


def test_the_layout_is_made_again_only_when_the_code_changes_it(opened, monkeypatch):
    store = opened()
    made = lambda: store.db.execute("SELECT to_regclass('last_run') IS NOT NULL AS made").fetchone()["made"]  # noqa: E731
    store.db.execute("DROP VIEW last_run")
    opened()
    assert not made()
    monkeypatch.setattr("jobbots.store._SCHEMA_PRINT", "another")
    opened()
    assert made()
