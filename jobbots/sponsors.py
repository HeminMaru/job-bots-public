"""Which employers ask for H-1B work visas, from the Labor Department's yearly file of labor condition applications (LCAs).

An employer files an LCA before it asks for an H-1B visa, so the file shows who sponsors and for which jobs. Download it by
hand from https://www.dol.gov/agencies/eta/foreign-labor/performance ("LCA_Disclosure_Data_FY2026_Q4.xlsx"): the site
refuses programs. Each file holds one quarter of a federal fiscal year, which begins on October 1, so give all four.
Then, with openpyxl installed:

    DATABASE_URL=... python -m jobbots.sponsors ~/Downloads/LCA_Disclosure_Data_FY2026_Q*.xlsx

Only the totals for each employer are kept. The file also names the people who filed; nothing of that is read.
"""

from __future__ import annotations

import os
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .core import company_words

COLUMNS = ("CASE_STATUS", "VISA_CLASS", "DECISION_DATE", "JOB_TITLE", "SOC_CODE", "EMPLOYER_NAME", "TRADE_NAME_DBA",
           "EMPLOYER_FEIN", "EMPLOYER_POC_EMAIL", "PW_WAGE_LEVEL", "NEW_EMPLOYMENT", "CHANGE_EMPLOYER")
_FILED = ("certified", "certified - withdrawn")  # the Labor Department accepted it; a later withdrawal still shows intent
# Information security analysts and engineers, penetration testers and digital forensics analysts.
_SECURITY_CODES = ("15-1212", "15-1299.04", "15-1299.05", "15-1299.06")
_SECURITY_TITLE = re.compile(
    r"secur|cyber|\binfosec|\bsoc\b|\bgrc\b|\bit audit|information assurance|penetration|vulnerab|forensic|"
    r"\bidentity and access|\biam\b|threat|incident response", re.I)
_JUNIOR = ("I", "II")  # the two lowest of the four wage levels, set by the job's experience and duties
SHARE = 0.6  # a short name stands for the longest one starting with it only if that one has this share of their filings
INITIALS_FROM = 100  # filings in a year of an employer known by its initials; smaller ones are not, and initials are few
_PLACES = frozenset("us usa america north na".split())  # Ernst & Young U.S. LLP is EY


# Mail that anyone can have, which says nothing of the employer.
_FREE_MAIL = frozenset("gmail googlemail yahoo ymail hotmail outlook live msn aol icloud me mac protonmail proton gmx zoho mail "
                       "comcast att verizon qq 163 126 rediffmail".split())


@dataclass
class Employer:
    name: str  # as the employer filed it; the name with the most filings when several spellings share a key
    how: str = "name"  # how a company's name leads to it: its name, a trade name, its web address, the start of its name or its initials
    parts: dict[str, list[int]] = field(default_factory=dict)  # by tax number: filings, for security, junior, for new hires

    @property
    def filings(self) -> int:
        return sum(c[0] for c in self.parts.values())

    @property
    def security(self) -> int:  # for security, IT audit and GRC jobs
        return sum(c[1] for c in self.parts.values())

    @property
    def junior(self) -> int:  # at the two lowest wage levels
        return sum(c[2] for c in self.parts.values())

    @property
    def new_hires(self) -> int:  # for someone new to the employer, not for one it already employs
        return sum(c[3] for c in self.parts.values())

    def add(self, other: Employer) -> None:
        """Count the other's filings too, each employer once however many names lead to it."""
        for tax, counts in other.parts.items():
            if counts[0] > self.parts.get(tax, [0])[0]:
                self.parts[tax] = counts


def is_security(title: str, code: str) -> bool:
    return code.startswith(_SECURITY_CODES) or bool(_SECURITY_TITLE.search(title))


def _filed(rows: Iterable[dict]) -> Iterator[tuple[dict, str, str]]:
    """Each filing that counts, with the employer's name and tax number."""
    for row in rows:
        if str(row["CASE_STATUS"] or "").lower() in _FILED and row["VISA_CLASS"] == "H-1B":
            name = str(row["EMPLOYER_NAME"] or "").strip()
            yield row, name, str(row.get("EMPLOYER_FEIN") or "").strip() or "name " + "".join(company_words(name))


def _counts(row: dict) -> list[int]:
    return [1, is_security(str(row["JOB_TITLE"] or ""), str(row["SOC_CODE"] or "")),
            str(row["PW_WAGE_LEVEL"] or "").strip() in _JUNIOR, bool(row["NEW_EMPLOYMENT"] or row["CHANGE_EMPLOYER"])]


def _count(each: Employer, tax: str, row: dict) -> None:
    counts = each.parts.setdefault(tax, [0, 0, 0, 0])
    for n, more in enumerate(_counts(row)):
        counts[n] += more


def web_name(email: str) -> str:
    """The name in the address of an employer's mail, as pwc for someone@pwc.com; empty for mail that anyone can have.
    Only this part of an address is read."""
    labels = [part for part in email.rsplit("@", 1)[-1].strip().lower().split(".") if part] if "@" in email else []
    if len(labels) < 2:
        return ""
    stem = labels[-3] if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in ("co", "com", "org", "ac", "gov", "net") else labels[-2]
    stem = re.sub(r"[^a-z0-9]", "", stem)
    return "" if stem in _FREE_MAIL or len(stem) < 2 else stem


def employers(rows: Iterable[dict]) -> dict[str, Employer]:
    """The H-1B filings of each employer, by company key: each row is one filing, with the columns in COLUMNS.

    Filings under one tax number are one employer's, under whichever of its names: Cleveland Clinic and The Cleveland
    Clinic Foundation. A name counts them all if it starts as the employer's main one does, so that Zappos.com, which
    files under Amazon's number, is not given Amazon's filings."""
    found: dict[str, Employer] = {}
    spellings: dict[str, Counter] = defaultdict(Counter)
    taxed: dict[str, Employer] = {}
    for row, name, tax in _filed(rows):
        key = "".join(company_words(name))
        if key:
            _count(found.setdefault(key, Employer(name)), tax, row)
            _count(taxed.setdefault(tax, Employer(name)), tax, row)
            spellings[key][name] += 1
            spellings[tax][name] += 1
    for key, each in found.items():
        each.name = _most(spellings[key])
        first = company_words(each.name)[0]
        for tax in each.parts:
            if company_words(_most(spellings[tax]))[0] == first:
                each.parts[tax] = taxed[tax].parts[tax]
    return found


def _most(names: Counter) -> str:
    return max(names, key=lambda n: (names[n], n))


def web_names(rows: Iterable[dict]) -> dict[str, Employer]:
    """The employers that each web address leads to: the address its mail mostly comes from, for each tax number. A firm
    of several, such as Deloitte, shares one."""
    mail: dict[str, Counter] = defaultdict(Counter)
    taxed: dict[str, Employer] = {}
    spellings: dict[str, Counter] = defaultdict(Counter)
    for row, name, tax in _filed(rows):
        mail[tax][web_name(str(row.get("EMPLOYER_POC_EMAIL") or ""))] += 1
        _count(taxed.setdefault(tax, Employer(name)), tax, row)
        spellings[tax][name] += 1
    given: dict[str, Employer] = {}
    for tax, stems in mail.items():
        stem = _most(stems)
        if stem:
            each = given.setdefault(stem, Employer("", how="web"))
            each.add(taxed[tax])
    for each in given.values():
        top = max(each.parts, key=lambda t: (each.parts[t][0], t))
        each.name = _most(spellings[top])
    return given


def trade_names(rows: Iterable[dict]) -> dict[str, Employer]:
    """The filings under each trade name that differs from the employer's own, as Vanguard for The Vanguard Group, Inc."""
    found: dict[str, Employer] = {}
    for row, name, tax in _filed(rows):
        named = re.split(r"\bd/?b/?a\b", name, maxsplit=1, flags=re.I)
        for trade in {str(row["TRADE_NAME_DBA"] or "").strip(), named[1].strip(" :,.") if len(named) > 1 else ""} - {""}:
            key = "".join(company_words(trade))
            if key and key != "".join(company_words(named[0])):
                _count(found.setdefault(key, Employer(name, how="trade")), tax, row)
    return found


def _shorter(name: str) -> Iterator[str]:
    """The names that a company may go by: its first words, and Amazon for Amazon.com or Mercor for Mercor.io."""
    words = company_words(name)
    for n in range(1, len(words)):
        yield "".join(words[:n])
    web = re.match(r"\s*([a-z0-9-]+)\.(?:com|io|ai|net|org|co)\b", name, re.I)
    if web:
        yield web[1].lower().replace("-", "")


def aliases(found: dict[str, Employer]) -> dict[str, Employer]:
    """Short names for employers known by a longer one, as job boards say Meta for Meta Platforms, Inc.

    A short name stands for all the employers whose names start with it if one of them has SHARE of their filings, so
    that a word that begins many names stands for none. An employer filing under the short name itself counts as one of
    them: Deloitte LLP files few, and Deloitte stands for the firm's other names too."""
    groups: dict[str, list[Employer]] = defaultdict(list)
    for each in found.values():
        for short in set(_shorter(each.name)):
            if len(short) >= 4:
                groups[short].append(each)
    given = {}
    for short, members in groups.items():
        own = found.get(short)
        members = [*members, own] if own else members
        top = max(members, key=lambda e: (e.filings, e.name))
        whole = _together(Employer(top.name, how="start"), members)
        if not (own and top.parts.keys() <= own.parts.keys()) and top.filings >= SHARE * whole.filings:
            given[short] = whole
    return given


def _together(whole: Employer, members: Iterable[Employer]) -> Employer:
    """The filings of all the members, each employer counted once."""
    for each in members:
        whole.add(each)
    return whole


def _initials(name: str) -> set[str]:
    """SAIC for Science Applications International Corporation, EY for Ernst & Young U.S. LLP."""
    every = [w for w in re.findall(r"[^\W_]+", name.lower()) if w not in ("and", "of", "the")]
    short = company_words(name)
    while len(short) > 1 and short[-1] in _PLACES:
        short = short[:-1]
    return {"".join(w[0] for w in words) for words in (every, short) if 2 <= len(words) <= 5}


def initials(found: dict[str, Employer]) -> dict[str, Employer]:
    """Initials of large employers, if no employer files under them and one has SHARE of the filings of all with them."""
    groups: dict[str, list[Employer]] = defaultdict(list)
    for each in found.values():
        for short in _initials(each.name):
            if short not in found:
                groups[short].append(each)
    given = {}
    for short, members in groups.items():
        top = max(members, key=lambda e: (e.filings, e.name))
        if top.filings >= INITIALS_FROM and top.filings >= SHARE * _together(Employer(""), members).filings:
            given[short] = _together(Employer(top.name, how="initials"), [top])
    return given


def every_name(rows: list[dict]) -> tuple[dict[str, Employer], dict[str, Employer]]:
    """The employers by their own names, and every name that a company may be found by, with the filings it stands for."""
    found = employers(rows)
    starts, webs = aliases(found), web_names(rows)
    # A name that a firm's other names share stands for them all, even where a small part of the firm files under it:
    # Deloitte LLP files few, and Deloitte is the whole firm. Not where another employer has the name.
    firms = {k: e for k, e in starts.items() if k in found}
    firms |= {k: e for k, e in webs.items() if k in found and found[k].parts.keys() < e.parts.keys()
              and max(e.parts, key=lambda t: e.parts[t][0]) not in found[k].parts}
    # Surer ways last, so that they win: initials, the start of a name, a web address, a trade name, the name itself.
    return found, initials(found) | starts | webs | trade_names(rows) | found | firms


def read_file(path: Path) -> Iterator[dict]:
    """The rows of the Labor Department's file, with only the columns in COLUMNS."""
    from openpyxl import load_workbook  # only this command needs it

    book = load_workbook(path, read_only=True, data_only=True)
    rows = book.worksheets[0].iter_rows(values_only=True)
    head = next(rows)
    missing = [c for c in COLUMNS if c not in head]
    if missing:
        sys.exit(f"{path.name} has no column {', '.join(missing)}; the Labor Department may have changed the file")
    places = [head.index(c) for c in COLUMNS]
    for row in rows:
        yield {c: row[i] for c, i in zip(COLUMNS, places, strict=True)}
    book.close()


def fiscal_year(rows: Iterable[dict]) -> Iterator[tuple[int, dict]]:
    """Each row with the federal fiscal year of its decision, which begins on October 1."""
    for row in rows:
        day = row["DECISION_DATE"]
        if hasattr(day, "year"):
            yield day.year + (day.month >= 10), row


def main(paths: list[str]) -> None:
    from .store import Store

    years: dict[int, list[dict]] = defaultdict(list)
    for path in paths:
        for year, row in fiscal_year(read_file(Path(path).expanduser())):
            years[year].append(row)
    year = max(years, key=lambda y: len(years[y]))  # a few decisions fall outside the year that the files cover
    days = [row["DECISION_DATE"].date() for row in years[year]]
    found, given = every_name(years[year])
    store = Store(os.environ["DATABASE_URL"], date.today())
    with store.db.transaction():
        store.db.execute("TRUNCATE h1b")
        with store.db.cursor().copy("COPY h1b (key, name, how, filings, security, junior, new_hires) FROM STDIN") as copy:
            for key, each in given.items():
                own = each.how == "name" and "".join(company_words(each.name)) == key  # then the job's company has its name
                copy.write_row((key, None if own else each.name, None if each.how == "name" else each.how, each.filings, each.security,
                                each.junior, each.new_hires))
        store.keep_note("h1b", {"year": year, "first_day": min(days).isoformat(), "last_day": max(days).isoformat()})
    matched = store.db.execute(
        "SELECT count(*) AS n, count(*) FILTER (WHERE sponsor) AS found FROM "
        "(SELECT DISTINCT company, sponsor IS NOT NULL AS sponsor FROM open_jobs) AS x").fetchone()
    print(f"fiscal {year}, {min(days)} to {max(days)}: {sum(1 for _ in _filed(years[year])):,} H-1B filings by {len(found):,} employer names, "
          f"{len(given) - len(found):,} other names; {matched['found']:,} of the {matched['n']:,} companies with open jobs filed")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1:])
