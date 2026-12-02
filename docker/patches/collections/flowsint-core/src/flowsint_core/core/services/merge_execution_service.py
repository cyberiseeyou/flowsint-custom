"""Merge execution: fold a duplicate node into its canonical node.

A merge removes the duplicate from the graph without losing
information:

- Properties merge into the canonical node (host-computed
  ``merged_properties`` when supplied, else a lossless core-side
  union merge: non-empty wins, later ``collected_at`` wins
  conflicts, list fields and aliases union, both names kept).
- Every relationship touching the duplicate is re-created on the
  canonical node with its original properties (reported dates,
  validity periods, holder kinds survive); when the canonical
  already has the same relationship, the properties merge instead
  of duplicating the edge.
- Observations, subject designations, collection memberships, and
  relationship classifications re-point to the canonical node /
  replacement relationships.
- The duplicate node is then soft-deleted (``deleted_at``), so it
  disappears from the graph while remaining recoverable, and a
  full snapshot of the duplicate (properties + relationships) is
  stored in the execution report and audit record.

The caller records the returned report on the merge candidate;
``status`` is ``success``, ``partial_failure`` (some step warned),
or ``failed`` (nothing was changed).
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import AuditActorType, CollectionMemberType
from ..graph import create_graph_service
from ..graph.types import node_props_dict
from ..models import CollectionMember, Observation, PrimarySubject
from ..repositories import SketchRepository
from .audit_service import AuditService, create_audit_service
from .base import BaseService
from .exceptions import NotFoundError, ValidationError

# Relationship labels that are merge bookkeeping, never re-pointed.
_BOOKKEEPING_LABELS = {"MERGED_INTO", "NEEDS_REVIEW"}

# Node properties never copied from a duplicate.
_IDENTITY_FIELDS = {
    "element_id", "id", "node_type", "nodeType", "nodeLabel",
    "node_label", "sketch_id", "uuid",
}
_BOOKKEEPING_FIELDS = {
    "merged_into", "status", "needs_review", "review_reason",
    "distinct_from", "merge_operation_id", "deleted_at",
}
_LIST_FIELDS = {
    "aliases", "alias", "phone_numbers", "phones", "emails",
    "addresses", "sources",
}
_JSON_LIST_FIELDS = {"partial_phones", "partial_emails", "completed_partials"}

# Subject-role strength for merge transfer (higher wins).
_ROLE_RANK = {
    "primary_subject": 5,
    "family_member": 4,
    "secondary_subject": 3,
    "related_person": 2,
    "candidate_subject": 1,
    "associate": 1,
    "witness": 1,
    "organization_contact": 1,
}

# Identity fields where an investigator-seeded side always wins a
# merge conflict, regardless of collected_at (seed facts are
# authoritative; enricher data never overwrites them).
_SEED_IDENTITY_FIELDS = {
    "full_name", "first_name", "middle_name", "last_name",
    "birth_date", "current_address", "place_of_residence",
    "seed_anchors", "known_addresses", "prior_cities",
    "employment", "descriptors",
}


def _is_investigator_seeded(props: Dict[str, Any]) -> bool:
    """True when a node's provenance includes investigator_seed."""
    sources = props.get("sources")
    if isinstance(sources, (list, tuple)) and "investigator_seed" in sources:
        return True
    return str(props.get("source") or "") == "investigator_seed"


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _parse_ts(value: Any) -> datetime:
    """Parse an ISO timestamp, defaulting to epoch on failure."""
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)


def _as_list(value: Any) -> List[Any]:
    """Coerce a property value to a list."""
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return parsed
        except (ValueError, TypeError):
            pass
        return [value] if value else []
    return [value]


def _union_values(a: Any, b: Any) -> List[Any]:
    """Union two list-ish values, preserving order, deduped by text."""
    out: List[Any] = []
    seen = set()
    for item in _as_list(a) + _as_list(b):
        key = json.dumps(item, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def merge_node_properties(
    canonical: Dict[str, Any], duplicate: Dict[str, Any]
) -> Tuple[Dict[str, Any], List[str]]:
    """Losslessly merge duplicate properties into canonical ones.

    Non-empty values win; conflicts go to the later
    ``collected_at`` — except identity fields, where an
    investigator-seeded side always wins regardless of timestamps
    (seed facts are authoritative). List and JSON-list fields
    union; aliases union with both full names. The losing value
    of a scalar conflict remains available in the duplicate's
    observations, which re-point to the canonical node.

    Args:
        canonical: Canonical node's properties.
        duplicate: Duplicate node's properties.

    Returns:
        (merged properties, changed field names).
    """
    merged: Dict[str, Any] = dict(canonical)
    changed: List[str] = []
    canon_ts = _parse_ts(canonical.get("collected_at"))
    dup_ts = _parse_ts(duplicate.get("collected_at"))
    canon_seeded = _is_investigator_seeded(canonical)
    dup_seeded = _is_investigator_seeded(duplicate)
    for key, dup_val in duplicate.items():
        if key in _IDENTITY_FIELDS or key in _BOOKKEEPING_FIELDS:
            continue
        if key in ("merged_from", "merge_sources"):
            continue
        if key in _LIST_FIELDS:
            union = _union_values(merged.get(key), dup_val)
            if union != _as_list(merged.get(key)):
                merged[key] = union
                changed.append(key)
            continue
        if key in _JSON_LIST_FIELDS:
            union = _union_values(merged.get(key), dup_val)
            if union:
                merged[key] = json.dumps(union)
                if key not in changed:
                    changed.append(key)
            continue
        canon_val = merged.get(key)
        if canon_val in (None, "", []):
            if dup_val not in (None, "", []):
                merged[key] = dup_val
                changed.append(key)
        elif dup_val not in (None, "", []) and str(canon_val) != str(dup_val):
            if key in _SEED_IDENTITY_FIELDS and canon_seeded != dup_seeded:
                # Seeded side wins identity conflicts outright.
                if dup_seeded:
                    merged[key] = dup_val
                    changed.append(key)
                continue
            if dup_ts > canon_ts:
                merged[key] = dup_val
                changed.append(key)
    aliases = _union_values(merged.get("aliases"), duplicate.get("aliases"))
    for name_val in (canonical.get("full_name"), duplicate.get("full_name")):
        if name_val and str(name_val) not in [str(a) for a in aliases]:
            aliases.append(str(name_val))
    if aliases:
        merged["aliases"] = aliases
    return merged, changed


def _merge_edge_properties(
    existing: Dict[str, Any], incoming: Dict[str, Any]
) -> Dict[str, Any]:
    """Merge relationship properties without dropping values."""
    merged = dict(existing or {})
    for key, value in (incoming or {}).items():
        if key in ("uuid", "id", "sketch_id", "deleted_at"):
            continue
        current = merged.get(key)
        if current in (None, "", []):
            if value not in (None, "", []):
                merged[key] = value
        elif value not in (None, "", []) and str(current) != str(value):
            if _parse_ts(incoming.get("collected_at")) > _parse_ts(
                merged.get("collected_at")
            ):
                merged[key] = value
    return merged


class MergeExecutionService(BaseService):
    """Execute node merges with full information transfer."""

    def __init__(
        self,
        db: Session,
        sketch_repo: SketchRepository,
        investigation_repo=None,
        audit_service: Optional[AuditService] = None,
        **kwargs,
    ):
        super().__init__(db, **kwargs)
        self._sketch_repo = sketch_repo
        self._investigation_repo = investigation_repo
        self._audit = audit_service

    def execute_merge(
        self,
        sketch_id: UUID,
        canonical_uuid: str,
        duplicate_uuid: str,
        user_id: UUID,
        merged_properties: Optional[Dict[str, Any]] = None,
        actor_type: AuditActorType = AuditActorType.INVESTIGATOR,
    ) -> Dict[str, Any]:
        """Merge ``duplicate_uuid`` into ``canonical_uuid``.

        Args:
            sketch_id: Sketch holding both nodes.
            canonical_uuid: Durable uuid of the surviving node.
            duplicate_uuid: Durable uuid of the node to remove.
            user_id: Acting user (permission-checked for update).
            merged_properties: Host-computed merged properties;
                computed losslessly here when omitted.
            actor_type: Audit actor classification.

        Returns:
            Execution report with status, operation id, transfer
            counts, warnings, and the duplicate snapshot.
        """
        operation_id = f"merge-{uuid.uuid4().hex[:12]}"
        report: Dict[str, Any] = {
            "status": "failed",
            "merge_operation_id": operation_id,
            "canonical_uuid": canonical_uuid,
            "duplicate_uuid": duplicate_uuid,
            "edges_moved": 0,
            "edges_merged": 0,
            "observations_moved": 0,
            "subject_transferred": False,
            "collections_moved": 0,
            "classifications_moved": 0,
            "warnings": [],
        }
        if canonical_uuid == duplicate_uuid:
            raise ValidationError("Cannot merge a node into itself")
        sketch = self._sketch_repo.get_by_id(sketch_id)
        if sketch is None:
            raise NotFoundError("Sketch not found")
        self._check_permission(user_id, sketch.investigation_id, ["update"])

        graph_service = create_graph_service(
            sketch_id=str(sketch_id), enable_batching=False
        )
        graph = graph_service.get_sketch_graph()
        node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}
        node_by_id = {n.id: n for n in graph.nodes if n.id}
        canonical = node_by_uuid.get(canonical_uuid)
        duplicate = node_by_uuid.get(duplicate_uuid)
        if canonical is None or duplicate is None:
            raise NotFoundError(
                "Merge nodes not found (already merged or deleted?)"
            )
        canon_props = node_props_dict(canonical)
        dup_props = node_props_dict(duplicate)

        # Snapshot first: the duplicate's full record survives in
        # the report/audit even though the node leaves the graph.
        dup_edges = [
            e for e in graph.edges
            if duplicate.id in (e.source, e.target)
        ]
        snapshot = {
            "uuid": duplicate_uuid,
            "label": duplicate.nodeLabel,
            "node_type": duplicate.nodeType,
            "properties": dup_props,
            "relationships": [
                {
                    "label": e.label,
                    "direction": "out" if e.source == duplicate.id else "in",
                    "other_uuid": (
                        node_by_id.get(
                            e.target if e.source == duplicate.id else e.source
                        ).uuid
                        if node_by_id.get(
                            e.target if e.source == duplicate.id else e.source
                        )
                        else None
                    ),
                    "other_label": (
                        node_by_id.get(
                            e.target if e.source == duplicate.id else e.source
                        ).nodeLabel
                        if node_by_id.get(
                            e.target if e.source == duplicate.id else e.source
                        )
                        else None
                    ),
                    "properties": dict(e.properties or {}),
                }
                for e in dup_edges
            ],
        }
        report["snapshot"] = snapshot

        warnings: List[Dict[str, str]] = report["warnings"]

        # 1. Canonical properties.
        if merged_properties:
            merged_props = {
                k: v for k, v in merged_properties.items()
                if k not in _IDENTITY_FIELDS and v is not None
            }
            changed = [
                k for k, v in merged_props.items()
                if str(canon_props.get(k)) != str(v)
            ]
        else:
            merged_props, changed = merge_node_properties(canon_props, dup_props)
        merged_from = _as_list(canon_props.get("merged_from"))
        merged_from.append({
            "uuid": duplicate_uuid,
            "label": duplicate.nodeLabel,
            "merged_at": _now_iso(),
            "merge_operation_id": operation_id,
        })
        merged_props["merged_from"] = json.dumps(merged_from)
        merged_props["collected_at"] = _now_iso()
        try:
            graph_service.update_node(
                element_id=canonical.id,
                updates={"nodeProperties": merged_props},
            )
            report["changed_fields"] = changed
        except Exception as exc:  # noqa: BLE001
            warnings.append({"operation": "update_canonical", "error": str(exc)})
            return report

        # 2. Relationships: re-create on canonical with properties,
        #    merging properties when the edge already exists.
        existing: Dict[Tuple[str, str, str], Any] = {}
        for e in graph.edges:
            existing[(e.source, e.target, (e.label or "").upper())] = e
        created_props: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        for edge in dup_edges:
            label = (edge.label or "RELATED_TO").upper()
            if label in _BOOKKEEPING_LABELS:
                continue
            other_id = edge.target if edge.source == duplicate.id else edge.source
            if other_id == canonical.id:
                continue  # pair-internal edge; dies with the duplicate
            if edge.source == duplicate.id:
                src_id, tgt_id = canonical.id, other_id
            else:
                src_id, tgt_id = other_id, canonical.id
            props = {
                k: v for k, v in dict(edge.properties or {}).items()
                if k not in ("uuid", "id", "sketch_id", "deleted_at")
            }
            key = (src_id, tgt_id, label)
            try:
                if key in created_props:
                    # Created earlier in this merge: fold properties
                    # in through another MERGE+SET.
                    merged_edge_props = _merge_edge_properties(
                        created_props[key], props
                    )
                    created = graph_service.create_relationship_by_element_id(
                        from_element_id=src_id,
                        to_element_id=tgt_id,
                        rel_label=label,
                        properties=merged_edge_props or None,
                    )
                    created_props[key] = merged_edge_props
                    report["edges_merged"] += 1
                    new_edge_uuid = (created or {}).get("uuid")
                elif key in existing:
                    target_edge = existing[key]
                    merged_edge_props = _merge_edge_properties(
                        dict(target_edge.properties or {}), props
                    )
                    graph_service.update_relationship(
                        element_id=target_edge.id,
                        properties=merged_edge_props,
                    )
                    report["edges_merged"] += 1
                    new_edge_uuid = (target_edge.properties or {}).get("uuid")
                else:
                    created = graph_service.create_relationship_by_element_id(
                        from_element_id=src_id,
                        to_element_id=tgt_id,
                        rel_label=label,
                        properties=props or None,
                    )
                    report["edges_moved"] += 1
                    created_props[key] = props
                    new_edge_uuid = (created or {}).get("uuid")
                old_edge_uuid = (edge.properties or {}).get("uuid")
                if old_edge_uuid and new_edge_uuid:
                    moved = self._repoint_classifications(
                        str(old_edge_uuid), str(new_edge_uuid)
                    )
                    report["classifications_moved"] += moved
            except Exception as exc:  # noqa: BLE001
                warnings.append({
                    "operation": "move_relationship",
                    "label": label,
                    "error": str(exc),
                })

        # 3. PostgreSQL records re-point to the canonical node.
        try:
            report["observations_moved"] = self._repoint_observations(
                sketch_id, duplicate_uuid, canonical_uuid, operation_id
            )
        except Exception as exc:  # noqa: BLE001
            warnings.append({"operation": "repoint_observations",
                             "error": str(exc)})
        try:
            report["subject_transferred"] = self._transfer_subject(
                sketch_id, duplicate_uuid, canonical_uuid, canonical
            )
        except Exception as exc:  # noqa: BLE001
            warnings.append({"operation": "transfer_subject",
                             "error": str(exc)})
        try:
            report["collections_moved"] = self._repoint_collections(
                duplicate_uuid, canonical_uuid
            )
        except Exception as exc:  # noqa: BLE001
            warnings.append({"operation": "repoint_collections",
                             "error": str(exc)})

        # 4. Remove the duplicate node (soft delete: gone from the
        #    graph, recoverable in Neo4j with its snapshot above).
        try:
            deleted = graph_service.delete_nodes([duplicate.id])
            if not deleted:
                warnings.append({
                    "operation": "delete_duplicate",
                    "error": "duplicate node was not deleted",
                })
        except Exception as exc:  # noqa: BLE001
            warnings.append({"operation": "delete_duplicate",
                             "error": str(exc)})

        # 5. Verify the duplicate is gone and the canonical remains.
        try:
            after = graph_service.get_sketch_graph()
            after_uuids = {n.uuid for n in after.nodes if n.uuid}
            report["duplicate_removed"] = duplicate_uuid not in after_uuids
            report["canonical_present"] = canonical_uuid in after_uuids
            if not report["duplicate_removed"]:
                warnings.append({
                    "operation": "verify",
                    "error": "duplicate still present after merge",
                })
        except Exception as exc:  # noqa: BLE001
            warnings.append({"operation": "verify", "error": str(exc)})

        report["status"] = "partial_failure" if warnings else "success"
        if self._audit:
            self._audit.record(
                action=f"merge.{report['status']}",
                actor_type=actor_type,
                actor_id=user_id,
                sketch_id=sketch_id,
                target_type="node",
                target_id=canonical_uuid,
                details={
                    "merge_operation_id": operation_id,
                    "duplicate_uuid": duplicate_uuid,
                    "duplicate_label": duplicate.nodeLabel,
                    "edges_moved": report["edges_moved"],
                    "edges_merged": report["edges_merged"],
                    "observations_moved": report["observations_moved"],
                    "warnings": warnings,
                    "snapshot": snapshot,
                },
            )
        return report

    # -- PostgreSQL re-pointing -------------------------------------

    def _repoint_observations(
        self,
        sketch_id: UUID,
        duplicate_uuid: str,
        canonical_uuid: str,
        operation_id: str,
    ) -> int:
        """Move the duplicate's observations onto the canonical node."""
        rows = (
            self._db.query(Observation)
            .filter(
                Observation.sketch_id == sketch_id,
                Observation.node_uuid == duplicate_uuid,
            )
            .all()
        )
        for row in rows:
            row.node_uuid = canonical_uuid
        # Provenance marker: the merge itself is an observation.
        self._db.add(Observation(
            sketch_id=sketch_id,
            node_uuid=canonical_uuid,
            property_name="merged_from",
            value_text=duplicate_uuid,
            value_json={"merge_operation_id": operation_id},
            source="merge_execution",
        ))
        self._db.commit()
        return len(rows)

    def _transfer_subject(
        self,
        sketch_id: UUID,
        duplicate_uuid: str,
        canonical_uuid: str,
        canonical_node: Any,
    ) -> bool:
        """Transfer/merge the duplicate's subject designation."""
        dup_subject = (
            self._db.query(PrimarySubject)
            .filter(
                PrimarySubject.sketch_id == sketch_id,
                PrimarySubject.node_uuid == duplicate_uuid,
            )
            .first()
        )
        if dup_subject is None:
            return False
        canon_subject = (
            self._db.query(PrimarySubject)
            .filter(
                PrimarySubject.sketch_id == sketch_id,
                PrimarySubject.node_uuid == canonical_uuid,
            )
            .first()
        )
        if canon_subject is None:
            dup_subject.node_uuid = canonical_uuid
            dup_subject.node_label = canonical_node.nodeLabel
            self._db.commit()
            return True
        # Both designated: keep the stronger role, OR the flags.
        dup_rank = _ROLE_RANK.get(str(dup_subject.role.value), 0)
        canon_rank = _ROLE_RANK.get(str(canon_subject.role.value), 0)
        if dup_rank > canon_rank:
            canon_subject.role = dup_subject.role
        canon_subject.enrichment_allowed = bool(
            canon_subject.enrichment_allowed or dup_subject.enrichment_allowed
        )
        self._db.delete(dup_subject)
        self._db.commit()
        return True

    def _repoint_collections(
        self, duplicate_uuid: str, canonical_uuid: str
    ) -> int:
        """Move collection memberships to the canonical node."""
        rows = (
            self._db.query(CollectionMember)
            .filter(
                CollectionMember.member_type == CollectionMemberType.NODE,
                CollectionMember.member_id == duplicate_uuid,
            )
            .all()
        )
        moved = 0
        for row in rows:
            clash = (
                self._db.query(CollectionMember)
                .filter(
                    CollectionMember.collection_id == row.collection_id,
                    CollectionMember.member_type == CollectionMemberType.NODE,
                    CollectionMember.member_id == canonical_uuid,
                )
                .first()
            )
            if clash is not None:
                self._db.delete(row)
            else:
                row.member_id = canonical_uuid
                moved += 1
        self._db.commit()
        return moved

    def _repoint_classifications(
        self, old_relationship_uuid: str, new_relationship_uuid: str
    ) -> int:
        """Move investigator classifications to a replacement edge."""
        from ..models import RelationshipClassification

        rows = (
            self._db.query(RelationshipClassification)
            .filter(
                RelationshipClassification.relationship_uuid
                == old_relationship_uuid
            )
            .all()
        )
        for row in rows:
            row.relationship_uuid = new_relationship_uuid
        if rows:
            self._db.commit()
        return len(rows)


def create_merge_execution_service(db: Session) -> MergeExecutionService:
    """Build the merge execution service with its repositories."""
    from ..repositories import InvestigationRepository

    return MergeExecutionService(
        db,
        SketchRepository(db),
        InvestigationRepository(db),
        audit_service=create_audit_service(db),
    )
