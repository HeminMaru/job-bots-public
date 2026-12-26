"""Sort the lines of a posting by what they are: what the job needs, what the work is, what would be nice, and the rest."""

from __future__ import annotations

import re
from functools import lru_cache

from .screen import lines

# How much a line counts. Benefits, pay and the company's words about itself say nothing about what the job asks.
NEED, WORK, OTHER, WISH, SKIP = 1.0, 0.7, 0.6, 0.4, 0.0

_HEADINGS = [  # the first that fits
    (SKIP, r"benefits?|perks|compensation|salary|pay\b|equal|eeo|e-?verify|diversity|inclusion|what we offer|we offer|why (?:join|work|you|us)|"
           r"our (?:culture|values|mission|company|story|commitment|promise|purpose|benefits)|about (?!the (?:role|job|position|opportunity)|you\b|this)|"
           r"who we are|company|to apply\b|apply (?:now|online|today|here|through)|^apply$|^applications?$|application (?:process|deadline|window|instructions)|"
           r"physical (?:demands|requirements|activit|effort|abilit)|working conditions|work environment|travel|privacy (?:notice|policy|statement)|disclaimer|"
           r"accommodation|notice|location|schedule|shift|additional information|legal (?:notice|disclaimer)|^legal$|background check|total rewards|life at|the team\b|"
           r"hours|employment type|job type|posting|requisition|contact|next steps|interview|recruiting"),
    (WISH, r"preferred|nice|bonus|desired|desirable|plus\b|pluses|ideal|good to have|assets?\b|extra|stand out|strong candidates may|"
           r"not required|optional"),
    (NEED, r"qualif|requirement|required|must|you(?:['’]ll| will)? (?:need|bring|have|are|should|know)|who you are|about you|skills|experience|"
           r"education|looking for|knowledge|certificat|licen[cs]e|competenc|abilities|background|good fit|credentials|minimum|basic"),
    (WORK, r"responsib|dut(?:y|ies)|you(?:['’]ll| will)? (?:do|be|work)|role|position|job|overview|summary|day\b|functions?|opportunity|scope|"
           r"mission|impact|accountab|description|tasks|activities|objective|purpose|contribut"),
]
_HEADINGS = [(weight, re.compile(rf"\b(?:{words})", re.I)) for weight, words in _HEADINGS]
# Without a colon, a short line about requirements is a heading only if it names nothing: "Preferred Skills", not "CISSP preferred".
_BARE = re.compile(
    r"(?:\W*\b(?:(?:pre)?qualifications?|requirements?|required|requires|skills?|experiences?|education(?:al)?|knowledge|certifications?|licen[cs](?:es?|ures?)|"
    r"credentials|competenc(?:y|ies)|abilit(?:y|ies)|background|criteria|preferred|preferences?|desired|desirable|minimum|basic|additional|key|core|essential|"
    r"technical|professional|personal|soft|hard|special|specialized|primary|secondary|other|general|highly|related|relevant|work|position|job|role|candidates?|applicants?|"
    r"successful|the|your|our|you|what|who|we|are|is|it|for|looking|seeking|need|needed|bring|have|has|must|should|know|will|ll|re|ve|to|and|or|of|in|a|an|be|this|these|"
    r"nice|haves?|bonus|points|if|plus|pluses|ideal|ideally|ideal|good|great|stand|out|stands|extra|value|optional|not|about|assets?|fit|success|succeed|make|makes|"
    r"include|includes|years|set|sets|s|t|d)\b)+\W*|"
    r"(?!\W*(?:strong|excellent|effective|good|great|proven|solid|exceptional|outstanding|advanced|demonstrated|superior|intermediate|verbal|written|applied|experience|"
    r"knowledge|ability|must)\b).*\b(?:qualifications|requirements|skills|competencies)\W*", re.I)
_ABOUT_US = re.compile(
    r"\b401\s*\(?k|\b(?:medical|health),? (?:dental|vision)|\bpaid (?:time off|holidays|parental)|\bPTO\b|\bequal (?:opportunity|employment)|"
    r"\breasonable accommodation|\b(?:salary|pay|compensation) (?:range|is|for this)|\bannual bonus|\bstock options|\btuition|"
    r"\b(?:we are|we're|is) (?:an? |the )?(?:\w+[- ]){0,3}(?:leader|provider|leading|company|startup|firm|certified|compliant|accredited)\b|"
    r"\bour (?:customers|clients|mission|values|culture|investors|company)\b|\bfounded in\b|\bheadquartered\b|\bbacked by\b|"
    r"\b(?:race|religion|gender|veteran status|disability|sexual orientation)\b,|\bregardless of\b|\bprivacy (?:notice|policy|statement)\b|"
    r"\benable JavaScript\b|\bsubmit (?:your|a) (?:resume|application)|\bapplicants? (?:with|will|must apply)|\bthis (?:job|position) was posted by\b", re.I)
_WISH = re.compile(r"\b(?:preferred|preferably|a plus|nice to have|bonus|desired|desirable|ideally|advantageous|not required|optional)\b", re.I)
_MUST = re.compile(r"\b(?:must have|required|requires|minimum of|at least)\b", re.I)


def _heading(line: str) -> float | None:
    """How much the lines under a heading count, or None if the line is not one."""
    bare = line.strip(" *#-–—•:|").strip()
    if not bare or len(bare) > 70 or re.search(r"[.;!]$|\d{3}|, \w+, ", bare) or len(bare.split()) > 9:
        return None
    if not line.rstrip(" *").endswith(":") and not (bare[0].isupper() and len(bare.split()) <= 7):
        return None
    found = next((weight for weight, words in _HEADINGS if words.search(bare)), None)
    return None if found in (NEED, WISH) and not line.rstrip(" *").endswith(":") and not _BARE.fullmatch(bare) else found


@lru_cache(maxsize=256)
def weighed(text: str) -> tuple[tuple[float, str], ...]:
    """Each line of a posting with how much it counts, without headings and whatever does not count."""
    now, kept = OTHER, []
    for line in lines(text):
        under = _heading(line)
        if under is not None:
            # A short item such as "Strong communication skills" is no heading, unless it ends in a colon or stands for one.
            if line.rstrip(" *").endswith(":") or len(line.split()) <= 5:
                now = under
                continue
        if not now or _ABOUT_US.search(line):
            continue
        weight = now
        if _WISH.search(line):
            weight = min(weight, WISH) if not _MUST.search(line) else weight
        kept.append((weight, line))
    return tuple(kept)
