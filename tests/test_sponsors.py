from datetime import datetime

from test_store import job, opened  # noqa: F401  (opened is a fixture)

from jobbots.portals import Found
from jobbots.sponsors import aliases, employers, every_name, fiscal_year, is_security, web_name


def filing(name, title="Software Engineer", code="15-1252.00", level="II", status="Certified", visa="H-1B", new=0, trade="", tax="", mail=""):
    return {"CASE_STATUS": status, "VISA_CLASS": visa, "DECISION_DATE": datetime(2026, 3, 1), "JOB_TITLE": title,
            "SOC_CODE": code, "EMPLOYER_NAME": name, "TRADE_NAME_DBA": trade, "EMPLOYER_FEIN": tax, "EMPLOYER_POC_EMAIL": mail, "PW_WAGE_LEVEL": level, "NEW_EMPLOYMENT": new,
            "CHANGE_EMPLOYER": 0}


def test_filings_are_counted_by_employer():
    found = employers([
        filing("Acme Widgets, Inc.", "Security Analyst", level="I", new=1), filing("ACME WIDGETS INC", code="15-1212.00"),
        filing("Acme Widgets, Inc.", level="IV"), filing("Acme Widgets, Inc.", status="Denied"),
        filing("Acme Widgets, Inc.", visa="E-3 Australian"), filing("Acme Widgets, Inc.", status="Certified - Withdrawn"),
    ])
    acme = found["acmewidgets"]
    assert (acme.name, acme.filings, acme.security, acme.junior, acme.new_hires) == ("Acme Widgets, Inc.", 4, 2, 3, 1)


def test_security_jobs_are_known_by_title_or_occupation():
    assert is_security("IT Auditor", "13-2011.00") and is_security("Analyst", "15-1212.00") and is_security("SOC Analyst I", "")
    assert not is_security("Software Engineer", "15-1252.00") and not is_security("Social Worker", "")


def test_a_short_name_stands_for_the_employer_that_mostly_has_it():
    found = employers([filing("Meta Platforms, Inc.")] * 9 + [filing("Meta Financial Group")] + [filing("General Motors LLC")] * 2
                      + [filing("General Dynamics")] * 2 + [filing("Apple Inc.")] * 5 + [filing("Apple Leisure Group")]
                      + [filing("Deloitte LLP")] + [filing("Deloitte Consulting LLP")] * 8 + [filing("Amazon.com Services LLC")])
    given = aliases(found)
    assert (given["meta"].name, given["meta"].filings, given["meta"].how) == ("Meta Platforms, Inc.", 10, "start")
    assert "general" not in given  # shared by two employers
    assert "apple" not in given  # Apple Inc. files most under that name itself
    assert (given["deloitte"].name, given["deloitte"].filings) == ("Deloitte Consulting LLP", 9)
    assert given["amazon"].name == "Amazon.com Services LLC"


def test_decisions_are_dated_by_fiscal_year():
    rows = [filing("A") | {"DECISION_DATE": datetime(2025, 10, 1)}, filing("B") | {"DECISION_DATE": datetime(2026, 9, 30)},
            filing("C") | {"DECISION_DATE": None}]
    assert [year for year, _ in fiscal_year(rows)] == [2026, 2026]


def test_trade_names_initials_and_web_names_lead_to_employers():
    rows = ([filing("Ernst & Young U.S. LLP")] * 120 + [filing("Science Applications International Corporation")] * 100
            + [filing("Tiny Rocket Labs")] * 3 + [filing("The Vanguard Group, Inc.", trade="Vanguard")] * 2
            + [filing("Fidelity Technology Group, LLC d/b/a Fidelity Investments")] + [filing("Mercor.io Corporation")]
            + [filing("Ernst Young Holdings")] * 2 + [filing("IBM Corporation")] * 150 + [filing("Interesting Bright Minds")] * 200)
    found, given = every_name(rows)
    assert {k: (e.how, e.filings) for k, e in given.items() if k in ("ey", "saic", "vanguard", "fidelityinvestments", "mercor", "ibm")} == {
        "ey": ("initials", 120), "saic": ("initials", 100), "vanguard": ("trade", 2), "fidelityinvestments": ("trade", 1),
        "mercor": ("start", 1), "ibm": ("name", 150)}  # an employer filing under the initials keeps them
    assert "trl" not in given  # Tiny Rocket Labs files too few for its initials to be known


def test_one_employer_is_counted_once_under_all_its_names():
    found, given = every_name([filing("Cleveland Clinic", tax="1")] * 3 + [filing("The Cleveland Clinic Foundation", tax="1")] * 2
                              + [filing("Amazon.com Services LLC", tax="2")] * 5 + [filing("Zappos.com LLC", tax="2")])
    assert found["clevelandclinic"].filings == found["clevelandclinicfoundation"].filings == 5
    assert given["cleveland"].filings == 5  # not 10
    assert found["zapposcom"].filings == 1  # files under Amazon's number, but is not Amazon
    assert given["clevelandclinic"].how == "name"  # its own name, though The Cleveland Clinic Foundation starts with it


def test_web_addresses_lead_to_whole_firms():
    rows = ([filing("PricewaterhouseCoopers Advisory Services LLC", tax="1", mail="a@pwc.com")] * 4
            + [filing("PricewaterhouseCoopers LLP", tax="2", mail="b@us.pwc.com")] * 2 + [filing("Deloitte LLP", tax="3", mail="c@deloitte.com")]
            + [filing("Deloitte Consulting LLP", tax="4", mail="d@deloitte.com")] * 6 + [filing("Tiny Shop", tax="5", mail="e@gmail.com")]
            + [filing("Labcorp Early Development Laboratories Inc.", tax="6", mail="f@labcorp.com")] * 3
            + [filing("Labcorp Central Laboratory Services LP", tax="7", mail="g@labcorp.com")] * 3)
    found, given = every_name(rows)
    assert {k: (given[k].how, given[k].filings) for k in ("pwc", "deloitte", "labcorp")} == {
        "pwc": ("web", 6), "deloitte": ("web", 7), "labcorp": ("web", 6)}
    assert "gmail" not in given
    assert [web_name(m) for m in ("x@mail.sub.acme.co.uk", "x@acme.com", "nobody", "x@yahoo.com")] == ["acme", "acme", "", ""]


def test_each_open_job_carries_what_its_companys_name_leads_to(opened, clock):  # noqa: F811
    store = opened()
    store.save("x", Found([job(1, company="Acme Widgets", posted=clock.ago(1)), job(2, company="Globex", posted=clock.ago(1)),
                           job(3, company="EY", posted=clock.ago(1))]))
    store.db.execute("INSERT INTO h1b VALUES ('acmewidgets', NULL, NULL, 7, 2, 3, 1), ('ey', 'Ernst & Young U.S. LLP', 'initials', 9, 0, 0, 0)")
    store.keep_note("h1b", {"year": 2026, "first_day": "2026-07-01", "last_day": "2026-09-30"})
    rows = {r["company"]: r["sponsor"] for r in store.db.execute("SELECT company, sponsor FROM open_jobs")}
    when = {"year": 2026, "first_day": "2026-07-01", "last_day": "2026-09-30"}
    assert rows == {"Acme Widgets": {"filings": 7, "security": 2, "junior": 3, "new_hires": 1, **when}, "Globex": None,
                    "EY": {"name": "Ernst & Young U.S. LLP", "how": "initials", "filings": 9, "security": 0, "junior": 0, "new_hires": 0, **when}}
