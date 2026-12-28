import gzip
import json
import time
from datetime import UTC, date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest

from jobbots import boards, cli, core, pages, search
from jobbots.boards import Board, find_boards
from jobbots.core import (
    FetchError,
    Job,
    location_matches,
    posted_date,
    posted_moment,
    title_matches,
)
from jobbots.facts import KINDS, degree, kind, pay, setting, sponsors

real_send = core._send  # the other tests may not use it


def job(title="Engineer", company="Acme", url="https://a.co/1", source="lever", place="Remote"):
    return Job(title, company, place, url, url, source)


@pytest.mark.parametrize(
    ("text", "board"),
    [
        ("https://job-boards.greenhouse.io/acme/jobs/1", Board("greenhouse", "acme")),
        ('src="https://boards.greenhouse.io/embed/job_board/js?for=acme"', Board("greenhouse", "acme")),
        (r'"https:\/\/jobs.lever.co\/acme\/x"', Board("lever", "acme")),
        ("https://jobs.ashbyhq.com/Acme%20Co/1", Board("ashby", "Acme Co")),
        ("https://apply.workable.com/acme/", Board("workable", "acme")),
        ("https://jobs.smartrecruiters.com/Acme/12", Board("smartrecruiters", "Acme")),
        ("https://acme.wd5.myworkdayjobs.com/en-US/Ext/job/x", Board("workday", "Ext", "acme.wd5.myworkdayjobs.com")),
        ("https://ab.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/7?x", Board("oracle", "CX_1", "ab.fa.us2.oraclecloud.com")),
        ("https://ab.fa.oraclecloud.com/hcmUI/CandidateExperience/sites/Jobs", Board("oracle", "Jobs", "ab.fa.oraclecloud.com")),
        ("https://100percentgroup.bamboohr.com/careers/26", Board("bamboohr", "100percentgroup")),
        ('href="https://acme.bamboohr.com/jobs/view.php?id=4"', Board("bamboohr", "acme")),
        ("https://recruiting.paylocity.com/Recruiting/Jobs/All/03950a95-b278-4adf-9e56-296ee2c0058a/10000-Degrees",
         Board("paylocity", "03950a95-b278-4adf-9e56-296ee2c0058a")),
    ],
)
def test_find_boards(text, board):
    assert find_boards(text) == [board]


def test_links_that_name_no_board():
    # BambooHR's own careers page, and a Paylocity posting, whose link does not say whose board it is on.
    assert find_boards("https://www.bamboohr.com/careers/ https://recruiting.paylocity.com/recruiting/Jobs/Details/4348721") == []


def test_matching():
    assert title_matches("Senior Software Engineer, C++", ["engineer c++"])
    assert not title_matches("Software Engineering Manager", ["software engineer"])
    assert location_matches("New York, NY", ["new york"])
    assert location_matches("Austin, TX", ["us"])
    assert not location_matches("Austria", ["us"])
    assert title_matches("Anything", []) and location_matches("", [])


def test_web_requests(monkeypatch):
    """Connections are used again, also after the site has closed one, and answers may be packed, moved or unchanged."""
    asked = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            asked.append((self.path, self.client_address))
            code, body, headers = 200, b"fine", {}
            if self.path == "/packed":
                body, headers = gzip.compress(b"packed"), {"Content-Encoding": "gzip"}
            elif self.path == "/moved":
                code, headers = 302, {"Location": "/packed"}
            elif self.path == "/tagged":
                code, body = (304, b"") if self.headers.get("If-None-Match") == "v1" else (200, b"tagged")
                headers = {"ETag": "v1"}
            elif self.path.startswith("/gone"):
                code = 404
            self.send_response(code)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = self.path == "/last"  # without saying so

        def log_message(self, *_):
            pass

    monkeypatch.setattr(core, "_send", real_send)
    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=http.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{http.server_address[1]}"
    try:
        assert core.fetch(f"{site}/moved") == "packed"
        assert core.fetch_if_changed(f"{site}/tagged", "") == ("tagged", "v1")
        assert core.fetch_if_changed(f"{site}/tagged", "v1") == (None, "v1")
        with pytest.raises(FetchError) as problem:
            core.fetch(f"{site}/gone?key=secret")
        assert problem.value.status == 404 and "secret" not in str(problem.value)
        assert core.fetch(f"{site}/last") == "fine"
        assert len({address for _, address in asked}) == 1
        assert core.fetch(f"{site}/again") == "fine"
        assert len({address for _, address in asked}) == 2
    finally:
        http.shutdown()


@pytest.mark.parametrize(("system", "answer", "expected"), [
    ("greenhouse", {"jobs": [{"title": "Analyst", "id": 7, "absolute_url": "https://acme.example/7", "location": {"name": "Austin, TX"},
                              "company_name": "Acme Inc", "first_published": "2026-12-01T10:00:00-05:00"}]},
     ("Analyst", "Acme Inc", "Austin, TX", "https://boards.greenhouse.io/embed/job_app?for=acme&token=7", "2026-12-01T10:00:00-05:00", "")),
    ("lever", [{"text": "Analyst", "applyUrl": "https://l/apply", "hostedUrl": "https://l", "createdAt": 1764583200000, "workplaceType": "remote",
                "categories": {"location": "Austin, TX"}, "description": "Hi", "lists": [{"text": "You", "content": "<li>NIST</li>"}]}],
     ("Analyst", "acme", "Austin, TX, Remote", "https://l/apply", "2025-12-01T10:00:00+00:00", "Hi<br>You<br><li>NIST</li><br>")),
    ("ashby", {"jobs": [{"title": "Analyst", "applyUrl": "https://h/apply", "jobUrl": "https://h", "location": "Austin", "isRemote": True,
                         "secondaryLocations": [{"location": "Boston"}], "publishedAt": "2026-12-01T10:00:00Z", "descriptionHtml": "Hi"},
                        {"title": "Hidden", "isListed": False}]},
     ("Analyst", "acme", "Austin, Boston, Remote", "https://h/apply", "2026-12-01T10:00:00Z", "Hi")),
    ("workable", {"name": "Acme Inc", "jobs": [{"title": "Analyst", "application_url": "https://w/apply", "url": "https://w", "city": "Austin",
                                                "state": "Texas", "country": "United States", "published_on": "2026-12-01", "description": "Hi"}]},
     ("Analyst", "Acme Inc", "Austin, Texas, United States", "https://w/apply", "2026-12-01", "Hi")),
    ("bamboohr", {"meta": {"totalCount": 1}, "result": [{"id": "26", "jobOpeningName": "Analyst ", "location": {"city": None, "state": None},
                  "atsLocation": {"country": "United States", "state": "Texas", "province": None, "city": "Austin"}, "isRemote": True}]},
     ("Analyst", "acme", "Austin, Texas, United States, Remote", "https://acme.bamboohr.com/careers/26", "", "")),
])
def test_company_boards(monkeypatch, system, answer, expected):
    monkeypatch.setattr(boards, "fetch_if_changed", lambda url, tag: (json.dumps(answer), "v1"))
    (found,), tag = boards.read_if_changed(Board(system, "acme"), "")
    assert (found.title, found.company, found.location, found.apply_url, found.posted, found.text) == expected
    assert (found.source, tag) == (system, "v1")


def test_bamboohr_postings_are_dated_by_their_details(monkeypatch):
    listing = {"result": [{"id": "26", "jobOpeningName": "Analyst", "location": {"city": "Austin", "state": "TX"}, "atsLocation": {}}]}
    monkeypatch.setattr(boards, "fetch_if_changed", lambda url, tag: (json.dumps(listing), ""))
    (found,), _ = boards.read_if_changed(Board("bamboohr", "acme"), "")
    assert (found.posted, found.detail_url, found.location) == ("", "https://acme.bamboohr.com/careers/26/detail", "Austin, TX")
    detail = {"result": {"jobOpening": {"datePosted": "2026-12-01", "description": "<p>NIST</p>", "compensation": "$90k"}}}
    monkeypatch.setattr(boards, "fetch_json", lambda url: detail)
    assert "NIST" in boards.describe(found) and found.posted == "2026-12-01"


def test_a_paylocity_board_is_read_from_the_data_its_page_holds(monkeypatch):
    jobs = [{"JobId": 7, "JobTitle": "Security Analyst", "LocationName": "HQ", "PublishedDate": "2026-12-17T11:06:25-06:00",
             "JobLocation": {"City": None, "State": "CA", "Country": "USA"}, "IsRemote": False, "IsInternal": False},
            {"JobId": 8, "JobTitle": "For staff only", "IsInternal": True}]
    page = f'<script>\n    window.pageData = {json.dumps({"ModuleTitle": "10,000 Degrees", "Jobs": jobs})};\n  </script>'
    asked = []
    monkeypatch.setattr(boards, "fetch_if_changed", lambda url, tag: asked.append(url) or (page, ""))
    (found,), _ = boards.read_if_changed(Board("paylocity", "abc-1"), "")
    assert asked == ["https://recruiting.paylocity.com/recruiting/jobs/All/abc-1"]
    assert (found.title, found.company, found.location, found.job_url, found.posted, found.source) == (
        "Security Analyst", "10,000 Degrees", "HQ, CA, United States", "https://recruiting.paylocity.com/recruiting/Jobs/Details/7",
        "2026-12-17T11:06:25-06:00", "paylocity")
    monkeypatch.setattr(boards, "fetch_if_changed", lambda url, tag: ("<p>Sorry, something went wrong</p>", ""))
    with pytest.raises(FetchError, match="no job list"):
        boards.read_if_changed(Board("paylocity", "abc-1"), "")


def test_a_smartrecruiters_board_is_asked_for_its_us_jobs(monkeypatch):
    # The search gives only the newest 100 jobs, which at a large company may all be abroad.
    asked = []
    monkeypatch.setattr(boards, "fetch_json", lambda url: asked.append(url) or {"content": []})
    assert boards.read_board(Board("smartrecruiters", "Acme"), [], [], []) == []
    assert "company=Acme" in asked[0] and "keyword=%22United+States%22" in asked[0]


def test_a_board_that_changed_its_answers_says_so(monkeypatch):
    monkeypatch.setattr(boards, "fetch_if_changed", lambda url, tag: ('{"surprise": 1}', ""))
    with pytest.raises(FetchError, match="unexpected answer"):
        boards.read_if_changed(Board("ashby", "acme"), "")


ORACLE = Board("oracle", "CX_1", "ab.fa.us2.oraclecloud.com")


@pytest.fixture
def oracle(monkeypatch):
    """A pretend Oracle customer with 450 jobs, 100 a day. It lists what it was asked for."""

    def answer(url):
        oracle.asked.append(url)
        if "Details" in url:
            return {"items": oracle.details}
        start = int(url.split("offset=")[1].split(",")[0])
        days = [date.fromordinal(date.today().toordinal() - n // 100).isoformat() for n in range(450)]
        rows = [{"Id": str(n), "Title": f"Analyst {n}", "PostedDate": days[n], "PrimaryLocation": "Austin, TX, United States" if n else "Pune, India",
                 "secondaryLocations": [{"Name": "Boston, MA, United States"}] if n == 1 else [], "WorkplaceType": "Remote" if n == 2 else ""}
                for n in range(start, min(start + 200, 450))]
        return {"items": [{"TotalJobsCount": 450, "requisitionList": rows}]}

    oracle = SimpleNamespace(asked=[], details=[])
    monkeypatch.setattr(boards, "fetch_json", answer)
    monkeypatch.setattr(boards, "allowed", lambda url: True)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    return oracle


def test_oracle_is_read_back_to_the_last_time(oracle):
    jobs = boards.oracle_jobs(ORACLE, time.time() - 5 * 86_400)
    assert len(oracle.asked) == 3 and len(jobs) == 449  # the first one is in India
    link = "https://ab.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/1"
    assert (jobs[0].title, jobs[0].apply_url, jobs[0].company) == ("Analyst 1", link, "ab")
    assert [j.location for j in jobs[:2]] == ["Austin, TX, United States, Boston, MA, United States", "Austin, TX, United States, Remote"]
    oracle.asked.clear()
    boards.oracle_jobs(ORACLE, time.time())
    assert len(oracle.asked) == 1


def test_oracle_customers_who_forbid_bots_are_left_alone(oracle, monkeypatch):
    monkeypatch.setattr(boards, "allowed", lambda url: False)
    assert boards.oracle_jobs(ORACLE, 0) == [] and oracle.asked == []
    with pytest.raises(FetchError) as problem:
        boards.describe(boards_job())
    assert problem.value.status == 403


def boards_job():
    link = "https://ab.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/7"
    return Job("Analyst", "Acme", "", link, link, "oracle", "2026-12-01", detail_url=boards.detail_address(link))


def test_an_oracle_posting(oracle):
    posting = boards_job()
    with pytest.raises(FetchError) as problem:
        boards.describe(posting)
    assert problem.value.status == 404  # it answers, but with nothing
    assert "Id=%227%22,siteNumber=CX_1" in oracle.asked[0]
    oracle.details = [{"ExternalDescriptionStr": "<p>Audit</p>", "ExternalQualificationsStr": "<li>NIST</li>", "PrimaryLocation": "Austin, TX",
                       "ExternalPostedStartDate": "2026-12-02T16:27:52+00:00"}]
    text = boards.describe(posting)
    assert "Audit" in text and "Qualifications:</p><li>NIST</li>" in text
    assert (posting.location, posting.posted) == ("Austin, TX", "2026-12-02T16:27:52+00:00")


def test_an_odd_answer_from_oracle_says_whose_it_is(monkeypatch):
    monkeypatch.setattr(boards, "allowed", lambda url: True)
    monkeypatch.setattr(boards, "fetch_json", lambda url: {"items": []})
    with pytest.raises(FetchError, match="ab.fa.us2.oraclecloud.com: unexpected answer"):
        boards.oracle_jobs(ORACLE, 0)


def test_workday_reads_every_page_of_the_filtered_search(monkeypatch):
    cities = [{"id": "ny", "descriptor": "New York"}, {"id": "la", "descriptor": "Los Angeles"}]
    facets = [{"facetParameter": "locationMainGroup", "values": [{"facetParameter": "locations", "values": cities}]}]

    def answer(url, body):
        start = body["offset"]
        if not body["appliedFacets"]:
            wrong = {"title": "Engineer", "externalPath": "/job/wrong", "locationsText": "2 Locations"}
            return {"total": 900, "jobPostings": [wrong], "facets": facets}
        assert body["appliedFacets"] == {"locations": ["ny"]}
        rows = range(start, min(start + 20, 25))
        return {
            "total": 25 if start == 0 else 0,
            "jobPostings": [{"title": "Engineer", "externalPath": f"/job/{i}", "locationsText": "2 Locations"} for i in rows],
        }

    monkeypatch.setattr(boards, "WORKDAY_PAUSE", 0)
    monkeypatch.setattr(boards, "fetch_json", answer)
    board = Board("workday", "Ext", "acme.wd5.myworkdayjobs.com")
    jobs = boards.read_board(board, ["engineer"], ["new york"], [])
    assert len(jobs) == 25
    assert jobs[0].location == "2 Locations, including new york"
    assert jobs[0].apply_url == "https://acme.wd5.myworkdayjobs.com/Ext/job/0/apply"
    assert boards.read_board(board, ["engineer"], ["oslo"], []) == []


def test_workday_keeps_what_it_read_before_an_error(monkeypatch):
    def answer(url, body):
        if body["offset"]:
            raise FetchError("busy", 429)
        return {"total": 40, "jobPostings": [{"title": "Chef", "externalPath": "/job/1", "locationsText": "Paris"}]}

    monkeypatch.setattr(boards, "WORKDAY_PAUSE", 0)
    monkeypatch.setattr(boards, "fetch_json", answer)
    notes = []
    jobs = boards.read_board(Board("workday", "Ext", "acme.wd5.myworkdayjobs.com"), [], [], notes)
    assert len(jobs) == 1 and "some jobs are missing" in notes[0]


def page(monkeypatch, html):
    monkeypatch.setattr(pages, "allowed", lambda url: True)
    monkeypatch.setattr(pages, "fetch", lambda url, **_: html)
    return pages.read_page("https://www.acme.com/careers")


def test_page_with_structured_data(monkeypatch):
    html = """<script type="application/ld+json">{"@graph": [{"@type": "JobPosting", "title": "Chef",
      "url": "/jobs/9", "hiringOrganization": {"name": "Acme"},
      "jobLocation": {"address": {"addressLocality": "Paris"}}}]}</script>"""
    (found,) = page(monkeypatch, html)[1]
    assert (found.title, found.location, found.apply_url) == ("Chef", "Paris", "https://www.acme.com/jobs/9")


def test_page_with_plain_links(monkeypatch):
    html = """<a href="/jobs/head-chef"><h3>Head Chef</h3><p>Paris</p></a><a href="/about-us">About us</a>
      <a href="/jobs/category/all-food/">Food jobs</a><a href="/jobs/head-chef">Apply now</a>"""
    assert [(j.title, j.location) for j in page(monkeypatch, html)[1]] == [("Head Chef", "Paris")]


def test_robots_are_respected(monkeypatch):
    monkeypatch.setattr(core, "fetch", lambda url, **_: "User-agent: *\nDisallow: /")
    with pytest.raises(FetchError, match="does not allow bots"):
        pages.read_page("https://closed.example/careers")


@pytest.mark.parametrize(("status", "answer"), [(404, True), (403, True), (503, None), (429, None), (None, None)])
def test_a_robots_file_that_cannot_be_read_now_is_no_lasting_refusal(monkeypatch, status, answer):
    asked = []

    def fetch(url, **_):
        asked.append(url)
        raise FetchError("no", status)

    monkeypatch.setattr(core, "fetch", fetch)
    for _ in range(2):
        if answer:
            assert core.allowed("https://acme.example/1")
        else:
            with pytest.raises(FetchError) as problem:  # so the posting is tried again next time
                core.allowed("https://acme.example/1")
            assert problem.value.status == status
    assert len(asked) == 1


POSTING = '''<script type="application/ld+json">{"@type": "JobPosting", "title": "Analyst", "description": "NIST", "datePosted": "2026-12-01",
  "hiringOrganization": {"name": "Acme Inc"}, "jobLocation": {"address": {"addressLocality": "Austin", "addressRegion": "TX"}}}</script>'''


@pytest.mark.parametrize(("source", "markup", "text", "place"), [
    ("icims", POSTING, "NIST", "Austin, TX"),
    ("newgrad", "<h2>Requirements</h2><p>2 years of experience</p>", "<h2>Requirements</h2><p>2 years of experience</p>", ""),
    ("newgrad", "<script src='app.js'></script>", "", ""),  # nothing to see without a browser
    ("jazzhr", """<div title="Location">Austin, TX</div><div id="job-description"><p>NIST</p><div class="apply-wrapper">""", "<p>NIST</p>", "Austin, TX"),
])
def test_read_posting(monkeypatch, source, markup, text, place):
    monkeypatch.setattr(pages, "allowed", lambda url: True)
    monkeypatch.setattr(pages, "fetch", lambda url, **_: markup)
    found = job(company="acme", url="https://acme.example/1", source=source, place="")
    found.posted = "2026-12-10"
    assert pages.read_posting(found) == text
    assert found.location == place
    if source == "icims":  # the page knows the name, and that the job is older than a list said
        assert (found.company, found.posted) == ("Acme Inc", "2026-12-01")


def sap_row(number, day="", title="Security &amp; Risk Analyst"):
    when = f'<td><span class="jobDate visible-phone">{day}</span></td>' if day else ""
    return (f'<tr class="data-row"><td><a href="/ey/job/Analyst/{number}/" class="jobTitle-link">{title}</a></td>'
            f'<td><span class="jobLocation">\n Dallas, TX, US, 75219 <small class="nobr">+7 more&hellip;</small></span></td>{when}</tr>')


def test_a_successfactors_site(monkeypatch):
    asked = []

    def fetch(url, **_):
        asked.append(url)
        start = int(url.split("startrow=")[1])
        return '<link href="https://rmkcdn.successfactors.com/x.css">' + "".join(
            sap_row(start + n, "Dec 18, 2026") for n in range(25 if start < 50 else 3)) + '<tr class="data-row"><td>Join us</td></tr>' * (start == 50)

    monkeypatch.setattr(pages, "allowed", lambda url: True)
    monkeypatch.setattr(pages, "fetch", fetch)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    then = datetime(2026, 12, 1).timestamp()
    jobs = pages.sap_jobs("https://careers.ey.com/ey/search/", ["cyber", "audit"], "United States", then)
    assert len(jobs) == 53 and len(asked) == 6
    assert asked[0].startswith("https://careers.ey.com/ey/search/?q=cyber&locationsearch=United+States&sortColumn=referencedate")
    first = jobs[0]
    assert (first.title, first.company, first.location, first.posted) == ("Security & Risk Analyst", "ey", "Dallas, TX, US, 75219", "2026-12-18")
    assert first.apply_url == "https://careers.ey.com/ey/job/Analyst/0/"
    asked.clear()
    pages.sap_jobs("https://careers.ey.com/ey/search", ["cyber"], "United States", datetime(2026, 12, 19).timestamp())
    assert len(asked) == 1  # the rest is older than the last time
    monkeypatch.setattr(pages, "fetch", lambda url, **_: "<p>Search our shop</p>")
    assert pages.sap_jobs("https://acme.example/search", ["cyber"], "", then) is None


def sap_posting(until="Fri Jan 01 06:00:00 UTC 2100"):
    return f"""<meta itemprop="addressLocality" content="Spring"><meta itemprop="addressRegion" content="TX"><meta itemprop="addressLocality" content="Austin">
        <meta itemprop="datePosted" content="Tue Dec 01 08:00:00 UTC 2026"><meta itemprop="validThrough" content="{until}">
        <meta itemprop="hiringOrganization" content="Exxon  &amp; Co"><span class="x"><span itemprop="description" class="jobdescription"><p><span>NIST</span></p></span> Share
        </span><span>Similar jobs</span>"""


def test_a_workable_posting_is_read_from_workables_data(monkeypatch):
    asked = []
    monkeypatch.setattr(pages, "allowed", lambda url: True)
    monkeypatch.setattr(pages, "fetch", lambda url, **_: '<script src="app.js"></script><link href="https://apply.workable.com/acme/j/AB12/">')
    monkeypatch.setattr(pages, "fetch_json", lambda url: asked.append(url) or {
        "description": "<p>Defend</p>", "requirements": "<p>NIST</p>", "published": "2026-12-20T00:00:00.000Z"})
    found = job(company="Acme", url="https://apply.workable.com/j/AB12", source="workable", place="")
    assert pages.read_posting(found) == "<p>Defend</p><p>Requirements:</p><p>NIST</p>"
    assert asked == ["https://apply.workable.com/api/v2/accounts/acme/jobs/AB12"] and found.posted == "2026-12-20"


def test_a_successfactors_posting(monkeypatch):
    monkeypatch.setattr(pages, "allowed", lambda url: True)
    monkeypatch.setattr(pages, "fetch", lambda url, **_: sap_posting())
    found = job(company="exxon", url="https://jobs.exxon.example/job/1", source="careers page", place="")
    assert pages.read_posting(found) == "<p><span>NIST</span></p>"
    assert (found.company, found.location, found.posted) == ("Exxon & Co", "Spring, TX", "2026-12-01")
    assert pages.is_open(found.apply_url)
    monkeypatch.setattr(pages, "fetch", lambda url, **_: sap_posting("Fri Jan 01 06:00:00 UTC 2021"))
    assert pages.is_open(found.apply_url) is False


def test_a_page_that_says_the_job_is_gone(monkeypatch):
    monkeypatch.setattr(pages, "allowed", lambda url: True)
    monkeypatch.setattr(pages, "fetch", lambda url, **_: "<title>Job Not Found</title><p>Sorry</p>")
    with pytest.raises(FetchError) as problem:
        pages.read_posting(job(url="https://acme.example/1"))
    assert problem.value.status == 410


def test_google_jobs_prefers_the_company_link(monkeypatch):
    options = ["https://www.linkedin.com/jobs/view/1", "https://x.com/1", "https://jobs.lever.co/acme/1"]
    reply = {"jobs_results": [{"title": "Chef", "company_name": "Acme", "apply_options": [{"link": u} for u in options]}]}
    monkeypatch.setattr(search, "_serpapi", lambda key, **params: reply)
    jobs, found = search.google_jobs("k", "chef")
    assert jobs[0].apply_url == options[2]
    assert found == {Board("lever", "acme"): "Acme"}


def test_google_jobs_prefers_the_employers_site_to_job_sites(monkeypatch):
    options = ["https://www.indeed.com/viewjob?jk=1", "https://www.ziprecruiter.com/c/Acme/Job/1", "https://careers.acme.com/job/1",
               "https://www.linkedin.com/jobs/view/1"]
    reply = {"jobs_results": [{"title": "Chef", "company_name": "Acme", "apply_options": [{"link": u} for u in options]}]}
    monkeypatch.setattr(search, "_serpapi", lambda key, **params: reply)
    assert search.google_jobs("k", "chef")[0][0].apply_url == "https://careers.acme.com/job/1"


def test_google_jobs_skips_postings_only_job_sites_offer(monkeypatch):
    only_sites = ["https://www.learn4good.com/jobs/x/1", "https://www.lensa.com/job-v1/1", "https://us.trabajo.org/job-1",
                  "https://www.efinancialcareers.com/jobs-1", "https://jobs.isaca.org/job/1", "https://ad.doubleclick.net/x"]
    reply = {"jobs_results": [
        {"title": "Chef", "company_name": "Acme", "apply_options": [{"link": u} for u in only_sites]},
        {"title": "Cook", "company_name": "Acme", "apply_options": [{"link": "https://www.indeed.com/viewjob?jk=2"},
                                                                    {"link": "https://jobs.lever.co/acme/2"}]}]}
    monkeypatch.setattr(search, "_serpapi", lambda key, **params: reply)
    jobs, found = search.google_jobs("k", "chef")
    assert [j.apply_url for j in jobs] == ["https://jobs.lever.co/acme/2"]
    assert found == {Board("lever", "acme"): "Acme"}


@pytest.mark.parametrize(("url", "site"), [
    ("https://www.talent.com/view?id=1", True), ("https://uk.indeed.co.uk/job/1", True),
    ("https://jobseeker.ohiomeansjobs.monster.com/1", True), ("https://talent.lowes.com/us/en/job/1", False),
    ("https://careers.acme.com/job/1", False),
])
def test_job_sites_are_the_sites_themselves(url, site):
    assert search._job_site(url) is site


@pytest.mark.parametrize(("text", "day"), [
    ("2026-12-01", "2026-12-01"), ("Today", "2026-12-19"), ("Yesterday", "2026-12-18"),
    ("3 Days Ago", "2026-12-16"), ("30+ Days Ago", "2026-11-19 or earlier"),
    ("5 hours ago", "2026-12-19"), ("", ""),
])
def test_posted_date(text, day):
    assert posted_date(text, date(2026, 12, 19)) == day


def test_the_key_comes_from_the_private_file(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "KEY_FILE", tmp_path / "k")
    monkeypatch.delenv("SERPAPI_KEY", raising=False)
    assert cli.serpapi_key() == ""
    (tmp_path / "k").write_text("abc\n")
    assert cli.serpapi_key() == "abc"


def test_posted_moment():
    today = date.today()
    assert posted_moment("2026-12-19", today) == ("2026-12-19", None)
    assert posted_moment("2026-12-19T00:00:00Z", today) == ("2026-12-19", None)
    moment = datetime(2026, 12, 19, 19, 51, 59, tzinfo=UTC)
    assert posted_moment("2026-12-19T19:51:59.000Z", today) == (moment.astimezone().date().isoformat(), moment.timestamp())
    assert time.time() - posted_moment("5 hours ago", today)[1] == pytest.approx(5 * 3600, abs=5)
    assert posted_moment("3 days ago", today)[1] is None


@pytest.mark.parametrize(("text", "expected"), [
    ("$153,000—$376,000 USD", (153_000, 376_000)),
    ("$180K – $220K • Offers Equity", (180_000, 220_000)),
    ("between $192,000 USD and $278,000 USD, plus benefits", (192_000, 278_000)),
    ("Level 1: $140,000.00 - $175,000.00\nLevel 2: $160,000.00 - $190,000.00", (140_000, 190_000)),
    ("The pay range is $50 - $60 per hour", (104_000, 124_800)),
    ("The salary is estimated to be $10,500/month", (126_000, 126_000)),
    ("Fertility HRA (up to $10,000 per year)", (None, None)),
    ("We passed $500M in ARR and raised $100,000,000 in funding", (None, None)),
    ("We move $19B of goods", (None, None)),
])
def test_pay(text, expected):
    assert pay(text) == expected


@pytest.mark.parametrize(("text", "expected"), [
    ("Visa sponsorship: We do sponsor visas! However, we aren't able to sponsor visas for every role", True),
    ("We are unable to sponsor or take over sponsorship of an employment visa", False),
    ("Visa/work permit sponsorship is not available.", False),
    ("Must be authorized to work in the U.S. without sponsorship", False),
    ("We offer visa sponsorship", True),
    ("Receive technology under export laws without sponsorship for an export license and employment", None),
    ("Work with executive sponsors", None),
    ("Visa Sponsorship: we may but are not obligated to sponsor foreign nationals", None),
])
def test_sponsorship(text, expected):
    assert sponsors(text) is expected


def test_setting_kind_and_degree():
    assert setting("Analyst", "Remote - US", "hybrid role") == "Remote"
    assert setting("Analyst", "Austin, TX", "Secure our hybrid cloud") == "Not stated"
    assert setting("Analyst", "Austin, TX", "This role is in-office") == "On-site"
    assert kind("Pentester - Contract", "", "") == KINDS[1] and kind("Security Intern", "", "") == KINDS[3]
    assert kind("Analyst", "", "Review contract language") == KINDS[0]
    assert degree("Bachelor's or Master's degree in CS") == 1
    assert degree("PhD in Cybersecurity") == 3
    assert degree("Bachelor's degree in CS or equivalent experience") == 0

def test_one_workday_site_turning_bots_away_leaves_the_others_open(monkeypatch):
    """A company may guard its own Workday site more than others do: only when 10 sites refuse back to back, with no
    normal answer between, is Workday itself refusing, and the run asks it nothing more."""
    def answer(url, body):
        if url.split("/")[2].startswith("guarded"):
            raise FetchError(f"{url.split('/')[2]} is blocking bots, try later", 403)
        return {"total": 1, "jobPostings": [{"title": "Analyst", "externalPath": "/job/1", "locationsText": "Austin, TX"}]}

    monkeypatch.setattr(boards, "WORKDAY_PAUSE", 0)
    monkeypatch.setattr(boards, "WORKDAY_COOL", 0)
    monkeypatch.setattr(boards, "fetch_json", answer)
    read = lambda host: boards.read_board(Board("workday", "Ext", f"{host}.wd5.myworkdayjobs.com"), [], [], [])  # noqa: E731

    def refused(host):
        with pytest.raises(FetchError):
            read(host)

    for n in range(9):
        refused(f"guarded{n}")
    assert len(read("open")) == 1 and not boards.workday_blocked()  # a normal answer: the count starts again
    with pytest.raises(FetchError, match="earlier in this run"):
        read("guarded1")  # not asked again
    for n in range(9, 18):
        refused(f"guarded{n}")
    assert not boards.workday_blocked()
    refused("guarded18")  # the 10th back to back
    assert boards.workday_blocked()
    with pytest.raises(FetchError, match="Workday is blocking bots"):
        read("open")
