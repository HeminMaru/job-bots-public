"""What the bots look for: one field of work, not one person. Who a job suits is for the portal to decide."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .core import location_matches, title_matches, words


@dataclass
class Scope:
    titles: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    locations: list[str] = field(default_factory=list)
    skip_days: int = 0  # postings older than this; 0 keeps them all
    workday_searches: list[str] = field(default_factory=list)
    workday_quick: list[str] = field(default_factory=list)
    portal_searches: list[str] = field(default_factory=list)
    google_titles: list[str] = field(default_factory=list)
    google_per_day: int = 7
    google_when: str = ""  # added to each search, such as "in the last 3 days"
    # Titles of the fields next to this one. The National Labor Exchange is searched for them too, so that more of its
    # jobs are collected; they do not make a job fit (see `wants`).
    nearby_titles: list[str] = field(default_factory=list)

    def covers(self, location: str) -> bool:
        """Whether a job there is collected. One that does not clearly say where it is gets the benefit of the doubt."""
        return not location or location_matches(location, self.locations)

    def wants(self, title: str) -> bool:
        """Whether a job with this title is in the field, so that its description is worth reading."""
        have = f" {' '.join(words(title)).replace('+', '')} "
        return title_matches(title, self.titles) and not any(f" {' '.join(words(term))} " in have for term in self.exclude)


def load_scope(path: Path) -> Scope:
    return Scope(**tomllib.loads(path.read_text(encoding="utf-8")))
