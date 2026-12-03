"""Wrong-person exclusions: block a matched candidate permanently.

When an investigator determines a graphed candidate is the wrong
person (Farrah E Johnson matched for Farrah L Johnson,
2026-12-02), an exclusion records a fingerprint of that wrong
person. The person-verification gate checks exclusions first, so
the same wrong person can never fan out again. Creating an
exclusion also remediates the graph: the candidate node and the
nodes whose only provenance is that candidate's fan-out are
soft-deleted (snapshot retained on the exclusion row; a revoke
restores them). Nodes corroborated by other sources stay.

Fan-out computation is a pure function over node/edge provenance
so it is unit-testable without Neo4j.
"""
from __future__ import annotations

import json
import re
import uuid as uuid_mod
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import ActivityKind, ActivityStatus
from ..graph import create_graph_service
from ..graph.types import node_props_dict
from ..models import CandidateExclusion
from .activity_service import record_activity
from .base import BaseService
from .exceptions import NotFoundError, ValidationError

_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v", "md", "phd", "esq", "dds"}


def _now_iso() -> str:
    """Current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _name_tokens(name: Any) -> List[str]:
    """Normalize a person name to lowercase tokens (gate-compatible)."""
    text = str(name or "").strip().lower()
    if not text:
        return []
    if "," in text:
        parts = [p.strip() for p in text.split(",", 1)]
        if len(parts) == 2 and parts[1]:
            text = f"{parts[1]} {parts[0]}"
    text = re.sub(r"[^a-z\s'-]", " ", text)
    text = text.replace("-", " ").replace("'", "")
    return [t for t in text.split() if t and t not in _NAME_SUFFIXES]


def _norm_place(value: Any) -> str:
    """Normalize a city/state string for fingerprint comparison."""
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _node_sources(props: Dict[str, Any]) -> List[str]:
    """Provenance sources of a node from its properties."""
    out: List[str] = []
    raw = props.get("sources")
    if isinstance(raw, (list, tuple)):
        out.extend(str(s) for s in raw if s)
    single = props.get("source")
    if single and str(single) not in out:
        out.append(str(single))
    return out


def fingerprint_from_props(props: Dict[str, Any], label: str = "") -> Dict[str, Any]:
    """Build a wrong-person fingerprint from a candidate node's props.

    Mirrors person_verification.exclusion_fingerprint semantics:
    first/last name, middle tokens, birth year/month, city/state.
    """
    name = str(props.get("full_name") or label or "").strip()
    tokens = _name_tokens(name)
    middles: List[str] = []
    middle_raw = props.get("middle_name") or props.get("middle_names")
    if isinstance(middle_raw, (list, tuple)):
        middles = [t for v in middle_raw for t in _name_tokens(v)]
    elif middle_raw:
        middles = _name_tokens(middle_raw)
    if not middles and len(tokens) >= 3:
        middles = tokens[1:-1]
    birth_year: Optional[int] = None
    birth_month: Optional[int] = None
    birth_raw = props.get("birth_date") or props.get("birth_year")
    if birth_raw:
        m = re.search(r"(1[89]\d{2}|20\d{2})", str(birth_raw))
        if m:
            birth_year = int(m.group(1))
        mm = re.search(r"\d{4}[-/](0?[1-9]|1[0-2])\b", str(birth_raw))
        if mm:
            birth_month = int(mm.group(1))
    if birth_year is None and props.get("age") is not None:
        try:
            birth_year = datetime.now(timezone.utc).year - int(props["age"])
        except (TypeError, ValueError):
            birth_year = None
    # Prefer the candidate's current_address city/state over bare
    # city/state props: a contaminated node can carry seed-copied
    # city/state props while its current_address is the wrong
    # person's actual location.
    city = None
    state = None
    current = props.get("current_address")
    if isinstance(current, dict):
        city = current.get("city")
        state = current.get("state")
    elif isinstance(current, str) and current.strip():
        parts = [p.strip() for p in current.split(",") if p.strip()]
        for i, part in enumerate(parts):
            m = re.match(r"^([A-Za-z]{2})\b", part)
            if m and len(part) <= 14:
                state = m.group(1)
                if i > 0:
                    city = parts[i - 1]
                break
    city = city or props.get("city")
    state = state or props.get("state")
    if not (city or state):
        residence = str(props.get("place_of_residence") or "")
        parts = [p.strip() for p in residence.split(",") if p.strip()]
        if len(parts) >= 2:
            city = city or parts[0]
            state = state or parts[-1]
    return {
        "name": name,
        "first": tokens[0] if tokens else "",
        "last": tokens[-1] if len(tokens) > 1 else "",
        "middles": middles,
        "birth_year": birth_year,
        "birth_month": birth_month,
        "city": _norm_place(city),
        "state": _norm_place(state),
    }


def normalize_fingerprint(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize an investigator-supplied fingerprint dict."""
    if not isinstance(raw, dict):
        raise ValidationError("fingerprint must be an object")
    name = str(raw.get("name") or "").strip()
    tokens = _name_tokens(name)
    first = str(raw.get("first") or (tokens[0] if tokens else "")).lower()
    last = str(
        raw.get("last") or (tokens[-1] if len(tokens) > 1 else "")
    ).lower()
    if not first or not last:
        raise ValidationError(
            "fingerprint requires a name with first and last parts"
        )
    middles_raw = raw.get("middles") or raw.get("middle_names") or []
    if isinstance(middles_raw, str):
        middles = _name_tokens(middles_raw)
    else:
        middles = [t for v in middles_raw for t in _name_tokens(v)]
    if not middles and len(tokens) >= 3:
        middles = tokens[1:-1]
    birth_year = raw.get("birth_year")
    try:
        birth_year = int(birth_year) if birth_year is not None else None
    except (TypeError, ValueError):
        raise ValidationError("fingerprint birth_year must be an integer")
    birth_month = raw.get("birth_month")
    try:
        birth_month = int(birth_month) if birth_month is not None else None
    except (TypeError, ValueError):
        raise ValidationError("fingerprint birth_month must be an integer")
    return {
        "name": name or f"{first} {last}".title(),
        "first": first,
        "last": last,
        "middles": middles,
        "birth_year": birth_year,
        "birth_month": birth_month,
        "city": _norm_place(raw.get("city")),
        "state": _norm_place(raw.get("state")),
    }


def compute_fanout(
    nodes: Sequence[Dict[str, Any]],
    edges: Sequence[Dict[str, Any]],
    candidate_uuid: str,
    wrong_sources: Iterable[str],
    retained_uuids: Iterable[str] = (),
) -> Dict[str, Any]:
    """Compute the soft-delete set for a wrong-person exclusion.

    A node is retained when it has provenance outside the wrong
    sources (investigator seed, another source's corroboration,
    or an explicit retained uuid) or when it is reachable from a
    retained node through edges whose provenance is also outside
    the wrong sources. Everything else whose provenance is
    exclusively the wrong sources — plus the candidate itself —
    is fan-out. Nodes with no recorded provenance are retained
    (unknown origin is never deleted on suspicion).

    Args:
        nodes: Node dicts with uuid + sources (list).
        edges: Edge dicts with source_uuid, target_uuid, source.
        candidate_uuid: The wrong-person node's uuid.
        wrong_sources: Sources that produced the wrong match.
        retained_uuids: Uuids that must stay regardless.

    Returns:
        Dict with fanout_uuids, retained_uuids (computed), and
        wrong_edge_uuids (edges incident to the fan-out).
    """
    wrong = {str(s) for s in wrong_sources if s}
    retained_seed: Set[str] = {str(u) for u in retained_uuids if u}
    by_uuid: Dict[str, Dict[str, Any]] = {}
    for node in nodes:
        node_uuid = str(node.get("uuid") or "")
        if node_uuid:
            by_uuid[node_uuid] = node
    for node_uuid, node in by_uuid.items():
        sources = {str(s) for s in node.get("sources") or [] if s}
        if not sources:
            retained_seed.add(node_uuid)
        elif sources - wrong:
            retained_seed.add(node_uuid)
    retained_seed.discard(candidate_uuid)

    adjacency: Dict[str, List[str]] = {}
    for edge in edges:
        edge_source = str(edge.get("source") or "")
        if edge_source and edge_source in wrong:
            continue
        src = str(edge.get("source_uuid") or "")
        dst = str(edge.get("target_uuid") or "")
        if src and dst:
            adjacency.setdefault(src, []).append(dst)
            adjacency.setdefault(dst, []).append(src)
    reachable: Set[str] = set(retained_seed)
    stack = list(retained_seed)
    while stack:
        current = stack.pop()
        for neighbor in adjacency.get(current, []):
            if neighbor == candidate_uuid:
                continue
            if neighbor not in reachable:
                reachable.add(neighbor)
                stack.append(neighbor)

    fanout: Set[str] = set()
    for node_uuid, node in by_uuid.items():
        if node_uuid == candidate_uuid:
            fanout.add(node_uuid)
            continue
        if node_uuid in reachable:
            continue
        sources = {str(s) for s in node.get("sources") or [] if s}
        if sources and sources <= wrong:
            fanout.add(node_uuid)
    wrong_edges = [
        str(edge.get("uuid"))
        for edge in edges
        if edge.get("uuid")
        and (
            str(edge.get("source_uuid") or "") in fanout
            or str(edge.get("target_uuid") or "") in fanout
        )
    ]
    return {
        "fanout_uuids": sorted(fanout),
        "retained_uuids": sorted(reachable),
        "wrong_edge_uuids": wrong_edges,
    }


def _serialize_exclusion(record: CandidateExclusion) -> Dict[str, Any]:
    """JSON-safe view of an exclusion record."""
    snapshot = record.snapshot or {}
    return {
        "id": str(record.id),
        "sketch_id": str(record.sketch_id),
        "fingerprint": record.fingerprint or {},
        "reason": record.reason,
        "status": record.status,
        "node_uuid": record.node_uuid,
        "excluded_by": str(record.excluded_by) if record.excluded_by else None,
        "deleted_node_count": len(snapshot.get("nodes") or []),
        "deleted_edge_count": len(snapshot.get("edges") or []),
        "created_at": (
            record.created_at.isoformat() if record.created_at else None
        ),
        "updated_at": (
            record.updated_at.isoformat() if record.updated_at else None
        ),
    }


def active_exclusion_fingerprints(sketch_id: Any) -> List[Dict[str, Any]]:
    """Active exclusion fingerprints for a sketch (gate input).

    Opens its own session; returns [] on any failure so callers
    can treat exclusions as a fail-soft guard.
    """
    try:
        from ..postgre_db import SessionLocal

        session = SessionLocal()
        try:
            rows = (
                session.query(CandidateExclusion)
                .filter(
                    CandidateExclusion.sketch_id == UUID(str(sketch_id)),
                    CandidateExclusion.status == "active",
                )
                .all()
            )
            out: List[Dict[str, Any]] = []
            for row in rows:
                fingerprint = dict(row.fingerprint or {})
                fingerprint["reason"] = row.reason or ""
                fingerprint["exclusion_id"] = str(row.id)
                out.append(fingerprint)
            return out
        finally:
            session.close()
    except Exception:
        return []


class ExclusionService(BaseService):
    """Create, list, and revoke wrong-person exclusions."""

    def __init__(self, db: Session, investigation_repo: Any = None, **kwargs: Any):
        super().__init__(db, **kwargs)
        self._session = db
        self._investigation_repo = investigation_repo

    def _require_sketch_permission(
        self, sketch_id: UUID, user_id: Optional[UUID], actions: List[str]
    ) -> None:
        """Enforce investigation permission for the sketch."""
        from ..repositories import SketchRepository

        sketch = SketchRepository(self._session).get_by_id(sketch_id)
        if sketch is None:
            raise NotFoundError("Sketch not found")
        if user_id is not None:
            self._check_permission(user_id, sketch.investigation_id, actions)

    def list_exclusions(
        self, sketch_id: UUID, user_id: Optional[UUID] = None
    ) -> List[Dict[str, Any]]:
        """All exclusions for a sketch, newest first."""
        self._require_sketch_permission(sketch_id, user_id, ["read"])
        rows = (
            self._session.query(CandidateExclusion)
            .filter(CandidateExclusion.sketch_id == sketch_id)
            .order_by(CandidateExclusion.created_at.desc())
            .all()
        )
        return [_serialize_exclusion(row) for row in rows]

    def create_exclusion(
        self,
        sketch_id: UUID,
        user_id: Optional[UUID],
        *,
        node_id: Optional[str] = None,
        fingerprint: Optional[Dict[str, Any]] = None,
        reason: str = "",
    ) -> Dict[str, Any]:
        """Exclude a wrong-person candidate and remediate the graph.

        Args:
            sketch_id: Sketch the exclusion applies to.
            user_id: Investigator creating the exclusion.
            node_id: Element id (or uuid) of the graphed wrong
                candidate. When given, its fan-out is soft-deleted.
            fingerprint: Explicit fingerprint when no node is
                graphed (or to override the derived one).
            reason: Investigator's reason, recorded verbatim.

        Returns:
            Serialized exclusion plus remediation counts.

        Raises:
            ValidationError: Neither node nor fingerprint given,
                or the node is not an individual in the sketch.
            NotFoundError: Node not found.
        """
        if not node_id and not fingerprint:
            raise ValidationError(
                "exclusion requires node_id or fingerprint"
            )
        self._require_sketch_permission(sketch_id, user_id, ["write"])
        graph_service = create_graph_service(
            sketch_id=str(sketch_id), enable_batching=False
        )
        graph = graph_service.get_sketch_graph()
        node_dicts: List[Dict[str, Any]] = []
        edge_dicts: List[Dict[str, Any]] = []
        by_element: Dict[str, Dict[str, Any]] = {}
        by_uuid: Dict[str, Dict[str, Any]] = {}
        for node in graph.nodes:
            props = node_props_dict(node)
            entry = {
                "uuid": str(getattr(node, "uuid", "") or props.get("uuid") or ""),
                "element_id": str(node.id),
                "type": str(getattr(node, "nodeType", "") or ""),
                "label": str(getattr(node, "nodeLabel", "") or ""),
                "props": props,
                "sources": _node_sources(props),
            }
            node_dicts.append(entry)
            by_element[entry["element_id"]] = entry
            if entry["uuid"]:
                by_uuid[entry["uuid"]] = entry
        for edge in graph.edges:
            edge_props = dict(getattr(edge, "properties", None) or {})
            source_entry = by_element.get(str(edge.source))
            target_entry = by_element.get(str(edge.target))
            edge_dicts.append({
                "uuid": str(getattr(edge, "uuid", "") or ""),
                "element_id": str(edge.id),
                "source_uuid": source_entry["uuid"] if source_entry else "",
                "target_uuid": target_entry["uuid"] if target_entry else "",
                "label": str(getattr(edge, "label", "") or ""),
                "source": str(edge_props.get("source") or ""),
                "properties": edge_props,
            })

        candidate: Optional[Dict[str, Any]] = None
        if node_id:
            candidate = by_element.get(str(node_id)) or by_uuid.get(str(node_id))
            if candidate is None:
                raise NotFoundError(
                    f"node {node_id} not found in sketch {sketch_id}"
                )
            if candidate["type"].lower() not in ("individual",):
                raise ValidationError(
                    "exclusions apply to individual (person) nodes"
                )
        if fingerprint:
            fingerprint_v = normalize_fingerprint(fingerprint)
        elif candidate is not None:
            fingerprint_v = fingerprint_from_props(
                candidate["props"], candidate["label"]
            )
        else:  # pragma: no cover - guarded above
            raise ValidationError("exclusion requires node_id or fingerprint")
        if reason:
            fingerprint_v["reason"] = reason

        deleted_nodes: List[Dict[str, Any]] = []
        deleted_edges: List[Dict[str, Any]] = []
        wrong_sources: List[str] = []
        if candidate is not None:
            wrong_sources = [
                s for s in candidate["sources"] if s != "investigator_seed"
            ]
            retained = [
                entry["uuid"]
                for entry in node_dicts
                if entry["uuid"]
                and str(entry["props"].get("investigation_role") or "")
                == "primary_subject"
                and entry["uuid"] != candidate["uuid"]
            ]
            fanout = compute_fanout(
                node_dicts,
                edge_dicts,
                candidate["uuid"],
                wrong_sources,
                retained_uuids=retained,
            )
            fanout_uuids = set(fanout["fanout_uuids"])
            deleted_nodes = [
                {
                    "uuid": entry["uuid"],
                    "element_id": entry["element_id"],
                    "type": entry["type"],
                    "label": entry["label"],
                    "props": entry["props"],
                }
                for entry in node_dicts
                if entry["uuid"] in fanout_uuids
            ]
            deleted_edges = [
                {
                    "uuid": edge["uuid"],
                    "element_id": edge["element_id"],
                    "source_uuid": edge["source_uuid"],
                    "target_uuid": edge["target_uuid"],
                    "label": edge["label"],
                    "properties": edge["properties"],
                }
                for edge in edge_dicts
                if edge["source_uuid"] in fanout_uuids
                or edge["target_uuid"] in fanout_uuids
            ]
            element_ids = [n["element_id"] for n in deleted_nodes]
            if element_ids:
                graph_service.delete_nodes(element_ids)

        record = CandidateExclusion(
            id=uuid_mod.uuid4(),
            sketch_id=sketch_id,
            fingerprint=fingerprint_v,
            reason=reason or None,
            status="active",
            node_uuid=candidate["uuid"] if candidate else None,
            snapshot={
                "nodes": deleted_nodes,
                "edges": deleted_edges,
                "wrong_sources": wrong_sources,
                "excluded_at": _now_iso(),
            },
            excluded_by=user_id,
        )
        self._session.add(record)
        self._session.commit()
        self._session.refresh(record)

        self._write_summary_document(
            graph_service, node_dicts, candidate, record, wrong_sources
        )
        record_activity(
            sketch_id,
            ActivityKind.INFO,
            "investigator",
            f"Wrong-person exclusion: {fingerprint_v.get('name') or 'candidate'}",
            detail=(
                f"{reason or 'Excluded by investigator.'} "
                f"Soft-deleted {len(deleted_nodes)} node(s) and "
                f"{len(deleted_edges)} edge(s) from sources "
                f"{wrong_sources or ['(none)']}."
            ),
            meta={
                "exclusion_id": str(record.id),
                "deleted_nodes": len(deleted_nodes),
                "deleted_edges": len(deleted_edges),
            },
            status=ActivityStatus.DONE,
        )
        result = _serialize_exclusion(record)
        result["deleted_nodes"] = [
            {"uuid": n["uuid"], "label": n["label"], "type": n["type"]}
            for n in deleted_nodes
        ]
        result["wrong_sources"] = wrong_sources
        from .undo_service import record_undo_action_safe

        record_undo_action_safe(
            self._session, sketch_id, user_id, "exclusion_create",
            f"Exclude wrong person '{fingerprint_v.get('name') or 'candidate'}'",
            {"exclusion_id": str(record.id)},
        )
        return result

    def revoke_exclusion(
        self,
        sketch_id: UUID,
        exclusion_id: UUID,
        user_id: Optional[UUID],
    ) -> Dict[str, Any]:
        """Revoke an exclusion and restore its soft-deleted snapshot.

        Raises:
            NotFoundError: Exclusion not found in the sketch.
            ValidationError: Exclusion already revoked.
        """
        self._require_sketch_permission(sketch_id, user_id, ["write"])
        record = (
            self._session.query(CandidateExclusion)
            .filter(
                CandidateExclusion.id == exclusion_id,
                CandidateExclusion.sketch_id == sketch_id,
            )
            .first()
        )
        if record is None:
            raise NotFoundError(f"exclusion {exclusion_id} not found")
        if record.status != "active":
            raise ValidationError("exclusion is not active")
        snapshot = record.snapshot or {}
        node_ids = [
            str(n["element_id"])
            for n in snapshot.get("nodes") or []
            if n.get("element_id")
        ]
        edge_ids = [
            str(e["element_id"])
            for e in snapshot.get("edges") or []
            if e.get("element_id")
        ]
        graph_service = create_graph_service(
            sketch_id=str(sketch_id), enable_batching=False
        )
        restored_nodes = graph_service.restore_nodes(node_ids)
        restored_edges = graph_service.restore_relationships(edge_ids)
        record.status = "revoked"
        self._session.commit()
        self._session.refresh(record)
        record_activity(
            sketch_id,
            ActivityKind.INFO,
            "investigator",
            "Wrong-person exclusion revoked",
            detail=(
                f"Restored {restored_nodes} node(s) and "
                f"{restored_edges} edge(s)."
            ),
            meta={"exclusion_id": str(record.id)},
            status=ActivityStatus.DONE,
        )
        result = _serialize_exclusion(record)
        result["restored_nodes"] = restored_nodes
        result["restored_edges"] = restored_edges
        return result

    def reapply_exclusion(
        self,
        sketch_id: UUID,
        exclusion_id: UUID,
        user_id: Optional[UUID],
    ) -> Dict[str, Any]:
        """Re-apply a revoked exclusion (redo of an exclusion undo).

        Soft-deletes the snapshot's nodes/edges again and marks the
        exclusion active. The fingerprint gate resumes rejecting the
        candidate immediately.

        Raises:
            NotFoundError: Exclusion not found in the sketch.
            ValidationError: Exclusion is not revoked.
        """
        self._require_sketch_permission(sketch_id, user_id, ["write"])
        record = (
            self._session.query(CandidateExclusion)
            .filter(
                CandidateExclusion.id == exclusion_id,
                CandidateExclusion.sketch_id == sketch_id,
            )
            .first()
        )
        if record is None:
            raise NotFoundError(f"exclusion {exclusion_id} not found")
        if record.status == "active":
            raise ValidationError("exclusion is already active")
        snapshot = record.snapshot or {}
        node_ids = [
            str(n["element_id"])
            for n in snapshot.get("nodes") or []
            if n.get("element_id")
        ]
        edge_ids = [
            str(e["element_id"])
            for e in snapshot.get("edges") or []
            if e.get("element_id")
        ]
        graph_service = create_graph_service(
            sketch_id=str(sketch_id), enable_batching=False
        )
        deleted_nodes = graph_service.delete_nodes(node_ids) if node_ids else 0
        deleted_edges = (
            graph_service.delete_relationships(edge_ids) if edge_ids else 0
        )
        record.status = "active"
        self._session.commit()
        self._session.refresh(record)
        record_activity(
            sketch_id,
            ActivityKind.INFO,
            "investigator",
            "Wrong-person exclusion re-applied",
            detail=(
                f"Soft-deleted {deleted_nodes} node(s) and "
                f"{deleted_edges} edge(s) again."
            ),
            meta={"exclusion_id": str(record.id)},
            status=ActivityStatus.DONE,
        )
        result = _serialize_exclusion(record)
        result["deleted_nodes"] = deleted_nodes
        result["deleted_edges"] = deleted_edges
        return result

    def _write_summary_document(
        self,
        graph_service: Any,
        node_dicts: List[Dict[str, Any]],
        candidate: Optional[Dict[str, Any]],
        record: CandidateExclusion,
        wrong_sources: List[str],
    ) -> None:
        """Best-effort summary Document for the exclusion."""
        try:
            from ..graph.types import GraphNode, NodeMetadata

            fingerprint = record.fingerprint or {}
            name = fingerprint.get("name") or "candidate"
            snapshot = record.snapshot or {}
            description = json.dumps({
                "exclusion_id": str(record.id),
                "fingerprint": fingerprint,
                "reason": record.reason,
                "wrong_sources": wrong_sources,
                "deleted_nodes": [
                    {"label": n.get("label"), "type": n.get("type")}
                    for n in snapshot.get("nodes") or []
                ],
                "note": (
                    "Soft-deleted wrong-person fan-out; snapshot "
                    "retained on the exclusion record and restorable "
                    "by revoking the exclusion."
                ),
            }, indent=1, default=str)[:12000]
            doc = GraphNode(
                id=None,
                nodeType="document",
                nodeLabel=f"Wrong-person exclusion: {name}",
                nodeMetadata=NodeMetadata(),
                nodeProperties={
                    "title": f"Wrong-person exclusion: {name}",
                    "description": description,
                    "doc_type": "Exclusion Record",
                    "created_date": _now_iso(),
                    "author": "investigator",
                    "collected_at": _now_iso(),
                    "source": "investigator",
                    "sources": ["investigator"],
                    "information_classification": "verified",
                },
                x=0.0,
                y=0.0,
            )
            doc_id = graph_service.create_node(doc)
            subject = next(
                (
                    entry for entry in node_dicts
                    if str(entry["props"].get("investigation_role") or "")
                    == "primary_subject"
                    and (candidate is None or entry["uuid"] != candidate["uuid"])
                ),
                None,
            )
            if doc_id and subject is not None:
                graph_service.create_relationship_by_element_id(
                    subject["element_id"], str(doc_id), "HAS_RECORD",
                    properties={"source": "investigator"},
                )
        except Exception:
            # The exclusion record + activity row are the durable
            # audit trail; the Document is a convenience view.
            return


def create_exclusion_service(db: Session) -> ExclusionService:
    """Factory mirroring the other core services."""
    from ..repositories import InvestigationRepository

    return ExclusionService(db, InvestigationRepository(db))
