"""Tell whether a posting's location is in the United States."""

from __future__ import annotations

import json
import re
from functools import cache, lru_cache
from pathlib import Path

_STATES = """Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|
Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|
Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|
North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|
South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|Wisconsin|Wyoming""".replace("\n", "")
_CODES = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|"
    "NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC"
)
# Large cities, which are recognized anywhere in a location, as in "Greater Seattle office".
_CITIES = """Albuquerque|Arlington|Atlanta|Austin|Baltimore|Bay Area|Bellevue|Berkeley|Boston|Boulder|Brooklyn|Charlotte|
Chicago|Cincinnati|Cleveland|Columbus|Dallas|Denver|Detroit|Durham|Frisco|Houston|Indianapolis|Irvine|Jersey City|
Kansas City|Las Vegas|Lehi|Los Angeles|Manhattan|McLean|Menlo Park|Miami|Milwaukee|Minneapolis|Mountain View|Nashville|
New Orleans|NYC|Oakland|Orlando|Palo Alto|Philadelphia|Phoenix|Pittsburgh|Plano|Raleigh|Redmond|Redwood City|
Research Triangle|Reston|Sacramento|Salt Lake City|San Antonio|San Diego|San Francisco|San Mateo|Santa Clara|Scottsdale|
Seattle|Silicon Valley|St\\.? Louis|Sunnyvale|Tampa|Tulsa""".replace("\n", "")
_REGIONS = "mid-atlantic|midwest|north ?east|south ?east|south ?west|north ?west|north central|east coast|west coast|any state"
_COUNTRIES = """Afghanistan|Albania|Algeria|Angola|Argentina|Armenia|Australia|Austria|Azerbaijan|Bahrain|Bangladesh|
Belarus|Belgium|Bolivia|Bosnia|Botswana|Brazil|Brasil|Bulgaria|Cambodia|Cameroon|Canada|Chile|China|Colombia|Costa Rica|
Croatia|Cyprus|Czechia|Czech Republic|Denmark|Dominican Republic|Ecuador|Egypt|El Salvador|England|Estonia|Ethiopia|
Finland|France|Germany|Deutschland|Ghana|Greece|Guatemala|Honduras|Hong Kong|Hungary|Iceland|India|Indonesia|Iraq|
Ireland|Israel|Italy|Italia|Ivory Coast|Jamaica|Japan|Jordan|Kazakhstan|Kenya|Korea|Kosovo|Kuwait|Latvia|Lebanon|
Lithuania|Luxembourg|Macedonia|Madagascar|Malaysia|Malta|Mauritius|Mexico|México|Moldova|Mongolia|Montenegro|Morocco|
Mozambique|Myanmar|Namibia|Nepal|Netherlands|New Zealand|Nicaragua|Nigeria|Northern Ireland|Norway|Oman|Pakistan|
Panama|Paraguay|Peru|Philippines|Poland|Polska|Portugal|Qatar|Romania|Russia|Rwanda|Saudi Arabia|KSA|Scotland|Senegal|
Serbia|Singapore|Slovakia|Slovenia|South Africa|Spain|España|Sri Lanka|Sweden|Switzerland|Taiwan|Tanzania|
Thailand|Tunisia|Turkey|Türkiye|Uganda|Ukraine|United Arab Emirates|UAE|United Kingdom|UK|GB|Uruguay|Uzbekistan|
Venezuela|Vietnam|Viet Nam|Wales|Zambia|Zimbabwe""".replace("\n", "")
_ELSEWHERE = """EMEA|EU|APAC|LATAM|Latin America|Europe|Asia|Africa|Ontario|Quebec|Québec|British Columbia|Alberta|Manitoba|
Nova Scotia|Toronto|Vancouver, BC|Montr[eé]al|Ottawa|Calgary|Bangalore|Bengaluru|Hyderabad|Pune|Mumbai|Delhi|Chennai|
Berlin|Munich|Tel Aviv|London|Dubai|Tbilisi""".replace("\n", "")
# Countries that share their code with a state. Any town known to be abroad is taken to be in one of the first six, which
# have many postings: "Toronto, CA". The others have few, so there it takes a town that postings name: "Casablanca, MA".
_MANY = {"CA": "Canada", "CO": "Colombia", "DE": "Germany|Deutschland", "ID": "Indonesia", "IL": "Israel", "IN": "India"}
_FEW = {
    "AL": "Albania|Tirana", "AR": "Argentina|.*Buenos Aires|Capital Federal|C[oó]rdoba|Rosario|Mendoza|Mar del Plata",
    "AZ": "Azerbaijan|Baku", "KY": "Grand Cayman|George Town", "LA": "Laos|Vientiane",
    "MA": "Morocco|Casablanca|Rabat|Tang(?:ier|er)|Marrake(?:ch|sh)|F[eè][sz]|Agadir|K[eé]nitra",
    "MD": "Moldova|Chi[sș]in[aă]u", "ME": "Montenegro|Podgorica", "MN": "Mongolia|Ulaanbaatar", "MO": "Maca[ou].*",
    "MT": "Malta|Valletta|Sliema|Msida|Birkirkara|Gzira", "PA": "Panam[aá](?: City)?", "TN": "Tunisia|Tunis|Sfax|Sousse",
}

# Codes are matched in capitals only, so that "in" and "or" are not states.
_US = re.compile(rf"\b(?:USA?|U\.S\.A?\.?|AMER|Americas|(?i:united states|north america|{_STATES}))(?!\w)")
_CITY = re.compile(rf"\b(?:{_CITIES})(?!\w)", re.I)
_REGION = re.compile(rf"\b(?:{_REGIONS})(?!\w)", re.I)
_CODE = re.compile(rf"(?:^|[,;|/(\-]\s*|\s)(?P<code>{_CODES})\b")
_TOWN = re.compile(rf"(?P<town>[^,;|/()]+),\s*(?P<code>{_CODES})\b[^,;|/()]*(?:,\s*(?P<land>{_COUNTRIES})(?!\w))?")
_ABROAD = re.compile(rf"\b(?:{_COUNTRIES}|{_ELSEWHERE})(?!\w)", re.I)
# Names that no town in the first six countries above is known by.
_NAMESAKE = re.compile(rf"{_COUNTRIES}|Cairo|Milan|Paris|Warsaw", re.I)
# These cities are in the UK or Ontario as well.
_OTHER_CITY = re.compile(
    r"\b(?:Boston|Cleveland|Durham|Irvine)(?:,\s*(?:England|Scotland|\w+shire))?,\s*(?:United Kingdom|UK|England|Scotland|Ontario|ON)\b", re.I)
_NEW_MEXICO = re.compile(r"New Mexico|New England", re.I)


@cache
def _names() -> tuple[frozenset[str], frozenset[str]]:
    """Places in the U.S. and abroad, learned from 930,000 postings that also name their state or country."""
    names = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))
    return frozenset(names["us"]), frozenset(names["abroad"])


def _parts(location: str) -> set[str]:
    whole = re.split(r"[,;|/()•·]|\s[-–—]\s", location.lower())
    pieces = [p for part in whole for p in (part, *re.split(r"[-–]", part))]
    return {re.sub(r"^(?:greater|downtown|metro)\s+|\s+(?:area|metro|office|hq|\d{5}(?:-\d+)?)$", "", p.strip(" .")) for p in pieces}


def _in_a_state(location: str) -> bool:
    """Whether it names a town that can only be in the U.S., as in "Paris, TX" and "Lebanon, IN"."""
    home, _ = _names()
    for found in _TOWN.finditer(location):
        town, code = found["town"].strip(), found["code"]
        if found["land"] and town.lower() not in home:
            continue  # "Perth, WA, Australia"
        if re.fullmatch(_MANY.get(code) or _FEW.get(code, ""), town, re.I) or (code in _MANY and not _NAMESAKE.fullmatch(town)):
            continue
        return True
    return False


@lru_cache(maxsize=65536)
def in_us(location: str) -> bool | None:
    """True or False, or None when the posting does not say or the place is not a known one."""
    bare = _NEW_MEXICO.sub("", location)
    parts = {p for p in _parts(location) if not _REGION.fullmatch(p)}
    home, abroad = _names()
    foreign = bool(_ABROAD.search(bare) or parts & abroad)
    if found := {m[0].lower() for m in _US.finditer(location)}:
        # Tbilisi is in the other Georgia.
        return not (foreign and found == {"georgia"})
    if _CITY.search(_OTHER_CITY.sub("", location)) or _in_a_state(location):
        return True
    if foreign:
        return False
    return True if _CODE.search(location) or _REGION.search(location) or parts & home else None


_NAME_OF = dict(zip(_CODES.split("|"), _STATES.split("|"), strict=False))  # DC has no state name
_CODE_OF = {name.lower(): code for code, name in _NAME_OF.items()}


def matches_place(location: str, place: str) -> bool:
    """Whether a location includes a place, treating "Texas" and "TX" as the same."""
    name = _NAME_OF.get(place.upper(), place)
    if name.lower() == "washington":
        location = re.sub(r"Washington,? D\.?C\.?", "", location)
    code = _CODE_OF.get(name.lower())
    return bool(
        re.search(rf"(?<!\w){re.escape(name)}(?!\w)", location, re.I)
        or (code and re.search(rf"(?<!\w){code}(?!\w)", location) and in_us(location) is not False)
    )
