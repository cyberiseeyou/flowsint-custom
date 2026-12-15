"""Enrichment phasing doctrine (Mat, 2026-12-02).

Recommendations follow a strict order so effort always serves the
primary target's picture:

1. **Phase 1 — Enrich primary target.** Every tool runnable on the
   primary individual runs before anyone or anything else is
   deepened. MyCase is a top early tool for an Indiana primary:
   court records carry dated addresses, marriages, divorces, and
   children named in dissolutions.
2. **Phase 2 — Next target.** The person with the most links to
   the primary (stated relationships, shared identifiers,
   overlapping co-residence) is enriched next; enriching them
   typically surfaces more primary links. Then the next
   most-linked, and so on.
3. **Phase 3 — Deepen linked entities.** Phone, email, username,
   and address nodes tied to the primary (or the current Phase-2
   target) are enriched as entities in their own right. A stale,
   brief connection (same address for two months, twenty years
   ago) still belongs in the graph but ranks last.

Every recommendation is framed as "Enrich {entity} — {purpose}"
with what it yields for the primary-target picture. This module
is the shared, deterministic core: the Review tab's next steps
and the post-enrichment AI review both rank through it, so the
two can never drift into different doctrines.

Graph shape used here (plain dicts, uuid-keyed):

- ``nodes``: ``{uuid: {"label": str, "type": str, "props": dict}}``
  with ``type`` lowercased (``individual``, ``phone``, ...).
- ``edges``: list of ``{"source": uuid, "target": uuid,
  "label": str, "props": dict}``.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

# --- Tool order + purposes ------------------------------------------------

#: Phase-1/2 person tools in doctrine order. MyCase sits second:
#: for an Indiana primary its dated addresses and family events
#: out-yield a second people-search engine.
PERSON_TOOL_ORDER: Tuple[str, ...] = (
    "individual_to_tps",
    "individual_to_mycase",
    "individual_to_imll",
    "individual_to_judyrecords",
    "individual_to_indiana_voter",
    "individual_to_indiana_parcel",
    "individual_to_thatsthem",
    "individual_to_anywho",
    "individual_to_idcrawl",
    "individual_to_fastpeoplesearch",
    "individual_to_email_permutations",
    "individual_to_photos",
    "individual_to_findagrave",
    "individual_to_legacy",
    "individual_to_registries",
    "individual_to_family_graph",
    "individual_to_coresidence",
    "individual_to_dossier",
    "individual_to_timeline",
)

#: Entity tools per node type, in deepening order.
ENTITY_TOOL_ORDER: Dict[str, Tuple[str, ...]] = {
    "phone": (
        "phone_to_tps",
        "phone_to_validator",
        "phone_to_prior_holder",
        "phone_to_variants",
        "phone_to_cnam",
        "phone_to_oldphonebook",
    ),
    "email": (
        "email_to_zehef",
        "email_to_tps",
        "email_to_holehe",
        "email_to_behindtheemail",
        "email_to_emailrep",
    ),
    "username": (
        "username_to_sherlock",
        "username_to_whatsmyname",
        "username_to_deepfind",
    ),
    "location": (
        "location_to_geocode",
        "location_to_imagery",
        "location_to_birdseye",
        "location_to_historic_imagery",
        "location_to_beacon",
        "location_to_indiana_parcel",
        "location_to_usps",
        "location_to_tps",
    ),
    "image": (
        "image_to_yandex",
    ),
    "website": (
        "website_to_evidence",
    ),
}

#: What each enricher is *for*, in the "Enrich {entity} — {purpose}"
#: title frame. Purposes name the yield, not the mechanics.
ENRICHER_PURPOSES: Dict[str, str] = {
    "individual_to_tps": "people-search sweep (TruePeopleSearch)",
    "individual_to_mycase": "MyCase court records",
    "individual_to_imll": "Indiana marriage-license lookup",
    "individual_to_judyrecords": "multi-state court-case search (JudyRecords)",
    "individual_to_indiana_voter": "Indiana voter-registration check (needs seeded full DOB + county)",
    "individual_to_thatsthem": "That's Them people search",
    "individual_to_anywho": "AnyWho people search",
    "individual_to_idcrawl": "IDCrawl account discovery",
    "individual_to_fastpeoplesearch": "Fast People Search corroboration sweep",
    "individual_to_email_permutations": "email discovery",
    "individual_to_photos": "photo collection",
    "individual_to_findagrave": "Find a Grave memorial search",
    "individual_to_legacy": "Legacy obituary search",
    "individual_to_registries": "gift-registry partner & event search",
    "individual_to_family_graph": "family graph",
    "individual_to_coresidence": "co-residence analysis",
    "individual_to_dossier": "dossier",
    "individual_to_timeline": "timeline",
    "individual_to_ftn": "FamilyTreeNow people search",
    "individual_to_records": "public-records sweep",
    "individual_to_dorks": "search-engine dorks",
    "individual_to_beacon": "Beacon parcel lookup",
    "individual_to_indiana_parcel": "Indiana parcel/assessor lookup (DLGF + IGIO)",
    "individual_to_nuwber": "Nuwber people search",
    "individual_to_reverse_image": "reverse image search",
    "individual_to_flm_summary": "AI narrative summary",
    "individual_to_merge": "duplicate merge check",
    "phone_to_tps": "reverse owner lookup",
    "phone_to_validator": "carrier and line validation",
    "phone_to_prior_holder": "prior-holder check",
    "phone_to_variants": "number-variant search",
    "phone_to_cnam": "caller-ID name (CNAM) lookup",
    "phone_to_oldphonebook": "historic phone-book holder search",
    "email_to_zehef": "account discovery (Zehef)",
    "email_to_tps": "reverse lookup",
    "email_to_holehe": "registration check (Holehe)",
    "email_to_behindtheemail": "Behind the Email check",
    "email_to_emailrep": "email reputation check (EmailRep)",
    "username_to_sherlock": "Sherlock account search",
    "username_to_whatsmyname": "WhatsMyName search",
    "username_to_deepfind": "DeepFind search",
    "location_to_geocode": "geocode coordinates",
    "location_to_imagery": "satellite, map & Street View imagery",
    "location_to_birdseye": "Bing Bird's Eye imagery",
    "location_to_historic_imagery": "historic satellite imagery",
    "location_to_beacon": "Beacon property records",
    "location_to_indiana_parcel": "Indiana parcel/assessor records (IGIO + DLGF)",
    "location_to_usps": "USPS standardization/deliverability (registration-gated)",
    "location_to_tps": "reverse address lookup",
    "image_to_yandex": "Yandex reverse image search",
    "website_to_evidence": "hashed evidence capture",
}

#: Relationship edge weights toward link strength. Stated kinship
#: outranks a generic stated relation, which outranks mere
#: association. Co-mentions (HAS_RECORD) weigh nothing.
_KINSHIP_LABELS = frozenset({
    "PARENT_OF", "CHILD_OF", "SPOUSE_OF", "SIBLING_OF", "MARRIED_TO",
})
_RESIDENCE_LABELS = frozenset({"LIVES_AT", "LIVED_AT", "RESIDES_AT"})
_IDENTIFIER_TYPES = frozenset({"phone", "email"})

#: Minimum link strength for a restricted person to earn a
#: promotion step (never direct enrichment).
PROMOTION_LINK_THRESHOLD = 4

#: Minimum facts/nodes of data before dossier/timeline steps.
MIN_FACTS_FOR_SYNTHESIS = 8


def enrich_title(enricher: str, label: str) -> str:
    """Return the entity-centric step title for one enricher run.

    Args:
        enricher: Registry enricher name.
        label: Target entity display label.

    Returns:
        ``"Enrich {label} — {purpose}"``; unknown enrichers fall
        back to a humanized enricher name as the purpose.
    """
    purpose = ENRICHER_PURPOSES.get(enricher)
    if not purpose:
        purpose = enricher.replace("_to_", " → ").replace("_", " ")
    return f"Enrich {label} — {purpose}"


def tool_order_index(enricher: str) -> int:
    """Doctrine order index for an enricher (lower runs earlier).

    Args:
        enricher: Registry enricher name.

    Returns:
        Index within its tool family; unknown enrichers sort last.
    """
    if enricher in PERSON_TOOL_ORDER:
        return PERSON_TOOL_ORDER.index(enricher)
    for tools in ENTITY_TOOL_ORDER.values():
        if enricher in tools:
            return tools.index(enricher)
    return 99


# --- Period helpers --------------------------------------------------------


def month_index(value: Any) -> Optional[int]:
    """Month-precision index for a date-ish value, or None.

    Args:
        value: "YYYY-MM", "YYYY", or an ISO date/datetime string.

    Returns:
        ``year * 12 + (month - 1)``, or None when unparseable.
    """
    if value is None:
        return None
    match = re.match(r"^(\d{4})(?:-(\d{1,2}))?", str(value).strip())
    if not match:
        return None
    year = int(match.group(1))
    month = int(match.group(2) or 1)
    if not 1 <= month <= 12:
        return None
    return year * 12 + (month - 1)


def _edge_period(props: Dict[str, Any]) -> Tuple[Optional[int], Optional[int]]:
    """Residence period (start, end) month indexes from edge props.

    Args:
        props: Edge properties (valid_from, valid_until,
            is_current, last_reported).

    Returns:
        (start, end); end None means current/open, start None
        means unreported.
    """
    start = month_index(props.get("valid_from"))
    if props.get("is_current") in (True, "true", "True", 1):
        return start, None
    end = month_index(props.get("valid_until"))
    if end is None:
        end = month_index(props.get("last_reported"))
    return start, end


def _period_overlap(
    a: Tuple[Optional[int], Optional[int]],
    b: Tuple[Optional[int], Optional[int]],
    now_index: int,
) -> Tuple[int, Optional[int]]:
    """Overlap (months, end month index) between two periods.

    Open ends count as the present. Unknown starts count as the
    other period's start (overlap assumed from the known bound).

    Args:
        a: (start, end) month indexes; None end = present.
        b: Same.
        now_index: Current month index.

    Returns:
        (overlap_months, overlap_end); overlap_end None when the
        overlap is ongoing. Zero months means proven disjoint.
    """
    a_start, a_end = a
    b_start, b_end = b
    start = max(
        a_start if a_start is not None else (b_start or now_index),
        b_start if b_start is not None else (a_start or now_index),
    )
    ongoing = a_end is None or b_end is None
    end = min(
        a_end if a_end is not None else now_index,
        b_end if b_end is not None else now_index,
    )
    if end < start:
        return 0, end
    return end - start + 1, (None if ongoing and end >= now_index else end)


def _years_label(start: Optional[int], end: Optional[int]) -> str:
    """Render a month-index span as "2021–2025" / "2021–present"."""
    if start is None and end is None:
        return ""
    start_year = f"{start // 12}" if start is not None else "?"
    end_year = "present" if end is None else f"{end // 12}"
    if start_year == end_year:
        return start_year
    return f"{start_year}–{end_year}"


# --- Link strength ----------------------------------------------------------


def _adjacency(
    edges: Sequence[Dict[str, Any]],
) -> Dict[str, List[Tuple[str, str, Dict[str, Any], bool]]]:
    """uuid -> [(label, other_uuid, props, is_outgoing)] adjacency."""
    adjacency: Dict[str, List[Tuple[str, str, Dict[str, Any], bool]]] = {}
    for edge in edges:
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        if not source or not target:
            continue
        label = str(edge.get("label") or "").upper()
        props = edge.get("props") or {}
        adjacency.setdefault(source, []).append((label, target, props, True))
        adjacency.setdefault(target, []).append((label, source, props, False))
    return adjacency


def _kinship_evidence(
    label: str, is_outgoing: bool, primary_label: str
) -> str:
    """Direction-aware kinship evidence phrase."""
    if label == "PARENT_OF":
        return (
            f"parent of {primary_label}" if is_outgoing
            else f"child of {primary_label}"
        )
    if label == "CHILD_OF":
        return (
            f"child of {primary_label}" if is_outgoing
            else f"parent of {primary_label}"
        )
    if label == "SIBLING_OF":
        return f"sibling of {primary_label}"
    return f"spouse of {primary_label}"


def _masked_phone(label: str) -> str:
    """Mask a phone label to its last four digits for evidence."""
    digits = re.sub(r"\D", "", label or "")
    if len(digits) >= 7:
        return f"+1…{digits[-4:]}"
    return label


def link_strength(
    person_uuid: str,
    primary_uuids: Sequence[str],
    nodes: Dict[str, Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    now: Optional[datetime] = None,
) -> Tuple[int, List[str], Optional[str]]:
    """Weighted link strength between a person and the primary(s).

    Weights: stated kinship edge (PARENT_OF/CHILD_OF/SPOUSE_OF/
    SIBLING_OF/MARRIED_TO) 3; RELATED_TO 2; each shared Phone or
    Email identifier node 2; co-residence at a shared Location
    with overlapping reported periods 2 (unreported periods 1);
    ASSOCIATED_WITH 1. Document co-mentions weigh 0. The score
    is taken against the strongest primary; evidence phrases
    cite that primary.

    Args:
        person_uuid: Candidate person's node uuid.
        primary_uuids: Primary-subject node uuids.
        nodes: uuid -> {label, type, props}.
        edges: uuid-keyed edge dicts.
        now: Clock override for period math (tests).

    Returns:
        (score, evidence phrases, best primary uuid or None).
    """
    if person_uuid in primary_uuids or not primary_uuids:
        return 0, [], None
    now_index = _now_index(now)
    adjacency = _adjacency(edges)
    person_edges = adjacency.get(person_uuid, [])

    best: Tuple[int, List[str], Optional[str]] = (0, [], None)
    for primary_uuid in primary_uuids:
        primary = nodes.get(primary_uuid) or {}
        primary_label = str(primary.get("label") or "the primary target")
        primary_neighbors = {
            other for _lbl, other, _p, _o in adjacency.get(primary_uuid, [])
        }
        score = 0
        evidence: List[str] = []
        kinship_counted = False
        related_counted = False
        associated_counted = False
        shared_identifiers: Set[str] = set()
        shared_locations: Set[str] = set()

        for label, other, props, is_outgoing in person_edges:
            if other == primary_uuid:
                if label in _KINSHIP_LABELS and not kinship_counted:
                    kinship_counted = True
                    score += 3
                    evidence.append(
                        _kinship_evidence(label, is_outgoing, primary_label)
                    )
                elif label == "RELATED_TO" and not related_counted:
                    related_counted = True
                    score += 2
                    stated = str(props.get("relationship") or "").strip()
                    if stated:
                        evidence.append(
                            f"{stated} of {primary_label} (stated)"
                        )
                    else:
                        evidence.append(
                            f"stated relative of {primary_label}"
                        )
                elif label == "ASSOCIATED_WITH" and not associated_counted:
                    associated_counted = True
                    score += 1
                    evidence.append(f"associated with {primary_label}")
                continue
            if other not in primary_neighbors:
                continue
            other_node = nodes.get(other) or {}
            other_type = str(other_node.get("type") or "").lower()
            if other_type in _IDENTIFIER_TYPES:
                shared_identifiers.add(other)
            elif other_type == "location" and label in _RESIDENCE_LABELS:
                shared_locations.add(other)

        for identifier_uuid in sorted(shared_identifiers):
            node = nodes.get(identifier_uuid) or {}
            label_text = str(node.get("label") or identifier_uuid)
            score += 2
            if str(node.get("type") or "").lower() == "phone":
                evidence.append(f"shares phone {_masked_phone(label_text)}")
            else:
                evidence.append(f"shares email {label_text}")

        for location_uuid in sorted(shared_locations):
            person_period = _residence_period(
                adjacency, person_uuid, location_uuid
            )
            primary_period = _residence_period(
                adjacency, primary_uuid, location_uuid
            )
            overlap_months, overlap_end = _period_overlap(
                person_period, primary_period, now_index
            )
            loc_label = str(
                (nodes.get(location_uuid) or {}).get("label") or "an address"
            )
            if overlap_months > 0:
                score += 2
                span_start = max(
                    person_period[0] or primary_period[0] or now_index,
                    primary_period[0] or person_period[0] or now_index,
                )
                evidence.append(
                    f"lived at {loc_label} "
                    f"{_years_label(span_start, overlap_end)}".strip()
                )
            elif person_period == (None, None) or primary_period == (None, None):
                score += 1
                evidence.append(
                    f"also recorded at {loc_label} (periods unreported)"
                )

        if score > best[0]:
            best = (score, evidence, primary_uuid)
    return best


def _residence_period(
    adjacency: Dict[str, List[Tuple[str, str, Dict[str, Any], bool]]],
    person_uuid: str,
    location_uuid: str,
) -> Tuple[Optional[int], Optional[int]]:
    """Widest residence period for one person at one location."""
    starts: List[int] = []
    ends: List[int] = []
    open_ended = False
    seen = False
    for label, other, props, _out in adjacency.get(person_uuid, []):
        if other != location_uuid or label not in _RESIDENCE_LABELS:
            continue
        seen = True
        start, end = _edge_period(props)
        if start is not None:
            starts.append(start)
        if end is None and start is not None:
            open_ended = True
        elif end is not None:
            ends.append(end)
    if not seen:
        return None, None
    return (
        min(starts) if starts else None,
        None if open_ended else (max(ends) if ends else None),
    )


def _now_index(now: Optional[datetime]) -> int:
    """Current month index, honoring a test clock override."""
    moment = now or datetime.now(timezone.utc)
    return moment.year * 12 + (moment.month - 1)


# --- Address relevance ------------------------------------------------------


def address_relevance(
    location_uuid: str,
    primary_uuids: Sequence[str],
    nodes: Dict[str, Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    now: Optional[datetime] = None,
) -> Tuple[int, str]:
    """Relevance tier for deepening one address entity.

    Tier 0 (deepen first): the primary's tenure is current or
    ended within five years. Tier 1: unreported periods, tenure
    ended 5–10 years ago, or a long tenure that ended more than
    ten years ago. Tier 2 (deepen last): the connection is
    stale/brief — co-residence overlap with the primary's tenure
    ended over ten years ago after under six months, or the
    primary's own tenure was brief and long past.

    Args:
        location_uuid: Location node uuid.
        primary_uuids: Primary-subject node uuids.
        nodes: uuid -> {label, type, props}.
        edges: uuid-keyed edge dicts.
        now: Clock override for period math (tests).

    Returns:
        (tier, investigator-facing relevance note).
    """
    now_index = _now_index(now)
    adjacency = _adjacency(edges)
    loc_label = str((nodes.get(location_uuid) or {}).get("label") or "this address")

    primary_period: Tuple[Optional[int], Optional[int]] = (None, None)
    primary_label = "the primary target"
    for primary_uuid in primary_uuids:
        period = _residence_period(adjacency, primary_uuid, location_uuid)
        if period != (None, None):
            primary_period = period
            primary_label = str(
                (nodes.get(primary_uuid) or {}).get("label") or primary_label
            )
            break

    if primary_period == (None, None):
        return 1, (
            f"{loc_label} is linked through a connected person; "
            f"{primary_label}'s tenure there is unreported, so its "
            "relevance is unproven."
        )

    start, end = primary_period
    if end is None:
        return 0, f"{primary_label} currently lives at {loc_label}."

    # Best co-residence overlap with anyone else at the address.
    overlap_months = (end - start + 1) if start is not None else 0
    overlap_end: Optional[int] = end
    co_residents = [
        other
        for label, other, _p, _o in adjacency.get(location_uuid, [])
        if label in _RESIDENCE_LABELS
        and str((nodes.get(other) or {}).get("type") or "").lower()
        == "individual"
        and other not in primary_uuids
    ]
    if co_residents and start is not None:
        best_months = 0
        best_end: Optional[int] = end
        for resident in co_residents:
            months, o_end = _period_overlap(
                primary_period,
                _residence_period(adjacency, resident, location_uuid),
                now_index,
            )
            if months > best_months:
                best_months, best_end = months, o_end
        overlap_months, overlap_end = best_months, best_end

    ended_years_ago = (now_index - (overlap_end or end)) / 12
    if ended_years_ago > 10 and overlap_months < 6:
        return 2, (
            f"Weak relevance: {primary_label}'s connection to "
            f"{loc_label} was brief and ended "
            f"{(overlap_end or end) // 12}; deepen only after "
            "stronger addresses."
        )
    if ended_years_ago <= 5:
        return 0, (
            f"{primary_label} lived at {loc_label} "
            f"{_years_label(start, end)} — recent enough that its "
            "records still bear on the primary picture."
        )
    return 1, (
        f"{primary_label} lived at {loc_label} "
        f"{_years_label(start, end)}; older tenure, deepened "
        "after current addresses."
    )


# --- Phase assignment -------------------------------------------------------


def phase_label(phase: int, target_label: Optional[str] = None) -> str:
    """Human phase header for one step.

    Args:
        phase: 0 decisions, 1 primary, 2 next target, 3 entities.
        target_label: Phase-2 person's label, when applicable.

    Returns:
        Header text the Review tab groups steps under.
    """
    if phase == 1:
        return "Phase 1 — Enrich primary target"
    if phase == 2:
        return f"Phase 2 — Next target: {target_label or 'most-linked person'}"
    if phase == 3:
        return "Phase 3 — Deepen linked entities"
    return "Needs your decision"


def rank_people(
    person_uuids: Sequence[str],
    primary_uuids: Sequence[str],
    nodes: Dict[str, Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    now: Optional[datetime] = None,
) -> List[Tuple[str, int, List[str], Optional[str]]]:
    """Rank people by link strength to the primary, strongest first.

    Args:
        person_uuids: Candidate person uuids.
        primary_uuids: Primary-subject node uuids.
        nodes: uuid -> {label, type, props}.
        edges: uuid-keyed edge dicts.
        now: Clock override for period math (tests).

    Returns:
        [(uuid, score, evidence, primary_uuid)] sorted by score
        descending, then label ascending for stability.
    """
    ranked = []
    for person_uuid in person_uuids:
        score, evidence, primary_uuid = link_strength(
            person_uuid, primary_uuids, nodes, edges, now=now
        )
        ranked.append((person_uuid, score, evidence, primary_uuid))
    ranked.sort(
        key=lambda item: (
            -item[1],
            str((nodes.get(item[0]) or {}).get("label") or "").lower(),
        )
    )
    return ranked
