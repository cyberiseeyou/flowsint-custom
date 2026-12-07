"""Primary-subject designation service.

PostgreSQL (primary_subjects) is the authoritative record of each
entity's investigation role and who designated it. Designations are
mirrored onto the Neo4j node properties (investigation_role,
enrichment_allowed) that the enricher gate reads, and every change
writes an audit event.
"""
from __future__ import annotations

from typing import Any, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import ActivityKind, ActivityStatus, AuditActorType, InvestigationRole
from ..graph.types import node_props_dict
from ..models import PrimarySubject
from ..repositories import (
    PrimarySubjectRepository,
    SketchRepository,
)
from .activity_service import record_activity
from .audit_service import AuditService
from .collection_base import SketchScopedService
from .exceptions import NotFoundError, ValidationError


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return False


class SubjectService(SketchScopedService):
    """Designate and read investigation roles for sketch nodes."""

    def __init__(
        self,
        db: Session,
        subject_repo: PrimarySubjectRepository,
        sketch_repo: SketchRepository,
        investigation_repo,
        audit_service: AuditService,
        graph_service_factory=None,
        **kwargs,
    ):
        super().__init__(
            db, sketch_repo, investigation_repo,
            graph_service_factory=graph_service_factory, **kwargs,
        )
        self._subject_repo = subject_repo
        self._audit = audit_service

    def list_subjects(self, sketch_id: UUID, user_id: UUID) -> List[PrimarySubject]:
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        return self._subject_repo.get_by_sketch(sketch_id)

    def designate(
        self,
        sketch_id: UUID,
        node_uuid: str,
        role: InvestigationRole,
        user_id: UUID,
        via: str = "api",
        actor_type: AuditActorType = AuditActorType.INVESTIGATOR,
        notes: Optional[str] = None,
    ) -> PrimarySubject:
        """Set a node's investigation role in PG + Neo4j, with audit.

        enrichment_allowed is derived: true for primary_subject and
        family_member (relatives unrestricted — Mat, 2026-12-01);
        associates and all other roles stay restricted.
        """
        sketch = self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        node_uuids, _, graph = self._graph_uuid_sets(sketch_id)
        if node_uuid not in node_uuids:
            raise NotFoundError("Node not found in sketch graph")
        node = next(n for n in graph.nodes if n.uuid == node_uuid)
        allowed = role in (
            InvestigationRole.PRIMARY_SUBJECT,
            InvestigationRole.FAMILY_MEMBER,
        )

        record = self._subject_repo.get_by_node(sketch_id, node_uuid)
        previous_role = record.role.value if record else None
        if record is None:
            record = PrimarySubject(
                investigation_id=sketch.investigation_id,
                sketch_id=sketch_id,
                node_uuid=node_uuid,
            )
            self._subject_repo.add(record)
        record.node_label = node.nodeLabel
        record.role = role
        record.enrichment_allowed = allowed
        record.designated_by = user_id
        record.designated_via = via
        record.notes = notes
        self._commit()
        self._refresh(record)

        # Mirror onto the graph node the enricher gate reads. The gate
        # and graph reads resolve role props from the typed entity
        # (stored flattened as nodeProperties.*), so write both the
        # nested entity keys and the top-level duplicates; writing
        # only top-level leaves a stale nested role that wins on read.
        factory = self._graph_service_factory
        from ..graph import create_graph_service

        resolver = self._type_resolver_for_sketch(sketch_id)
        try:
            graph_service = (factory or create_graph_service)(
                sketch_id=str(sketch_id),
                enable_batching=False,
                type_resolver=resolver,
            )
        except TypeError:
            graph_service = (factory or create_graph_service)(
                sketch_id=str(sketch_id), enable_batching=False
            )
        graph_service.update_node(
            node.id,
            {
                "investigation_role": role.value,
                "enrichment_allowed": allowed,
                "nodeProperties": {
                    "investigation_role": role.value,
                    "enrichment_allowed": allowed,
                },
            },
        )

        self._audit.record(
            action="subject.role_changed",
            actor_type=actor_type,
            actor_id=user_id,
            sketch_id=sketch_id,
            investigation_id=sketch.investigation_id,
            target_type="node",
            target_id=node_uuid,
            details={
                "previous_role": previous_role,
                "role": role.value,
                "enrichment_allowed": allowed,
                "via": via,
                "node_label": node.nodeLabel,
            },
        )
        record_activity(
            sketch_id,
            ActivityKind.INFO,
            "investigator",
            (
                f"Role designated: {node.nodeLabel or node_uuid} → "
                f"{role.value.replace('_', ' ')}"
            ),
            detail=notes,
            meta={
                "triage": True,
                "decision": "role_designated",
                "node_uuid": node_uuid,
                "previous_role": previous_role,
                "role": role.value,
                "enrichment_allowed": allowed,
                "via": via,
            },
            status=ActivityStatus.DONE,
        )
        return record

    def sync_from_graph(self, sketch_id: UUID, user_id: UUID) -> int:
        """Backfill PG designations from existing node role properties.

        Nodes designated through the property editor before this record
        existed (or edited directly) gain a PG row; PG remains the
        authority afterwards. Returns rows created/updated.
        """
        sketch = self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        _, _, graph = self._graph_uuid_sets(sketch_id)
        changed = 0
        for node in graph.nodes:
            props = node_props_dict(node)
            role_raw = str(props.get("investigation_role") or "").lower()
            if not role_raw or not node.uuid:
                continue
            try:
                role = InvestigationRole(role_raw)
            except ValueError:
                continue
            allowed = _truthy(props.get("enrichment_allowed")) and role in (
                InvestigationRole.PRIMARY_SUBJECT,
                InvestigationRole.FAMILY_MEMBER,
            )
            record = self._subject_repo.get_by_node(sketch_id, node.uuid)
            if record is None:
                record = PrimarySubject(
                    investigation_id=sketch.investigation_id,
                    sketch_id=sketch_id,
                    node_uuid=node.uuid,
                    designated_via="graph_sync",
                )
                self._subject_repo.add(record)
                changed += 1
            elif record.role != role or record.enrichment_allowed != allowed:
                changed += 1
            record.node_label = node.nodeLabel
            record.role = role
            record.enrichment_allowed = allowed
        self._commit()
        return changed


def create_subject_service(db: Session) -> SubjectService:
    from ..repositories import InvestigationRepository
    from .audit_service import create_audit_service

    return SubjectService(
        db,
        PrimarySubjectRepository(db),
        SketchRepository(db),
        InvestigationRepository(db),
        create_audit_service(db),
    )
