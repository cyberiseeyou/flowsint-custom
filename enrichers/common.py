"""Shared helpers for Flowsint custom enrichers.

- ``stamp(node)`` / ``now_iso()`` — every node created by a custom
  enricher carries a ``collected_at`` ISO 8601 UTC timestamp.
- ``born_to_yyyy_mm`` / ``age_from_yyyy_mm`` — TPS gives birth month +
  year only ("January 1956"); the Individual node stores it as
  ``birth_date`` "YYYY-MM" with an integer ``age``.
- Nickname map — when a found person's name differs from the seed
  Individual's name (e.g. seed "Jim Behnke", found "James Behnke"),
  the seed node is updated to the formal name with the seed name kept
  as an alias instead of creating a duplicate node.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Optional

# Nickname (lowercase) -> formal first name. Mirrors
# scrapers/name_variants.py — keep the two in sync.
NICKNAME_TO_FORMAL = {
    "jim": "James", "jimmy": "James", "jamie": "James",
    "bob": "Robert", "bobby": "Robert", "rob": "Robert",
    "robbie": "Robert", "bert": "Robert",
    "bill": "William", "billy": "William", "will": "William",
    "willie": "William", "liam": "William",
    "tom": "Thomas", "tommy": "Thomas",
    "dick": "Richard", "rick": "Richard", "ricky": "Richard",
    "rich": "Richard",
    "mike": "Michael", "mickey": "Michael", "mick": "Michael",
    "dave": "David", "davey": "David",
    "joe": "Joseph", "joey": "Joseph",
    "dan": "Daniel", "danny": "Daniel",
    "chris": "Christopher", "topher": "Christopher",
    "matt": "Matthew", "mattie": "Matthew",
    "nick": "Nicholas", "nicky": "Nicholas",
    "sam": "Samuel", "sammy": "Samuel",
    "ben": "Benjamin", "benny": "Benjamin",
    "alex": "Alexander", "al": "Alexander",
    "andy": "Andrew", "drew": "Andrew",
    "josh": "Joshua",
    "zach": "Zachary", "zack": "Zachary",
    "steve": "Steven", "stevie": "Steven",
    "johnny": "John", "jack": "John", "jake": "John",
    "hank": "Henry", "harry": "Henry",
    "charlie": "Charles", "chuck": "Charles", "chas": "Charles",
    "ed": "Edward", "eddie": "Edward", "ted": "Edward",
    "teddy": "Edward",
    "fred": "Frederick", "freddie": "Frederick",
    "frank": "Francis", "frankie": "Francis",
    "greg": "Gregory",
    "jerry": "Gerald",
    "larry": "Lawrence",
    "ron": "Ronald", "ronnie": "Ronald",
    "don": "Donald", "donnie": "Donald",
    "ray": "Raymond",
    "pete": "Peter",
    "pat": "Patrick", "patty": "Patrick",
    "tony": "Anthony",
    "vince": "Vincent", "vinny": "Vincent",
    "jeff": "Jeffrey",
    "ken": "Kenneth", "kenny": "Kenneth",
    "tim": "Timothy", "timmy": "Timothy",
    "phil": "Philip",
    "randy": "Randall",
    "nathan": "Nathan", "nate": "Nathan",
    "kate": "Katherine", "kathy": "Katherine", "katie": "Katherine",
    "liz": "Elizabeth", "lizzie": "Elizabeth", "beth": "Elizabeth",
    "betsy": "Elizabeth", "betty": "Elizabeth",
    "becky": "Rebecca",
    "maggie": "Margaret", "margie": "Margaret", "peggy": "Margaret",
    "sandy": "Sandra",
    "sue": "Susan",
    "sally": "Sarah", "sadie": "Sarah",
    "jenny": "Jennifer", "jennie": "Jennifer",
    "jessie": "Jessica",
    "tina": "Christina",
    "shelly": "Michelle", "shelley": "Michelle",
    "debbie": "Deborah", "deb": "Deborah",
    "cathy": "Catherine",
    "cindy": "Cynthia",
    "mandy": "Amanda",
    "gabby": "Gabrielle",
    "jackie": "Jacqueline",
    "vicki": "Victoria", "vickie": "Victoria",
    "jill": "Jillian",
    "gail": "Abigail",
    "molly": "Mary", "mamie": "Mary",
    "nellie": "Eleanor", "ellie": "Eleanor",
    "frankie": "Francis",
    "joey": "Joseph",
    "tommy": "Thomas",
    "ronnie": "Ronald",
    "donnie": "Donald",
    "bobbie": "Roberta",
    "billie": "William",
    "willie": "William",
}


def now_iso() -> str:
    """Current UTC time as an ISO 8601 string (collected_at)."""
    return datetime.now(timezone.utc).isoformat()


def stamp(node):
    """Set collected_at (ISO 8601 UTC) on a Flowsint node, in place.

    FlowsintType allows extra properties, so collected_at rides along
    on every node type. Returns the node for chaining.
    """
    try:
        node.collected_at = now_iso()
    except Exception:
        pass
    return node


def formal_first_name(first: str) -> Optional[str]:
    """Return the formal first name for a nickname, or None."""
    if not first:
        return None
    formal = NICKNAME_TO_FORMAL.get(first.strip().lower())
    if formal and formal.lower() != first.strip().lower():
        return formal
    return None


def born_to_yyyy_mm(born: Optional[str]) -> Optional[str]:
    """Convert a TPS 'born' value ("Month YYYY") to "YYYY-MM"."""
    if not born:
        return None
    months = {
        "january": "01", "february": "02", "march": "03", "april": "04",
        "may": "05", "june": "06", "july": "07", "august": "08",
        "september": "09", "october": "10", "november": "11", "december": "12",
        "jan": "01", "feb": "02", "mar": "03", "apr": "04",
        "jun": "06", "jul": "07", "aug": "08", "sep": "09",
        "oct": "10", "nov": "11", "dec": "12",
    }
    m = re.match(r"^\s*([A-Za-z]+)\s+(\d{4})\s*$", born.strip())
    if not m:
        return None
    month = months.get(m.group(1).lower())
    if not month:
        return None
    return f"{m.group(2)}-{month}"


def age_from_yyyy_mm(yyyy_mm: Optional[str]) -> Optional[int]:
    """Compute current age from a "YYYY-MM" birth month/year."""
    if not yyyy_mm:
        return None
    m = re.match(r"^(\d{4})-(\d{2})$", yyyy_mm)
    if not m:
        return None
    year, month = int(m.group(1)), int(m.group(2))
    now = datetime.now(timezone.utc)
    age = now.year - year
    if (now.month, now.day) < (month, 1):
        age -= 1
    return age


def names_match(name_a: str, name_b: str) -> bool:
    """Case-insensitive name comparison, ignoring extra whitespace."""
    if not name_a or not name_b:
        return False
    norm = lambda s: re.sub(r"\s+", " ", s.strip().lower())
    return norm(name_a) == norm(name_b)


def extract_street_address(address: str) -> str:
    """Extract ONLY the street address from a full address string.

    Beacon address search must send just the street (e.g. "1911 Spang
    Ave"), never the city/state/zip.
    """
    if not address:
        return ""
    addr = address.strip()
    if "," in addr:
        return addr.split(",", 1)[0].strip()
    m = re.match(
        r"^(.*?)\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?$",
        addr,
    )
    if m:
        return m.group(1).strip()
    return addr
