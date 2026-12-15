"""
Evidence service for Advanced Collections.

Evidence records (documents, sources, notes) are linked to graph
nodes, relationships, or collections by durable UUID. Unlinking
evidence never deletes the record or the target, and deleting a
collection never deletes linked evidence.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import EvidenceTargetType
from ..models import EvidenceLink, EvidenceRecord
from ..repositories import (
    CollectionRepository,
    EvidenceRepository,
    InvestigationRepository,
    SketchRepository,
)
from .collection_base import SketchScopedService
from .exceptions import ConflictError, NotFoundError, ValidationError

# Link types written by automatic run evidence. A node the run
# created links as created_by_run (so created nodes show their
# evidence instead of "No evidence linked"); a pre-existing node
# whose properties the run changed links as updated_by_run; run
# targets link as retrieval_target.
LINK_CREATED_BY_RUN = "created_by_run"
LINK_UPDATED_BY_RUN = "updated_by_run"
LINK_RETRIEVAL_TARGET = "retrieval_target"

_RECORD_DOC_MARKERS = ("record", "leads", "search", "review", "coverage")


def normalize_source_urls(value: Any) -> List[str]:
    """Normalize a source_urls value into a deduped URL list.

    Accepts a list of URLs, a single URL string, or a
    source-name -> URL mapping (the ``source_urls`` dict shape
    people-search enrichers stamp on Individuals).
    """
    urls: List[str] = []
    if isinstance(value, dict):
        candidates = list(value.values())
    elif isinstance(value, (list, tuple)):
        candidates = list(value)
    elif isinstance(value, str):
        candidates = [value]
    else:
        candidates = []
    for candidate in candidates:
        text = str(candidate or "").strip()
        if text and text not in urls:
            urls.append(text)
    return urls


def normalize_sources_checked(value: Any) -> List[str]:
    """Normalize sources_checked entries into source-name strings."""
    names: List[str] = []
    for entry in value or []:
        if isinstance(entry, dict):
            name = str(entry.get("source") or entry.get("name") or "").strip()
        else:
            name = str(entry or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def normalize_sources_unchecked(value: Any) -> List[Dict[str, Any]]:
    """Normalize sources_unchecked into {source, reason} dicts."""
    normalized: List[Dict[str, Any]] = []
    seen = set()
    for entry in value or []:
        if isinstance(entry, dict):
            source = str(entry.get("source") or entry.get("name") or "").strip()
            reason = entry.get("reason")
            reason = str(reason).strip() if reason else None
        else:
            source = str(entry or "").strip()
            reason = None
        if source and source not in seen:
            seen.add(source)
            normalized.append({"source": source, "reason": reason})
    return normalized


def parse_gate(value: Any) -> Optional[Dict[str, Any]]:
    """Parse a person-verification gate scorecard (dict or JSON str)."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except ValueError:
            return {"verdict": value.strip()}
        return parsed if isinstance(parsed, dict) else {"verdict": parsed}
    return None


def extract_graph_outcome(
    props_by_uuid: Dict[str, Dict[str, Any]],
    created_ids: List[str],
    changed_ids: List[str],
) -> Dict[str, Any]:
    """Extract run-evidence fields from created/changed node props.

    Enrichers stamp provenance on the nodes they write
    (``source_url`` / ``source_urls``, ``source``,
    ``identity_verification``, ``collected_at``, record-Document
    ``doc_type``). The finalize path reads those stamps off the
    post-run graph snapshot so run evidence carries the real
    source URL and gate verdict even when the enricher returned
    no structured payload of its own.

    Args:
        props_by_uuid: Post-run node properties keyed by uuid.
        created_ids: Node uuids the run created.
        changed_ids: Pre-existing node uuids the run changed.

    Returns:
        Outcome fragment with source_urls, sources_checked,
        gate, record_document_uuids, and collected_at keys.
    """
    source_urls: List[str] = []
    sources_checked: List[str] = []
    gate: Optional[Dict[str, Any]] = None
    record_documents: List[str] = []
    collected_at: Optional[str] = None
    for uuid_value in list(created_ids or []) + list(changed_ids or []):
        props = props_by_uuid.get(uuid_value) or {}
        for url in normalize_source_urls(props.get("source_urls")):
            if url not in source_urls:
                source_urls.append(url)
        primary = str(props.get("source_url") or "").strip()
        if primary and primary not in source_urls:
            source_urls.insert(0, primary)
        source_tag = str(props.get("source") or "").strip()
        if source_tag and source_tag not in sources_checked:
            sources_checked.append(source_tag)
        if gate is None:
            gate = parse_gate(props.get("identity_verification"))
        doc_type = str(props.get("doc_type") or "").lower()
        title = str(props.get("title") or "").lower()
        if any(marker in doc_type for marker in _RECORD_DOC_MARKERS) or any(
            marker in title for marker in ("leads", "record:", "search:")
        ):
            if uuid_value not in record_documents:
                record_documents.append(uuid_value)
        stamp = props.get("collected_at")
        if isinstance(stamp, str) and stamp and (
            collected_at is None or stamp > collected_at
        ):
            collected_at = stamp
    outcome: Dict[str, Any] = {}
    if source_urls:
        outcome["source_urls"] = source_urls
        outcome["source_url"] = source_urls[0]
    if sources_checked:
        outcome["sources_checked"] = sources_checked
    if gate is not None:
        outcome["gate"] = gate
    if record_documents:
        outcome["record_document_uuids"] = record_documents
    if collected_at:
        outcome["collected_at"] = collected_at
    return outcome


def combine_run_outcomes(*outcomes: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Merge outcome fragments into one run-evidence outcome.

    Later fragments win for scalar fields they actually set;
    list fields (source_urls, sources_checked/unchecked,
    record_document_uuids) union across fragments so the job
    outcome, the enricher's captured evidence, and graph stamps
    all contribute.
    """
    combined: Dict[str, Any] = {}
    for fragment in outcomes:
        if not isinstance(fragment, dict):
            continue
        for key, value in fragment.items():
            if value is None:
                continue
            if key == "source_urls":
                merged = normalize_source_urls(combined.get(key))
                for url in normalize_source_urls(value):
                    if url not in merged:
                        merged.append(url)
                combined[key] = merged
            elif key == "sources_checked":
                merged_checked = normalize_sources_checked(combined.get(key))
                for name in normalize_sources_checked(value):
                    if name not in merged_checked:
                        merged_checked.append(name)
                combined[key] = merged_checked
            elif key == "sources_unchecked":
                merged_unchecked = normalize_sources_unchecked(
                    combined.get(key)
                )
                known = {entry["source"] for entry in merged_unchecked}
                for entry in normalize_sources_unchecked(value):
                    if entry["source"] not in known:
                        merged_unchecked.append(entry)
                combined[key] = merged_unchecked
            elif key == "record_document_uuids":
                merged_docs = list(combined.get(key) or [])
                for doc_uuid in value or []:
                    if doc_uuid and doc_uuid not in merged_docs:
                        merged_docs.append(doc_uuid)
                combined[key] = merged_docs
            elif value == "" or value == []:
                continue
            else:
                combined[key] = value
    if combined.get("source_urls") and not combined.get("source_url"):
        combined["source_url"] = combined["source_urls"][0]
    return combined


class EvidenceService(SketchScopedService):
    """
    Service for evidence records and their links to graph objects.

    Permissions: read -> any role; create/update -> Owner/Admin/Editor.
    Evidence records are user-created and not sketch-owned, so listing
    is by creator; links are validated against the sketch's graph or
    its collections.
    """

    def __init__(
        self,
        db: Session,
        evidence_repo: EvidenceRepository,
        collection_repo: CollectionRepository,
        sketch_repo: SketchRepository,
        investigation_repo: InvestigationRepository,
        graph_service_factory=None,
        **kwargs,
    ):
        super().__init__(
            db,
            sketch_repo,
            investigation_repo,
            graph_service_factory=graph_service_factory,
            **kwargs,
        )
        self._evidence_repo = evidence_repo
        self._collection_repo = collection_repo

    # --- Records ---

    def create_record(
        self,
        sketch_id: UUID,
        user_id: UUID,
        title: str,
        source_type: Optional[str] = None,
        source_url: Optional[str] = None,
        description: Optional[str] = None,
        source_urls: Optional[List[str]] = None,
        payload_ref: Optional[str] = None,
    ) -> EvidenceRecord:
        self._get_sketch_with_permission(sketch_id, user_id, ["create"])
        if not title or not title.strip():
            raise ValidationError("Evidence title is required")
        urls = normalize_source_urls(source_urls)
        record = EvidenceRecord(
            sketch_id=sketch_id,
            title=title.strip(),
            source_type=source_type,
            source_url=source_url or (urls[0] if urls else None),
            source_urls=urls or None,
            payload_ref=payload_ref,
            description=description,
            created_by=user_id,
        )
        from .evidence_archive import stamp_evidence_hash

        stamp_evidence_hash(record)
        self._evidence_repo.add(record)
        self._commit()
        self._refresh(record)
        return record

    def create_run_evidence(
        self,
        sketch_id: UUID,
        job_id: UUID,
        enricher_name: str,
        target_labels: List[str],
        target_node_uuids: List[str],
        created_node_uuids: Optional[List[str]] = None,
        changed_node_uuids: Optional[List[str]] = None,
        records_returned: Optional[int] = None,
        status: str = "succeeded",
        outcome: Optional[Dict[str, Any]] = None,
        created_by: Optional[UUID] = None,
        payload_ref: Optional[str] = None,
    ) -> EvidenceRecord:
        """Create (or update) the automatic evidence for one run.

        Every enrichment run leaves exactly one evidence record
        keyed by its job id — succeeded, incomplete, failed, and
        cancelled runs alike, including no-match runs that changed
        nothing in the graph. A retry finalize for the same job
        updates the existing record and reconciles its links
        instead of duplicating it.

        Links: targets as ``retrieval_target``, nodes the run
        created as ``created_by_run``, pre-existing nodes it
        changed as ``updated_by_run`` — so created and updated
        nodes show their evidence in Details > Evidence.

        Args:
            sketch_id: Sketch the run executed on.
            job_id: Enrichment job id (idempotency key).
            enricher_name: Registry name of the enricher.
            target_labels: Human-readable target labels.
            target_node_uuids: Graph uuids the run targeted.
            created_node_uuids: Graph delta created node uuids.
            changed_node_uuids: Graph delta changed node uuids.
            records_returned: Records the enricher returned.
            status: Terminal job status (succeeded / incomplete /
                failed / cancelled).
            outcome: Merged run outcome (source URLs, sources
                checked/unchecked, gate scorecard, reason/error,
                collected_at, record documents, scan id).
            created_by: User who launched the run, when known.
            payload_ref: Raw-payload reference (scan id or record
                Document uuid); derived from the outcome when
                omitted.

        Returns:
            The run's evidence record.
        """
        merged = combine_run_outcomes(outcome or {})
        targets = [str(u) for u in (target_node_uuids or []) if u]
        created = [str(u) for u in (created_node_uuids or []) if u]
        changed = [str(u) for u in (changed_node_uuids or []) if u]
        source_urls = normalize_source_urls(merged.get("source_urls"))
        primary_url = (
            str(merged.get("source_url") or "").strip()
            or (source_urls[0] if source_urls else None)
        )
        if primary_url and primary_url not in source_urls:
            source_urls.insert(0, primary_url)
        gate = parse_gate(
            merged.get("gate")
            or merged.get("scorecard")
            or merged.get("identity_verification")
        )
        record_documents = [
            str(u) for u in (merged.get("record_document_uuids") or []) if u
        ]
        resolved_payload_ref = (
            payload_ref
            or merged.get("payload_ref")
            or (record_documents[0] if record_documents else None)
            or (
                f"scan:{merged['scan_id']}"
                if merged.get("scan_id")
                else f"job:{job_id}"
            )
        )
        stored_outcome: Dict[str, Any] = {
            "status": status,
            "enricher": enricher_name,
            "records_returned": records_returned,
            "target_count": len(targets),
            "created_count": len(created),
            "changed_count": len(changed),
            "sources_checked": normalize_sources_checked(
                merged.get("sources_checked")
            ),
            "sources_unchecked": normalize_sources_unchecked(
                merged.get("sources_unchecked")
            ),
            "suggested_prerequisites": list(
                merged.get("suggested_prerequisites") or []
            ),
            "record_document_uuids": record_documents,
            "payload_ref": resolved_payload_ref,
        }
        if merged.get("reason"):
            stored_outcome["reason"] = str(merged["reason"])
        if merged.get("error"):
            stored_outcome["error"] = str(merged["error"])[:4000]
        if gate is not None:
            stored_outcome["gate"] = gate
        if merged.get("scan_id"):
            stored_outcome["scan_id"] = str(merged["scan_id"])
        if isinstance(merged.get("input_gate"), dict):
            stored_outcome["input_gate"] = merged["input_gate"]
        if isinstance(merged.get("payload"), dict):
            stored_outcome["payload"] = self._bounded_payload(merged["payload"])
        collected_at = self._parse_collected_at(merged.get("collected_at"))

        targets_label = ", ".join([t for t in target_labels if t]) or "graph"
        kind = "attempt" if status in ("failed", "cancelled") else "retrieval"
        title = f"{enricher_name} {kind} — {targets_label}"
        description = self._run_description(
            job_id, enricher_name, status, stored_outcome, primary_url
        )

        record = self._evidence_repo.get_by_enrichment_job_id(job_id)
        if record is None:
            record = EvidenceRecord(
                sketch_id=sketch_id,
                title=title,
                source_type="enrichment",
                source_url=primary_url,
                source_urls=source_urls or None,
                payload_ref=resolved_payload_ref,
                outcome=stored_outcome,
                description=description,
                collected_at=collected_at,
                created_by=created_by,
                enrichment_job_id=job_id,
            )
            self._evidence_repo.add(record)
            self._flush()
        else:
            record.title = title
            record.source_type = "enrichment"
            record.source_url = primary_url
            record.source_urls = source_urls or None
            record.payload_ref = resolved_payload_ref
            record.outcome = stored_outcome
            record.description = description
            if record.collected_at is None:
                record.collected_at = collected_at
            if record.created_by is None and created_by is not None:
                record.created_by = created_by

        from .evidence_archive import stamp_evidence_hash

        stamp_evidence_hash(record)

        # Desired links with precedence created > target > changed
        # (a target the run also updated stays retrieval_target;
        # created nodes are disjoint from both by delta definition).
        desired: Dict[str, str] = {}
        for node_uuid in changed:
            desired[node_uuid] = LINK_UPDATED_BY_RUN
        for node_uuid in targets:
            desired[node_uuid] = LINK_RETRIEVAL_TARGET
        for node_uuid in created:
            desired[node_uuid] = LINK_CREATED_BY_RUN
        existing_links = {
            link.target_uuid: link
            for link in self._evidence_repo.get_links(record.id)
            if link.target_type == EvidenceTargetType.NODE
        }
        for node_uuid, link_type in desired.items():
            existing = existing_links.get(node_uuid)
            if existing is None:
                self._evidence_repo.add_link(
                    EvidenceLink(
                        evidence_id=record.id,
                        target_type=EvidenceTargetType.NODE,
                        target_uuid=node_uuid,
                        link_type=link_type,
                    )
                )
            elif existing.link_type != link_type:
                existing.link_type = link_type
        # A retry finalize is authoritative for the run's own
        # links: drop run-typed links the new delta no longer
        # claims. Investigator-added manual links are untouched.
        run_link_types = {
            LINK_CREATED_BY_RUN,
            LINK_UPDATED_BY_RUN,
            LINK_RETRIEVAL_TARGET,
        }
        for node_uuid, link in existing_links.items():
            if node_uuid not in desired and link.link_type in run_link_types:
                self._evidence_repo.remove_link(
                    record.id, EvidenceTargetType.NODE, node_uuid
                )
        self._commit()
        self._refresh(record)
        return record

    def create_retrieval_record(
        self,
        sketch_id: UUID,
        job_id: UUID,
        enricher_name: str,
        target_labels: List[str],
        target_node_uuids: List[str],
        records_returned: Optional[int] = None,
        created_by: Optional[UUID] = None,
    ) -> EvidenceRecord:
        """Back-compat wrapper: run evidence for a succeeded retrieval.

        System-created (no investigator permission check): the job's
        launch already passed authorization. New finalize paths
        call :meth:`create_run_evidence` with the graph delta and
        outcome; this wrapper keeps older callers working.
        """
        return self.create_run_evidence(
            sketch_id,
            job_id,
            enricher_name,
            target_labels,
            target_node_uuids,
            records_returned=records_returned,
            status="succeeded",
            created_by=created_by,
        )

    @staticmethod
    def _bounded_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
        """Bound an enricher-supplied payload summary for storage.

        The full raw payload lives with the scan record; evidence
        keeps a JSON-safe summary capped at ~8k characters so a
        verbose enricher cannot bloat every evidence row.
        """
        try:
            encoded = json.dumps(payload, default=str)
        except (TypeError, ValueError):
            return {"unserializable": True}
        if len(encoded) <= 8000:
            return json.loads(encoded)
        return {"truncated": True, "preview": encoded[:8000]}

    @staticmethod
    def _parse_collected_at(value: Any) -> datetime:
        """Parse an outcome collected_at into an aware datetime."""
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        if isinstance(value, str) and value.strip():
            try:
                parsed = datetime.fromisoformat(
                    value.strip().replace("Z", "+00:00")
                )
            except ValueError:
                parsed = None
            if parsed is not None:
                return (
                    parsed
                    if parsed.tzinfo
                    else parsed.replace(tzinfo=timezone.utc)
                )
        return datetime.now(timezone.utc)

    @staticmethod
    def _run_description(
        job_id: UUID,
        enricher_name: str,
        status: str,
        outcome: Dict[str, Any],
        source_url: Optional[str],
    ) -> str:
        """Human-readable run-evidence summary for the Details panel."""
        parts = [
            f"Automatic evidence for enrichment job {job_id} "
            f"({enricher_name}); status: {status}.",
            (
                f"Records returned: {outcome.get('records_returned')}; "
                f"nodes created: {outcome.get('created_count')}; "
                f"nodes updated: {outcome.get('changed_count')}."
            ),
        ]
        if outcome.get("reason"):
            parts.append(f"Reason: {outcome['reason']}")
        if outcome.get("error"):
            parts.append(f"Error: {outcome['error']}")
        checked = outcome.get("sources_checked") or []
        unchecked = outcome.get("sources_unchecked") or []
        if checked:
            parts.append(f"Sources checked: {', '.join(checked)}.")
        if unchecked:
            labels = [
                entry["source"]
                + (f" ({entry['reason']})" if entry.get("reason") else "")
                for entry in unchecked
            ]
            parts.append(f"Sources unchecked: {'; '.join(labels)}.")
        gate = outcome.get("gate") or {}
        verdict = gate.get("verdict") or gate.get("status")
        if verdict:
            parts.append(f"Person-verification gate: {verdict}.")
        if source_url:
            parts.append(f"Primary source: {source_url}")
        return " ".join(parts)

    def get_record(
        self, sketch_id: UUID, user_id: UUID, evidence_id: UUID
    ) -> EvidenceRecord:
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        record = self._evidence_repo.get_by_id_and_sketch(evidence_id, sketch_id)
        if record is None:
            raise NotFoundError("Evidence record not found")
        return record

    def list_records(
        self, sketch_id: UUID, user_id: UUID
    ) -> List[EvidenceRecord]:
        """Evidence records visible within the authorized sketch."""
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        return self._evidence_repo.get_by_sketch(sketch_id)

    def list_by_target(
        self,
        sketch_id: UUID,
        user_id: UUID,
        target_type: EvidenceTargetType,
        target_uuid: str,
    ) -> List[EvidenceRecord]:
        """Evidence records linked to one graph object or collection."""
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        self._validate_target(sketch_id, target_type, target_uuid)
        return self._evidence_repo.get_by_target(sketch_id, target_uuid, target_type)

    def update_record(
        self,
        sketch_id: UUID,
        user_id: UUID,
        evidence_id: UUID,
        updates: Dict[str, Any],
    ) -> EvidenceRecord:
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        record = self._evidence_repo.get_by_id_and_sketch(evidence_id, sketch_id)
        if record is None:
            raise NotFoundError("Evidence record not found")
        allowed = {
            "title",
            "source_type",
            "source_url",
            "source_urls",
            "payload_ref",
            "description",
        }
        for key, value in updates.items():
            if key not in allowed:
                continue
            if key == "title":
                if value is not None and not str(value).strip():
                    raise ValidationError("Evidence title cannot be empty")
                value = str(value).strip() if value is not None else value
            setattr(record, key, value)
        self._commit()
        self._refresh(record)
        return record

    # --- Links ---

    def link_evidence(
        self,
        sketch_id: UUID,
        user_id: UUID,
        evidence_id: UUID,
        target_type: EvidenceTargetType,
        target_uuid: str,
        link_type: Optional[str] = None,
    ) -> EvidenceLink:
        self._get_sketch_with_permission(sketch_id, user_id, ["create"])
        record = self._evidence_repo.get_by_id_and_sketch(evidence_id, sketch_id)
        if record is None:
            raise NotFoundError("Evidence record not found")
        self._validate_target(sketch_id, target_type, target_uuid)
        existing = self._evidence_repo.get_link(
            evidence_id, target_type, target_uuid
        )
        if existing is not None:
            raise ConflictError("Evidence is already linked to this target")
        link = EvidenceLink(
            evidence_id=evidence_id,
            target_type=target_type,
            target_uuid=target_uuid,
            link_type=link_type,
        )
        self._evidence_repo.add_link(link)
        self._commit()
        self._refresh(link)
        return link

    def unlink_evidence(
        self,
        sketch_id: UUID,
        user_id: UUID,
        evidence_id: UUID,
        target_type: EvidenceTargetType,
        target_uuid: str,
    ) -> None:
        """Remove a link. The record and the target are never deleted."""
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        record = self._evidence_repo.get_by_id_and_sketch(evidence_id, sketch_id)
        if record is None:
            raise NotFoundError("Evidence record not found")
        removed = self._evidence_repo.remove_link(
            evidence_id, target_type, target_uuid
        )
        if not removed:
            raise NotFoundError("Evidence link not found")
        self._commit()

    def list_links(
        self, sketch_id: UUID, user_id: UUID, evidence_id: UUID
    ) -> List[EvidenceLink]:
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        record = self._evidence_repo.get_by_id_and_sketch(evidence_id, sketch_id)
        if record is None:
            raise NotFoundError("Evidence record not found")
        return self._evidence_repo.get_links(evidence_id)

    def _validate_target(
        self,
        sketch_id: UUID,
        target_type: EvidenceTargetType,
        target_uuid: str,
    ) -> None:
        """Reject link targets that do not exist in this sketch."""
        if target_type == EvidenceTargetType.COLLECTION:
            try:
                collection_id = UUID(target_uuid)
            except ValueError:
                raise ValidationError(
                    f"Collection {target_uuid} not found in this sketch"
                )
            collection = self._collection_repo.get_by_id_and_sketch(
                collection_id, sketch_id
            )
            if collection is None:
                raise ValidationError(
                    f"Collection {target_uuid} not found in this sketch"
                )
            return
        node_uuids, edge_uuids, _ = self._graph_uuid_sets(sketch_id)
        if target_type == EvidenceTargetType.NODE:
            if target_uuid not in node_uuids:
                raise ValidationError(
                    f"Node {target_uuid} not found in sketch graph"
                )
        elif target_type == EvidenceTargetType.RELATIONSHIP:
            if target_uuid not in edge_uuids:
                raise ValidationError(
                    f"Relationship {target_uuid} not found in sketch graph"
                )
        else:
            raise ValidationError(f"Unknown target type: {target_type}")


def create_evidence_service(db: Session) -> EvidenceService:
    return EvidenceService(
        db=db,
        evidence_repo=EvidenceRepository(db),
        collection_repo=CollectionRepository(db),
        sketch_repo=SketchRepository(db),
        investigation_repo=InvestigationRepository(db),
    )
