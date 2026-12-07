"""Entity resolution / merge system for Flowsint OSINT investigations.

Compares Individual nodes in a sketch, decides which ones are the same
person, and merges them — without ever deleting data. A merged-away
duplicate is removed by core merge execution (soft delete +
    snapshot) after all information transfers to the canonical node; a MERGED_INTO
edge to the canonical node, per Mat's data-retention rule.

Two stages (Option D, hybrid):
  1. Deterministic scoring (``score_pair``): normalizes names (nickname
     expansion, case, punctuation), then matches on strong identifiers
     (birth month/year, phone, email, address). Strong matches are proposed
     for review by default; automatic merging requires an explicit opt-in.
     MEDIUM matches go to the LLM for recommendation only; WEAK matches
     are distinct.
  2. LLM review (``llm_review_pair``): the local FLM model (qwen3.5:9b)
     reviews ambiguous pairs and returns a strict-JSON verdict. It may
     use ONLY the fields provided — inventing data is forbidden. LLM
     recommendations never authorize a merge unless auto-merge is explicitly
     enabled.

The merge itself (``merge_properties``) prefers non-empty values, breaks
conflicts by the later ``collected_at`` timestamp, unions aliases, and
keeps provenance (``merged_from``, ``merge_sources``).

Graph access is through the Flowsint REST API (``resolve_sketch``), so
both the host API endpoint and the enricher share this code. The
canonical node inherits copies of the duplicate's edges; the duplicate
keeps its original edges (nothing is deleted or moved).
"""

from __future__ import annotations

import json
import logging
import os
import uuid
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

try:  # Partial (masked) identifier matching; installed beside this module.
    import partial_identifiers as _pi
except Exception:  # noqa: BLE001 - partial matching is additive, never fatal
    _pi = None  # type: ignore[assignment]

try:  # Semantic projection for custom types extending Individual.
    import semantic_projection as _sp
except Exception:  # noqa: BLE001 - projection is additive, never fatal
    _sp = None  # type: ignore[assignment]

try:  # Shared name parsing/repair (initial+surname defect).
    import name_normalization as _nn
except Exception:  # noqa: BLE001 - name repair is additive, never fatal
    _nn = None  # type: ignore[assignment]

# ---------------------------------------------------------------------------
# Nickname map
# ---------------------------------------------------------------------------

#: Nickname (lowercase) -> formal first name. Used to expand a search
#: name and to match "Jim Behnke" against "James Behnke".
# Identity merges are disabled by default. A reviewer can opt in only after
# validating the matching policy against a labeled local test corpus.
AUTO_MERGE_ENABLED = os.environ.get("OSINT_ENTITY_AUTO_MERGE", "false").strip().lower() in {
    "1", "true", "yes", "on"
}

NICKNAMES: Dict[str, str] = {
    "jim": "james", "jimmy": "james", "jamie": "james",
    "bob": "robert", "bobby": "robert", "rob": "robert", "robbie": "robert",
    "bill": "william", "billy": "william", "will": "william", "willie": "william",
    "tom": "thomas", "tommy": "thomas",
    "dick": "richard", "rick": "richard", "ricky": "richard", "rich": "richard",
    "mike": "michael", "mickey": "michael", "mick": "michael",
    "dave": "david", "davey": "david",
    "joe": "joseph", "joey": "joseph",
    "dan": "daniel", "danny": "daniel",
    "chris": "christopher", "topher": "christopher",
    "matt": "matthew", "matty": "matthew",
    "nick": "nicholas", "nicky": "nicholas",
    "sam": "samuel", "sammy": "samuel",
    "ben": "benjamin", "benny": "benjamin",
    "alex": "alexander", "al": "alexander",
    "andy": "andrew", "drew": "andrew",
    "josh": "joshua",
    "zach": "zachary", "zack": "zachary",
    "steve": "steven", "stevie": "steven",
    "john": "john", "johnny": "john", "jack": "john",
    "charlie": "charles", "chuck": "charles", "chas": "charles",
    "ed": "edward", "eddie": "edward", "ted": "edward",
    "frank": "francis", "frankie": "francis",
    "george": "george", "georgie": "george",
    "henry": "henry", "harry": "henry",
    "jerry": "gerald", "gerry": "gerald",
    "larry": "lawrence",
    "pete": "peter",
    "ray": "raymond",
    "ron": "ronald", "ronnie": "ronald",
    "tony": "anthony",
    "vince": "vincent",
    "walt": "walter",
    "fred": "frederick", "freddie": "frederick",
    "greg": "gregory",
    "jeff": "jeffrey",
    "ken": "kenneth", "kenny": "kenneth",
    "kevin": "kevin", "kev": "kevin",
    "leo": "leonard",
    "lou": "louis",
    "mark": "mark", "marc": "mark",
    "paul": "paul", "paulie": "paul",
    "randy": "randall",
    "scott": "scott", "scotty": "scott",
    "sean": "sean", "shawn": "sean",
    "tim": "timothy", "timmy": "timothy",
    "todd": "todd",
    "tyler": "tyler", "ty": "tyler",
    "victor": "victor", "vic": "victor",
    "warren": "warren",
    "adam": "adam",
    "alan": "alan", "al": "alan",
    "albert": "albert", "bert": "albert",
    "arthur": "arthur", "art": "arthur",
    "carl": "carl",
    "clint": "clinton",
    "cody": "cody",
    "craig": "craig",
    "curtis": "curtis", "curt": "curtis",
    "doug": "douglas",
    "earl": "earl",
    "ernie": "ernest",
    "gabriel": "gabriel", "gabe": "gabriel",
    "homer": "homer",
    "isaac": "isaac", "ike": "isaac",
    "jared": "jared",
    "jerome": "jerome",
    "kyle": "kyle",
    "lance": "lance",
    "manuel": "manuel", "manny": "manuel",
    "martin": "martin", "marty": "martin",
    "max": "maxwell",
    "nathan": "nathan", "nate": "nathan",
    "oscar": "oscar",
    "phil": "philip",
    "russell": "russell", "russ": "russell",
    "stanley": "stanley", "stan": "stanley",
    "terry": "terrence",
    "travis": "travis",
    "vernon": "vernon", "vern": "vernon",
    "wesley": "wesley", "wes": "wesley",
    "aaron": "aaron",
    "antonio": "antonio",
    "brandon": "brandon",
    "brian": "brian",
    "bryan": "bryan",
    "calvin": "calvin",
    "cameron": "cameron",
    "chad": "chad",
    "claude": "claude",
    "colin": "colin",
    "dallas": "dallas",
    "damon": "damon",
    "derek": "derek",
    "don": "donald", "donnie": "donald",
    "dwight": "dwight",
    "edwin": "edwin",
    "floyd": "floyd",
    "forrest": "forrest",
    "garrett": "garrett",
    "gilbert": "gilbert",
    "glen": "glenn",
    "gordon": "gordon",
    "grant": "grant",
    "harvey": "harvey",
    "herman": "herman",
    "hugh": "hugh",
    "ian": "ian",
    "jacob": "jacob", "jake": "jacob",
    "jonathan": "jonathan", "jon": "jonathan",
    "jordan": "jordan",
    "julian": "julian",
    "keith": "keith",
    "kent": "kent",
    "kirk": "kirk",
    "lee": "lee",
    "leon": "leon",
    "lester": "lester",
    "logan": "logan",
    "lucas": "lucas", "luke": "lucas",
    "marshall": "marshall",
    "melvin": "melvin",
    "mitchell": "mitchell", "mitch": "mitchell",
    "morris": "morris",
    "neil": "neil",
    "norman": "norman",
    "owen": "owen",
    "patrick": "patrick", "pat": "patrick",
    "perry": "perry",
    "preston": "preston",
    "reginald": "reginald", "reggie": "reginald",
    "rodney": "rodney",
    "roger": "roger",
    "roy": "roy",
    "shane": "shane",
    "spencer": "spencer",
    "stephen": "stephen",
    "stuart": "stuart", "stu": "stuart",
    "theodore": "theodore", "ted": "theodore", "teddy": "theodore",
    "troy": "troy",
    "van": "van",
    "wallace": "wallace", "wally": "wallace",
    "wayne": "wayne",
    "willard": "willard",
    "xavier": "xavier",
    "yvonne": "yvonne",
    "mat": "mathew", "mathew": "matthew",
    # Female names and their common short forms.
    "kate": "katherine", "katie": "katherine", "kathy": "katherine",
    "kat": "katherine", "cathy": "catherine", "cat": "catherine",
    "liz": "elizabeth", "beth": "elizabeth", "betty": "elizabeth",
    "eliza": "elizabeth", "lizzie": "elizabeth",
    "sue": "susan", "susie": "susan", "suzy": "susan",
    "peggy": "margaret", "maggie": "margaret", "meg": "margaret",
    "marge": "margaret", "margie": "margaret",
    "patty": "patricia", "tricia": "patricia", "patsy": "patricia",
    "jenny": "jennifer", "jen": "jennifer", "jenn": "jennifer",
    "jess": "jessica", "jessie": "jessica",
    "becky": "rebecca", "becca": "rebecca",
    "debbie": "deborah", "deb": "deborah", "debra": "deborah",
    "kim": "kimberly", "kimmie": "kimberly",
    "angie": "angela", "angel": "angela",
    "cindy": "cynthia", "cyn": "cynthia",
    "vicki": "victoria", "vicky": "victoria", "tori": "victoria",
    "steph": "stephanie",
    "mandy": "amanda",
    "missy": "melissa", "mel": "melissa",
    "tammy": "tamara", "tam": "tamara",
    "sandy": "sandra",
    "barb": "barbara", "barbie": "barbara",
    "pam": "pamela",
    "diane": "diana", "di": "diana",
    "carol": "caroline", "carolyn": "caroline",
    "christine": "christina", "christy": "christina", "tina": "christina",
    "laurie": "laura",
    "sharon": "sharon", "shari": "sharon",
    "donna": "donna",
    "michelle": "michelle", "shelly": "michelle",
    "nicole": "nicole", "nikki": "nicole",
    "rachel": "rachel", "racheal": "rachel",
    "sarah": "sarah", "sara": "sarah", "sadie": "sarah",
    "hannah": "hannah", "anna": "hannah",
    "emma": "emma", "emily": "emily",
    "abby": "abigail", "gail": "abigail",
    "bethany": "bethany",
    "veronica": "veronica", "ronnie": "veronica",
    "vanessa": "vanessa", "nessa": "vanessa",
    "nat": "natalie", "natalia": "natalie",
    "val": "valerie",
    "gabby": "gabrielle",
    "fran": "frances",
    "jo": "joanne", "joan": "joanne",
    "teresa": "theresa", "terri": "theresa", "tess": "theresa",
    "kristen": "kristin", "kristy": "kristin", "krista": "kristin",
    "andrea": "andrea", "andi": "andrea",
    "julie": "julia", "juli": "julia",
    "megan": "megan", "meghan": "megan",
    "heather": "heather",
    "amber": "amber",
    "danielle": "danielle", "dani": "danielle",
    "brittany": "brittany", "britt": "brittany",
    "courtney": "courtney",
    "ashley": "ashley", "ash": "ashley",
    "kelly": "kelly",
    "erin": "erin",
    "stacy": "stacy", "stacey": "stacy",
    "tracy": "tracy", "tracey": "tracy",
    "kelli": "kelli",
    "rhonda": "rhonda",
    "deanna": "deanna",
    "denise": "denise",
    "tiffany": "tiffany", "tiff": "tiffany",
}

# Reverse map: formal name -> set of nicknames (for expansion).
_FORMAL_TO_NICKS: Dict[str, List[str]] = {}
for _nick, _formal in NICKNAMES.items():
    _FORMAL_TO_NICKS.setdefault(_formal, []).append(_nick)


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

def _clean_str(value: Any) -> str:
    """Return a stripped string, or '' for None/empty."""
    if value is None:
        return ""
    return str(value).strip()


def normalize_name(name: str) -> str:
    """Normalize a full name for comparison.

    Lowercases, strips punctuation (except hyphens/apostrophes inside
    words), collapses whitespace, and expands a leading nickname to
    its formal form (``Jim Behnke`` -> ``james behnke``).

    Args:
        name: Full name, e.g. "Jim Behnke" or "Conder, Malcolm L Jr".

    Returns:
        Normalized name string, e.g. "james behnke".
    """
    name = _clean_str(name).lower()
    if not name:
        return ""
    # "LAST, FIRST MIDDLE" -> "FIRST MIDDLE LAST".
    if "," in name:
        parts = [p.strip() for p in name.split(",", 1)]
        if len(parts) == 2 and parts[1]:
            name = f"{parts[1]} {parts[0]}"
    # Strip suffixes (jr, sr, ii, iii, iv).
    tokens = re.split(r"\s+", name)
    tokens = [t for t in tokens if t not in ("jr", "sr", "ii", "iii", "iv", "v")]
    # Expand a nickname first name to its formal form.
    if tokens:
        tokens[0] = NICKNAMES.get(tokens[0], tokens[0])
    name = " ".join(tokens)
    # Remove punctuation except internal hyphens/apostrophes.
    name = re.sub(r"[^\w\s'\-]", " ", name)
    name = re.sub(r"\s+", " ", name).strip()
    return name


def normalize_phone(phone: str) -> str:
    """Normalize a phone number to 10 digits (US).

    Args:
        phone: Phone in any common format.

    Returns:
        10-digit string, or "" if it cannot be parsed.
    """
    digits = re.sub(r"\D", "", _clean_str(phone))
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if len(digits) == 10 else ""


def normalize_email(email: str) -> str:
    """Normalize an email address (lowercase, strip).

    Args:
        email: Email address.

    Returns:
        Lowercase email, or "" if empty.
    """
    return _clean_str(email).lower()


def birth_key(props: Dict[str, Any]) -> str:
    """Extract a birth month/year key from node properties.

    Accepts ``birth_date`` in "YYYY-MM", "YYYY-MM-DD", "Month YYYY",
    or "MM/YYYY" form, and falls back to nothing (age alone is not
    a birth key — two people can share an age).

    Args:
        props: Node property dict.

    Returns:
        "YYYY-MM" string, or "" if no birth month/year is known.
    """
    raw = _clean_str(props.get("birth_date") or props.get("birth_month_year") or "")
    if not raw:
        year_only = props.get("birth_year")
        if year_only:
            m = re.match(r"^(\d{4})$", _clean_str(year_only))
            if m:
                return m.group(1)
        return ""
    # Year only ("1991") — a stated birth year with no month.
    m = re.match(r"^(\d{4})$", raw)
    if m:
        return m.group(1)
    # "YYYY-MM" or "YYYY-MM-DD".
    m = re.match(r"^(\d{4})-(\d{1,2})", raw)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    # "MM/YYYY".
    m = re.match(r"^(\d{1,2})/(\d{4})$", raw)
    if m:
        return f"{m.group(2)}-{int(m.group(1)):02d}"
    # "Month YYYY" (e.g. "January 1956", "Jan 1956").
    months = {
        "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
        "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
    }
    m = re.match(r"^([A-Za-z]+)\s+(\d{4})$", raw)
    if m and m.group(1)[:3].lower() in months:
        return f"{m.group(2)}-{months[m.group(1)[:3].lower()]:02d}"
    return ""


def _birth_keys_match(birth_a: str, birth_b: str) -> bool:
    """True when two birth keys agree (year-only matches its year).

    A year-only key ("1991", from a birth_year-mapped custom
    field) matches any month key in the same year; two month
    keys must be identical.
    """
    if not birth_a or not birth_b:
        return False
    if birth_a == birth_b:
        return True
    return birth_a[:4] == birth_b[:4] and (
        len(birth_a) == 4 or len(birth_b) == 4
    )


def _birth_keys_conflict(birth_a: str, birth_b: str) -> bool:
    """True when two birth keys genuinely disagree.

    Year-only vs a different year conflicts; same-year keys with
    different stated months conflict; year-only vs same-year
    month key does not.
    """
    if not birth_a or not birth_b:
        return False
    return not _birth_keys_match(birth_a, birth_b)


def _identifier_text(item: Any, *keys: str) -> str:
    """Text form of an identifier value (string or typed dict)."""
    if isinstance(item, dict):
        for key in keys:
            if item.get(key):
                return str(item[key])
        return ""
    return str(item or "")


def _get_phones(props: Dict[str, Any]) -> List[str]:
    """Collect normalized phone numbers from node properties."""
    phones: List[str] = []
    for key in ("phone", "phones", "phone_number", "phone_numbers"):
        val = props.get(key)
        if isinstance(val, (list, tuple)):
            for item in val:
                p = normalize_phone(_identifier_text(item, "number", "phone"))
                if p:
                    phones.append(p)
        elif val:
            p = normalize_phone(_identifier_text(val, "number", "phone"))
            if p:
                phones.append(p)
    return sorted(set(phones))


def _get_emails(props: Dict[str, Any]) -> List[str]:
    """Collect normalized emails from node properties."""
    emails: List[str] = []
    for key in ("email", "emails", "email_address", "email_addresses"):
        val = props.get(key)
        if isinstance(val, (list, tuple)):
            for item in val:
                e = normalize_email(_identifier_text(item, "email", "address"))
                if e:
                    emails.append(e)
        elif val:
            e = normalize_email(_identifier_text(val, "email", "address"))
            if e:
                emails.append(e)
    return sorted(set(emails))


def _get_addresses(props: Dict[str, Any]) -> List[str]:
    """Collect normalized address strings from node properties."""
    addrs: List[str] = []
    for key in ("place_of_residence", "address", "addresses", "residence",
                "mailing_address", "current_address"):
        val = props.get(key)
        if isinstance(val, (list, tuple)):
            for item in val:
                a = re.sub(r"\s+", " ", str(item)).strip().lower()
                if a:
                    addrs.append(a)
        elif val:
            a = re.sub(r"\s+", " ", str(val)).strip().lower()
            if a:
                addrs.append(a)
    return sorted(set(addrs))


def _get_city(props: Dict[str, Any]) -> str:
    """Return the normalized city, if known."""
    for key in ("city", "place_of_residence_city"):
        val = _clean_str(props.get(key)).lower()
        if val:
            return val
    # Try to pull the city out of a "street, city, ST zip" address.
    # "City, ST" (2 parts) -> city is parts[0]; "street, city, ST" (3+)
    # -> city is the second-to-last part (the last part is state/zip).
    for addr in _get_addresses(props):
        parts = [p.strip() for p in addr.split(",")]
        if len(parts) >= 3:
            return parts[-2]
        if len(parts) == 2:
            return parts[0]
        if len(parts) == 1:
            return parts[0]
    return ""


def _get_age(props: Dict[str, Any]) -> Optional[int]:
    """Return the age as an int, if known."""
    raw = props.get("age")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _name_parts(normalized: str) -> Tuple[str, str, str]:
    """Split a normalized name into (first, middle, last)."""
    tokens = normalized.split()
    if not tokens:
        return ("", "", "")
    if len(tokens) == 1:
        return (tokens[0], "", "")
    return (tokens[0], " ".join(tokens[1:-1]), tokens[-1])


def _middles_compatible(middle_a: str, middle_b: str) -> bool:
    """Whether two middle-name strings can belong to one person.

    Compatible when either is absent, they are equal, or one is
    an initial (or initial sequence) of the other: "L" and
    "Lee" agree; "A" and "B" do not. A generational suffix in
    the middle slot (normalized names keep "jr" as a token)
    must match exactly — Jr. is never silently the senior.
    """
    a = (middle_a or "").strip()
    b = (middle_b or "").strip()
    if not a or not b:
        return True
    if a == b:
        return True
    suffixes = {"jr", "sr", "ii", "iii", "iv"}
    if a in suffixes or b in suffixes:
        return False
    return a[0] == b[0]


def _reference_year(props: Dict[str, Any]) -> int:
    """Year an age was reported, from collected_at when known."""
    raw = str(props.get("collected_at") or "")
    match = re.match(r"^(\d{4})", raw)
    if match:
        return int(match.group(1))
    return datetime.now().year


def _age_birth_consistent(
    props_a: Dict[str, Any], props_b: Dict[str, Any]
) -> Tuple[bool, str]:
    """Whether one side's age agrees with the other's birth year.

    People-search records often carry an age on one node and a
    birth month/year on its duplicate. Age 57 reported in 2026
    and birth 1969-09 describe the same person; treating that
    as no corroboration strands obvious duplicates in review.
    Consistency allows one year of slack (the birthday may not
    have occurred yet in the collection year).

    Returns:
        (consistent, evidence) — evidence cites the agreeing
        pair, or "" when no age/birth pairing exists.
    """
    pairs = (
        (_get_age(props_a), birth_key(props_b), _reference_year(props_a)),
        (_get_age(props_b), birth_key(props_a), _reference_year(props_b)),
    )
    for age, birth, ref_year in pairs:
        if age is None or not birth:
            continue
        birth_year = int(birth[:4])
        implied = ref_year - age
        if abs(implied - birth_year) <= 1:
            return True, (
                f"age {age} (reported {ref_year}) agrees with "
                f"birth {birth}"
            )
    return False, ""


def _is_nickname_variant(name_a: str, name_b: str) -> bool:
    """Check whether two normalized names differ only by nickname.

    Args:
        name_a: First normalized name.
        name_b: Second normalized name.

    Returns:
        True if the first names are nickname variants of each other
        and the last names match.
    """
    fa, _ma, la = _name_parts(name_a)
    fb, _mb, lb = _name_parts(name_b)
    if la != lb or not la:
        return False
    if fa == fb:
        return False
    return NICKNAMES.get(fa, fa) == NICKNAMES.get(fb, fb)


# ---------------------------------------------------------------------------
# Deterministic scoring (Part A)
# ---------------------------------------------------------------------------

def _get_address_components(
    props: Dict[str, Any]
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """(full, partial) address components from node properties.

    Reads current/previous address props (dicts or strings),
    plain address strings, and the structured
    ``partial_addresses`` prop. Track I4: a masked address is
    corroboration evidence exactly like a masked phone.
    """
    fulls: List[Dict[str, Any]] = []
    partials: List[Dict[str, Any]] = []
    if _pi is None:
        return fulls, partials
    candidates: List[Any] = []
    for key in ("current_address", "previous_addresses", "addresses",
                "address", "mailing_address"):
        value = props.get(key)
        if isinstance(value, (list, tuple)):
            candidates.extend(value)
        elif value:
            candidates.append(value)
    for candidate in candidates:
        components = _pi.parse_address_components(candidate)
        if components is None:
            continue
        if components.get("complete"):
            fulls.append(components)
        else:
            partials.append(components)
    partials.extend(_pi.address_partials_from_props(props))
    return fulls, partials


def _partial_corroboration(
    props_a: Dict[str, Any], props_b: Dict[str, Any]
) -> Dict[str, Any]:
    """Corroboration from masked identifiers, both directions.

    A partial on either side is checked against the other side's
    full phones/emails, and phone partials are checked against
    each other (two masks of one number agree on shared positions).
    Returns the strongest tier found with evidence and conflicts;
    tier "none" when no partials exist or nothing can be checked.
    """
    empty = {"tier": "none", "evidence": [], "conflicts": []}
    if _pi is None:
        return empty
    try:
        phones_pa, emails_pa = _pi.partials_from_props(props_a)
        phones_pb, emails_pb = _pi.partials_from_props(props_b)
        addrs_full_a, addrs_part_a = _get_address_components(props_a)
        addrs_full_b, addrs_part_b = _get_address_components(props_b)
        if not (phones_pa or emails_pa or phones_pb or emails_pb
                or addrs_part_a or addrs_part_b):
            return empty
        fulls_a_p = _get_phones(props_a)
        fulls_b_p = _get_phones(props_b)
        fulls_a_e = _get_emails(props_a)
        fulls_b_e = _get_emails(props_b)
        results = [
            _pi.corroborate(phones_pa, emails_pa, fulls_b_p, fulls_b_e),
            _pi.corroborate(phones_pb, emails_pb, fulls_a_p, fulls_a_e),
        ]
        evidence: List[str] = []
        conflicts: List[str] = []
        tiers: List[str] = []
        for res in results:
            tiers.append(res["tier"])
            evidence.extend(res["evidence"])
            conflicts.extend(res["conflicts"])
        # Partial-vs-partial: masks from different sources of the
        # same number corroborate each other on overlapping digits.
        for pa in phones_pa:
            for pb in phones_pb:
                check = _pi.phone_partials_check(pa, pb)
                if check["verdict"] == "consistent":
                    tiers.append(check["strength"])
                    evidence.append(
                        f"phone partials {pa.get('raw')} and {pb.get('raw')} "
                        f"agree on overlapping digits "
                        f"({check['visible_digits']} jointly visible)"
                    )
                elif check["verdict"] == "inconsistent":
                    conflicts.append(
                        f"phone partials {pa.get('raw')} and {pb.get('raw')} "
                        "conflict on overlapping digits"
                    )
        # Address partials (Track I4): a masked address
        # consistent with the other side's full address
        # corroborates like a masked phone; a partial sharing
        # a house number with a full on a different street is
        # a soft conflict. Partial-vs-partial coverage (one
        # mask's visible facts inside another's) corroborates
        # weakly — same residence, lesser form.
        for partials_side, fulls_side in (
            (addrs_part_a, addrs_full_b),
            (addrs_part_b, addrs_full_a),
        ):
            for partial in partials_side:
                checks = [
                    _pi.address_partial_check(partial, full)
                    for full in fulls_side
                ]
                consistent = [c for c in checks if c["verdict"] == "consistent"]
                if consistent:
                    strength = (
                        "strong"
                        if any(c["strength"] == "strong" for c in consistent)
                        else "weak"
                    )
                    tiers.append(strength)
                    evidence.append(
                        f"address partial {partial.get('raw')} consistent "
                        f"with a known full address ({strength})"
                    )
                elif checks and all(
                    c["verdict"] == "inconsistent" for c in checks
                ):
                    house = str(partial.get("house_number") or "")
                    if house and any(
                        str(f.get("house_number") or "") == house
                        for f in fulls_side
                    ):
                        conflicts.append(
                            f"address partial {partial.get('raw')} shares "
                            f"house number {house} with a known address "
                            "on a different street"
                        )
        for pa in addrs_part_a:
            for pb in addrs_part_b:
                if _pi.address_partial_covers(pa, pb) or \
                        _pi.address_partial_covers(pb, pa):
                    tiers.append("weak")
                    evidence.append(
                        f"address partials {pa.get('raw')} and "
                        f"{pb.get('raw')} describe the same residence "
                        "(one mask covers the other)"
                    )
                    break
        if "strong" in tiers:
            tier = "strong"
        elif tiers.count("weak") >= 2:
            tier = "strong"
        elif "weak" in tiers:
            tier = "weak"
        elif conflicts:
            tier = "conflict"
        else:
            tier = "none"
        return {"tier": tier, "evidence": evidence, "conflicts": conflicts}
    except Exception as exc:  # noqa: BLE001 - additive signal, never fatal
        logger.warning("partial corroboration failed: %s", exc)
        return empty


def _repaired_props(props: Dict[str, Any]) -> Dict[str, Any]:
    """Person props with defective name fields repaired (copy).

    Defense in depth: scoring never sees ``last_name="L
    Johnson"`` even when a stored node still carries the
    defect (creation-boundary repair handles new writes; this
    covers pre-existing nodes until backfill runs).
    """
    if _nn is None:
        return props
    try:
        repaired, _repairs = _nn.normalize_person_name_fields(props)
        return repaired
    except Exception:  # noqa: BLE001 - scoring must not crash
        return props


def _structured_identifiers(
    props_a: Dict[str, Any],
    props_b: Dict[str, Any],
    marriage_evidence: Optional[Dict[str, Any]] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """Matching/conflicting identifier lists for a merge proposal.

    Matching: fields where both sides carry the same value.
    Conflicting: fields where both sides carry different values —
    the evidence an investigator weighs against a merge. A
    marriage-license link is recorded as a matching identifier
    (it explains a surname difference; it is not a conflict).
    """
    name_a = normalize_name(props_a.get("full_name") or "") or normalize_name(
        f"{props_a.get('first_name') or ''} {props_a.get('last_name') or ''}"
    )
    name_b = normalize_name(props_b.get("full_name") or "") or normalize_name(
        f"{props_b.get('first_name') or ''} {props_b.get('last_name') or ''}"
    )
    birth_a, birth_b = birth_key(props_a), birth_key(props_b)
    age_a, age_b = _get_age(props_a), _get_age(props_b)
    matching: List[Dict[str, Any]] = []
    conflicting: List[Dict[str, Any]] = []

    if name_a and name_b:
        entry = {"field": "full_name", "a": name_a, "b": name_b}
        (matching if name_a == name_b or _is_nickname_variant(name_a, name_b)
         else conflicting).append(entry)
    if birth_a and birth_b:
        entry = {"field": "birth_date", "a": birth_a, "b": birth_b}
        (matching if _birth_keys_match(birth_a, birth_b) else conflicting).append(entry)
    if age_a is not None and age_b is not None and age_a != age_b:
        conflicting.append({"field": "age", "a": age_a, "b": age_b})
    for field, values_a, values_b in (
        ("phone", set(_get_phones(props_a)), set(_get_phones(props_b))),
        ("email", set(_get_emails(props_a)), set(_get_emails(props_b))),
        ("address", set(_get_addresses(props_a)), set(_get_addresses(props_b))),
    ):
        shared = sorted(values_a & values_b)
        if shared:
            matching.append({"field": field, "shared": shared})
    partial = _partial_corroboration(props_a, props_b)
    if partial["tier"] in ("strong", "weak"):
        matching.append({
            "field": "partial_identifier",
            "tier": partial["tier"],
            "evidence": partial["evidence"],
        })
    if partial["conflicts"]:
        conflicting.append({
            "field": "partial_identifier",
            "conflicts": partial["conflicts"],
        })
    if marriage_evidence:
        matching.append({
            "field": "marriage_license",
            "license": marriage_evidence.get("license_label"),
            "license_id": marriage_evidence.get("license_id"),
            "maiden_surname": marriage_evidence.get("maiden_surname"),
            "married_surname": marriage_evidence.get("married_surname"),
            "corroborators": marriage_evidence.get("corroborators") or [],
            "strength": marriage_evidence.get("strength"),
        })
        # The surname difference the license explains is not a
        # conflicting identifier; drop the full_name conflict it
        # would otherwise produce.
        conflicting = [
            c for c in conflicting if c.get("field") != "full_name"
        ]
    else:
        # Track K5: a maiden/married pair or stored surname-variant
        # linkage explains the surname difference the same way.
        linkage = _surname_linkage(props_a, props_b)
        if linkage:
            matching.append({
                "field": linkage["kind"],
                "detail": linkage["detail"],
            })
            conflicting = [
                c for c in conflicting if c.get("field") != "full_name"
            ]
    return {"matching_identifiers": matching,
            "conflicting_identifiers": conflicting}


# ---------------------------------------------------------------------------
# Surname-variant / maiden-name linkage (Track K5)
# ---------------------------------------------------------------------------
#
# Two records with the same first name and a maiden/married
# surname pair (one side's maiden_name is the other side's
# surname), or a stored name-variant linkage (one side records
# the other's surname as a variant), are one person under two
# surnames. With any corroborator (shared location, phone,
# email, address, birth/age agreement, relative overlap,
# license) the pair is a merge candidate with cited evidence;
# without one it is a review candidate. Execution stays
# review-first either way.


def _host_surname_key(value: Any) -> str:
    """Last alphabetic token of a name, lowercased."""
    tokens = re.findall(r"[a-z]+", str(value or "").lower())
    return tokens[-1] if tokens else ""


def _host_as_list(value: Any) -> List[Any]:
    """Coerce a prop value (list, JSON string, scalar) to a list."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return [value] if value else []
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _host_primary_surname(props: Dict[str, Any]) -> str:
    """Primary surname key of a person props dict."""
    return _host_surname_key(props.get("last_name")) or _host_surname_key(
        props.get("full_name")
    )


def _host_maiden_surname(props: Dict[str, Any]) -> str:
    """Maiden surname key from maiden-name props, or ""."""
    for key in ("maiden_name", "maiden_surname", "birth_surname", "nee"):
        if props.get(key):
            return _host_surname_key(props.get(key))
    return ""


def _host_variant_surnames(props: Dict[str, Any]) -> Dict[str, str]:
    """{surname_key: display} stored alternate-surname evidence."""
    primary = _host_primary_surname(props)
    out: Dict[str, str] = {}

    def _add(value: Any) -> None:
        key = _host_surname_key(value)
        if key and key != primary and key not in out:
            tokens = re.findall(r"[A-Za-z][A-Za-z'\-]*", str(value or ""))
            out[key] = tokens[-1].title() if tokens else key.title()

    def _absorb(raw: Any) -> None:
        for item in _host_as_list(raw):
            if isinstance(item, dict):
                _add(item.get("surname") or item.get("last_name")
                     or item.get("full_name"))
            else:
                _add(item)

    _absorb(props.get("name_variants"))
    _absorb(props.get("alternate_surnames"))
    anchors = props.get("seed_anchors")
    if isinstance(anchors, str):
        try:
            anchors = json.loads(anchors)
        except ValueError:
            anchors = None
    if isinstance(anchors, dict):
        _absorb(anchors.get("name_variants"))
        _absorb(anchors.get("alternate_surnames"))
    for key in ("married_name", "married_surname", "current_surname"):
        if props.get(key):
            _add(props.get(key))
    return out


def _surname_linkage(
    props_a: Dict[str, Any], props_b: Dict[str, Any]
) -> Optional[Dict[str, str]]:
    """Maiden/married or variant surname linkage between two people.

    Returns ``{kind, detail}`` when first names agree
    (nickname-aware), middles are compatible, surnames differ,
    and stored evidence ties the surnames together — one side's
    maiden surname is the other's surname, or one side records
    the other's surname as a name variant. None otherwise.
    """
    name_a = normalize_name(props_a.get("full_name") or "") or normalize_name(
        f"{props_a.get('first_name') or ''} {props_a.get('last_name') or ''}"
    )
    name_b = normalize_name(props_b.get("full_name") or "") or normalize_name(
        f"{props_b.get('first_name') or ''} {props_b.get('last_name') or ''}"
    )
    fa, ma, la = _name_parts(name_a)
    fb, mb, lb = _name_parts(name_b)
    if not fa or not fb or not la or not lb or la == lb:
        return None
    if NICKNAMES.get(fa, fa) != NICKNAMES.get(fb, fb):
        return None
    if not _middles_compatible(ma, mb):
        return None
    maiden_a = _host_maiden_surname(props_a)
    maiden_b = _host_maiden_surname(props_b)
    if maiden_a == lb or maiden_b == la:
        maiden = maiden_a or maiden_b
        return {
            "kind": "maiden_name",
            "detail": (
                f"maiden/married surname pair links '{name_a}' and "
                f"'{name_b}' (maiden surname {maiden})"
            ),
        }
    variants_a = _host_variant_surnames(props_a)
    variants_b = _host_variant_surnames(props_b)
    if lb in variants_a or la in variants_b:
        return {
            "kind": "name_variant",
            "detail": (
                f"stored surname variant links '{name_a}' and "
                f"'{name_b}'"
            ),
        }
    return None


def _relative_names(props: Dict[str, Any]) -> set:
    """Normalized relative names recorded on a person props dict."""
    names = set()
    for key in ("relatives", "relative_names", "family", "family_members",
                "known_relatives", "spouse", "parents", "children",
                "siblings"):
        for item in _host_as_list(props.get(key)):
            if isinstance(item, dict):
                text = str(item.get("name") or item.get("full_name") or "")
            else:
                text = str(item or "")
            normalized = normalize_name(text)
            if normalized:
                names.add(normalized)
    return names


# ---------------------------------------------------------------------------
# Marriage-license identity linking
# ---------------------------------------------------------------------------
#
# A marriage license naming applicant X (maiden surname Sx) and
# applicant Y (surname Sy) is documentary evidence that the
# person "First Sx" and the person "First Sy" are one person
# before/after marriage. Without this link, surname-based name
# agreement fails, the pair scores distinct, and no merge
# candidate ever exists (Denise Dunkley / Denise Conder,
# 2026-12-07).
#
# Rule (documented, test-pinned): maiden<->married surname
# variants count as name agreement when the first names agree
# (nickname-aware) AND at least one corroborator aligns:
# birth/age consistency, a shared associate (common person
# neighbor, including the license spouse), address overlap
# (shared address or common Location), a shared phone/email
# or strong masked-identifier corroboration, explicit
# middle-initial agreement, or the license itself combined
# with first-name rarity in the sketch (no third person shares
# the formal first name, so a namesake explanation is weak).
# License + first-name agreement with no corroborator is a
# review candidate, never distinct and never settled-distinct.
# A birth conflict downgrades even a corroborated link to
# review (the license could belong to a namesake).

def _formal_first_of(name: str) -> str:
    """Formal first-name token of a normalized name ('' if none)."""
    tokens = (name or "").split()
    return tokens[0] if tokens else ""


def _person_name_forms(props: Dict[str, Any]) -> List[Tuple[str, str]]:
    """(formal_first, surname) pairs for every name a person carries.

    Covers full/legal/preferred names, aliases, and the
    structured first+last fields (repaired). Surname is the
    last token of the normalized form; single-token names are
    dropped (a surname alone never identifies a person).
    """
    props = _repaired_props(props)
    raw: List[str] = []
    for key in ("full_name", "legal_name", "preferred_name"):
        if props.get(key):
            raw.append(str(props[key]))
    structured = (
        f"{props.get('first_name') or ''} "
        f"{props.get('middle_name') or ''} "
        f"{props.get('last_name') or ''}"
    ).strip()
    if structured:
        raw.append(structured)
    aliases = props.get("aliases") or []
    if isinstance(aliases, str):
        aliases = _merge_list_values(aliases, None)
    if isinstance(aliases, (list, tuple)):
        raw.extend(str(a) for a in aliases)
    forms: List[Tuple[str, str]] = []
    for value in raw:
        normalized = normalize_name(value)
        tokens = normalized.split()
        if len(tokens) >= 2:
            pair = (tokens[0], tokens[-1])
            if pair not in forms:
                forms.append(pair)
    return forms


def _applicant_form(applicant: Any) -> Optional[Tuple[str, str, str]]:
    """(formal_first, surname, display) for a license applicant."""
    text = str(applicant or "").strip()
    if not text:
        return None
    normalized = normalize_name(text)
    tokens = normalized.split()
    if len(tokens) < 2:
        return None
    display = text
    if _nn is not None:
        parsed = _nn.parse_person_name(full_name=text)
        display = parsed["full_name"] or text
    return tokens[0], tokens[-1], display


def extract_marriage_links(
    nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Marriage links from License nodes and MARRIED_TO edges.

    Args:
        nodes: Node property dicts from ``_node_props`` (each
            with ``element_id``, ``node_uuid``, ``node_type``).
        edges: Raw graph edge dicts (source/target/label).

    Returns:
        Links with ``license_id`` (node uuid or element id),
        ``license_label``, ``applicant_a``/``applicant_b``
        display names, ``form_a``/``form_b`` (formal_first,
        surname), ``date``, and ``holder_ids`` (element ids
        linked to the license, when edges say so).
    """
    by_id = {str(n.get("element_id") or ""): n for n in nodes}
    links: List[Dict[str, Any]] = []
    seen: set = set()
    for node in nodes:
        ntype = str(node.get("node_type") or "").lower()
        is_license = (
            "license" in ntype
            or str(node.get("license_type") or "").lower() == "marriage"
            or bool(node.get("applicant_1") or node.get("applicant_2"))
        )
        if not is_license:
            continue
        form_a = _applicant_form(node.get("applicant_1"))
        form_b = _applicant_form(node.get("applicant_2"))
        if not form_a or not form_b or form_a[1] == form_b[1]:
            continue
        license_id = str(node.get("node_uuid") or node.get("element_id") or "")
        key = (license_id, form_a, form_b)
        if key in seen:
            continue
        seen.add(key)
        holders = [
            str(e.get("source"))
            for e in edges
            if str(e.get("target")) == str(node.get("element_id"))
            and str(e.get("label") or e.get("type") or "").upper()
            in ("HOLDS_LICENSE", "MARRIED_TO")
        ]
        links.append({
            "license_id": license_id,
            "license_label": (
                f"Marriage license {node.get('license_number') or license_id}"
                f" ({form_a[2]} + {form_b[2]})"
            ),
            "applicant_a": form_a[2],
            "applicant_b": form_b[2],
            "form_a": form_a[:2],
            "form_b": form_b[:2],
            "date": str(
                node.get("issued_date") or node.get("marriage_date") or ""
            ),
            "holder_ids": holders,
        })
    # MARRIED_TO edges without a License node still link the two
    # spouses' surnames.
    for edge in edges:
        if str(edge.get("label") or edge.get("type") or "").upper() != "MARRIED_TO":
            continue
        src = by_id.get(str(edge.get("source")))
        tgt = by_id.get(str(edge.get("target")))
        if not src or not tgt:
            continue
        forms_src = _person_name_forms(src)
        forms_tgt = _person_name_forms(tgt)
        if not forms_src or not forms_tgt:
            continue
        form_a = (*forms_src[0], str(src.get("node_label") or forms_src[0][0]))
        form_b = (*forms_tgt[0], str(tgt.get("node_label") or forms_tgt[0][0]))
        if form_a[1] == form_b[1]:
            continue
        key = ("married_to", str(edge.get("source")), str(edge.get("target")))
        if key in seen:
            continue
        seen.add(key)
        links.append({
            "license_id": "",
            "license_label": (
                f"MARRIED_TO relationship ({form_a[2]} + {form_b[2]})"
            ),
            "applicant_a": form_a[2],
            "applicant_b": form_b[2],
            "form_a": form_a[:2],
            "form_b": form_b[:2],
            "date": "",
            "holder_ids": [str(edge.get("source")), str(edge.get("target"))],
        })
    return links


def build_graph_context(
    nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """Neighbor + first-name-frequency context for pair scoring.

    Returns ``neighbors`` (element id -> {neighbor ids}),
    ``person_ids``, ``location_ids``, and
    ``first_name_counts`` (formal first name -> person count)
    for shared-associate, address-overlap, and rarity checks.
    """
    neighbors: Dict[str, set] = {}
    person_ids: set = set()
    location_ids: set = set()
    first_name_counts: Dict[str, int] = {}
    for node in nodes:
        nid = str(node.get("element_id") or "")
        if not nid:
            continue
        neighbors.setdefault(nid, set())
        if _is_individual_type(node):
            person_ids.add(nid)
            forms = _person_name_forms(node)
            if forms:
                first = forms[0][0]
                first_name_counts[first] = first_name_counts.get(first, 0) + 1
        if "location" in str(node.get("node_type") or "").lower():
            location_ids.add(nid)
    for edge in edges:
        src, tgt = str(edge.get("source") or ""), str(edge.get("target") or "")
        if src in neighbors and tgt in neighbors and src != tgt:
            neighbors[src].add(tgt)
            neighbors[tgt].add(src)
    return {
        "neighbors": neighbors,
        "person_ids": person_ids,
        "location_ids": location_ids,
        "first_name_counts": first_name_counts,
    }


def marriage_evidence_for_pair(
    props_a: Dict[str, Any],
    props_b: Dict[str, Any],
    links: List[Dict[str, Any]],
    context: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Marriage-license evidence linking this pair, or None.

    A pair is linked when one side matches applicant X
    (first-name agreement + X's surname) and the other side
    matches X's first name with the spouse Y's surname.
    Corroborators and strength follow the documented rule at
    the top of this section.
    """
    if not links:
        return None
    forms_a = _person_name_forms(props_a)
    forms_b = _person_name_forms(props_b)
    if not forms_a or not forms_b:
        return None
    for link in links:
        for maiden_form, spouse_form in (
            (link["form_a"], link["form_b"]),
            (link["form_b"], link["form_a"]),
        ):
            maiden_first, maiden_surname = maiden_form
            spouse_surname = spouse_form[1]

            def _matches(forms: List[Tuple[str, str]], surname: str) -> bool:
                return any(
                    first == maiden_first and last == surname
                    for first, last in forms
                )

            linked = (
                _matches(forms_a, maiden_surname)
                and _matches(forms_b, spouse_surname)
            ) or (
                _matches(forms_b, maiden_surname)
                and _matches(forms_a, spouse_surname)
            )
            if not linked:
                continue
            corroborators: List[str] = []
            birth_a, birth_b = birth_key(props_a), birth_key(props_b)
            if _birth_keys_match(birth_a, birth_b):
                corroborators.append(
                    f"same birth month/year ({birth_a})"
                )
            age_ok, age_evidence = _age_birth_consistent(props_a, props_b)
            if age_ok:
                corroborators.append(age_evidence)
            age_a, age_b = _get_age(props_a), _get_age(props_b)
            if (
                age_a is not None and age_b is not None
                and abs(age_a - age_b) <= 1
                and not _birth_keys_match(birth_a, birth_b)
            ):
                corroborators.append(f"ages agree ({age_a} vs {age_b})")
            if set(_get_phones(props_a)) & set(_get_phones(props_b)):
                corroborators.append("shared phone number")
            if set(_get_emails(props_a)) & set(_get_emails(props_b)):
                corroborators.append("shared email address")
            if set(_get_addresses(props_a)) & set(_get_addresses(props_b)):
                corroborators.append("shared address")
            partial = _partial_corroboration(props_a, props_b)
            if partial["tier"] == "strong":
                corroborators.append(
                    "masked-identifier corroboration: "
                    + "; ".join(partial["evidence"])
                )
            # Explicit middle-initial agreement (both sides state
            # a compatible middle; absence proves nothing).
            middles_a = [
                m for _f, m, _l in (
                    _name_parts(normalize_name(str(props_a.get(k) or "")))
                    for k in ("full_name", "legal_name")
                ) if m
            ]
            middles_b = [
                m for _f, m, _l in (
                    _name_parts(normalize_name(str(props_b.get(k) or "")))
                    for k in ("full_name", "legal_name")
                ) if m
            ]
            if middles_a and middles_b and _middles_compatible(
                middles_a[0], middles_b[0]
            ):
                corroborators.append(
                    f"middle initial agrees ({middles_a[0]} / {middles_b[0]})"
                )
            if context:
                neighbors = context.get("neighbors") or {}
                a_id = str(props_a.get("element_id") or "")
                b_id = str(props_b.get("element_id") or "")
                common = (
                    neighbors.get(a_id, set()) & neighbors.get(b_id, set())
                )
                person_common = common & (context.get("person_ids") or set())
                if person_common:
                    corroborators.append(
                        "shared associate (common person neighbor, "
                        "e.g. the license spouse)"
                    )
                if common & (context.get("location_ids") or set()):
                    corroborators.append(
                        "address overlap (common Location)"
                    )
                counts = context.get("first_name_counts") or {}
                if counts.get(maiden_first, 0) <= 2:
                    corroborators.append(
                        f"license + first-name rarity: no third person "
                        f"named {maiden_first} in this sketch"
                    )
            return {
                "license_id": link.get("license_id") or "",
                "license_label": link.get("license_label") or "",
                "applicant_a": link.get("applicant_a") or "",
                "applicant_b": link.get("applicant_b") or "",
                "date": link.get("date") or "",
                "maiden_surname": maiden_surname,
                "married_surname": spouse_surname,
                "corroborators": corroborators,
                "strength": "strong" if corroborators else "review",
            }
    return None


def score_pair(
    props_a: Dict[str, Any],
    props_b: Dict[str, Any],
    marriage_evidence: Optional[Dict[str, Any]] = None,
    graph_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Score a pair and attach structured identifier evidence.

    Wraps _score_pair_verdict: the result carries the verdict,
    confidence, reasons, matched_fields, plus matching_identifiers
    and conflicting_identifiers for the investigator review record.
    ``marriage_evidence`` (from ``marriage_evidence_for_pair``)
    makes maiden<->married surname variants count as name
    agreement under the documented corroborator rule.
    """
    props_a = _repaired_props(props_a)
    props_b = _repaired_props(props_b)
    result = _score_pair_verdict(
        props_a, props_b, marriage_evidence, graph_context
    )
    result.update(
        _structured_identifiers(props_a, props_b, marriage_evidence)
    )
    if marriage_evidence:
        result["marriage_evidence"] = marriage_evidence
    return result


def _score_pair_verdict(
    props_a: Dict[str, Any],
    props_b: Dict[str, Any],
    marriage_evidence: Optional[Dict[str, Any]] = None,
    graph_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Score whether two Individual property dicts are the same person.

    Verdicts:
      - "merge": deterministic strong-match candidate (execution is still
        gated by OSINT_ENTITY_AUTO_MERGE).
      - "review": ambiguous candidate — send to the local LLM for a
        recommendation, never an automatic identity decision by default.
      - "distinct": weak/no evidence — do not merge.

    STRONG (candidate for merge review; gated from automatic merge):
      - same normalized full name + same birth month/year
      - same normalized name + same phone
      - same normalized name + same email
      - nickname-variant name + same birth month/year + shared phone/email
      - name agreement + strong masked-identifier corroboration
        (a partial consistent with a known full value, or two masks
        agreeing on overlapping digits) at reduced confidence
    Shared phone/email + same birth month/year WITHOUT name agreement is
    MEDIUM (review), never STRONG: households share identifiers.
    MEDIUM (LLM recommendation / investigator review) rules:
      - same last name + same first initial + same city
      - same normalized name + same age (no DOB on either)
      - same normalized name + same address (no DOB on either)
      - nickname-variant name + same birth month/year
    Everything else is distinct.

    Args:
        props_a: First Individual's properties.
        props_b: Second Individual's properties.

    Returns:
        {"verdict": "merge"|"review"|"distinct", "confidence": 0-1,
         "reasons": [...], "matched_fields": [...]}.
    """
    name_a = normalize_name(props_a.get("full_name") or "")
    name_b = normalize_name(props_b.get("full_name") or "")
    # Fall back to first+last if full_name is missing.
    if not name_a:
        name_a = normalize_name(
            f"{props_a.get('first_name') or ''} {props_a.get('last_name') or ''}"
        )
    if not name_b:
        name_b = normalize_name(
            f"{props_b.get('first_name') or ''} {props_b.get('last_name') or ''}"
        )
    birth_a = birth_key(props_a)
    birth_b = birth_key(props_b)
    phones_a = set(_get_phones(props_a))
    phones_b = set(_get_phones(props_b))
    emails_a = set(_get_emails(props_a))
    emails_b = set(_get_emails(props_b))
    addrs_a = set(_get_addresses(props_a))
    addrs_b = set(_get_addresses(props_b))
    city_a = _get_city(props_a)
    city_b = _get_city(props_b)
    age_a = _get_age(props_a)
    age_b = _get_age(props_b)

    same_name = bool(name_a and name_a == name_b)
    nickname_variant = bool(
        name_a and name_b and _is_nickname_variant(name_a, name_b)
    )
    same_birth = _birth_keys_match(birth_a, birth_b)
    shared_phones = phones_a & phones_b
    shared_emails = emails_a & emails_b
    shared_addrs = addrs_a & addrs_b
    if not shared_addrs and _pi is not None:
        # Track I4: normalized address equality — "1501 5th
        # Ave" and "1501 5TH AVENUE" are the same address even
        # though the raw strings differ.
        try:
            fulls_a, _pa = _get_address_components(props_a)
            fulls_b, _pb = _get_address_components(props_b)
            for comp_a in fulls_a:
                if any(_pi.addresses_equivalent(comp_a, comp_b) for comp_b in fulls_b):
                    shared_addrs = {_pi.format_address(comp_a).lower()}
                    break
        except Exception as exc:  # noqa: BLE001 - additive signal
            logger.warning("address equivalence failed: %s", exc)
    same_city = bool(city_a and city_a == city_b)
    same_age = age_a is not None and age_a == age_b

    fa, ma, la = _name_parts(name_a)
    fb, mb, lb = _name_parts(name_b)
    same_last = bool(la and la == lb)
    same_first_initial = bool(fa and fb and fa[0] == fb[0])
    # First+last agreement ignoring middle names/initials:
    # "Mathew Conder" vs "Mathew Logan Conder" agree on identity name.
    name_agree = bool(fa and fb and fa == fb and same_last)
    # "Roberta L Labaume" vs "Roberta Lee Labaume": the middle
    # initial expands to the middle name, so the full names
    # agree too. Conflicting middle initials (James A vs
    # James B) stay name_agree-only.
    if name_agree and _middles_compatible(ma, mb):
        same_name = True
    age_birth_ok, age_birth_evidence = _age_birth_consistent(
        props_a, props_b
    )

    # Legal/preferred names: a court-sourced legal name matching
    # any of the other side's names (display, legal, preferred,
    # alias) is strong name agreement — "Kenny Ingram" and a
    # court record for "Kenneth Robert Ingram" are the same
    # identity name even when display names differ.
    def _name_set(props: Dict[str, Any], primary: str) -> List[str]:
        names = [primary] if primary else []
        for key in ("legal_name", "preferred_name"):
            value = normalize_name(props.get(key) or "")
            if value and value not in names:
                names.append(value)
        aliases = props.get("aliases") or []
        if isinstance(aliases, (list, tuple)):
            for alias in aliases:
                value = normalize_name(str(alias or ""))
                if value and value not in names:
                    names.append(value)
        return names

    def _names_agree(x: str, y: str) -> bool:
        if not x or not y:
            return False
        if x == y or _is_nickname_variant(x, y):
            return True
        fx, _mx, lx = _name_parts(x)
        fy, _my, ly = _name_parts(y)
        return bool(fx and fy and fx == fy and lx and lx == ly)

    names_a = _name_set(props_a, name_a)
    names_b = _name_set(props_b, name_b)
    legal_a = normalize_name(props_a.get("legal_name") or "")
    legal_b = normalize_name(props_b.get("legal_name") or "")
    legal_match = bool(
        (legal_a and any(_names_agree(legal_a, n) for n in names_b))
        or (legal_b and any(_names_agree(legal_b, n) for n in names_a))
    )
    if legal_match:
        same_name = True
        name_agree = True

    # Masked-identifier corroboration (That's Them / AnyWho partials
    # checked against known fulls and against each other). Computed
    # before the birth gate so a birth conflict can weigh it.
    partial = _partial_corroboration(props_a, props_b)
    partial_tier = partial["tier"]

    reasons: List[str] = []
    matched: List[str] = []

    # --- BIRTH CONFLICT GATE: two different birth month/years can
    # never auto-merge, no matter how strong the name/identifier
    # agreement (same-name relatives sharing a household phone are
    # the classic false positive). Strong agreement plus a birth
    # conflict goes to review — a one-month source typo is possible,
    # and the investigator decides. Without strong agreement it is
    # distinct outright. ---
    if _birth_keys_conflict(birth_a, birth_b):
        surname_linkage = _surname_linkage(props_a, props_b)
        if surname_linkage:
            # A maiden/married or variant linkage plus a birth
            # conflict is ambiguous (source typo vs namesake):
            # review with the linkage cited, never distinct.
            reasons.append(
                f"{surname_linkage['detail']} but birth month/year "
                f"conflicts ({birth_a} vs {birth_b}) — investigator "
                "must weigh the surname linkage against birth data"
            )
            matched += ["full_name", surname_linkage["kind"]]
            return {"verdict": "review", "confidence": 0.6, "reasons": reasons,
                    "matched_fields": sorted(set(matched))}
        if marriage_evidence:
            # A license link plus a birth conflict is genuinely
            # ambiguous (source typo vs namesake's license):
            # review with the license cited, never distinct.
            reasons.append(
                f"marriage license links {name_a} / {name_b} "
                f"({marriage_evidence.get('license_label')}) but birth "
                f"month/year conflicts ({birth_a} vs {birth_b}) — "
                "investigator must weigh license against birth data"
            )
            matched += ["full_name", "marriage_license"]
            return {"verdict": "review", "confidence": 0.6, "reasons": reasons,
                    "matched_fields": sorted(set(matched))}
        if (same_name or name_agree) and (
            shared_phones or shared_emails
            or partial_tier in ("strong", "weak")
        ):
            reasons.append(
                f"name and identifier agree ({name_a}) but birth "
                f"month/year conflicts ({birth_a} vs {birth_b}) — "
                "possible same-name relative or source typo; review"
            )
            matched += ["full_name"]
            if shared_phones:
                matched += ["phone"]
            elif shared_emails:
                matched += ["email"]
            else:
                matched += ["partial_identifier"]
            return {"verdict": "review", "confidence": 0.55, "reasons": reasons,
                    "matched_fields": sorted(set(matched))}
        reasons.append(
            f"different birth month/year ({birth_a} vs {birth_b}) — "
            "different people despite name/city similarity"
        )
        matched += ["birth_date"]
        return {"verdict": "distinct", "confidence": 0.9, "reasons": reasons,
                "matched_fields": sorted(set(matched))}

    # --- STRONG: auto-merge ---
    if same_name and same_birth:
        reasons.append(f"same name ({name_a}) and same birth month/year ({birth_a})")
        matched += ["full_name", "birth_date"]
        return {"verdict": "merge", "confidence": 0.95, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if same_name and shared_phones:
        reasons.append(f"same name ({name_a}) and shared phone {sorted(shared_phones)[0]}")
        matched += ["full_name", "phone"]
        return {"verdict": "merge", "confidence": 0.95, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if same_name and shared_emails:
        reasons.append(f"same name ({name_a}) and shared email {sorted(shared_emails)[0]}")
        matched += ["full_name", "email"]
        return {"verdict": "merge", "confidence": 0.95, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if name_agree and not same_name and same_birth:
        reasons.append(
            f"same first+last name ({name_a} vs {name_b}) and same birth "
            f"month/year ({birth_a})"
        )
        matched += ["full_name", "birth_date"]
        return {"verdict": "merge", "confidence": 0.93, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if name_agree and not same_name and (shared_phones or shared_emails):
        reasons.append(
            f"same first+last name ({name_a} vs {name_b}) and a shared identifier"
        )
        matched += ["full_name"]
        matched += ["phone"] if shared_phones else ["email"]
        return {"verdict": "merge", "confidence": 0.93, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if nickname_variant and same_birth and (shared_phones or shared_emails):
        reasons.append(
            f"nickname variant ({name_a} vs {name_b}), same birth month/year "
            f"({birth_a}) and a shared identifier"
        )
        matched += ["full_name", "birth_date"]
        matched += ["phone"] if shared_phones else ["email"]
        return {"verdict": "merge", "confidence": 0.9, "reasons": reasons,
                "matched_fields": sorted(set(matched))}

    # --- STRONG via masked identifiers: a partial that is consistent
    # with a known full value (or two masks agreeing on overlapping
    # digits) corroborates identity below exact-identifier strength.
    # Confidence stays under the exact rules (0.93-0.95) because a
    # mask leaves room for coincidence a full value does not. ---
    if (same_name or name_agree) and partial_tier == "strong":
        reasons.append(
            f"name agrees ({name_a}) and masked identifiers corroborate: "
            + "; ".join(partial["evidence"])
        )
        matched += ["full_name", "partial_identifier"]
        return {"verdict": "merge",
                "confidence": 0.88 if same_name else 0.86,
                "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if nickname_variant and same_birth and partial_tier == "strong":
        reasons.append(
            f"nickname variant ({name_a} vs {name_b}), same birth month/year "
            f"({birth_a}) and masked-identifier corroboration: "
            + "; ".join(partial["evidence"])
        )
        matched += ["full_name", "birth_date", "partial_identifier"]
        return {"verdict": "merge", "confidence": 0.85, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if (same_name or name_agree) and age_birth_ok:
        # One record carries an age, the duplicate a birth
        # month/year, and they agree: corroboration at the same
        # strength as a shared birth year.
        reasons.append(
            f"name agrees ({name_a} vs {name_b}) and "
            f"{age_birth_evidence}"
        )
        matched += ["full_name", "birth_date", "age"]
        return {"verdict": "merge",
                "confidence": 0.9,
                "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if (same_name or name_agree) and partial_tier == "weak":
        reasons.append(
            f"name agrees ({name_a}) and a masked identifier is consistent "
            f"with a known value: " + "; ".join(partial["evidence"])
        )
        matched += ["full_name", "partial_identifier"]
        return {"verdict": "review", "confidence": 0.72, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if nickname_variant and partial_tier == "strong":
        reasons.append(
            f"nickname variant ({name_a} vs {name_b}) and masked-identifier "
            f"corroboration: " + "; ".join(partial["evidence"])
        )
        matched += ["full_name", "partial_identifier"]
        return {"verdict": "review", "confidence": 0.75, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if same_birth and partial_tier == "strong":
        # No name agreement: a consistent mask + birth agreement is
        # review evidence only (households share lines and domains).
        reasons.append(
            f"masked identifiers corroborate and birth month/year agrees "
            f"({birth_a}) but names differ ({name_a} vs {name_b}): "
            + "; ".join(partial["evidence"])
        )
        matched += ["birth_date", "partial_identifier"]
        return {"verdict": "review", "confidence": 0.75, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if (same_name or name_agree) and partial_tier == "conflict":
        reasons.append(
            f"name agrees ({name_a}) but masked identifiers conflict: "
            + "; ".join(partial["conflicts"])
        )
        matched += ["full_name"]
        return {"verdict": "review", "confidence": 0.55, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    # --- Marriage-license name agreement: maiden<->married
    # surname variants are the same identity name when the
    # license links them. Corroborated links are STRONG
    # candidates (execution still review-first); an
    # uncorroborated link is a review candidate. Confidence
    # sits below exact-identifier rules (0.93-0.95) because
    # the married surname is inferred from the spouse. ---
    if marriage_evidence:
        license_label = marriage_evidence.get("license_label") or "marriage license"
        corroborators = marriage_evidence.get("corroborators") or []
        if marriage_evidence.get("strength") == "strong":
            reasons.append(
                f"marriage license ({license_label}) links maiden name "
                f"{name_a} to married name {name_b}; corroborated by: "
                + "; ".join(corroborators)
            )
            matched += ["full_name", "marriage_license"]
            return {"verdict": "merge", "confidence": 0.92, "reasons": reasons,
                    "matched_fields": sorted(set(matched))}
        reasons.append(
            f"marriage license ({license_label}) links maiden name "
            f"{name_a} to married name {name_b}, but no independent "
            "corroborator (birth/age, shared associate, address, "
            "identifier) aligns yet"
        )
        matched += ["full_name", "marriage_license"]
        return {"verdict": "review", "confidence": 0.7, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    # --- Track K5: maiden/married surname pair or stored variant
    # linkage. Same first name + surname linkage + any
    # corroborator (shared location/phone/email/address,
    # birth/age agreement, relative overlap) is a merge
    # candidate with cited evidence; linkage alone is a review
    # candidate. Execution stays review-first. ---
    surname_linkage = _surname_linkage(props_a, props_b)
    if surname_linkage:
        corroborators: List[str] = []
        corr_fields: List[str] = []
        if shared_phones:
            corroborators.append(f"shared phone {sorted(shared_phones)[0]}")
            corr_fields.append("phone")
        if shared_emails:
            corroborators.append(f"shared email {sorted(shared_emails)[0]}")
            corr_fields.append("email")
        if shared_addrs:
            corroborators.append("shared address")
            corr_fields.append("address")
        if same_city:
            corroborators.append(f"same city ({city_a})")
            corr_fields.append("city")
        if same_birth:
            corroborators.append(f"same birth month/year ({birth_a})")
            corr_fields.append("birth_date")
        if age_birth_ok:
            corroborators.append(age_birth_evidence)
            corr_fields.append("age")
        if partial_tier in ("strong", "weak"):
            corroborators.append(
                "masked-identifier corroboration: "
                + "; ".join(partial["evidence"])
            )
            corr_fields.append("partial_identifier")
        shared_relatives = _relative_names(props_a) & _relative_names(props_b)
        if shared_relatives:
            corroborators.append(
                "shared relatives: " + ", ".join(sorted(shared_relatives))
            )
            corr_fields.append("relatives")
        if graph_context:
            neighbors = graph_context.get("neighbors") or {}
            id_a = str(props_a.get("element_id") or "")
            id_b = str(props_b.get("element_id") or "")
            common = (
                (neighbors.get(id_a) or set())
                & (neighbors.get(id_b) or set())
            ) - {id_a, id_b}
            person_common = common & (graph_context.get("person_ids") or set())
            location_common = common & (graph_context.get("location_ids") or set())
            if person_common:
                corroborators.append(
                    f"relative overlap ({len(person_common)} shared "
                    "person neighbor(s) in graph)"
                )
                corr_fields.append("relatives")
            if location_common:
                corroborators.append(
                    f"shared location ({len(location_common)} common "
                    "Location node(s) in graph)"
                )
                corr_fields.append("address")
        matched += ["full_name", surname_linkage["kind"]] + corr_fields
        if corroborators:
            reasons.append(
                f"{surname_linkage['detail']}; corroborated by: "
                + "; ".join(corroborators)
            )
            return {"verdict": "merge", "confidence": 0.88, "reasons": reasons,
                    "matched_fields": sorted(set(matched))}
        reasons.append(
            f"{surname_linkage['detail']}, but no independent "
            "corroborator (shared location, phone, email, address, "
            "birth/age, relative overlap) aligns yet"
        )
        return {"verdict": "review", "confidence": 0.7, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if shared_phones and same_birth:
        # No name agreement: household members share phones, and a shared
        # phone + birth month/year is not identity proof. Review only.
        reasons.append(
            f"shared phone {sorted(shared_phones)[0]} and same birth "
            f"month/year ({birth_a}) but names differ ({name_a} vs {name_b})"
        )
        matched += ["phone", "birth_date"]
        return {"verdict": "review", "confidence": 0.8, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if shared_emails and same_birth:
        reasons.append(
            f"shared email {sorted(shared_emails)[0]} and same birth "
            f"month/year ({birth_a}) but names differ ({name_a} vs {name_b})"
        )
        matched += ["email", "birth_date"]
        return {"verdict": "review", "confidence": 0.8, "reasons": reasons,
                "matched_fields": sorted(set(matched))}

    # (The birth-conflict HARD DISTINCT gate runs before STRONG above;
    # reaching MEDIUM means births agree or one side has none.)

    # --- MEDIUM: LLM review ---
    if nickname_variant and same_birth:
        reasons.append(
            f"nickname variant ({name_a} vs {name_b}) and same birth month/year ({birth_a})"
        )
        matched += ["full_name", "birth_date"]
        return {"verdict": "review", "confidence": 0.75, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if same_name and same_age and not birth_a and not birth_b:
        reasons.append(f"same name ({name_a}) and same age ({age_a}), no birth date on either")
        matched += ["full_name", "age"]
        return {"verdict": "review", "confidence": 0.65, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if same_name and shared_addrs and not birth_a and not birth_b:
        reasons.append(f"same name ({name_a}) and shared address, no birth date on either")
        matched += ["full_name", "address"]
        return {"verdict": "review", "confidence": 0.65, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if name_agree and not same_name:
        # Same first+last but no corroborating identifier and no
        # conflicting birth data: a seed-vs-found duplicate candidate
        # the investigator (or LLM) should confirm, never auto-merge.
        reasons.append(
            f"same first+last name ({name_a} vs {name_b}) but no shared "
            "identifier (DOB, phone, email, address)"
        )
        matched += ["full_name"]
        return {"verdict": "review", "confidence": 0.6, "reasons": reasons,
                "matched_fields": sorted(set(matched))}
    if same_last and same_first_initial and same_city:
        reasons.append(
            f"same last name ({la}), same first initial ({fa[0]}), same city ({city_a})"
        )
        matched += ["last_name", "city"]
        return {"verdict": "review", "confidence": 0.6, "reasons": reasons,
                "matched_fields": sorted(set(matched))}

    # --- WEAK: distinct ---
    if same_name:
        reasons.append(f"same name ({name_a}) but no shared identifier (DOB, phone, email, address)")
    elif nickname_variant:
        reasons.append(f"nickname variant ({name_a} vs {name_b}) but no shared identifier")
    elif same_last:
        reasons.append(f"same last name ({la}) only — not enough to match")
    else:
        reasons.append("no name match and no shared identifier")
    if _birth_keys_conflict(birth_a, birth_b):
        reasons.append(f"different birth month/year ({birth_a} vs {birth_b})")
    if age_a is not None and age_b is not None and age_a != age_b:
        reasons.append(f"different age ({age_a} vs {age_b})")
    return {"verdict": "distinct", "confidence": 0.85, "reasons": reasons,
            "matched_fields": sorted(set(matched))}


# ---------------------------------------------------------------------------
# Merge (Part A)
# ---------------------------------------------------------------------------

def _parse_collected_at(value: Any) -> float:
    """Parse a collected_at timestamp to epoch seconds (0 if unparseable)."""
    if not value:
        return 0.0
    try:
        text = str(value).replace("Z", "+00:00")
        return datetime.fromisoformat(text).timestamp()
    except (ValueError, TypeError):
        return 0.0


def _merge_list_values(a: Any, b: Any) -> List[Any]:
    """Union two values into a deduped list (preserving order).

    Graph list props sometimes arrive as JSON-encoded strings
    (``'["x"]'``); those parse to lists before unioning so an
    alias list never unions as one opaque string item.
    """
    out: List[Any] = []
    for val in (a, b):
        if isinstance(val, str) and val.strip().startswith("["):
            try:
                parsed = json.loads(val)
                if isinstance(parsed, list):
                    val = parsed
            except (ValueError, TypeError):
                pass
        if isinstance(val, (list, tuple)):
            for item in val:
                if item not in out:
                    out.append(item)
        elif val not in (None, "", []):
            if val not in out:
                out.append(val)
    return out


_SOURCE_URL_KEYS = (
    "source_url", "source_urls", "source_url_by_enricher",
    "source_url_suspect", "source_url_suspect_url",
    "source_url_suspect_reason", "source_url_suspect_at",
)


def _coerce_url_list(value: Any) -> List[str]:
    """URL list from a stored source_urls value (list/JSON/dict/str)."""
    out: List[str] = []

    def _add(raw: Any) -> None:
        text = str(raw or "").strip()
        if text.startswith(("http://", "https://")) and text not in out:
            out.append(text.split("#", 1)[0])

    if isinstance(value, dict):
        for raw in value.values():
            _add(raw)
    elif isinstance(value, (list, tuple)):
        for raw in value:
            _add(raw)
    elif isinstance(value, str) and value.strip().startswith(("[", "{")):
        try:
            _coerce = json.loads(value)
        except ValueError:
            _coerce = None
        if _coerce is not None:
            return _coerce_url_list(_coerce)
        _add(value)
    elif value:
        _add(value)
    return out


def _coerce_url_map(value: Any) -> Dict[str, str]:
    """Enricher->URL map from a stored by-enricher value."""
    data = value
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            data = json.loads(value)
        except ValueError:
            return {}
    out: Dict[str, str] = {}
    if isinstance(data, dict):
        for key, raw in data.items():
            text = str(raw or "").strip()
            if key and text.startswith(("http://", "https://")):
                out[str(key)] = text.split("#", 1)[0]
    return out


def _union_source_urls(
    canonical: Dict[str, Any], duplicate: Dict[str, Any]
) -> Dict[str, Any]:
    """Union source-record URL props across a merge (Track I1).

    Mirrors flowsint_core.core.source_url.union_source_url_props:
    URL lists union, by-enricher maps merge (duplicate wins per
    key), the primary URL prefers the duplicate's, and a suspect
    flag survives when its URL is still present.
    """
    urls = _coerce_url_list(canonical.get("source_urls"))
    for url in _coerce_url_list(duplicate.get("source_urls")):
        if url not in urls:
            urls.append(url)
    for side in (canonical, duplicate):
        primary = str(side.get("source_url") or "").strip()
        if primary.startswith(("http://", "https://")):
            primary = primary.split("#", 1)[0]
            if primary not in urls:
                urls.append(primary)
    mapping = _coerce_url_map(canonical.get("source_url_by_enricher"))
    mapping.update(_coerce_url_map(duplicate.get("source_url_by_enricher")))
    merged: Dict[str, Any] = {}
    primary = str(duplicate.get("source_url") or "").strip() or str(
        canonical.get("source_url") or ""
    ).strip()
    if primary.startswith(("http://", "https://")):
        merged["source_url"] = primary.split("#", 1)[0]
    if urls:
        merged["source_urls"] = urls
    if mapping:
        merged["source_url_by_enricher"] = json.dumps(
            dict(sorted(mapping.items()))
        )
    for side in (duplicate, canonical):
        suspect = side.get("source_url_suspect")
        suspect_on = suspect is True or (
            isinstance(suspect, str)
            and suspect.strip().lower() in {"true", "1", "yes"}
        )
        if not suspect_on:
            continue
        suspect_url = str(side.get("source_url_suspect_url") or "").strip()
        if suspect_url and suspect_url not in urls:
            continue
        merged["source_url_suspect"] = True
        if suspect_url:
            merged["source_url_suspect_url"] = suspect_url
        if side.get("source_url_suspect_reason"):
            merged["source_url_suspect_reason"] = side[
                "source_url_suspect_reason"
            ]
        if side.get("source_url_suspect_at"):
            merged["source_url_suspect_at"] = side["source_url_suspect_at"]
        break
    return merged


_HOST_ROLE_RANK = {
    "primary_subject": 5,
    "family_member": 4,
    "secondary_subject": 3,
    "related_person": 2,
    "candidate_subject": 1,
    "associate": 1,
    "witness": 1,
    "organization_contact": 1,
}

# Fields canonical-identity enforcement owns in merge_properties.
_HOST_ENFORCED_FIELDS = {
    "investigation_role", "enrichment_allowed",
    "name_variants", "alternate_surnames", "seed_anchors",
    "full_name", "first_name", "middle_name", "middle_initial",
    "last_name",
}

_HOST_IDENTITY_FIELDS = {
    "birth_date", "birth_year", "legal_name", "preferred_name",
    "maiden_name", "married_name", "current_address",
    "place_of_residence",
}


def _host_role(props: Dict[str, Any]) -> str:
    """Lowercased investigation_role of a props dict."""
    return str(props.get("investigation_role") or "").strip().lower()


def _host_allowed(props: Dict[str, Any]) -> Optional[bool]:
    """Tri-state enrichment_allowed: True / False / None (unset)."""
    value = props.get("enrichment_allowed")
    if value is True:
        return True
    if value is False:
        return False
    if isinstance(value, str):
        text = value.strip().lower()
        if text == "true":
            return True
        if text in {"false", "0", "no"}:
            return False
        return None
    if value == 1 and not isinstance(value, bool):
        return True
    if value == 0 and not isinstance(value, bool):
        return False
    return None


def _host_is_authorized(props: Dict[str, Any]) -> bool:
    """Authorized merge anchor: authorized role, not disallowed."""
    return _host_role(props) in {"primary_subject", "family_member"} \
        and _host_allowed(props) is not False


def _host_variant_records(props: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Normalized surname-variant records from a props dict."""
    primary = _host_primary_surname(props)
    by_key: Dict[str, Dict[str, Any]] = {}

    def _absorb(raw: Any) -> None:
        for item in _host_as_list(raw):
            if isinstance(item, dict):
                surname = str(
                    item.get("surname") or item.get("last_name")
                    or item.get("full_name") or ""
                )
                record = {
                    "surname": surname,
                    "surname_key": _host_surname_key(surname),
                    "full_name": str(item.get("full_name") or ""),
                    "provenance": str(item.get("provenance") or "other"),
                    "citation": str(item.get("citation") or ""),
                    "source_url": str(item.get("source_url") or ""),
                    "collected_at": str(item.get("collected_at") or ""),
                }
            else:
                surname = str(item or "")
                record = {
                    "surname": surname,
                    "surname_key": _host_surname_key(surname),
                    "full_name": "",
                    "provenance": "other",
                    "citation": "",
                    "source_url": "",
                    "collected_at": "",
                }
            key = record["surname_key"]
            if not key or (primary and key == primary):
                continue
            tokens = re.findall(r"[A-Za-z][A-Za-z'\-]*", record["surname"])
            record["surname"] = tokens[-1].title() if tokens else key.title()
            existing = by_key.get(key)
            richness = sum(
                1 for f in ("full_name", "citation", "source_url")
                if record.get(f)
            )
            existing_richness = sum(
                1 for f in ("full_name", "citation", "source_url")
                if existing and existing.get(f)
            )
            if existing is None or richness > existing_richness:
                by_key[key] = record

    _absorb(props.get("name_variants"))
    anchors = props.get("seed_anchors")
    if isinstance(anchors, str):
        try:
            anchors = json.loads(anchors)
        except ValueError:
            anchors = None
    if isinstance(anchors, dict):
        _absorb(anchors.get("name_variants"))
    return [by_key[key] for key in sorted(by_key)]


def _host_name_parts(props: Dict[str, Any]) -> Dict[str, str]:
    """Canonical name parts (shared parser when available)."""
    if _nn is not None:
        try:
            return _nn.parse_person_name(
                full_name=props.get("full_name"),
                first_name=props.get("first_name"),
                last_name=props.get("last_name"),
                middle_name=props.get("middle_name")
                or props.get("middle_initial"),
            )
        except Exception:  # noqa: BLE001 - fall back to token split
            pass
    name = normalize_name(props.get("full_name") or "") or normalize_name(
        f"{props.get('first_name') or ''} {props.get('last_name') or ''}"
    )
    first, middle, last = _name_parts(name)
    return {
        "first_name": first.title(),
        "middle_name": middle.title(),
        "middle_initial": middle[:1].upper(),
        "last_name": last.title(),
        "suffix": "",
        "full_name": name.title(),
    }


def _host_enforce_canonical_identity(
    merged: Dict[str, Any],
    canonical: Dict[str, Any],
    duplicate: Dict[str, Any],
    canon_seeded: bool,
    dup_seeded: bool,
) -> List[str]:
    """Force canonical identity onto merged props (Track K4).

    Mirrors core merge execution: an authorized canonical keeps
    its role and seeded/full name; the duplicate contributes
    data, aliases, and a surname variant — never a demotion.
    Formal-name expansion applies only to non-seeded names with
    the same surname. Returns changed field names.
    """
    changed: List[str] = []

    def _set(key: str, value: Any) -> None:
        if str(merged.get(key)) != str(value):
            merged[key] = value
            if key not in changed:
                changed.append(key)

    canon_auth = _host_is_authorized(canonical)
    dup_auth = _host_is_authorized(duplicate)
    canon_role = _host_role(canonical)
    dup_role = _host_role(duplicate)
    if canon_auth:
        role = canon_role
    elif dup_auth:
        role = dup_role
    else:
        role = (
            canon_role
            if _HOST_ROLE_RANK.get(canon_role, 0)
            >= _HOST_ROLE_RANK.get(dup_role, 0)
            else dup_role
        )
    if role:
        _set("investigation_role", role)
    if canon_auth or dup_auth:
        _set("enrichment_allowed", True)
    else:
        canon_allowed = _host_allowed(canonical)
        dup_allowed = _host_allowed(duplicate)
        if canon_allowed is True or dup_allowed is True:
            _set("enrichment_allowed", True)
        elif canon_allowed is False or dup_allowed is False:
            _set("enrichment_allowed", False)

    if canon_auth or canon_seeded:
        winner: Optional[Dict[str, Any]] = canonical
    elif dup_seeded:
        winner = duplicate
    else:
        winner = None
    if winner is not None:
        for field in _HOST_IDENTITY_FIELDS:
            value = winner.get(field)
            if value not in (None, "", []):
                _set(field, value)

    canon_parts = _host_name_parts(canonical)
    dup_parts = _host_name_parts(duplicate)
    if canon_seeded or canon_auth or not dup_seeded:
        base, other, base_seeded = canon_parts, dup_parts, canon_seeded
    else:
        base, other, base_seeded = dup_parts, canon_parts, dup_seeded
    if not base.get("first_name") and other.get("first_name"):
        base, other = other, base
        base_seeded = dup_seeded if base is dup_parts else canon_seeded
    first = base.get("first_name") or ""
    surname = base.get("last_name") or ""
    middle_name = base.get("middle_name") or ""
    middle_initial = base.get("middle_initial") or ""
    if (
        not base_seeded
        and first
        and _host_surname_key(surname)
        == _host_surname_key(other.get("last_name"))
        and NICKNAMES.get(first.lower()) == (other.get("first_name") or "").lower()
    ):
        first = other.get("first_name") or first
    other_mid_initial = other.get("middle_initial") or ""
    if other_mid_initial and (
        not middle_initial or middle_initial == other_mid_initial
    ):
        if not middle_initial or len(other.get("middle_name") or "") > len(middle_name):
            middle_name = other.get("middle_name") or middle_name
            middle_initial = other_mid_initial
    suffix = base.get("suffix") or other.get("suffix") or ""
    if first:
        _set("first_name", first)
        _set("last_name", surname)
        _set("middle_name", middle_name)
        _set("middle_initial", middle_initial)
        _set(
            "full_name",
            " ".join(p for p in (first, middle_name, surname, suffix) if p),
        )

    # Variant surfaces: union both sides; the duplicate's
    # surname becomes a variant with merge provenance.
    records = {r["surname_key"]: r for r in _host_variant_records(canonical)}
    for record in _host_variant_records(duplicate):
        key = record["surname_key"]
        if key not in records:
            records[key] = record
    dup_surname = _host_primary_surname(duplicate)
    canon_surname = _host_primary_surname(canonical)
    if dup_surname and dup_surname != canon_surname \
            and dup_surname not in records:
        tokens = re.findall(
            r"[A-Za-z][A-Za-z'\-]*",
            str(duplicate.get("last_name") or duplicate.get("full_name") or ""),
        )
        records[dup_surname] = {
            "surname": tokens[-1].title() if tokens else dup_surname.title(),
            "surname_key": dup_surname,
            "full_name": str(duplicate.get("full_name") or ""),
            "provenance": "merge_duplicate",
            "citation": (
                "surname of merged duplicate "
                f"'{duplicate.get('full_name') or dup_surname}'"
            ),
            "source_url": "",
            "collected_at": _now_iso(),
        }
    record_list = [records[key] for key in sorted(records)]
    displays = [r["surname"] for r in record_list]
    _set("name_variants", record_list)
    _set("alternate_surnames", displays)

    def _anchors(props: Dict[str, Any]) -> Dict[str, Any]:
        raw = props.get("seed_anchors")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                return {}
        return dict(raw) if isinstance(raw, dict) else {}

    if dup_seeded and not canon_seeded:
        anchors = {**_anchors(canonical), **_anchors(duplicate)}
    else:
        anchors = {**_anchors(duplicate), **_anchors(canonical)}
    anchors["name_variants"] = record_list
    anchors["alternate_surnames"] = displays
    _set("seed_anchors", anchors)

    for field in ("variant_suspect_of", "variant_suspect_reason",
                  "distinct_person_evidence"):
        if field in merged:
            del merged[field]
            if field not in changed:
                changed.append(field)
    return changed


def merge_properties(
    canonical: Dict[str, Any], duplicate: Dict[str, Any]
) -> Tuple[Dict[str, Any], List[str]]:
    """Merge a duplicate's properties into the canonical property set.

    Rules:
      - Prefer non-empty values; an empty canonical field takes the
        duplicate's value.
      - On conflict (both non-empty, different), prefer the value with
        the later ``collected_at`` timestamp — except identity
        fields, where an investigator-seeded side always wins
        (seed facts are authoritative).
      - Track K4: canonical identity (role, seeded/full name,
        variant surfaces, seed anchors) is enforced over the
        generic merge — a restricted or newer duplicate never
        demotes or renames the canonical subject; its surname
        becomes a variant instead.
      - Aliases are unioned (both nodes' aliases + each other's names).
      - Provenance is kept: ``merged_from`` (duplicate node ids) and
        ``merge_sources`` (which source each field came from) are
        accumulated, never overwritten.

    Args:
        canonical: Canonical node's properties.
        duplicate: Duplicate node's properties.

    Returns:
        (merged properties dict, list of field names that changed).
    """
    merged: Dict[str, Any] = dict(canonical)
    changed: List[str] = []
    canon_ts = _parse_collected_at(canonical.get("collected_at"))
    dup_ts = _parse_collected_at(duplicate.get("collected_at"))

    def _seeded(props: Dict[str, Any]) -> bool:
        sources = props.get("sources")
        if isinstance(sources, (list, tuple)) and "investigator_seed" in sources:
            return True
        return str(props.get("source") or "") == "investigator_seed"

    canon_seeded = _seeded(canonical)
    dup_seeded = _seeded(duplicate)
    seed_identity_fields = {
        "full_name", "first_name", "middle_name", "last_name",
        "birth_date", "current_address", "place_of_residence",
        "seed_anchors", "known_addresses", "prior_cities",
        "employment", "descriptors",
    }

    # Fields that are lists / unions, not single values.
    list_fields = {"aliases", "alias", "phone_numbers", "phones",
                   "emails", "addresses", "merged_from"}
    # Identity fields — never copied from the duplicate.
    identity_fields = {"element_id", "id", "node_type", "nodeType",
                       "nodeLabel", "node_label", "sketch_id"}

    # Source-record URLs union losslessly (Track I1).
    for key, value in _union_source_urls(canonical, duplicate).items():
        if str(merged.get(key)) != str(value):
            merged[key] = value
            if key not in changed:
                changed.append(key)

    for key, dup_val in duplicate.items():
        if key in ("merged_into", "status", "merged_from", "merge_sources",
                   "needs_review", "review_reason", "distinct_from",
                   "variant_suspect_of", "variant_suspect_reason",
                   "distinct_person_evidence"):
            # Provenance / merge bookkeeping handled below, not copied.
            continue
        if key in _SOURCE_URL_KEYS:
            continue  # unioned above
        if key in identity_fields:
            continue
        if key in _HOST_ENFORCED_FIELDS:
            # Canonical identity enforcement owns role, name, and
            # variant surfaces (Track K4) — the generic
            # collected_at rule must never resolve them.
            continue
        if key in list_fields:
            merged_list = _merge_list_values(merged.get(key), dup_val)
            if merged_list != merged.get(key):
                merged[key] = merged_list
                changed.append(key)
            continue
        canon_val = merged.get(key)
        if canon_val in (None, "", []):
            if dup_val not in (None, "", []):
                merged[key] = dup_val
                changed.append(key)
        elif dup_val not in (None, "", []) and str(canon_val) != str(dup_val):
            if key in seed_identity_fields and canon_seeded != dup_seeded:
                # Seeded side wins identity conflicts outright.
                if dup_seeded:
                    merged[key] = dup_val
                    changed.append(key)
                continue
            # Conflict: later collected_at wins.
            if dup_ts > canon_ts:
                merged[key] = dup_val
                changed.append(key)

    # Aliases: union both names + existing aliases.
    aliases = _merge_list_values(merged.get("aliases"), duplicate.get("aliases"))
    for name_val in (canonical.get("full_name"), duplicate.get("full_name")):
        if name_val and str(name_val) not in aliases:
            aliases.append(str(name_val))
    if aliases:
        merged["aliases"] = aliases

    # Track K4: canonical identity over the generic merge.
    for field in _host_enforce_canonical_identity(
        merged, canonical, duplicate, canon_seeded, dup_seeded
    ):
        if field not in changed:
            changed.append(field)

    # Masked identifiers accumulate across a merge: compatible masks
    # from both nodes combine into stronger partials, and completion
    # records union. Stored as JSON strings (graph-safe).
    if _pi is not None:
        try:
            canon_pp, canon_pe = _pi.partials_from_props(canonical)
            dup_pp, dup_pe = _pi.partials_from_props(duplicate)
            if canon_pp or dup_pp:
                combined = _pi.merge_phone_partials(
                    canon_pp, dup_pp, "merge", _now_iso()
                )
                merged["partial_phones"] = json.dumps(combined)
                if "partial_phones" not in changed:
                    changed.append("partial_phones")
            if canon_pe or dup_pe:
                combined_e = _pi.merge_email_partials(
                    canon_pe, dup_pe, "merge", _now_iso()
                )
                merged["partial_emails"] = json.dumps(combined_e)
                if "partial_emails" not in changed:
                    changed.append("partial_emails")
            completions = _merge_list_values(
                _pi._coerce_partial_list(canonical.get("completed_partials")),
                _pi._coerce_partial_list(duplicate.get("completed_partials")),
            )
            # Track I4: address partials accumulate the same
            # way, then any partial satisfied by a full address
            # in the merged set completes into evidence — the
            # merged node never carries a partial+full pair for
            # the same residence.
            canon_addr_fulls, canon_addr_parts = _get_address_components(canonical)
            dup_addr_fulls, dup_addr_parts = _get_address_components(duplicate)
            merged_fulls = list(canon_addr_fulls)
            for full in dup_addr_fulls:
                if not any(
                    _pi.addresses_equivalent(full, kept) for kept in merged_fulls
                ):
                    merged_fulls.append(full)
            combined_addr = _pi.merge_address_partials(
                canon_addr_parts, dup_addr_parts, "merge", _now_iso()
            )
            addr_completions, remaining_addr = _pi.reconcile_address_partials(
                combined_addr, merged_fulls, "merge"
            )
            for record in addr_completions:
                record["completed_at"] = _now_iso()
            completions = _merge_list_values(completions, addr_completions)
            if remaining_addr or canon_addr_parts or dup_addr_parts:
                merged["partial_addresses"] = json.dumps(remaining_addr)
                if "partial_addresses" not in changed:
                    changed.append("partial_addresses")
            # Address list: fuller forms win — drop entries
            # equivalent to a kept fuller address and partial
            # entries a kept full satisfies.
            raw_addresses = merged.get("addresses") or []
            if isinstance(raw_addresses, (list, tuple)) and raw_addresses:
                kept_addresses: List[Any] = []
                kept_full_components: List[Dict[str, Any]] = []
                for entry in raw_addresses:
                    components = _pi.parse_address_components(entry)
                    if components is None:
                        kept_addresses.append(entry)
                        continue
                    if components.get("complete"):
                        if any(
                            _pi.addresses_equivalent(components, kept)
                            for kept in kept_full_components
                        ):
                            continue  # fuller/equal form already kept
                        kept_full_components.append(components)
                        kept_addresses.append(entry)
                    else:
                        check = _pi.find_address_match(
                            components,
                            [(i, f) for i, f in enumerate(merged_fulls)],
                        )
                        if check["match"] is not None:
                            continue  # completed above as evidence
                        kept_addresses.append(entry)
                if kept_addresses != list(raw_addresses):
                    merged["addresses"] = kept_addresses
                    if "addresses" not in changed:
                        changed.append("addresses")
            if completions:
                merged["completed_partials"] = json.dumps(completions)
        except Exception as exc:  # noqa: BLE001 - additive, never fatal
            logger.warning("partial merge failed: %s", exc)

    # Provenance.
    merged_from = _merge_list_values(
        merged.get("merged_from"), duplicate.get("element_id") or duplicate.get("id")
    )
    if merged_from:
        merged["merged_from"] = merged_from
    sources = dict(merged.get("merge_sources") or {})
    dup_source = duplicate.get("source") or duplicate.get("merge_sources") or {}
    if isinstance(dup_source, dict):
        sources.update(dup_source)
    if sources:
        merged["merge_sources"] = sources

    # A merge must never carry the initial+surname defect
    # forward: repair the merged name fields (original forms
    # preserved as aliases by the repair).
    if _nn is not None:
        try:
            merged, _repairs = _nn.normalize_person_name_fields(merged)
            for field in ("last_name", "middle_name", "middle_initial",
                          "full_name"):
                if field in merged and str(merged[field]) != str(
                    canonical.get(field)
                ) and field not in changed:
                    changed.append(field)
        except Exception:  # noqa: BLE001 - additive, never fatal
            pass

    merged["collected_at"] = datetime.now(timezone.utc).isoformat()
    return merged, changed


# ---------------------------------------------------------------------------
# LLM review (Part B)
# ---------------------------------------------------------------------------

LLM_SYSTEM = (
    "You are an entity-resolution judge for an OSINT investigation. "
    "You are given the known fields of two person records. Decide whether "
    "they are the same person. Use ONLY the fields provided — never invent, "
    "assume, or infer a value that is not shown (no guessing a birth date, "
    "phone, email, or address). If a field is missing from a record, treat "
    "it as unknown, not as a mismatch. "
    "MARRIAGE-LICENSE RULE: when marriage-license evidence is provided, "
    "a license naming applicant X (maiden surname) and spouse Y is STRONG "
    "identity evidence that 'First X-surname' and 'First Y-surname' are "
    "the SAME person before and after marriage. A surname difference "
    "explained by the license is expected after marriage and is NOT "
    "evidence of two people. Weigh the license against any birth-date "
    "conflict (a license can belong to a namesake), but do not call the "
    "pair different people for the surname change alone. "
    "Keep reasons SHORT (max 3 reasons, "
    "each under 12 words). Reply with strict JSON only, no other text: "
    "{\"same_person\": true|false|\"unsure\", "
    "\"confidence\": 0.0-1.0, \"reasons\": [\"...\", ...]}."
)


def _marriage_prompt_block(evidence: Dict[str, Any]) -> str:
    """Render marriage-license evidence for the LLM prompt."""
    lines = [
        "MARRIAGE-LICENSE EVIDENCE (strong identity evidence of a "
        "name change — same person pre/post marriage, not two people):",
        f"- License: {evidence.get('license_label') or 'marriage license'}",
        f"- Applicants: {evidence.get('applicant_a')} + "
        f"{evidence.get('applicant_b')}",
        f"- Maiden surname: {evidence.get('maiden_surname')}; "
        f"married surname (spouse's): {evidence.get('married_surname')}",
    ]
    if evidence.get("date"):
        lines.append(f"- License date: {evidence['date']}")
    corroborators = evidence.get("corroborators") or []
    if corroborators:
        lines.append(
            "- Corroborators aligning the two records: "
            + "; ".join(corroborators)
        )
    else:
        lines.append("- No independent corroborator aligns yet.")
    return "\n".join(lines)


def _pair_summary(props: Dict[str, Any]) -> str:
    """Render one record's relevant fields as compact JSON for the LLM."""
    keep = ["full_name", "first_name", "middle_name", "last_name",
            "birth_date", "age", "place_of_residence", "address",
            "city", "phone", "phones", "email", "emails", "aliases"]
    out = {k: props[k] for k in keep if props.get(k) not in (None, "", [])}
    return json.dumps(out, ensure_ascii=False)


def _extract_json(text: str) -> Optional[Dict[str, Any]]:
    """Extract the first complete JSON object from LLM output.

    Finds the first ``{`` and scans forward tracking brace depth,
    ignoring braces inside strings, so a truncated or fence-wrapped
    reply still yields a usable object when one is present. Returns
    None when no complete JSON object is found.
    """
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        parsed = json.loads(text[start:i + 1])
                        return parsed if isinstance(parsed, dict) else None
                    except ValueError:
                        return None
    return None


def llm_review_pair(
    props_a: Dict[str, Any],
    props_b: Dict[str, Any],
    reasons: List[str],
    marriage_evidence: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Ask FLM whether two Individual records are the same person.

    Uses the local FLM server (qwen3.5:9b) via llm.py's chat_completion
    (temperature 0.1, strict JSON, one retry on HTTP 5xx — the NPU
    occasionally drops a decode). The model may use ONLY the provided
    fields.

    Args:
        props_a: First Individual's properties.
        props_b: Second Individual's properties.
        reasons: Deterministic reasons the pair reached review.

    Returns:
        {"same_person": True|False|"unsure", "confidence": 0-1,
         "reasons": [...]}. On LLM failure returns unsure with
         confidence 0 and the error as a reason.
    """
    try:
        from llm import chat_completion
    except ImportError:
        return {"same_person": "unsure", "confidence": 0.0,
                "reasons": ["LLM module (llm.py) not available"]}
    user = (
        "Record A:\n" + _pair_summary(props_a) + "\n\n"
        "Record B:\n" + _pair_summary(props_b) + "\n\n"
        + (
            _marriage_prompt_block(marriage_evidence) + "\n\n"
            if marriage_evidence
            else ""
        )
        + "Why this pair was flagged for review:\n"
        + "\n".join(f"- {r}" for r in reasons)
        + "\n\nAre A and B the same person? Reply with strict JSON only."
    )
    try:
        text = chat_completion(
            LLM_SYSTEM, user, max_tokens=600, temperature=0.1
        )
    except Exception as exc:  # noqa: BLE001 - LLM down -> unsure
        return {"same_person": "unsure", "confidence": 0.0,
                "reasons": [f"LLM call failed: {exc}"]}
    # Extract the JSON object. The model sometimes wraps it in fences
    # or trails off; find the first { and its matching } (brace-count).
    verdict = _extract_json(text)
    if verdict is None:
        return {"same_person": "unsure", "confidence": 0.0,
                "reasons": [f"LLM returned non-JSON: {text[:120]}"]}
    same = verdict.get("same_person")
    if same not in (True, False, "unsure"):
        same = "unsure"
    try:
        conf = float(verdict.get("confidence", 0.0))
    except (TypeError, ValueError):
        conf = 0.0
    conf = max(0.0, min(1.0, conf))
    v_reasons = verdict.get("reasons") or []
    if isinstance(v_reasons, str):
        v_reasons = [v_reasons]
    return {"same_person": same, "confidence": conf,
            "reasons": [str(r) for r in v_reasons]}


# ---------------------------------------------------------------------------
# Full sketch resolution (Part C core)
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    """Current UTC time as an ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat()

def _edge_type(edge: Dict[str, Any]) -> Optional[str]:
    """Relationship type from a graph edge dict (label carries it)."""
    return edge.get("type") or edge.get("label")



def _node_props(node: Dict[str, Any]) -> Dict[str, Any]:
    """Extract flat properties from a Flowsint graph node dict.

    The API returns nodes with ``nodeProperties`` whose keys are dotted
    (``nodeProperties.full_name``). This unwraps them into a plain dict
    and adds the graph element id as ``element_id``.
    """
    raw = node.get("nodeProperties") or node.get("node_properties") or {}
    props: Dict[str, Any] = {}
    for key, val in raw.items():
        short = key.split(".", 1)[-1] if "." in key else key
        props[short] = val
    props["element_id"] = node.get("id", "")
    props["node_uuid"] = node.get("uuid") or props.get("uuid") or ""
    props["node_label"] = node.get("nodeLabel") or props.get("full_name") or ""
    props["node_type"] = node.get("nodeType") or node.get("node_type") or ""
    # Custom types extending Individual carry person facts under
    # custom field names; project semantically mapped fields onto
    # the canonical Individual fields scoring reads. Original
    # props are preserved by the projection.
    if _sp is not None and (
        props.get("custom_base_type") or props.get("semantic_map")
    ):
        try:
            element_id = props["element_id"]
            node_uuid = props["node_uuid"]
            node_type = props["node_type"]
            props = _sp.project_serialized_entity(props)
            props["element_id"] = element_id
            props["node_uuid"] = node_uuid
            props["node_type"] = node_type
            props["node_label"] = (
                node.get("nodeLabel") or props.get("full_name") or ""
            )
        except Exception:  # noqa: BLE001 - scoring must not crash
            logger.debug("semantic projection failed", exc_info=True)
    return props


def _is_individual_type(props: Dict[str, Any]) -> bool:
    """Check whether a node is a person (Individual or derived).

    Custom types extending Individual count: their nodes carry
    the ``custom_base_type`` stamp. Derived persons participate
    in merge candidacy against Individuals and same-type nodes
    under the same name-agreement + corroboration rules.
    """
    if str(props.get("custom_base_type") or "").strip().lower() == "individual":
        return True
    label = (props.get("nodeLabel") or props.get("node_type") or "").lower()
    ntype = (props.get("nodeType") or props.get("node_type") or "").lower()
    return "individual" in label or "individual" in ntype


def _is_derived_person(props: Dict[str, Any]) -> bool:
    """True for Individual-derived custom types (not plain Individual)."""
    return (
        str(props.get("custom_base_type") or "").strip().lower() == "individual"
        and str(props.get("node_type") or "").strip().lower() != "individual"
    )


def _is_merge_authorized(props: Dict[str, Any]) -> bool:
    """Whether a person may anchor a merge (authorized roles only).

    Relatives are unrestricted (Mat, 2026-12-01): family members
    anchor merges alongside primary subjects. A restricted node
    (associate, related_person, ...) never anchors — but it can
    still be merged INTO an authorized duplicate: resolving a
    restricted duplicate of an authorized person does not
    enrich the restricted person, it removes the duplicate.
    Pairs with no authorized side are never considered.
    """
    role = str(props.get("investigation_role") or "").strip().lower()
    restricted_roles = {
        "related_person", "candidate_subject", "associate", "witness", "organization_contact",
        "secondary_subject",
    }
    # Mirror the enrichment gate's explicit-false semantics
    # (enrichment_gate.enrichment_explicitly_disallowed): only
    # an explicit false blocks. Requiring an explicit true here
    # starved candidate generation — most enricher-created
    # nodes carry a role but no enrichment_allowed prop, so
    # their pairs were silently skipped (2026-12-07).
    allowed = props.get("enrichment_allowed")
    explicitly_disallowed = (
        allowed is False
        or (isinstance(allowed, str)
            and allowed.strip().lower() in {"false", "0", "no"})
        or (allowed == 0 and not isinstance(allowed, bool))
    )
    return (
        role in {"primary_subject", "family_member"}
        and not explicitly_disallowed
        and role not in restricted_roles
    )


def _is_individual(props: Dict[str, Any]) -> bool:
    """Authorized Individual (type + merge-authorized role)."""
    return _is_individual_type(props) and _is_merge_authorized(props)


def _already_merged(props: Dict[str, Any]) -> bool:
    """Check whether a node was already merged into another."""
    return bool(props.get("merged_into")) or props.get("status") == "merged"


def _pair_fingerprint(
    a: Dict[str, Any],
    b: Dict[str, Any],
    marriage_evidence: Optional[Dict[str, Any]] = None,
) -> str:
    """Evidence fingerprint settling a distinct verdict for a pair.

    Hashes the identity-relevant facts the verdict rested on
    (name forms, birth, age, phones, emails, addresses, city,
    marriage-license ids). When any of those facts change —
    a license arrives, a phone surfaces — the fingerprint
    changes and the pair is re-scored instead of staying
    settled-distinct forever on stale evidence.
    """
    import hashlib

    def _side(props: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "names": sorted(
                f"{f} {l}" for f, l in _person_name_forms(props)
            ),
            "birth": birth_key(props),
            "age": _get_age(props),
            "phones": _get_phones(props),
            "emails": _get_emails(props),
            "addresses": _get_addresses(props),
            "city": _get_city(props),
        }

    material = json.dumps(
        {
            "a": _side(a),
            "b": _side(b),
            "marriage": (
                marriage_evidence.get("license_id")
                or marriage_evidence.get("license_label")
                if marriage_evidence
                else None
            ),
        },
        sort_keys=True,
        default=str,
    )
    return hashlib.sha1(material.encode("utf-8")).hexdigest()[:16]


def _distinct_fingerprints(props: Dict[str, Any]) -> Dict[str, str]:
    """Stored distinct-evidence fingerprints {other_id: fingerprint}."""
    raw = props.get("distinct_evidence") or {}
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            raw = parsed if isinstance(parsed, dict) else {}
        except (ValueError, TypeError):
            raw = {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items()}


def _was_reviewed_distinct(
    a: Dict[str, Any],
    b: Dict[str, Any],
    marriage_evidence: Optional[Dict[str, Any]] = None,
) -> bool:
    """Whether this pair is settled-distinct on current evidence.

    A pair settles only when a stored fingerprint matches the
    fingerprint of the facts as they stand now. Legacy
    ``distinct_from`` entries without a fingerprint are stale
    by definition (recorded before evidence tracking) and
    re-score once, then re-settle with a fingerprint.
    """
    a_id = str(a.get("element_id", ""))
    b_id = str(b.get("element_id", ""))
    stored = {
        **_distinct_fingerprints(a),
        **_distinct_fingerprints(b),
    }
    fingerprint = stored.get(b_id) or stored.get(a_id)
    if not fingerprint:
        return False
    return fingerprint == _pair_fingerprint(a, b, marriage_evidence)


def _pick_canonical(
    a_id: str,
    b_id: str,
    a: Dict[str, Any],
    b: Dict[str, Any],
    authorized_ids: Optional[set],
) -> Tuple[str, str, Dict[str, Any], Dict[str, Any]]:
    """Choose the canonical side of a merge pair.

    An authorized node always wins over a restricted duplicate
    (the merged person keeps the authorized role and edges);
    otherwise the side with more identifying data wins, ties
    keeping the earlier node.

    Returns:
        (canonical_id, duplicate_id, canonical, duplicate).
    """
    if authorized_ids is not None:
        a_auth = a_id in authorized_ids
        b_auth = b_id in authorized_ids
        if a_auth != b_auth:
            return (a_id, b_id, a, b) if a_auth else (b_id, a_id, b, a)
    # A plain Individual outranks an Individual-derived custom
    # type: merging a derived duplicate into the code-type node
    # keeps the canonical node on the schema enrichers and gates
    # are written against (custom props survive via
    # merge_properties).
    a_derived = _is_derived_person(a)
    b_derived = _is_derived_person(b)
    if a_derived != b_derived:
        return (b_id, a_id, b, a) if a_derived else (a_id, b_id, a, b)
    score_a = _identifying_score(a)
    score_b = _identifying_score(b)
    if score_b > score_a:
        return b_id, a_id, b, a
    return a_id, b_id, a, b


def resolve_individuals(
    individuals: List[Dict[str, Any]],
    *,
    use_llm: bool = True,
    authorized_ids: Optional[set] = None,
    propose_only: bool = False,
    marriage_links: Optional[List[Dict[str, Any]]] = None,
    graph_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Resolve duplicates among a list of Individual property dicts.

    Each dict must carry ``element_id``. Already-merged nodes are
    skipped. Pairs already reviewed as distinct are skipped.
    When ``authorized_ids`` is given, a pair is considered only
    when at least one side is authorized — a restricted
    duplicate of an authorized person resolves into them, but
    two restricted people are never merged with each other.

    Args:
        individuals: List of Individual property dicts.
        use_llm: Whether to send MEDIUM pairs to the LLM. If False,
            MEDIUM pairs are flagged for human review instead.
        authorized_ids: Element ids allowed to anchor a merge.
        propose_only: When True, merge verdicts (deterministic or
            LLM) are flagged as review candidates instead of
            merging, regardless of the OSINT_ENTITY_AUTO_MERGE
            setting. Used by the sketch-wide resolve-all command,
            which must never merge without investigator approval.
        marriage_links: License/MARRIED_TO links from
            ``extract_marriage_links``; linked pairs score with
            marriage name agreement and are never settled
            distinct by the LLM alone.
        graph_context: Neighbor/frequency context from
            ``build_graph_context`` for corroborator checks.

    Returns:
        {"merges": [{"canonical_id", "duplicate_id", "merged_props",
                     "changed_fields", "verdict", "confidence", "reasons"}],
         "flagged": [{"a_id", "b_id", "reasons", "confidence"}],
         "distinct": [{"a_id", "b_id", "reasons"}],
         "reviewed": int}
    """
    auto_merge = AUTO_MERGE_ENABLED and not propose_only
    merges: List[Dict[str, Any]] = []
    flagged: List[Dict[str, Any]] = []
    distinct: List[Dict[str, Any]] = []
    reviewed = 0
    # Track which nodes have been merged away, so they are not used
    # as canonical targets afterwards.
    merged_away: set = set()
    # Working copy of properties (merged props accumulate here).
    working: Dict[str, Dict[str, Any]] = {
        p["element_id"]: dict(p) for p in individuals if p.get("element_id")
    }

    ids = list(working.keys())
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            a_id, b_id = ids[i], ids[j]
            if a_id in merged_away or b_id in merged_away:
                continue
            a = working[a_id]
            b = working[b_id]
            if _already_merged(a) or _already_merged(b):
                continue
            if authorized_ids is not None and not (
                a_id in authorized_ids or b_id in authorized_ids
            ):
                continue
            marriage_evidence = marriage_evidence_for_pair(
                a, b, marriage_links or [], graph_context
            )
            if _was_reviewed_distinct(a, b, marriage_evidence):
                continue
            reviewed += 1
            result = score_pair(a, b, marriage_evidence, graph_context)
            verdict = result["verdict"]
            if verdict == "merge" and not auto_merge:
                flagged.append({
                    "a_id": a_id,
                    "b_id": b_id,
                    "a_uuid": a.get("node_uuid") or "",
                    "b_uuid": b.get("node_uuid") or "",
                    "a_label": a.get("node_label") or a.get("full_name") or "",
                    "b_label": b.get("node_label") or b.get("full_name") or "",
                    "reasons": result["reasons"],
                    "confidence": result["confidence"],
                    "matching_identifiers": result.get("matching_identifiers") or [],
                    "conflicting_identifiers": result.get("conflicting_identifiers") or [],
                    "recommended_action": "review_merge_candidate",
                    "decision_source": (
                        "marriage_license" if marriage_evidence
                        else "deterministic"
                    ),
                    "marriage_evidence": marriage_evidence,
                })
                continue
            if verdict == "merge":
                # Canonical: an authorized node always wins over a
                # restricted duplicate; otherwise the one with more
                # identifying data (tie: earlier-created node).
                a_id, b_id, a, b = _pick_canonical(
                    a_id, b_id, a, b, authorized_ids
                )
                merged_props, changed = merge_properties(a, b)
                working[a_id] = merged_props
                merged_away.add(b_id)
                merges.append({
                    "canonical_id": a_id,
                    "duplicate_id": b_id,
                    "merged_props": merged_props,
                    "changed_fields": changed,
                    "verdict": "merge",
                    "confidence": result["confidence"],
                    "reasons": result["reasons"],
                })
            elif verdict == "review":
                if use_llm:
                    llm = llm_review_pair(
                        a, b, result["reasons"], marriage_evidence
                    )
                    same = llm["same_person"]
                    conf = llm["confidence"]
                    if same is True and conf >= 0.7 and not auto_merge:
                        flagged.append({
                            "a_id": a_id,
                            "b_id": b_id,
                            "a_uuid": a.get("node_uuid") or "",
                            "b_uuid": b.get("node_uuid") or "",
                            "a_label": a.get("node_label") or a.get("full_name") or "",
                            "b_label": b.get("node_label") or b.get("full_name") or "",
                            "reasons": llm["reasons"] or result["reasons"],
                            "confidence": conf,
                            "matching_identifiers": result.get("matching_identifiers") or [],
                            "conflicting_identifiers": result.get("conflicting_identifiers") or [],
                            "recommended_action": "review_merge_candidate",
                            "decision_source": "local_llm",
                            "marriage_evidence": marriage_evidence,
                        })
                    elif same is True and conf >= 0.7:
                        a_id, b_id, a, b = _pick_canonical(
                            a_id, b_id, a, b, authorized_ids
                        )
                        merged_props, changed = merge_properties(a, b)
                        working[a_id] = merged_props
                        merged_away.add(b_id)
                        merges.append({
                            "canonical_id": a_id,
                            "duplicate_id": b_id,
                            "merged_props": merged_props,
                            "changed_fields": changed,
                            "verdict": "merge_llm",
                            "confidence": conf,
                            "reasons": llm["reasons"],
                        })
                    elif same is False and conf >= 0.7 and marriage_evidence:
                        # Documentary license evidence outweighs a
                        # small-model distinct call: the pair goes
                        # to the investigator, never settled
                        # distinct on the LLM's word alone.
                        flagged.append({
                            "a_id": a_id, "b_id": b_id,
                            "a_uuid": a.get("node_uuid") or "",
                            "b_uuid": b.get("node_uuid") or "",
                            "a_label": a.get("node_label") or a.get("full_name") or "",
                            "b_label": b.get("node_label") or b.get("full_name") or "",
                            "reasons": (
                                result["reasons"]
                                + ["LLM leaned different people, but the "
                                   "marriage license requires investigator "
                                   "review: " + "; ".join(llm["reasons"])]
                            ),
                            "confidence": result["confidence"],
                            "matching_identifiers": result.get("matching_identifiers") or [],
                            "conflicting_identifiers": result.get("conflicting_identifiers") or [],
                            "recommended_action": "review_merge_candidate",
                            "decision_source": "marriage_license",
                            "marriage_evidence": marriage_evidence,
                        })
                    elif same is False and conf >= 0.7:
                        distinct.append({
                            "a_id": a_id, "b_id": b_id,
                            "reasons": llm["reasons"],
                            "fingerprint": _pair_fingerprint(
                                a, b, marriage_evidence
                            ),
                        })
                    else:
                        flagged.append({
                            "a_id": a_id, "b_id": b_id,
                            "a_uuid": a.get("node_uuid") or "",
                            "b_uuid": b.get("node_uuid") or "",
                            "a_label": a.get("node_label") or a.get("full_name") or "",
                            "b_label": b.get("node_label") or b.get("full_name") or "",
                            "reasons": llm["reasons"] or result["reasons"],
                            "confidence": conf,
                            "matching_identifiers": result.get("matching_identifiers") or [],
                            "conflicting_identifiers": result.get("conflicting_identifiers") or [],
                            "recommended_action": "review_merge_candidate",
                            "decision_source": "local_llm",
                            "marriage_evidence": marriage_evidence,
                        })
                else:
                    flagged.append({
                        "a_id": a_id, "b_id": b_id,
                        "a_uuid": a.get("node_uuid") or "",
                        "b_uuid": b.get("node_uuid") or "",
                        "a_label": a.get("node_label") or a.get("full_name") or "",
                        "b_label": b.get("node_label") or b.get("full_name") or "",
                        "reasons": result["reasons"],
                        "confidence": result["confidence"],
                        "matching_identifiers": result.get("matching_identifiers") or [],
                        "conflicting_identifiers": result.get("conflicting_identifiers") or [],
                        "recommended_action": "review_merge_candidate",
                        "decision_source": (
                            "marriage_license" if marriage_evidence
                            else "deterministic"
                        ),
                        "marriage_evidence": marriage_evidence,
                    })
            else:
                distinct.append({
                    "a_id": a_id, "b_id": b_id,
                    "reasons": result["reasons"],
                    "fingerprint": _pair_fingerprint(
                        a, b, marriage_evidence
                    ),
                })

    return {"merges": merges, "flagged": flagged,
            "distinct": distinct, "reviewed": reviewed}


def resolve_sketch(
    sketch_id: str,
    anchor_id: Optional[str],
    api_base: str,
    auth_token: str,
    *,
    use_llm: bool = True,
    propose_only: bool = False,
) -> Dict[str, Any]:
    """Run entity resolution on a sketch via the Flowsint REST API.

    Fetches the sketch graph, resolves Individual duplicates (anchored
    on ``anchor_id`` when given, otherwise all pairs), and writes the
    results back: merges execute through the core merge endpoint
    (properties, relationships with their properties, observations,
    subjects, and collections transfer; the duplicate node is then
    removed via soft delete with a stored snapshot), flagged pairs
    get ``needs_review`` + a NEEDS_REVIEW edge, and distinct pairs
    are recorded in ``distinct_from`` so they are not re-reviewed.

    Args:
        sketch_id: Flowsint sketch UUID.
        anchor_id: Graph element id to anchor on, or None for all pairs.
        api_base: Flowsint API base URL (e.g. http://127.0.0.1:5001/api).
        auth_token: JWT for the Flowsint API.
        use_llm: Whether to send MEDIUM pairs to the LLM.
        propose_only: When True, no merge executes — every match
            becomes a review candidate (see resolve_individuals).

    Returns:
        {"status", "merges": [...], "flagged": [...], "distinct": [...],
         "reviewed": int, "error": str|None}.
    """
    import urllib.request
    import urllib.error

    headers = {"Authorization": f"Bearer {auth_token}",
               "Content-Type": "application/json"}

    def _req(method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            api_base + path, data=data, method=method, headers=headers
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.load(resp)

    # --- Fetch the graph ---
    try:
        graph = _req("GET", f"/sketches/{sketch_id}/graph")
    except urllib.error.HTTPError as exc:
        # A 403 means the token's subject has no access to this
        # investigation (service account never added). Surface a
        # stable error_code so callers can retry with the
        # requester's token instead of failing silently.
        if exc.code == 403:
            return {
                "status": "error",
                "error": (
                    "failed to fetch graph: HTTP 403 Forbidden — "
                    "the host service account has no access to "
                    "this investigation"
                ),
                "error_code": "investigation_access_denied",
                "merges": [], "flagged": [], "distinct": [], "reviewed": 0,
            }
        return {"status": "error", "error": f"failed to fetch graph: {exc}",
                "error_code": f"http_{exc.code}",
                "merges": [], "flagged": [], "distinct": [], "reviewed": 0}
    except Exception as exc:  # noqa: BLE001 - surface as error
        return {"status": "error", "error": f"failed to fetch graph: {exc}",
                "merges": [], "flagged": [], "distinct": [], "reviewed": 0}

    nodes = graph.get("nds", []) or []
    edges = graph.get("rls", []) or []
    all_props = [_node_props(node) for node in nodes]
    individuals: List[Dict[str, Any]] = [
        props for props in all_props
        if _is_individual_type(props) and not _already_merged(props)
    ]
    authorized_ids = {
        p["element_id"] for p in individuals if _is_merge_authorized(p)
    }
    # Marriage links + neighbor context drive maiden<->married
    # name agreement and corroborator checks during scoring.
    marriage_links = extract_marriage_links(all_props, edges)
    graph_context = build_graph_context(all_props, edges)

    if anchor_id:
        anchor = next(
            (p for p in individuals if p["element_id"] == anchor_id), None
        )
        if anchor is None:
            return {"status": "error",
                    "error": f"anchor node {anchor_id} not found or already merged",
                    "merges": [], "flagged": [], "distinct": [], "reviewed": 0}
        # An explicitly anchored check is investigator intent:
        # the anchor counts as authorized for pairing even when
        # its role alone would not anchor a sketch-wide sweep.
        authorized_ids = set(authorized_ids) | {anchor_id}
        # Resolve the anchor against every other Individual.
        pairs = [anchor] + [p for p in individuals if p["element_id"] != anchor_id]
        outcome = resolve_individuals(
            pairs, use_llm=use_llm, authorized_ids=authorized_ids,
            propose_only=propose_only,
            marriage_links=marriage_links, graph_context=graph_context,
        )
    else:
        outcome = resolve_individuals(
            individuals, use_llm=use_llm, authorized_ids=authorized_ids,
            propose_only=propose_only,
            marriage_links=marriage_links, graph_context=graph_context,
        )

    # --- Apply the merges ---
    applied: List[Dict[str, Any]] = []
    operation_warnings: List[Dict[str, str]] = []
    merge_operation_id = f"merge-{uuid.uuid4().hex[:12]}"
    existing_edges = {
        (e.get("source"), e.get("target"), _edge_type(e))
        for e in edges
    }
    # Fields that must never be sent as node updates (identity / internal).
    _strip = {"element_id", "id", "node_type", "nodeType", "nodeLabel",
              "node_label", "sketch_id"}
    individuals_by_id = {p["element_id"]: p for p in individuals}
    for m in outcome["merges"]:
        canon_id = m["canonical_id"]
        dup_id = m["duplicate_id"]
        canon = individuals_by_id.get(canon_id)
        dup = individuals_by_id.get(dup_id)
        if canon is None or dup is None:
            m["apply_error"] = "merge node not found in fetched graph"
            operation_warnings.append({
                "operation": "apply_merge",
                "node_id": str(dup_id or ""),
                "error": m["apply_error"],
            })
            continue
        try:
            # Core merge execution transfers properties,
            # relationships (with properties), observations,
            # subjects, and collections, then removes the
            # duplicate node (soft delete + snapshot).
            merge_warnings = _apply_merge_pair(
                _req, sketch_id, canon, dup, edges,
                existing_edges, merge_operation_id,
            )
            operation_warnings.extend(merge_warnings)
            if merge_warnings:
                m["apply_error"] = "; ".join(
                    w["error"] for w in merge_warnings
                )
            applied.append(m)
        except Exception as exc:  # noqa: BLE001 - log and continue
            m["apply_error"] = str(exc)
            operation_warnings.append({
                "operation": "apply_merge",
                "node_id": str(m.get("duplicate_id") or ""),
                "error": str(exc),
            })

    # --- Apply flags (needs human review) ---
    for f in outcome["flagged"]:
        # Resolve durable uuids from the fetched graph when the
        # flagged entry lacks them; a candidate that cannot be
        # persisted must surface as a warning, never vanish.
        if not f.get("a_uuid"):
            f["a_uuid"] = str(
                (individuals_by_id.get(f.get("a_id")) or {}).get("node_uuid")
                or ""
            )
        if not f.get("b_uuid"):
            f["b_uuid"] = str(
                (individuals_by_id.get(f.get("b_id")) or {}).get("node_uuid")
                or ""
            )
        if not (f.get("a_uuid") and f.get("b_uuid")):
            operation_warnings.append({
                "operation": "persist_merge_candidate",
                "node_id": str(f.get("a_id") or ""),
                "error": (
                    "flagged pair has no durable node uuid; merge "
                    "candidate could not be persisted"
                ),
            })
        # Persist the reviewable candidate (structured identifiers,
        # approve/reject lifecycle) before annotating the graph.
        if f.get("a_uuid") and f.get("b_uuid"):
            try:
                candidate = _req("POST", f"/sketches/{sketch_id}/merge-candidates", {
                    "node_a_uuid": f["a_uuid"],
                    "node_b_uuid": f["b_uuid"],
                    "node_a_label": f.get("a_label") or None,
                    "node_b_label": f.get("b_label") or None,
                    "confidence": f.get("confidence"),
                    "matching_identifiers": f.get("matching_identifiers") or [],
                    "conflicting_identifiers": f.get("conflicting_identifiers") or [],
                    "reasons": f.get("reasons") or [],
                    "decision_source": f.get("decision_source") or "deterministic",
                })
                f["candidate_id"] = candidate.get("id")
            except Exception as cand_exc:  # noqa: BLE001
                operation_warnings.append({
                    "operation": "persist_merge_candidate",
                    "node_id": str(f.get("a_id") or ""),
                    "error": str(cand_exc),
                })
        try:
            _req("PUT", f"/sketches/{sketch_id}/nodes/edit", {
                "nodeId": f["a_id"], "updates": {"nodeProperties": {
                    "needs_review": True,
                    "review_reason": "; ".join(f["reasons"]),
                    "collected_at": _now_iso(),
                }},
            })
            _req("PUT", f"/sketches/{sketch_id}/nodes/edit", {
                "nodeId": f["b_id"], "updates": {"nodeProperties": {
                    "needs_review": True,
                    "review_reason": "; ".join(f["reasons"]),
                    "collected_at": _now_iso(),
                }},
            })
            # One NEEDS_REVIEW edge per pair: repeated anchored
            # resolve-all runs re-flag the same pair, and parallel
            # review edges would accumulate without the guard.
            if (f["a_id"], f["b_id"], "NEEDS_REVIEW") not in existing_edges and (
                f["b_id"], f["a_id"], "NEEDS_REVIEW"
            ) not in existing_edges:
                _req("POST", f"/sketches/{sketch_id}/relations/add", {
                    "source": f["a_id"], "target": f["b_id"],
                    "type": "one-way", "label": "NEEDS_REVIEW",
                })
                existing_edges.add((f["a_id"], f["b_id"], "NEEDS_REVIEW"))
        except Exception as flag_exc:  # noqa: BLE001
            operation_warnings.append({
                "operation": "mark_needs_review",
                "node_id": str(f.get("a_id") or ""),
                "error": str(flag_exc),
            })

    # --- Record distinct pairs (so they are not re-reviewed) ---
    # Accumulate per-node so a node distinct from several people keeps
    # all of them (a plain PUT would overwrite the list).
    distinct_map: Dict[str, List[str]] = {}
    evidence_map: Dict[str, Dict[str, str]] = {}
    for d in outcome["distinct"]:
        distinct_map.setdefault(d["a_id"], []).append(d["b_id"])
        distinct_map.setdefault(d["b_id"], []).append(d["a_id"])
        fingerprint = str(d.get("fingerprint") or "")
        if fingerprint:
            evidence_map.setdefault(d["a_id"], {})[d["b_id"]] = fingerprint
            evidence_map.setdefault(d["b_id"], {})[d["a_id"]] = fingerprint
    # Seed with any distinct_from already on the nodes.
    for props in individuals:
        existing = props.get("distinct_from") or []
        if isinstance(existing, str):
            existing = [existing]
        if existing:
            cur = distinct_map.setdefault(props["element_id"], [])
            for item in existing:
                if item not in cur:
                    cur.append(item)
        stored_evidence = _distinct_fingerprints(props)
        if stored_evidence:
            merged_evidence = evidence_map.setdefault(
                props["element_id"], {}
            )
            for other_id, fingerprint in stored_evidence.items():
                merged_evidence.setdefault(other_id, fingerprint)
    for node_id, others in distinct_map.items():
        try:
            _req("PUT", f"/sketches/{sketch_id}/nodes/edit", {
                "nodeId": node_id, "updates": {"nodeProperties": {
                    "distinct_from": sorted(set(others)),
                    "distinct_evidence": json.dumps(
                        evidence_map.get(node_id) or {}
                    ),
                    "collected_at": _now_iso(),
                }},
            })
        except Exception as distinct_exc:  # noqa: BLE001
            operation_warnings.append({
                "operation": "record_distinct_pair",
                "node_id": node_id,
                "error": str(distinct_exc),
            })

    status = (
        "partial_failure" if operation_warnings
        else "review_required" if outcome["flagged"]
        else "success"
    )
    return {
        "status": status,
        "merge_operation_id": merge_operation_id,
        "merges": applied,
        "flagged": outcome["flagged"],
        "distinct": outcome["distinct"],
        "reviewed": outcome["reviewed"],
        "warnings": operation_warnings,
        "error": None,
    }


_STRIP_UPDATE_FIELDS = {
    "element_id", "id", "node_type", "nodeType", "nodeLabel",
    "node_label", "sketch_id", "node_uuid",
}


def _apply_merge_pair(
    req,
    sketch_id: str,
    canon: Dict[str, Any],
    dup: Dict[str, Any],
    edges: List[Dict[str, Any]],
    existing_edges: set,
    merge_operation_id: str,
) -> List[Dict[str, str]]:
    """Apply one merge through the core merge execution endpoint.

    The core service transfers everything before removing the
    duplicate: merged properties (computed here, where nickname
    and partial-identifier rules live), relationships with their
    properties, observations, subject designations, collection
    memberships, and classifications. The duplicate node is then
    soft-deleted and snapshotted in the execution report.

    Returns operation warnings (empty on full success).
    """
    merged_props, _changed = merge_properties(canon, dup)
    clean_props = {
        k: v for k, v in merged_props.items()
        if k not in _STRIP_UPDATE_FIELDS and v is not None
    }
    result = req("POST", f"/sketches/{sketch_id}/merge-nodes", {
        "canonical_uuid": canon.get("node_uuid"),
        "duplicate_uuid": dup.get("node_uuid"),
        "merged_properties": clean_props,
    })
    warnings: List[Dict[str, str]] = []
    for warning in (result or {}).get("warnings") or []:
        if isinstance(warning, dict):
            warnings.append({
                "operation": str(warning.get("operation") or "merge"),
                "node_id": dup.get("element_id") or "",
                "error": str(warning.get("error") or warning),
            })
        else:
            warnings.append({
                "operation": "merge",
                "node_id": dup.get("element_id") or "",
                "error": str(warning),
            })
    status = str((result or {}).get("status") or "")
    if status == "failed" and not warnings:
        warnings.append({
            "operation": "merge",
            "node_id": dup.get("element_id") or "",
            "error": "core merge execution failed",
        })
    return warnings


def _identifying_score(props: Dict[str, Any]) -> int:
    """Identifying-data richness for canonical selection.

    Counts list-valued identifiers too (phones/emails live in
    lists on real nodes; counting only singular props made
    rich nodes score as empty and lose canonical selection).
    """
    score = sum(
        1
        for k in (
            "birth_date", "birth_year", "phone", "email",
            "place_of_residence", "current_address", "age",
            "legal_name", "photo_url",
        )
        if props.get(k)
    )
    score += min(len(_get_phones(props)), 3)
    score += min(len(_get_emails(props)), 3)
    score += min(len(_get_addresses(props)), 3)
    return score


def execute_merge_candidate(
    sketch_id: str,
    node_a_uuid: str,
    node_b_uuid: str,
    api_base: str,
    auth_token: str,
) -> Dict[str, Any]:
    """Execute one investigator-approved merge candidate.

    Fetches the graph, picks the canonical node (an authorized
    node survives over a restricted duplicate; otherwise more
    identifying data wins), applies the merge through the core
    merge endpoint, then reconciles: re-reads the graph and
    verifies the duplicate node is gone and the canonical
    inherited the duplicate's relationships. Returns a report
    whose status is "success", "partial_failure", or "failed".
    """
    import urllib.error
    import urllib.request

    headers = {"Authorization": f"Bearer {auth_token}",
               "Content-Type": "application/json"}

    def _req(method: str, path: str, body: Optional[Dict[str, Any]] = None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            api_base + path, data=data, method=method, headers=headers
        )
        with urllib.request.urlopen(request, timeout=60) as resp:
            return json.load(resp)

    merge_operation_id = f"merge-{uuid.uuid4().hex[:12]}"
    try:
        graph = _req("GET", f"/sketches/{sketch_id}/graph")
    except urllib.error.HTTPError as exc:
        code = (
            "investigation_access_denied" if exc.code == 403
            else f"http_{exc.code}"
        )
        return {"status": "failed", "merge_operation_id": merge_operation_id,
                "error_code": code,
                "warnings": [f"failed to fetch graph: {exc}"]}
    except Exception as exc:  # noqa: BLE001
        return {"status": "failed", "merge_operation_id": merge_operation_id,
                "warnings": [f"failed to fetch graph: {exc}"]}
    nodes = graph.get("nds", []) or []
    edges = graph.get("rls", []) or []
    by_uuid: Dict[str, Dict[str, Any]] = {}
    for node in nodes:
        props = _node_props(node)
        if props.get("node_uuid"):
            by_uuid[props["node_uuid"]] = props
    a = by_uuid.get(node_a_uuid)
    b = by_uuid.get(node_b_uuid)
    if a is None or b is None:
        return {"status": "failed", "merge_operation_id": merge_operation_id,
                "warnings": ["candidate node no longer exists in sketch"]}
    if _already_merged(a) or _already_merged(b):
        return {"status": "failed", "merge_operation_id": merge_operation_id,
                "warnings": ["one candidate node is already merged"]}

    # Canonical: an authorized node always survives over a
    # restricted duplicate; otherwise more identifying data wins.
    authorized_ids = {
        p["element_id"] for p in (a, b) if _is_merge_authorized(p)
    }
    _canon_id, _dup_id, canon, dup = _pick_canonical(
        a["element_id"], b["element_id"], a, b, authorized_ids
    )
    existing_edges = {
        (e.get("source"), e.get("target"), _edge_type(e)) for e in edges
    }
    try:
        warnings = _apply_merge_pair(
            _req, sketch_id, canon, dup, edges, existing_edges, merge_operation_id
        )
    except Exception as exc:  # noqa: BLE001
        return {"status": "failed", "merge_operation_id": merge_operation_id,
                "warnings": [f"merge application failed: {exc}"]}

    # --- Reconciliation: verify the graph now reflects the merge ---
    reconciliation: Dict[str, Any] = {}
    try:
        after = _req("GET", f"/sketches/{sketch_id}/graph")
        after_nodes = {
            _node_props(n).get("node_uuid"): _node_props(n)
            for n in after.get("nds", []) or []
        }
        after_edges = after.get("rls", []) or []
        # The duplicate node must be gone from the graph.
        reconciliation["duplicate_removed"] = (
            dup.get("node_uuid") not in after_nodes
        )
        reconciliation["canonical_present"] = (
            canon.get("node_uuid") in after_nodes
        )
        canon_edge_keys = {
            (e.get("source"), e.get("target"), _edge_type(e)) for e in after_edges
        }
        missing = []
        for e in edges:
            src, tgt, etype = e.get("source"), e.get("target"), _edge_type(e)
            if etype in ("MERGED_INTO", "NEEDS_REVIEW"):
                continue
            if src == dup["element_id"] and tgt != canon["element_id"]:
                if (canon["element_id"], tgt, etype) not in canon_edge_keys:
                    missing.append(etype)
            elif tgt == dup["element_id"] and src != canon["element_id"]:
                if (src, canon["element_id"], etype) not in canon_edge_keys:
                    missing.append(etype)
        reconciliation["inherited_edges_missing"] = missing
        if missing or not reconciliation["duplicate_removed"] \
                or not reconciliation["canonical_present"]:
            warnings.append({
                "operation": "reconciliation",
                "node_id": dup["element_id"],
                "error": f"post-merge verification incomplete: {reconciliation}",
            })
    except Exception as exc:  # noqa: BLE001
        warnings.append({
            "operation": "reconciliation",
            "node_id": dup["element_id"],
            "error": f"reconciliation read failed: {exc}",
        })

    return {
        "status": "partial_failure" if warnings else "success",
        "merge_operation_id": merge_operation_id,
        "canonical_id": canon["element_id"],
        "duplicate_id": dup["element_id"],
        "canonical_uuid": canon.get("node_uuid") or "",
        "duplicate_uuid": dup.get("node_uuid") or "",
        "warnings": warnings,
        "reconciliation": reconciliation,
    }
