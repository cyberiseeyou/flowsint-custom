import asyncio
import uuid
from typing import List, Optional

from celery import states
from flowsint_enrichers import ENRICHER_REGISTRY, load_all_enrichers
from sqlalchemy.orm import Session

from flowsint_core.utils import to_json_serializable

from ..core.celery import celery
from ..core.enums import EventLevel
from ..core.graph.types import node_props_dict
from ..core.logger import Logger
from ..core.models import Scan
from ..core.postgre_db import SessionLocal, get_db
from ..core.services import (
    create_enrichment_job_service,
    create_enricher_template_service,
    create_evidence_service,
    create_observation_service,
    create_vault_service,
)
from ..core.enums import ActivityKind, ActivityStatus, EnrichmentJobStatus
from ..core.template_enricher import TemplateEnricher
from ..templates.types import Template


def record_activity(*args, **kwargs):
    """Record an activity event via activity_service (fail-soft).

    Imported lazily so this task module stays loadable where the
    activity services are stubbed; recording must never break
    enrichment.
    """
    try:
        from ..core.services.activity_service import (
            record_activity as _record,
        )

        return _record(*args, **kwargs)
    except Exception:
        return None


def is_stop_requested(*args, **kwargs):
    """True when AI work was stopped on the sketch (fail-soft)."""
    try:
        from ..core.services.activity_service import (
            is_stop_requested as _check,
        )

        return bool(_check(*args, **kwargs))
    except Exception:
        return False

# Auto-discover and register all enrichers
load_all_enrichers()

db: Session = next(get_db())


def _graph_snapshot(sketch_id: str | None):
    """Snapshot node properties by uuid plus node/edge counts.

    Returns ({uuid: props}, node_count, edge_count,
    {edge_id: (src_uuid, tgt_uuid, label)}). Best-effort: a
    snapshot failure must never fail the enrichment itself.
    """
    if not sketch_id:
        return {}, 0, 0, {}
    try:
        from ..core.graph import create_graph_service

        graph = create_graph_service(
            sketch_id=sketch_id, enable_batching=False
        ).get_sketch_graph()
        snapshot = {}
        uuid_by_element = {}
        for node in graph.nodes:
            if node.uuid:
                snapshot[node.uuid] = node_props_dict(node)
                uuid_by_element[node.id] = node.uuid
        edges = {}
        for edge in graph.edges:
            src = uuid_by_element.get(edge.source)
            tgt = uuid_by_element.get(edge.target)
            edge_key = edge.uuid or edge.id
            if src and tgt and edge_key:
                edges[edge_key] = (src, tgt, (edge.label or "").upper())
        return snapshot, len(graph.nodes), len(graph.edges), edges
    except Exception as exc:
        Logger.error(sketch_id, {"message": f"Graph snapshot failed: {exc}"})
        return {}, 0, 0, {}


def _job_was_cancelled(session, task_id: str) -> bool:
    """True when the job for this celery task was cancelled pre-run."""
    try:
        from ..core.repositories import EnrichmentJobRepository

        job = EnrichmentJobRepository(session).get_by_celery_task(task_id)
        return bool(
            job is not None
            and str(getattr(job.status, "value", job.status))
            == EnrichmentJobStatus.CANCELLED.value
        )
    except Exception:
        return False


def _stamp_input_fingerprint(session, job, sketch_id, before, edges_before):
    """Record per-target input fingerprints on the job outcome.

    Fingerprints hash the anchor set the run consumed, computed
    from the pre-run snapshot (``before`` props + ``edges_before``)
    with node types/labels from the current graph. The run
    ledger compares them against today's inputs to decide
    whether a re-run is justified.
    """
    from ..core.graph import create_graph_service
    from ..core.services.run_ledger import current_fingerprint

    targets = [str(t) for t in (job.target_node_uuids or []) if t]
    if not targets or not sketch_id:
        return
    graph = create_graph_service(
        sketch_id=sketch_id, enable_batching=False
    ).get_sketch_graph()
    nodes = {}
    for node in graph.nodes:
        if not node.uuid:
            continue
        nodes[node.uuid] = {
            "label": node.nodeLabel or "",
            "type": str(node.nodeType or "").lower(),
            # Pre-run props for nodes that existed; current props
            # only as a fallback for snapshot gaps.
            "props": before.get(node.uuid) or node_props_dict(node),
        }
    edges = [
        {"source": src, "target": tgt, "label": label, "props": {}}
        for src, tgt, label in (edges_before or {}).values()
    ]
    fingerprints = {}
    summaries = {}
    for target in targets:
        if target not in nodes:
            continue
        fingerprint, summary = current_fingerprint(target, nodes, edges)
        fingerprints[target] = fingerprint
        summaries[target] = summary
    if not fingerprints:
        return
    create_enrichment_job_service(session).merge_outcome(job.id, {
        "input_fingerprint": next(iter(fingerprints.values())),
        "input_fingerprints": fingerprints,
        "input_summaries": summaries,
    })


def _finalize_job(session, task_id: str, sketch_id, owner_id,
                  enricher_name: str, results, before, counts_before,
                  outcome=None, edges_before=None):
    """Record job outcome, observations, and retrieval evidence.

    An enricher may set ``_job_outcome`` to a dict with
    ``status == "incomplete"`` when it ran cleanly but could not
    check every applicable source (prerequisite enrichers still
    needed). Incomplete jobs close via ``mark_incomplete`` instead
    of ``mark_succeeded``; graph-diff observations and retrieval
    evidence are recorded identically either way, because partial
    writes still count.

    After recording, two automatic follow-ups run (both
    best-effort): an incomplete job launches its prerequisite
    enrichers and a follow-up run of itself, and the job's graph
    delta gets an AI review (duplicate checks on new people,
    assumptions, recommended next tools).
    """
    job_service = create_enrichment_job_service(session)
    after, nodes_after, edges_after, edge_map_after = _graph_snapshot(sketch_id)
    records_returned = len(results) if isinstance(results, list) else None
    if isinstance(outcome, dict) and outcome.get("status") == "incomplete":
        job = job_service.mark_incomplete(
            task_id,
            outcome,
            records_returned=records_returned,
            nodes_after=nodes_after,
            edges_after=edges_after,
        )
    else:
        job = job_service.mark_succeeded(
            task_id,
            records_returned=records_returned,
            nodes_after=nodes_after,
            edges_after=edges_after,
        )
    if job is None or not sketch_id:
        return
    # Record the exact graph delta (created node/edge ids) so
    # lineage attribution for this run is recorded, not
    # reconstructed from timestamps and source tags.
    try:
        job_service.merge_outcome(job.id, {
            "graph_delta": {
                "created_node_ids": sorted(set(after) - set(before or {})),
                "created_edge_ids": sorted(
                    set(edge_map_after) - set(edges_before or {})
                ),
                "changed_node_ids": sorted(
                    u for u in after
                    if u in (before or {}) and after[u] != (before or {})[u]
                ),
            },
        })
    except Exception as exc:
        Logger.error(
            sketch_id, {"message": f"Graph delta recording failed: {exc}"}
        )
    # Stamp the input fingerprint the run consumed (pre-run graph
    # state) so the run ledger can tell "already ran with these
    # inputs" from "new inputs justify a re-run" (Mat, 2026-12-02).
    try:
        _stamp_input_fingerprint(
            session, job, sketch_id, before or {}, edges_before or {}
        )
    except Exception as exc:
        Logger.error(
            sketch_id, {"message": f"Input fingerprint failed: {exc}"}
        )
    sketch_uuid = uuid.UUID(sketch_id)
    evidence = None
    graph_changed = after != before
    if graph_changed:
        evidence = create_evidence_service(session).create_retrieval_record(
            sketch_uuid,
            job.id,
            enricher_name,
            list(job.target_labels or []),
            list(job.target_node_uuids or []),
            records_returned=records_returned,
            created_by=uuid.UUID(owner_id) if owner_id else None,
        )
    create_observation_service(session).record_graph_diff(
        sketch_uuid,
        before,
        after,
        enrichment_job_id=job.id,
        evidence_id=evidence.id if evidence else None,
    )

    # Investigator stop controls: a cancelled job (or a sketch-wide
    # stop) still records its provenance above — data already
    # collected counts — but launches no follow-up work.
    job_status = str(getattr(job.status, "value", job.status) or "")
    if job_status == EnrichmentJobStatus.CANCELLED.value:
        record_activity(
            sketch_id,
            ActivityKind.INFO,
            enricher_name,
            f"{enricher_name} was cancelled — follow-ups skipped",
            detail=(
                "The run finished after cancellation; collected data "
                "was recorded but no prerequisite workflow or AI "
                "review was launched."
            ),
            job_id=job.id,
            status=ActivityStatus.DONE,
        )
        return
    if is_stop_requested(sketch_id, db=session):
        record_activity(
            sketch_id,
            ActivityKind.INFO,
            enricher_name,
            f"{enricher_name} finished — follow-ups paused (AI stopped)",
            detail=(
                "AI work was stopped on this sketch, so the "
                "prerequisite workflow and AI review were skipped."
            ),
            job_id=job.id,
            status=ActivityStatus.DONE,
        )
        return

    # Automatic follow-ups: prerequisite workflow for incomplete
    # jobs, then AI review of the graph delta. Neither may fail
    # the job; failures are logged and recorded on the outcome.
    try:
        from ..core.services.post_enrichment_review import (
            launch_prerequisite_workflow,
            maybe_dispatch_followup,
            review_enrichment_delta,
        )

        # A finished prerequisite may complete a workflow chain.
        maybe_dispatch_followup(session, job)
        if isinstance(outcome, dict) and outcome.get("status") == "incomplete":
            workflow = launch_prerequisite_workflow(session, job, outcome)
            if workflow is None:
                job_service.merge_outcome(job.id, {
                    "workflow": {
                        "launched": False,
                        "reason": "no prerequisite chain launched "
                                  "(depth exhausted or prerequisites "
                                  "unavailable)",
                    },
                })
        review_enrichment_delta(
            session, job, before, after,
            edges_before or {}, edge_map_after,
        )
    except Exception as exc:
        Logger.error(
            sketch_id,
            {"message": f"Post-enrichment follow-up failed: {exc}"},
        )


@celery.task(name="run_enricher", bind=True)
def run_enricher(
    self,
    enricher_name: str,
    serialized_objects: List[dict],
    sketch_id: str | None,
    owner_id: Optional[str] = None,
):
    session = SessionLocal()

    try:
        scan_id = uuid.UUID(self.request.id)

        scan = Scan(
            id=scan_id,
            status=EventLevel.PENDING,
            sketch_id=uuid.UUID(sketch_id) if sketch_id else None,
        )
        session.add(scan)
        session.commit()

        before, nodes_before, edges_before, edge_map_before = _graph_snapshot(sketch_id)
        if _job_was_cancelled(session, self.request.id):
            # Revoke raced task pickup: the investigator stopped
            # this job before it started, so it never executes.
            scan.status = EventLevel.FAILED
            scan.error = "Cancelled by investigator before execution"
            session.commit()
            return {"result": "cancelled"}
        create_enrichment_job_service(session).mark_running(
            self.request.id, nodes_before=nodes_before, edges_before=edges_before
        )

        # Create vault instance if owner_id is provided
        vault = None
        if owner_id:
            try:
                vault = create_vault_service(session).for_user(uuid.UUID(owner_id))
            except Exception as e:
                Logger.error(
                    sketch_id, {"message": f"Failed to create vault: {str(e)}"}
                )

        if not ENRICHER_REGISTRY.enricher_exists(enricher_name):
            raise ValueError(f"Enricher '{enricher_name}' not found in registry")

        enricher = ENRICHER_REGISTRY.get_enricher(
            name=enricher_name,
            sketch_id=sketch_id,
            scan_id=scan_id,
            vault=vault,
        )

        # Custom-type inheritance: project derived-type entities
        # onto the enricher's base schema using the authoritative
        # type definition (the enricher base re-projects from
        # node stamps as a safety net). Fail-soft: a projection
        # error must not break the run.
        if owner_id:
            try:
                from ..core.services.type_registry_service import (
                    create_type_registry_service,
                )

                input_type = getattr(type(enricher), "InputType", None)
                input_name = (
                    input_type.__name__
                    if isinstance(input_type, type)
                    else None
                )
                serialized_objects = create_type_registry_service(
                    session
                ).project_entities_for_enricher(
                    serialized_objects,
                    input_name,
                    uuid.UUID(owner_id),
                )
            except Exception as exc:  # noqa: BLE001 - additive step
                Logger.error(
                    sketch_id,
                    {"message": f"Custom-type projection failed: {exc}"},
                )

        # Deserialize objects back into Pydantic models
        # The preprocess method in Enricher will handle these already-parsed objects
        results = asyncio.run(enricher.execute(values=serialized_objects))

        scan.status = EventLevel.COMPLETED
        scan.details = to_json_serializable(results)
        session.commit()

        try:
            _finalize_job(
                session, self.request.id, sketch_id, owner_id,
                enricher_name, results, before, (nodes_before, edges_before),
                outcome=getattr(enricher, "_job_outcome", None),
                edges_before=edge_map_before,
            )
        except Exception as exc:
            Logger.error(
                sketch_id, {"message": f"Job finalization failed: {exc}"}
            )

        return {"result": scan.details}

    except Exception as ex:
        session.rollback()
        error_logs = f"An error occurred: {str(ex)}"
        print(f"Error in task: {error_logs}")

        scan = session.query(Scan).filter(Scan.id == uuid.UUID(self.request.id)).first()
        if scan:
            scan.status = EventLevel.FAILED
            scan.error = error_logs
            session.commit()

        try:
            job_service = create_enrichment_job_service(session)
            failed_job = job_service.mark_failed(self.request.id, error_logs)
            # Partial writes before the failure still count for
            # lineage: record whatever delta the run produced.
            if failed_job is not None and sketch_id:
                after, _na, _ea, edge_map_after = _graph_snapshot(sketch_id)
                job_service.merge_outcome(failed_job.id, {
                    "graph_delta": {
                        "created_node_ids": sorted(set(after) - set(before)),
                        "created_edge_ids": sorted(
                            set(edge_map_after) - set(edge_map_before)
                        ),
                        "changed_node_ids": sorted(
                            u for u in after
                            if u in before and after[u] != before[u]
                        ),
                    },
                })
        except Exception:
            pass

        self.update_state(state=states.FAILURE)
        raise ex

    finally:
        session.close()


@celery.task(name="run_template_enricher", bind=True)
def run_template_enricher(
    self,
    template_name: str,
    serialized_objects: List[dict],
    sketch_id: str | None,
    owner_id: str,
):
    """Run an enricher defined by a YAML template stored in the database."""
    session = SessionLocal()

    try:
        scan_id = uuid.UUID(self.request.id)

        scan = Scan(
            id=scan_id,
            status=EventLevel.PENDING,
            sketch_id=uuid.UUID(sketch_id) if sketch_id else None,
        )
        session.add(scan)
        session.commit()

        before, nodes_before, edges_before, edge_map_before = _graph_snapshot(sketch_id)
        if _job_was_cancelled(session, self.request.id):
            scan.status = EventLevel.FAILED
            scan.error = "Cancelled by investigator before execution"
            session.commit()
            return {"result": "cancelled"}
        create_enrichment_job_service(session).mark_running(
            self.request.id, nodes_before=nodes_before, edges_before=edges_before
        )

        # Resolve vault for secrets
        vault = None
        try:
            vault = create_vault_service(session).for_user(uuid.UUID(owner_id))
        except Exception as e:
            Logger.error(
                sketch_id, {"message": f"Failed to create vault: {str(e)}"}
            )

        # Load template from database
        template_service = create_enricher_template_service(session)
        db_template = template_service.find_by_name(
            template_name, uuid.UUID(owner_id)
        )
        if not db_template:
            raise ValueError(
                f"Template '{template_name}' not found for user {owner_id}"
            )

        template = Template(**db_template.content)

        enricher = TemplateEnricher(
            template=template,
            sketch_id=sketch_id,
            scan_id=str(scan_id),
            vault=vault,
        )

        results = asyncio.run(enricher.execute(values=serialized_objects))

        scan.status = EventLevel.COMPLETED
        scan.details = to_json_serializable(results)
        session.commit()

        try:
            _finalize_job(
                session, self.request.id, sketch_id, owner_id,
                template_name, results, before, (nodes_before, edges_before),
                outcome=getattr(enricher, "_job_outcome", None),
                edges_before=edge_map_before,
            )
        except Exception as exc:
            Logger.error(
                sketch_id, {"message": f"Job finalization failed: {exc}"}
            )

        return {"result": scan.details}

    except Exception as ex:
        session.rollback()
        error_logs = f"An error occurred: {str(ex)}"
        print(f"Error in template task: {error_logs}")

        scan = (
            session.query(Scan)
            .filter(Scan.id == uuid.UUID(self.request.id))
            .first()
        )
        if scan:
            scan.status = EventLevel.FAILED
            scan.error = error_logs
            session.commit()

        try:
            create_enrichment_job_service(session).mark_failed(
                self.request.id, error_logs
            )
        except Exception:
            pass

        self.update_state(state=states.FAILURE)
        raise ex

    finally:
        session.close()
