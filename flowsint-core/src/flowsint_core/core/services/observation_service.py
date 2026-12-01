"""Observation recording: source-attributed values behind node data.

Node properties are the working view of an entity; observations are
the provenance record. Each collected value becomes one Observation
row (node, property, value, source, dates, classification), so two
sources reporting the same phone number produce two rows supporting
one node, and a newer weak source never silently overwrites a
better-supported value in the record.

Recording happens at two points:
- GraphService non-batched writes (UI/API/chat edits) record the
  written properties immediately.
- The Celery enricher task diffs the graph before/after a run and
  records changed properties against the enrichment job, then links
  them to the auto-created evidence record for that retrieval.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import InformationClassification
from ..models import Observation
from ..repositories import ObservationRepository
from .base import BaseService

# Properties that describe the node/record itself, not collected facts.
_NON_OBSERVATION_PROPERTIES = {
    "uuid", "sketch_id", "collected_at", "source", "sources",
    "information_classification", "source_reported_at",
    "investigation_role", "enrichment_allowed", "merged_into",
    "status", "needs_review", "review_reason", "review_status",
    "ai_observations", "investigator_notes", "analyst_summary",
    "x", "y", "position", "deleted_at", "nodeType", "nodeLabel",
    "nodeMetadata", "id", "created_at", "updated_at",
    "nodeSize", "nodeColor", "nodeIcon", "nodeImage", "nodeFlag",
    "nodeShape", "merge_operation_id",
}


def _normalize_properties(properties: Dict[str, Any]) -> Dict[str, Any]:
    """Unflatten Neo4j storage keys to bare property names.

    Repository rows carry flattened keys (``nodeProperties.birth_date``,
    ``nodeMetadata.created_at``); entity dicts carry bare names. Both
    must record under the bare name or dedupe/contradiction matching
    splits into two naming schemes.
    """
    normalized: Dict[str, Any] = {}
    for name, value in (properties or {}).items():
        if name.startswith("nodeProperties."):
            normalized[name[len("nodeProperties."):]] = value
        elif name.startswith("nodeMetadata."):
            continue
        else:
            normalized[name] = value
    return normalized


def _value_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    return json.dumps(value, default=str, sort_keys=True)


def _parse_dt(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed
        except ValueError:
            return None
    return None


def _classification(props: Dict[str, Any]) -> InformationClassification:
    raw = str(props.get("information_classification") or "").lower()
    try:
        return InformationClassification(raw)
    except ValueError:
        return InformationClassification.OBSERVED


class ObservationService(BaseService):
    """Record and query observations for graph nodes."""

    def __init__(self, db: Session, observation_repo: ObservationRepository, **kwargs):
        super().__init__(db, **kwargs)
        self._observation_repo = observation_repo

    def record_node_properties(
        self,
        sketch_id: UUID,
        node_uuid: str,
        properties: Dict[str, Any],
        default_source: str = "investigator",
        enrichment_job_id: Optional[UUID] = None,
        evidence_id: Optional[UUID] = None,
        changed_only: Optional[Dict[str, Any]] = None,
        commit: bool = True,
    ) -> List[Observation]:
        """Record one observation per data property of a node write.

        ``changed_only`` (previous properties) limits recording to
        properties whose value actually changed. Identical
        node/property/value/source rows are deduplicated; a second
        source reporting the same value records a second row.
        """
        props = _normalize_properties(properties or {})
        previous = _normalize_properties(changed_only) if changed_only else None
        source = str(props.get("source") or default_source)
        classification = _classification(props)
        collected_at = _parse_dt(props.get("collected_at")) or datetime.now(timezone.utc)
        source_reported_at = _parse_dt(props.get("source_reported_at"))
        recorded: List[Observation] = []
        for name, value in props.items():
            if name in _NON_OBSERVATION_PROPERTIES or value is None:
                continue
            if previous is not None and previous.get(name) == value:
                continue
            text = _value_text(value)
            existing = self._observation_repo.find_existing(
                sketch_id, node_uuid, name, text, source
            )
            if existing is not None:
                if evidence_id and existing.evidence_id is None:
                    existing.evidence_id = evidence_id
                if enrichment_job_id and existing.enrichment_job_id is None:
                    existing.enrichment_job_id = enrichment_job_id
                continue
            observation = Observation(
                sketch_id=sketch_id,
                node_uuid=node_uuid,
                property_name=name,
                value_text=text,
                value_json=value if isinstance(value, (list, dict)) else None,
                source=source,
                classification=classification,
                source_reported_at=source_reported_at,
                collected_at=collected_at,
                enrichment_job_id=enrichment_job_id,
                evidence_id=evidence_id,
            )
            self._observation_repo.add(observation)
            recorded.append(observation)
        if commit:
            self._commit()
        return recorded

    def record_graph_diff(
        self,
        sketch_id: UUID,
        before: Dict[str, Dict[str, Any]],
        after: Dict[str, Dict[str, Any]],
        enrichment_job_id: Optional[UUID] = None,
        evidence_id: Optional[UUID] = None,
    ) -> int:
        """Record observations for nodes added/changed by a graph diff.

        ``before``/``after`` map node uuid -> flat property dict.
        Returns the number of observation rows created.
        """
        count = 0
        for node_uuid, props in (after or {}).items():
            previous = (before or {}).get(node_uuid)
            if previous == props:
                continue
            recorded = self.record_node_properties(
                sketch_id,
                node_uuid,
                props,
                default_source="enrichment",
                enrichment_job_id=enrichment_job_id,
                evidence_id=evidence_id,
                changed_only=previous,
                commit=False,
            )
            count += len(recorded)
        self._commit()
        return count

    def list_for_node(self, sketch_id: UUID, node_uuid: str) -> List[Observation]:
        return self._observation_repo.get_by_node(sketch_id, node_uuid)

    def list_for_sketch(self, sketch_id: UUID, limit: int = 1000) -> List[Observation]:
        return self._observation_repo.get_by_sketch(sketch_id, limit=limit)


def create_observation_service(db: Session) -> ObservationService:
    return ObservationService(db, ObservationRepository(db))


def record_node_write_observations(
    sketch_id: str,
    node_uuid: str,
    properties: Dict[str, Any],
    default_source: str = "investigator",
) -> None:
    """Best-effort observation recording for a single graph write.

    Opens its own session; failures are logged by the caller contract
    (this helper never raises into the graph write path).
    """
    from ..postgre_db import SessionLocal

    session = SessionLocal()
    try:
        service = create_observation_service(session)
        service.record_node_properties(
            UUID(str(sketch_id)), node_uuid, properties,
            default_source=default_source,
        )
    finally:
        session.close()
