from jobbots.asks import NEED, OTHER, WISH, WORK, weighed


def test_lines_are_weighed_by_their_heading():
    text = ("Watch alerts every day.\nResponsibilities:\nWrite reports\nQualifications\nKnow networks\nPython is a plus\nSplunk required, AWS preferred\n"
            "Preferred Qualifications:\nKnow clouds\nBenefits:\nGym and Splunk classes\nHow we work\nWe write things down")
    assert dict((line, weight) for weight, line in weighed(text)) == {
        "Watch alerts every day.": OTHER, "Write reports": WORK, "Know networks": NEED, "Python is a plus": WISH,
        "Splunk required, AWS preferred": NEED, "Know clouds": WISH}
