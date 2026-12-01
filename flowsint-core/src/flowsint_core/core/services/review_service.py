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

    # --- Contradictions -------------------------------------------------

    def find_contradictions(
        self, sketch_id: UUID, user_id: UUID
    ) -> List[Dict[str, Any]]:
        """Conflicting values and identity conflicts needing review."""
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
        return contradictions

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
        queued/running) on a node is not re-suggested. Failed jobs,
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

        contradictions = self.find_contradictions(sketch_id, user_id)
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
    )
