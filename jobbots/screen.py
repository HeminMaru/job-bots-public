"""Check postings against a profile: excluded titles, experience, clearance."""

from __future__ import annotations

import html
import re
from functools import lru_cache
from itertools import pairwise


def plain(markup: str) -> str:
    """HTML as text, one line per paragraph or list item."""
    if "&lt;" in markup:
        markup = html.unescape(markup)
    markup = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", markup)
    markup = re.sub(r"(?i)<(?:br|/?(?:p|li|ul|ol|div|h\d|tr))\b[^>]*>", "\n", markup)
    return html.unescape(re.sub(r"<[^>]+>", "", markup)).replace("\xa0", " ")


_NUMBERS = {w: i for i, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen".split(), 1)}
# "Twenty-seven years in a row" is not seven years.
_N = rf"(\d{{1,2}}|(?<!twenty-)(?<!thirty-)(?<!forty-)(?<!fifty-)(?:{'|'.join(_NUMBERS)}))"
_YEARS = re.compile(
    rf"\b{_N}(?:\s*\(\d+\))?\s*(?:\+|plus|or more)?\s*(?:(?:--?|–|—|to|or)\s*{_N}\s*(?:\(\d+\))?\s*\+?\s*)?"
    r"(?:or more\s+)?(?:years?|yrs?)\b", re.I)
_OPTIONAL = re.compile(r"\b(?:prefer(?:red|ably|ence)?|nice[- ]to[- ]haves?|bonus|ideally|desired|a plus|pluses)\b", re.I)
# "3+ years of audit, SOX or risk experience, preferred."
_ALL_OPTIONAL = re.compile(
    r"[,;(–—-]\s*(?:(?:is|are|but|not|required|strongly|highly|would be|a|an)\s+)*"
    r"(?:preferred|desired|desirable|plus|optional|nice to have)\W*$", re.I)
_HEADING = re.compile(r"qualification|requirement|skill|experience|nice|bonus|plus|you|what|who|about|responsib", re.I)
_HISTORY = re.compile(
    r"\b(?:for|over|past|last|nearly|spent|next|in|within|after|first|every)\s+(?:(?:the|more|than|over|past|last|nearly|next)\s+)*$|"
    r"\b(?:up to|less than|fewer than|no more than|not more than|under|maximum(?: of)?)\s+(?:about |around |approximately )?$", re.I)
_NOT_WORK = re.compile(
    r"\s*(?:in a row|running|straight|with us|of service|of employment|ago\b|contract|term\b|warranty|old\b|of age|or older)", re.I)
_OFF_TOPIC = re.compile(r"\b(?:founded|vest(?:ing|s)?|leave|vacation|holidays?|paid|series|customers|tuition|401|403|recruiting team)\b", re.I)

# Ways to qualify. A degree is one; a line may offer experience, or a lower degree with more of it, instead.
_DEGREE = re.compile(r"\b(?:bachelor|master|degree|diploma|baccalaureate|b\.?s\.?|b\.?a\.?|m\.?s\.?)\b|bachelor['’]?s", re.I)
_HIGHER = re.compile(r"\b(?:bachelors?|masters?|baccalaureate|(?:college|university|undergraduate|four-year|4-year) degree|b\.?s\.?|b\.?a\.?|m\.?s\.?)\b|bachelor['’]?s", re.I)
_LOWER = r"(?:high[- ]school|hs diploma|ged\b|associate['’]?s?\b|a\.?a\.?s?\b)"
_INSTEAD = r"\bin (?:lieu|place) of\b|\bsubstitut(?:e|ed|es|ion|ions)\b|\binstead of a\b|\bwithout (?:an? |any )?(?:[\w'’]+ )?degree|\bno degree"
_STAND_IN = re.compile(rf"{_INSTEAD}|\b{_LOWER}", re.I)
_FILLER = (
    r"(?:have|has|at least|an?|the|minimum(?: of)?|approximately|equivalent|equal|relevant|related|work|practical|professional|"
    r"industry|additional|experience)")
_OR_YEARS = re.compile(rf"(?<!and/)\bor\b[\s,(]*(?:{_FILLER}[\s,(]+)*(?:{_N}\b|{_LOWER})", re.I)
_OR_DEGREE = re.compile(
    r"\bor\b\s*(?:an? )?(?:(?:relevant|related|advanced|completed|university|college|technical|four-year|4-year|recent)\s+)*"
    r"(?:bachelor|master|degree\b|b\.?[sa]\.?\b|m\.?s\.?\b)", re.I)
_STARTS_OR = re.compile(r"^\W*(?:or|alternatively)\b", re.I)
_ENDS_OR = re.compile(r"(?<!and/)(?<!\w)or\W*$", re.I)
_NUMBERED = re.compile(r"^\(?(?:\d[.)]|option \w+\W)\s.*\b(?:degree|diploma|education|experience)\b", re.I)
_LEVEL = re.compile(
    r"^\W*(?:(?i:(?:entry|junior|jr|mid|intermediate|senior|sr|staff|principal|associate|experienced|expert|advanced)"
    r"(?:[- ](?:level|career))?(?: (?:analyst|engineer|consultant|auditor|specialist))?)|"
    r"(?:L|IC|(?i:level|grade|band|tier))[ -]?(?:\d|[IV]+)|[A-Za-z /]{3,40} (?:I{1,3}|IV|V))\s*(?:[:(–—]|-\s)")

_NOT_A_RULE = re.compile(
    r"regardless|without regard|discriminat|not required|not require|not need|equal opportunity|protected (?:class|status|veteran|by law|under)|"
    r"if required|may be required|\bno (?:active |current |security |government )*clearance", re.I)
_US = r"(?:us|united states)"
_LEVELS = r"(?:interim |active |current |final |dod |doe |us )*(?:secret|top[- ]secret|ts\b|ts/sci|public trust|[ql]\b|yes\b|sci\b|confidential|nato|full scope|poly)"
_CLEARANCE = re.compile(
    r"\b(?:active|current(?:ly)?|existing|hold|possess\w*|must have|requires?|obtain|eligib\w+ for)\b[^.]{0,80}\b(?:clearance|ts/sci)\b|"
    r"\bclearance\b[^.]{0,30}\brequired|\bclearance at the\b|\b(?:secret|ts/sci|top secret|poly(?:graph)?) clearance (?:is )?required|"
    rf"\b(?:clearance|able to obtain|citizen(?:ship)?)\b[^.:]{{0,40}}:\s*{_LEVELS}|"
    rf"\b{_US} citizen(?:s|ship)?\b[^.]{{0,40}}\b(?:required|only|must)|"
    rf"\b(?:must be|requires?|required|only)\b[^.]{{0,40}}\b(?:{_US} (?:citizen|person|national)|citizens? of the {_US})|"
    # A whole line of a list: "TS/SCI clearance with a polygraph", "US Citizenship / No Dual".
    rf"^\W*(?:an? |active |current )*{_LEVELS}[^.:]{{0,30}}\bclearance\b[^.:]{{0,40}}$|^\W*{_US} citizen(?:s|ship)?\b[^.:]{{0,30}}$|"
    r"\bcitizenship\b[^.]{0,20}\brequired|\bUS persons?\b|\bnot accepting applications from non-?citizens|"
    rf"\bcitizenship-based (?:legal )?restrictions|\bunable to hire\b[^.]{{0,40}}\bwithout (?:a )?{_US} citizenship|"
    # ITAR counts where it limits who can be hired, not where the work is about it.
    r"^\W*ITAR\b[^.:]{0,20}\brequirements?\s*(?::|$)|\b(?:eligible|able|authorized|permitted) to access\b[^.]{0,30}\bITAR\b|"
    # Export control rules (ITAR, EAR) on who may be hired: in effect U.S. persons only  # from now on
    r"\b(?:role|position|job|applicants?|candidates?|employment|work)\b[^.]{0,80}\b(?:subject to|requires?|due to)\b[^.]{0,60}"  # from now on
    r"\bexport[- ]control(?:led)?\b|\bmust (?:meet|satisfy|comply with)\b[^.]{0,40}\bexport[- ]control\w*\b|"  # from now on
    r"\b(?:role|position|job|applicants?|candidates?|employment)\b[^.]{0,80}\b(?:subject to|access to|requires?|due to|involves)\b[^.]{0,80}\bITAR\b",
    re.I)
_FIRM = re.compile(r"\b(?:must|required|requires)\b", re.I)
_SENTENCE_END = re.compile(r"[.;]\s")
_CITIZEN_ONLY = re.compile(r"[.;]\s|,? and\b[^.;]*\b(?:clearance|sponsorship)\b")
_NO = re.compile(r"\b(?:clearance|citizen(?:ship)?|able to obtain)\b[^.:]{0,40}:\s*(?:none|no\b|n/?a\b|not\b)", re.I)
# Checks that go by the same name but have nothing to do with state secrets.
_OTHER_CLEARANCE = re.compile(
    r"(?:fingerprint\w*|background(?: check\w*)?|criminal\w*(?: \w+)?|child abuse|medical|doj|live ?scan|tuberculosis|tb|customs|"
    r"credit|drug(?: \w+)?|police)[\s,/]+(?:and/or |and |or )?clearances?", re.I)


# Some sites run a whole posting together. There, bullets and headings start a new line.
_KIND = (
    r"(?:Minimum|Basic|Required|Preferred|Desired|Additional|Key|Essential|Primary|Core|Position|Job|Other|Bonus|Technical|Work|"
    r"Professional|Special|Educational?|MINIMUM|BASIC|REQUIRED|PREFERRED|DESIRED|ADDITIONAL|KEY|ESSENTIAL|POSITION|JOB)")
_TOPIC = (
    r"(?:(?:Q|q)ualifications|(?:R|r)equirements?|(?:S|s)kills|(?:R|r)esponsibilities|(?:D|d)uties|(?:F|f)unctions|(?:E|e)ducation|"
    r"(?:E|e)xperience|(?:C|c)ertifications?|(?:C|c)ompetencies|(?:K|k)nowledge|(?:A|a)bilities|"
    r"QUALIFICATIONS|REQUIREMENTS?|SKILLS|RESPONSIBILITIES|DUTIES|FUNCTIONS|EDUCATION|EXPERIENCE)")
_TOPICS = rf"{_TOPIC}(?:(?:,? (?:and|&|AND) |, |/){_TOPIC})*"
_RUN_IN = re.compile(
    rf"(?<![A-Za-z] )(?<![A-Za-z])((?:{_KIND} )+{_TOPICS}|{_TOPICS}|You Have|Nice If You Have|Nice (?:T|t)o (?:H|h)ave|"
    rf"What (?:Y|y)ou[’']?(?:ll| will)? (?:\w+ ?){{1,3}})(?=\s*:)\s*:|"
    rf"(?<=[a-z0-9.):;!?])\s*\b((?:{_KIND} )+{_TOPICS}|You Have|Nice If You Have)(?=\s*:|\s+(?:[-*•●]|[A-Z0-9]))\s*:?")
_BULLET = re.compile(r"\s*[•●▪◦]\s*|\s+[*·-]\s+(?=[A-Z0-9])")


def _unfold(text: str) -> str:
    return "\n".join(
        _RUN_IN.sub(lambda m: f"\n{m[1] or m[2]}:\n", _BULLET.sub("\n", line)) if len(line) > 500 or "•" in line[1:] else line
        # "Bachelor's degree ORAt least", and "0 4 years" in a text that lost its dashes.
        for line in re.sub(r"(?<!\d)0 (?=[1-9]\d? years\b)", " 0-", re.sub(r"\bOR(?=[A-Z][a-z])", "OR ", text)).split("\n"))


# After a semicolon, years may be another way to qualify: "4 years with a degree; 8 years without".
_SENTENCE = re.compile(r"\n+|(?<=[a-z)][.;])\s+(?=[A-Z])|(?<=[a-z]{4}\.)(?=[A-Z][a-z]+[ ,])|(?<=[a-z)]\.)\s+(?=\d+\+?\s*(?:(?:-|–|to)\s*\d+\+?\s*)?(?:years?|yrs?)\b)")


@lru_cache(maxsize=4096)
def lines(text: str) -> tuple[str, ...]:
    return tuple(" ".join(p.split()) for p in _SENTENCE.split(_unfold(text)) if p.strip())


def _number(text: str) -> int:
    return int(text) if text.isdigit() else _NUMBERS[text.lower()]


@lru_cache(maxsize=4096)
def rules(text: str) -> tuple[str, ...]:
    """The lines that state requirements, leaving out lists headed as preferred."""
    kept, optional, firm = [], False, False
    for line in lines(text):
        if len(line) < 60 and not re.search(r"\d|\.$", line) and (line.endswith(":") or _HEADING.search(line)):
            # "AWS preferred" is an item; "Preferred qualifications" is a heading.
            if not _OPTIONAL.search(line):
                optional = False
            elif (line.endswith(":") or _OPTIONAL.match(line) or _HEADING.search(line)) and not firm:
                optional = True
            # "Minimum qualifications" right before "Preferred qualifications" has its items after both.
            firm = bool(re.match(r"(?:minimum|required|basic)\b", line, re.I))
        else:
            firm = False
        if not optional:
            kept.append(line)
    return tuple(kept)


def _degree_will_do(line: str) -> bool:
    """Whether the line asks for years only of people without a degree, as in "a degree or 4 years of experience"."""
    for m in _OR_YEARS.finditer(line):
        before = line[: m.start()]
        if _DEGREE.search(before) and not _YEARS.search(before) and not re.search(r"\d\W*$", before):
            return True
    for m in _OR_DEGREE.finditer(line):
        before = line[: m.start()]
        if _YEARS.search(before) and not _DEGREE.search(before) and not _YEARS.search(line[m.end() :]):
            return True
    return False


def _years_in(line: str, everyone: bool = False) -> int:
    """Years one line asks for, 0 if none. Leaves out what it asks only of people without a degree, unless `everyone`."""
    # "Three years of IT experience, at least two years of which in security" asks for three.
    line = re.sub(rf",?\s*(?:(?:including|with|at least|a minimum of)\s+)*{_N}\s*(?:\(\d+\)\s*)?years?,? of which\b", "", line, flags=re.I)
    # "Three (3) years", a "4 year degree", and "35 years of experience" in a text that lost the dash of 3-5.
    line = re.sub(r"\s*\(\d+\)", "", line)
    line = re.sub(r"\b(?:four|two|[24])[- ]year\b(?= (?:\w+ )?(?:degree|college|university|program))", "", line, flags=re.I)
    line = re.sub(r"^(\W*)([1-9])([2-9]|1\d)(?= years of (?:\w+ )*experience\b)", lambda m: m[0] if int(m[2]) >= int(m[3]) or int(m[2] + m[3]) < 16 else f"{m[1]}{m[2]}-{m[3]}", line)
    if _ALL_OPTIONAL.search(line) or _degree_will_do(line):
        return 0
    if not everyone and _STAND_IN.search(line):
        line = "; ".join(p for p in re.split(r"[;.]\s|(?<!and/)\bor\b", line, flags=re.I) if not _STAND_IN.search(p))
    clauses = re.split(r"[;()]|,(?!\d)|\bor\b(?= (?:a )?(?:ph\.?d|doctor))", line, flags=re.I)
    found = [
        _number(m[1])
        for clause in clauses
        if not (_OPTIONAL.search(clause) or re.search(r"\b(?:ph\.?d|doctorate)\b", clause, re.I))
        for m in _YEARS.finditer(clause)
        if not _HISTORY.search(clause[: m.start()]) and not _NOT_WORK.match(clause[m.end() :])
    ]
    found = [n for n in found if n <= 15]
    if not found:
        return 0
    # A line about degrees offers alternatives, such as fewer years with a master's.
    return min(found) if _DEGREE.search(line) else max(found)


@lru_cache(maxsize=4096)
def years_required(text: str) -> tuple[int, str]:
    """The most years any requirement asks for, and the line that says so.

    Alternatives count as one requirement, and the easiest of them is what it asks for.
    """
    asks: list[list[tuple[int, str]]] = [[(0, "")]]
    numbered, levels, lower = [], [], []
    either, schooled = False, False
    for line in rules(text):
        if _OFF_TOPIC.search(line):
            continue
        years = _years_in(line)
        degree = bool(_DEGREE.search(line)) and not _OPTIONAL.search(line)
        schooled |= bool(_HIGHER.search(line))
        either |= bool(_STARTS_OR.search(line))
        if not years and _STAND_IN.search(line):
            if not re.search(_INSTEAD, line, re.I):
                lower.append([(_years_in(line, everyone=True), line)])
        elif either and (years or degree):
            asks[-1].append((years, line))
        elif _NUMBERED.search(line) and (years or line.lower().startswith("option")):
            numbered.append((years, line))
        elif _LEVEL.search(line) and _YEARS.search(line):
            levels.append((years, line))
        elif years or degree:
            asks.append([(years, line)])
        if line.strip(" -,;:").lower() == "or":
            either = True
        elif years or degree or line[-1:] in ".;:" or len(line) > 40:
            either = bool(_ENDS_OR.search(line))
    # What people with a lower degree need matters only if the posting speaks of no higher one.
    asks += [g for g in (numbered, levels) if g] + ([] if schooled else lower)
    return max(min(group, key=lambda a: a[0]) for group in asks)


@lru_cache(maxsize=4096)
def years_wished(text: str) -> int:
    """The most years of experience that the posting prefers without requiring them."""
    firm, found = set(rules(text)), [0]
    for line in lines(text):
        if _OFF_TOPIC.search(line) or _degree_will_do(line):
            continue
        for clause in re.split(r"[;()]|,(?!\d)", line):
            if line in firm and not (_OPTIONAL.search(clause) or _ALL_OPTIONAL.search(line)):
                continue
            found += [_number(m[1]) for m in _YEARS.finditer(clause)
                      if not _HISTORY.search(clause[: m.start()]) and not _NOT_WORK.match(clause[m.end() :])]
    return max((n for n in found if n <= 15), default=0)


def degree_is_enough(text: str) -> bool:
    """Whether a degree can stand in for all experience: "a bachelor's degree or 4 years of experience"."""
    return any(_degree_will_do(line) and max(_number(m[1]) for m in _YEARS.finditer(line)) <= 4 for line in rules(text) if _YEARS.search(line))


_NONE_NEEDED = re.compile(
    r"\bentry[- ]level\b|\bno (?:prior )?experience (?:is )?(?:required|necessary|needed)|"
    r"\b0\s*(?:\+|(?:-|–|—|to)\s*\d+\+?)?\s*years?\b", re.I)


def experience(text: str) -> tuple[int | None, str]:
    """Years of experience required, None if not stated, and the line that says so."""
    years, proof = years_required(text)
    if years:
        return years, proof
    line = next((x for x in rules(text) if _NONE_NEEDED.search(x)), "")
    return (0, line) if line else (None, "")


# Federal agencies' postings, which follow one layout. Copies of them often lack the line about citizenship.
_FEDERAL = re.compile(
    r"(?is)^\W*summary\b\W*this is a (?:title (?:5|32) )?(?:\w+ )?national guard\b|^\W*summary\b.*\bconditions of employment\b.*(?:veterans?['’]?s?['’]? preference|(?:federal|excepted|competitive) service|"
    r"merit (?:promotion|system)|\bOPM\b|\bGS-\d)")


_CLEARED_TITLE = re.compile(
    r"\bclearance\b|\b(?:active|top)[- ]secret\b|\bts ?/?sci\b|\bpoly(?:graph)?\b|\bcitizen(?:ship|s)?\b.*\brequired\b", re.I)


def needs_clearance(text: str, title: str = "") -> str:
    """The line that asks for a clearance or citizenship, or an empty string."""
    if _CLEARED_TITLE.search(title) and not _OPTIONAL.search(title):
        return title
    if _FEDERAL.match(text):
        return "a federal agency's job, which only U.S. citizens can get"
    firm = set(rules(text))
    for line, after in pairwise([*lines(text), ""]):
        if line not in firm and not _FIRM.search(line):
            continue  # it is among what would be nice to have
        # "US citizenship required:" has its answer on the next line.
        whole = f"{line} {after}" if line.endswith(":") and len(line) < 150 else line
        bare = re.sub(r"\([^)]*\)", "", whole.replace("U.S.", "US").replace("U. S.", "US"))
        bare = _OTHER_CLEARANCE.sub("", bare)
        for m in _CLEARANCE.finditer(bare):
            start = max(bare.rfind(". ", 0, m.start()), bare.rfind("; ", 0, m.start()), m.start() - 120, 0)
            # "Must be a US citizen and able to obtain a clearance if required" is still firm about the first part.
            ends = _CITIZEN_ONLY if "citizen" in m[0].lower() and "clearance" not in m[0].lower() else _SENTENCE_END
            around = bare[start : m.end()] + ends.split(bare[m.end() : m.end() + 120])[0]
            if not (_NOT_A_RULE.search(around) or _OPTIONAL.search(around) or _NO.search(around)):
                return whole
    return ""


_DIGITAL_TITLE = re.compile(
    r"cyber|info(?:rmation)?[- ]?(?:systems )?sec|\bit\b|\bai\b|\bgrc\b|\bsoc (?:2|analyst)|technology|\btech\b|application|appsec|product|"
    r"cloud|network|software|pen(?:etration)?[- ]?test|vulnerab|devsecops|\biam\b|identity|\bdlp\b|data|malware|digital|forensic|siem|"
    r"pki|fedramp|cmmc|(?:vendor|third[- ]party|supplier) risk", re.I)
_DIGITAL = re.compile(
    r"\bcyber\w*|\binfo(?:rmation)?[- ]?sec(?:urity)?\b|vulnerabilit|\bsiem\b|splunk|malware|firewall|encrypt|cryptograph|\bnist\b|"
    r"iso[ /-]?(?:iec )?270|soc ?2|penetration test|pentest|phishing|\bcloud\b|software|network security|application security|\bapis?\b|"
    r"\blinux\b|\bpython\b|\baws\b|\bazure\b|identity and access|\biam\b|endpoint|threat (?:model|hunt|intel)|authenticat|"
    r"data protection|\bowasp\b|\bcode\b|information (?:systems|technology)|\bit (?:systems|audit|control|risk|general)|\bgrc\b|\bpci\b|"
    r"\bexploit|red team|\bcis[spam]+\b|\bedr\b|\bdlp\b", re.I)
_GUARDING = re.compile(
    r"\bpatrol|\bguards?\b|\bcctv\b|video surveillance|surveillance (?:camera|system)|\bcameras?\b|badg(?:e|ing)\b|\bvisitors?\b|"
    r"\balarms?\b|physical security|\barmed\b|\bunarmed\b|first aid|\bcpr\b|de-?escalat|trespass|loss prevention|law enforcement|"
    r"security officers?|\bevacuat|\bpremises\b|\bdispatch|\bradios?\b|\bmuseum|executive protection|close protection|\bweapon|"
    r"\bfirearm|\bdoors?\b|\blocks?\b|driver['’]?s licen", re.I)


def is_guarding(title: str, text: str) -> bool:
    """Whether the security in the title is that of buildings or people rather than of computers."""
    if not text or _DIGITAL_TITLE.search(title):
        return False
    digital, guarding = (len({m[0].lower() for m in pattern.finditer(text)}) for pattern in (_DIGITAL, _GUARDING))
    return not digital or guarding > digital


