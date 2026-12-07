"""Surname-variant backfill from in-graph marriage/divorce evidence.

Track J3 (Mat, 2026-12-07): subjects with existing marriage or
divorce evidence in the graph get surname variants derived from
that evidence, so name-searching enrichers re-eligible against
the new surname instead of staying blind to records filed under
it. Derivation is evidence-only — a variant is added only when
a record names the subject under the other surname:

- Marriage-license nodes (``License`` with applicant_1 /
  applicant_2 props, linked HOLDS_LICENSE): the applicant whose
  first name agrees with the subject is the subject applicant.
  Their surname, when different from the subject's primary
  surname, is a ``marriage_license`` variant (direct evidence).
  The other applicant's surname is the subject's likely married
  name — an inferred ``marriage_license`` variant (a license
  alone does not prove a name change).
- Dissolution / marriage CourtCase nodes (linked
  INVOLVED_IN, case_type hints dissolution or marriage): the
  subject's own party entry (first-name agreement, middle
  initial agreement when both sides carry one) under a
  different surname is a ``mycase_dissolution`` /
  ``mycase_marriage`` variant. The counterparty alone never
  yields a variant.
- Maiden-name records (Track K5): an Individual carrying
  ``maiden_name`` derives that surname as a
  ``maiden_name_record`` variant; symmetrically, a married
  surname recorded alongside the maiden name derives as a
  variant relative to a maiden primary surname.

Every derived variant carries its citation (license number /
case number / maiden-name record) and the record's source URL.
Nothing is invented: no matching record entry, no variant.

Graph shape (plain dicts, uuid-keyed), matching ``run_ledger``:

- ``nodes``: ``{uuid: {"label": str, "type": str, "props": dict}}``
- ``edges``: list of ``{"source": uuid, "target": uuid,
  "label": str, "props": dict}``
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .run_ledger import surname_variants_of

_DISSOLUTION_HINTS = (
    "dissolution", "divorce", "domestic relations", "dr -", "dc -",
)
_MARRIAGE_HINTS = ("marriage",)

# Nickname -> formal first name (subset mirrored from
# enrichers/osint_common NICKNAME_TO_FORMAL; first-name
# agreement for party matching only).
_NICKNAME_TO_FORMAL = {
    "jim": "james", "jimmy": "james", "jamie": "james",
    "bob": "robert", "bobby": "robert", "rob": "robert",
    "bill": "william", "billy": "william", "will": "william",
    "tom": "thomas", "tommy": "thomas",
    "dick": "richard", "rick": "richard", "ricky": "richard",
    "mike": "michael", "mickey": "michael",
    "dave": "david", "davey": "david",
    "joe": "joseph", "joey": "joseph",
    "dan": "daniel", "danny": "daniel",
    "chris": "christopher",
    "matt": "matthew",
    "nick": "nicholas", "nicky": "nicholas",
    "sam": "samuel", "sammy": "samuel",
    "ben": "benjamin",
    "alex": "alexander",
    "andy": "andrew", "drew": "andrew",
    "josh": "joshua",
    "zach": "zachary", "zack": "zachary",
    "steve": "steven",
    "johnny": "john", "jack": "john", "jake": "john",
    "hank": "henry", "harry": "henry",
    "charlie": "charles", "chuck": "charles",
    "ed": "edward", "eddie": "edward", "ted": "edward",
    "fred": "frederick",
    "frank": "francis",
    "greg": "gregory",
    "jerry": "gerald",
    "larry": "lawrence",
    "ron": "ronald", "ronnie": "ronald",
    "don": "donald",
    "ray": "raymond",
    "pete": "peter",
    "pat": "patrick",
    "tony": "anthony",
    "jeff": "jeffrey",
    "ken": "kenneth", "kenny": "kenneth",
    "tim": "timothy", "timmy": "timothy",
    "phil": "philip",
    "randy": "randall",
    "nate": "nathan",
    "kate": "katherine", "kathy": "katherine", "katie": "katherine",
    "liz": "elizabeth", "beth": "elizabeth", "betty": "elizabeth",
    "becky": "rebecca",
    "maggie": "margaret", "peggy": "margaret",
    "sandy": "sandra",
    "sue": "susan",
    "sally": "sarah", "sadie": "sarah",
    "jenny": "jennifer",
    "jessie": "jessica",
    "tina": "christina",
    "shelly": "michelle", "shelley": "michelle",
    "debbie": "deborah", "deb": "deborah",
    "cathy": "catherine",
    "cindy": "cynthia",
    "mandy": "amanda",
    "gabby": "gabrielle",
    "jackie": "jacqueline",
    "vicki": "victoria", "vickie": "victoria",
    "jill": "jillian",
    "gail": "abigail",
    "molly": "mary",
    "bobbie": "roberta",
}


def _tokens(name: Any) -> List[str]:
    """Lowercase alphabetic tokens of a name string."""
    return re.findall(r"[a-z]+", str(name or "").lower())


def _surname_key(value: Any) -> str:
    """Surname comparison key (last alphabetic token)."""
    tokens = _tokens(value)
    return tokens[-1] if tokens else ""


def _display_surname(value: Any) -> str:
    """Title-cased surname display form (last token of the input).

    Callers pass full party/applicant names; the surname is the
    final token, matching the surname-key semantics used by
    the verification gate.
    """
    tokens = _tokens(value)
    if not tokens:
        return ""
    token = tokens[-1]
    return token.title() if len(token) > 1 else token.upper()


def _first_name_agrees(subject_first: str, party_first: str) -> bool:
    """First-name agreement (exact or nickname/formal pair)."""
    a = _tokens(subject_first)
    b = _tokens(party_first)
    if not a or not b:
        return False
    fa, fb = a[0], b[0]
    if fa == fb:
        return True
    return (
        _NICKNAME_TO_FORMAL.get(fa, fa) == _NICKNAME_TO_FORMAL.get(fb, fb)
        or _NICKNAME_TO_FORMAL.get(fa) == fb
        or _NICKNAME_TO_FORMAL.get(fb) == fa
    )


def _parse_party_name(
    name: Any,
) -> Tuple[str, List[str], str, str]:
    """(first, middles, surname display, surname key) for a party.

    Court/marriage records list parties surname-first with a
    comma ("JOHNSON, FARRAH L."); search-result names are
    first-first ("Farrah L Johnson"). Both shapes parse to the
    same parts so matching never mistakes the surname for the
    first name.
    """
    raw = str(name or "")
    if "," in raw:
        surname_part, rest = raw.split(",", 1)
        surname_tokens = _tokens(surname_part)
        rest_tokens = _tokens(rest)
        first = rest_tokens[0] if rest_tokens else ""
        middles = rest_tokens[1:]
        surname_key = surname_tokens[-1] if surname_tokens else ""
        display = " ".join(
            t.title() if len(t) > 1 else t.upper()
            for t in surname_tokens
        )
        return first, middles, display, surname_key
    tokens = _tokens(raw)
    if not tokens:
        return "", [], "", ""
    if len(tokens) == 1:
        return tokens[0], [], "", ""
    surname_token = tokens[-1]
    display = (
        surname_token.title() if len(surname_token) > 1
        else surname_token.upper()
    )
    return tokens[0], tokens[1:-1], display, surname_token


def _party_matches_subject(
    party_name: str,
    subject_first: str,
    subject_middles: Sequence[str],
) -> bool:
    """True when a record party entry is the subject.

    First name must agree (nickname-aware); when both sides
    carry a middle initial they must agree (a conflicting
    middle initial means a different person — same rule as the
    verification gate). Surname-first record formats parse
    through ``_parse_party_name``.
    """
    first, middles, _display, surname_key = _parse_party_name(party_name)
    if not first or not surname_key:
        return False
    if not _first_name_agrees(subject_first, first):
        return False
    subject_initials = {
        t[0] for t in _tokens(" ".join(subject_middles)) if t
    }
    party_initials = {t[0] for t in middles if t}
    if subject_initials and party_initials:
        return bool(subject_initials & party_initials)
    return True


def _subject_name_parts(
    props: Dict[str, Any], label: str
) -> Tuple[str, List[str], str]:
    """(first, middles, primary surname key) for one person node."""
    full = str(props.get("full_name") or label or "")
    tokens = _tokens(full)
    first = str(props.get("first_name") or "").strip()
    if not first and tokens:
        first = tokens[0].title()
    middles: List[str] = []
    middle_raw = str(props.get("middle_name") or "").strip()
    if middle_raw:
        middles = [t.title() for t in _tokens(middle_raw)]
    elif len(tokens) >= 3:
        middles = [t.title() for t in tokens[1:-1]]
    primary_key = _surname_key(props.get("last_name")) or (
        tokens[-1] if len(tokens) >= 2 else ""
    )
    return first, middles, primary_key


def _record_url(props: Dict[str, Any]) -> str:
    """Best source URL on an evidence node."""
    for key in ("source_url", "url", "record_url"):
        value = str(props.get(key) or "").strip()
        if value:
            return value
    urls = props.get("source_urls")
    if isinstance(urls, list):
        for value in urls:
            if str(value or "").strip():
                return str(value).strip()
    return ""


def _variant(
    surname: str,
    source: str,
    citation: str,
    source_url: str,
    full_name: str = "",
    inferred: bool = False,
) -> Dict[str, Any]:
    """One derived variant dict (node-prop contract shape)."""
    return {
        "surname": _display_surname(surname),
        "surname_key": _surname_key(surname),
        "full_name": full_name,
        "source": source,
        "source_url": source_url,
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "inferred": inferred,
        "citation": citation[:300],
    }


def _license_variants(
    props: Dict[str, Any],
    subject_first: str,
    subject_middles: Sequence[str],
    primary_key: str,
    known_keys: set,
) -> List[Dict[str, Any]]:
    """Variants derived from one marriage-license node."""
    applicants = [
        str(props.get(key) or "").strip()
        for key in ("applicant_1", "applicant_2")
    ]
    applicants = [a for a in applicants if a]
    if len(applicants) < 2:
        return []
    subject_applicant = None
    for applicant in applicants:
        if _party_matches_subject(applicant, subject_first, subject_middles):
            if subject_applicant is not None:
                return []  # ambiguous: both applicants match
            subject_applicant = applicant
    if subject_applicant is None:
        return []
    other = next(a for a in applicants if a != subject_applicant)
    license_ref = str(
        props.get("license_number") or props.get("license_id") or ""
    ).strip() or "unknown"
    source_url = _record_url(props)
    out: List[Dict[str, Any]] = []
    _sfirst, _smid, subject_display, subject_surname_key = (
        _parse_party_name(subject_applicant)
    )
    if (
        subject_surname_key
        and subject_surname_key != primary_key
        and subject_surname_key not in known_keys
    ):
        out.append(_variant(
            subject_display,
            "marriage_license",
            f"Indiana marriage license {license_ref} lists the "
            f"subject as applicant '{subject_applicant}'",
            source_url,
            full_name=(
                f"{subject_first} {subject_display}".strip()
            ),
        ))
        known_keys.add(subject_surname_key)
    _ofirst, _omid, spouse_display, spouse_surname_key = (
        _parse_party_name(other)
    )
    if (
        spouse_surname_key
        and spouse_surname_key != primary_key
        and spouse_surname_key not in known_keys
    ):
        out.append(_variant(
            spouse_display,
            "marriage_license",
            f"Spouse surname from Indiana marriage license "
            f"{license_ref} (spouse applicant '{other}'); a "
            f"license alone does not prove the subject took "
            f"this name",
            source_url,
            full_name=f"{subject_first} {spouse_display}".strip(),
            inferred=True,
        ))
        known_keys.add(spouse_surname_key)
    return out


def _case_variants(
    props: Dict[str, Any],
    subject_first: str,
    subject_middles: Sequence[str],
    primary_key: str,
    known_keys: set,
) -> List[Dict[str, Any]]:
    """Variants derived from one dissolution/marriage case node."""
    case_type_text = (
        f"{props.get('case_type') or ''} {props.get('subtype') or ''}"
    ).lower()
    is_dissolution = any(h in case_type_text for h in _DISSOLUTION_HINTS)
    is_marriage = any(h in case_type_text for h in _MARRIAGE_HINTS)
    if not (is_dissolution or is_marriage):
        return []
    source = "mycase_dissolution" if is_dissolution else "mycase_marriage"
    case_number = str(props.get("case_number") or "").strip() or "unknown"
    source_url = _record_url(props)
    parties_raw = props.get("parties") or []
    if isinstance(parties_raw, str):
        parties_raw = [parties_raw]
    out: List[Dict[str, Any]] = []
    for party in parties_raw:
        if isinstance(party, dict):
            party_name = str(party.get("name") or "").strip()
        else:
            party_name = str(party or "").strip()
        if not party_name:
            continue
        if not _party_matches_subject(
            party_name, subject_first, subject_middles
        ):
            continue
        _pfirst, _pmid, surname_display, surname_key = (
            _parse_party_name(party_name)
        )
        if (
            not surname_key
            or surname_key == primary_key
            or surname_key in known_keys
        ):
            continue
        out.append(_variant(
            surname_display,
            source,
            f"MyCase {case_number} lists the subject as party "
            f"'{party_name}'",
            source_url,
            full_name=f"{subject_first} {surname_display}".strip(),
        ))
        known_keys.add(surname_key)
    return out


def _maiden_variant_records(props: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Maiden-name variant records for one person (Track K5).

    Delegates to services/name_variants; falls back to loading
    the sibling file when this module is imported standalone
    (tests), mirroring the chat gate loader.
    """
    try:
        from .name_variants import derive_maiden_variants
    except Exception:
        import importlib.util
        import sys
        from pathlib import Path

        path = Path(__file__).with_name("name_variants.py")
        spec = importlib.util.spec_from_file_location(
            "flowsint_core.core.services.name_variants", path
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules.setdefault(spec.name, module)
        spec.loader.exec_module(module)  # type: ignore[union-attr]
        derive_maiden_variants = module.derive_maiden_variants
    return derive_maiden_variants(props)


def derive_variants(
    nodes: Dict[str, Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
) -> Dict[str, List[Dict[str, Any]]]:
    """Derive surname variants from in-graph marriage/divorce evidence.

    Args:
        nodes: uuid -> {label, type, props}.
        edges: Uuid-keyed edge dicts.

    Returns:
        {person_uuid: [new variant dicts]} — only variants not
        already on the node. Empty when the graph holds no
        qualifying evidence (nothing is invented).
    """
    adjacency: Dict[str, List[Tuple[str, str]]] = {}
    for edge in edges:
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        label = str(edge.get("label") or "").upper()
        if not source or not target:
            continue
        adjacency.setdefault(source, []).append((label, target))
        adjacency.setdefault(target, []).append((label, source))

    derived: Dict[str, List[Dict[str, Any]]] = {}
    for uuid_, node in nodes.items():
        if str(node.get("type") or "").lower() != "individual":
            continue
        props = node.get("props") or {}
        first, middles, primary_key = _subject_name_parts(
            props, str(node.get("label") or "")
        )
        if not first or not primary_key:
            continue
        known_keys = set(surname_variants_of(props))
        found: List[Dict[str, Any]] = []
        # Track K5: maiden_name on the node itself derives a
        # variant (and a recorded married surname derives
        # symmetrically). surname_variants_of does not include
        # the maiden surname, so a maiden variant is correctly
        # "new" until applied.
        for record in _maiden_variant_records(props):
            key = str(record.get("surname_key") or "")
            if not key or key == primary_key or key in known_keys:
                continue
            found.append(_variant(
                str(record.get("surname") or ""),
                "maiden_name_record",
                str(record.get("citation") or "maiden_name recorded on node"),
                str(record.get("source_url") or ""),
                full_name=str(record.get("full_name") or ""),
            ))
            known_keys.add(key)
        for label, other_uuid in adjacency.get(uuid_, []):
            other = nodes.get(other_uuid) or {}
            other_props = other.get("props") or {}
            other_type = str(other.get("type") or "").lower()
            if label == "HOLDS_LICENSE" and other_type == "license":
                found.extend(_license_variants(
                    other_props, first, middles, primary_key, known_keys
                ))
            elif label == "INVOLVED_IN" and other_type == "courtcase":
                found.extend(_case_variants(
                    other_props, first, middles, primary_key, known_keys
                ))
        if found:
            derived[uuid_] = found
    return derived
