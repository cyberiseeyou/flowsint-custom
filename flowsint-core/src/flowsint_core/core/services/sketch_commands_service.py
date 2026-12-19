"""Sketch-wide batch commands: resolve-all merges, geocode-all,
imagery-all, and structured export.

These commands operate on a whole sketch at once (backlog T74/T75
and the 2026-12-02 address-imagery directive). Each is exposed
three ways — API endpoint, command-palette action, AI chat tool —
and all three funnel through this service so behavior, permission
checks, stop-flag handling, and activity reporting stay identical.

Safety invariants:

- Resolve-all is review-first: it asks the host merge engine to
  run in ``propose_only`` mode, so strong matches become merge
  candidates for investigator approval and nothing ever merges
  automatically.
- Batch launches create one enrichment job per target node (the
  Activity panel shows each), reuse the job service's duplicate
  suppression, and check the sketch stop flag between launches.
  A command is a manual investigator action, so it clears the
  stop flag once at start; a stop-all issued mid-batch sets it
  again and halts the remaining launches.
- Every command writes activity rows (start, per-item, done) so
  the work is visible while it happens.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import time
import zipfile
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from ..enums import MergeCandidateStatus
from ..host_merge_auth import host_merge_headers
from ..host_api_client import (
    http_error_detail,
    post_json_with_429_retry,
)
from ..graph.types import GraphData, GraphEdge, GraphNode, node_props_dict
from ..repositories import (
    InvestigationRepository,
    MergeCandidateRepository,
    SketchRepository,
)
from .collection_base import SketchScopedService
from .exceptions import ValidationError

logger = logging.getLogger(__name__)

#: Minimum spacing between resolve-all anchor calls. The host
#: rate limiter refills 2 tokens/second (120/min, burst 30);
#: spacing anchor starts by 0.55s keeps a long resolve-all under
#: the sustained rate even when individual calls return fast,
#: and the 429 retry in _call_host_merge covers bursts shared
#: with other callers. Real anchor calls take far longer than
#: this, so pacing adds no delay in the normal case.
RESOLVE_ALL_ANCHOR_SPACING_SECONDS = 0.55


def _gate_module() -> Any:
    """Load the shared enrichment-gate module.

    Falls back to loading the sibling file when this module is
    imported under a stub package (tests).
    """
    try:
        from . import enrichment_gate

        return enrichment_gate
    except Exception:
        import importlib.util
        import sys
        from pathlib import Path

        path = Path(__file__).with_name("enrichment_gate.py")
        spec = importlib.util.spec_from_file_location("enrichment_gate", path)
        module = importlib.util.module_from_spec(spec)
        # Register before exec: dataclasses resolve string
        # annotations through sys.modules[cls.__module__].
        sys.modules.setdefault(spec.name, module)
        spec.loader.exec_module(module)  # type: ignore[union-attr]
        return module

GEOCODE_ENRICHER = "location_to_geocode"
IMAGERY_ENRICHER = "location_to_imagery"

#: Imagery kinds a fully-captured address carries.
IMAGERY_KINDS = ("satellite", "map", "street_view")

#: Roles allowed to anchor enrichment/merge work (authorized-first).
_AUTHORIZED_ROLES = ("primary_subject", "family_member")

#: Export buckets keyed by canonical (lowercase) node type.
_EXPORT_BUCKETS: Dict[str, str] = {
    "individual": "people",
    "phone": "phones",
    "email": "emails",
    "username": "usernames",
    "location": "locations",
    "document": "documents",
    "file": "documents",
    "image": "images",
    "courtcase": "court_cases",
}
_EXPORT_BUCKET_ORDER = (
    "people",
    "phones",
    "emails",
    "usernames",
    "locations",
    "documents",
    "images",
    "court_cases",
    "other",
)


def record_activity(*args: Any, **kwargs: Any) -> Any:
    """Record an activity event via activity_service (fail-soft)."""
    try:
        from .activity_service import record_activity as _record

        return _record(*args, **kwargs)
    except Exception:
        return None


def _canonical_type(node_type: Optional[str]) -> str:
    """Lowercase graph node type for comparisons."""
    return str(node_type or "").strip().lower()


def _props(node: GraphNode) -> Dict[str, Any]:
    """Return a graph node's properties as a plain dict."""
    return node_props_dict(node)


def _label(node: GraphNode) -> str:
    """Best display label for a graph node."""
    props = _props(node)
    return str(props.get("full_name") or node.nodeLabel or node.id or "")


def _already_merged(props: Dict[str, Any]) -> bool:
    """True when an Individual was already merged into another."""
    if props.get("merged_into"):
        return True
    return str(props.get("status") or "").strip().lower() == "merged"


def _enrichment_allowed(value: Any) -> bool:
    """Interpret an enrichment_allowed property (default True)."""
    if value is None:
        return True
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("false", "0", "no")


def _is_person_node(node: GraphNode) -> bool:
    """True for Individuals and Individual-derived custom types."""
    if _canonical_type(node.nodeType) == "individual":
        return True
    props = _props(node)
    return (
        str(props.get("custom_base_type") or "").strip().lower()
        == "individual"
    )


def _individual_order_key(node: GraphNode) -> Tuple[int, int, str]:
    """Authorized-first ordering for resolve-all.

    Primary subjects resolve first, then family members, then
    everyone else; within a band, nodes carrying more identifying
    data go first so their pairs are reviewed with the richest
    context available.
    """
    props = _props(node)
    role = str(props.get("investigation_role") or "").strip().lower()
    if role == "primary_subject":
        band = 0
    elif role == "family_member":
        band = 1
    elif _enrichment_allowed(props.get("enrichment_allowed")):
        band = 2
    else:
        band = 3
    identifying = sum(
        1
        for key in (
            "birth_date",
            "age",
            "phones",
            "emails",
            "current_address",
            "place_of_residence",
        )
        if props.get(key)
    )
    return (band, -identifying, _label(node).lower())


def _pair_key(uuid_a: str, uuid_b: str) -> Tuple[str, str]:
    """Unordered pair key for two node uuids."""
    return tuple(sorted((str(uuid_a), str(uuid_b))))  # type: ignore[return-value]


def _coordinate(value: Any) -> Optional[float]:
    """Parse a latitude/longitude property, or None when absent."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _location_geocoded(props: Dict[str, Any]) -> bool:
    """True when a Location already carries both coordinates."""
    return (
        _coordinate(props.get("latitude")) is not None
        and _coordinate(props.get("longitude")) is not None
    )


def _classify_imagery_kind(text: str) -> Optional[str]:
    """Classify an image descriptor into an imagery kind, if any."""
    lowered = str(text or "").lower()
    if "satellite" in lowered or "aerial" in lowered:
        return "satellite"
    if "street" in lowered and ("view" in lowered or "streetview" in lowered):
        return "street_view"
    if "streetview" in lowered or "street_view" in lowered:
        return "street_view"
    if "map" in lowered:
        return "map"
    return None


def _location_imagery_kinds(
    node: GraphNode,
    edges: List[GraphEdge],
    nodes_by_id: Dict[str, GraphNode],
) -> Set[str]:
    """Imagery kinds already captured for one Location node.

    Checks, in order: explicit kind/source/description markers on
    HAS_IMAGE-linked Image nodes, then imagery URL properties
    stored directly on the Location. Defensive by design — the
    imagery enricher may use either representation.
    """
    kinds: Set[str] = set()
    props = _props(node)
    for key in (
        "satellite_image_url",
        "satellite_url",
        "map_image_url",
        "map_url",
        "streetview_image_url",
        "street_view_image_url",
        "streetview_url",
    ):
        if props.get(key):
            kind = _classify_imagery_kind(key)
            if kind:
                kinds.add(kind)
    for edge in edges:
        if edge.source != node.id or (edge.label or "").upper() != "HAS_IMAGE":
            continue
        image = nodes_by_id.get(edge.target)
        if image is None:
            continue
        image_props = _props(image)
        for key in ("image_kind", "kind", "source", "description"):
            kind = _classify_imagery_kind(str(image_props.get(key) or ""))
            if kind:
                kinds.add(kind)
                break
        else:
            kind = _classify_imagery_kind(
                f"{image.nodeLabel} {image_props.get('url') or ''}"
            )
            if kind:
                kinds.add(kind)
    return kinds


def _json_safe(value: Any) -> Any:
    """Return a JSON-serializable copy of a property value."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    return str(value)


def _entity_row(node: GraphNode) -> Dict[str, Any]:
    """One export row for a graph node (fields + provenance)."""
    props = _props(node)
    return {
        "id": node.id,
        "uuid": node.uuid,
        "label": _label(node),
        "type": _canonical_type(node.nodeType),
        "properties": _json_safe(props),
        "provenance": {
            "source": props.get("source"),
            "collected_at": props.get("collected_at"),
            "information_classification": props.get(
                "information_classification"
            ),
        },
    }


def _relationship_row(
    edge: GraphEdge, nodes_by_id: Dict[str, GraphNode]
) -> Dict[str, Any]:
    """One export row for a graph relationship."""
    source = nodes_by_id.get(edge.source)
    target = nodes_by_id.get(edge.target)
    return {
        "id": edge.id,
        "uuid": edge.uuid,
        "source_id": edge.source,
        "source_label": _label(source) if source else None,
        "target_id": edge.target,
        "target_label": _label(target) if target else None,
        "label": edge.label,
        "properties": _json_safe(dict(edge.properties or {})),
    }


def _csv_bytes(rows: List[Dict[str, Any]]) -> bytes:
    """Render export rows as CSV bytes (nested values JSON-encoded)."""
    buffer = io.StringIO()
    if not rows:
        buffer.write("")
        return buffer.getvalue().encode("utf-8")
    lead = ["id", "uuid", "label", "type", "source_id", "source_label",
            "target_id", "target_label"]
    keys: List[str] = []
    for row in rows:
        for key in row.keys():
            if key != "properties" and key not in keys:
                keys.append(key)
    prop_keys: List[str] = []
    for row in rows:
        for key in (row.get("properties") or {}).keys():
            if key not in prop_keys:
                prop_keys.append(key)
    ordered = [k for k in lead if k in keys]
    ordered += [k for k in keys if k not in ordered]
    fieldnames = ordered + sorted(prop_keys)
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        flat: Dict[str, Any] = {}
        for key in ordered:
            value = row.get(key)
            flat[key] = (
                json.dumps(value, default=str)
                if isinstance(value, (dict, list))
                else value
            )
        for key, value in (row.get("properties") or {}).items():
            flat[key] = (
                json.dumps(value, default=str)
                if isinstance(value, (dict, list))
                else value
            )
        writer.writerow(flat)
    return buffer.getvalue().encode("utf-8")


class SketchCommandsService(SketchScopedService):
    """Sketch-wide batch commands with activity reporting.

    The external seams (host merge caller, job launcher, stop
    flag, activity recorder) are injectable so unit tests can
    exercise command logic without Neo4j, Celery, or the host
    API. Production defaults wire the real implementations.
    """

    def __init__(
        self,
        db: Session,
        sketch_repo: SketchRepository,
        investigation_repo: InvestigationRepository,
        merge_candidate_repo: Optional[MergeCandidateRepository] = None,
        graph_service_factory: Optional[Callable[..., Any]] = None,
        host_merge_caller: Optional[
            Callable[[str, str], Dict[str, Any]]
        ] = None,
        job_launcher: Optional[
            Callable[[UUID, str, GraphNode, UUID], Dict[str, Any]]
        ] = None,
        stop_checker: Optional[Callable[[UUID], bool]] = None,
        stop_clearer: Optional[Callable[[UUID], None]] = None,
        activity_recorder: Optional[Callable[..., Any]] = None,
        enricher_checker: Optional[Callable[[str], bool]] = None,
        job_repo: Optional[Any] = None,
        **kwargs: Any,
    ):
        super().__init__(
            db,
            sketch_repo,
            investigation_repo,
            graph_service_factory=graph_service_factory,
            **kwargs,
        )
        self._candidate_repo = merge_candidate_repo or MergeCandidateRepository(db)
        self._host_merge_caller = host_merge_caller
        self._job_launcher = job_launcher
        self._stop_checker = stop_checker
        self._stop_clearer = stop_clearer
        self._activity_recorder = activity_recorder
        self._enricher_checker = enricher_checker
        self._job_repo = job_repo

    # -- seams -------------------------------------------------------------

    def _record(
        self,
        sketch_id: UUID,
        title: str,
        detail: Optional[str] = None,
        meta: Optional[Dict[str, Any]] = None,
        status: str = "info",
        kind: str = "info",
    ) -> None:
        """Write one activity row for a command (fail-soft)."""
        recorder = self._activity_recorder or record_activity
        try:
            recorder(
                sketch_id,
                kind,
                "sketch_command",
                title,
                detail=detail,
                meta=meta or {},
                status=status,
            )
        except Exception:  # noqa: BLE001 - activity must never break commands
            pass

    def _stop_requested(self, sketch_id: UUID) -> bool:
        """True when the sketch stop flag is currently set."""
        if self._stop_checker is not None:
            return bool(self._stop_checker(sketch_id))
        try:
            from .activity_service import is_stop_requested

            return is_stop_requested(sketch_id, db=self._db)
        except Exception:  # noqa: BLE001
            return False

    def _clear_stop(self, sketch_id: UUID) -> None:
        """Clear the stop flag (a command is manual investigator work)."""
        if self._stop_clearer is not None:
            self._stop_clearer(sketch_id)
            return
        try:
            from .activity_service import clear_stop_flag

            clear_stop_flag(sketch_id, db=self._db)
        except Exception:  # noqa: BLE001
            pass

    def _enricher_available(self, enricher_name: str) -> bool:
        """True when the enricher exists in the live registry.

        When the registry cannot be imported (unit-test harness),
        availability is assumed and the injected launcher decides.
        """
        if self._enricher_checker is not None:
            return bool(self._enricher_checker(enricher_name))
        try:
            from flowsint_enrichers import ENRICHER_REGISTRY, load_all_enrichers

            load_all_enrichers()
            return bool(ENRICHER_REGISTRY.enricher_exists(enricher_name))
        except Exception:  # noqa: BLE001 - registry absent in tests
            return True

    def _call_host_merge(
        self, sketch_id: str, node_id: str,
        requester_email: Optional[str] = None,
        requester_profile: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Run host merge resolution for one anchor (propose-only).

        ``requester_profile`` is the acting user's ``Profile``
        row loaded from the database by id; a short-lived JWT
        for that profile goes in ``X-Flowsint-Token`` for the
        hardened host API, which rejects
        ``requester_email``-only calls. The email stays in the
        body for the old host during the swap window. Never pass
        an identity from request input here.
        """
        if self._host_merge_caller is not None:
            return self._host_merge_caller(sketch_id, node_id)
        import urllib.error

        host_token = os.environ.get("TPS_HOST_API_TOKEN", "").strip()
        if not host_token:
            return {
                "status": "error",
                "error": "TPS_HOST_API_TOKEN is not configured; merge refused",
            }
        base = os.environ.get(
            "HOST_API_BASE_URL", "http://host.docker.internal:8000"
        )
        try:
            # 429s are waited out (host token bucket: burst 30,
            # refill 120/min): a 62-anchor resolve-all must not
            # fail its tail anchors on rate limiting.
            return post_json_with_429_retry(
                base.rstrip("/") + "/trigger-merge",
                {
                    "sketch_id": sketch_id,
                    "node_id": node_id,
                    "use_llm": True,
                    "propose_only": True,
                    "requester_email": requester_email or "",
                },
                {
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {host_token}",
                    **(
                        host_merge_headers(requester_profile)
                        if requester_profile is not None
                        else {}
                    ),
                },
                timeout=600,
            )
        except urllib.error.HTTPError as exc:
            return {"status": "error", "error": http_error_detail(exc)}
        except urllib.error.URLError as exc:
            return {"status": "error", "error": f"merge service unreachable: {exc.reason}"}

    def _launch_job(
        self,
        sketch_id: UUID,
        enricher_name: str,
        node: GraphNode,
        user_id: UUID,
    ) -> Dict[str, Any]:
        """Launch one enricher job for one node.

        Returns {"job_id", "duplicate"}; duplicate launches reuse
        the active job instead of starting a second run.
        """
        if self._job_launcher is not None:
            return self._job_launcher(sketch_id, enricher_name, node, user_id)
        from ..celery import celery
        from ..graph import create_graph_service
        from .enrichment_job_service import create_enrichment_job_service
        from .type_registry_service import create_type_registry_service

        resolver = create_type_registry_service(self._db).build_graph_type_resolver(
            user_id
        )
        graph_service = create_graph_service(
            sketch_id=str(sketch_id), type_resolver=resolver
        )
        entities = graph_service.get_nodes_by_ids_for_task([str(node.id)])
        entities = [
            entity.model_dump(mode="json", serialize_as_any=True)
            for entity in entities
        ]
        if not entities:
            raise ValidationError(f"node {node.id} could not be loaded")
        job_service = create_enrichment_job_service(self._db)
        job = job_service.create_job(
            sketch_id,
            enricher_name,
            [node.uuid] if node.uuid else [],
            target_labels=[_label(node)],
            created_by=user_id,
            clear_stop=False,
        )
        if job.celery_task_id:
            return {"job_id": str(job.id), "duplicate": True}
        task = celery.send_task(
            "run_enricher",
            args=[enricher_name, entities, str(sketch_id), str(user_id)],
        )
        job_service.attach_task(job.id, task.id)
        return {"job_id": str(job.id), "duplicate": False}

    # -- commands ------------------------------------------------------------

    def resolve_all_merges(
        self, sketch_id: UUID, user_id: UUID
    ) -> Dict[str, Any]:
        """Run merge resolution for every Individual (review-first).

        Individuals resolve in authorized-first order. The host
        engine runs propose-only, so matches become merge
        candidates awaiting investigator approval — this command
        never merges. The stop flag is honored between
        individuals.

        Args:
            sketch_id: Sketch to resolve.
            user_id: Requesting user (update permission required).

        Returns:
            Summary with individuals_checked/total,
            candidates_created/existing, pairs_reviewed, errors,
            and stopped.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        self._clear_stop(sketch_id)
        graph = self._get_graph(sketch_id)
        nodes_by_id = {n.id: n for n in graph.nodes if n.id}
        individuals = [
            n
            for n in graph.nodes
            if _is_person_node(n)
            and not _already_merged(_props(n))
        ]
        individuals.sort(key=_individual_order_key)

        open_pairs: Set[Tuple[str, str]] = set()
        try:
            for cand in self._candidate_repo.get_by_sketch(
                sketch_id, status=MergeCandidateStatus.PROPOSED
            ):
                open_pairs.add(_pair_key(cand.node_a_uuid, cand.node_b_uuid))
        except Exception as exc:  # noqa: BLE001 - counting aid only
            logger.warning("open candidate snapshot failed: %s", exc)

        self._record(
            sketch_id,
            "Resolve all duplicate people — started",
            detail=(
                f"Checking {len(individuals)} people for duplicates. "
                "Matches become merge candidates for your approval; "
                "nothing merges automatically."
            ),
            meta={"command": "resolve_all_merges", "total": len(individuals)},
            status="running",
        )

        requester_email: Optional[str] = None
        requester_profile: Optional[Any] = None
        try:
            from ..models import Profile

            # Acting-user profile from the database (never
            # request input): its email is the legacy body field
            # and the subject of the X-Flowsint-Token JWT.
            requester_profile = self._db.query(Profile).filter(
                Profile.id == user_id
            ).first()
            requester_email = getattr(requester_profile, "email", None)
        except Exception:  # noqa: BLE001 - retry aid only
            requester_email = None
            requester_profile = None

        created = 0
        existing = 0
        reviewed = 0
        checked = 0
        errors: List[Dict[str, Any]] = []
        stopped = False

        last_anchor_started: Optional[float] = None
        for node in individuals:
            if self._stop_requested(sketch_id):
                stopped = True
                break
            if last_anchor_started is not None:
                spacing_wait = RESOLVE_ALL_ANCHOR_SPACING_SECONDS - (
                    time.monotonic() - last_anchor_started
                )
                if spacing_wait > 0:
                    time.sleep(spacing_wait)
            last_anchor_started = time.monotonic()
            checked += 1
            outcome = self._call_host_merge(
                str(sketch_id), str(node.id),
                requester_email=requester_email,
                requester_profile=requester_profile,
            )
            if not isinstance(outcome, dict) or outcome.get("status") == "error":
                error_text = (
                    str(outcome.get("error") or "host merge error")
                    if isinstance(outcome, dict)
                    else "host merge returned no outcome"
                )
                errors.append(
                    {"node_id": node.id, "label": _label(node), "error": error_text}
                )
                self._record(
                    sketch_id,
                    f"Duplicate check failed for {_label(node)}",
                    detail=error_text,
                    meta={"command": "resolve_all_merges", "node_id": node.id},
                    status="failed",
                )
                continue
            reviewed += int(outcome.get("reviewed") or 0)
            merges = outcome.get("merges") or []
            if merges:
                # Defensive: propose_only must prevent this. Surface
                # loudly instead of pretending review-first held.
                errors.append(
                    {
                        "node_id": node.id,
                        "label": _label(node),
                        "error": (
                            f"host executed {len(merges)} merge(s) despite "
                            "propose_only; verify host API version"
                        ),
                    }
                )
            for flagged in outcome.get("flagged") or []:
                a_uuid = str(flagged.get("a_uuid") or "")
                b_uuid = str(flagged.get("b_uuid") or "")
                if not a_uuid and flagged.get("a_id") in nodes_by_id:
                    a_uuid = str(nodes_by_id[flagged["a_id"]].uuid or "")
                if not b_uuid and flagged.get("b_id") in nodes_by_id:
                    b_uuid = str(nodes_by_id[flagged["b_id"]].uuid or "")
                key = _pair_key(a_uuid, b_uuid) if a_uuid and b_uuid else None
                # A flagged pair counts as created only when the
                # host actually persisted a candidate; a missing
                # candidate_id is an error, not a silent success.
                persisted = bool(flagged.get("candidate_id"))
                is_new = (
                    persisted and key is not None and key not in open_pairs
                )
                if key is not None:
                    open_pairs.add(key)
                if is_new:
                    created += 1
                elif persisted:
                    existing += 1
                else:
                    errors.append(
                        {
                            "node_id": node.id,
                            "label": _label(node),
                            "error": (
                                "host flagged a duplicate pair but no "
                                "merge candidate was persisted "
                                f"({flagged.get('a_label')} / "
                                f"{flagged.get('b_label')})"
                            ),
                        }
                    )
                a_label = flagged.get("a_label") or _label(node)
                b_label = flagged.get("b_label") or ""
                confidence = flagged.get("confidence")
                self._record(
                    sketch_id,
                    f"Merge candidate: {a_label} ↔ {b_label}".strip(),
                    detail="; ".join(flagged.get("reasons") or []) or None,
                    meta={
                        "command": "resolve_all_merges",
                        "candidate_id": flagged.get("candidate_id"),
                        "confidence": confidence,
                        "new": is_new,
                    },
                    status="done",
                )

        summary = {
            "individuals_checked": checked,
            "individuals_total": len(individuals),
            "candidates_created": created,
            "candidates_existing": existing,
            "pairs_reviewed": reviewed,
            "errors": errors,
            "stopped": stopped,
        }
        self._record(
            sketch_id,
            "Resolve all duplicate people — "
            + ("stopped" if stopped else "finished"),
            detail=(
                f"Checked {checked} of {len(individuals)} people: "
                f"{created} new merge candidate(s), "
                f"{existing} already open, {len(errors)} error(s)."
            ),
            meta={"command": "resolve_all_merges", **summary},
            status="failed" if errors and not stopped else "done",
        )
        return summary

    def _batch_launch(
        self,
        sketch_id: UUID,
        user_id: UUID,
        enricher_name: str,
        targets: List[GraphNode],
        skipped_done: int,
        command: str,
        title: str,
        graph: Optional[GraphData] = None,
    ) -> Dict[str, Any]:
        """Launch one enricher job per authorized target node.

        Targets failing the shared enrichment gate (e.g. a Location
        belonging only to restricted people) are skipped with
        recorded reasons instead of failing the whole batch — the
        same verdicts the launch endpoints enforce.
        """
        if targets and not self._enricher_available(enricher_name):
            raise ValidationError(
                f"Enricher '{enricher_name}' is not available yet; "
                "the batch command cannot run until it is installed."
            )
        gate = _gate_module()

        blocked: List[Dict[str, Any]] = []
        if targets:
            if graph is None:
                graph = self._get_graph(sketch_id)
            views_by_id, edges = gate.views_from_graph(graph)
            authorized_targets: List[GraphNode] = []
            for node in targets:
                view = views_by_id.get(str(node.id or ""))
                verdict = (
                    gate.gate_verdict(view, views_by_id, edges)
                    if view is not None
                    else None
                )
                if verdict is not None and not verdict.allowed:
                    blocked.append(
                        {
                            "node_id": node.id,
                            "label": _label(node),
                            "code": verdict.code,
                            "reason": verdict.reason,
                        }
                    )
                else:
                    authorized_targets.append(node)
            targets = authorized_targets

        # No-rerun guard (Track H1): targets whose pair already
        # executed are skipped (never relaunched), whatever the
        # earlier status. Fail-closed: a ledger failure aborts
        # the batch rather than risk re-runs.
        already_executed: List[Dict[str, Any]] = []
        if targets:
            if graph is None:
                graph = self._get_graph(sketch_id)
            try:
                from .execution_guard import partition_targets
                from .run_ledger import build_ledger, canonical_uuid_map

                phasing_nodes = {
                    str(n.uuid): {
                        "label": n.nodeLabel or "",
                        "type": _canonical_type(n.nodeType),
                        "props": _props(n),
                    }
                    for n in graph.nodes if n.uuid
                }
                job_repo = self._job_repo
                if job_repo is None:
                    from ..repositories import EnrichmentJobRepository

                    job_repo = EnrichmentJobRepository(self._db)
                jobs = job_repo.get_by_sketch(sketch_id, limit=1000)
                ledger = build_ledger(jobs, phasing_nodes, [])
                aliases = canonical_uuid_map(phasing_nodes)
                _kept, executed_entries = partition_targets(
                    ledger, aliases, enricher_name,
                    [str(n.uuid) for n in targets if n.uuid],
                    phasing_nodes,
                )
            except Exception as exc:  # noqa: BLE001 - fail closed (H1)
                raise ValidationError(
                    f"run ledger unavailable; batch aborted: {exc}"
                ) from exc
            executed_uuids = {
                entry.target_uuid for entry in executed_entries
            }
            if executed_uuids:
                from .run_ledger import resolve_canonical

                kept_targets: List[GraphNode] = []
                for node in targets:
                    canonical = resolve_canonical(
                        str(node.uuid or ""), aliases
                    )
                    if canonical in executed_uuids:
                        entry = ledger[(enricher_name, canonical)]
                        already_executed.append({
                            "node_id": node.id,
                            "node_uuid": node.uuid,
                            "label": _label(node),
                            "last_status": entry.last_status,
                            "last_run_at": entry.last_run_at,
                            "job_id": entry.last_job_id,
                            "retryable": entry.retryable,
                        })
                    else:
                        kept_targets.append(node)
                targets = kept_targets
        self._record(
            sketch_id,
            f"{title} — started",
            detail=(
                f"{len(targets)} address(es) queued for {enricher_name}"
                + (
                    f"; {len(blocked)} skipped (not authorized)"
                    if blocked else ""
                )
                + (
                    f"; {len(already_executed)} skipped "
                    "(already executed — no-rerun rule)."
                    if already_executed
                    else "."
                )
            ),
            meta={
                "command": command,
                "targets": len(targets),
                "skipped_unauthorized": len(blocked),
                "skipped_already_executed": len(already_executed),
            },
            status="running",
        )
        launched = 0
        skipped_duplicate = 0
        job_ids: List[str] = []
        errors: List[Dict[str, Any]] = []
        stopped = False
        for node in targets:
            if self._stop_requested(sketch_id):
                stopped = True
                break
            try:
                result = self._launch_job(sketch_id, enricher_name, node, user_id)
            except Exception as exc:  # noqa: BLE001 - per-item failure
                payload = getattr(exc, "payload", None)
                if isinstance(payload, dict) and payload.get(
                    "status"
                ) == "already_executed":
                    # Job-service backstop raced the partition.
                    already_executed.append({
                        "node_id": node.id,
                        "node_uuid": node.uuid,
                        "label": _label(node),
                        "last_status": payload.get("last_status"),
                        "last_run_at": payload.get("last_run_at"),
                        "job_id": payload.get("job_id"),
                        "retryable": payload.get("retryable"),
                    })
                    continue
                errors.append(
                    {"node_id": node.id, "label": _label(node), "error": str(exc)}
                )
                continue
            if result.get("duplicate"):
                skipped_duplicate += 1
            else:
                launched += 1
            if result.get("job_id"):
                job_ids.append(str(result["job_id"]))
        summary = {
            "launched": launched,
            "skipped": (
                skipped_done + skipped_duplicate + len(blocked)
                + len(already_executed)
            ),
            "skipped_already_done": skipped_done,
            "skipped_duplicate": skipped_duplicate,
            "skipped_unauthorized": len(blocked),
            "skipped_already_executed": len(already_executed),
            "unauthorized": blocked,
            "already_executed": already_executed,
            "job_ids": job_ids,
            "errors": errors,
            "stopped": stopped,
        }
        self._record(
            sketch_id,
            f"{title} — " + ("stopped" if stopped else "finished"),
            detail=(
                f"Launched {launched} job(s); skipped "
                f"{summary['skipped']} ({skipped_done} already done, "
                f"{skipped_duplicate} already running, "
                f"{len(blocked)} not authorized, "
                f"{len(already_executed)} already executed); "
                f"{len(errors)} error(s)."
            ),
            meta={"command": command, **summary},
            status="failed" if errors and not stopped else "done",
        )
        return summary

    def geocode_all(
        self, sketch_id: UUID, user_id: UUID
    ) -> Dict[str, Any]:
        """Geocode every Location lacking latitude/longitude.

        Args:
            sketch_id: Sketch whose addresses are geocoded.
            user_id: Requesting user (update permission required).

        Returns:
            Summary with launched/skipped counts and job ids.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        self._clear_stop(sketch_id)
        graph = self._get_graph(sketch_id)
        targets: List[GraphNode] = []
        skipped_done = 0
        for node in graph.nodes:
            if _canonical_type(node.nodeType) != "location":
                continue
            if _location_geocoded(_props(node)):
                skipped_done += 1
            else:
                targets.append(node)
        return self._batch_launch(
            sketch_id,
            user_id,
            GEOCODE_ENRICHER,
            targets,
            skipped_done,
            "geocode_all",
            "Geocode all addresses",
            graph=graph,
        )

    def imagery_all(
        self, sketch_id: UUID, user_id: UUID
    ) -> Dict[str, Any]:
        """Capture map imagery for every street-address Location.

        Locations that already carry all three imagery kinds
        (satellite, map, street view) are skipped; the imagery
        enricher geocodes first when coordinates are missing.

        Args:
            sketch_id: Sketch whose addresses get imagery.
            user_id: Requesting user (update permission required).

        Returns:
            Summary with launched/skipped counts and job ids.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        self._clear_stop(sketch_id)
        graph = self._get_graph(sketch_id)
        nodes_by_id = {n.id: n for n in graph.nodes if n.id}
        targets: List[GraphNode] = []
        skipped_done = 0
        skipped_no_address = 0
        for node in graph.nodes:
            if _canonical_type(node.nodeType) != "location":
                continue
            props = _props(node)
            if not str(props.get("address") or "").strip():
                skipped_no_address += 1
                continue
            kinds = _location_imagery_kinds(node, graph.edges, nodes_by_id)
            if set(IMAGERY_KINDS) <= kinds:
                skipped_done += 1
            else:
                targets.append(node)
        summary = self._batch_launch(
            sketch_id,
            user_id,
            IMAGERY_ENRICHER,
            targets,
            skipped_done,
            "imagery_all",
            "Capture map imagery for all addresses",
            graph=graph,
        )
        summary["skipped_no_address"] = skipped_no_address
        summary["skipped"] = int(summary["skipped"]) + skipped_no_address
        return summary

    def repair_names(
        self, sketch_id: UUID, user_id: UUID
    ) -> Dict[str, Any]:
        """Backfill-repair defective person name fields sketch-wide.

        Scans every person node for the initial+surname defect
        (``last_name="L Johnson"``), splits the glued middle
        initial into ``middle_initial``/``middle_name``, rebuilds
        the full name, and preserves the original form as an
        alias with a ``name_repair`` provenance note. Idempotent:
        a second run repairs nothing. Label follows the repair
        when it equaled the defective full name.

        Args:
            sketch_id: Sketch to repair.
            user_id: Requesting user (update permission required).

        Returns:
            Summary with scanned/repaired counts and per-node
            repair descriptions.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        self._clear_stop(sketch_id)
        graph = self._get_graph(sketch_id)
        from . import name_normalization as _nn
        from ..graph import create_graph_service

        graph_service = create_graph_service(
            sketch_id=str(sketch_id), enable_batching=False
        )
        scanned = 0
        repaired_nodes: List[Dict[str, Any]] = []
        errors: List[Dict[str, Any]] = []
        stopped = False
        for node in graph.nodes:
            if not _is_person_node(node):
                continue
            if self._stop_requested(sketch_id):
                stopped = True
                break
            scanned += 1
            props = _props(node)
            repaired, repairs = _nn.normalize_person_name_fields(props)
            if not repairs:
                continue
            updates = {
                key: repaired[key]
                for key in (
                    "full_name", "first_name", "middle_name",
                    "middle_initial", "last_name", "aliases",
                    "name_repair",
                )
                if key in repaired
            }
            try:
                graph_service.update_node(
                    element_id=node.id,
                    updates={"nodeProperties": updates},
                )
                repaired_nodes.append({
                    "node_id": node.id,
                    "node_uuid": node.uuid,
                    "label": _label(node),
                    "repairs": repairs,
                })
                self._record(
                    sketch_id,
                    f"Name repaired: {_label(node)}",
                    detail="; ".join(repairs),
                    meta={
                        "command": "repair_names",
                        "node_id": node.id,
                        "node_uuid": node.uuid,
                    },
                    status="done",
                )
            except Exception as exc:  # noqa: BLE001 - per-node failure
                errors.append({
                    "node_id": node.id,
                    "label": _label(node),
                    "error": str(exc),
                })
        summary = {
            "scanned": scanned,
            "repaired": len(repaired_nodes),
            "repaired_nodes": repaired_nodes,
            "errors": errors,
            "stopped": stopped,
        }
        self._record(
            sketch_id,
            "Repair person names — "
            + ("stopped" if stopped else "finished"),
            detail=(
                f"Scanned {scanned} people; repaired "
                f"{len(repaired_nodes)} name(s); "
                f"{len(errors)} error(s)."
            ),
            meta={"command": "repair_names", **summary},
            status="failed" if errors and not stopped else "done",
        )
        return summary

    def derive_name_variants(
        self, sketch_id: UUID, user_id: UUID
    ) -> Dict[str, Any]:
        """Backfill surname variants from marriage/divorce evidence.

        Track J3 + K5: scans in-graph marriage-license and
        dissolution/marriage case evidence and adds the
        surname variants it supports (subject applicant under
        another surname, spouse surname as inferred variant,
        subject party entry under another surname), each with
        its citation; Individuals carrying ``maiden_name``
        derive that surname as a variant too. New variants
        re-eligible name-searching
        enrichers for those subjects. Idempotent: variants
        already on a node are never re-added, and seeded
        variants are never removed. Nothing is invented —
        no matching record entry, no variant.

        Args:
            sketch_id: Sketch to scan.
            user_id: Requesting user (update permission required).

        Returns:
            Summary with scanned/updated counts and the
            per-person derivations (surname, source, citation).
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        self._clear_stop(sketch_id)
        graph = self._get_graph(sketch_id)
        from .name_variant_backfill import derive_variants
        from .run_ledger import surname_variants_of

        node_by_id = {n.id: n for n in graph.nodes if n.id}
        phasing_nodes: Dict[str, Dict[str, Any]] = {
            n.uuid: {
                "label": n.nodeLabel or "",
                "type": _canonical_type(n.nodeType),
                "props": _props(n),
            }
            for n in graph.nodes if n.uuid
        }
        phasing_edges: List[Dict[str, Any]] = []
        for edge in graph.edges:
            src = node_by_id.get(edge.source)
            tgt = node_by_id.get(edge.target)
            if src is None or tgt is None or not src.uuid or not tgt.uuid:
                continue
            phasing_edges.append({
                "source": src.uuid,
                "target": tgt.uuid,
                "label": (edge.label or "").upper(),
                "props": {},
            })
        derived = derive_variants(phasing_nodes, phasing_edges)
        graph_service = self._writable_graph_service(sketch_id)
        updated_people: List[Dict[str, Any]] = []
        errors: List[Dict[str, Any]] = []
        stopped = False
        node_by_uuid = {n.uuid: n for n in graph.nodes if n.uuid}
        for uuid_, variants in sorted(derived.items()):
            node = node_by_uuid.get(uuid_)
            if node is None:
                continue
            if self._stop_requested(sketch_id):
                stopped = True
                break
            props = _props(node)
            # Track K: apply through the shared variant writer so
            # name_variants, alternate_surnames, and the
            # seed_anchors mirror stay consistent (the pre-K
            # writer skipped seed_anchors).
            from .name_variants import apply_variants_to_props

            updated_props, _added = apply_variants_to_props(props, variants)
            updates = {
                "name_variants": json.dumps(
                    updated_props.get("name_variants") or []
                ),
                "alternate_surnames": (
                    updated_props.get("alternate_surnames") or []
                ),
                "seed_anchors": json.dumps(
                    updated_props.get("seed_anchors") or {}
                ),
            }
            if updated_props.get("aliases"):
                updates["aliases"] = updated_props["aliases"]
            try:
                graph_service.update_node(
                    element_id=node.id,
                    updates={"nodeProperties": updates},
                )
                updated_people.append({
                    "node_id": node.id,
                    "node_uuid": uuid_,
                    "label": _label(node),
                    "variants_added": variants,
                })
                self._record(
                    sketch_id,
                    f"Surname variant(s) derived: {_label(node)}",
                    detail="; ".join(
                        f"{v['surname']} ({v['source']}"
                        f"{', inferred' if v.get('inferred') else ''})"
                        for v in variants
                    ),
                    meta={
                        "command": "derive_name_variants",
                        "node_id": node.id,
                        "node_uuid": uuid_,
                        "variants_added": variants,
                    },
                    status="done",
                )
            except Exception as exc:  # noqa: BLE001 - per-node failure
                errors.append({
                    "node_id": node.id,
                    "label": _label(node),
                    "error": str(exc),
                })
        scanned = sum(
            1 for n in phasing_nodes.values()
            if n["type"] == "individual"
        )
        summary = {
            "scanned": scanned,
            "updated": len(updated_people),
            "updated_people": updated_people,
            "errors": errors,
            "stopped": stopped,
        }
        self._record(
            sketch_id,
            "Derive surname variants — "
            + ("stopped" if stopped else "finished"),
            detail=(
                f"Scanned {scanned} people; derived variants for "
                f"{len(updated_people)}; {len(errors)} error(s). "
                "Name-searching enrichers are re-eligible for "
                "updated subjects."
            ),
            meta={"command": "derive_name_variants", **summary},
            status="failed" if errors and not stopped else "done",
        )
        return summary

    def _writable_graph_service(self, sketch_id: UUID) -> Any:
        """Graph service for command writes (factory seam for tests)."""
        if self._graph_service_factory is not None:
            try:
                return self._graph_service_factory(
                    sketch_id=str(sketch_id), enable_batching=False
                )
            except TypeError:
                return self._graph_service_factory(sketch_id=str(sketch_id))
        from ..graph import create_graph_service

        return create_graph_service(
            sketch_id=str(sketch_id), enable_batching=False
        )

    def dedup_partials(
        self, sketch_id: UUID, user_id: UUID, dry_run: bool = True
    ) -> Dict[str, Any]:
        """Reconcile partial data sketch-wide (Track I4).

        Fuller values absorb lesser ones: partial addresses /
        phones / emails matching known fulls become evidence on
        the full node (never a second node), equivalent full
        forms merge, partials completable from known data are
        completed in place, and affected people's properties
        are resynced from the reconciled graph. Ambiguous
        partials (consistent with two different fulls) are
        reported, never merged by guessing. Person merges are
        untouched — this pass only merges representations of
        the same identifier or address, soft-deleting lesser
        nodes with their evidence retained on the fuller node.

        Args:
            sketch_id: Sketch to reconcile.
            user_id: Requesting user (update permission required).
            dry_run: Plan only; write nothing. Defaults True so
                the investigator sees the plan before applying.

        Returns:
            Summary with per-kind action counts, applied action
            records (capped), ambiguous partials, property-sync
            totals, and warnings.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        self._clear_stop(sketch_id)
        self._record(
            sketch_id,
            "Deduplicate partial data — "
            + ("dry run started" if dry_run else "started"),
            detail=(
                "Fuller addresses/phones/emails absorb masked or "
                "duplicate lesser forms as evidence; ambiguous "
                "partials are reported, never guessed."
            ),
            meta={"command": "dedup_partials", "dry_run": dry_run},
            status="running",
        )
        from .partial_reconciliation import reconcile_sketch

        result = reconcile_sketch(
            self._writable_graph_service(sketch_id),
            dry_run=dry_run,
            session=self._db,
            sketch_id=sketch_id,
            actor="sketch_command",
        )
        by_kind: Dict[str, int] = {}
        for action in result.get("applied") or []:
            if action.get("applied") or (dry_run and action.get("simulated")):
                by_kind[action.get("kind")] = by_kind.get(action.get("kind"), 0) + 1
        summary = {
            "dry_run": dry_run,
            "actions_planned": result.get("actions_planned", 0),
            "actions_applied": result.get("actions_applied", 0),
            "actions_by_kind": by_kind,
            "ambiguous": (result.get("ambiguous") or [])[:50],
            "ambiguous_count": len(result.get("ambiguous") or []),
            "actions": [
                {
                    k: v for k, v in action.items()
                    if k not in ("lesser_snapshot", "record")
                }
                for action in (result.get("applied") or [])[:100]
            ],
            "property_sync": {
                k: v for k, v in (result.get("property_sync") or {}).items()
                if k != "results"
            },
            "warnings": result.get("warnings") or [],
        }
        if not dry_run:
            try:
                from ..enums import AuditActorType
                from .audit_service import create_audit_service

                create_audit_service(self._db).record(
                    action="partial_dedup",
                    actor_type=AuditActorType.INVESTIGATOR,
                    actor_id=user_id,
                    sketch_id=sketch_id,
                    target_type="sketch",
                    target_id=str(sketch_id),
                    details={
                        "actions_applied": summary["actions_applied"],
                        "actions_by_kind": by_kind,
                        "ambiguous_count": summary["ambiguous_count"],
                        "property_sync": summary["property_sync"],
                        "actions": summary["actions"],
                    },
                )
            except Exception as exc:  # noqa: BLE001 - audit must not sink the command
                logger.warning("partial_dedup audit failed: %s", exc)
        self._record(
            sketch_id,
            "Deduplicate partial data — "
            + ("dry run finished" if dry_run else "finished"),
            detail=(
                f"{summary['actions_applied']} action(s) "
                + ("planned" if dry_run else "applied")
                + f", {summary['ambiguous_count']} ambiguous partial(s) "
                "left for review, "
                f"{summary['property_sync'].get('people_changed', 0)} "
                "person propertie(s) resynced."
            ),
            meta={"command": "dedup_partials", **{
                k: summary[k]
                for k in ("dry_run", "actions_planned", "actions_applied",
                          "actions_by_kind", "ambiguous_count")
            }},
            status="done",
        )
        return summary

    def resync_properties(
        self, sketch_id: UUID, user_id: UUID, dry_run: bool = False
    ) -> Dict[str, Any]:
        """Recompute every person's derived props from the graph.

        Refreshes current/past addresses (by residence period),
        phones, emails, usernames, and name variants from
        linked nodes and observations. Investigator-seeded
        identity values are never overwritten; disagreements
        surface as seed_conflicts with the derived value in
        ``derived_*`` props. No nodes are merged or deleted —
        use dedup_partials for that.

        Args:
            sketch_id: Sketch to resync.
            user_id: Requesting user (update permission required).
            dry_run: Compute changes without writing.

        Returns:
            Summary with people checked/changed, seed-conflict
            count, per-person changed fields, and errors.
        """
        self._get_sketch_with_permission(sketch_id, user_id, ["update"])
        self._clear_stop(sketch_id)
        self._record(
            sketch_id,
            "Resync person properties — started",
            detail=(
                "Recomputing current/past addresses, phones, "
                "emails, usernames, and name variants from the "
                "graph. Seeded identity values are protected."
            ),
            meta={"command": "resync_properties", "dry_run": dry_run},
            status="running",
        )
        from .property_sync import sync_sketch_properties

        result = sync_sketch_properties(
            self._writable_graph_service(sketch_id),
            actor="sketch_command",
            dry_run=dry_run,
        )
        summary = {
            "dry_run": dry_run,
            "people_checked": result.get("people_checked", 0),
            "people_changed": result.get("people_changed", 0),
            "seed_conflicts": result.get("seed_conflicts", 0),
            "changes": [
                {
                    "person_uuid": r.get("person_uuid"),
                    "person_label": r.get("person_label"),
                    "changed_fields": r.get("changed_fields"),
                    "seed_conflicts": len(r.get("seed_conflicts") or []),
                }
                for r in (result.get("results") or [])
                if r.get("changed_fields")
            ][:100],
            "errors": result.get("errors") or [],
        }
        self._record(
            sketch_id,
            "Resync person properties — finished",
            detail=(
                f"Checked {summary['people_checked']} people: "
                f"{summary['people_changed']} updated, "
                f"{summary['seed_conflicts']} seed conflict(s) "
                "surfaced for review."
            ),
            meta={"command": "resync_properties", **{
                k: summary[k]
                for k in ("dry_run", "people_checked", "people_changed",
                          "seed_conflicts")
            }},
            status="done",
        )
        return summary

    def build_export(
        self, sketch_id: UUID, user_id: UUID
    ) -> Dict[str, Any]:
        """Build the structured sketch export (backlog T74).

        Args:
            sketch_id: Sketch to export.
            user_id: Requesting user (read permission required).

        Returns:
            Export dict: generated_at, sketch/investigation ids,
            per-type entity buckets with key fields + provenance,
            and the relationships list.
        """
        sketch = self._get_sketch_with_permission(sketch_id, user_id, ["read"])
        graph = self._get_graph(sketch_id)
        nodes_by_id = {n.id: n for n in graph.nodes if n.id}
        entities: Dict[str, List[Dict[str, Any]]] = {
            bucket: [] for bucket in _EXPORT_BUCKET_ORDER
        }
        for node in graph.nodes:
            bucket = _EXPORT_BUCKETS.get(_canonical_type(node.nodeType), "other")
            entities[bucket].append(_entity_row(node))
        for rows in entities.values():
            rows.sort(key=lambda r: str(r.get("label") or "").lower())
        relationships = [
            _relationship_row(edge, nodes_by_id) for edge in graph.edges
        ]
        relationships.sort(
            key=lambda r: (
                str(r.get("label") or ""),
                str(r.get("source_label") or ""),
                str(r.get("target_label") or ""),
            )
        )
        export = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "sketch_id": str(sketch_id),
            "investigation_id": str(sketch.investigation_id),
            "counts": {
                bucket: len(rows) for bucket, rows in entities.items()
            }
            | {"relationships": len(relationships)},
            "entities": entities,
            "relationships": relationships,
        }
        self._record(
            sketch_id,
            "Sketch data exported",
            detail=(
                f"{len(graph.nodes)} entities and "
                f"{len(relationships)} relationships exported."
            ),
            meta={"command": "export", "counts": export["counts"]},
            status="done",
        )
        return export

    def export_csv_zip(
        self, sketch_id: UUID, user_id: UUID
    ) -> Tuple[bytes, str]:
        """Build the CSV export archive (one CSV per entity type).

        Args:
            sketch_id: Sketch to export.
            user_id: Requesting user (read permission required).

        Returns:
            (zip_bytes, filename) with per-type CSVs,
            relationships.csv, and manifest.json.
        """
        export = self.build_export(sketch_id, user_id)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        filename = f"flowsint-export-{sketch_id}-{stamp}.zip"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            manifest = {
                "generated_at": export["generated_at"],
                "sketch_id": export["sketch_id"],
                "investigation_id": export["investigation_id"],
                "counts": export["counts"],
            }
            archive.writestr("manifest.json", json.dumps(manifest, indent=2))
            for bucket in _EXPORT_BUCKET_ORDER:
                rows = export["entities"].get(bucket) or []
                archive.writestr(f"{bucket}.csv", _csv_bytes(rows))
            archive.writestr(
                "relationships.csv", _csv_bytes(export["relationships"])
            )
        return buffer.getvalue(), filename

    def export_json_filename(self, sketch_id: UUID) -> str:
        """Timestamped filename for the JSON export download."""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        return f"flowsint-export-{sketch_id}-{stamp}.json"


def create_sketch_commands_service(db: Session) -> SketchCommandsService:
    """Build a SketchCommandsService with its repositories.

    Args:
        db: SQLAlchemy session.

    Returns:
        Configured SketchCommandsService.
    """
    return SketchCommandsService(
        db,
        SketchRepository(db),
        InvestigationRepository(db),
        MergeCandidateRepository(db),
    )
