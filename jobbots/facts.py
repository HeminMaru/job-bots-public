"""Facts that job boards filter on, read from a posting's own words."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .core import words
from .screen import lines, rules

SETTINGS = ("Remote", "Hybrid", "On-site", "Not stated")
KINDS = ("Full-time or not stated", "Contract or temporary", "Part-time", "Internship or student job")
DEGREES = ("", "Bachelor's", "Master's", "PhD")


@dataclass
class Facts:
    pay_min: int | None = None  # dollars a year
    pay_max: int | None = None
    setting: str = "Not stated"
    kind: str = KINDS[0]
    sponsors: bool | None = None  # work visas; None if not stated
    degree: int = 0  # lowest degree accepted, as an index into DEGREES; 0 if not stated
    shifts: bool = False  # on-call, night or weekend work
    travel: bool = False


_SCHOOL = r"(?:student|degree|program|bachelor|master|ph\.?d|college|university|undergraduate|graduate|school)"
_STUDENT = re.compile(
    rf"\b(?:currently|actively|presently|must be|be) (?:enrolled|pursuing|attending|majoring|working toward)[^.\n]{{0,80}}\b{_SCHOOL}|"
    r"\b(?:must be|currently|presently) an? (?:[\w-]+ ){0,4}student|\bcurrently enrolled (?:[\w-]+ ){0,4}students?\b|\ba current (?:[\w-]+ ){0,3}student\b|\bcurrent enrollment|"
    r"^\W*(?:are )?pursuing (?:an? |your |their )?(?:\w+['’]?s? ){0,3}(?:degree|bachelor|master|ph\.?d|bs\b|ba\b|ms\b)|"
    r"\b(?:expected|target|anticipated) graduation|\breturning to (?:school|campus)|\brising (?:junior|senior)|\bremaining after the internship|"
    r"\b(?:junior|senior) next year|\benrolled in (?:an? )?(?:accredited|bachelor|master|undergraduate|graduate|degree|college|university)", re.I | re.M)
_GRADUATES = re.compile(r"\b(?:recent|new)(?:ly)?[- ](?:college |university )?grad|\brecently completed|\bpursuing or (?:have|has|possess|hold|completed)|"
                        r"\b(?:completed|earned|hold|possess|obtained) or (?:are |is |currently |actively )*pursuing", re.I)


def for_students(title: str, text: str) -> bool:
    """Whether a job is an internship or asks for someone still studying."""
    if {"intern", "internship"} & set(words(title)):
        return True
    return bool(_STUDENT.search(text)) and not _GRADUATES.search(f"{title}\n{text}")


_AMOUNT = r"\$\s?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?:\.\d\d)?\s?([kK])?(?![\d.]*\s?(?:[bB]|[mM]|billion|million)\b)"
_RANGE = re.compile(
    rf"{_AMOUNT}[^$\n\d]{{0,25}}?(?:-|–|—|\bto\b|\band\b)\s*(?:USD\s*)?{_AMOUNT}", re.I)
_SINGLE = re.compile(_AMOUNT)
_PAY_LINE = re.compile(r"salary|base pay|pay (?:range|rate)|compensation|hourly|per hour|stipend", re.I)
_NOT_PAY = re.compile(r"\b(?:revenue|arr|funding|raised|valuation|reimburse|bonus of|sign-on|401|insurance|fertility)\b", re.I)
_HOUR = re.compile(r"/\s?h(?:ou)?r\b|\b(?:per|an|each) hour|\bhourly", re.I)
_MONTH = re.compile(r"/\s?mo(?:nth)?\b|\b(?:per|a|each) month|\bmonthly", re.I)


def pay(text: str) -> tuple[int | None, int | None]:
    """The lowest and highest yearly pay stated, across all levels and places."""
    amounts: list[float] = []
    for line in lines(text):
        if "$" not in line or _NOT_PAY.search(line) or re.search(r"\bCAD\b|C\$", line):
            continue
        groups = [g for m in _RANGE.finditer(line) for g in ((m[1], m[2] or m[4]), (m[3], m[4]))]
        if not groups and _PAY_LINE.search(line):
            groups = [(m[1], m[2]) for m in _SINGLE.finditer(line)]
        for number, thousands in groups:
            value = float(number.replace(",", "")) * (1000 if thousands else 1)
            if value < 1000 and _HOUR.search(line):
                value *= 2080
            elif value < 30_000 and _MONTH.search(line):
                value *= 12
            if 25_000 <= value <= 1_500_000:
                amounts.append(value)
    return (int(min(amounts)), int(max(amounts))) if amounts else (None, None)


_HYBRID = re.compile(
    r"\bhybrid (?:role|work|schedule|model|position|policy|environment where|in |from )|location-based hybrid|"
    r"\b(?:\w+|\d) days? (?:a|per|each|/) ?week (?:in|on|at|from) (?:the |our |an? )?\w* ?(?:office|site|person)|"
    r"\boffice \w+ days? (?:a|per) week|\b\d+% of the time", re.I)
_REMOTE = re.compile(
    r"\b(?:fully|100%|completely) remote|\bremote (?:role|position|opportunity|job)|\bremote-first|"
    r"\bthis (?:role|position|job) is remote|\bwork from anywhere", re.I)
_ONSITE = re.compile(
    r"\b(?:100%|fully|five days|5 days)[^.\n]{0,25}(?:on-?site|in[- ](?:the )?office|in[- ]person)|"
    r"\bon-?site (?:role|position|only|work)|\bin[- ]office (?:role|position|culture)|"
    r"\b(?:is|are|be) (?:an? )?(?:on-?site|in[- ](?:the )?office|in[- ]person)\b", re.I)


def setting(title: str, location: str, text: str) -> str:
    """Remote, hybrid or on-site: the location says it best, then the title, then the text."""
    for place in (location, title):
        if re.search(r"\bremote\b|\bremote-friendly", place, re.I):
            return "Remote"
        if re.search(r"\bhybrid\b", place, re.I):
            return "Hybrid"
        if re.search(r"\bon-?site\b|\bin-office\b", place, re.I):
            return "On-site"
    for name, pattern in (("Hybrid", _HYBRID), ("Remote", _REMOTE), ("On-site", _ONSITE)):
        if pattern.search(text):
            return name
    return "Not stated"


def kind(title: str, location: str, text: str) -> str:
    if for_students(title, text):
        return KINDS[3]
    where = f"{title} {location}"
    if re.search(r"\bpart[- ]time\b", where, re.I):
        return KINDS[2]
    if re.search(r"\b(?:contract|contractor|freelancer?|temporary|temp)\b", where, re.I) or re.search(
        r"\b\d+[- ]month contract|\b(?:contract|temporary) (?:role|position|assignment)\b|"
        r"employment type:?\s*(?:contract|temporary)", text, re.I
    ):
        return KINDS[1]
    return KINDS[0]


_WORK_VISA = re.compile(r"visa|immigration|work authori|work permit|h-?1b|employment|authorized to work|right to work", re.I)
_SURE = re.compile(r"\bwe do sponsor|\bsponsorship (?:is )?available|\bvisa sponsorship:? (?:yes|available)", re.I)
_REFUSES = re.compile(
    r"(?:\bnot\b|n['’]t\b|\bunable\b|\bcannot\b|\bwithout\b|\bno\b|\bnor\b)[^.\n]{0,80}\bsponsor|"
    r"\bsponsorship\b[^.\n]{0,40}\b(?:not|unavailable|cannot|isn['’]t)\b", re.I)
_OFFERS = re.compile(
    r"\b(?:will|can|do|able to|happy to|willing to|offers?|provides?|eligible for|support)\b[^.\n]{0,40}\bsponsor", re.I)


def sponsors(text: str) -> bool | None:
    """Whether the employer sponsors work visas, None if it does not say."""
    found = None
    for line in lines(text):
        if "sponsor" not in line.lower() or not _WORK_VISA.search(line) or re.search(r"\bexport\b|not obligated", line, re.I):
            continue
        if _SURE.search(line):
            return True
        if _REFUSES.search(line):
            found = False
        elif found is None and _OFFERS.search(line):
            found = True
    return found


_DEGREE_WORDS = (
    (1, re.compile(r"\bbachelor|\bbaccalaureate|\bundergraduate degree|\bb\.?[as]\.?(?=[ /,]).{0,30}\b(?:degree|in)\b", re.I)),
    (2, re.compile(r"\bmaster['’]?s?\b(?=.{0,30}\b(?:degree|in|or)\b)|\bm\.s\.", re.I)),
    (3, re.compile(r"\bph\.?d\b|\bdoctorate", re.I)),
)
_NO_DEGREE = re.compile(r"or equivalent|equivalent (?:practical |work |professional )?experience|in lieu|high school|\bged\b", re.I)


def degree(text: str) -> int:
    """The lowest degree the requirements accept; 0 if none is needed or stated."""
    levels = []
    for line in rules(text):
        named = [level for level, pattern in _DEGREE_WORDS if pattern.search(line)]
        if named:
            if _NO_DEGREE.search(line) or re.search(r"\bprefer", line, re.I):
                return 0
            levels.append(min(named))
    return min(levels, default=0)


_SHIFTS = re.compile(
    r"\bon[- ]call\b|\b(?:night|weekend|rotating|overnight|evening|second|third|2nd|3rd) shifts?\b|\bshift work\b|"
    r"\bweekends and holidays|\b24/?7 (?:shift|rotation|coverage)", re.I)
_TRAVEL = re.compile(
    r"\btravel(?:ing)? (?:is |may be |will be )?(?:required|up to|to (?:client|customer))|\b\d+\s?%[^.\n]{0,15}\btravel|"
    r"\b(?:willing(?:ness)?|ability|able|required|need) to travel|\btravel[- ]required|\btravel:? ?(?:up to )?\d+\s?%", re.I)


def read_facts(title: str, location: str, text: str) -> Facts:
    low, high = pay(text)
    return Facts(
        pay_min=low,
        pay_max=high,
        setting=setting(title, location, text),
        kind=kind(title, location, text),
        sponsors=sponsors(text),
        degree=degree(text),
        shifts=bool(_SHIFTS.search(text)),
        travel=bool(_TRAVEL.search(f"{location}\n{text}")),
    )
