"""The version of the rules that work out what a description says. When it changes, every posting is read again by
the new rules (store.py). A rule line ending in "# from now on" doesn't count: it applies only to postings read after
it, and those already read stay as they are, so a small rule doesn't cost a re-read of every posting."""
import hashlib
import re
from pathlib import Path

FILES = ("reading.py", "asks.py", "facts.py", "screen.py", "people.py", "skills.toml")  # what holds the rules
_FROM_NOW_ON = re.compile(rb"^[^\n]*#\s*from now on\s*\n", re.M)


def rules_version() -> str:
    here = Path(__file__).parent
    return hashlib.sha256(b"".join(_FROM_NOW_ON.sub(b"", (here / n).read_bytes()) for n in FILES)).hexdigest()[:12]


VERSION = rules_version()
