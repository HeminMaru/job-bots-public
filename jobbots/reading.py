"""Everything that a posting says, worked out once so that the portal can match it to anyone without reading it again."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict
from pathlib import Path

from .asks import WISH, weighed
from .facts import _GRADUATES, _STUDENT, read_facts
from .people import people
from .screen import degree_is_enough, experience, is_guarding, needs_clearance, years_required, years_wished

# Changes with the rules, so that every posting is read again by the new ones.
VERSION = hashlib.sha256(b"".join(Path(__file__).with_name(f"{n}.py").read_bytes() for n in ("reading", "asks", "facts", "screen", "people"))).hexdigest()[:12]

_ENTRY = re.compile(
    r"\bentry[- ]level (?:role|position|job|opportunit\w+|analyst|engineer|auditor|consultant|candidate|professional|partner|cyber\w*|information security)\b"
    r"(?![^.\n]{0,20}\bcertif)|\b(?:is|as|seeking) an? entry[- ]level\b|\bearly[- ](?:in (?:your|their) )?career\b|"
    r"\b(?:new|recent)(?:ly)? (?:college |university )?grad|\bno (?:prior |previous )?(?:professional |work |industry )?experience (?:is )?(?:required|necessary|needed)|"
    r"\bunder (?:the )?(?:direct|close) supervision|\bguidance (?:of|from) (?:more )?(?:senior|experienced)\b", re.I)
# People who rate or write answers for AI companies, whatever the title says.
_GIG = re.compile(
    r"\(AI training\)|\bAI[- ]trainers?\b|\bAI[- ]training (?:data|project|task)|\b(?:leading|top|elite) AI (?:research )?(?:labs?|teams)\b|\bper (?:accepted|approved|completed) task\b|"
    r"\b(?:train|teach|evaluate|improve) (?:and \w+ )?(?:the )?(?:next[- ]generation |cutting-edge |large |frontier |generative )?(?:AI|language) models?\b", re.I)
_SEASONED = [re.compile(p, re.I) for p in (
    # "is hiring a Senior IAM Engineer", but not "guidance from senior auditors"
    r"\b(?:as|is|are|be|hiring|seeking|for) (?:an? |the |our |this )?(?:(?!to |with |from |by |and |or )[\w&/-]+[ ,]+){0,5}senior\b(?! (?:leader|manage|executive|stakeholder|year|next|pursuing))|\bsenior[- ]level (?:role|position)|\bsenior, hands",
    r"\b(?:serves?|acts?|acting|serving|be|as) (?:as )?(?:an? |the |our )?(?:[\w-]+ ){0,3}(?:subject[- ]matter expert|sme)\b",
    r"\bmentor(?:s|ing)?,? (?:and \w+ )?(?:junior|engineers|analysts|team|other|less|more junior|staff|members|peers)",
    r"\b(?:extensive|significant|substantial|considerable|years of proven|seasoned|highly experienced)\b[^.\n]{0,50}\bexperience|\b(?:multiple|several|many) years\b",
    r"\bdeep(?:,| )[^.\n]{0,40}(?:expertise|experience|knowledge|understanding|technical)|\bexpert[- ]level|\bmastery\b|\bexpertise (?:in|with)\b",
    r"(?<!has a )(?<!has a proven )\btrack record\b|\bproven (?:[\w-]+ )?(?:experience|expertise)",
    r"\btechnical leader|\bprovides? leadership|\bleads? (?:complex|multi|high|end|the industry)|\bown(?:s|ing)? the (?:strategy|roadmap|architecture|security|end)",
    r"\b(?:strong|solid|advanced) (?:hands-on |practical |professional |technical )*(?:experience|background|expertise|proficiency)",
)]


ASKS_CHARS = 1500  # of a posting's lines kept for the portal's skill matching; every job's facts must fit in the database
LINE_CHARS = 300


def capped(lines: tuple[tuple[float, str], ...], most: int = ASKS_CHARS) -> list[list]:
    """The weightiest lines, in their own order, up to `most` characters in all: a long posting keeps what it needs
    most (the lines under "Requirements" before those under "Nice to have")."""
    keep, left = set(), most
    for at, (weight, line) in sorted(enumerate(lines), key=lambda x: -x[1][0]):
        line = line[:LINE_CHARS]
        if len(line) <= left:
            keep.add(at)
            left -= len(line)
    return [[weight, line[:LINE_CHARS]] for at, (weight, line) in enumerate(lines) if at in keep]


def read(title: str, location: str, text: str) -> dict:
    """What the posting asks for and offers. The portal's matching relies on these names."""
    years, proof = experience(text)
    body = "\n".join(line for weight, line in weighed(text) if weight >= WISH)
    return {
        "years": years,  # of experience required; None if not stated
        "years_text": proof,
        "years_firm": years_required(text)[0],
        "years_wished": years_wished(text),
        "beginner": bool(_ENTRY.search(body)) or degree_is_enough(text),
        "seasoned": sum(bool(p.search(body)) for p in _SEASONED),  # how many ways it asks for a seasoned person
        "students": bool(_STUDENT.search(text)),
        "graduates": bool(_GRADUATES.search(text)),
        "gig": bool(_GIG.search(text)),  # rating answers for AI companies
        "clearance": needs_clearance(text, title)[:300],  # the line that asks for a clearance or citizenship
        "guarding": is_guarding(title, text),
        "asks": capped(weighed(text)),  # the lines the portal looks in for skills
        **asdict(read_facts(title, location, text)),
        **people(text),  # whom it reports to, and a person it names
    }
