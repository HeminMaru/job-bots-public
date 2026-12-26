"""Whom a job reports to, and the person a posting names for it, only as the posting states them.

Nothing is looked up elsewhere, and no addresses or phone numbers are kept: a name is kept only after a label such as
"Hiring Manager:", and a role only after "reports to".
"""

from __future__ import annotations

import re

_ROLE_WORDS = re.compile(
    r"\b(?:manager|director|head|chief|officer|ciso|cio|cto|cso|cfo|ceo|coo|cae|vp|svp|evp|avp|vice president|president|"
    r"supervisor|lead|leader|principal|partner|founder|administrator|architect|controller|auditor|engineer|analyst|specialist|"
    r"coordinator)\b", re.I)
_REPORTS = re.compile(
    r"\b(?:reports?|reporting)\s+(?:directly\s+|in\s*)?(?:to|into)\b\s*:?\s*(?:the |our |a |an |your |one of the )?([^\n|;]{2,160})", re.I)
# Where the role ends: "the CISO, who sets", "Head of Security and work closely", "CISO, with a dotted line".
_END = re.compile(
    r"\s*(?:,\s*(?=[a-z])|,\s*(?:as|who|with|where|while|this|the|you|and|in|which)\b|\s(?:and|who|with|to|in the|at|on|within|while|"
    r"for|as|is|will|you|this|where|which|but|so|from)\b(?=\s+[a-z])|\.(?=\s|$)|:|\s[-–—]\s+[a-z]|\s{2,}).*", re.S)
_ABBREVIATED = re.compile(r"\b(Sr|Jr|Mgr|Dir|Assoc|Asst|Exec|Inc|St|Mr|Ms|Mrs|Dr)\.")
_LABEL = re.compile(
    r"\b(hiring manager|recruiter|recruiting contact|talent acquisition partner|point of contact|contact person|contact|"
    r"reports to|reporting to|supervisor)\s*[:\-–]\s*", re.I)
_NAME = re.compile(r"((?:Dr\.? )?[A-Z][a-z'’-]+(?: [A-Z]\.?)? [A-Z][a-z'’-]+(?:-[A-Z][a-z]+)?)(?![\w'’])")
# Capitalised words that begin sentences or name things rather than people.
_NOT_NAMES = frozenset(
    "the our your this that these please what who when where how why deep talent team human resources information security "
    "cyber cybersecurity technology department office director manager senior junior chief vice president head lead to be "
    "tbd n/a none not hiring recruiter contact apply email phone call send if for all any job role position program project "
    "united states north south east west new york los san us usa america state county city university college school".split())
MAX_ROLE = 70


def reports_to(text: str) -> str:
    """The role a job reports to, as Director of Cybersecurity; empty if the posting does not say."""
    for found in _REPORTS.finditer(_ABBREVIATED.sub(r"\1", text)):
        role = re.sub(r"\s+", " ", _END.sub("", found[1]).strip(" ,.-–—"))
        role = role.lstrip("(") + ")" * (role.count("(") - role.count(")"))
        if (role and (role[0].isupper() or role[0].isdigit()) and _ROLE_WORDS.search(role) and len(role) <= MAX_ROLE
                and not re.search(r"@|https?:|\d{3}[\s.-]\d{4}", role)):
            return role
    return ""


def named(text: str) -> tuple[str, str]:
    """The person a posting names for the job and as what, as ("Amber Smallwood", "recruiter"); empty if it names none."""
    for found in _LABEL.finditer(text):
        name = _NAME.match(text, found.end())
        after = text[name.end():name.end() + 30] if name else ""
        if (name and not any(w.lower().strip(".") in _NOT_NAMES for w in name[1].split())
                and not _ROLE_WORDS.match(after.lstrip())):  # "Contract Task Lead" is no one's name
            label = found[1].lower()
            label = "hiring manager" if label in ("reports to", "reporting to", "supervisor") else label
            return name[1], "contact" if label in ("point of contact", "contact person") else label
    return "", ""


def people(text: str) -> dict:
    """The parts of a reading that tell whom to reach about a job."""
    name, label = named(text)
    return {"reports_to": reports_to(text), "contact": name, "contact_is": label}
