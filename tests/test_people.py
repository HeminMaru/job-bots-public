from jobbots.people import named, reports_to


def test_the_role_a_job_reports_to():
    for text, role in (
        ("You will report directly to the CISO.", "CISO"),
        ("Reports To: VP, Global Cybersecurity Architecture\nWhat you'll do", "VP, Global Cybersecurity Architecture"),
        ("Reporting to the Chief Risk Officer, who reports directly to the CEO, you will", "Chief Risk Officer"),
        ("This role reports to the Head of Security and works closely with Platform", "Head of Security"),
        ("Reporting into the Director of Classified Cybersecurity (CCS), you'll provide", "Director of Classified Cybersecurity (CCS)"),
        ("reports to the Sr. Manager, IT Audit. You will", "Sr Manager, IT Audit"),
        ("must report to work in times of emergency", ""),
        ("risk assessments, and reporting to IT leadership", ""),
        ("Submit detailed shift reports to management.", ""),
        ("influencing engineers who do not report to you", ""),
        ("report to Jane Doe", ""),  # a name, not a role; see named
    ):
        assert reports_to(text) == role, text


def test_a_person_is_named_only_after_a_label():
    assert named("Recruiter: Amber Smallwood What You'll Get To Do") == ("Amber Smallwood", "recruiter")
    assert named("Hiring Manager: Beau Gunderson\n") == ("Beau Gunderson", "hiring manager")
    assert named("Reports to: Jane Doe") == ("Jane Doe", "hiring manager")
    assert named("Point of contact: Heather Green or Gregory Marsh") == ("Heather Green", "contact")
    for text in ("Hiring Manager: Deep dive into your experience", "Supervisor: Contract Task Lead", "Reports to: Director Security",
                 "Our hiring manager Jane Doe will call you", "Contact: careers@acme.com", "Recruiter: TBD"):
        assert named(text) == ("", ""), text
