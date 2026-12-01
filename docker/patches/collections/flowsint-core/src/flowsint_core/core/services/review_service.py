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
        """Deterministic, evidence-backed investigative next steps."""
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        steps: List[Dict[str, Any]] = []
        _, _, graph = self._graph_uuid_sets(sketch_id)
        subjects = self._subject_repo.get_by_sketch(sketch_id)
        jobs = self._job_repo.get_by_sketch(sketch_id, limit=200)
        enriched_targets: Set[str] = set()
        for job in jobs:
            enriched_targets.update(job.target_node_uuids or [])

        for subject in subjects:
            if subject.role.value not in ("primary_subject", "family_member"):
                continue
            if subject.node_uuid not in enriched_targets:
                steps.append({
                    "kind": "enrich_subject",
                    "node_uuid": subject.node_uuid,
                    "label": subject.node_label,
                    "detail": (
                        "Primary subject has no enrichment job yet"
                        if subject.role.value == "primary_subject"
                        else "Family member has no enrichment job yet"
                    ),
                })
        failed = [j for j in jobs if j.status.value == "failed"]
        for job in failed[:5]:
            steps.append({
                "kind": "retry_failed_job",
                "job_id": str(job.id),
                "enricher": job.enricher_name,
                "detail": (job.error or "job failed")[:200],
            })
        pending_candidates = self._candidate_repo.get_by_sketch(
            sketch_id, status=MergeCandidateStatus.PROPOSED
        )
        if pending_candidates:
            steps.append({
                "kind": "review_merge_candidates",
                "count": len(pending_candidates),
                "detail": "Merge candidates await an approve/reject decision",
            })
        contradictions = self.find_contradictions(sketch_id, user_id)
        if contradictions:
            steps.append({
                "kind": "resolve_contradictions",
                "count": len(contradictions),
                "detail": "Conflicting values or identity conflicts need review",
            })
        # Restricted related people carrying strong identifiers are
        # promotable leads. Family members are already unrestricted,
        # so they are covered by the enrich_subject step above.
        node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}
        for subject in subjects:
            if subject.role.value in ("primary_subject", "family_member"):
                continue
            node = node_by_uuid.get(subject.node_uuid)
            if node is None:
                continue
            props = _node_props(node)
            identifiers = [
                k for k in ("phone", "email", "birth_date")
                if props.get(k)
            ]
            if identifiers:
                steps.append({
                    "kind": "consider_promotion",
                    "node_uuid": subject.node_uuid,
                    "label": subject.node_label,
                    "detail": (
                        f"Related person carries {', '.join(identifiers)}; "
                        "consider promoting to primary subject if in scope"
                    ),
                })
        # Subjects with no identifier nodes linked.
        neighbors: Dict[str, Set[str]] = defaultdict(set)
        node_by_id = {n.id: n for n in graph.nodes}
        for edge in graph.edges:
            neighbors[edge.source].add(edge.target)
            neighbors[edge.target].add(edge.source)
        for subject in subjects:
            if subject.role.value != "primary_subject":
                continue
            node = node_by_uuid.get(subject.node_uuid)
            if node is None:
                continue
            linked_types = {
                (node_by_id[nid].nodeType or "").lower()
                for nid in neighbors.get(node.id, set()) if nid in node_by_id
            }
            missing = [
                t for t in ("phone", "email", "location") if t not in linked_types
            ]
            if missing:
                steps.append({
                    "kind": "collect_identifiers",
                    "node_uuid": subject.node_uuid,
                    "label": subject.node_label,
                    "detail": f"No linked {', '.join(missing)} nodes yet",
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
