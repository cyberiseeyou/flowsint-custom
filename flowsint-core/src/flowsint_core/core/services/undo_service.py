"""Undo/redo for investigator graph edits (Ctrl+Z / Ctrl+Shift+Z).

Every graph edit with a safe inverse records one ``UndoAction`` row
holding the restore payload captured *before* the edit:

- ``node_delete`` — soft-deleted node element ids + incident edge
  ids (undo restores both; the repository's ``restore_nodes`` alone
  would leave the edges deleted).
- ``edge_delete`` — soft-deleted relationship element ids.
- ``node_edit`` / ``edge_edit`` — before/after property snapshots;
  undo writes the before values back (keys the edit added are set
  to null, which removes them in Neo4j).
- ``merge_ui`` — repository merge: old node/edge ids, the merged
  node's id and its transferred edge ids, and before/after props
  when an existing node was reused as the merged node.
- ``merge_execution`` — review-path merge: canonical prior props,
  created/modified edges, and the PostgreSQL re-pointings
  (observations, collections, subject, classifications) so undo
  puts every record back. Redo re-executes the merge.
- ``exclusion_create`` — undo revokes the exclusion (restoring its
  snapshot); redo re-applies it. The exclusion record itself is
  never deleted, so the wrong-person decision stays auditable.

Stack model is linear per sketch: undo takes the newest ``done``
action; recording a new action supersedes any ``undone`` actions
(the redo branch is discarded, as in every editor). Undo/redo are
permission-checked server-side (``update`` on the investigation)
and written to the Activity feed.

Recording is best-effort: a failure to record must never fail the
edit itself, so callers use :func:`record_undo_action_safe`.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import ActivityKind, ActivityStatus
from ..graph import create_graph_service
from ..graph.types import node_props_dict
from ..models import (
    CollectionMember,
    Observation,
    PrimarySubject,
    RelationshipClassification,
    UndoAction,
)
from ..repositories import InvestigationRepository, SketchRepository
from .activity_service import record_activity
from .collection_base import SketchScopedService
from .exceptions import NotFoundError, ValidationError

logger = logging.getLogger(__name__)

_SCALAR_NODE_FIELDS = (
    "nodeLabel", "nodeColor", "nodeIcon", "nodeImage", "nodeFlag",
    "nodeShape", "nodeSize", "nodeType",
)


def _json_safe(value: Any) -> Any:
    """Coerce a value into JSON-storable form for payloads."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    return str(value)


def _props_diff(target: Dict[str, Any], current: Dict[str, Any]) -> Dict[str, Any]:
    """Updates that turn ``current`` props into ``target`` props.

    Keys present in current but absent in target map to None, which
    Neo4j ``SET n += $props`` treats as property removal.
    """
    diff: Dict[str, Any] = {}
    for key in set(target) | set(current):
        if target.get(key) != current.get(key):
            diff[key] = target.get(key)
    return diff


def _node_by_element(graph: Any, element_id: str) -> Optional[Any]:
    """Find a GraphNode by element id in a GraphData."""
    for node in graph.nodes:
        if str(node.id) == str(element_id):
            return node
    return None


def _edge_by_element(graph: Any, element_id: str) -> Optional[Any]:
    """Find a GraphEdge by element id in a GraphData."""
    for edge in graph.edges:
        if str(edge.id) == str(element_id):
            return edge
    return None


def _incident_edge_ids(graph: Any, node_element_ids: List[str]) -> List[str]:
    """Element ids of edges incident to any of the given nodes."""
    wanted = {str(i) for i in node_element_ids}
    return [
        str(edge.id)
        for edge in graph.edges
        if str(edge.source) in wanted or str(edge.target) in wanted
    ]


def _node_snapshot(node: Any) -> Dict[str, Any]:
    """Before/after snapshot of one node's editable state."""
    scalars = {
        field: _json_safe(getattr(node, field, None))
        for field in _SCALAR_NODE_FIELDS
    }
    metadata = getattr(node, "nodeMetadata", None) or {}
    return {
        "props": _json_safe(dict(node_props_dict(node))),
        "metadata": _json_safe(dict(metadata)),
        "scalars": scalars,
    }


def _apply_node_snapshot(
    graph_service: Any, element_id: str,
    target: Dict[str, Any], current: Dict[str, Any],
) -> None:
    """Write ``target`` snapshot over ``current`` for one node."""
    updates: Dict[str, Any] = {}
    prop_diff = _props_diff(target.get("props") or {}, current.get("props") or {})
    if prop_diff:
        updates["nodeProperties"] = prop_diff
    meta_diff = _props_diff(
        target.get("metadata") or {}, current.get("metadata") or {}
    )
    if meta_diff:
        updates["nodeMetadata"] = meta_diff
    for field, value in (target.get("scalars") or {}).items():
        if value != (current.get("scalars") or {}).get(field):
            updates[field] = value
    if updates:
        # Undo restores a prior snapshot exactly, including a
        # less precise birth_date the investigator is reverting
        # to; the precision-monotonicity guard would otherwise
        # refuse the downgrade.
        graph_service.update_node(
            element_id=element_id,
            updates=updates,
            allow_precision_replacement=True,
        )


def _simulate_node_edit(
    before: Dict[str, Any], updates: Dict[str, Any]
) -> Dict[str, Any]:
    """Compute the after-snapshot of a node edit without touching Neo4j."""
    after = json.loads(json.dumps(before))
    for key, value in (updates or {}).items():
        if key == "nodeProperties" and isinstance(value, dict):
            after["props"].update(_json_safe(value))
        elif key == "nodeMetadata" and isinstance(value, dict):
            after["metadata"].update(_json_safe(value))
        elif key in _SCALAR_NODE_FIELDS:
            after["scalars"][key] = _json_safe(value)
    return after


# -- payload capture (called by edit paths before mutating) -----------

def _safe_graph(graph_service: Any) -> Optional[Any]:
    """Read the sketch graph for capture; None on any failure.

    Capture must never break the edit it observes, so every capture
    helper degrades to an empty payload when the graph read fails.
    """
    try:
        return graph_service.get_sketch_graph()
    except Exception as exc:  # noqa: BLE001
        logger.warning("undo capture graph read failed: %s", exc)
        return None


def capture_node_delete_payload(
    graph_service: Any, node_ids: List[str]
) -> Dict[str, Any]:
    """Capture nodes + incident edges about to be soft-deleted."""
    graph = _safe_graph(graph_service)
    if graph is None:
        return {"nodes": [], "edge_ids": []}
    nodes = []
    for element_id in node_ids:
        node = _node_by_element(graph, str(element_id))
        if node is not None:
            nodes.append({
                "element_id": str(node.id),
                "uuid": node.uuid,
                "label": node.nodeLabel,
            })
    return {
        "nodes": nodes,
        "edge_ids": _incident_edge_ids(graph, [str(i) for i in node_ids]),
    }


def capture_edge_delete_payload(
    graph_service: Any, relationship_ids: List[str]
) -> Dict[str, Any]:
    """Capture edges about to be soft-deleted."""
    graph = _safe_graph(graph_service)
    if graph is None:
        return {"edges": []}
    labels = {str(n.id): n.nodeLabel for n in graph.nodes}
    edges = []
    for element_id in relationship_ids:
        edge = _edge_by_element(graph, str(element_id))
        if edge is not None:
            edges.append({
                "element_id": str(edge.id),
                "uuid": edge.uuid,
                "label": edge.label,
                "source_label": labels.get(str(edge.source)),
                "target_label": labels.get(str(edge.target)),
            })
    return {"edges": edges}


def capture_node_edit_payload(
    graph_service: Any, element_id: str, updates: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Capture before/after snapshots for a node property edit."""
    graph = _safe_graph(graph_service)
    if graph is None:
        return None
    node = _node_by_element(graph, str(element_id))
    if node is None:
        return None
    before = _node_snapshot(node)
    after = _simulate_node_edit(before, updates)
    if before == after:
        return None
    return {
        "element_id": str(node.id),
        "uuid": node.uuid,
        "label": node.nodeLabel,
        "before": before,
        "after": after,
    }


def capture_edge_edit_payload(
    graph_service: Any, element_id: str, data: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Capture before/after state for a relationship edit."""
    graph = _safe_graph(graph_service)
    if graph is None:
        return None
    edge = _edge_by_element(graph, str(element_id))
    if edge is None:
        return None
    before_props = _json_safe(dict(edge.properties or {}))
    after_props = dict(before_props)
    applied = {k: v for k, v in (data or {}).items() if k != "label"}
    after_props.update(_json_safe(applied))
    before = {"label": edge.label, "props": before_props}
    after = {
        "label": (data or {}).get("label") or edge.label,
        "props": after_props,
    }
    if before == after:
        return None
    return {
        "element_id": str(edge.id),
        "uuid": edge.uuid,
        "before": before,
        "after": after,
    }


def capture_merge_ui_before(
    graph_service: Any, old_node_ids: List[str]
) -> Dict[str, Any]:
    """Capture pre-merge state for a repository (UI) merge."""
    graph = _safe_graph(graph_service)
    if graph is None:
        return {
            "old_nodes": [], "old_edge_ids": [],
            "snapshots": {}, "edge_ids_before": [],
        }
    old_ids = [str(i) for i in old_node_ids]
    nodes = []
    snapshots: Dict[str, Dict[str, Any]] = {}
    for element_id in old_ids:
        node = _node_by_element(graph, element_id)
        if node is not None:
            nodes.append({
                "element_id": str(node.id),
                "uuid": node.uuid,
                "label": node.nodeLabel,
            })
            snapshots[element_id] = _node_snapshot(node)
    return {
        "old_nodes": nodes,
        "old_edge_ids": _incident_edge_ids(graph, old_ids),
        "snapshots": snapshots,
        "edge_ids_before": [str(e.id) for e in graph.edges],
    }


def finalize_merge_ui_payload(
    graph_service: Any, before: Dict[str, Any], new_node_element_id: str
) -> Dict[str, Any]:
    """Complete a UI-merge payload after the merge ran."""
    graph = _safe_graph(graph_service)
    new_id = str(new_node_element_id)
    if graph is None:
        return {
            "old_nodes": before.get("old_nodes") or [],
            "old_edge_ids": before.get("old_edge_ids") or [],
            "new_node_element_id": new_id,
            "new_node_uuid": None,
            "new_node_label": None,
            "new_edge_ids": [],
            "reusing": False,
        }
    before_edge_ids = set(before.get("edge_ids_before") or [])
    new_edge_ids = [
        edge_id
        for edge_id in _incident_edge_ids(graph, [new_id])
        if edge_id not in before_edge_ids
    ]
    new_node = _node_by_element(graph, new_id)
    payload = {
        "old_nodes": before.get("old_nodes") or [],
        "old_edge_ids": before.get("old_edge_ids") or [],
        "new_node_element_id": new_id,
        "new_node_uuid": new_node.uuid if new_node else None,
        "new_node_label": new_node.nodeLabel if new_node else None,
        "new_edge_ids": new_edge_ids,
        "reusing": new_id in {
            n.get("element_id") for n in (before.get("old_nodes") or [])
        },
    }
    if payload["reusing"]:
        payload["new_before"] = (before.get("snapshots") or {}).get(new_id)
        payload["new_after"] = _node_snapshot(new_node) if new_node else None
    return payload


def record_undo_action_safe(
    db: Session,
    sketch_id: UUID,
    user_id: Optional[UUID],
    kind: str,
    label: str,
    payload: Dict[str, Any],
) -> Optional[str]:
    """Record one undo action; never raises (recording is best-effort).

    Recording a new action supersedes undone actions (the redo
    branch is discarded). Returns the action id or None.
    """
    try:
        service = UndoService(
            db, SketchRepository(db), InvestigationRepository(db)
        )
        return service.record(sketch_id, user_id, kind, label, payload)
    except Exception as exc:  # noqa: BLE001 - must not fail the edit
        logger.warning("undo record failed (%s): %s", kind, exc)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return None


class UndoService(SketchScopedService):
    """Record, list, undo, and redo graph edits for one sketch."""

    def __init__(
        self,
        db: Session,
        sketch_repo: SketchRepository,
        investigation_repo: InvestigationRepository,
        graph_service_factory: Optional[Callable[..., Any]] = None,
        **kwargs,
    ):
        super().__init__(
            db, sketch_repo, investigation_repo,
            graph_service_factory=graph_service_factory, **kwargs,
        )

    # -- recording ------------------------------------------------------

    def record(
        self,
        sketch_id: UUID,
        user_id: Optional[UUID],
        kind: str,
        label: str,
        payload: Dict[str, Any],
    ) -> str:
        """Persist one undoable action, superseding the redo branch."""
        (
            self._db.query(UndoAction)
            .filter(
                UndoAction.sketch_id == sketch_id,
                UndoAction.state == "undone",
            )
            .update({"state": "superseded"}, synchronize_session=False)
        )
        # Monotonic created_at per sketch: stack order must be
        # insertion order even when several edits land inside one
        # timestamp tick (UUID tie-breaking would scramble it).
        from sqlalchemy import func as sa_func

        latest = (
            self._db.query(sa_func.max(UndoAction.created_at))
            .filter(UndoAction.sketch_id == sketch_id)
            .scalar()
        )
        now = datetime.now(timezone.utc)
        if latest is not None:
            latest_aware = (
                latest if latest.tzinfo else latest.replace(tzinfo=timezone.utc)
            )
            if now <= latest_aware:
                from datetime import timedelta

                now = latest_aware + timedelta(microseconds=1)
        action = UndoAction(
            sketch_id=sketch_id,
            user_id=user_id,
            kind=kind,
            label=label[:500],
            state="done",
            payload=_json_safe(payload),
            created_at=now,
        )
        self._db.add(action)
        self._db.commit()
        self._db.refresh(action)
        return str(action.id)

    # -- stack ----------------------------------------------------------

    def _next_undo(self, sketch_id: UUID) -> Optional[UndoAction]:
        """Newest action still in effect."""
        return (
            self._db.query(UndoAction)
            .filter(
                UndoAction.sketch_id == sketch_id,
                UndoAction.state == "done",
            )
            .order_by(UndoAction.created_at.desc(), UndoAction.id.desc())
            .first()
        )

    def _next_redo(self, sketch_id: UUID) -> Optional[UndoAction]:
        """Oldest undone action after the current pointer."""
        pointer = self._next_undo(sketch_id)
        query = self._db.query(UndoAction).filter(
            UndoAction.sketch_id == sketch_id,
            UndoAction.state == "undone",
        )
        if pointer is not None and pointer.created_at is not None:
            query = query.filter(UndoAction.created_at > pointer.created_at)
        return query.order_by(
            UndoAction.created_at.asc(), UndoAction.id.asc()
        ).first()

    @staticmethod
    def _serialize(action: Optional[UndoAction]) -> Optional[Dict[str, Any]]:
        """Public shape of one stack entry (no payload)."""
        if action is None:
            return None
        return {
            "id": str(action.id),
            "kind": action.kind,
            "label": action.label,
            "state": action.state,
            "created_at": (
                action.created_at.isoformat() if action.created_at else None
            ),
        }

    def get_stack(self, sketch_id: UUID, user_id: UUID) -> Dict[str, Any]:
        """Current undo/redo heads plus recent history for the UI."""
        self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        history = (
            self._db.query(UndoAction)
            .filter(UndoAction.sketch_id == sketch_id)
            .order_by(UndoAction.created_at.desc(), UndoAction.id.desc())
            .limit(20)
            .all()
        )
        return {
            "sketch_id": str(sketch_id),
            "undo": self._serialize(self._next_undo(sketch_id)),
            "redo": self._serialize(self._next_redo(sketch_id)),
            "history": [self._serialize(a) for a in history],
        }

    # -- undo / redo ------------------------------------------------------

    def undo(
        self, sketch_id: UUID, user_id: UUID,
        action_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Undo the newest in-effect action (or a named one)."""
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        action = self._resolve_action(sketch_id, action_id, "done")
        if action is None:
            raise ValidationError("Nothing to undo")
        result = self._apply(action, direction="undo", user_id=user_id)
        action.state = "undone"
        action.undone_at = datetime.now(timezone.utc)
        action.undone_by = user_id
        self._db.commit()
        self._log(sketch_id, f"Undo: {action.label}", action)
        return {
            "status": "undone",
            "action": self._serialize(action),
            "result": result,
            "stack": self.get_stack(sketch_id, user_id),
        }

    def redo(
        self, sketch_id: UUID, user_id: UUID,
        action_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Re-apply the next undone action."""
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        action = self._resolve_action(sketch_id, action_id, "undone")
        if action is None:
            raise ValidationError("Nothing to redo")
        result = self._apply(action, direction="redo", user_id=user_id)
        action.state = "done"
        action.undone_at = None
        action.undone_by = None
        self._db.commit()
        self._log(sketch_id, f"Redo: {action.label}", action)
        return {
            "status": "redone",
            "action": self._serialize(action),
            "result": result,
            "stack": self.get_stack(sketch_id, user_id),
        }

    def _resolve_action(
        self, sketch_id: UUID, action_id: Optional[str], state: str
    ) -> Optional[UndoAction]:
        """Resolve the action to undo/redo (named or stack head)."""
        if action_id:
            action = (
                self._db.query(UndoAction)
                .filter(
                    UndoAction.id == UUID(str(action_id)),
                    UndoAction.sketch_id == sketch_id,
                )
                .first()
            )
            if action is None:
                raise NotFoundError("Undo action not found")
            if action.state != state:
                raise ValidationError(
                    f"Action is {action.state}, cannot "
                    f"{'undo' if state == 'done' else 'redo'} it"
                )
            return action
        return (
            self._next_undo(sketch_id) if state == "done"
            else self._next_redo(sketch_id)
        )

    def _log(self, sketch_id: UUID, title: str, action: UndoAction) -> None:
        """Write the undo/redo to the Activity feed."""
        record_activity(
            sketch_id,
            ActivityKind.INFO,
            "investigator",
            title,
            meta={"undo_action_id": str(action.id), "kind": action.kind},
            status=ActivityStatus.DONE,
        )

    def _graph(self, sketch_id: UUID) -> Any:
        """Graph service for one sketch."""
        factory = self._graph_service_factory or create_graph_service
        return factory(sketch_id=str(sketch_id), enable_batching=False)

    def _apply(
        self, action: UndoAction, direction: str, user_id: UUID
    ) -> Dict[str, Any]:
        """Apply one action's inverse (undo) or forward (redo) effect."""
        handler = {
            "node_delete": self._apply_node_delete,
            "edge_delete": self._apply_edge_delete,
            "node_edit": self._apply_node_edit,
            "edge_edit": self._apply_edge_edit,
            "merge_ui": self._apply_merge_ui,
            "merge_execution": self._apply_merge_execution,
            "exclusion_create": self._apply_exclusion,
        }.get(action.kind)
        if handler is None:
            raise ValidationError(f"Action kind {action.kind} is not undoable")
        return handler(action, direction, user_id)

    # -- per-kind apply ---------------------------------------------------

    def _apply_node_delete(
        self, action: UndoAction, direction: str, user_id: UUID
    ) -> Dict[str, Any]:
        """Undo: restore nodes + incident edges. Redo: delete again."""
        graph = self._graph(action.sketch_id)
        payload = action.payload or {}
        node_ids = [n["element_id"] for n in payload.get("nodes") or []]
        edge_ids = list(payload.get("edge_ids") or [])
        if direction == "undo":
            restored_nodes = graph.restore_nodes(node_ids)
            restored_edges = graph.restore_relationships(edge_ids)
            return {
                "restored_nodes": restored_nodes,
                "restored_edges": restored_edges,
            }
        deleted = graph.delete_nodes(node_ids)
        return {"deleted_nodes": deleted}

    def _apply_edge_delete(
        self, action: UndoAction, direction: str, user_id: UUID
    ) -> Dict[str, Any]:
        """Undo: restore edges. Redo: delete again."""
        graph = self._graph(action.sketch_id)
        edge_ids = [
            e["element_id"] for e in (action.payload or {}).get("edges") or []
        ]
        if direction == "undo":
            return {"restored_edges": graph.restore_relationships(edge_ids)}
        return {"deleted_edges": graph.delete_relationships(edge_ids)}

    def _apply_node_edit(
        self, action: UndoAction, direction: str, user_id: UUID
    ) -> Dict[str, Any]:
        """Undo: write before-snapshot. Redo: write after-snapshot."""
        graph = self._graph(action.sketch_id)
        payload = action.payload or {}
        target = payload.get("before") if direction == "undo" else payload.get("after")
        current = payload.get("after") if direction == "undo" else payload.get("before")
        _apply_node_snapshot(
            graph, str(payload.get("element_id")), target or {}, current or {}
        )
        return {"node_id": payload.get("element_id")}

    def _apply_edge_edit(
        self, action: UndoAction, direction: str, user_id: UUID
    ) -> Dict[str, Any]:
        """Undo/redo an edge edit, tracking label-change id churn."""
        graph = self._graph(action.sketch_id)
        payload = dict(action.payload or {})
        target = payload.get("before") if direction == "undo" else payload.get("after")
        current = payload.get("after") if direction == "undo" else payload.get("before")
        target = target or {}
        current = current or {}
        props = _props_diff(target.get("props") or {}, current.get("props") or {})
        data: Dict[str, Any] = dict(props)
        if target.get("label") and target.get("label") != current.get("label"):
            data["label"] = target["label"]
        result = graph.update_relationship(
            element_id=str(payload.get("element_id")), properties=data
        )
        if result and result.get("id"):
            payload["element_id"] = str(result["id"])
            action.payload = payload
            self._db.commit()
        return {"edge_id": payload.get("element_id")}

    def _apply_merge_ui(
        self, action: UndoAction, direction: str, user_id: UUID
    ) -> Dict[str, Any]:
        """Undo/redo a repository merge by toggling soft-deletes."""
        graph = self._graph(action.sketch_id)
        payload = action.payload or {}
        old_ids = [
            n["element_id"] for n in payload.get("old_nodes") or []
        ]
        old_edge_ids = list(payload.get("old_edge_ids") or [])
        new_id = str(payload.get("new_node_element_id") or "")
        new_edge_ids = list(payload.get("new_edge_ids") or [])
        if direction == "undo":
            if payload.get("reusing"):
                others = [i for i in old_ids if i != new_id]
                restored = graph.restore_nodes(others)
                restored_edges = graph.restore_relationships(old_edge_ids)
                removed = graph.delete_relationships(new_edge_ids)
                if payload.get("new_before") and payload.get("new_after"):
                    _apply_node_snapshot(
                        graph, new_id,
                        payload["new_before"], payload["new_after"],
                    )
                return {
                    "restored_nodes": restored,
                    "restored_edges": restored_edges,
                    "removed_transferred_edges": removed,
                }
            restored = graph.restore_nodes(old_ids)
            restored_edges = graph.restore_relationships(old_edge_ids)
            deleted = graph.delete_nodes([new_id]) if new_id else 0
            return {
                "restored_nodes": restored,
                "restored_edges": restored_edges,
                "deleted_merged_node": deleted,
            }
        # redo
        if payload.get("reusing"):
            others = [i for i in old_ids if i != new_id]
            deleted = graph.delete_nodes(others)
            restored_edges = graph.restore_relationships(new_edge_ids)
            if payload.get("new_before") and payload.get("new_after"):
                _apply_node_snapshot(
                    graph, new_id, payload["new_after"], payload["new_before"]
                )
            return {
                "deleted_nodes": deleted,
                "restored_edges": restored_edges,
            }
        restored = graph.restore_nodes([new_id]) if new_id else 0
        restored_edges = graph.restore_relationships(new_edge_ids)
        deleted = graph.delete_nodes(old_ids)
        return {
            "restored_merged_node": restored,
            "restored_edges": restored_edges,
            "deleted_nodes": deleted,
        }

    def _apply_merge_execution(
        self, action: UndoAction, direction: str, user_id: UUID
    ) -> Dict[str, Any]:
        """Undo a review-path merge; redo re-executes it."""
        from .merge_execution_service import (
            create_merge_execution_service,
            undo_merge_execution,
        )

        payload = action.payload or {}
        if direction == "undo":
            return undo_merge_execution(
                self._db, action.sketch_id, payload, user_id,
                graph_service_factory=self._graph_service_factory,
            )
        service = create_merge_execution_service(self._db)
        report = service.execute_merge(
            action.sketch_id,
            str(payload.get("canonical_uuid")),
            str(payload.get("duplicate_uuid")),
            user_id,
            merged_properties=payload.get("merged_properties"),
            record_undo=False,
        )
        if report.get("undo_payload"):
            action.payload = _json_safe(report["undo_payload"])
            self._db.commit()
        return {"merge_status": report.get("status")}

    def _apply_exclusion(
        self, action: UndoAction, direction: str, user_id: UUID
    ) -> Dict[str, Any]:
        """Undo: revoke the exclusion. Redo: re-apply it."""
        from .exclusion_service import create_exclusion_service

        service = create_exclusion_service(self._db)
        exclusion_id = UUID(str((action.payload or {}).get("exclusion_id")))
        if direction == "undo":
            result = service.revoke_exclusion(
                action.sketch_id, exclusion_id, user_id
            )
            return {
                "restored_nodes": result.get("restored_nodes"),
                "restored_edges": result.get("restored_edges"),
            }
        return service.reapply_exclusion(action.sketch_id, exclusion_id, user_id)


def create_undo_service(db: Session) -> UndoService:
    """Factory mirroring the other sketch-scoped services."""
    return UndoService(
        db, SketchRepository(db), InvestigationRepository(db)
    )
