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
    AuditActorType,
    ClassificationKind,
    MergeCandidateStatus,
    SuggestionStatus,
    VerificationStatus,
)
from ..graph.types import node_props_dict
from ..repositories import (
    CollectionSuggestionRepository,
    ContradictionReviewRepository,
    EnrichmentJobRepository,
    MergeCandidateRepository,
    ObservationRepository,
    PrimarySubjectRepository,
    SketchRepository,
)
from .audit_service import AuditService
from .collection_base import SketchScopedService
from .exceptions import NotFoundError, ValidationError

_IDENTIFIER_TYPES = {"phone", "email", "location", "username", "website"}


def _node_props(node) -> Dict[str, Any]:
    props = node_props_dict(node)
    props.setdefault("full_name", node.nodeLabel)
    return props


# --- Next-step helpers --------------------------------------------------

_AUTHORIZED_ROLES = ("primary_subject", "family_member")
_SUCCESS_STATUSES = ("succeeded", "completed")
_ACTIVE_STATUSES = ("queued", "running")
_MAX_NEXT_STEPS = 40
_MAX_FAILED_JOB_STEPS = 5
_OLDER_BIRTH_YEAR = 1975

# Human titles for prerequisite enrichers named by incomplete jobs.
_PREREQUISITE_TITLES = {
    "individual_to_tps": "Find contact details for {label}",
    "individual_to_thatsthem": "Search That's Them for {label}",
    "individual_to_email_permutations": (
        "Generate likely email addresses for {label}"
    ),
    "individual_to_idcrawl": "Find usernames for {label}",
    "individual_to_findagrave": "Search Find a Grave for {label}",
    "individual_to_legacy": "Search obituaries for {label}",
}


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
    "verdict is same_person or different_people only when the "
    "evidence is strong; otherwise ambiguous. Shared phones, emails, "
    "or addresses can be household sharing — they do not by "
    "themselves prove two people are the same person."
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

    flags = []
    if contradiction.get("birth_conflict"):
        flags.append("conflicting birth dates")
    if contradiction.get("name_conflict"):
        flags.append("different first and last names")
    shared = facts.get("shared_identifiers") or []
    shared_text = ", ".join(
        f"{s.get('type')} {s.get('label')}" for s in shared
    ) or "a shared identifier"
    return {
        "verdict": "ambiguous",
        "recommended_value": None,
        "confidence": 0.4,
        "reasoning": (
            f"The pair shares {shared_text} but shows "
            f"{' and '.join(flags) if flags else 'identity differences'}. "
            "Shared identifiers can reflect household sharing, so the "
            "evidence does not settle same-vs-different person."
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

    # --- Contradictions -------------------------------------------------

    def find_contradictions(
        self, sketch_id: UUID, user_id: UUID
    ) -> List[Dict[str, Any]]:
        """Conflicting values and identity conflicts needing review.

        Each contradiction carries a stable ``key`` (see
        ``contradiction_key``) plus, when a review repository is
        wired, ``ai_review`` (the persisted AI verdict or None),
        ``resolution`` (the applied resolution or None), and
        ``resolved`` (whether the resolution still matches the
        graph state).

        Args:
            sketch_id: Sketch to scan.
            user_id: Requesting user (permission-checked for read).

        Returns:
            Contradiction dicts, conflicting values first.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        contradictions: List[Dict[str, Any]] = []

        # 1. Same node+property, different values from different sources.
        observations = self._observation_repo.get_by_sketch(sketch_id, limit=5000)
        grouped: Dict[Tuple[str, str], List] = defaultdict(list)
        for obs in observations:
            grouped[(obs.node_uuid, obs.property_name)].append(obs)
        for (node_uuid, prop), rows in grouped.items():
            by_value: Dict[str, Set[str]] = defaultdict(set)
            for row in rows:
                by_value[row.value_text or ""].add(row.source)
            if len(by_value) >= 2:
                sources = set().union(*by_value.values())
                if len(sources) >= 2:
                    contradictions.append({
                        "kind": "conflicting_values",
                        "node_uuid": node_uuid,
                        "property": prop,
                        "values": [
                            {"value": value, "sources": sorted(srcs)}
                            for value, srcs in sorted(by_value.items())
                        ],
                    })

        # 2. Identity conflicts: two Individuals share an identifier
        # node but their names/birth data say different people.
        _, _, graph = self._graph_uuid_sets(sketch_id)
        shared = self._shared_identifier_pairs(graph)
        node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}
        for (a_uuid, b_uuid), identifiers in shared.items():
            a = node_by_uuid.get(a_uuid)
            b = node_by_uuid.get(b_uuid)
            if a is None or b is None:
                continue
            props_a, props_b = _node_props(a), _node_props(b)
            birth_a = str(props_a.get("birth_date") or "")
            birth_b = str(props_b.get("birth_date") or "")
            name_a = str(props_a.get("full_name") or "").lower()
            name_b = str(props_b.get("full_name") or "").lower()
            birth_conflict = bool(birth_a and birth_b and birth_a != birth_b)
            name_conflict = bool(
                name_a and name_b
                and name_a.split()[-1:] != name_b.split()[-1:]
                and name_a.split()[:1] != name_b.split()[:1]
            )
            if birth_conflict or name_conflict:
                contradictions.append({
                    "kind": "identity_conflict",
                    "node_a_uuid": a_uuid,
                    "node_b_uuid": b_uuid,
                    "node_a_label": a.nodeLabel,
                    "node_b_label": b.nodeLabel,
                    "shared_identifiers": identifiers,
                    "birth_conflict": birth_conflict,
                    "name_conflict": name_conflict,
                })
        for contradiction in contradictions:
            contradiction["key"] = contradiction_key(contradiction)
        self._annotate_contradictions(sketch_id, contradictions, graph)
        return contradictions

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
        return {
            "kind": "identity_conflict",
            "person_a": person_a,
            "person_b": person_b,
            "shared_identifiers": contradiction.get("shared_identifiers") or [],
            "birth_conflict": bool(contradiction.get("birth_conflict")),
            "name_conflict": bool(contradiction.get("name_conflict")),
            "name_similarity": {
                "same_last_name": _same_name_part(
                    person_a.get("full_name"), person_b.get("full_name"), -1
                ),
                "same_first_name": _same_name_part(
                    person_a.get("full_name"), person_b.get("full_name"), 0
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
            messages = [
                LLMChatMessage(
                    role=MessageRole.SYSTEM, content=_REVIEW_SYSTEM_PROMPT
                ),
                LLMChatMessage(
                    role=MessageRole.USER,
                    content=(
                        "Review this contradiction from these facts "
                        f"only:\n\n{facts_json}"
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
        for contradiction in self.find_contradictions(sketch_id, user_id):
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
        contradictions = self.find_contradictions(sketch_id, user_id)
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
        matching = [
            f"{s.get('type')} {s.get('label')}" for s in shared
        ]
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

    def _shared_identifier_pairs(self, graph) -> Dict[Tuple[str, str], List[Dict[str, Any]]]:
        """Individual pairs sharing a Phone/Email/Location/etc. node."""
        node_by_id = {n.id: n for n in graph.nodes}
        neighbors: Dict[str, Set[str]] = defaultdict(set)
        for edge in graph.edges:
            neighbors[edge.source].add(edge.target)
            neighbors[edge.target].add(edge.source)
        pairs: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
        for node in graph.nodes:
            if (node.nodeType or "").lower() not in _IDENTIFIER_TYPES:
                continue
            people = [
                node_by_id[nid] for nid in neighbors.get(node.id, set())
                if nid in node_by_id
                and (node_by_id[nid].nodeType or "").lower() == "individual"
                and node_by_id[nid].uuid
            ]
            for i in range(len(people)):
                for j in range(i + 1, len(people)):
                    key = tuple(sorted([people[i].uuid, people[j].uuid]))
                    pairs[key].append({
                        "type": node.nodeType,
                        "label": node.nodeLabel,
                        "uuid": node.uuid,
                    })
        return dict(pairs)

    def suggest_relationships(
        self, sketch_id: UUID, user_id: UUID
    ) -> List[Dict[str, Any]]:
        """Proposed relationships from shared identifiers (no direct edge)."""
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        _, _, graph = self._graph_uuid_sets(sketch_id)
        node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}
        direct: Set[Tuple[str, str]] = set()
        for edge in graph.edges:
            src = next((n.uuid for n in graph.nodes if n.id == edge.source), None)
            tgt = next((n.uuid for n in graph.nodes if n.id == edge.target), None)
            if src and tgt:
                direct.add(tuple(sorted([src, tgt])))
        suggestions: List[Dict[str, Any]] = []
        for (a_uuid, b_uuid), identifiers in self._shared_identifier_pairs(graph).items():
            if (a_uuid, b_uuid) in direct:
                continue
            a, b = node_by_uuid.get(a_uuid), node_by_uuid.get(b_uuid)
            if a is None or b is None:
                continue
            suggestions.append({
                "node_a_uuid": a_uuid,
                "node_b_uuid": b_uuid,
                "node_a_label": a.nodeLabel,
                "node_b_label": b.nodeLabel,
                "shared_identifiers": identifiers,
                "evidence": (
                    f"Both individuals link to "
                    + ", ".join(f"{i['type']} {i['label']}" for i in identifiers)
                ),
                "proposed_label": "ASSOCIATED_WITH",
            })
        return suggestions

    def accept_relationship_suggestion(
        self,
        sketch_id: UUID,
        user_id: UUID,
        node_a_uuid: str,
        node_b_uuid: str,
        classification: ClassificationKind = ClassificationKind.PERSONAL,
        actor_type: AuditActorType = AuditActorType.INVESTIGATOR,
    ) -> Dict[str, Any]:
        """Create the suggested edge + a proposed classification.

        The classification starts REPORTED (suggested, unverified);
        verifying it remains an investigator decision.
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
                "No shared-identifier suggestion exists for this pair"
            )
        _, _, graph = self._graph_uuid_sets(sketch_id)
        node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}
        a, b = node_by_uuid[node_a_uuid], node_by_uuid[node_b_uuid]

        from ..graph import create_graph_service

        factory = self._graph_service_factory or create_graph_service
        graph_service = factory(sketch_id=str(sketch_id), enable_batching=False)
        graph_service.create_relationship(a, b, "ASSOCIATED_WITH")

        # Find the new edge's durable uuid and classify it as proposed.
        _, _, after = self._graph_uuid_sets(sketch_id)
        edge_uuid = None
        for edge in after.edges:
            pair = {edge.source, edge.target}
            if pair == {a.id, b.id} and (edge.label or "").upper() == "ASSOCIATED_WITH":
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
                notes=f"Suggested from shared identifier: {match['evidence']}",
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
                         "evidence": match["evidence"]},
            )
        return {
            "status": "accepted",
            "relationship_uuid": edge_uuid,
            "classification_id": str(classification_row.id) if classification_row else None,
            "verification_status": VerificationStatus.REPORTED.value,
        }

    # --- Next steps -------------------------------------------------------

    def suggest_next_steps(
        self, sketch_id: UUID, user_id: UUID
    ) -> List[Dict[str, Any]]:
        """Gap-based, actionable investigative next steps.

        Authorized Individuals (primary subjects and family members)
        are checked for missing phones, emails, addresses, family
        structure, photo, birth date, court records, and
        dossier/timeline documents; Phone, Email, Username, and
        Location nodes are checked for enrichers that have not yet
        run on them. An enricher that already succeeded (or is
        queued/running) on a node is not re-suggested; incomplete
        jobs stay open and contribute their suggested prerequisite
        enrichers as steps. Failed jobs,
        pending merge candidates, contradictions, and promotable
        related people are included as review steps.

        Args:
            sketch_id: Sketch to analyze.
            user_id: Requesting user (permission-checked for read).

        Returns:
            Up to 40 step dicts sorted by (priority, label). Every
            step carries id, kind, title, detail, priority,
            enricher, node_id, node_uuid, label, job_id, count, and
            an action payload the UI turns into a button.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        _, _, graph = self._graph_uuid_sets(sketch_id)
        subjects = self._subject_repo.get_by_sketch(sketch_id)
        jobs = self._job_repo.get_by_sketch(sketch_id, limit=500)

        node_by_id = {n.id: n for n in graph.nodes if n.id}
        node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}
        adjacency: Dict[str, List[Tuple[str, Any]]] = defaultdict(list)
        for edge in graph.edges:
            src = node_by_id.get(edge.source)
            tgt = node_by_id.get(edge.target)
            if src is None or tgt is None:
                continue
            edge_label = (edge.label or "").upper()
            adjacency[edge.source].append((edge_label, tgt))
            adjacency[edge.target].append((edge_label, src))
        documents = [n for n in graph.nodes if _node_type(n) == "document"]

        # (enricher, node_uuid) pairs that must not be re-suggested.
        settled: Set[Tuple[str, str]] = set()
        for job in jobs:
            if _enum_value(job.status) in _SUCCESS_STATUSES + _ACTIVE_STATUSES:
                for target in job.target_node_uuids or []:
                    settled.add((job.enricher_name, target))

        # (enricher, node key) -> {"node": node, "reasons": [...]}
        pending: Dict[Tuple[str, str], Dict[str, Any]] = {}

        def add_reason(
            enricher: str,
            node: Any,
            priority: int,
            title: str,
            detail: str,
        ) -> None:
            """Queue one gap reason, merging duplicates per node."""
            if node.uuid and (enricher, node.uuid) in settled:
                return
            key = (enricher, node.uuid or node.id or "")
            entry = pending.setdefault(key, {"node": node, "reasons": []})
            entry["reasons"].append((priority, title, detail))

        # Authorized Individuals: gap analysis.
        for subject in subjects:
            if _enum_value(subject.role) not in _AUTHORIZED_ROLES:
                continue
            node = node_by_uuid.get(subject.node_uuid)
            if node is None:
                continue
            for enricher, priority, title, detail in self._individual_reasons(
                node, adjacency, documents
            ):
                add_reason(enricher, node, priority, title, detail)

        # Identifier nodes: enrichers that have not run on them.
        for node in graph.nodes:
            for enricher, priority, title, detail in self._identifier_reasons(node):
                add_reason(enricher, node, priority, title, detail)

        # Incomplete jobs: their suggested prerequisites become
        # steps (deduped against gap reasons by add_reason), so a
        # photo run that could not check Gravatar yet surfaces the
        # email-discovery work that unlocks it.
        for enricher, node, priority, title, detail in (
            self._incomplete_prerequisites(jobs, node_by_uuid)
        ):
            add_reason(enricher, node, priority, title, detail)

        steps: List[Dict[str, Any]] = []
        for (enricher, _key), entry in pending.items():
            node = entry["node"]
            reasons: List[Tuple[int, str, str]] = entry["reasons"]
            priority = min(r[0] for r in reasons)
            title = next(r[1] for r in reasons if r[0] == priority)
            details: List[str] = []
            for _p, _t, text in sorted(reasons, key=lambda r: r[0]):
                if text not in details:
                    details.append(text)
            steps.append({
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
            })

        steps.extend(
            self._review_steps(sketch_id, user_id, subjects, jobs, node_by_uuid)
        )
        steps.sort(
            key=lambda s: (s["priority"], (s["label"] or "").lower(), s["title"])
        )
        return steps[:_MAX_NEXT_STEPS]

    def _individual_reasons(
        self,
        node: Any,
        adjacency: Dict[str, List[Tuple[str, Any]]],
        documents: List[Any],
    ) -> List[Tuple[str, int, str, str]]:
        """Gap reasons for one authorized Individual.

        Args:
            node: The Individual graph node.
            adjacency: Node element id -> (edge label, neighbor) pairs.
            documents: All Document nodes in the sketch.

        Returns:
            (enricher, priority, title, detail) tuples, one per gap
            reason; duplicates per enricher are merged by the caller.
        """
        props = _node_props(node)
        label = str(props.get("full_name") or node.nodeLabel or "this person")
        neighbors = adjacency.get(node.id, [])
        neighbor_types = {_node_type(n) for _lbl, n in neighbors}
        edge_labels = {lbl for lbl, _n in neighbors}
        locations = [n for _lbl, n in neighbors if _node_type(n) == "location"]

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
        has_family = "RELATED_TO" in edge_labels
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
        birth_year = _birth_year(props)
        birth_missing = birth_year is None and not _has_text(
            props.get("birth_date")
        )
        markers = self._document_markers(label, neighbors, documents)

        reasons: List[Tuple[str, int, str, str]] = []

        if not has_phones:
            reasons.append((
                "individual_to_tps", 1,
                f"Find phone numbers for {label}",
                f"No phone numbers are linked to {label} yet; "
                "TruePeopleSearch returns numbers, addresses, and "
                "relatives in one pass.",
            ))
            reasons.append((
                "individual_to_thatsthem", 2,
                f"Find more phone numbers for {label}",
                f"That's Them is a second people-search source for "
                f"{label}; its masked numbers still partially verify "
                "candidates.",
            ))
            reasons.append((
                "individual_to_anywho", 3,
                f"Search AnyWho for {label}",
                f"AnyWho is another people-search source for "
                f"{label}'s numbers and addresses.",
            ))

        partials = _uncompleted_phone_partials(props)
        if partials:
            masks = ", ".join(_partial_display(p) for p in partials[:4])
            reasons.append((
                "individual_to_tps", 2,
                f"Complete masked phone numbers for {label}",
                f"Masked numbers on file ({masks}) are not completed "
                "yet; a full-number source can resolve them.",
            ))

        if not has_family:
            reasons.append((
                "individual_to_tps", 1,
                f"Find family members for {label}",
                f"No family relationships are recorded for {label} "
                "yet; TruePeopleSearch lists relatives and associates.",
            ))
            reasons.append((
                "individual_to_thatsthem", 2,
                f"Find relatives for {label}",
                f"That's Them lists relatives and associates for "
                f"{label}.",
            ))
            reasons.append((
                "individual_to_family_graph", 3,
                f"Build family graph for {label}",
                f"No family graph exists for {label} yet; it "
                "organizes the relatives and shared identifiers "
                "already collected.",
            ))
            older = _is_older(props, birth_year)
            if older or _is_deceased(props):
                evidence = (
                    f"{label} was born in {birth_year}"
                    if birth_year is not None
                    else f"{label} is recorded as deceased"
                )
                reasons.append((
                    "individual_to_legacy", 2,
                    f"Search obituaries for {label}",
                    f"{evidence}; obituaries name surviving family "
                    "and maiden names.",
                ))
                reasons.append((
                    "individual_to_findagrave", 2,
                    f"Search Find a Grave for {label}",
                    f"{evidence}; grave records often link spouses, "
                    "parents, and children.",
                ))

        if birth_missing:
            reasons.append((
                "individual_to_thatsthem", 2,
                f"Find birth date for {label}",
                f"No birth date is recorded for {label}; That's "
                "Them records often include one.",
            ))

        if not has_photo:
            if not has_emails and not has_usernames:
                # Photo sources cannot be checked yet: Gravatar
                # needs an email and social photos need accounts.
                # Keep the step visible but behind discovery work.
                reasons.append((
                    "individual_to_photos", 3,
                    f"Find a photo of {label}",
                    f"No photo is on file for {label}. Run after "
                    "email/username discovery so Gravatar and "
                    "social photos can be checked.",
                ))
            else:
                reasons.append((
                    "individual_to_photos", 2,
                    f"Find a photo of {label}",
                    f"No photo is on file for {label}.",
                ))

        if not has_emails:
            reasons.append((
                "individual_to_email_permutations", 3,
                f"Generate likely email addresses for {label}",
                f"No email addresses are linked to {label} yet; "
                "permutations produce candidates to verify.",
            ))

        if not locations:
            reasons.append((
                "individual_to_tps", 1,
                f"Find addresses for {label}",
                f"No addresses are linked to {label} yet; "
                "TruePeopleSearch returns address history.",
            ))
            reasons.append((
                "individual_to_anywho", 2,
                f"Find address history for {label}",
                f"AnyWho lists address history for {label}.",
            ))

        indiana = any(
            _is_indiana_location(_node_props(loc)) for loc in locations
        )
        if indiana and "courtcase" not in neighbor_types:
            reasons.append((
                "individual_to_mycase", 3,
                f"Search Indiana court records for {label}",
                f"{label} has an Indiana address and no court "
                "cases on file.",
            ))

        if locations and "coresidence" not in markers:
            reasons.append((
                "individual_to_coresidence", 3,
                f"Find who else lived with {label}",
                f"{label} has known addresses but no co-residence "
                "analysis yet.",
            ))

        if "dossier" not in markers:
            reasons.append((
                "individual_to_dossier", 4,
                f"Build dossier for {label}",
                f"No dossier document exists for {label} yet.",
            ))
        if "timeline" not in markers:
            reasons.append((
                "individual_to_timeline", 4,
                f"Build timeline for {label}",
                f"No timeline document exists for {label} yet.",
            ))
        return reasons

    def _identifier_reasons(
        self, node: Any
    ) -> List[Tuple[str, int, str, str]]:
        """Enricher reasons for a Phone/Email/Username/Location node.

        Args:
            node: Graph node of any type.

        Returns:
            (enricher, priority, title, detail) tuples; empty for
            node types with no identifier enrichers. Enrichers that
            already ran on the node are filtered by the caller.
        """
        node_type = _node_type(node)
        props = _node_props(node)
        label = str(props.get("value") or node.nodeLabel or node_type)
        if node_type == "phone":
            return [
                ("phone_to_tps", 2, f"Reverse-lookup {label}",
                 "This number has not been reverse-looked-up yet; "
                 "TruePeopleSearch can identify its owner."),
                ("phone_to_validator", 3, f"Validate {label}",
                 "Carrier and line-type validation has not run on "
                 "this number."),
                ("phone_to_prior_holder", 3,
                 f"Find prior holders of {label}",
                 "Prior holders of this number have not been "
                 "checked; a prior holder at a subject's address "
                 "is a lead."),
            ]
        if node_type == "email":
            return [
                ("email_to_zehef", 2, f"Find accounts for {label}",
                 "This email has not been checked for linked "
                 "accounts and photos (Zehef)."),
                ("email_to_behindtheemail", 3,
                 f"Check {label} with Behind the Email",
                 "Behind the Email has not run on this address."),
                ("email_to_holehe", 3, f"Find registrations for {label}",
                 "Holehe checks where this email is registered; "
                 "it has not run yet."),
            ]
        if node_type == "username":
            return [
                ("username_to_whatsmyname", 3,
                 f"Find accounts for username {label}",
                 "WhatsMyName has not searched this username "
                 "across sites yet."),
                ("username_to_deepfind", 3,
                 f"Deep-search username {label}",
                 "DeepFind has not run on this username."),
            ]
        if node_type == "location" and _is_indiana_location(props):
            return [
                ("location_to_beacon", 3,
                 f"Property records for {label}",
                 "This Indiana address has no Beacon "
                 "property-record lookup yet."),
            ]
        return []

    def _incomplete_prerequisites(
        self,
        jobs: List[Any],
        node_by_uuid: Dict[str, Any],
    ) -> List[Tuple[str, Any, int, str, str]]:
        """Prerequisite steps recorded by incomplete jobs.

        An incomplete job ran cleanly but could not check every
        applicable source; its outcome names the enrichers that
        would unlock those sources. Each becomes a step on the
        job's target node (the caller's add_reason dedupes against
        gap reasons and settled enrichers).

        Args:
            jobs: Enrichment jobs for the sketch (newest first).
            node_by_uuid: Graph nodes indexed by durable uuid.

        Returns:
            (enricher, node, priority, title, detail) tuples.
        """
        reasons: List[Tuple[str, Any, int, str, str]] = []
        seen: Set[Tuple[str, str]] = set()
        for job in jobs:
            if _enum_value(job.status) != "incomplete":
                continue
            outcome = getattr(job, "outcome", None) or {}
            if not isinstance(outcome, dict):
                continue
            prerequisites = outcome.get("suggested_prerequisites") or []
            if not prerequisites:
                continue
            goal = (
                "photo collection"
                if job.enricher_name == "individual_to_photos"
                else job.enricher_name
            )
            outcome_reason = str(outcome.get("reason") or "").strip()
            for target in job.target_node_uuids or []:
                node = node_by_uuid.get(target)
                if node is None:
                    continue
                props = _node_props(node)
                label = str(
                    props.get("full_name") or node.nodeLabel or "this person"
                )
                for enricher in prerequisites:
                    key = (str(enricher), target)
                    if key in seen:
                        continue
                    seen.add(key)
                    title = _PREREQUISITE_TITLES.get(
                        str(enricher), "Run {enricher} for {label}"
                    ).format(enricher=enricher, label=label)
                    detail = f"Prerequisite for {goal}."
                    if outcome_reason:
                        detail = f"{detail} {outcome_reason}"
                    reasons.append((str(enricher), node, 2, title, detail[:300]))
        return reasons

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
    ) -> List[Dict[str, Any]]:
        """Non-enricher steps: retries, merges, contradictions, promotions.

        Args:
            sketch_id: Sketch being reviewed.
            user_id: Requesting user.
            subjects: Subject rows for the sketch.
            jobs: Enrichment jobs for the sketch (newest first).
            node_by_uuid: Graph nodes indexed by durable uuid.

        Returns:
            Step dicts in the shared next-step contract.
        """
        steps: List[Dict[str, Any]] = []

        failed = [j for j in jobs if _enum_value(j.status) == "failed"]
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
                "detail": (job.error or "The last run failed.")[:200],
                "priority": 2,
                "enricher": job.enricher_name,
                "node_id": node.id if node is not None else None,
                "node_uuid": targets[0] if targets else None,
                "label": label,
                "job_id": str(job.id),
                "count": None,
                "action": {"type": "retry_job", "job_id": str(job.id)},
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
            })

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
            })
        return steps

    # --- Review queue -----------------------------------------------------

    def review_queue(self, sketch_id: UUID, user_id: UUID) -> Dict[str, Any]:
        """Everything awaiting an investigator decision in one place."""
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        _, _, graph = self._graph_uuid_sets(sketch_id)
        candidates = self._candidate_repo.get_by_sketch(
            sketch_id, status=MergeCandidateStatus.PROPOSED
        )
        suggestions = self._suggestion_repo.get_pending(sketch_id)
        flagged_nodes = [
            {
                "node_uuid": n.uuid,
                "label": n.nodeLabel,
                "reason": node_props_dict(n).get("review_reason"),
            }
            for n in graph.nodes
            if node_props_dict(n).get("needs_review")
        ]
        failed_jobs = [
            j for j in self._job_repo.get_by_sketch(sketch_id, limit=50)
            if j.status.value in ("failed",)
        ]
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
                }
                for c in candidates
            ],
            "collection_suggestions": [
                {
                    "id": str(s.id),
                    "suggested_name": s.suggested_name,
                    "rule_name": s.rule_name,
                    "member_count": len(s.member_uuids or []),
                }
                for s in suggestions
            ],
            "relationship_suggestions": self.suggest_relationships(
                sketch_id, user_id
            ),
            "contradictions": self.find_contradictions(sketch_id, user_id),
            "flagged_nodes": flagged_nodes,
            "failed_jobs": [
                {"id": str(j.id), "enricher": j.enricher_name,
                 "error": (j.error or "")[:200]}
                for j in failed_jobs
            ],
            "next_steps": self.suggest_next_steps(sketch_id, user_id),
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
    )
