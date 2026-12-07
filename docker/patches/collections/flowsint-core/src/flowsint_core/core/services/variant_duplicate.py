"""Variant-duplicate detection (Track K2/K3).

A *variant duplicate* is a person record that models an alternate
surname of an existing authorized subject as a separate person —
the 2026-12-07 defect: primary "Racheal Kimberling" existed, and
the assistant created "Racheal Strickland" as a new candidate
instead of adding Strickland as a surname variant.

Detection verdicts:

- ``hard`` — the candidate's surname is tied to an authorized
  subject by stored evidence: a ``name_variants`` record, an
  ``alternate_surnames`` / seed-anchor entry, a ``maiden_name``
  (or recorded married surname) linkage in either direction, or
  an exact variant ``full_name`` match. Creation is refused with
  a redirect to ``add_name_variant`` / merge.
- ``soft`` — first name agrees (nickname-aware) and the middle
  initials match (both present), or the birth month/year
  matches, but the surname differs and no variant evidence
  exists yet. Creation is refused with a propose-variant
  response unless the caller supplies distinct-person evidence;
  with such evidence the node is created as a candidate stamped
  ``variant_suspect_of`` so review can surface it.

Distinct-person evidence always wins: a middle-initial conflict,
a birth month/year conflict, or a generational-suffix conflict
means the candidate is treated as a genuinely different person
and no verdict is returned. Same-surname duplicates are out of
scope here — the plain duplicate guards and merge-candidate
resolution own those.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from .enrichment_gate import AUTHORIZED_ROLES, enrichment_explicitly_disallowed
from .name_normalization import parse_person_name
from .name_variants import (
    maiden_surname_of,
    primary_surname_key,
    surname_evidence,
    surname_key,
    variant_full_names,
)

#: Nickname -> formal first name (mirrors merge execution).
NICKNAME_TO_FORMAL: Dict[str, str] = {
    "jim": "james", "jimmy": "james", "bob": "robert",
    "rob": "robert", "bill": "william", "will": "william",
    "tom": "thomas", "rick": "richard", "dick": "richard",
    "mike": "michael", "dave": "david", "joe": "joseph",
    "dan": "daniel", "chris": "christopher", "matt": "matthew",
    "mat": "mathew", "nick": "nicholas", "sam": "samuel",
    "ben": "benjamin", "alex": "alexander", "andy": "andrew",
    "ken": "kenneth", "kenny": "kenneth", "ed": "edward",
    "ted": "edward", "fred": "frederick", "greg": "gregory",
    "jeff": "jeffrey", "tim": "timothy", "jon": "jonathan",
    "jack": "john", "charlie": "charles", "chuck": "charles",
    "liz": "elizabeth", "beth": "elizabeth", "kate": "katherine",
    "katie": "katherine", "sue": "susan", "peggy": "margaret",
    "jen": "jennifer", "jenny": "jennifer", "jess": "jessica",
    "becky": "rebecca", "deb": "deborah", "kim": "kimberly",
    "cindy": "cynthia", "sandy": "sandra", "pam": "pamela",
    "barb": "barbara", "mandy": "amanda", "missy": "melissa",
    "angie": "angela", "racheal": "rachel", "shelly": "michelle",
    "tiff": "tiffany",
}

VERDICT_HARD = "hard"
VERDICT_SOFT = "soft"


def formal_first(first_name: Any) -> str:
    """Formal form of a first name (nickname map applied).

    Args:
        first_name: Raw first name.

    Returns:
        Lowercase formal first name.
    """
    token = re.sub(r"[^a-z]", "", str(first_name or "").lower())
    return NICKNAME_TO_FORMAL.get(token, token)


def first_names_agree(first_a: Any, first_b: Any) -> bool:
    """True when two first names agree (exact or nickname pair).

    Args:
        first_a: First name from one record.
        first_b: First name from the other record.

    Returns:
        True for exact or nickname/formal agreement. Initial-only
        agreement does not count — too weak to block creation.
    """
    a = re.sub(r"[^a-z]", "", str(first_a or "").lower())
    b = re.sub(r"[^a-z]", "", str(first_b or "").lower())
    if not a or not b or len(a) == 1 or len(b) == 1:
        return False
    return formal_first(a) == formal_first(b)


def name_parts(props: Dict[str, Any]) -> Dict[str, str]:
    """Canonical name parts for a person props dict.

    Args:
        props: Individual node properties.

    Returns:
        parse_person_name result (first/middle/surname/suffix).
    """
    middle = props.get("middle_name") or props.get("middle_initial") or ""
    return parse_person_name(
        full_name=props.get("full_name"),
        first_name=props.get("first_name"),
        last_name=props.get("last_name"),
        middle_name=middle,
    )


def birth_key(props: Dict[str, Any]) -> str:
    """Birth month/year key ("YYYY-MM" or "YYYY"), or "".

    Args:
        props: Individual node properties.

    Returns:
        Normalized birth key.
    """
    for key in ("birth_date", "birth_year", "dob", "date_of_birth"):
        text = str(props.get(key) or "").strip()
        match = re.match(r"^(\d{4})(?:-(\d{2}))?", text)
        if match:
            return f"{match.group(1)}-{match.group(2)}" if match.group(2) else match.group(1)
        match = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", text)
        if match:
            return f"{match.group(3)}-{int(match.group(1)):02d}"
    return ""


def birth_conflict(props_a: Dict[str, Any], props_b: Dict[str, Any]) -> bool:
    """True when both birth keys are known and disagree.

    Args:
        props_a: First person's properties.
        props_b: Second person's properties.

    Returns:
        True on a year conflict, or a month conflict when both
        months are known.
    """
    key_a, key_b = birth_key(props_a), birth_key(props_b)
    if not key_a or not key_b:
        return False
    if key_a[:4] != key_b[:4]:
        return True
    return len(key_a) == 7 and len(key_b) == 7 and key_a != key_b


def birth_agree(props_a: Dict[str, Any], props_b: Dict[str, Any]) -> bool:
    """True when both birth keys are known and compatible.

    Args:
        props_a: First person's properties.
        props_b: Second person's properties.

    Returns:
        True when years match and months do not conflict.
    """
    key_a, key_b = birth_key(props_a), birth_key(props_b)
    if not key_a or not key_b:
        return False
    return not birth_conflict(props_a, props_b)


def is_authorized_subject(props: Dict[str, Any]) -> bool:
    """True for primary/family subjects not explicitly disallowed.

    Args:
        props: Individual node properties.

    Returns:
        True when the role is authorized for enrichment and
        ``enrichment_allowed`` is not explicitly false.
    """
    role = str(props.get("investigation_role") or "").strip().lower()
    return role in AUTHORIZED_ROLES and not enrichment_explicitly_disallowed(
        props.get("enrichment_allowed")
    )


def _subject_view(subject: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize a subject entry to {node_id, uuid, label, props}."""
    if isinstance(subject.get("props"), dict):
        props = subject["props"]
        return {
            "node_id": str(subject.get("node_id") or props.get("element_id") or ""),
            "uuid": str(subject.get("uuid") or props.get("uuid") or ""),
            "label": str(
                subject.get("label") or props.get("full_name") or ""
            ),
            "props": props,
        }
    props = subject
    return {
        "node_id": str(props.get("element_id") or props.get("id") or ""),
        "uuid": str(props.get("uuid") or ""),
        "label": str(props.get("full_name") or props.get("node_label") or ""),
        "props": props,
    }


def _normalized_full_name(parts: Dict[str, str]) -> str:
    """Comparable full-name string from parsed parts."""
    pieces = [
        formal_first(parts.get("first_name")),
        str(parts.get("middle_initial") or "").lower(),
        surname_key(parts.get("last_name")),
    ]
    return " ".join(p for p in pieces if p)


def _distinct_person_blocker(
    cand_parts: Dict[str, str],
    subj_parts: Dict[str, str],
    candidate_props: Dict[str, Any],
    subject_props: Dict[str, Any],
) -> str:
    """Distinct-person evidence between candidate and subject, or "".

    Args:
        cand_parts: Candidate parsed name parts.
        subj_parts: Subject parsed name parts.
        candidate_props: Candidate properties.
        subject_props: Subject properties.

    Returns:
        Human-readable blocker, or "" when nothing proves the
        two records are different people.
    """
    cand_mid = str(cand_parts.get("middle_initial") or "").upper()
    subj_mid = str(subj_parts.get("middle_initial") or "").upper()
    if cand_mid and subj_mid and cand_mid != subj_mid:
        return f"middle initials conflict ({cand_mid} vs {subj_mid})"
    cand_suffix = str(cand_parts.get("suffix") or "")
    subj_suffix = str(subj_parts.get("suffix") or "")
    if cand_suffix and subj_suffix and cand_suffix != subj_suffix:
        return f"generational suffixes conflict ({cand_suffix} vs {subj_suffix})"
    if birth_conflict(candidate_props, subject_props):
        return (
            f"birth month/year conflicts ({birth_key(candidate_props)} vs "
            f"{birth_key(subject_props)})"
        )
    return ""


def _hard_evidence(
    cand_parts: Dict[str, str],
    candidate_props: Dict[str, Any],
    subject_props: Dict[str, Any],
) -> Optional[Dict[str, str]]:
    """Stored-evidence surname linkage candidate->subject, or None.

    Args:
        cand_parts: Candidate parsed name parts.
        candidate_props: Candidate properties.
        subject_props: Subject properties.

    Returns:
        ``{surname, kind, detail}`` for the matched alternate
        surname, or None.
    """
    cand_surname = surname_key(cand_parts.get("last_name"))
    if not cand_surname:
        return None
    evidence = surname_evidence(subject_props)
    if cand_surname in evidence:
        found = evidence[cand_surname]
        detail = f"surname '{found['display']}' is recorded on the subject"
        if found.get("kind") == "maiden_name":
            detail = f"surname '{found['display']}' is the subject's maiden name"
        elif found.get("provenance"):
            detail += f" (provenance: {found['provenance']})"
        if found.get("citation"):
            detail += f" — {found['citation']}"
        return {
            "surname": found["display"],
            "kind": found.get("kind") or "variant",
            "detail": detail,
        }
    # Exact variant full_name match ("Racheal N Strickland").
    cand_full = _normalized_full_name(cand_parts)
    for variant_name in variant_full_names(subject_props):
        variant_parts = parse_person_name(full_name=variant_name)
        if cand_full and cand_full == _normalized_full_name(variant_parts):
            return {
                "surname": str(variant_parts.get("last_name") or ""),
                "kind": "variant_full_name",
                "detail": f"full name matches variant full_name '{variant_name}'",
            }
    # Maiden/married pair, candidate side: the candidate records
    # the subject's surname as its maiden name.
    cand_maiden_key, _display = maiden_surname_of(candidate_props)
    subj_surname = primary_surname_key(subject_props)
    if cand_maiden_key and subj_surname and cand_maiden_key == subj_surname:
        return {
            "surname": str(cand_parts.get("last_name") or ""),
            "kind": "maiden_name_pair",
            "detail": (
                "candidate's maiden_name matches the subject's surname "
                "(maiden/married pair)"
            ),
        }
    # Candidate-side variant evidence pointing back at the subject.
    cand_evidence = surname_evidence(candidate_props)
    if subj_surname and subj_surname in cand_evidence:
        return {
            "surname": str(cand_parts.get("last_name") or ""),
            "kind": cand_evidence[subj_surname].get("kind") or "variant",
            "detail": (
                "candidate records the subject's surname as an alternate "
                "surname"
            ),
        }
    return None


def detect_variant_duplicate(
    candidate_props: Dict[str, Any],
    subjects: List[Dict[str, Any]],
    *,
    candidate_node_id: str = "",
    candidate_uuid: str = "",
) -> Optional[Dict[str, Any]]:
    """Detect a variant duplicate of an authorized subject.

    Args:
        candidate_props: Properties of the person being created
            or evaluated.
        subjects: Authorized-subject entries (``{node_id, uuid,
            label, props}`` dicts or flat props dicts). Entries
            that are not authorized subjects are ignored.
        candidate_node_id: Element id to exclude (self-match).
        candidate_uuid: Durable uuid to exclude (self-match).

    Returns:
        Verdict dict ``{verdict, subject_node_id, subject_uuid,
        subject_label, matched_surname, evidence_kind, evidence,
        redirect, guidance}`` or None when no subject matches.
        Hard verdicts win over soft; primary subjects win over
        family members.
    """
    cand_parts = name_parts(candidate_props)
    cand_first = cand_parts.get("first_name") or ""
    cand_surname = surname_key(cand_parts.get("last_name"))
    if not cand_first or not cand_surname:
        return None

    best: Optional[Dict[str, Any]] = None
    best_rank: Optional[Any] = None
    for raw_subject in subjects:
        subject = _subject_view(raw_subject)
        subject_props = subject["props"]
        if not is_authorized_subject(subject_props):
            continue
        if candidate_node_id and subject["node_id"] == candidate_node_id:
            continue
        if candidate_uuid and subject["uuid"] == candidate_uuid:
            continue
        subj_parts = name_parts(subject_props)
        subj_surname = surname_key(subj_parts.get("last_name"))
        if not subj_surname or cand_surname == subj_surname:
            # Same primary surname: plain duplicate territory,
            # owned by the duplicate guards / merge resolution.
            continue
        if not first_names_agree(cand_first, subj_parts.get("first_name")):
            continue
        blocker = _distinct_person_blocker(
            cand_parts, subj_parts, candidate_props, subject_props
        )
        if blocker:
            continue
        subject_label = subject["label"] or str(
            subject_props.get("full_name") or "the subject"
        )
        hard = _hard_evidence(cand_parts, candidate_props, subject_props)
        verdict: Optional[Dict[str, Any]] = None
        if hard is not None:
            matched = hard["surname"] or str(cand_parts.get("last_name") or "")
            verdict = {
                "verdict": VERDICT_HARD,
                "subject_node_id": subject["node_id"],
                "subject_uuid": subject["uuid"],
                "subject_label": subject_label,
                "matched_surname": matched,
                "evidence_kind": hard["kind"],
                "evidence": [hard["detail"]],
                "redirect": (
                    f"matches existing subject {subject_label} via alternate "
                    f"surname {matched}; use add_name_variant or merge"
                ),
                "guidance": (
                    f"Do not create a new person. Add '{matched}' as a name "
                    f"variant on '{subject_label}' (add_name_variant) so "
                    "name-searching enrichers test that surname, or merge "
                    "the existing duplicate node into the subject."
                ),
            }
        else:
            cand_mid = str(cand_parts.get("middle_initial") or "").upper()
            subj_mid = str(subj_parts.get("middle_initial") or "").upper()
            middle_match = bool(cand_mid and subj_mid and cand_mid == subj_mid)
            birth_match = birth_agree(candidate_props, subject_props)
            if middle_match or birth_match:
                matched = str(cand_parts.get("last_name") or "")
                evidence = []
                if middle_match:
                    evidence.append(
                        f"first name and middle initial ({cand_mid}) match "
                        f"'{subject_label}'"
                    )
                if birth_match:
                    evidence.append(
                        f"birth month/year matches '{subject_label}' "
                        f"({birth_key(candidate_props)})"
                    )
                verdict = {
                    "verdict": VERDICT_SOFT,
                    "subject_node_id": subject["node_id"],
                    "subject_uuid": subject["uuid"],
                    "subject_label": subject_label,
                    "matched_surname": matched,
                    "evidence_kind": "possible_variant",
                    "evidence": evidence,
                    "redirect": (
                        f"possible name variant of existing subject "
                        f"{subject_label}: same first name"
                        + (" and middle initial" if middle_match else "")
                        + f", alternate surname {matched}"
                    ),
                    "guidance": (
                        f"Treat '{matched}' as a possible surname variant of "
                        f"'{subject_label}' first: add it with "
                        "add_name_variant (provenance candidate_observed) "
                        "and run the re-eligible name-searching enrichers. "
                        "Create a separate person only with distinct-person "
                        "evidence (different birth data or a cited distinct "
                        "identity), passed as distinct_person_evidence."
                    ),
                }
        if verdict is None:
            continue
        role = str(subject_props.get("investigation_role") or "").strip().lower()
        rank = (
            0 if verdict["verdict"] == VERDICT_HARD else 1,
            0 if role == "primary_subject" else 1,
        )
        if best_rank is None or rank < best_rank:
            best = verdict
            best_rank = rank
    return best


def distinct_person_evidence_of(props: Dict[str, Any]) -> str:
    """Caller-supplied distinct-person evidence text, or "".

    Args:
        props: Candidate properties; ``distinct_person_evidence``
            may be a string or a list of strings.

    Returns:
        Joined evidence text ("" when absent).
    """
    raw = props.get("distinct_person_evidence")
    if isinstance(raw, (list, tuple)):
        return "; ".join(str(item).strip() for item in raw if str(item).strip())
    return str(raw or "").strip()
