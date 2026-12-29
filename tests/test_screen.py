import pytest

from jobbots.places import in_us
from jobbots.screen import (
    degree_is_enough,
    experience,
    is_guarding,
    needs_clearance,
    plain,
    years_required,
    years_wished,
)


@pytest.mark.parametrize(("text", "years"), [
    ("Minimum 3 years of experience in GRC", 3),
    ("For twenty-seven years in a row, we've been a best place to work", 0),
    ("3-5 years of experience", 3),
    ("2 – 4 years experience in audit", 2),
    ("1 to 3 years of relevant experience", 1),
    ("Three (3) or more years of security experience", 3),
    ("5+ yrs experience with SIEM", 5),
    ("5 + years of related experience", 5),
    ("5+ years of experience preferred", 0),
    ("3+ years of relevant IT audit, SOX or technology-risk experience, preferred.", 0),
    ("3+ years of audit experience, CISA preferred", 3),
    ("Preferred qualifications\n5+ years of experience", 0),
    ("Nice to have:\nAWS\nMinimum requirements:\n4+ years of experience", 4),
    ("For over 10 years we have built experiences people love", 0),
    ("You must be 18 years old", 0),
    ("Have 8+ years in security governance, risk, and compliance", 8),
    ("Minimum 5 years in Information Security", 5),
    ("3+ years industry experience, 5+ preferred", 3),
    ("3+ years in technology controls, preferably in crypto", 3),
    ("3+ years of experience in security, with at least 2 years securing macOS", 3),
    ("Cloud certificates are a plus.\n5+ years of experience in AWS", 5),
    ("Python preferred\n5+ years of experience in security", 5),
    ("We are looking for someone with 5+ years of experience", 5),
    ("Clay spent 18 years at Google", 0),
    ("Up to about 5 years of experience, including internships", 0),
    ("We pay 40% of tuition after seven years with us", 0),
    ("One of the fastest-growing companies four years running", 0),
    ("Two or more years of experience", 2),
    ("Between zero (0) and two (2) years of experience.\nAdditional (4) four years of military and/or operations experience may be "
     "substituted with a high school diploma.", 2),
    ("Degree may be substituted with a minimum 6+ years of experience.", 0),
    ("Bachelor's degree and 4+ years of relevant experience; additional experience may substitute in lieu of degree.", 4),
    ("2 year contract", 0),
    ("Fourteen (14) years' experience as an engineer is required.", 14),
    ("Degree in security preferred. 5 years of related experience.", 5),
    ("Bachelor's degree with 10+ years of professional experience.Certification - must have CISSP or GCIH", 10),
    ("Three years of IT experience, at least two years of which in security", 3),
    ("Minimum Qualifications\nPreferred Qualifications\n3+ years of experience in audit", 3),
    ("1--3 years of experience", 1),
    # Texts that lost their dashes or their line breaks.
    ("35 years of experience in Identity & Access Management", 3),
    ("0 4 years of experience in security", 0),
    ("Required Education & Experience:   • Bachelor's Degree or equivalent in experience. • 5 or more years’ experience in IT "
     "• 3 or more years’ experience in security   Preferred Education & Experience:   • None", 5),
    ("Enjoy friendships and social activities. " * 15 + "Minimum Required Qualifications: 4 year degree Three (3) years of experience "
     "Preferred Qualifications: Master's degree", 3),
    ("Enjoy friendships and social activities. " * 15 + "Minimum Required Qualifications: Bachelor's degree "
     "Preferred Qualifications: 5+ years of experience", 0),
])
def test_years(text, years):
    assert years_required(text)[0] == years


@pytest.mark.parametrize(("text", "years"), [
    ("Bachelor's and 4 years of experience, or a master's and 2 years of experience", 2),
    ("Bachelor's with 7 years' experience; or Master's with 6 years' experience; or PhD with 2 years' experience", 6),
    ("Bachelor's degree\nOR 4+ years of professional experience in lieu of a degree", 0),
    ("1. A bachelor's degree and four years of experience\n2. A master's degree and one year of experience", 1),
    ("Option 1: Bachelor's degree in computer science and 2 years' experience\nOption 2: 4 years' experience in systems", 2),
    ("Bachelor's degree in computer science or a related field (or 4 years of security experience)", 0),
    ("Minimum of Bachelor's Degree in a related field or have 4 years of experience.", 0),
    ("Bachelor's degree or equivalent (minimum 12 years) work experience.", 0),
    ("3+ years of IT experience, including Entra ID; or a degree in Information Technology", 0),
    ("Bachelor's degree in security OR High School Diploma and 12+ years of experience", 0),
    ("Bachelor's degree and 3 or 4 years of experience", 3),
    ("Bachelor's or Master's degree and 5 years of experience", 5),
    ("Bachelor's degree in computer science or related field and 5+ years of experience", 5),
    ("Must have 5+ years of experience and a Bachelor's or Master's degree", 5),
    ("Bachelor's degree or equivalent experience and 4+ years in security", 4),
    ("Bachelor's degree with 5 years of experience, or 9 years of experience in lieu of a degree", 5),
    ("Bachelor's degree with at least eight years of experience, or a high school diploma with at least 13 years", 8),
    ("Master's degree and two (2) years of experience;\nOR bachelor's degree and four (4) years of experience;\n"
     "OR high school diploma and eight (8) years of experience", 2),
    ("A bachelor's degree and four years of experience; or,\nA master's degree", 0),
    ("Bachelor's degree\n5+ years of experience\nOR\nMaster's degree and 3 years of experience", 3),
    ("A minimum of 5 years of experience without a bachelor's degree.", 0),
    ("High school diploma and seven years of experience", 7),
    ("Bachelor's degree with 2-4 years of experience\nAssociate degree with 4-6 years of experience", 2),
    ("L4: 3+ years\nL5: 6+ years\nL6: 9+ years", 3),
    ("Entry Level (1–3+ Years)\nSenior Level (5–10+ Years)", 1),
    ("Junior: 0-2 years of experience\nSenior: 5+ years of experience", 0),
])
def test_alternatives_count_as_the_easiest_of_them(text, years):
    assert years_required(text)[0] == years


@pytest.mark.parametrize(("text", "years"), [
    ("Preferred: 5+ years of IT experience", 5), ("2+ years of experience\nPreferred Qualifications\n4 years of experience in audit", 4),
    ("3+ years of medical device experience preferred", 3), ("5+ years of experience", 0), ("Our recruiting team has 7 years of experience", 0),
    ("We have grown for over 10 years", 0),
])
def test_years_that_are_only_preferred(text, years):
    assert years_wished(text) == years


def test_a_degree_can_stand_in_for_a_few_years():
    assert degree_is_enough("Bachelor's degree in computer science (or 4 years of security experience)")
    assert not degree_is_enough("Bachelor's degree and 4 years of experience")
    assert not degree_is_enough("Bachelor's degree or equivalent (minimum 12 years) work experience.")


def test_experience_tells_none_needed_from_not_stated():
    assert experience("This is an entry-level role")[0] == 0
    assert experience("Be curious")[0] is None


@pytest.mark.parametrize(("text", "skipped"), [
    ("Must have an active Secret clearance", True),
    ("U.S. citizenship is required", True),
    ("This role is subject to ITAR", True),
    ("Must be a U.S. person", True),
    ("Must be a citizen of the United States", True),
    ("Active U.S. DoD Secret or Top Secret clearance", True),
    ("Currently possesses and is able to maintain an active U.S. Secret security clearance", True),
    ("MUST possess Active TS/SCI clearance (Poly preferred)", True),
    ("US Citizenship Required:\nYes", True),
    ("Clearance Requirements: Secret;", True),
    ("Minimum Clearance Required to Start: TS/SCI", True),
    ("Able to Obtain: Top Secret/SCI", True),
    ("ITAR REQUIREMENTS:\nTo conform to export rules", True),
    ("Eligible to access ITAR-controlled information as required by customer contracts", True),
    ("Must have an active Secret clearance. Travel is not required.", True),
    ("Summary The Navy seeks a specialist.\nRequirements Conditions of Employment Travel\nEducation Veterans' Preference applies", True),
    ("Summary: we review the conditions of employment at our clients", False),
    ("We are not accepting applications from noncitizens.", True),
    ("Citizenship Status Required: Must be a U.S. Citizen", True),
    ("Preferred qualifications\nAWS\nU.S. citizenship is required due to customer contracts.", True),
    ("Preferred qualifications\nAWS\nActive Secret clearance", False),
    ("Candidates must be U.S. citizens and able to obtain a DoD security clearance if required.", True),
    ("Must be a U.S. citizen and not require sponsorship for employment authorization", True),
    ("We will be unable to hire applicants without United States citizenship for such positions.", True),
    ("This position requires verification of citizenship due to citizenship-based legal restrictions.", True),
    ("US citizenship may be required for some positions.", False),
    ("The role requires the candidate to have a minimum of the following clearance(s):\nNone", False),
    ("The role requires the hired candidate to obtain, within one year, the following clearance(s):\nTop Secret", True),
    ("US Citizenship Required:\nNo", False),
    ("Security Clearance Type:\nNone/Not Required", False),
    ("Security Clearance: No security clearance required.", False),
    ("Relevant requirements may include ITAR/EAR export controls, NIST SP 800-171, and CMMC Level 2.", False),
    ("Experience in environments subject to regulations such as FedRAMP or ITAR.", False),
    ("Obtain background check and/or fingerprinting clearance.", False),
    ("Active clearance preferred", False),
    ("We hire regardless of race, citizenship or U.S. citizen status", False),
    ("U.S. citizens and permanent residents are encouraged to apply", False),
    ("Security clearance is not required", False),
    ("Skills and Requirements\nSecret Clearance", True),
    ("TS/SCI clearance with the ability to obtain CI poly", True),
    ("Minimum Qualifications\nUS Citizenship / No Dual", True),
    ("Summary THIS IS A NATIONAL GUARD TITLE 5 EXCEPTED SERVICE POSITION. This position is for a specialist.", True),
    ("Preferred Qualifications:\nSecret Clearance", False),
    # export control (ITAR, EAR) limits on who can be hired mean U.S. persons only; work about it doesn't
    ("Requirements:\n- This position is subject to U.S. export control laws (ITAR/EAR).", True),
    ("Requirements:\n- Must meet export control requirements.", True),
    ("Requirements:\n- Applicants must be U.S. persons due to ITAR regulations.", True),
    ("Requirements:\n- Experience with ITAR and EAR compliance programs.", False),
    ("Responsibilities:\n- Advise on export control classification and ITAR licensing.", False),
])
def test_clearance(text, skipped):
    assert bool(needs_clearance(text)) == skipped


@pytest.mark.parametrize(("title", "skipped"), [
    ("Cybersecurity Engineer W Active Top Secret Clearance", True), ("Security Analyst TS/SCI w/ Polygraph", True),
    ("Cyber Analyst - U.S. Citizenship Required", True), ("Red Team Operator (Top Secret preferred)", False),
    ("Secrets Management Engineer", False),
])
def test_clearance_in_the_title(title, skipped):
    assert bool(needs_clearance("", title)) == skipped


def test_guards_are_told_from_computer_security():
    patrol = "Patrol the premises, watch the CCTV cameras and greet visitors. Valid driver's license."
    assert is_guarding("Security Specialist", patrol)
    assert is_guarding("Associate Professor, Security Studies", "Teach international relations")
    assert not is_guarding("Cybersecurity Specialist", patrol)
    assert not is_guarding("Security Specialist", "Watch the SIEM, manage firewalls and badge access")
    assert not is_guarding("Security Specialist", "")  # not read, so not known


@pytest.mark.parametrize(("place", "answer"), [
    ("Austin, TX", True), ("Remote - US", True), ("US-WA-Seattle", True), ("New York", True), ("Remote, Mid-Atlantic", True),
    ("Paris, TX", True), ("Bellevue", True), ("Albuquerque, New Mexico", True),
    ("Remote", None), ("", None), ("2 Locations", None), ("Dublin", None),
    ("Toronto, ON", False), ("Toronto, CA", False), ("Pune, in", False), ("London", False), ("Mexico City, Mexico", False),
    # U.S. towns named after places abroad, and towns abroad whose code is a state's too.
    ("Lebanon, VA", True), ("Lebanon, IN 46052", True), ("Peru, IL", True), ("Warsaw, IN", True), ("London, KY", True),
    ("Halifax, PA", True), ("Hyderabad, IN", False), ("Berlin, DE", False), ("Casablanca, MA", False), ("Panama City, PA", False),
    # A country after the code has the last word, unless the place is a list.
    ("Perth, WA, Australia", False), ("Milano, MI, Italy", False), ("Sunnyvale, CA, Norway, Toronto, CAN", True),
    ("Durham, England, United Kingdom", False), ("Durham, NC", True), ("Remote, North Central", True),
    ("Amsterdam, Serbia, Georgia, Brazil, USA, Remote", True), ("Tbilisi, Georgia", False),
])
def test_in_us(place, answer):
    assert in_us(place) is answer


def test_plain_unescapes_greenhouse_markup():
    assert plain("&lt;p&gt;3+ years&lt;/p&gt;&lt;p&gt;R&amp;amp;D&lt;/p&gt;").split("\n") == ["", "3+ years", "", "R&D", ""]


def test_a_rule_marked_from_now_on_reads_no_posting_again(tmp_path, monkeypatch):
    """A rule line ending in "# from now on" applies to postings read after it: the rules' version stays the same."""
    from jobbots import rules_version as rv
    for name in rv.FILES:
        (tmp_path / name).write_bytes(b"x = 1\n")
    monkeypatch.setattr(rv, "__file__", str(tmp_path / "rules_version.py"))
    before = rv.rules_version()
    (tmp_path / "screen.py").write_bytes(b"x = 1\ny = 2  # from now on\n")
    assert rv.rules_version() == before
    (tmp_path / "screen.py").write_bytes(b"x = 1\ny = 2\n")
    assert rv.rules_version() != before
