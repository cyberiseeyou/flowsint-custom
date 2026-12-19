"""Investigation review: contradictions, next steps, relationship
suggestions, and the unified review queue.

Everything here is deterministic and evidence-backed: contradictions
come from observation records and shared-identifier graph structure,
suggestions cite the shared identifier that produced them, and
accepting a suggestion creates a *proposed* classification — never a
verified fact.
"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import (
    ActivityKind,
    ActivityStatus,
    AuditActorType,
    ClassificationKind,
    MergeCandidateStatus,
    SuggestionStatus,
    VerificationStatus,
)
from ..graph.types import node_props_dict
from ..custom_type_projection import project_serialized_entity
from ..repositories import (
    CollectionSuggestionRepository,
    ContradictionReviewRepository,
    EnrichmentJobRepository,
    MergeCandidateRepository,
    ObservationRepository,
    PrimarySubjectRepository,
    SketchRepository,
    SuggestionReviewRepository,
)
from .activity_service import record_activity
from .audit_service import AuditService
from .collection_base import SketchScopedService
from .enrichment_phasing import (
    ENTITY_TOOL_ORDER,
    MIN_FACTS_FOR_SYNTHESIS,
    PERSON_TOOL_ORDER,
    PROMOTION_LINK_THRESHOLD,
    address_relevance,
    enrich_title,
    link_strength,
    phase_label,
    rank_people,
    tool_order_index,
)
from .exceptions import NotFoundError, ValidationError
from .marriage_linking import (
    extract_marriage_links,
    marriage_evidence_for_pair,
    marriage_linked_pairs,
)

_IDENTIFIER_TYPES = {"phone", "email", "location", "username", "website"}

# Identifier types whose sharing never justifies a direct
# person-to-person edge: the connection is modeled through the
# identifier node itself (each person links to the Phone/Email,
# and the shared node shows the link). Locations are different —
# co-residence can justify a relationship suggestion.
_SHARED_IDENTIFIER_TYPES = {"phone", "email", "username", "website"}

# Months of phone-tenure separation beyond which two holders are
# sequential (number reuse), not connected. Mirrors the enricher
# temporal-relevance rule.
_PHONE_OVERLAP_WINDOW_MONTHS = 12

_RELATIONSHIP_LABEL_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,39}$")


def suggestion_key(kind: str, *parts: str) -> str:
    """Stable key for one review suggestion.

    Args:
        kind: Suggestion kind ("relationship" or
            "shared_identifier").
        parts: Identifying components (node/identifier uuids),
            order-insensitive within the caller's normalization.

    Returns:
        16-char sha1 hex key persisted with investigator decisions.
    """
    raw = "|".join([kind, *parts])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _month_index(value: Any) -> Optional[int]:
    """Month-precision index for a date-ish value, or None.

    Args:
        value: "YYYY-MM", "YYYY", or an ISO date/datetime string.

    Returns:
        ``year * 12 + (month - 1)``, or None when unparseable.
    """
    if value is None:
        return None
    text = str(value).strip()
    match = re.match(r"^(\d{4})(?:-(\d{1,2}))?", text)
    if not match:
        return None
    year = int(match.group(1))
    month = int(match.group(2) or 1)
    if not 1 <= month <= 12:
        return None
    return year * 12 + (month - 1)


def _month_label(index: Optional[int]) -> str:
    """Render a month index back as YYYY-MM ("" for None)."""
    if index is None:
        return ""
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def _edge_period(props: Dict[str, Any]) -> Tuple[Optional[int], Optional[int]]:
    """Residence period (start, end) month indexes from edge props.

    Args:
        props: LIVED_AT/LIVES_AT edge properties (valid_from,
            valid_until, is_current).

    Returns:
        (start, end) month indexes; end is None for current/open
        residences, start is None when unreported.
    """
    start = _month_index(props.get("valid_from"))
    if props.get("is_current") in (True, "true", "True", 1):
        return start, None
    return start, _month_index(props.get("valid_until"))


def _periods_verdict(
    a: Tuple[Optional[int], Optional[int]],
    b: Tuple[Optional[int], Optional[int]],
) -> str:
    """Overlap verdict for two residence periods.

    Disjointness must be proven: unknown bounds yield "unknown",
    never a false "no_overlap".

    Args:
        a: (start, end) month indexes; None end = open (present).
        b: Same.

    Returns:
        "overlap", "no_overlap", or "unknown".
    """
    a_start, a_end = a
    b_start, b_end = b
    if a_end is not None and b_start is not None and a_end < b_start:
        return "no_overlap"
    if b_end is not None and a_start is not None and b_end < a_start:
        return "no_overlap"
    if a_start is not None and b_start is not None:
        return "overlap"
    return "unknown"


def _phone_tenure_verdict(a_last: Any, b_last: Any) -> str:
    """Verdict from two holders' last-reported months.

    Args:
        a_last: Last-reported value for holder A.
        b_last: Last-reported value for holder B.

    Returns:
        "overlap" when the reports fall within the overlap
        window, "no_overlap" when clearly sequential, else
        "unknown".
    """
    a_idx, b_idx = _month_index(a_last), _month_index(b_last)
    if a_idx is None or b_idx is None:
        return "unknown"
    if abs(a_idx - b_idx) <= _PHONE_OVERLAP_WINDOW_MONTHS:
        return "overlap"
    return "no_overlap"


def _surname(label: str) -> str:
    """Canonical surname (last name token) from a person label."""
    tokens = [t for t in re.split(r"[^A-Za-z'-]+", label or "") if t]
    return tokens[-1].lower() if tokens else ""


def _labels_agree(a_label: str, b_label: str) -> bool:
    """Whether two person labels name-agree (likely same person).

    Nickname-aware first+last agreement via the contradiction
    canonicalizer: "Kenny Ingram" and "Kenneth R Ingram" agree.
    Duplicate nodes of one person belong to merge review, not to
    relationship/shared-identifier suggestions.
    """
    a = _canonical_name("full_name", a_label or "")
    b = _canonical_name("full_name", b_label or "")
    return bool(a and b and a == b)


def _person_canonical_names(
    props: Dict[str, Any], label: str
) -> Set[str]:
    """Canonical first+last forms of every name a person carries.

    Covers the display label plus full/legal/preferred names and
    aliases, so a court-record legal name agrees with a nickname
    display name. Single-token names are dropped: a surname alone
    never establishes that two nodes are one person.
    """
    raw: List[str] = [label or ""]
    for key in ("full_name", "legal_name", "preferred_name"):
        value = props.get(key)
        if value:
            raw.append(str(value))
    raw.extend(str(a) for a in _prop_list(props.get("aliases")))
    names: Set[str] = set()
    for value in raw:
        canon = _canonical_name("full_name", value)
        if canon and " " in canon:
            names.add(canon)
    return names


def _persons_name_agree(
    props_a: Dict[str, Any], label_a: str,
    props_b: Dict[str, Any], label_b: str,
) -> bool:
    """Whether two person nodes plausibly name the same person.

    True only on nickname-aware first+last agreement across any
    of their name fields. Different first names (Roberta vs
    Britney Labaume) mean two different people even when the
    surname matches — family, not an identity conflict.
    """
    names_a = _person_canonical_names(props_a, label_a)
    names_b = _person_canonical_names(props_b, label_b)
    return bool(names_a and names_b and names_a & names_b)


def _birth_year_gap(
    props_a: Dict[str, Any], props_b: Dict[str, Any]
) -> Optional[int]:
    """Absolute birth-year difference, or None when unknowable.

    Falls back to reported ages when a birth date is missing
    (age differences are year differences at collection time).
    """
    year_a, _ = _birth_parts(str(props_a.get("birth_date") or ""))
    year_b, _ = _birth_parts(str(props_b.get("birth_date") or ""))
    if year_a is not None and year_b is not None:
        return abs(year_a - year_b)
    try:
        age_a = int(props_a.get("age"))
        age_b = int(props_b.get("age"))
    except (TypeError, ValueError):
        return None
    return abs(age_a - age_b)


def _node_props(node) -> Dict[str, Any]:
    props = node_props_dict(node)
    # Custom types extending Individual carry person facts under
    # custom field names (dob, cell); project semantically mapped
    # fields onto the canonical Individual fields so name/birth/
    # identifier logic reads them. Additive: canonical values
    # already present always win.
    if str(props.get("custom_base_type") or "").strip().lower() == "individual":
        props = project_serialized_entity(props)
    props.setdefault("full_name", node.nodeLabel)
    return props


# --- Next-step helpers --------------------------------------------------

_AUTHORIZED_ROLES = ("primary_subject", "family_member")
_SUCCESS_STATUSES = ("succeeded", "completed")
_ACTIVE_STATUSES = ("queued", "running")
_MAX_NEXT_STEPS = 40
_MAX_FAILED_JOB_STEPS = 5
_OLDER_BIRTH_YEAR = 1975

# Step titles use the entity-centric "Enrich {entity} — {purpose}"
# frame from enrichment_phasing.enrich_title (Mat, 2026-12-02).


def _parse_json_prop(value: Any) -> Any:
    """Parse a JSON-string node prop; pass through non-strings."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _step_id(kind: str, key: str, enricher: Optional[str]) -> str:
    """Return the stable 12-character id for a next step.

    Args:
        kind: Step kind, e.g. ``run_enricher``.
        key: Node uuid the step targets (the job id for retry steps,
            empty for sketch-wide steps).
        enricher: Registry enricher name, when applicable.

    Returns:
        First 12 hex characters of sha1(kind + key + enricher).
    """
    material = f"{kind}|{key}|{enricher or ''}"
    return hashlib.sha1(material.encode("utf-8")).hexdigest()[:12]


def contradiction_key(contradiction: Dict[str, Any]) -> str:
    """Return the stable key identifying one contradiction.

    The key survives recomputation: it depends only on the node(s)
    and property involved, never on the conflicting values, so a
    persisted review stays attached as evidence accumulates.

    Args:
        contradiction: A contradiction dict from
            ``find_contradictions``.

    Returns:
        First 16 hex characters of sha1 over the canonical string
        (``cv:{node_uuid}:{property}`` for conflicting values,
        ``ic:{min_uuid}:{max_uuid}`` for identity conflicts).
    """
    if contradiction.get("kind") == "identity_conflict":
        pair = sorted([
            str(contradiction.get("node_a_uuid") or ""),
            str(contradiction.get("node_b_uuid") or ""),
        ])
        material = f"ic:{pair[0]}:{pair[1]}"
    else:
        material = (
            f"cv:{contradiction.get('node_uuid') or ''}"
            f":{contradiction.get('property') or ''}"
        )
    return hashlib.sha1(material.encode("utf-8")).hexdigest()[:16]


# --- Contradiction AI review -------------------------------------------

_VERDICTS = ("accept_value", "ambiguous", "same_person", "different_people")
_RECOMMENDED_ACTIONS = (
    "accept_value",
    "propose_merge",
    "mark_distinct",
    "run_enricher",
    "investigator_decision",
)
_RESOLVE_ACTIONS = ("accept_value", "propose_merge", "mark_distinct")
_MAX_FACT_OBSERVATIONS = 12
_MAX_FACT_SAMPLES = 5
_MAX_LLM_FACT_CHARS = 12000
_AI_UNAVAILABLE_NOTE = "AI narrative unavailable; deterministic review shown."

_REVIEW_SYSTEM_PROMPT = (
    "You review contradictions in an OSINT investigation graph. Use ONLY "
    "the facts provided; never invent values, names, dates, or sources. "
    "Respond with a single JSON object and nothing else, with keys: "
    "verdict (one of accept_value, ambiguous, same_person, "
    "different_people), recommended_value (string or null; for "
    "accept_value it MUST be copied verbatim from the conflicting "
    "values), confidence (number 0..1), reasoning (string citing the "
    "specific facts that decide it), recommended_action (one of "
    "accept_value, propose_merge, mark_distinct, run_enricher, "
    "investigator_decision), suggested_enricher (enricher name or "
    "null). For conflicting_values contradictions, verdict is "
    "accept_value only when the evidence clearly favors one value; "
    "otherwise ambiguous. For identity_conflict contradictions, "
    "the two nodes already name-agree (same or nickname-variant "
    "name) but their birth data disagrees. verdict is same_person "
    "when the birth gap is small enough to be a source error, "
    "different_people when the birth years are far apart "
    "(namesakes, often parent and child), and ambiguous in "
    "between. Shared phones, emails, or addresses can be "
    "household sharing — they do not by themselves prove two "
    "people are the same person. "
    "MARRIAGE-LICENSE RULE: when the facts include "
    "marriage_evidence, a license naming applicant X (maiden "
    "surname) and spouse Y is STRONG identity evidence that "
    "'First X-surname' and 'First Y-surname' are the SAME "
    "person before and after marriage. A surname difference "
    "explained by the license is expected after marriage and "
    "is NOT evidence of two people; do not return "
    "different_people for the surname change alone. Weigh the "
    "license against any birth-date conflict (a license can "
    "belong to a namesake): with corroborators aligning and "
    "only a small birth gap, verdict is same_person; with a "
    "large birth gap, verdict is ambiguous for the "
    "investigator, not different_people."
)


def _value_text(value: Any) -> str:
    """Return the observation-style text form of a property value.

    Args:
        value: Raw graph property value.

    Returns:
        "" for None, the string itself for strings, JSON for
        collections, and ``str(value)`` for other scalars — matching
        how observation ``value_text`` is compared.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, dict)):
        return json.dumps(value, sort_keys=True, default=str)
    return str(value)


# --- Contradiction value normalization -----------------------------------
#
# Two sources reporting the same fact in different formats are not in
# conflict: "2125 N 26th St" vs "2125 N 26th Street, Terre Haute, US"
# is one address; Kenny vs Kenneth is one name; a person simply has
# several aliases, phones, and past addresses. Contradiction
# detection therefore compares canonical forms, and set-valued
# properties never contradict (their values union).

# Properties whose values accumulate rather than compete.
MULTI_VALUE_PROPERTIES = frozenset({
    "aliases", "phones", "emails", "phone_numbers", "email_addresses",
    "previous_addresses", "addresses", "social_media_profiles",
    "partial_phones", "partial_emails", "completed_partials",
    "phone_prefixes_partial", "masked_emails_partial", "sources",
    "children_names", "parents_names", "keywords", "tags",
})

# Derived or time-varying properties: differences reflect collection
# timing, not conflicting facts (age derives from birth_date, which
# is the stable value that can genuinely conflict).
NON_CONTRADICTING_PROPERTIES = frozenset({
    "age",
    # Enricher annotations, not identity facts: successive runs
    # legitimately restate them with better evidence.
    "temporal_relevance",
    "temporal_basis",
    "holder_kind",
    "identity_verification",
    "collected_at",
    "needs_review",
    "review_reason",
    # Merge bookkeeping: provenance records, not identity facts.
    "merged_from",
    "merge_sources",
    "merge_operation_id",
    "merged_into",
    "status",
    "distinct_from",
    # Derived counts restated by each collection run; a changed
    # count means collection improved, not that sources disagree
    # about who the person is.
    "photo_count",
})

_ADDRESS_PROPERTIES = frozenset({
    "current_address", "address", "place_of_residence", "residence",
    "location", "home_address", "mailing_address",
})

# Address components describe one of a person's several addresses
# (current or past), so on an Individual they accumulate like the
# addresses themselves and never contradict. On a Location node
# they describe that one address, where two different non-empty
# values are a genuine source disagreement.
_ADDRESS_COMPONENT_PROPERTIES = frozenset({
    "zip", "zipcode", "postal_code", "city", "state", "county",
    "street", "street_address", "address_line", "address_line_1",
    "address_line_2", "unit", "apartment",
})

# Property names that carry address data on a person node.
_PERSON_ADDRESS_PROPERTIES = _ADDRESS_PROPERTIES | _ADDRESS_COMPONENT_PROPERTIES

_NAME_PROPERTIES = frozenset({
    "full_name", "name", "first_name", "last_name", "middle_name",
    "maiden_name", "legal_name", "preferred_name",
})

# Nickname -> formal first name (mirrors enrichers/osint_common.py;
# core cannot import the enricher package, so the map is duplicated
# here — keep the two in sync when adding entries).
_NICKNAME_TO_FORMAL = {
    "kenny": "kenneth", "ken": "kenneth", "bill": "william",
    "will": "william", "willie": "william", "bob": "robert",
    "rob": "robert", "bobby": "robert", "rick": "richard",
    "dick": "richard", "rich": "richard", "jim": "james",
    "jimmy": "james", "jamie": "james", "joe": "joseph",
    "joey": "joseph", "mike": "michael", "mick": "michael",
    "mickey": "michael", "tom": "thomas", "tommy": "thomas",
    "dave": "david", "davey": "david", "steve": "steven",
    "stephen": "steven", "chris": "christopher", "topher": "christopher",
    "dan": "daniel", "danny": "daniel", "matt": "matthew",
    "mat": "matthew", "andy": "andrew", "drew": "andrew",
    "tony": "anthony", "ant": "anthony", "ed": "edward",
    "eddie": "edward", "ted": "edward", "ned": "edward",
    "fred": "frederick", "freddie": "frederick", "al": "albert",
    "bert": "albert", "charlie": "charles", "chuck": "charles",
    "chas": "charles", "sam": "samuel", "sammy": "samuel",
    "ben": "benjamin", "benny": "benjamin", "jake": "jacob",
    "josh": "joshua", "zach": "zachary", "zack": "zachary",
    "nick": "nicholas", "nicky": "nicholas", "alex": "alexander",
    "alec": "alexander", "pat": "patrick", "paddy": "patrick",
    "larry": "lawrence", "law": "lawrence", "jerry": "gerald",
    "gerry": "gerald", "terry": "terence", "ray": "raymond",
    "ron": "ronald", "ronnie": "ronald", "don": "donald",
    "donnie": "donald", "donny": "donald", "gary": "garry",
    "jeff": "jeffrey", "geoff": "jeffrey", "greg": "gregory",
    "tim": "timothy", "timmy": "timothy", "jon": "jonathan",
    "johnny": "john", "jack": "john", "hank": "henry",
    "harry": "henry", "lars": "larry", "walt": "walter",
    "wally": "walter", "art": "arthur", "arth": "arthur",
    "liz": "elizabeth", "beth": "elizabeth", "betty": "elizabeth",
    "eliza": "elizabeth", "kate": "katherine", "kathy": "katherine",
    "katie": "katherine", "kat": "katherine", "cathy": "catherine",
    "sue": "susan", "susie": "susan", "suzy": "susan",
    "peggy": "margaret", "maggie": "margaret", "marge": "margaret",
    "jen": "jennifer", "jenny": "jennifer", "jenn": "jennifer",
    "jess": "jessica", "jessie": "jessica", "becky": "rebecca",
    "becca": "rebecca", "vicky": "victoria", "vicki": "victoria",
    "tori": "victoria", "deb": "deborah", "debbie": "deborah",
    "kim": "kimberly", "kimmy": "kimberly", "cindy": "cynthia",
    "sandy": "sandra", "sandi": "sandra", "pam": "pamela",
    "barb": "barbara", "barbie": "barbara", "connie": "constance",
    "char": "charlene", "charly": "charlene", "fay": "faye",
    "gail": "abigail", "abby": "abigail", "mandy": "amanda",
    "missy": "melissa", "mel": "melissa", "angie": "angela",
    "ang": "angela", "racheal": "rachel", "rach": "rachel",
    "michelle": "michel", "shelly": "michelle", "shelley": "michelle",
}

_STREET_SUFFIXES = {
    "st": "street", "street": "street", "str": "street",
    "ave": "avenue", "avenue": "avenue", "av": "avenue",
    "blvd": "boulevard", "boulevard": "boulevard",
    "rd": "road", "road": "road", "dr": "drive", "drive": "drive",
    "ln": "lane", "lane": "lane", "ct": "court", "court": "court",
    "pl": "place", "place": "place", "cir": "circle",
    "circle": "circle", "hwy": "highway", "highway": "highway",
    "trl": "trail", "trail": "trail", "pkwy": "parkway",
    "parkway": "parkway", "sq": "square", "square": "square",
    "ter": "terrace", "terrace": "terrace", "trlr": "trailer",
    "trlr.": "trailer", "trl": "trail",
}

_DIRECTIONALS = {
    "n": "north", "north": "north", "s": "south", "south": "south",
    "e": "east", "east": "east", "w": "west", "west": "west",
    "ne": "northeast", "northeast": "northeast", "nw": "northwest",
    "northwest": "northwest", "se": "southeast",
    "southeast": "southeast", "sw": "southwest",
    "southwest": "southwest",
}

_UNIT_WORDS = {"apt", "apartment", "ste", "suite", "unit", "no", "number"}


def _canonical_address_text(text: str) -> str:
    """Canonical form of a free-text address for comparison."""
    cleaned = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())
    tokens = []
    for token in cleaned.split():
        if token in ("us", "usa", "united", "states"):
            continue
        token = _STREET_SUFFIXES.get(token, token)
        token = _DIRECTIONALS.get(token, token)
        if token in _UNIT_WORDS:
            token = "unit"
        tokens.append(token)
    # ZIP+4 and ZIP5 are the same address.
    tokens = [
        t[:5] if re.fullmatch(r"\d{9}", t) else t for t in tokens
    ]
    return " ".join(tokens)


def _canonical_address(value_text: str, value_json: Any) -> str:
    """Canonical address from a dict value or free text."""
    data = value_json
    if not isinstance(data, dict):
        try:
            parsed = json.loads(value_text or "")
            data = parsed if isinstance(parsed, dict) else None
        except (json.JSONDecodeError, TypeError):
            data = None
    if isinstance(data, dict):
        parts = [
            str(data.get("street") or data.get("address") or ""),
            str(data.get("city") or ""),
            str(data.get("state") or ""),
            str(data.get("zip") or data.get("zipcode") or "")[:5],
        ]
        return _canonical_address_text(" ".join(p for p in parts if p))
    return _canonical_address_text(value_text or "")


def _formal_first(first: str) -> str:
    """Formal form of a first name (itself when not a nickname)."""
    return _NICKNAME_TO_FORMAL.get(first, first)


def _canonical_name(prop: str, value_text: str) -> str:
    """Canonical name: nickname variants and initials agree."""
    tokens = re.findall(r"[a-z]+", (value_text or "").lower())
    if not tokens:
        return (value_text or "").strip().lower()
    if prop == "first_name":
        return _formal_first(tokens[0])
    if prop == "middle_name":
        return tokens[0][:1]
    if prop in ("last_name", "maiden_name"):
        return tokens[-1]
    if len(tokens) == 1:
        return _formal_first(tokens[0])
    return f"{_formal_first(tokens[0])} {tokens[-1]}"


def _birth_parts(value_text: str) -> Tuple[Optional[int], Optional[int]]:
    """(year, month) from a birth-date value at its own precision."""
    text = (value_text or "").strip()
    m = re.match(r"^(\d{4})(?:-(\d{1,2}))?", text)
    if m:
        month = int(m.group(2)) if m.group(2) else None
        return int(m.group(1)), month
    m = re.search(r"\b(19|20)\d{2}\b", text)
    if m:
        return int(m.group(0)), None
    return None, None


def _birth_values_conflict(values: List[str]) -> bool:
    """True when birth-date values genuinely disagree.

    Precision differences are not conflicts: "1991" and "1991-08"
    are compatible; "1991-08" and "1991-09" are not.
    """
    parts = [_birth_parts(v) for v in values]
    parts = [(y, m) for y, m in parts if y is not None]
    if len(parts) < 2:
        return False
    years = {y for y, _m in parts}
    if len(years) > 1:
        return True
    months = {m for _y, m in parts if m is not None}
    return len(months) > 1


def _canonical_value(prop: str, value_text: str, value_json: Any = None) -> str:
    """Canonical comparison form of one observed property value."""
    if prop in _ADDRESS_PROPERTIES:
        return _canonical_address(value_text, value_json)
    if prop in _NAME_PROPERTIES:
        return _canonical_name(prop, value_text)
    if prop in ("number", "phone", "phone_number"):
        return re.sub(r"\D", "", value_text or "")[-10:]
    if prop in ("email", "email_address"):
        return (value_text or "").strip().lower()
    if prop == "birth_date":
        year, month = _birth_parts(value_text)
        if year is None:
            return (value_text or "").strip().lower()
        return f"{year:04d}-{month:02d}" if month else f"{year:04d}"
    return re.sub(r"\s+", " ", (value_text or "").strip().lower())


def _is_json_list(value_text: str) -> bool:
    """True when the observed text is a JSON list (set semantics)."""
    text = (value_text or "").strip()
    if not text.startswith("["):
        return False
    try:
        return isinstance(json.loads(text), list)
    except (json.JSONDecodeError, TypeError):
        return False


def _iso_or_none(value: Any) -> Optional[str]:
    """Return an ISO timestamp string, or None.

    Args:
        value: Datetime-like value or anything else.

    Returns:
        ``value.isoformat()`` when available, the string itself
        for strings, else None.
    """
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _parse_iso(value: Any) -> Optional[datetime]:
    """Parse a datetime or ISO string into an aware datetime.

    Args:
        value: Datetime, ISO-8601 string, or anything else.

    Returns:
        A timezone-aware datetime (naive values read as UTC), or
        None when the value cannot be parsed.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _earliest_iso(*values: Any) -> Optional[str]:
    """Earliest parseable timestamp among values, as ISO, or None.

    Used for review-queue ``first_seen_at``: the moment the
    underlying evidence first existed (observation recorded, node
    collected), so the UI can age queue items honestly instead of
    stamping them with read time.

    Args:
        values: Datetimes / ISO strings / junk to consider.

    Returns:
        ISO string of the earliest parseable value, else None.
    """
    parsed = [p for p in (_parse_iso(v) for v in values) if p is not None]
    if not parsed:
        return None
    return min(parsed).isoformat()


def _same_name_part(name_a: Any, name_b: Any, index: int) -> bool:
    """Whether two full names share the indexed name part.

    Args:
        name_a: First full name (may be None).
        name_b: Second full name (may be None).
        index: Token index (0 = first name, -1 = last name).

    Returns:
        True when both names have that token and they match
        case-insensitively.
    """
    parts_a = str(name_a or "").lower().split()
    parts_b = str(name_b or "").lower().split()
    if not parts_a or not parts_b:
        return False
    try:
        return parts_a[index] == parts_b[index]
    except IndexError:
        return False


def _llm_model_name() -> Optional[str]:
    """Return the configured LLM model name, when discoverable.

    Returns:
        The ``LLM_MODEL`` env value, else the provider default
        recorded by analysis generation's provider factory path;
        None when unknown.
    """
    import os

    return os.environ.get("LLM_MODEL") or None


def _facts_hash(facts: Dict[str, Any]) -> str:
    """Return a stable hash of a contradiction facts dict.

    Args:
        facts: Bounded facts assembled for one contradiction.

    Returns:
        First 16 hex characters of sha1 over canonical JSON.
    """
    material = json.dumps(facts, sort_keys=True, default=str)
    return hashlib.sha1(material.encode("utf-8")).hexdigest()[:16]


def _parse_llm_json(text: Any) -> Optional[Dict[str, Any]]:
    """Extract a JSON object from LLM output text.

    Args:
        text: Raw model output (may include code fences or prose).

    Returns:
        The parsed dict, or None when no JSON object parses.
    """
    if not text or not isinstance(text, str):
        return None
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            return None
        cleaned = cleaned[start:end + 1]
    try:
        parsed = json.loads(cleaned)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _sanitize_verdict(
    raw: Any, contradiction: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Validate and normalize a raw LLM verdict dict.

    Any structural problem downgrades the verdict to ``ambiguous``
    with an investigator decision rather than failing the review:
    unknown enums, a recommended value that is not one of the
    conflicting values, or a verdict that does not fit the
    contradiction kind.

    Args:
        raw: Parsed LLM JSON (or anything else).
        contradiction: The contradiction under review.

    Returns:
        A verdict dict with verdict, recommended_value, confidence,
        reasoning, recommended_action, and suggested_enricher; or
        None when ``raw`` is not a dict at all.
    """
    if not isinstance(raw, dict):
        return None
    kind = contradiction.get("kind")
    verdict = str(raw.get("verdict") or "").strip().lower()
    action = str(raw.get("recommended_action") or "").strip().lower()
    recommended_value = raw.get("recommended_value")
    if recommended_value is not None:
        recommended_value = str(recommended_value)
    try:
        confidence = float(raw.get("confidence"))
    except (TypeError, ValueError):
        confidence = 0.5
    confidence = max(0.0, min(1.0, confidence))
    reasoning = str(raw.get("reasoning") or "").strip()[:2000]
    suggested = raw.get("suggested_enricher")
    if suggested is not None:
        suggested = str(suggested).strip()
        if not re.fullmatch(r"[a-z][a-z0-9_]{2,60}", suggested) or "_to_" not in suggested:
            suggested = None

    def _ambiguous(reason: str) -> Dict[str, Any]:
        return {
            "verdict": "ambiguous",
            "recommended_value": None,
            "confidence": min(confidence, 0.5),
            "reasoning": (reasoning + " " + reason).strip()[:2000],
            "recommended_action": "investigator_decision",
            "suggested_enricher": None,
        }

    if verdict not in _VERDICTS:
        return _ambiguous(f"Model returned unknown verdict {verdict!r}.")
    if action not in _RECOMMENDED_ACTIONS:
        action = "investigator_decision"

    if kind == "conflicting_values":
        values = [
            str(v.get("value") or "")
            for v in contradiction.get("values") or []
        ]
        if verdict in ("same_person", "different_people"):
            return _ambiguous(
                "Identity verdict does not apply to a value conflict."
            )
        if verdict == "accept_value":
            if recommended_value not in values:
                return _ambiguous(
                    "Recommended value is not one of the conflicting "
                    "values, so no value can be accepted on this review."
                )
            action = "accept_value"
        else:
            recommended_value = None
            if action == "accept_value":
                action = "investigator_decision"
    else:  # identity_conflict
        if verdict == "accept_value":
            return _ambiguous(
                "Value acceptance does not apply to an identity conflict."
            )
        recommended_value = None
        if verdict == "same_person" and action not in (
            "propose_merge", "run_enricher", "investigator_decision",
        ):
            action = "propose_merge"
        if verdict == "different_people" and action not in (
            "mark_distinct", "run_enricher", "investigator_decision",
        ):
            action = "mark_distinct"
        if verdict == "ambiguous" and action in (
            "propose_merge", "mark_distinct", "accept_value",
        ):
            action = "investigator_decision"

    if action != "run_enricher":
        suggested = None
    return {
        "verdict": verdict,
        "recommended_value": recommended_value,
        "confidence": confidence,
        "reasoning": reasoning or "No reasoning returned by the model.",
        "recommended_action": action,
        "suggested_enricher": suggested,
    }


def _deterministic_verdict(
    contradiction: Dict[str, Any], facts: Dict[str, Any]
) -> Dict[str, Any]:
    """Build a verdict without the LLM, from facts alone.

    Conflicting values: the value backed by the most distinct
    sources wins, with latest collection time breaking ties; a full
    tie stays ambiguous. Identity conflicts stay ambiguous, with
    reasoning citing the conflict flags.

    Args:
        contradiction: The contradiction under review.
        facts: Facts assembled by ``_contradiction_facts``.

    Returns:
        A verdict dict in the sanitized shape, plus a ``note``
        marking it as the deterministic fallback.
    """
    if contradiction.get("kind") == "conflicting_values":
        ranked = []
        for entry in facts.get("values") or []:
            observations = entry.get("observations") or []
            sources = {
                str(o.get("source") or "") for o in observations
                if o.get("source")
            }
            latest = max(
                (str(o.get("collected_at") or "") for o in observations),
                default="",
            )
            ranked.append((len(sources), latest, str(entry.get("value") or "")))
        ranked.sort(reverse=True)
        if len(ranked) >= 2 and ranked[0][:2] == ranked[1][:2]:
            return {
                "verdict": "ambiguous",
                "recommended_value": None,
                "confidence": 0.4,
                "reasoning": (
                    "Values are tied on source count and recency; the "
                    "evidence does not favor one value."
                ),
                "recommended_action": "investigator_decision",
                "suggested_enricher": None,
                "note": _AI_UNAVAILABLE_NOTE,
            }
        if ranked:
            top_sources, _latest, top_value = ranked[0]
            return {
                "verdict": "accept_value",
                "recommended_value": top_value,
                "confidence": 0.6,
                "reasoning": (
                    f"'{top_value}' is backed by {top_sources} distinct "
                    "source(s), more than any competing value."
                ),
                "recommended_action": "accept_value",
                "suggested_enricher": None,
                "note": _AI_UNAVAILABLE_NOTE,
            }
        return {
            "verdict": "ambiguous",
            "recommended_value": None,
            "confidence": 0.3,
            "reasoning": "No observation evidence is available to rank values.",
            "recommended_action": "investigator_decision",
            "suggested_enricher": None,
            "note": _AI_UNAVAILABLE_NOTE,
        }

    shared = facts.get("shared_identifiers") or []
    shared_text = ", ".join(
        f"{s.get('type')} {s.get('label')}" for s in shared
    ) or "a shared identifier"
    gap = contradiction.get("birth_year_gap")
    marriage_evidence = facts.get("marriage_evidence") or contradiction.get(
        "marriage_evidence"
    )
    if marriage_evidence:
        license_label = marriage_evidence.get("license_label") or "marriage license"
        corroborators = marriage_evidence.get("corroborators") or []
        if gap is None or gap < 10:
            return {
                "verdict": "same_person",
                "recommended_value": None,
                "confidence": 0.75,
                "reasoning": (
                    f"A marriage license ({license_label}) links the "
                    "maiden and married name forms — the surname "
                    "difference is a marriage name change, not two "
                    "people. Corroborators: "
                    + ("; ".join(corroborators) or "license + first-name agreement")
                    + ". The birth gap is small enough to be a source error."
                ),
                "recommended_action": "propose_merge",
                "suggested_enricher": None,
                "note": _AI_UNAVAILABLE_NOTE,
            }
        return {
            "verdict": "ambiguous",
            "recommended_value": None,
            "confidence": 0.45,
            "reasoning": (
                f"A marriage license ({license_label}) links the "
                f"maiden and married name forms, but the birth years "
                f"are {gap} years apart. The license could belong "
                "to a namesake, so the investigator must weigh the "
                "license against the birth data."
            ),
            "recommended_action": "investigator_decision",
            "suggested_enricher": None,
            "note": _AI_UNAVAILABLE_NOTE,
        }
    if gap is not None and gap >= 10:
        return {
            "verdict": "different_people",
            "recommended_value": None,
            "confidence": 0.85,
            "reasoning": (
                f"The names agree but the birth years are {gap} "
                "years apart; one person does not have two birth "
                "years a decade apart. These are namesakes (often "
                "parent and child) who share "
                f"{shared_text}."
            ),
            "recommended_action": "mark_distinct",
            "suggested_enricher": None,
            "note": _AI_UNAVAILABLE_NOTE,
        }
    gap_text = (
        f"birth years {gap} years apart" if gap is not None
        else "conflicting birth dates"
    )
    return {
        "verdict": "ambiguous",
        "recommended_value": None,
        "confidence": 0.4,
        "reasoning": (
            f"The names agree and the pair shares {shared_text}, "
            f"but shows {gap_text}. A small birth-date gap can be "
            "a source error for one person or two same-named "
            "relatives, so the evidence does not settle it."
        ),
        "recommended_action": "investigator_decision",
        "suggested_enricher": None,
        "note": _AI_UNAVAILABLE_NOTE,
    }


def _enum_value(value: Any) -> str:
    """Return an enum member's value, or a plain value as text.

    Args:
        value: Enum member or raw value from a model row.

    Returns:
        The comparable string value ("" for None).
    """
    return str(getattr(value, "value", value) or "")


def _node_type(node: Any) -> str:
    """Return a graph node's type, lowercased.

    Args:
        node: GraphNode (or test double) with a ``nodeType`` field.

    Returns:
        Lowercased node type, or "" when absent.
    """
    return str(getattr(node, "nodeType", "") or "").lower()


def _effective_node_type(node: Any) -> str:
    """Return a node's post-inheritance type, lowercased.

    Custom types extending a code base report the base type
    (from the ``custom_base_type`` prop stamp), so person logic
    treats Individual-derived nodes as persons.

    Args:
        node: GraphNode (or test double).

    Returns:
        Lowercase effective type name.
    """
    props = node_props_dict(node)
    stamped = str(props.get("custom_base_type") or "").strip().lower()
    return stamped or _node_type(node)


def _is_person_node(node: Any) -> bool:
    """True for Individuals and Individual-derived custom types.

    Args:
        node: GraphNode (or test double).

    Returns:
        True when the effective type is ``individual``.
    """
    return _effective_node_type(node) == "individual"


def _has_text(value: Any) -> bool:
    """Whether a property value carries usable content.

    Args:
        value: Raw property value (string, collection, or scalar).

    Returns:
        True for non-blank strings, non-empty collections, and
        truthy scalars. JSON-encoded empty collections ("[]", "{}")
        and blank strings count as absent.
    """
    if value is None:
        return False
    if isinstance(value, str):
        text = value.strip()
        return bool(text) and text not in ("[]", "{}")
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) > 0
    return bool(value)


def _prop_list(value: Any) -> List[Any]:
    """Normalize a list-like property to a list.

    Args:
        value: A list/tuple, a JSON-encoded list string, or anything
            else.

    Returns:
        The list items, or [] when the value is not list-like.
    """
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def _uncompleted_phone_partials(
    props: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Masked phone partials on a node that are not yet completed.

    Reads the canonical ``partial_phones`` prop (a JSON list of
    pattern dicts) plus the legacy ``phone_prefixes_partial`` raw
    list, and drops any partial whose pattern already appears in
    ``completed_partials``.

    Args:
        props: Node properties dict.

    Returns:
        Uncompleted partial dicts (each with ``raw`` and/or
        ``pattern``).
    """
    completed_patterns = {
        str(rec.get("pattern"))
        for rec in _prop_list(props.get("completed_partials"))
        if isinstance(rec, dict) and rec.get("pattern")
    }
    partials: List[Dict[str, Any]] = []
    for entry in _prop_list(props.get("partial_phones")):
        if isinstance(entry, dict):
            partials.append(entry)
        elif isinstance(entry, str) and entry.strip():
            partials.append({"raw": entry.strip()})
    for raw in _prop_list(props.get("phone_prefixes_partial")):
        if isinstance(raw, str) and raw.strip():
            partials.append({"raw": raw.strip()})
    return [
        partial
        for partial in partials
        if not partial.get("pattern")
        or str(partial["pattern"]) not in completed_patterns
    ]


def _partial_display(partial: Dict[str, Any]) -> str:
    """Human-readable form of a masked phone partial.

    Args:
        partial: Partial dict with ``raw`` and/or ``pattern``.

    Returns:
        The raw mask (e.g. "812-251-") when present, else the
        pattern with unknown digits shown as "•".
    """
    raw = str(partial.get("raw") or "").strip()
    if raw:
        return raw
    pattern = str(partial.get("pattern") or "").replace("?", "•")
    return pattern or "masked number"


def _birth_year(props: Dict[str, Any]) -> Optional[int]:
    """Best-effort birth year from node properties.

    Args:
        props: Node properties dict.

    Returns:
        Four-digit birth year from ``birth_year`` or ``birth_date``
        (ISO or US formats), else None.
    """
    raw_year = props.get("birth_year")
    if isinstance(raw_year, int) and 1000 <= raw_year <= 9999:
        return raw_year
    match = re.search(r"(1[89]\d\d|20\d\d)", str(props.get("birth_date") or ""))
    return int(match.group(1)) if match else None


def _is_older(props: Dict[str, Any], birth_year: Optional[int]) -> bool:
    """Whether the person is old enough for obituary sources.

    Args:
        props: Node properties dict.
        birth_year: Parsed birth year, when known.

    Returns:
        True when born in or before 1975, or when only an ``age``
        property is known and it implies the same.
    """
    if birth_year is not None:
        return birth_year <= _OLDER_BIRTH_YEAR
    age = props.get("age")
    if isinstance(age, str) and age.strip().isdigit():
        age = int(age.strip())
    if isinstance(age, int):
        threshold = datetime.now(timezone.utc).year - _OLDER_BIRTH_YEAR
        return age >= threshold
    return False


def _is_deceased(props: Dict[str, Any]) -> bool:
    """Whether properties record the person as deceased.

    Args:
        props: Node properties dict.

    Returns:
        True when ``death_date`` is set or ``deceased`` is truthy.
    """
    if _has_text(props.get("death_date")):
        return True
    value = props.get("deceased")
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1")
    return bool(value)


def _is_indiana_location(props: Dict[str, Any]) -> bool:
    """Whether a Location's properties place it in Indiana.

    Args:
        props: Location node properties dict.

    Returns:
        True when ``state`` is IN or Indiana (any case).
    """
    return str(props.get("state") or "").strip().lower() in ("in", "indiana")


def _person_in_indiana(props: Dict[str, Any], locations: List[Any]) -> bool:
    """Whether a person has an Indiana tie for court/license tools.

    Args:
        props: Person node properties dict.
        locations: The person's Location neighbor nodes.

    Returns:
        True when any linked Location is in Indiana, or the
        residence/current-address text names Indiana (state code
        as a standalone token, or the word Indiana).
    """
    if any(_is_indiana_location(_node_props(loc)) for loc in locations):
        return True
    for key in ("place_of_residence", "current_address", "residence"):
        value = props.get(key)
        if isinstance(value, dict):
            if _is_indiana_location(value):
                return True
            value = " ".join(str(v) for v in value.values())
        text = str(value or "")
        if re.search(r"\bIndiana\b", text, re.IGNORECASE):
            return True
        if re.search(r",\s*IN\b", text):
            return True
    return False


def _document_title(node: Any) -> str:
    """Return a Document node's title.

    Args:
        node: Document graph node.

    Returns:
        The ``title`` property, falling back to the node label.
    """
    props = _node_props(node)
    return str(props.get("title") or node.nodeLabel or "")


def _title_markers(title: str) -> Set[str]:
    """Generated-document markers present in a Document title.

    Args:
        title: Document title (any case).

    Returns:
        Subset of {"dossier", "timeline", "coresidence"}.
    """
    lowered = title.lower()
    markers: Set[str] = set()
    if lowered.startswith("dossier"):
        markers.add("dossier")
    if lowered.startswith("timeline"):
        markers.add("timeline")
    if "co-residence" in lowered or "coresidence" in lowered:
        markers.add("coresidence")
    return markers


class ReviewService(SketchScopedService):
    """Contradictions, suggestions, next steps, and the review queue."""

    def __init__(
        self,
        db: Session,
        sketch_repo: SketchRepository,
        investigation_repo,
        observation_repo: ObservationRepository,
        candidate_repo: MergeCandidateRepository,
        job_repo: EnrichmentJobRepository,
        subject_repo: PrimarySubjectRepository,
        suggestion_repo: CollectionSuggestionRepository,
        audit_service: Optional[AuditService] = None,
        graph_service_factory=None,
        contradiction_review_repo: Optional[
            ContradictionReviewRepository
        ] = None,
        suggestion_review_repo: Optional[
            SuggestionReviewRepository
        ] = None,
        **kwargs,
    ):
        super().__init__(
            db, sketch_repo, investigation_repo,
            graph_service_factory=graph_service_factory, **kwargs,
        )
        self._observation_repo = observation_repo
        self._candidate_repo = candidate_repo
        self._job_repo = job_repo
        self._subject_repo = subject_repo
        self._suggestion_repo = suggestion_repo
        self._audit = audit_service
        self._contradiction_review_repo = contradiction_review_repo
        self._suggestion_review_repo = suggestion_review_repo

    # --- Contradictions -------------------------------------------------

    def find_contradictions(
        self, sketch_id: UUID, user_id: UUID,
        _auto_review: bool = True,
    ) -> List[Dict[str, Any]]:
        """Conflicting values and identity conflicts needing review.

        Each contradiction carries a stable ``key`` (see
        ``contradiction_key``) plus, when a review repository is
        wired, ``ai_review`` (the persisted AI verdict or None),
        ``resolution`` (the applied resolution or None), and
        ``resolved`` (whether the resolution still matches the
        graph state).

        Detection follows investigator semantics, not raw string
        comparison: an empty value never contradicts a reported
        one (missing data is not conflicting data); a person's
        address fields accumulate across their several addresses
        and never contradict; and an identity conflict exists
        only when two nodes plausibly name the SAME person
        (nickname-aware name agreement) while their birth data
        disagrees. Two different people who share a phone are a
        connection (see shared_identifier_items), never a
        contradiction.

        When ``_auto_review`` is set (the read surfaces Mat
        sees), contradictions without a current AI verdict are
        reviewed automatically (bounded), and conclusive
        different-people verdicts (birth years a decade or more
        apart) are resolved as distinct without waiting for a
        click. Internal callers pass False to avoid recursion.

        Args:
            sketch_id: Sketch to scan.
            user_id: Requesting user (permission-checked for read).
            _auto_review: Run bounded automatic AI review.

        Returns:
            Contradiction dicts, conflicting values first.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        contradictions: List[Dict[str, Any]] = []

        _, _, graph = self._graph_uuid_sets(sketch_id)
        node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}

        # 1. Same node+property, genuinely different values from
        # different sources. Comparison is canonical (address/name/
        # phone formats agree), set-valued properties union instead
        # of conflicting, and birth dates compare at their own
        # precision. Blank observations are dropped first: a
        # source that did not report a value does not contradict
        # one that did.
        observations = self._observation_repo.get_by_sketch(sketch_id, limit=5000)
        grouped: Dict[Tuple[str, str], List] = defaultdict(list)
        for obs in observations:
            if not (obs.value_text or "").strip():
                continue
            grouped[(obs.node_uuid, obs.property_name)].append(obs)
        for (node_uuid, prop), rows in grouped.items():
            if prop in MULTI_VALUE_PROPERTIES:
                continue
            if prop in NON_CONTRADICTING_PROPERTIES:
                continue
            if prop.endswith(".collected_at"):
                continue
            node = node_by_uuid.get(node_uuid)
            if (
                node is not None
                and _is_person_node(node)
                and prop in _PERSON_ADDRESS_PROPERTIES
            ):
                # A person has several addresses over time; their
                # address fields are snapshots of whichever address
                # a source reported. The Location nodes and their
                # residence periods carry the real timeline.
                continue
            if all(_is_json_list(r.value_text or "") for r in rows):
                continue
            canon_groups: Dict[str, Dict[str, Set[str]]] = defaultdict(
                lambda: defaultdict(set)
            )
            for row in rows:
                canon = _canonical_value(
                    prop, row.value_text or "", getattr(row, "value_json", None)
                )
                canon_groups[canon][row.value_text or ""].add(row.source)
            if prop == "birth_date":
                conflict = _birth_values_conflict(
                    [r.value_text or "" for r in rows]
                )
                canon_count = 2 if conflict else 1
            else:
                canon_count = len(canon_groups)
            if canon_count >= 2:
                sources: Set[str] = set()
                values = []
                for canon in sorted(canon_groups):
                    originals = canon_groups[canon]
                    group_sources: Set[str] = set()
                    for srcs in originals.values():
                        group_sources |= srcs
                    sources |= group_sources
                    # Representative original: the most-sourced form.
                    representative = max(
                        originals.items(), key=lambda kv: len(kv[1])
                    )[0]
                    values.append({
                        "value": representative,
                        "sources": sorted(group_sources),
                    })
                if len(sources) >= 2:
                    contradictions.append({
                        "kind": "conflicting_values",
                        "node_uuid": node_uuid,
                        "property": prop,
                        "values": values,
                        "first_seen_at": _earliest_iso(*[
                            getattr(r, "created_at", None)
                            or getattr(r, "collected_at", None)
                            for r in rows
                        ]),
                    })

        # 2. Identity conflicts: two Individuals share an
        # identifier node and plausibly name the same person, but
        # their birth data disagrees. When the names clearly
        # differ they are two different people (family sharing a
        # phone, a prior holder, an associate) — the shared
        # identifier item covers that connection, and flagging a
        # "contradiction" would be noise.
        shared = self._shared_identifier_pairs(graph)
        for (a_uuid, b_uuid), identifiers in shared.items():
            a = node_by_uuid.get(a_uuid)
            b = node_by_uuid.get(b_uuid)
            if a is None or b is None:
                continue
            props_a, props_b = _node_props(a), _node_props(b)
            if not _persons_name_agree(
                props_a, a.nodeLabel or "", props_b, b.nodeLabel or ""
            ):
                continue
            birth_a = str(props_a.get("birth_date") or "")
            birth_b = str(props_b.get("birth_date") or "")
            if not _birth_values_conflict([birth_a, birth_b]):
                continue
            contradictions.append({
                "kind": "identity_conflict",
                "node_a_uuid": a_uuid,
                "node_b_uuid": b_uuid,
                "node_a_label": a.nodeLabel,
                "node_b_label": b.nodeLabel,
                "shared_identifiers": identifiers,
                "birth_conflict": True,
                "name_conflict": False,
                "birth_year_gap": _birth_year_gap(props_a, props_b),
                "first_seen_at": _earliest_iso(
                    props_a.get("collected_at"),
                    props_b.get("collected_at"),
                ),
            })
        # 3. Marriage-linked identity conflicts: a license links
        # maiden/married name forms, so surname agreement fails
        # by design and the shared-identifier path above never
        # sees the pair. When their birth data also conflicts,
        # the pair is an identity conflict the AI review must
        # weigh WITH the license cited. (No birth conflict ->
        # not a contradiction; review_queue proposes the merge
        # candidate directly.)
        seen_pairs = {
            tuple(sorted((
                str(c.get("node_a_uuid") or ""),
                str(c.get("node_b_uuid") or ""),
            )))
            for c in contradictions
            if c.get("kind") == "identity_conflict"
        }
        for node_a, node_b, evidence in marriage_linked_pairs(graph):
            pair_key = tuple(sorted((str(node_a.uuid), str(node_b.uuid))))
            if pair_key in seen_pairs:
                continue
            props_a, props_b = _node_props(node_a), _node_props(node_b)
            if not _birth_values_conflict([
                str(props_a.get("birth_date") or ""),
                str(props_b.get("birth_date") or ""),
            ]):
                continue
            contradictions.append({
                "kind": "identity_conflict",
                "node_a_uuid": str(node_a.uuid),
                "node_b_uuid": str(node_b.uuid),
                "node_a_label": node_a.nodeLabel,
                "node_b_label": node_b.nodeLabel,
                "shared_identifiers": [],
                "birth_conflict": True,
                "name_conflict": False,
                "birth_year_gap": _birth_year_gap(props_a, props_b),
                "marriage_evidence": evidence,
                "first_seen_at": _earliest_iso(
                    props_a.get("collected_at"),
                    props_b.get("collected_at"),
                ),
            })
        for contradiction in contradictions:
            contradiction["key"] = contradiction_key(contradiction)
        self._annotate_contradictions(sketch_id, contradictions, graph)
        if _auto_review:
            self._schedule_auto_review(
                sketch_id, user_id, contradictions, graph, observations
            )
            self._annotate_contradictions(sketch_id, contradictions, graph)
        return contradictions

    def _schedule_auto_review(
        self,
        sketch_id: UUID,
        user_id: UUID,
        contradictions: List[Dict[str, Any]],
        graph: Any,
        observations: List[Any],
    ) -> None:
        """Queue background AI review for stale contradictions.

        The read path must stay fast: LLM verdicts run in a
        celery task, never inline, so a contended local model
        cannot stall the Review tab (Cloudflare 524). Stale
        contradictions are flagged ``ai_review_pending``;
        conclusive auto-resolution of rows whose verdict is
        already current stays inline because it is cheap.
        Never raises.
        """
        if self._contradiction_review_repo is None:
            return
        try:
            self._get_sketch_with_permission(
                sketch_id, user_id, ["update"]
            )
        except Exception:  # noqa: BLE001 - read-only users skip
            return
        rows = self._review_rows_by_key(sketch_id)
        stale = 0
        for contradiction in contradictions:
            if contradiction.get("resolved"):
                continue
            try:
                facts = self._contradiction_facts(
                    sketch_id, contradiction,
                    graph=graph, observations=observations,
                )
                row = rows.get(contradiction["key"])
                existing_hash = (
                    (row.verdict or {}).get("facts_hash") if row else None
                )
                if existing_hash != _facts_hash(facts):
                    contradiction["ai_review_pending"] = True
                    stale += 1
                else:
                    self._maybe_auto_resolve(
                        sketch_id, user_id, contradiction, row
                    )
            except Exception as exc:  # noqa: BLE001 - best-effort
                print(f"[contradiction-review] schedule skipped: {exc}")
        if not stale:
            return
        if self._enqueue_auto_review(sketch_id, user_id):
            return
        # Broker unavailable: one bounded inline verdict beats
        # leaving the queue unreviewed indefinitely.
        self._auto_review_contradictions(
            sketch_id, user_id, contradictions, graph, observations,
            limit=1,
        )

    def _enqueue_auto_review(
        self, sketch_id: UUID, user_id: UUID
    ) -> bool:
        """Send the auto-review celery task, deduped per sketch.

        Returns:
            True when the task was queued (or already queued).
        """
        try:
            import os

            import redis

            client = redis.from_url(os.environ["REDIS_URL"])
            fresh = client.set(
                f"autoreview:{sketch_id}", "1", nx=True, ex=180
            )
            if not fresh:
                return True  # a review is already queued/running
        except Exception:  # noqa: BLE001 - dedupe is best-effort
            pass
        try:
            from ..celery import celery

            celery.send_task(
                "auto_review_contradictions",
                args=[str(sketch_id), str(user_id)],
            )
            return True
        except Exception as exc:  # noqa: BLE001 - caller falls back
            print(f"[contradiction-review] enqueue failed: {exc}")
            return False

    def run_auto_review(
        self, sketch_id: UUID, user_id: UUID
    ) -> int:
        """Review every stale contradiction (background entry).

        Loops bounded batches until no stale verdicts remain,
        so one queued task drains the whole backlog.

        Returns:
            Number of contradictions reviewed.
        """
        total = 0
        for _batch in range(20):
            contradictions = self.find_contradictions(
                sketch_id, user_id, _auto_review=False
            )
            _, _, graph = self._graph_uuid_sets(sketch_id)
            observations = self._observation_repo.get_by_sketch(
                sketch_id, limit=5000
            )
            reviewed = self._auto_review_contradictions(
                sketch_id, user_id, contradictions, graph, observations
            )
            total += reviewed
            if reviewed == 0:
                break
        return total

    # Birth years this far apart cannot be one person with a
    # source typo; the pair is namesakes (often parent/child).
    _DISTINCT_BIRTH_YEAR_GAP = 10
    _AUTO_REVIEW_LIMIT = 5

    def _auto_review_contradictions(
        self,
        sketch_id: UUID,
        user_id: UUID,
        contradictions: List[Dict[str, Any]],
        graph: Any,
        observations: List[Any],
        limit: Optional[int] = None,
    ) -> int:
        """AI-review unreviewed contradictions; auto-resolve clear cases.

        Runs the same review path as the manual button for
        contradictions whose persisted verdict is missing or
        computed from stale facts (bounded per call), so the
        Review tab shows the AI's take without a click. An
        identity conflict whose verdict is different_people with
        birth years at least a decade apart is conclusive —
        one person does not have two birth years ten years
        apart — and is resolved mark_distinct automatically
        (audited as an AI action; the pair remains visible as
        resolved). Everything else stays for the investigator,
        verdict attached. Never raises: a failed auto-review
        leaves the contradiction exactly as it was.
        """
        if self._contradiction_review_repo is None:
            return 0
        try:
            self._get_sketch_with_permission(
                sketch_id, user_id, ["update"]
            )
        except Exception:  # noqa: BLE001 - read-only users skip auto-review
            return 0
        rows = self._review_rows_by_key(sketch_id)
        reviewed = 0
        batch_limit = (
            self._AUTO_REVIEW_LIMIT if limit is None else limit
        )
        for contradiction in contradictions:
            if contradiction.get("resolved"):
                continue
            try:
                facts = self._contradiction_facts(
                    sketch_id, contradiction,
                    graph=graph, observations=observations,
                )
                row = rows.get(contradiction["key"])
                existing_hash = (
                    (row.verdict or {}).get("facts_hash") if row else None
                )
                if existing_hash != _facts_hash(facts):
                    if reviewed >= batch_limit:
                        continue
                    self.review_contradiction(
                        sketch_id, user_id, contradiction["key"]
                    )
                    reviewed += 1
                    rows = self._review_rows_by_key(sketch_id)
                    row = rows.get(contradiction["key"])
                self._maybe_auto_resolve(
                    sketch_id, user_id, contradiction, row
                )
            except Exception as exc:  # noqa: BLE001 - auto-review is best-effort
                print(f"[contradiction-review] auto-review skipped: {exc}")
        return reviewed

    def _maybe_auto_resolve(
        self,
        sketch_id: UUID,
        user_id: UUID,
        contradiction: Dict[str, Any],
        row: Any,
    ) -> None:
        """Resolve a conclusive different-people identity conflict.

        Args:
            sketch_id: Sketch being reviewed.
            user_id: Acting user (audit actor is the AI assistant).
            contradiction: The identity-conflict dict.
            row: Persisted review row carrying the verdict.
        """
        if contradiction.get("kind") != "identity_conflict":
            return
        verdict = (row.verdict or {}) if row else {}
        if verdict.get("verdict") != "different_people":
            return
        if contradiction.get("marriage_evidence"):
            # A license-linked pair is never auto-marked distinct:
            # documentary evidence deserves an investigator look
            # even when birth years are far apart.
            return
        gap = contradiction.get("birth_year_gap")
        if gap is None or gap < self._DISTINCT_BIRTH_YEAR_GAP:
            return
        self.resolve_contradiction(
            sketch_id,
            user_id,
            contradiction["key"],
            "mark_distinct",
            actor_type=AuditActorType.AI_ASSISTANT,
        )

    # --- Contradiction AI review -----------------------------------------

    def _review_rows_by_key(
        self, sketch_id: UUID
    ) -> Dict[str, Any]:
        """Persisted contradiction reviews indexed by key.

        Args:
            sketch_id: Sketch whose reviews to load.

        Returns:
            Mapping of contradiction key to review row; empty when
            no review repository is wired (unit-test construction).
        """
        if self._contradiction_review_repo is None:
            return {}
        try:
            rows = self._contradiction_review_repo.get_by_sketch(sketch_id)
        except Exception:  # noqa: BLE001 - annotation must not break reads
            return {}
        return {row.contradiction_key: row for row in rows}

    @staticmethod
    def _resolution_dict(row: Any) -> Optional[Dict[str, Any]]:
        """Serialize a review row's resolution, when one was applied.

        Args:
            row: ContradictionReview row (or None).

        Returns:
            Resolution dict with action/value/resolved_by/
            resolved_at, or None.
        """
        if row is None or not getattr(row, "resolved_action", None):
            return None
        resolved_at = getattr(row, "resolved_at", None)
        return {
            "action": row.resolved_action,
            "value": row.resolved_value,
            "resolved_by": (
                str(row.resolved_by) if row.resolved_by else None
            ),
            "resolved_at": (
                resolved_at.isoformat()
                if hasattr(resolved_at, "isoformat")
                else resolved_at
            ),
        }

    @staticmethod
    def _ai_review_dict(row: Any) -> Optional[Dict[str, Any]]:
        """Serialize a review row's AI verdict for API consumers.

        Args:
            row: ContradictionReview row (or None).

        Returns:
            The verdict dict plus model/reviewed_at, or None when
            the row carries no verdict.
        """
        if row is None or not getattr(row, "verdict", None):
            return None
        reviewed_at = getattr(row, "updated_at", None)
        return {
            **dict(row.verdict),
            "model": row.model,
            "reviewed_at": (
                reviewed_at.isoformat()
                if hasattr(reviewed_at, "isoformat")
                else reviewed_at
            ),
        }

    def _is_resolved(
        self,
        contradiction: Dict[str, Any],
        row: Any,
        node_by_uuid: Dict[str, Any],
    ) -> bool:
        """Whether a resolution still matches the graph state.

        A conflicting-values resolution counts only while the
        node's current graph value equals the accepted value (a
        later enrichment overwriting it reopens the contradiction).
        Identity resolutions (merge proposed, marked distinct) are
        investigator decisions and stay resolved.

        Args:
            contradiction: The contradiction dict.
            row: Its review row, or None.
            node_by_uuid: Graph nodes indexed by durable uuid.

        Returns:
            True when the contradiction is resolved.
        """
        if row is None or not getattr(row, "resolved_action", None):
            return False
        if contradiction.get("kind") == "identity_conflict":
            return row.resolved_action in ("propose_merge", "mark_distinct")
        if row.resolved_action != "accept_value":
            return False
        node = node_by_uuid.get(str(contradiction.get("node_uuid") or ""))
        if node is None:
            return False
        current = _node_props(node).get(contradiction.get("property") or "")
        return _value_text(current) == str(row.resolved_value or "")

    def _annotate_contradictions(
        self,
        sketch_id: UUID,
        contradictions: List[Dict[str, Any]],
        graph: Any,
    ) -> None:
        """Attach ai_review/resolution/resolved to contradictions.

        Args:
            sketch_id: Sketch the contradictions belong to.
            contradictions: Contradiction dicts (mutated in place).
            graph: Graph data for current-value checks.
        """
        rows = self._review_rows_by_key(sketch_id)
        node_by_uuid = {
            n.uuid: n for n in getattr(graph, "nodes", []) if n.uuid
        }
        for contradiction in contradictions:
            row = rows.get(contradiction["key"])
            contradiction["ai_review"] = self._ai_review_dict(row)
            contradiction["resolution"] = self._resolution_dict(row)
            contradiction["resolved"] = self._is_resolved(
                contradiction, row, node_by_uuid
            )

    @staticmethod
    def _linked_context(
        node: Any, adjacency: Dict[str, List[Tuple[str, Any]]]
    ) -> Dict[str, Any]:
        """Bounded identifier context for one graph node.

        Args:
            node: Graph node to describe.
            adjacency: Edge adjacency by node element id.

        Returns:
            Counts and label samples for linked phones, emails,
            locations, and usernames.
        """
        context: Dict[str, Any] = {}
        for type_name, key in (
            ("phone", "phones"),
            ("email", "emails"),
            ("location", "locations"),
            ("username", "usernames"),
        ):
            labels = [
                str(other.nodeLabel or "")
                for _label, other in adjacency.get(node.id, [])
                if _node_type(other) == type_name and other.nodeLabel
            ]
            context[key] = {
                "count": len(labels),
                "samples": labels[:_MAX_FACT_SAMPLES],
            }
        return context

    def _contradiction_facts(
        self,
        sketch_id: UUID,
        contradiction: Dict[str, Any],
        graph: Any = None,
        observations: Optional[List[Any]] = None,
    ) -> Dict[str, Any]:
        """Assemble bounded, deterministic facts for one contradiction.

        Args:
            sketch_id: Sketch the contradiction belongs to.
            contradiction: The contradiction dict.
            graph: Preloaded graph data (loaded when omitted).
            observations: Preloaded observation rows (loaded when
                omitted).

        Returns:
            Facts dict: for conflicting values, the node, property,
            current graph value, and per-value observation evidence;
            for identity conflicts, both persons' identity facts,
            shared identifiers, and linked-identifier context.
        """
        if graph is None:
            _, _, graph = self._graph_uuid_sets(sketch_id)
        node_by_id = {n.id: n for n in graph.nodes if n.id}
        node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}
        adjacency: Dict[str, List[Tuple[str, Any]]] = defaultdict(list)
        for edge in graph.edges:
            src = node_by_id.get(edge.source)
            tgt = node_by_id.get(edge.target)
            if src is None or tgt is None:
                continue
            adjacency[edge.source].append(((edge.label or "").upper(), tgt))
            adjacency[edge.target].append(((edge.label or "").upper(), src))

        if contradiction.get("kind") == "conflicting_values":
            node_uuid = str(contradiction.get("node_uuid") or "")
            prop = str(contradiction.get("property") or "")
            node = node_by_uuid.get(node_uuid)
            props = _node_props(node) if node is not None else {}
            if observations is None:
                observations = self._observation_repo.get_by_sketch(
                    sketch_id, limit=5000
                )
            rows = [
                obs for obs in observations
                if obs.node_uuid == node_uuid and obs.property_name == prop
            ]
            by_value: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
            for obs in rows:
                by_value[obs.value_text or ""].append({
                    "source": obs.source,
                    "collected_at": _iso_or_none(
                        getattr(obs, "collected_at", None)
                    ),
                    "source_reported_at": _iso_or_none(
                        getattr(obs, "source_reported_at", None)
                    ),
                    "classification": _enum_value(
                        getattr(obs, "classification", None)
                    ) or None,
                })
            values = []
            for value, obs_rows in sorted(by_value.items()):
                obs_rows.sort(
                    key=lambda o: o.get("collected_at") or "", reverse=True
                )
                values.append({
                    "value": value,
                    "sources": sorted({
                        str(o["source"]) for o in obs_rows if o.get("source")
                    }),
                    "observations": obs_rows[:_MAX_FACT_OBSERVATIONS],
                })
            return {
                "kind": "conflicting_values",
                "node": {
                    "uuid": node_uuid,
                    "label": node.nodeLabel if node is not None else None,
                    "type": _node_type(node) if node is not None else None,
                    "role": props.get("investigation_role"),
                    "birth_date": props.get("birth_date"),
                    "age": props.get("age"),
                },
                "property": prop,
                "current_value": _value_text(props.get(prop)),
                "values": values,
                "linked": (
                    self._linked_context(node, adjacency)
                    if node is not None else {}
                ),
            }

        def _person_facts(uuid_value: str) -> Dict[str, Any]:
            node = node_by_uuid.get(uuid_value)
            if node is None:
                return {"uuid": uuid_value, "label": None}
            props = _node_props(node)
            return {
                "uuid": uuid_value,
                "label": node.nodeLabel,
                "full_name": props.get("full_name"),
                "role": props.get("investigation_role"),
                "birth_date": props.get("birth_date"),
                "age": props.get("age"),
                "aliases": _prop_list(props.get("aliases"))[:_MAX_FACT_SAMPLES],
                "linked": self._linked_context(node, adjacency),
            }

        person_a = _person_facts(str(contradiction.get("node_a_uuid") or ""))
        person_b = _person_facts(str(contradiction.get("node_b_uuid") or ""))
        marriage_evidence = contradiction.get("marriage_evidence")
        if marriage_evidence is None:
            node_a = node_by_uuid.get(str(contradiction.get("node_a_uuid") or ""))
            node_b = node_by_uuid.get(str(contradiction.get("node_b_uuid") or ""))
            if node_a is not None and node_b is not None:
                marriage_evidence = marriage_evidence_for_pair(
                    node_a, node_b, graph
                )
        return {
            "kind": "identity_conflict",
            "person_a": person_a,
            "person_b": person_b,
            "shared_identifiers": contradiction.get("shared_identifiers") or [],
            "birth_conflict": bool(contradiction.get("birth_conflict")),
            "name_conflict": bool(contradiction.get("name_conflict")),
            "marriage_evidence": marriage_evidence,
            "name_similarity": {
                "same_last_name": _same_name_part(
                    person_a.get("full_name"), person_b.get("full_name"), -1
                ),
                "same_first_name": _same_name_part(
                    person_a.get("full_name"), person_b.get("full_name"), 0
                ),
                "surname_change_explained_by_marriage": bool(
                    marriage_evidence
                ),
            },
        }

    def _llm_verdict(
        self, contradiction: Dict[str, Any], facts: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Ask the local LLM for a verdict; None when unavailable.

        Mirrors analysis_generation: provider via
        ``create_llm_provider`` (temperature pinned 0.1 in the
        provider), facts JSON capped, any failure returns None so
        the deterministic fallback takes over. Never raises.

        Args:
            contradiction: The contradiction under review.
            facts: Bounded facts dict.

        Returns:
            Sanitized verdict dict, or None.
        """
        try:
            from ..llm import ChatMessage as LLMChatMessage
            from ..llm import MessageRole
            from .analysis_generation import _llm_provider, _run_coro

            facts_json = json.dumps(facts, default=str)
            if len(facts_json) > _MAX_LLM_FACT_CHARS:
                facts_json = facts_json[:_MAX_LLM_FACT_CHARS] + "…(truncated)"
            # Cleaned-input header (input_cleaning): standing
            # rules restated next to the facts so the small model
            # does not have to recall them from the system prompt.
            try:
                from ..llm.input_cleaning import RULES_HEADER

                facts_block = RULES_HEADER + "\n\n" + facts_json
            except Exception:
                facts_block = facts_json
            messages = [
                LLMChatMessage(
                    role=MessageRole.SYSTEM, content=_REVIEW_SYSTEM_PROMPT
                ),
                LLMChatMessage(
                    role=MessageRole.USER,
                    content=(
                        "Review this contradiction from these facts "
                        f"only:\n\n{facts_block}"
                    ),
                ),
            ]
            provider = _llm_provider()
            text = _run_coro(provider.complete(messages))
            parsed = _parse_llm_json(text)
            return _sanitize_verdict(parsed, contradiction)
        except Exception as exc:  # noqa: BLE001 - review must not fail on LLM
            print(f"[contradiction-review] LLM verdict unavailable: {exc}")
            return None

    def _find_contradiction(
        self, sketch_id: UUID, user_id: UUID, key: str
    ) -> Dict[str, Any]:
        """Recompute contradictions and return the one matching key.

        Args:
            sketch_id: Sketch to scan.
            user_id: Requesting user.
            key: Stable contradiction key.

        Returns:
            The contradiction dict.

        Raises:
            NotFoundError: When no current contradiction has the
                key (it may have resolved itself).
        """
        for contradiction in self.find_contradictions(
            sketch_id, user_id, _auto_review=False
        ):
            if contradiction["key"] == key:
                return contradiction
        raise NotFoundError(
            "Contradiction not found; it may have resolved itself"
        )

    def _review_dict(
        self,
        contradiction: Dict[str, Any],
        row: Any,
        facts: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Shape a persisted review row into the API review dict.

        Args:
            contradiction: The contradiction dict.
            row: Persisted review row.
            facts: Facts the verdict was computed from.

        Returns:
            Review dict with key, kind, verdict, model,
            reviewed_at, facts, and the contradiction itself.
        """
        ai_review = self._ai_review_dict(row) or {}
        return {
            "key": contradiction["key"],
            "kind": contradiction.get("kind"),
            "verdict": {
                k: v for k, v in ai_review.items()
                if k not in ("model", "reviewed_at")
            },
            "model": ai_review.get("model"),
            "reviewed_at": ai_review.get("reviewed_at"),
            "facts": facts,
            "contradiction": contradiction,
        }

    def review_contradiction(
        self, sketch_id: UUID, user_id: UUID, key: str
    ) -> Dict[str, Any]:
        """AI-review one contradiction and persist the verdict.

        Facts are assembled deterministically; the LLM only writes
        the verdict, which is sanitized before persistence. When
        the LLM is unavailable a deterministic verdict is stored
        with an explicit note. The review never changes graph
        data — resolutions are separate investigator actions.

        Args:
            sketch_id: Sketch the contradiction belongs to.
            user_id: Requesting user (permission-checked for update).
            key: Stable contradiction key.

        Returns:
            Review dict (see ``_review_dict``).

        Raises:
            NotFoundError: When the contradiction no longer exists.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        if self._contradiction_review_repo is None:
            raise ValidationError(
                "contradiction review storage is not configured"
            )
        contradiction = self._find_contradiction(sketch_id, user_id, key)
        facts = self._contradiction_facts(sketch_id, contradiction)
        verdict = self._llm_verdict(contradiction, facts)
        model: Optional[str] = None
        if verdict is None:
            verdict = _deterministic_verdict(contradiction, facts)
        else:
            model = _llm_model_name()
        verdict = {**verdict, "facts_hash": _facts_hash(facts), "facts": facts}
        row = self._contradiction_review_repo.upsert(
            sketch_id,
            key,
            str(contradiction.get("kind") or ""),
            verdict,
            model=model,
            created_by=user_id,
        )
        if self._audit:
            self._audit.record(
                action="contradiction.reviewed",
                actor_type=AuditActorType.AI_ASSISTANT,
                actor_id=user_id,
                sketch_id=sketch_id,
                target_type="contradiction",
                target_id=key,
                details={
                    "kind": contradiction.get("kind"),
                    "verdict": verdict.get("verdict"),
                    "recommended_action": verdict.get("recommended_action"),
                    "deterministic": model is None,
                },
            )
        refreshed = self._find_contradiction(sketch_id, user_id, key)
        return self._review_dict(refreshed, row, facts)

    def review_all_contradictions(
        self, sketch_id: UUID, user_id: UUID, limit: int = 20
    ) -> Dict[str, Any]:
        """AI-review every contradiction whose facts changed.

        Contradictions with a persisted review computed from
        identical facts (same facts_hash) are skipped, so repeat
        runs only review new or changed contradictions.

        Args:
            sketch_id: Sketch to review.
            user_id: Requesting user (permission-checked for update).
            limit: Maximum contradictions to review in this call.

        Returns:
            Dict with reviewed (review dicts), skipped count, and
            total contradiction count.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        contradictions = self.find_contradictions(
            sketch_id, user_id, _auto_review=False
        )
        _, _, graph = self._graph_uuid_sets(sketch_id)
        observations = self._observation_repo.get_by_sketch(
            sketch_id, limit=5000
        )
        rows = self._review_rows_by_key(sketch_id)
        reviewed: List[Dict[str, Any]] = []
        skipped = 0
        for contradiction in contradictions:
            if len(reviewed) >= limit:
                skipped += 1
                continue
            facts = self._contradiction_facts(
                sketch_id, contradiction,
                graph=graph, observations=observations,
            )
            row = rows.get(contradiction["key"])
            existing_hash = (
                (row.verdict or {}).get("facts_hash") if row else None
            )
            if existing_hash == _facts_hash(facts):
                skipped += 1
                continue
            reviewed.append(
                self.review_contradiction(
                    sketch_id, user_id, contradiction["key"]
                )
            )
        return {
            "reviewed": reviewed,
            "skipped": skipped,
            "total": len(contradictions),
        }

    def resolve_contradiction(
        self,
        sketch_id: UUID,
        user_id: UUID,
        key: str,
        action: str,
        value: Optional[str] = None,
        actor_type: AuditActorType = AuditActorType.INVESTIGATOR,
    ) -> Dict[str, Any]:
        """Apply an investigator resolution to one contradiction.

        Actions: ``accept_value`` (conflicting values only; sets
        the node property to the accepted value — losing values
        remain in observations), ``propose_merge`` (identity only;
        creates a merge candidate for the usual approve flow), and
        ``mark_distinct`` (identity only; annotates both nodes as
        distinct persons). Every resolution is audit-logged and
        stamped on the review row; nothing is deleted.

        Args:
            sketch_id: Sketch the contradiction belongs to.
            user_id: Resolving investigator (update permission).
            key: Stable contradiction key.
            action: One of ``_RESOLVE_ACTIONS``.
            value: Accepted value for ``accept_value``.
            actor_type: Audit actor (chat passes AI_ASSISTANT).

        Returns:
            Dict with key, action, status, and action-specific
            detail plus the refreshed contradiction.

        Raises:
            ValidationError: For unknown/mismatched actions or a
                value that is not among the conflicting values.
            NotFoundError: When the contradiction no longer exists.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        if self._contradiction_review_repo is None:
            raise ValidationError(
                "contradiction review storage is not configured"
            )
        action = str(action or "").strip().lower()
        if action not in _RESOLVE_ACTIONS:
            raise ValidationError(
                f"unknown resolution action {action!r}; valid: "
                + ", ".join(_RESOLVE_ACTIONS)
            )
        contradiction = self._find_contradiction(sketch_id, user_id, key)
        kind = contradiction.get("kind")
        detail: Dict[str, Any] = {}

        if action == "accept_value":
            if kind != "conflicting_values":
                raise ValidationError(
                    "accept_value applies to conflicting-values "
                    "contradictions only"
                )
            values = [
                str(v.get("value") or "")
                for v in contradiction.get("values") or []
            ]
            if value is None or str(value) not in values:
                raise ValidationError(
                    "value must be one of the conflicting values: "
                    + ", ".join(repr(v) for v in values)
                )
            value = str(value)
            detail = self._apply_accepted_value(
                sketch_id, user_id, contradiction, value
            )
        elif action == "propose_merge":
            if kind != "identity_conflict":
                raise ValidationError(
                    "propose_merge applies to identity conflicts only"
                )
            detail = self._apply_propose_merge(
                sketch_id, contradiction
            )
        else:  # mark_distinct
            if kind != "identity_conflict":
                raise ValidationError(
                    "mark_distinct applies to identity conflicts only"
                )
            detail = self._apply_mark_distinct(
                sketch_id, user_id, contradiction, key
            )

        row = self._contradiction_review_repo.record_resolution(
            sketch_id,
            key,
            str(kind or ""),
            action,
            value if action == "accept_value" else None,
            user_id,
            datetime.now(timezone.utc),
        )
        if self._audit:
            self._audit.record(
                action="contradiction.resolved",
                actor_type=actor_type,
                actor_id=user_id,
                sketch_id=sketch_id,
                target_type="contradiction",
                target_id=key,
                details={
                    "kind": kind,
                    "resolution_action": action,
                    "value": value if action == "accept_value" else None,
                    **detail,
                },
            )
        record_activity(
            sketch_id,
            ActivityKind.INFO,
            "investigator",
            f"Contradiction resolved: {action.replace('_', ' ')}",
            detail=(
                f"Accepted value: {value}"
                if action == "accept_value" and value
                else None
            ),
            meta={
                "triage": True,
                "decision": "contradiction_resolved",
                "contradiction_key": key,
                "kind": kind,
                "resolution_action": action,
            },
            status=ActivityStatus.DONE,
        )
        refreshed = self._find_contradiction(sketch_id, user_id, key)
        return {
            "key": key,
            "kind": kind,
            "action": action,
            "status": "resolved",
            "detail": detail,
            "resolution": self._resolution_dict(row),
            "contradiction": refreshed,
        }

    def _apply_accepted_value(
        self,
        sketch_id: UUID,
        user_id: UUID,
        contradiction: Dict[str, Any],
        value: str,
    ) -> Dict[str, Any]:
        """Write the accepted value onto the node property.

        Args:
            sketch_id: Sketch being updated.
            user_id: Resolving investigator.
            contradiction: The conflicting-values contradiction.
            value: The accepted value (validated by the caller).

        Returns:
            Detail dict with node uuid, property, and value.

        Raises:
            NotFoundError: When the node is no longer in the graph.
        """
        _, _, graph = self._graph_uuid_sets(sketch_id)
        node = next(
            (n for n in graph.nodes
             if n.uuid == contradiction.get("node_uuid")),
            None,
        )
        if node is None:
            raise NotFoundError("Contradiction node no longer exists")
        prop = str(contradiction.get("property") or "")
        try:
            from ..graph.service import observation_source_context

            observation_source_context.set("contradiction-resolution")
        except Exception:  # noqa: BLE001 - attribution is best-effort
            pass
        from . import create_sketch_service

        create_sketch_service(self._db).update_node(
            sketch_id,
            user_id,
            node.id,
            {
                "nodeProperties": {
                    prop: value,
                    "collected_at": datetime.now(timezone.utc).isoformat(),
                }
            },
        )
        return {
            "node_uuid": contradiction.get("node_uuid"),
            "property": prop,
            "value": value,
        }

    def _apply_propose_merge(
        self, sketch_id: UUID, contradiction: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Create (or reuse) a merge candidate for the pair.

        Args:
            sketch_id: Sketch the pair belongs to.
            contradiction: The identity-conflict contradiction.

        Returns:
            Detail dict with the candidate id and status.
        """
        from . import create_merge_candidate_service

        shared = contradiction.get("shared_identifiers") or []
        matching: List[Any] = [
            f"{s.get('type')} {s.get('label')}" for s in shared
        ]
        marriage_evidence = contradiction.get("marriage_evidence")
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
        conflicting = []
        if contradiction.get("birth_conflict"):
            conflicting.append("birth_date")
        if contradiction.get("name_conflict"):
            conflicting.append("full_name")
        ai_review = contradiction.get("ai_review") or {}
        reasons = ["Proposed from contradiction review"]
        if ai_review.get("reasoning"):
            reasons.append(str(ai_review["reasoning"])[:500])
        confidence = None
        if ai_review.get("verdict") == "same_person":
            try:
                confidence = float(ai_review.get("confidence"))
            except (TypeError, ValueError):
                confidence = None
        candidate = create_merge_candidate_service(self._db).propose(
            sketch_id,
            str(contradiction.get("node_a_uuid") or ""),
            str(contradiction.get("node_b_uuid") or ""),
            node_a_label=contradiction.get("node_a_label"),
            node_b_label=contradiction.get("node_b_label"),
            confidence=confidence,
            matching_identifiers=matching,
            conflicting_identifiers=conflicting,
            reasons=reasons,
            decision_source="contradiction-review",
        )
        return {
            "merge_candidate_id": str(candidate.id),
            "merge_candidate_status": _enum_value(candidate.status),
        }

    def _apply_mark_distinct(
        self,
        sketch_id: UUID,
        user_id: UUID,
        contradiction: Dict[str, Any],
        key: str,
    ) -> Dict[str, Any]:
        """Annotate both nodes as reviewed-distinct persons.

        Args:
            sketch_id: Sketch being updated.
            user_id: Resolving investigator.
            contradiction: The identity-conflict contradiction.
            key: Stable contradiction key (cited in the note).

        Returns:
            Detail dict with the annotated node uuids.
        """
        _, _, graph = self._graph_uuid_sets(sketch_id)
        node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        note = (
            f"Reviewed {today}: distinct persons (shared identifier "
            f"is household/shared) — contradiction {key}"
        )
        from . import create_sketch_service

        sketch_service = create_sketch_service(self._db)
        annotated: List[str] = []
        for uuid_key in ("node_a_uuid", "node_b_uuid"):
            node = node_by_uuid.get(str(contradiction.get(uuid_key) or ""))
            if node is None:
                continue
            existing = _node_props(node).get("investigator_notes")
            if isinstance(existing, list):
                notes = "\n".join(str(n) for n in existing)
            else:
                notes = str(existing or "")
            merged = f"{notes}\n{note}".strip() if notes else note
            sketch_service.update_node(
                sketch_id,
                user_id,
                node.id,
                {
                    "nodeProperties": {
                        "investigator_notes": merged[-4000:],
                        "collected_at": datetime.now(
                            timezone.utc
                        ).isoformat(),
                    }
                },
            )
            annotated.append(node.uuid)
        return {"annotated_node_uuids": annotated, "note": note}

    # --- Relationship suggestions ---------------------------------------

    # --- Suggestions: shared identifiers & co-residence -----------------
    #
    # A shared Phone/Email/Username/Website never justifies a direct
    # person-to-person edge: each person links to the identifier
    # node and the connection shows through it. Such sharings are
    # surfaced as shared-identifier review items carrying the
    # temporal verdict (overlap / number reuse / timing unknown).
    # Co-residence at a shared Location can justify a relationship
    # suggestion, with the residence periods as evidence.

    def _suggestion_decisions(self, sketch_id: UUID) -> Dict[str, Any]:
        """Persisted investigator decisions keyed by suggestion key."""
        if self._suggestion_review_repo is None:
            return {}
        return {
            row.suggestion_key: row
            for row in self._suggestion_review_repo.get_by_sketch(sketch_id)
        }

    def _roles_by_uuid(self, sketch_id: UUID) -> Dict[str, str]:
        """Investigation roles by node uuid."""
        return {
            s.node_uuid: _enum_value(s.role)
            for s in self._subject_repo.get_by_sketch(sketch_id)
        }

    def _shared_identifier_pairs(self, graph) -> Dict[Tuple[str, str], List[Dict[str, Any]]]:
        """Individual pairs sharing an identifier node (all types).

        Used by identity-conflict detection; suggestion surfaces
        use the richer per-identifier holders instead.
        """
        pairs: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
        for entry in self._identifier_holders(graph).values():
            node = entry["node"]
            people = [h["node"] for h in entry["holders"]]
            for i in range(len(people)):
                for j in range(i + 1, len(people)):
                    key = tuple(sorted([people[i].uuid, people[j].uuid]))
                    pairs[key].append({
                        "type": node.nodeType,
                        "label": node.nodeLabel,
                        "uuid": node.uuid,
                    })
        return dict(pairs)

    def _identifier_holders(self, graph) -> Dict[str, Dict[str, Any]]:
        """Identifier nodes with their Individual holders and edges.

        Returns:
            Mapping identifier node id -> {"node", "holders"} where
            each holder is {"node", "edge"} (the connecting edge,
            carrying holder_kind/last_reported/period props).
        """
        node_by_id = {n.id: n for n in graph.nodes}
        result: Dict[str, Dict[str, Any]] = {}
        for node in graph.nodes:
            if _node_type(node) not in _IDENTIFIER_TYPES:
                continue
            holders = []
            seen: Set[str] = set()
            for edge in graph.edges:
                other_id = None
                if edge.source == node.id:
                    other_id = edge.target
                elif edge.target == node.id:
                    other_id = edge.source
                if other_id is None or other_id in seen:
                    continue
                other = node_by_id.get(other_id)
                if other is None or not _is_person_node(other):
                    continue
                if not other.uuid:
                    continue
                seen.add(other_id)
                holders.append({"node": other, "edge": edge})
            if len(holders) >= 2:
                result[node.id] = {"node": node, "holders": holders}
        return result

    def _direct_pairs(self, graph) -> Set[Tuple[str, str]]:
        """Individual uuid pairs already joined by a real edge.

        POSSIBLE_CONNECTION edges do not count: they are exactly
        the shared-identifier annotations the review items replace.
        """
        node_by_id = {n.id: n for n in graph.nodes}
        pairs: Set[Tuple[str, str]] = set()
        for edge in graph.edges:
            if (edge.label or "").upper() == "POSSIBLE_CONNECTION":
                continue
            src = node_by_id.get(edge.source)
            tgt = node_by_id.get(edge.target)
            if src is None or tgt is None:
                continue
            if not _is_person_node(src) or not _is_person_node(tgt):
                continue
            if src.uuid and tgt.uuid:
                pairs.add(tuple(sorted([src.uuid, tgt.uuid])))
        return pairs

    def _residence_periods(self, graph, person_id: str) -> List[Tuple[str, Tuple[Optional[int], Optional[int]]]]:
        """(place_key, period) pairs for one person's residences."""
        node_by_id = {n.id: n for n in graph.nodes}
        periods: List[Tuple[str, Tuple[Optional[int], Optional[int]]]] = []
        for edge in graph.edges:
            if (edge.label or "").upper() not in ("LIVED_AT", "LIVES_AT"):
                continue
            if edge.source != person_id:
                continue
            location = node_by_id.get(edge.target)
            if location is None:
                continue
            props = dict(edge.properties or {})
            label = location.nodeLabel or ""
            parts = [p.strip() for p in label.split(",")]
            place = ", ".join(parts[-2:]).lower() if len(parts) >= 2 else label.lower()
            periods.append((place, _edge_period(props)))
        return periods

    def _holder_verdict(
        self, graph, holder: Dict[str, Any], reference: Optional[Dict[str, Any]]
    ) -> Tuple[str, str]:
        """Temporal verdict for one holder against a reference holder.

        Enricher-computed verdicts stored on the holder node win;
        otherwise the verdict is derived from phone tenure and
        residence-period overlap. A shared identifier implies a
        connection only when the timelines overlap; proven
        sequential tenure with no residence overlap is number
        reuse, noted but not a connection.

        Returns:
            (verdict, basis) with verdict in temporal_overlap /
            non_overlapping / temporal_unknown.
        """
        node = holder["node"]
        props = node_props_dict(node)
        stored = str(props.get("temporal_relevance") or "")
        if stored in ("temporal_overlap", "non_overlapping", "temporal_unknown"):
            return stored, str(props.get("temporal_basis") or "")
        if reference is None:
            return "temporal_unknown", "no reference holder to compare timelines"
        holder_edge_props = dict(holder["edge"].properties or {})
        ref_edge_props = dict(reference["edge"].properties or {})
        tenure = _phone_tenure_verdict(
            holder_edge_props.get("last_reported"),
            ref_edge_props.get("last_reported"),
        )
        if tenure == "overlap":
            return (
                "temporal_overlap",
                "both reported with the identifier within "
                f"{_PHONE_OVERLAP_WINDOW_MONTHS} months",
            )
        holder_res = self._residence_periods(graph, node.id)
        ref_res = self._residence_periods(graph, reference["node"].id)
        residence_verdicts: List[str] = []
        for h_place, h_period in holder_res:
            for r_place, r_period in ref_res:
                if h_place and h_place == r_place:
                    verdict = _periods_verdict(h_period, r_period)
                    residence_verdicts.append(verdict)
                    if verdict == "overlap":
                        return (
                            "temporal_overlap",
                            f"both lived in {h_place.title()} during "
                            "overlapping periods",
                        )
        if tenure == "no_overlap" and all(
            v == "no_overlap" for v in residence_verdicts
        ):
            return (
                "non_overlapping",
                "identifier tenure is sequential and no residence "
                "periods overlap (number reuse)",
            )
        return (
            "temporal_unknown",
            "reported timelines are incomplete; overlap cannot be "
            "confirmed or ruled out",
        )

    def shared_identifier_items(
        self, sketch_id: UUID, user_id: UUID
    ) -> List[Dict[str, Any]]:
        """Shared Phone/Email/etc. nodes needing investigator review.

        Each item anchors on the identifier node (the graph already
        links every holder to it) and carries each holder's role,
        tenure facts, and temporal verdict against the primary
        subject holder (or the first holder). Items whose holders
        are all already directly related are suppressed — that
        connection is already modeled. Dismissed items stay hidden.

        Args:
            sketch_id: Sketch to analyze.
            user_id: Requesting user (permission-checked for read).

        Returns:
            Item dicts sorted with overlaps first.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        _, _, graph = self._graph_uuid_sets(sketch_id)
        decisions = self._suggestion_decisions(sketch_id)
        roles = self._roles_by_uuid(sketch_id)
        direct = self._direct_pairs(graph)
        node_by_id = {n.id: n for n in graph.nodes}
        possible_edges: Dict[Tuple[str, str], List[str]] = defaultdict(list)
        for edge in graph.edges:
            if (edge.label or "").upper() != "POSSIBLE_CONNECTION":
                continue
            src = node_by_id.get(edge.source)
            tgt = node_by_id.get(edge.target)
            if src is not None and tgt is not None and src.uuid and tgt.uuid:
                possible_edges[tuple(sorted([src.uuid, tgt.uuid]))].append(edge.id)

        # Proposed merge-candidate pairs: name-agreeing
        # holders are suppressed only when merge review
        # actually owns every holder pair. Suppressing
        # unconditionally hid shared phones/emails behind a
        # [] whenever the resolver had not proposed the pair
        # (Scott duplicates, 2026-12-19).
        candidate_pairs = set()
        try:
            for cand in self._candidate_repo.get_by_sketch(
                sketch_id, status=MergeCandidateStatus.PROPOSED
            ):
                a_uuid = getattr(cand, "node_a_uuid", None)
                b_uuid = getattr(cand, "node_b_uuid", None)
                if a_uuid and b_uuid:
                    candidate_pairs.add(
                        tuple(sorted([str(a_uuid), str(b_uuid)]))
                    )
        except Exception:
            candidate_pairs = set()

        items: List[Dict[str, Any]] = []
        for entry in self._identifier_holders(graph).values():
            identifier = entry["node"]
            if _node_type(identifier) not in _SHARED_IDENTIFIER_TYPES:
                continue
            holders = entry["holders"]
            holder_uuids = sorted(h["node"].uuid for h in holders)
            key = suggestion_key(
                "shared_identifier", identifier.uuid or identifier.id,
                ",".join(holder_uuids),
            )
            decision = decisions.get(key)
            if decision is not None and decision.status == "dismissed":
                continue
            pairs = [
                tuple(sorted([holder_uuids[i], holder_uuids[j]]))
                for i in range(len(holder_uuids))
                for j in range(i + 1, len(holder_uuids))
            ]
            if pairs and all(p in direct for p in pairs):
                continue
            # Holders who all name-agree are duplicate nodes of
            # one person — merge review owns them ONLY when a
            # proposed candidate covers every holder pair.
            # Otherwise surface the shared identifier here so
            # the duplicate evidence is never invisible.
            holder_labels = [h["node"].nodeLabel or "" for h in holders]
            duplicate_holders = all(
                _labels_agree(holder_labels[i], holder_labels[j])
                for i in range(len(holder_labels))
                for j in range(i + 1, len(holder_labels))
            )
            if duplicate_holders and pairs and all(
                p in candidate_pairs for p in pairs
            ):
                continue
            reference = next(
                (h for h in holders
                 if roles.get(h["node"].uuid) == "primary_subject"),
                holders[0],
            )
            holder_rows: List[Dict[str, Any]] = []
            verdicts: List[str] = []
            for holder in holders:
                node = holder["node"]
                edge_props = dict(holder["edge"].properties or {})
                node_props = node_props_dict(node)
                if node.uuid == reference["node"].uuid:
                    verdict, basis = "reference", ""
                else:
                    verdict, basis = self._holder_verdict(graph, holder, reference)
                    verdicts.append(verdict)
                holder_rows.append({
                    "uuid": node.uuid,
                    "node_id": node.id,
                    "label": node.nodeLabel,
                    "role": roles.get(node.uuid) or node_props.get("investigation_role") or "associate",
                    "holder_kind": edge_props.get("holder_kind") or node_props.get("holder_kind"),
                    "last_reported": edge_props.get("last_reported"),
                    "temporal_relevance": verdict,
                    "temporal_basis": basis,
                })
            if "temporal_overlap" in verdicts:
                item_verdict = "temporal_overlap"
            elif verdicts and all(v == "non_overlapping" for v in verdicts):
                item_verdict = "non_overlapping"
            else:
                item_verdict = "temporal_unknown"
            linked_possible = [
                eid for p in pairs for eid in possible_edges.get(p, [])
            ]
            holder_text = "; ".join(
                f"{h['label']}"
                + (f" (reported {h['last_reported']})" if h["last_reported"] else "")
                + (f", {h['holder_kind']} holder" if h["holder_kind"] else "")
                for h in holder_rows
            )
            evidence = (
                f"{identifier.nodeType} {identifier.nodeLabel} links "
                f"{len(holder_rows)} people: {holder_text}. "
                + (
                    "Holders name-agree and no merge candidate "
                    "covers them — likely duplicate nodes of one "
                    "person sharing this identifier; run merge "
                    "resolution. "
                    if duplicate_holders else ""
                )
                + (
                    "Timelines overlap — a real connection is possible "
                    "and needs review."
                    if item_verdict == "temporal_overlap"
                    else "Timelines do not overlap — sequential use "
                    "(number reuse), noted for the record."
                    if item_verdict == "non_overlapping"
                    else "Reported timelines are incomplete — overlap "
                    "cannot be confirmed or ruled out."
                )
            )
            items.append({
                "key": key,
                "kind": "shared_identifier",
                "identifier": {
                    "type": identifier.nodeType,
                    "label": identifier.nodeLabel,
                    "uuid": identifier.uuid,
                    "node_id": identifier.id,
                },
                "holders": holder_rows,
                "verdict": item_verdict,
                "evidence": evidence,
                "possible_connection_edge_ids": linked_possible,
            })
        order = {"temporal_overlap": 0, "temporal_unknown": 1, "non_overlapping": 2}
        items.sort(key=lambda i: (order.get(i["verdict"], 3), i["identifier"]["label"] or ""))
        return items

    def suggest_relationships(
        self, sketch_id: UUID, user_id: UUID
    ) -> List[Dict[str, Any]]:
        """Proposed relationships from co-residence or family evidence.

        Two evidence kinds propose a direct relationship:

        - Co-residence: a shared Location whose residence periods
          overlap or whose timing is unknown. Proven-disjoint
          co-residence alone proposes nothing (sequential
          occupancy).
        - Family evidence: a shared phone/email/username PLUS a
          matching surname. A shared identifier by itself never
          proposes an edge (see shared_identifier_items), but
          the same surname on both holders is kinship evidence
          an investigator would act on; the evidence text cites
          the identifier, the reported-date verdict, the age
          gap (a gap of 15+ years reads as possible
          parent/child), and any shared city.

        Args:
            sketch_id: Sketch to analyze.
            user_id: Requesting user (permission-checked for read).

        Returns:
            Suggestion dicts with a stable key, proposed label
            (RELATED_TO when surnames match, else ASSOCIATED_WITH),
            and cited evidence. Dismissed suggestions are hidden.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        _, _, graph = self._graph_uuid_sets(sketch_id)
        decisions = self._suggestion_decisions(sketch_id)
        direct = self._direct_pairs(graph)
        node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}

        pair_locations: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
        pair_identifiers: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
        person_cities: Dict[str, Set[Tuple[str, str]]] = defaultdict(set)
        for entry in self._identifier_holders(graph).values():
            identifier = entry["node"]
            holders = entry["holders"]
            if _node_type(identifier) == "location":
                loc_props = _node_props(identifier)
                city = (
                    str(loc_props.get("city") or "").strip().lower(),
                    str(loc_props.get("state") or "").strip().lower(),
                )
                for holder in holders:
                    if city[0]:
                        person_cities[holder["node"].uuid].add(city)
                    for other in holders:
                        if other["node"].uuid <= holder["node"].uuid:
                            continue
                        pair = tuple(sorted([
                            holder["node"].uuid, other["node"].uuid
                        ]))
                        a_period = _edge_period(
                            dict(holder["edge"].properties or {})
                        )
                        b_period = _edge_period(
                            dict(other["edge"].properties or {})
                        )
                        pair_locations[pair].append({
                            "uuid": identifier.uuid,
                            "label": identifier.nodeLabel,
                            "verdict": _periods_verdict(a_period, b_period),
                            "a_period": a_period,
                            "b_period": b_period,
                            "a_uuid": holder["node"].uuid,
                        })
                continue
            for i in range(len(holders)):
                for j in range(i + 1, len(holders)):
                    a, b = holders[i], holders[j]
                    pair = tuple(sorted([a["node"].uuid, b["node"].uuid]))
                    a_last = str(
                        (a["edge"].properties or {}).get("last_reported") or ""
                    )
                    b_last = str(
                        (b["edge"].properties or {}).get("last_reported") or ""
                    )
                    # Prefer the enricher's stored temporal verdict
                    # (it weighs residence overlap too) so this
                    # evidence agrees with the shared-identifier
                    # item for the same phone.
                    stored = (
                        str((a["edge"].properties or {}).get(
                            "temporal_relevance") or "")
                        or str((b["edge"].properties or {}).get(
                            "temporal_relevance") or "")
                    )
                    verdict = (
                        "overlap" if stored == "temporal_overlap"
                        else "no_overlap" if stored == "non_overlapping"
                        else _phone_tenure_verdict(a_last, b_last)
                    )
                    pair_identifiers[pair].append({
                        "uuid": identifier.uuid,
                        "type": _node_type(identifier),
                        "label": identifier.nodeLabel,
                        "a_uuid": a["node"].uuid,
                        "a_last_reported": a_last,
                        "b_last_reported": b_last,
                        "verdict": verdict,
                    })

        def period_text(period: Tuple[Optional[int], Optional[int]]) -> str:
            start, end = period
            if start is None and end is None:
                return "dates unreported"
            return f"{_month_label(start) or '?'} to {_month_label(end) or 'present'}"

        def age_text(props: Dict[str, Any]) -> str:
            year, _month = _birth_parts(str(props.get("birth_date") or ""))
            if year is not None:
                return f"born {year}"
            age = props.get("age")
            return f"age {age}" if age not in (None, "") else "age unknown"

        suggestions: List[Dict[str, Any]] = []
        all_pairs = sorted(set(pair_locations) | set(pair_identifiers))
        for a_uuid, b_uuid in all_pairs:
            if (a_uuid, b_uuid) in direct:
                continue
            a, b = node_by_uuid.get(a_uuid), node_by_uuid.get(b_uuid)
            if a is None or b is None:
                continue
            props_a, props_b = _node_props(a), _node_props(b)
            # Name-agreeing pairs are duplicate nodes of one person
            # (merge review), never a relationship suggestion.
            if _persons_name_agree(
                props_a, a.nodeLabel or "", props_b, b.nodeLabel or ""
            ):
                continue
            locations = pair_locations.get((a_uuid, b_uuid), [])
            identifiers = pair_identifiers.get((a_uuid, b_uuid), [])
            same_surname = (
                _surname(a.nodeLabel or "") != ""
                and _surname(a.nodeLabel or "") == _surname(b.nodeLabel or "")
            )
            coresidence_qualifies = any(
                loc["verdict"] != "no_overlap" for loc in locations
            )
            family_qualifies = bool(identifiers) and same_surname
            if not coresidence_qualifies and not family_qualifies:
                continue
            if locations:
                key = suggestion_key(
                    "relationship", a_uuid, b_uuid,
                    ",".join(sorted(str(loc["uuid"]) for loc in locations)),
                )
            else:
                key = suggestion_key(
                    "relationship", a_uuid, b_uuid,
                    ",".join(sorted(str(i["uuid"]) for i in identifiers)),
                )
            decision = decisions.get(key)
            if decision is not None and decision.status == "dismissed":
                continue
            evidence_parts = []
            for loc in locations:
                a_p = loc["a_period"] if loc["a_uuid"] == a_uuid else loc["b_period"]
                b_p = loc["b_period"] if loc["a_uuid"] == a_uuid else loc["a_period"]
                timing = (
                    "overlapping periods"
                    if loc["verdict"] == "overlap"
                    else "periods do not overlap"
                    if loc["verdict"] == "no_overlap"
                    else "timing unknown"
                )
                evidence_parts.append(
                    f"both at {loc['label']} — {a.nodeLabel}: "
                    f"{period_text(a_p)}; {b.nodeLabel}: "
                    f"{period_text(b_p)} ({timing})"
                )
            if evidence_parts:
                evidence_parts[0] = "Co-residence: " + evidence_parts[0]
            if family_qualifies:
                family_bits = []
                for ident in identifiers:
                    a_last = (
                        ident["a_last_reported"]
                        if ident["a_uuid"] == a_uuid
                        else ident["b_last_reported"]
                    )
                    b_last = (
                        ident["b_last_reported"]
                        if ident["a_uuid"] == a_uuid
                        else ident["a_last_reported"]
                    )
                    reported = "; ".join(
                        part for part in (
                            f"{a.nodeLabel} reported {a_last}" if a_last else "",
                            f"{b.nodeLabel} reported {b_last}" if b_last else "",
                        ) if part
                    )
                    timing = (
                        "timelines overlap"
                        if ident["verdict"] == "overlap"
                        else "reported dates do not overlap"
                        if ident["verdict"] == "no_overlap"
                        else "timing unknown"
                    )
                    detail = f" ({reported}; {timing})" if reported else f" ({timing})"
                    family_bits.append(
                        f"share {ident['type']} {ident['label']}{detail}"
                    )
                family_bits.append(
                    f"same surname ({_surname(a.nodeLabel or '').title()})"
                )
                gap = _birth_year_gap(props_a, props_b)
                if gap is not None:
                    relation = (
                        "consistent with parent/child — the older "
                        "could be the younger's parent"
                        if gap >= 15
                        else "same generation (siblings or other kin)"
                    )
                    family_bits.append(
                        f"{a.nodeLabel} {age_text(props_a)}, "
                        f"{b.nodeLabel} {age_text(props_b)} — "
                        f"{gap}-year gap, {relation}"
                    )
                shared_cities = (
                    person_cities.get(a_uuid, set())
                    & person_cities.get(b_uuid, set())
                )
                if shared_cities:
                    city_text = ", ".join(
                        f"{city.title()}, {state.upper()}" if state
                        else city.title()
                        for city, state in sorted(shared_cities)
                    )
                    family_bits.append(f"both associated with {city_text}")
                evidence_parts.append(
                    "Family evidence: " + "; ".join(family_bits)
                )
            suggestions.append({
                "key": key,
                "kind": "relationship",
                "node_a_uuid": a_uuid,
                "node_b_uuid": b_uuid,
                "node_a_label": a.nodeLabel,
                "node_b_label": b.nodeLabel,
                "shared_locations": [
                    {"type": "Location", "label": loc["label"], "uuid": loc["uuid"]}
                    for loc in locations
                ],
                "shared_identifiers": [
                    {
                        "type": ident["type"].title(),
                        "label": ident["label"],
                        "uuid": ident["uuid"],
                    }
                    for ident in identifiers
                ],
                "evidence": "; ".join(evidence_parts),
                "proposed_label": "RELATED_TO" if same_surname else "ASSOCIATED_WITH",
            })
        suggestions.sort(key=lambda s: (s["node_a_label"] or "", s["node_b_label"] or ""))
        return suggestions

    def dismiss_suggestion(
        self,
        sketch_id: UUID,
        user_id: UUID,
        key: str,
        kind: str,
        notes: Optional[str] = None,
        actor_type: AuditActorType = AuditActorType.INVESTIGATOR,
    ) -> Dict[str, Any]:
        """Dismiss one suggestion so it stops reappearing.

        Dismissing a shared-identifier item also soft-deletes any
        POSSIBLE_CONNECTION annotation edges between its holders —
        the investigator has judged the sharing not a connection.

        Args:
            sketch_id: Sketch the suggestion belongs to.
            user_id: Requesting user (permission-checked for update).
            key: Stable suggestion key.
            kind: "relationship" or "shared_identifier".
            notes: Optional investigator note.
            actor_type: Audit actor type.

        Returns:
            Status dict including how many annotation edges were
            removed.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        if kind not in ("relationship", "shared_identifier"):
            raise ValidationError(f"unknown suggestion kind {kind!r}")
        removed = 0
        if kind == "shared_identifier":
            item = next(
                (i for i in self.shared_identifier_items(sketch_id, user_id)
                 if i["key"] == key),
                None,
            )
            edge_ids = (item or {}).get("possible_connection_edge_ids") or []
            if edge_ids:
                from ..graph import create_graph_service

                factory = self._graph_service_factory or create_graph_service
                graph_service = factory(
                    sketch_id=str(sketch_id), enable_batching=False
                )
                removed = graph_service.delete_relationships(list(edge_ids))
        if self._suggestion_review_repo is not None:
            self._suggestion_review_repo.record_decision(
                sketch_id, key, kind, "dismissed",
                notes=notes, decided_by=user_id,
                decided_at=datetime.now(timezone.utc),
            )
        if self._audit:
            self._audit.record(
                action="suggestion.dismissed",
                actor_type=actor_type,
                actor_id=user_id,
                sketch_id=sketch_id,
                target_type="suggestion",
                target_id=key,
                details={"kind": kind, "notes": notes,
                         "possible_connection_edges_removed": removed},
            )
        record_activity(
            sketch_id,
            ActivityKind.INFO,
            "investigator",
            f"Suggestion dismissed ({kind.replace('_', ' ')})",
            detail=notes,
            meta={
                "triage": True,
                "decision": "suggestion_dismissed",
                "suggestion_key": key,
                "kind": kind,
                "possible_connection_edges_removed": removed,
            },
            status=ActivityStatus.DONE,
        )
        return {"status": "dismissed", "key": key,
                "possible_connection_edges_removed": removed}

    def accept_relationship_suggestion(
        self,
        sketch_id: UUID,
        user_id: UUID,
        node_a_uuid: str,
        node_b_uuid: str,
        classification: ClassificationKind = ClassificationKind.PERSONAL,
        label: Optional[str] = None,
        actor_type: AuditActorType = AuditActorType.INVESTIGATOR,
    ) -> Dict[str, Any]:
        """Create the suggested edge + a proposed classification.

        The investigator may accept with a different label than
        proposed (manual change). The classification starts
        REPORTED (suggested, unverified); verifying it remains an
        investigator decision.

        Args:
            sketch_id: Sketch the suggestion belongs to.
            user_id: Requesting user (permission-checked for update).
            node_a_uuid: First person.
            node_b_uuid: Second person.
            classification: Relationship classification kind.
            label: Edge label override (UPPER_SNAKE); defaults to
                the suggestion's proposed label.
            actor_type: Audit actor type.

        Returns:
            Status dict with the created edge's uuid.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        suggestions = self.suggest_relationships(sketch_id, user_id)
        match = next(
            (s for s in suggestions
             if {s["node_a_uuid"], s["node_b_uuid"]} == {node_a_uuid, node_b_uuid}),
            None,
        )
        if match is None:
            raise ValidationError(
                "No co-residence suggestion exists for this pair"
            )
        edge_label = (label or match.get("proposed_label") or "ASSOCIATED_WITH").upper()
        if not _RELATIONSHIP_LABEL_RE.match(edge_label):
            raise ValidationError(
                f"relationship label must be UPPER_SNAKE, got {edge_label!r}"
            )
        _, _, graph = self._graph_uuid_sets(sketch_id)
        node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}
        a, b = node_by_uuid[node_a_uuid], node_by_uuid[node_b_uuid]

        from ..graph import create_graph_service

        factory = self._graph_service_factory or create_graph_service
        graph_service = factory(sketch_id=str(sketch_id), enable_batching=False)
        graph_service.create_relationship(a, b, edge_label)

        # Find the new edge's durable uuid and classify it as proposed.
        _, _, after = self._graph_uuid_sets(sketch_id)
        edge_uuid = None
        for edge in after.edges:
            pair = {edge.source, edge.target}
            if pair == {a.id, b.id} and (edge.label or "").upper() == edge_label:
                edge_uuid = edge.uuid
                break
        classification_row = None
        if edge_uuid:
            from .relationship_classification_service import (
                create_relationship_classification_service,
            )

            classification_row = create_relationship_classification_service(
                self._db
            ).classify(
                sketch_id,
                user_id,
                edge_uuid,
                classification,
                verification_status=VerificationStatus.REPORTED,
                notes=f"Suggested from co-residence: {match['evidence']}",
            )
        if self._suggestion_review_repo is not None:
            self._suggestion_review_repo.record_decision(
                sketch_id, match["key"], "relationship", "accepted",
                label=edge_label, decided_by=user_id,
                decided_at=datetime.now(timezone.utc),
            )
        if self._audit:
            self._audit.record(
                action="relationship.suggestion_accepted",
                actor_type=actor_type,
                actor_id=user_id,
                sketch_id=sketch_id,
                target_type="relationship",
                target_id=edge_uuid,
                details={"node_a": node_a_uuid, "node_b": node_b_uuid,
                         "label": edge_label,
                         "evidence": match["evidence"]},
            )
        record_activity(
            sketch_id,
            ActivityKind.INFO,
            "investigator",
            (
                f"Relationship accepted: {match.get('node_a_label') or node_a_uuid}"
                f" —{edge_label}→ {match.get('node_b_label') or node_b_uuid}"
            ),
            detail=match["evidence"],
            meta={
                "triage": True,
                "decision": "relationship_accepted",
                "suggestion_key": match["key"],
                "label": edge_label,
                "relationship_uuid": edge_uuid,
                "node_a_uuid": node_a_uuid,
                "node_b_uuid": node_b_uuid,
            },
            status=ActivityStatus.DONE,
        )
        return {
            "status": "accepted",
            "label": edge_label,
            "relationship_uuid": edge_uuid,
            "classification_id": str(classification_row.id) if classification_row else None,
            "verification_status": VerificationStatus.REPORTED.value,
        }

    # --- Next steps -------------------------------------------------------

    def suggest_next_steps(
        self, sketch_id: UUID, user_id: UUID
    ) -> List[Dict[str, Any]]:
        """Phased, actionable investigative next steps.

        Follows Mat's phasing doctrine (2026-12-02; see
        ``enrichment_phasing``): Phase 1 fully enriches each
        primary target (people-search engines, MyCase early for
        Indiana primaries, marriage licenses, email discovery,
        photos, memorials when applicable); Phase 2 enriches
        family members in link-strength order against the primary
        (most-linked first, evidence cited); Phase 3 deepens
        Phone/Email/Username/Location entities tied to the
        primary or the current Phase-2 target, stale addresses
        last. Restricted people earn only a promotion step, and
        only at link strength >= 4; zero-link people earn nothing.
        Every enricher step is titled "Enrich {entity} —
        {purpose}". Under the no-rerun rule (Track H1) steps are
        generated only from never-executed pairs: any execution
        record settles a pair forever. Prerequisites suggested
        by incomplete jobs surface as ordinary steps when they
        have never executed (the incomplete pair itself never
        reappears); AI-review recommendations merge in under the
        same phasing rules. Failed jobs (latest job per pair),
        merge candidates, and contradictions ride along as
        decision steps (phase 0).

        Args:
            sketch_id: Sketch to analyze.
            user_id: Requesting user (permission-checked for read).

        Returns:
            Up to 40 step dicts ordered by (phase, person rank,
            relevance, tool order). Every step carries id, kind,
            title, detail, priority, enricher, node_id, node_uuid,
            label, job_id, count, action, phase, phase_label,
            link_strength, and link_evidence.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        _, _, graph = self._graph_uuid_sets(sketch_id)
        subjects = self._subject_repo.get_by_sketch(sketch_id)
        jobs = self._job_repo.get_by_sketch(sketch_id, limit=500)

        node_by_id = {n.id: n for n in graph.nodes if n.id}
        node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}
        adjacency: Dict[str, List[Tuple[str, Any, Any, bool]]] = defaultdict(list)
        for edge in graph.edges:
            src = node_by_id.get(edge.source)
            tgt = node_by_id.get(edge.target)
            if src is None or tgt is None:
                continue
            edge_label = (edge.label or "").upper()
            adjacency[edge.source].append((edge_label, tgt, edge, True))
            adjacency[edge.target].append((edge_label, src, edge, False))
        documents = [n for n in graph.nodes if _node_type(n) == "document"]

        # Roles: subject rows are authoritative; node props are
        # the fallback for people without a designation row.
        roles: Dict[str, str] = {}
        for subject in subjects:
            if subject.node_uuid:
                roles[subject.node_uuid] = _enum_value(subject.role)
        for node in graph.nodes:
            if node.uuid and node.uuid not in roles:
                role = str(
                    _node_props(node).get("investigation_role") or ""
                ).strip()
                if role:
                    roles[node.uuid] = role
        primary_uuids = [
            u for u, r in roles.items() if r == "primary_subject"
        ]
        primary_labels = {
            u: str(_node_props(node_by_uuid[u]).get("full_name")
                   or node_by_uuid[u].nodeLabel or "the primary target")
            for u in primary_uuids if u in node_by_uuid
        }

        # Phasing graph (uuid-keyed plain dicts for the shared
        # doctrine helpers).
        phasing_nodes: Dict[str, Dict[str, Any]] = {
            n.uuid: {
                "label": n.nodeLabel or "",
                # Effective (post-inheritance) type so phasing
                # treats Individual-derived nodes as persons.
                "type": _effective_node_type(n),
                "props": _node_props(n),
            }
            for n in graph.nodes if n.uuid
        }
        phasing_edges: List[Dict[str, Any]] = []
        for edge in graph.edges:
            src = node_by_id.get(edge.source)
            tgt = node_by_id.get(edge.target)
            if src is None or tgt is None or not src.uuid or not tgt.uuid:
                continue
            phasing_edges.append({
                "source": src.uuid,
                "target": tgt.uuid,
                "label": (edge.label or "").upper(),
                "props": dict(getattr(edge, "properties", None) or {}),
            })

        # Link strength for every non-primary Individual.
        people_uuids = [
            n.uuid for n in graph.nodes
            if n.uuid and _is_person_node(n)
            and n.uuid not in primary_uuids
        ]
        ranked = rank_people(
            people_uuids, primary_uuids, phasing_nodes, phasing_edges
        )
        link_info: Dict[str, Tuple[int, List[str], Optional[str]]] = {
            uuid_: (score, evidence, primary_uuid)
            for uuid_, score, evidence, primary_uuid in ranked
        }
        family_ranked = [
            entry for entry in ranked
            if roles.get(entry[0]) == "family_member" and entry[1] > 0
        ]
        family_rank: Dict[str, int] = {
            entry[0]: index for index, entry in enumerate(family_ranked)
        }
        current_target_uuid = (
            family_ranked[0][0] if family_ranked else None
        )

        def phase_for(node: Any) -> Optional[Tuple[int, str, Optional[int], List[str], int, int]]:
            """(phase, label, link_strength, evidence, person_rank, relevance).

            Returns None when the node earns no enrichment steps
            under the doctrine (restricted or zero-link people,
            entities unlinked to the primary/current target).
            """
            node_type = _effective_node_type(node)
            uuid_ = node.uuid or ""
            if uuid_ in primary_uuids:
                return (1, phase_label(1), None, [], 0, 0)
            if node_type == "individual":
                if roles.get(uuid_) != "family_member":
                    return None
                score, evidence, _primary = link_info.get(
                    uuid_, (0, [], None)
                )
                if score <= 0:
                    return None
                label = str(
                    _node_props(node).get("full_name")
                    or node.nodeLabel or "this person"
                )
                return (
                    2, phase_label(2, label), score, evidence,
                    family_rank.get(uuid_, 99), 0,
                )
            if node_type in ENTITY_TOOL_ORDER:
                neighbors = {
                    n.uuid for _l, n, _e, _o in adjacency.get(node.id, [])
                    if n.uuid
                }
                linked_primary = bool(neighbors & set(primary_uuids))
                linked_target = (
                    current_target_uuid is not None
                    and current_target_uuid in neighbors
                )
                if primary_uuids and not (linked_primary or linked_target):
                    return None
                owner_rank = 0 if linked_primary else 1
                relevance = owner_rank
                if node_type == "location":
                    tier, _note = address_relevance(
                        uuid_, primary_uuids, phasing_nodes, phasing_edges
                    )
                    relevance = tier
                return (3, phase_label(3), None, [], owner_rank, relevance)
            return None

        # Run ledger (Mat, 2026-12-07, Track H1): a pair with
        # ANY execution record is settled forever and is never
        # re-suggested — no fingerprint re-eligibility, no
        # prerequisite re-qualification. Next steps are generated
        # only from never-executed pairs. Failed pairs surface
        # once as investigator retry steps (see _review_steps);
        # prerequisites suggested by incomplete runs surface as
        # ordinary steps on their own merits. Track J3 exception:
        # a name-searching pair whose subject gained a surname
        # variant no prior run searched becomes available again,
        # labeled with the reason ("new surname variant: X").
        from .run_ledger import (
            NAME_SEARCHING_ENRICHERS,
            build_ledger,
            canonical_uuid_map,
            resolve_canonical,
            variant_reeligibility,
        )

        ledger = build_ledger(jobs, phasing_nodes, phasing_edges)
        ledger_aliases = canonical_uuid_map(phasing_nodes)

        def ledger_for(enricher: str, node: Any) -> Any:
            """Ledger entry for one (enricher, node) pair, or None."""
            if not node.uuid:
                return None
            return ledger.get(
                (enricher, resolve_canonical(node.uuid, ledger_aliases))
            )

        def rerun_reason_for(enricher: str, node: Any) -> Optional[str]:
            """J3 re-eligibility reason for one pair, or None."""
            found = variant_reeligibility(
                ledger_for(enricher, node), phasing_nodes
            )
            return found[1] if found else None

        # (enricher, node key) -> {"node": node, "reasons": [...]}
        pending: Dict[Tuple[str, str], Dict[str, Any]] = {}

        def add_reason(
            enricher: str,
            node: Any,
            order: int,
            priority: int,
            title: str,
            detail: str,
        ) -> None:
            """Queue one step reason, merging duplicates per node."""
            rerun_reason = None
            if ledger_for(enricher, node) is not None:
                # Executed pair: settled forever (H1) — except
                # Track J3: a new surname variant re-eligibles
                # name-searching pairs, labeled with the reason.
                # Failed pairs surface once as investigator
                # retry steps; nothing else re-offers the pair.
                rerun_reason = rerun_reason_for(enricher, node)
                if rerun_reason is None:
                    return
            key = (enricher, node.uuid or node.id or "")
            pending_entry = pending.setdefault(
                key, {"node": node, "reasons": [], "rerun_reason": None}
            )
            if rerun_reason:
                pending_entry["rerun_reason"] = rerun_reason
            pending_entry["reasons"].append((order, priority, title, detail))

        # Phase 1: fully enrich each primary target.
        for primary_uuid in primary_uuids:
            node = node_by_uuid.get(primary_uuid)
            if node is None:
                continue
            for enricher, order, priority, title, detail in (
                self._person_tool_reasons(
                    node, adjacency, documents,
                    primary_label=primary_labels.get(primary_uuid, ""),
                    link_suffix="",
                )
            ):
                add_reason(enricher, node, order, priority, title, detail)

        # Phase 2: most-linked family members first.
        for person_uuid, score, evidence, primary_uuid in family_ranked:
            node = node_by_uuid.get(person_uuid)
            if node is None:
                continue
            primary_label = primary_labels.get(
                primary_uuid or "", "the primary target"
            )
            label = str(
                _node_props(node).get("full_name")
                or node.nodeLabel or "this person"
            )
            link_suffix = (
                f" Why now: {score} link(s) to {primary_label} — "
                f"{'; '.join(evidence)}. Enriching {label} typically "
                f"surfaces more links back to {primary_label}."
            )
            for enricher, order, priority, title, detail in (
                self._person_tool_reasons(
                    node, adjacency, documents,
                    primary_label=primary_label,
                    link_suffix=link_suffix,
                )
            ):
                add_reason(enricher, node, order, priority, title, detail)

        # Track J3: name-searching pairs re-eligible through a
        # new surname variant become next steps even when gap
        # analysis alone would not re-offer the tool — records
        # under the new surname were invisible to the prior run.
        variant_people: List[Any] = []
        for primary_uuid in primary_uuids:
            node = node_by_uuid.get(primary_uuid)
            if node is not None:
                variant_people.append(node)
        for person_uuid, _score, _evidence, _primary in family_ranked:
            node = node_by_uuid.get(person_uuid)
            if node is not None:
                variant_people.append(node)
        for node in variant_people:
            label = str(
                _node_props(node).get("full_name")
                or node.nodeLabel or "this person"
            )
            for enricher in sorted(NAME_SEARCHING_ENRICHERS):
                reason = rerun_reason_for(enricher, node)
                if reason is None:
                    continue
                add_reason(
                    enricher,
                    node,
                    tool_order_index(enricher),
                    2,
                    enrich_title(enricher, label),
                    f"Available again — {reason}. The prior run "
                    "searched the earlier surname set only; "
                    f"records filed under the new surname for "
                    f"{label} were invisible to it.",
                )

        # Phase 3: deepen entities tied to the primary/current target.
        for node in graph.nodes:
            info = phase_for(node)
            if info is None or info[0] != 3:
                continue
            for enricher, order, priority, title, detail in (
                self._entity_reasons(
                    node, adjacency, primary_uuids, primary_labels,
                    phasing_nodes, phasing_edges,
                )
            ):
                add_reason(enricher, node, order, priority, title, detail)

        # Prerequisites suggested by incomplete runs become
        # ordinary steps under the target's phase when they have
        # never executed. The incomplete pair itself stays
        # settled: running a prerequisite never re-offers it.
        for enricher, node, priority, title, detail in (
            self._prerequisite_steps(jobs, node_by_uuid, ledger)
        ):
            if phase_for(node) is None:
                continue
            add_reason(
                enricher, node, tool_order_index(enricher),
                priority, title, detail,
            )

        # Post-enrichment AI reviews: recommendations merge in
        # under the same phasing rules — a suggestion targeting a
        # restricted or zero-link person earns no step.
        ai_seen: Set[Tuple[str, str]] = set()
        for job in jobs:
            outcome = getattr(job, "outcome", None) or {}
            if not isinstance(outcome, dict):
                continue
            ai_review = outcome.get("ai_review") or {}
            for rec in ai_review.get("next_tools") or []:
                enricher = str(rec.get("enricher") or "")
                target_uuid = str(rec.get("target_uuid") or "")
                node = node_by_uuid.get(target_uuid)
                if not enricher or node is None:
                    continue
                if (enricher, target_uuid) in ai_seen:
                    continue
                ai_seen.add((enricher, target_uuid))
                if phase_for(node) is None:
                    continue
                label = str(
                    _node_props(node).get("full_name")
                    or node.nodeLabel or "this node"
                )
                try:
                    priority = int(rec.get("priority") or 2)
                except (TypeError, ValueError):
                    priority = 2
                add_reason(
                    enricher,
                    node,
                    tool_order_index(enricher),
                    max(1, min(3, priority)),
                    enrich_title(enricher, label),
                    f"AI review after {job.enricher_name}: "
                    f"{str(rec.get('reason') or '').strip()}"[:300],
                )

        steps: List[Dict[str, Any]] = []
        sort_keys: Dict[str, Tuple[Any, ...]] = {}
        for (enricher, _key), entry in pending.items():
            node = entry["node"]
            info = phase_for(node)
            if info is None:
                continue
            phase, label_text, score, evidence, person_rank, relevance = info
            reasons: List[Tuple[int, int, str, str]] = entry["reasons"]
            order = min(r[0] for r in reasons)
            priority = min(r[1] for r in reasons)
            title = next(r[2] for r in reasons if r[0] == order)
            details: List[str] = []
            for _o, _p, _t, text in sorted(reasons, key=lambda r: r[0]):
                if text not in details:
                    details.append(text)
            step = {
                "id": _step_id(
                    "run_enricher", node.uuid or node.id or "", enricher
                ),
                "kind": "run_enricher",
                "title": title,
                "detail": " ".join(details),
                "priority": priority,
                "enricher": enricher,
                "node_id": node.id,
                "node_uuid": node.uuid,
                "label": node.nodeLabel,
                "job_id": None,
                "count": None,
                "action": {
                    "type": "launch_enricher",
                    "enricher": enricher,
                    "node_id": node.id,
                },
                "phase": phase,
                "phase_label": label_text,
                "link_strength": score,
                "link_evidence": evidence,
            }
            if entry.get("rerun_reason"):
                step["rerun_reason"] = entry["rerun_reason"]
                step["detail"] = (
                    f"Available again — {entry['rerun_reason']}. "
                    + step["detail"]
                )
            steps.append(step)
            sort_keys[step["id"]] = (
                phase, person_rank, relevance, order, priority,
                (node.nodeLabel or "").lower(), title,
            )

        # Phase 2 promotions: restricted people strongly linked
        # to the primary earn a promotion step, never enrichment.
        for person_uuid, score, evidence, primary_uuid in ranked:
            if roles.get(person_uuid) == "family_member":
                continue
            if score < PROMOTION_LINK_THRESHOLD:
                continue
            node = node_by_uuid.get(person_uuid)
            if node is None:
                continue
            label = str(
                _node_props(node).get("full_name")
                or node.nodeLabel or "this person"
            )
            primary_label = primary_labels.get(
                primary_uuid or "", "the primary target"
            )
            step = {
                "id": _step_id("consider_promotion", person_uuid, None),
                "kind": "consider_promotion",
                "title": f"Promote {label} to family member",
                "detail": (
                    f"{label} has {score} link(s) to {primary_label} — "
                    f"{'; '.join(evidence)}. Promote to family member "
                    "to unlock enrichment; enriching them typically "
                    f"surfaces more links back to {primary_label}."
                ),
                "priority": 2,
                "enricher": None,
                "node_id": node.id,
                "node_uuid": person_uuid,
                "label": label,
                "job_id": None,
                "count": None,
                "action": {
                    "type": "promote",
                    "node_uuid": person_uuid,
                    "roles": ["family_member", "primary_subject"],
                },
                "phase": 2,
                "phase_label": phase_label(2, label),
                "link_strength": score,
                "link_evidence": evidence,
            }
            steps.append(step)
            sort_keys[step["id"]] = (
                2, -score, 0, -1, 2, label.lower(), step["title"],
            )

        phase_lookup = {
            n.uuid: phase_for(n) for n in graph.nodes if n.uuid
        }
        review_steps = self._review_steps(
            sketch_id, user_id, subjects, jobs, node_by_uuid,
            has_primaries=bool(primary_uuids),
            phase_lookup=phase_lookup,
        )
        for step in review_steps:
            steps.append(step)
            sort_keys[step["id"]] = (
                step["phase"], 0, 0, -2, step["priority"],
                (step["label"] or "").lower(), step["title"],
            )

        # Attribution flags from post-enrichment AI validation:
        # data the AI could not corroborate as belonging to the
        # right person needs an investigator decision (phase 0).
        for node in graph.nodes:
            if not node.uuid:
                continue
            props = _node_props(node)
            status = str(props.get("attribution_status") or "").strip()
            if status not in ("contradicted", "unverified"):
                continue
            if str(props.get("attribution_reviewed") or "") in (
                "true", "True", "1",
            ):
                continue
            flags = _parse_json_prop(props.get("ai_flags"))
            flag_text = ""
            if isinstance(flags, list) and flags:
                latest = flags[-1]
                if isinstance(latest, dict):
                    flag_text = str(latest.get("detail") or "")[:200]
            label = str(
                props.get("full_name") or node.nodeLabel or "this node"
            )
            step = {
                "id": _step_id("review_attribution", node.uuid, None),
                "kind": "review_attribution",
                "title": f"Review attribution: {label}",
                "detail": (
                    f"AI validation marked this data {status} — it "
                    "may not reference the correct person. "
                    + (flag_text or "Inspect the evidence before "
                       "relying on it.")
                )[:300],
                "priority": 1 if status == "contradicted" else 2,
                "enricher": None,
                "node_id": node.id,
                "node_uuid": node.uuid,
                "label": label,
                "job_id": None,
                "count": None,
                "action": {
                    "type": "review_attribution",
                    "node_uuid": node.uuid,
                    "attribution_status": status,
                },
                "phase": 0,
                "phase_label": phase_label(0),
                "link_strength": None,
                "link_evidence": [],
            }
            steps.append(step)
            sort_keys[step["id"]] = (
                0, 0, 0, -3, step["priority"], label.lower(),
                step["title"],
            )

        steps.sort(key=lambda s: sort_keys[s["id"]])
        return steps[:_MAX_NEXT_STEPS]

    def executed_enrichers(
        self,
        sketch_id: UUID,
        user_id: UUID,
        node_uuid: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Executed (settled) enricher pairs for UI marking.

        Args:
            sketch_id: Sketch to read.
            user_id: Requesting user (permission-checked for read).
            node_uuid: Restrict to one node's pairs when given
                (merge aliases resolve to the canonical node).

        Returns:
            Rows with enricher, target uuid/label/element id,
            last status, last run time, job id, run count, and
            ``retryable`` (latest job failed — investigator
            retry only).
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        from .execution_guard import executed_enrichers as _executed

        return _executed(self._db, sketch_id, node_uuid=node_uuid)

    def _person_tool_reasons(
        self,
        node: Any,
        adjacency: Dict[str, List[Tuple[str, Any, Any, bool]]],
        documents: List[Any],
        primary_label: str,
        link_suffix: str,
    ) -> List[Tuple[str, int, int, str, str]]:
        """Doctrine-ordered tool steps for one authorized person.

        Every tool runnable on the person is suggested (settled
        jobs suppress repeats in the caller); applicability gates
        keep Indiana-only tools off non-Indiana people, memorial
        tools on the deceased/older, and synthesis tools behind
        a minimum of collected data.

        Args:
            node: The Individual graph node.
            adjacency: Node element id -> (label, neighbor, edge,
                is_outgoing) tuples.
            documents: All Document nodes in the sketch.
            primary_label: The primary target this person's work
                serves (the person themself in Phase 1).
            link_suffix: Phase-2 "why now" evidence sentence, or
                "" for the primary.

        Returns:
            (enricher, order, priority, title, detail) tuples in
            PERSON_TOOL_ORDER.
        """
        props = _node_props(node)
        label = str(props.get("full_name") or node.nodeLabel or "this person")
        neighbors = adjacency.get(node.id, [])
        neighbor_pairs = [(lbl, n) for lbl, n, _e, _o in neighbors]
        neighbor_types = {_node_type(n) for _lbl, n in neighbor_pairs}
        edge_labels = {lbl for lbl, _n in neighbor_pairs}
        locations = [n for _lbl, n in neighbor_pairs if _node_type(n) == "location"]

        has_phones = (
            "phone" in neighbor_types
            or "HAS_PHONE" in edge_labels
            or _has_text(props.get("phones"))
            or _has_text(props.get("phone"))
        )
        has_emails = (
            "email" in neighbor_types
            or "HAS_EMAIL" in edge_labels
            or _has_text(props.get("emails"))
            or _has_text(props.get("email"))
        )
        has_photo = (
            _has_text(props.get("photo_url"))
            or _has_text(props.get("photo_urls"))
            or _has_text(getattr(node, "nodeImage", None))
            or "image" in neighbor_types
            or "HAS_IMAGE" in edge_labels
        )
        has_usernames = (
            "username" in neighbor_types
            or "socialaccount" in neighbor_types
            or _has_text(props.get("usernames"))
            or _has_text(props.get("username"))
        )
        relatives_exist = any(
            _is_person_node(n)
            and lbl in (
                "RELATED_TO", "PARENT_OF", "CHILD_OF", "SPOUSE_OF",
                "SIBLING_OF", "MARRIED_TO",
            )
            for lbl, n in neighbor_pairs
        )
        birth_year = _birth_year(props)
        birth_missing = birth_year is None and not _has_text(
            props.get("birth_date")
        )
        markers = self._document_markers(label, neighbor_pairs, documents)
        indiana = _person_in_indiana(props, locations)
        memorial_applicable = (
            _is_deceased(props)
            or _is_older(props, birth_year)
            or bool(edge_labels & {"HAS_MEMORIAL", "HAS_OBITUARY"})
            or any(
                str(_node_props(n).get("doc_type") or "") in (
                    "Memorial", "Obituary",
                )
                for _lbl, n in neighbor_pairs
                if _node_type(n) == "document"
            )
        )
        data_count = len({n.id for _lbl, n in neighbor_pairs}) + sum(
            1
            for key in (
                "birth_date", "death_date", "age", "photo_url",
                "current_address", "place_of_residence", "phones",
                "emails", "usernames",
            )
            if _has_text(props.get(key))
        )

        reasons: List[Tuple[str, int, int, str, str]] = []

        def add(enricher: str, priority: int, detail: str) -> None:
            reasons.append((
                enricher,
                tool_order_index(enricher),
                priority,
                enrich_title(enricher, label),
                detail + link_suffix,
            ))

        gaps: List[str] = []
        if not has_phones:
            gaps.append("no phone numbers")
        if not relatives_exist:
            gaps.append("no family relationships")
        if not locations:
            gaps.append("no addresses")
        tps_detail = (
            "TruePeopleSearch returns phones, address history, and "
            f"relatives in one pass — the fastest way to fill "
            f"{label}'s contact and family picture."
        )
        if gaps:
            tps_detail += (
                f" Currently missing: {', '.join(gaps)}."
            )
        partials = _uncompleted_phone_partials(props)
        if partials:
            masks = ", ".join(_partial_display(p) for p in partials[:4])
            tps_detail += (
                f" Masked numbers on file ({masks}) are not "
                "completed yet; a full-number source can resolve them."
            )
        add("individual_to_tps", 1, tps_detail)

        if indiana:
            add(
                "individual_to_mycase", 1,
                "Indiana court records carry dated addresses, "
                "marriages, divorces, and children named in "
                f"dissolutions — builds {label}'s timeline and "
                "surfaces family links no people-search engine has.",
            )
            add(
                "individual_to_imll", 2,
                "Marriage licenses name spouses and officiants and "
                f"set the legal name — confirms marriages and "
                f"maiden names for {label}.",
            )

        judy_detail = (
            "Multi-state court-case discovery (JudyRecords, free "
            f"first page) — surfaces cases for {label} outside "
            "Indiana that MyCase cannot see; only corroborated "
            "cases are graphed."
        )
        if indiana:
            judy_detail += (
                " Indiana detail stays authoritative in MyCase."
            )
        add("individual_to_judyrecords", 2, judy_detail)

        thatsthem_detail = (
            "A second people-search source; its masked numbers "
            f"still partially verify candidates for {label}."
        )
        if birth_missing:
            thatsthem_detail += (
                f" No birth date is recorded for {label}; That's "
                "Them records often include one."
            )
        add("individual_to_thatsthem", 2, thatsthem_detail)
        add(
            "individual_to_anywho", 2,
            f"Another people-search source for {label}'s numbers "
            "and address history; cross-checks TruePeopleSearch.",
        )
        add(
            "individual_to_idcrawl", 2,
            f"Finds usernames and accounts tied to {label}, "
            "unlocking account-level photo and profile checks.",
        )
        fps_detail = (
            "Fast People Search corroborates the other engines "
            "and often retains data removed elsewhere — full "
            "phones and emails with first/last-reported dates, "
            f"dated addresses, property facts, and relatives for "
            f"{label}, behind the same verification gate."
        )
        if partials:
            fps_detail += (
                " Its unmasked numbers can complete the masked "
                "partials on file."
            )
        add("individual_to_fastpeoplesearch", 2, fps_detail)
        add(
            "individual_to_email_permutations", 3,
            f"Generates likely email addresses for {label} to "
            "verify — emails unlock Gravatar, account discovery, "
            "and reverse lookups.",
        )

        if has_photo:
            add(
                "individual_to_photos", 2,
                f"A photo of {label} is on file; collection "
                "verifies every source and files Image nodes.",
            )
        elif not has_emails and not has_usernames:
            add(
                "individual_to_photos", 3,
                f"No photo is on file for {label}. The photo "
                "workflow runs email/username discovery first so "
                "Gravatar and social photos can be checked.",
            )
        else:
            add(
                "individual_to_photos", 2,
                f"No photo is on file for {label}; collection "
                "checks Gravatar, accounts, and memorials.",
            )

        if memorial_applicable:
            evidence = (
                f"{label} was born in {birth_year}"
                if birth_year is not None
                else f"{label} is recorded as deceased"
            )
            add(
                "individual_to_findagrave", 2,
                f"{evidence}; memorials link spouses, parents, "
                "and children and often carry obituary text and "
                "photos — family structure from the grave record.",
            )
            add(
                "individual_to_legacy", 2,
                f"{evidence}; obituaries name surviving family, "
                "maiden names, and service details — family "
                "structure in the family's own words.",
            )

        add(
            "individual_to_registries", 3,
            "Gift registries (The Knot, The Bump) name partners "
            f"and wedding/baby event dates for {label} — a "
            "partner and maiden-name lead no people-search "
            "engine carries; only corroborated registries fan "
            "out, namesakes stay review leads.",
        )

        if relatives_exist:
            add(
                "individual_to_family_graph", 3,
                f"Organizes {label}'s relatives and shared "
                "identifiers into the family structure the "
                "primary picture hangs on.",
            )
        if locations and "coresidence" not in markers:
            add(
                "individual_to_coresidence", 3,
                f"Maps who shared {label}'s addresses and when — "
                f"household links are judged against {label}'s "
                "reported tenure, so brief stale overlaps rank low.",
            )
        if data_count >= MIN_FACTS_FOR_SYNTHESIS:
            if "dossier" not in markers:
                add(
                    "individual_to_dossier", 4,
                    f"Assembles everything collected on {label} "
                    "into one cited profile.",
                )
            if "timeline" not in markers:
                add(
                    "individual_to_timeline", 4,
                    f"Builds {label}'s dated timeline from "
                    "addresses, records, and family events.",
                )
        return reasons

    def _entity_reasons(
        self,
        node: Any,
        adjacency: Dict[str, List[Tuple[str, Any, Any, bool]]],
        primary_uuids: List[str],
        primary_labels: Dict[str, str],
        phasing_nodes: Dict[str, Dict[str, Any]],
        phasing_edges: List[Dict[str, Any]],
    ) -> List[Tuple[str, int, int, str, str]]:
        """Deepening steps for one Phone/Email/Username/Location.

        Args:
            node: The entity graph node.
            adjacency: Node element id -> (label, neighbor, edge,
                is_outgoing) tuples.
            primary_uuids: Primary-subject uuids.
            primary_labels: Primary uuid -> display label.
            phasing_nodes: uuid-keyed phasing graph nodes.
            phasing_edges: uuid-keyed phasing graph edges.

        Returns:
            (enricher, order, priority, title, detail) tuples;
            empty for node types with no entity enrichers.
            Enrichers that already ran are filtered by the caller.
        """
        node_type = _effective_node_type(node)
        tools = ENTITY_TOOL_ORDER.get(node_type)
        if not tools:
            return []
        props = _node_props(node)
        label = str(props.get("value") or node.nodeLabel or node_type)
        owners = [
            n for _lbl, n, _e, _o in adjacency.get(node.id, [])
            if _is_person_node(n)
        ]
        owner_label = "the primary target"
        for owner in owners:
            if owner.uuid in primary_uuids:
                owner_label = primary_labels.get(owner.uuid, owner_label)
                break
        else:
            if owners:
                owner_label = str(
                    _node_props(owners[0]).get("full_name")
                    or owners[0].nodeLabel or owner_label
                )
        primary_label = next(
            iter(primary_labels.values()), "the primary target"
        )

        details: Dict[str, Tuple[int, str]] = {}
        if node_type == "phone":
            details = {
                "phone_to_tps": (2,
                    "Reverse lookup identifies who holds this "
                    f"number — confirms whether it really connects "
                    f"{owner_label} to {primary_label}."),
                "phone_to_validator": (3,
                    "Carrier and line-type validation tells "
                    "whether this number can still reach anyone."),
                "phone_to_prior_holder": (3,
                    "Prior holders are judged against reported-date "
                    f"timelines — a holder whose tenure never "
                    f"overlaps {primary_label}'s is noted, not "
                    "enriched."),
                "phone_to_variants": (3,
                    "Searches number variants for additional "
                    "records on this line."),
            }
            if not props.get("cnam_name"):
                details["phone_to_cnam"] = (3,
                    "The caller-ID name (CNAM) registered for "
                    "this number — a holder signal independent "
                    "of people-search records.")
            if not props.get("historic_listing_years"):
                details["phone_to_oldphonebook"] = (3,
                    "Historic phone-book listings (1994–2014) "
                    "date who held this landline and where — "
                    "temporal evidence judged against "
                    f"{primary_label}'s tenure.")
        elif node_type == "email":
            details = {
                "email_to_zehef": (2,
                    "Zehef finds accounts and photos registered "
                    f"to this email — account links back to "
                    f"{primary_label}."),
                "email_to_tps": (2,
                    "Reverse lookup ties this email to "
                    "people-search records and their holders."),
                "email_to_holehe": (3,
                    "Holehe checks where this email is registered "
                    "across sites."),
                "email_to_behindtheemail": (3,
                    "Behind the Email profiles the person behind "
                    "this address."),
            }
            if not (props.get("reputation") or props.get("emailrep")):
                details["email_to_emailrep"] = (3,
                    "EmailRep reputation and first/last-seen "
                    "dates — an account-age and risk signal for "
                    "this address.")
        elif node_type == "username":
            details = {
                "username_to_sherlock": (2,
                    f"Sherlock searches this username across "
                    f"sites for accounts belonging to {owner_label}."),
                "username_to_whatsmyname": (3,
                    "WhatsMyName searches this username across "
                    "sites for matching accounts."),
                "username_to_deepfind": (3,
                    "DeepFind deep-searches this username for "
                    "profiles and mentions."),
            }
        elif node_type == "location":
            _tier, relevance_note = address_relevance(
                node.uuid or "", primary_uuids,
                phasing_nodes, phasing_edges,
            )
            details = {}
            has_coords = (
                props.get("latitude") is not None
                and props.get("longitude") is not None
            )
            if not has_coords:
                details["location_to_geocode"] = (2,
                    "Geocoding pins this address to coordinates — "
                    "the map view, imagery capture, and distance "
                    f"checks against {primary_label}'s other "
                    f"addresses all depend on it. {relevance_note}")
            imagery_kinds = {
                str(_node_props(neighbor).get("imagery_kind") or "")
                for edge_label, neighbor, _edge, _out
                in adjacency.get(node.id, [])
                if edge_label == "HAS_IMAGE"
                and _node_type(neighbor) == "image"
            }
            if not {"satellite", "map", "streetview"} <= imagery_kinds:
                details["location_to_imagery"] = (3,
                    "Satellite, map, and Street View captures "
                    "show the property itself — structure, "
                    "vehicles, and condition as of the Street "
                    f"View capture date. {relevance_note}")
            if "birdseye" not in imagery_kinds:
                details["location_to_birdseye"] = (3,
                    "Bing Bird's Eye oblique imagery shows the "
                    "property from four compass angles — "
                    "facades, outbuildings, and lot layout a "
                    f"top-down view misses. {relevance_note}")
            if not any("historic" in kind for kind in imagery_kinds):
                details["location_to_historic_imagery"] = (3,
                    "Historic satellite vintages show how this "
                    "property changed over the years — structures "
                    "added or removed across the investigation "
                    f"window. {relevance_note}")
            details["location_to_tps"] = (3,
                "Reverse address lookup lists people and "
                "numbers reported at this address, judged "
                f"against {primary_label}'s tenure there. "
                f"{relevance_note}")
            if _is_indiana_location(props):
                details["location_to_beacon"] = (3,
                    "Beacon property records give parcel "
                    "ownership and sale history for this address "
                    f"— who owned the home {primary_label} lived "
                    f"in, and when. {relevance_note}")
        elif node_type == "image":
            sources = props.get("sources") or []
            if not any("yandex" in str(s).lower() for s in sources):
                details["image_to_yandex"] = (3,
                    "Yandex reverse image search finds other "
                    "copies and contexts of this photo — "
                    "profiles and pages using the same image "
                    f"tie back to {primary_label}.")
        elif node_type == "website":
            sources = props.get("sources") or []
            if not (
                props.get("archived_at")
                or any("evidence" in str(s).lower() for s in sources)
            ):
                details["website_to_evidence"] = (3,
                    "Hashed evidence capture preserves this "
                    "page exactly as seen — court-defensible "
                    "bytes with capture metadata, before the "
                    "page changes or disappears.")

        reasons: List[Tuple[str, int, int, str, str]] = []
        for enricher in tools:
            if enricher not in details:
                continue
            priority, detail = details[enricher]
            reasons.append((
                enricher,
                tool_order_index(enricher),
                priority,
                enrich_title(enricher, label),
                detail,
            ))
        return reasons

    def _prerequisite_steps(
        self,
        jobs: List[Any],
        node_by_uuid: Dict[str, Any],
        ledger: Optional[Dict[Tuple[str, str], Any]] = None,
    ) -> List[Tuple[str, Any, int, str, str]]:
        """Ordinary steps for prerequisites of incomplete runs.

        Under the no-rerun rule (Track H1) an incomplete pair is
        settled: it never reappears, and running a prerequisite
        never unlocks a re-run of the original. A prerequisite
        tool the incomplete run suggested is still worth running
        on its own merits when it has never executed on the
        target (e.g. email discovery after photo collection
        could not check Gravatar), so each never-executed
        prerequisite becomes a normal step carrying that context.

        Args:
            jobs: Enrichment jobs for the sketch (newest first).
            node_by_uuid: Graph nodes indexed by durable uuid.
            ledger: Run ledger from ``run_ledger.build_ledger``.

        Returns:
            (enricher, node, priority, title, detail) tuples.
        """
        reasons: List[Tuple[str, Any, int, str, str]] = []
        seen: Set[Tuple[str, str]] = set()
        if ledger is None:
            ledger = {}
        jobs_by_id = {
            str(getattr(j, "id", "")): j for j in jobs
        }
        for (original_enricher, target), entry in sorted(ledger.items()):
            if entry.last_status != "incomplete":
                continue
            node = node_by_uuid.get(target)
            if node is None:
                continue
            original_job = jobs_by_id.get(entry.last_job_id or "")
            outcome = (
                getattr(original_job, "outcome", None) or {}
                if original_job is not None else {}
            )
            if not isinstance(outcome, dict):
                continue
            prerequisites = [
                str(p)
                for p in (outcome.get("suggested_prerequisites") or [])
                if str(p) and str(p) != original_enricher
            ]
            if not prerequisites:
                continue
            props = _node_props(node)
            label = str(
                props.get("full_name") or node.nodeLabel or "this person"
            )
            goal = (
                "photo collection"
                if original_enricher == "individual_to_photos"
                else original_enricher
            )
            unchecked = ", ".join(entry.unchecked_sources[:4])
            for enricher in prerequisites:
                if (enricher, target) in ledger:
                    # Prerequisite already executed: settled too.
                    continue
                key = (enricher, target)
                if key in seen:
                    continue
                seen.add(key)
                title = enrich_title(enricher, label)
                detail = (
                    f"Suggested after {goal} ended incomplete"
                    + (f" (not checked: {unchecked})" if unchecked else "")
                    + f". {original_enricher} is settled and will "
                    "not re-run; run this tool on its own merits "
                    "if its data is still needed."
                )
                reasons.append((enricher, node, 2, title, detail[:300]))
        return reasons

    # Pre-H1 name; kept so older callers keep working.
    _incomplete_prerequisites = _prerequisite_steps

    def _document_markers(
        self,
        label: str,
        neighbors: List[Tuple[str, Any]],
        documents: List[Any],
    ) -> Set[str]:
        """Which generated documents already exist for a subject.

        A document counts when it is linked to the subject (by its
        HAS_DOSSIER / HAS_TIMELINE edge or a title marker) or when a
        sketch Document's title names the subject with the marker
        (e.g. "Dossier: Jane Doe").

        Args:
            label: Subject display name.
            neighbors: (edge label, neighbor) pairs for the subject.
            documents: All Document nodes in the sketch.

        Returns:
            Subset of {"dossier", "timeline", "coresidence"}.
        """
        markers: Set[str] = set()
        for edge_label, neighbor in neighbors:
            if _node_type(neighbor) != "document":
                continue
            if edge_label == "HAS_DOSSIER":
                markers.add("dossier")
            if edge_label == "HAS_TIMELINE":
                markers.add("timeline")
            markers.update(_title_markers(_document_title(neighbor)))
        lowered = label.lower()
        for doc in documents:
            title = _document_title(doc)
            if lowered and lowered in title.lower():
                markers.update(_title_markers(title))
        return markers

    def _review_steps(
        self,
        sketch_id: UUID,
        user_id: UUID,
        subjects: List[Any],
        jobs: List[Any],
        node_by_uuid: Dict[str, Any],
        has_primaries: bool = True,
        phase_lookup: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Non-enricher steps: retries, merges, contradictions.

        Merge/contradiction steps are investigator decisions
        (phase 0). Retries inherit their target's phase. The
        legacy identifier-based promotion suggestion survives
        only when the sketch has no primary subject to rank
        links against; with a primary, promotions come from the
        link-strength rule in ``suggest_next_steps``.

        Args:
            sketch_id: Sketch being reviewed.
            user_id: Requesting user.
            subjects: Subject rows for the sketch.
            jobs: Enrichment jobs for the sketch (newest first).
            node_by_uuid: Graph nodes indexed by durable uuid.
            has_primaries: Whether any primary_subject exists.
            phase_lookup: uuid -> phase info tuple (or None).

        Returns:
            Step dicts in the shared next-step contract.
        """
        steps: List[Dict[str, Any]] = []
        phase_lookup = phase_lookup or {}

        def phase_fields(node_uuid: Optional[str]) -> Dict[str, Any]:
            info = phase_lookup.get(node_uuid or "")
            if info is None:
                return {
                    "phase": 0,
                    "phase_label": phase_label(0),
                    "link_strength": None,
                    "link_evidence": [],
                }
            return {
                "phase": info[0],
                "phase_label": info[1],
                "link_strength": info[2],
                "link_evidence": info[3],
            }

        # Investigator retry steps (Track H1): only a pair whose
        # LATEST job failed earns one — a failed job superseded
        # by a successful retry (or any later job) is history,
        # not an open action. Retry is investigator-only; the
        # step's retry_job action is executed from the UI, never
        # by the AI.
        from .run_ledger import build_ledger as _build_ledger

        _nodes = {
            uuid_: {
                "label": getattr(n, "nodeLabel", "") or "",
                "type": _effective_node_type(n),
                "props": _node_props(n),
            }
            for uuid_, n in node_by_uuid.items()
        }
        _ledger = _build_ledger(jobs, _nodes, [])
        latest_failed_ids = {
            entry.last_job_id
            for entry in _ledger.values()
            if entry.last_status == "failed" and entry.last_job_id
        }
        failed = [
            j for j in jobs
            if _enum_value(j.status) == "failed"
            and str(j.id) in latest_failed_ids
        ]
        for job in failed[:_MAX_FAILED_JOB_STEPS]:
            targets = list(job.target_node_uuids or [])
            node = node_by_uuid.get(targets[0]) if targets else None
            label = None
            if getattr(job, "target_labels", None):
                label = job.target_labels[0]
            elif node is not None:
                label = node.nodeLabel
            steps.append({
                "id": _step_id("retry_failed_job", str(job.id), job.enricher_name),
                "kind": "retry_failed_job",
                "title": f"Retry {job.enricher_name}",
                "detail": (
                    (job.error or "The last run failed.")[:200]
                    + " Investigator-only retry of a failed job; "
                    "the pair stays settled for AI/next steps."
                ),
                "priority": 2,
                "enricher": job.enricher_name,
                "node_id": node.id if node is not None else None,
                "node_uuid": targets[0] if targets else None,
                "label": label,
                "job_id": str(job.id),
                "count": None,
                "action": {"type": "retry_job", "job_id": str(job.id)},
                **phase_fields(targets[0] if targets else None),
            })

        pending_candidates = self._candidate_repo.get_by_sketch(
            sketch_id, status=MergeCandidateStatus.PROPOSED
        )
        if pending_candidates:
            count = len(pending_candidates)
            steps.append({
                "id": _step_id("review_merge_candidates", "", None),
                "kind": "review_merge_candidates",
                "title": "Review merge candidates",
                "detail": (
                    f"{count} merge candidate(s) await an "
                    "approve/reject decision."
                ),
                "priority": 1,
                "enricher": None,
                "node_id": None,
                "node_uuid": None,
                "label": None,
                "job_id": None,
                "count": count,
                "action": {"type": "open_review", "section": "merges"},
                **phase_fields(None),
            })

        contradictions = [
            c for c in self.find_contradictions(sketch_id, user_id)
            if not c.get("resolved")
        ]
        if contradictions:
            count = len(contradictions)
            steps.append({
                "id": _step_id("resolve_contradictions", "", None),
                "kind": "resolve_contradictions",
                "title": "Resolve contradictions",
                "detail": (
                    f"{count} contradiction(s) — conflicting values "
                    "or identity conflicts — need review."
                ),
                "priority": 1,
                "enricher": None,
                "node_id": None,
                "node_uuid": None,
                "label": None,
                "job_id": None,
                "count": count,
                "action": {
                    "type": "open_review",
                    "section": "contradictions",
                },
                **phase_fields(None),
            })

        if not has_primaries:
            # No primary to rank links against: keep the legacy
            # identifier-based promotion suggestion.
            for subject in subjects:
                if _enum_value(subject.role) in _AUTHORIZED_ROLES:
                    continue
                node = node_by_uuid.get(subject.node_uuid)
                if node is None:
                    continue
                props = _node_props(node)
                found = [
                    name
                    for name, keys in (
                        ("phone", ("phone", "phones")),
                        ("email", ("email", "emails")),
                        ("birth_date", ("birth_date",)),
                    )
                    if any(_has_text(props.get(k)) for k in keys)
                ]
                if not found:
                    continue
                label = subject.node_label or node.nodeLabel
                steps.append({
                    "id": _step_id("consider_promotion", subject.node_uuid, None),
                    "kind": "consider_promotion",
                    "title": f"Consider promoting {label}",
                    "detail": (
                        f"{label} is a restricted related person "
                        f"carrying {', '.join(found)}; promote to family "
                        "member or primary subject to unlock enrichment."
                    ),
                    "priority": 3,
                    "enricher": None,
                    "node_id": node.id,
                    "node_uuid": subject.node_uuid,
                    "label": label,
                    "job_id": None,
                    "count": None,
                    "action": {
                        "type": "promote",
                        "node_uuid": subject.node_uuid,
                        "roles": ["family_member", "primary_subject"],
                    },
                    **phase_fields(subject.node_uuid),
                })
        return steps

    # --- Review queue -----------------------------------------------------

    def generate_marriage_candidates(
        self, sketch_id: UUID, user_id: UUID, graph: Any = None
    ) -> List[Dict[str, Any]]:
        """Propose merge candidates for marriage-linked pairs.

        A license-linked maiden/married pair must reach the
        investigator even when no host resolution run has
        happened since the license arrived. Generation is
        idempotent: pairs with any existing candidate (open,
        rejected, executed, failed) are skipped — an
        investigator rejection is never re-proposed. Requires
        update permission; read-only callers get an empty list.

        Returns:
            Summaries of newly proposed candidates.
        """
        try:
            self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        except Exception:  # noqa: BLE001 - read-only users skip generation
            return []
        if graph is None:
            _, _, graph = self._graph_uuid_sets(sketch_id)
        pairs = marriage_linked_pairs(graph)
        if not pairs:
            return []
        from . import create_merge_candidate_service

        service = create_merge_candidate_service(self._db)
        created: List[Dict[str, Any]] = []
        for node_a, node_b, evidence in pairs:
            a_uuid, b_uuid = str(node_a.uuid), str(node_b.uuid)
            if self._candidate_repo.find_pair(sketch_id, a_uuid, b_uuid):
                continue
            props_a, props_b = _node_props(node_a), _node_props(node_b)
            conflicting: List[Any] = []
            if _birth_values_conflict([
                str(props_a.get("birth_date") or ""),
                str(props_b.get("birth_date") or ""),
            ]):
                conflicting.append({
                    "field": "birth_date",
                    "a": str(props_a.get("birth_date") or ""),
                    "b": str(props_b.get("birth_date") or ""),
                })
            strong = evidence.get("strength") == "strong"
            reasons = [
                f"Marriage license ({evidence.get('license_label')}) "
                f"links maiden name {node_a.nodeLabel} to married "
                f"name {node_b.nodeLabel} — same person pre/post "
                "marriage."
            ]
            if evidence.get("corroborators"):
                reasons.append(
                    "Corroborated by: "
                    + "; ".join(evidence["corroborators"])
                )
            else:
                reasons.append(
                    "No independent corroborator aligns yet; "
                    "investigator review required."
                )
            candidate = service.propose(
                sketch_id,
                a_uuid,
                b_uuid,
                node_a_label=node_a.nodeLabel,
                node_b_label=node_b.nodeLabel,
                confidence=0.92 if strong else 0.7,
                matching_identifiers=[{
                    "field": "marriage_license",
                    "license": evidence.get("license_label"),
                    "license_id": evidence.get("license_id"),
                    "maiden_surname": evidence.get("maiden_surname"),
                    "married_surname": evidence.get("married_surname"),
                    "corroborators": evidence.get("corroborators") or [],
                    "strength": evidence.get("strength"),
                }],
                conflicting_identifiers=conflicting,
                reasons=reasons,
                decision_source="marriage_license",
            )
            created.append({
                "id": str(candidate.id),
                "node_a_label": node_a.nodeLabel,
                "node_b_label": node_b.nodeLabel,
                "confidence": candidate.confidence,
            })
        return created

    def review_queue(self, sketch_id: UUID, user_id: UUID) -> Dict[str, Any]:
        """Everything awaiting an investigator decision in one place.

        Every item carries ``first_seen_at`` — when its underlying
        evidence first existed (candidate/observation created, node
        collected) — so the triage UI can show honest ages and
        stale highlighting instead of read-time stamps.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        _, _, graph = self._graph_uuid_sets(sketch_id)
        # Marriage-linked pairs become candidates on sight, so a
        # license that arrived after the last host resolution
        # still reaches the investigator (idempotent).
        self.generate_marriage_candidates(sketch_id, user_id, graph=graph)
        collected_by_uuid = {
            n.uuid: node_props_dict(n).get("collected_at")
            for n in graph.nodes
            if n.uuid
        }

        def _nodes_first_seen(*uuids: Optional[str]) -> Optional[str]:
            return _earliest_iso(*[
                collected_by_uuid.get(u) for u in uuids if u
            ])

        graph_uuids = {str(n.uuid) for n in graph.nodes if n.uuid}
        candidates = [
            c for c in self._candidate_repo.get_by_sketch(
                sketch_id, status=MergeCandidateStatus.PROPOSED
            )
            # A candidate whose node merged away (or was deleted)
            # can never execute; never present it as decidable.
            if (
                getattr(c, "node_a_uuid", None) is None
                or str(c.node_a_uuid) in graph_uuids
            )
            and (
                getattr(c, "node_b_uuid", None) is None
                or str(c.node_b_uuid) in graph_uuids
            )
        ]
        suggestions = self._suggestion_repo.get_pending(sketch_id)
        flagged_nodes = [
            {
                "node_uuid": n.uuid,
                "label": n.nodeLabel,
                "reason": node_props_dict(n).get("review_reason"),
                "first_seen_at": _iso_or_none(
                    node_props_dict(n).get("collected_at")
                ),
            }
            for n in graph.nodes
            if node_props_dict(n).get("needs_review")
        ]
        failed_jobs = [
            j for j in self._job_repo.get_by_sketch(sketch_id, limit=50)
            if j.status.value in ("failed",)
        ]
        relationship_suggestions = self.suggest_relationships(
            sketch_id, user_id
        )
        for suggestion in relationship_suggestions:
            suggestion.setdefault(
                "first_seen_at",
                _nodes_first_seen(
                    suggestion.get("node_a_uuid"),
                    suggestion.get("node_b_uuid"),
                ),
            )
        shared_identifiers = self.shared_identifier_items(
            sketch_id, user_id
        )
        for item in shared_identifiers:
            holder_uuids = [
                h.get("uuid") for h in item.get("holders") or []
            ]
            item.setdefault(
                "first_seen_at",
                _nodes_first_seen(
                    (item.get("identifier") or {}).get("uuid"),
                    *holder_uuids,
                ),
            )
        next_steps = self.suggest_next_steps(sketch_id, user_id)
        for step in next_steps:
            step.setdefault(
                "first_seen_at",
                _nodes_first_seen(step.get("node_uuid")),
            )
        return {
            "merge_candidates": [
                {
                    "id": str(c.id),
                    "node_a_label": c.node_a_label,
                    "node_b_label": c.node_b_label,
                    "confidence": c.confidence,
                    "matching_identifiers": c.matching_identifiers,
                    "conflicting_identifiers": c.conflicting_identifiers,
                    "reasons": c.reasons,
                    "first_seen_at": _iso_or_none(
                        getattr(c, "created_at", None)
                    ),
                }
                for c in candidates
            ],
            "collection_suggestions": [
                {
                    "id": str(s.id),
                    "suggested_name": s.suggested_name,
                    "rule_name": s.rule_name,
                    "member_count": len(s.member_uuids or []),
                    "first_seen_at": _iso_or_none(
                        getattr(s, "created_at", None)
                    ),
                }
                for s in suggestions
            ],
            "relationship_suggestions": relationship_suggestions,
            "shared_identifiers": shared_identifiers,
            "contradictions": self.find_contradictions(sketch_id, user_id),
            "flagged_nodes": flagged_nodes,
            "failed_jobs": [
                {"id": str(j.id), "enricher": j.enricher_name,
                 "error": (j.error or "")[:200],
                 "first_seen_at": _iso_or_none(
                     getattr(j, "created_at", None)
                 )}
                for j in failed_jobs
            ],
            "next_steps": next_steps,
        }


def create_review_service(db: Session) -> ReviewService:
    from ..repositories import InvestigationRepository
    from .audit_service import create_audit_service

    return ReviewService(
        db,
        SketchRepository(db),
        InvestigationRepository(db),
        ObservationRepository(db),
        MergeCandidateRepository(db),
        EnrichmentJobRepository(db),
        PrimarySubjectRepository(db),
        CollectionSuggestionRepository(db),
        audit_service=create_audit_service(db),
        contradiction_review_repo=ContradictionReviewRepository(db),
        suggestion_review_repo=SuggestionReviewRepository(db),
    )
