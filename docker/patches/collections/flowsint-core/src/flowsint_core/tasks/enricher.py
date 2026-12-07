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
    with node types/labels from the current graph. Track J3:
    when this run is a surname-variant rerun, the outcome also
    records ``rerun_reason`` ("new surname variant: X") and the
    surname variants searched, computed against prior jobs'
    stamped summaries.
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
    outcome_update = {
        "input_fingerprint": next(iter(fingerprints.values())),
        "input_fingerprints": fingerprints,
        "input_summaries": summaries,
        "searched_surname_variants": {
            target: list(summary.get("surname_variants") or [])
            for target, summary in summaries.items()
        },
    }
    rerun_reasons = _variant_rerun_reasons(
        session, job, sketch_id, nodes, targets
    )
    if rerun_reasons:
        outcome_update["rerun_reasons"] = rerun_reasons
        outcome_update["rerun_reason"] = "; ".join(
            sorted(set(rerun_reasons.values()))
        )
    create_enrichment_job_service(session).merge_outcome(
        job.id, outcome_update
    )


def _variant_rerun_reasons(session, job, sketch_id, nodes, targets):
    """Per-target J3 rerun reasons vs prior jobs ({} when none).

    Builds the ledger from every OTHER job of the sketch and
    asks ``variant_reeligibility`` whether this run's pre-run
    inputs carried a surname variant no prior run of the pair
    searched. Fail-soft: any error yields {} (the fingerprints
    still stamp; the reason is provenance, not a gate).
    """
    try:
        import uuid as _uuid

        from ..core.repositories import EnrichmentJobRepository
        from ..core.services.run_ledger import (
            build_ledger,
            canonical_uuid_map,
            ledger_entry,
            variant_reeligibility,
        )

        jobs = EnrichmentJobRepository(session).get_by_sketch(
            _uuid.UUID(str(sketch_id)), limit=1000
        )
        prior = [j for j in jobs if str(getattr(j, "id", "")) != str(job.id)]
        if not prior:
            return {}
        ledger = build_ledger(prior, nodes, [])
        aliases = canonical_uuid_map(nodes)
        enricher = str(getattr(job, "enricher_name", "") or "")
        reasons = {}
        for target in targets:
            entry = ledger_entry(ledger, enricher, target, aliases)
            found = variant_reeligibility(entry, nodes)
            if found is not None:
                reasons[target] = found[1]
        return reasons
    except Exception:
        return {}


def _evidence_outcome(outcome, enricher_payload, after,
                      created_ids, changed_ids, scan_id=None):
    """Merge job outcome + enricher capture + graph stamps.

    The enricher's captured evidence (``_evidence_payload``)
    wins scalar fields; graph stamps from created/changed nodes
    (source_url, identity_verification, collected_at) fill what
    the enricher did not record explicitly. Fail-soft: a merge
    failure degrades to a plain dict update, never blocks
    evidence creation.
    """
    try:
        from ..core.services.evidence_service import (
            combine_run_outcomes,
            extract_graph_outcome,
        )

        graph_fragment = extract_graph_outcome(
            after or {}, list(created_ids or []), list(changed_ids or [])
        )
        merged = combine_run_outcomes(
            outcome if isinstance(outcome, dict) else {},
            graph_fragment,
            enricher_payload if isinstance(enricher_payload, dict) else {},
        )
    except Exception:
        merged = {}
        for fragment in (outcome, enricher_payload):
            if isinstance(fragment, dict):
                for key, value in fragment.items():
                    if value not in (None, "", []):
                        merged[key] = value
    if scan_id:
        merged.setdefault("scan_id", str(scan_id))
    return merged


def _create_run_evidence(session, sketch_id, owner_id, job,
                         enricher_name, status, records_returned,
                         created_ids, changed_ids, evidence_outcome):
    """Write the run's automatic evidence record (fail-soft).

    Returns the record, or None when evidence creation failed —
    evidence bookkeeping must never fail the enrichment itself,
    but the failure is logged loudly.
    """
    try:
        return create_evidence_service(session).create_run_evidence(
            uuid.UUID(sketch_id),
            job.id,
            enricher_name,
            list(job.target_labels or []),
            list(job.target_node_uuids or []),
            created_node_uuids=list(created_ids or []),
            changed_node_uuids=list(changed_ids or []),
            records_returned=records_returned,
            status=status,
            outcome=evidence_outcome,
            created_by=uuid.UUID(owner_id) if owner_id else None,
        )
    except Exception as exc:
        Logger.error(
            sketch_id, {"message": f"Run evidence creation failed: {exc}"}
        )
        return None


def _record_failure_evidence(session, task_id, sketch_id, owner_id,
                             enricher_name, error, before,
                             edge_map_before, enricher_payload=None,
                             scan_id=None):
    """Close a crashed run: failed job + delta + attempt evidence.

    Partial graph writes before the failure still count for
    lineage, and the attempt evidence records the error plus
    the sources tried (from the enricher capture and graph
    stamps) so a crash is distinguishable from a no-findings
    run. Best-effort throughout; returns the failed job.
    """
    try:
        job_service = create_enrichment_job_service(session)
        failed_job = job_service.mark_failed(task_id, error)
        if failed_job is None or not sketch_id:
            return failed_job
        after, _na, _ea, edge_map_after = _graph_snapshot(sketch_id)
        created_ids = sorted(set(after) - set(before or {}))
        changed_ids = sorted(
            u for u in after
            if u in (before or {}) and after[u] != (before or {})[u]
        )
        try:
            job_service.merge_outcome(failed_job.id, {
                "graph_delta": {
                    "created_node_ids": created_ids,
                    "created_edge_ids": sorted(
                        set(edge_map_after) - set(edge_map_before or {})
                    ),
                    "changed_node_ids": changed_ids,
                },
            })
        except Exception:
            pass
        evidence_outcome = _evidence_outcome(
            {"status": "failed", "error": error},
            enricher_payload,
            after,
            created_ids,
            changed_ids,
            scan_id=scan_id,
        )
        evidence = _create_run_evidence(
            session, sketch_id, owner_id, failed_job, enricher_name,
            "failed", None, created_ids, changed_ids, evidence_outcome,
        )
        try:
            create_observation_service(session).record_graph_diff(
                uuid.UUID(sketch_id),
                before or {},
                after,
                enrichment_job_id=failed_job.id,
                evidence_id=evidence.id if evidence else None,
            )
        except Exception:
            pass
        return failed_job
    except Exception:
        return None


def _record_cancelled_attempt(session, task_id, sketch_id, owner_id,
                              enricher_name, scan_id=None):
    """Record attempt evidence for a job cancelled before it ran."""
    try:
        from ..core.repositories import EnrichmentJobRepository

        job = EnrichmentJobRepository(session).get_by_celery_task(task_id)
        if job is None or not sketch_id:
            return
        _create_run_evidence(
            session, sketch_id, owner_id, job, enricher_name,
            "cancelled", 0, [], [],
            {
                "reason": "Cancelled by investigator before execution",
                "sources_checked": [],
                "sources_unchecked": [],
                "scan_id": str(scan_id) if scan_id else None,
            },
        )
    except Exception as exc:
        Logger.error(
            sketch_id,
            {"message": f"Cancelled-attempt evidence failed: {exc}"},
        )


def _finalize_job(session, task_id: str, sketch_id, owner_id,
                  enricher_name: str, results, before, counts_before,
                  outcome=None, edges_before=None,
                  enricher_payload=None, scan_id=None):
    """Record job outcome, observations, and run evidence.

    An enricher may set ``_job_outcome`` to a dict with
    ``status == "incomplete"`` when it ran cleanly but could not
    check every applicable source (prerequisite enrichers still
    needed), or ``status == "failed"`` when ``execute()`` caught
    a crash. Incomplete jobs close via ``mark_incomplete``,
    failed jobs via ``mark_failed`` (investigator-retryable);
    anything else closes via ``mark_succeeded``.

    Run evidence is written for EVERY terminal outcome —
    including no-match runs that changed nothing — linking the
    targets, the nodes the run created, and the nodes it
    updated, with the source URLs, gate scorecard, and sources
    checked/unchecked the run captured.

    After recording, automatic follow-ups run (best-effort):
    under the no-rerun rule (Track H1) an incomplete job
    launches nothing — its suggested prerequisites surface as
    next steps and the pair stays settled — and the job's graph
    delta gets an AI review (duplicate checks on new people,
    assumptions, recommended next tools). Failed jobs launch
    no follow-ups.
    """
    job_service = create_enrichment_job_service(session)
    after, nodes_after, edges_after, edge_map_after = _graph_snapshot(sketch_id)
    records_returned = len(results) if isinstance(results, list) else None
    created_ids = sorted(set(after) - set(before or {}))
    created_edge_ids = sorted(set(edge_map_after) - set(edges_before or {}))
    changed_ids = sorted(
        u for u in after
        if u in (before or {}) and after[u] != (before or {})[u]
    )
    outcome_status = (
        outcome.get("status") if isinstance(outcome, dict) else None
    )
    if outcome_status == "failed":
        error_text = str(
            outcome.get("error")
            or outcome.get("reason")
            or f"enricher {enricher_name} failed"
        )
        job = job_service.mark_failed(task_id, error_text)
    elif outcome_status == "incomplete":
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
        # Direct-fetch audit (Track I1): a succeeded outcome
        # carrying direct_fetch keys merges them onto the job so
        # the run records direct_fetch=true + url.
        if job is not None and isinstance(outcome, dict) and outcome.get("direct_fetch"):
            try:
                job_service.merge_outcome(job.id, {
                    "direct_fetch": True,
                    "direct_url": outcome.get("direct_url"),
                    "direct_fetch_events": outcome.get("direct_fetch_events") or [],
                })
            except Exception as exc:
                Logger.error(
                    sketch_id,
                    {"message": f"Direct-fetch outcome merge failed: {exc}"},
                )
    if job is None or not sketch_id:
        return
    # Record the exact graph delta (created node/edge ids) so
    # lineage attribution for this run is recorded, not
    # reconstructed from timestamps and source tags.
    try:
        job_service.merge_outcome(job.id, {
            "graph_delta": {
                "created_node_ids": created_ids,
                "created_edge_ids": created_edge_ids,
                "changed_node_ids": changed_ids,
            },
        })
    except Exception as exc:
        Logger.error(
            sketch_id, {"message": f"Graph delta recording failed: {exc}"}
        )
    # Stamp the input fingerprint the run consumed (pre-run graph
    # state) as provenance. Since Track H1 fingerprints never
    # re-eligible a pair — executed is executed.
    try:
        _stamp_input_fingerprint(
            session, job, sketch_id, before or {}, edges_before or {}
        )
    except Exception as exc:
        Logger.error(
            sketch_id, {"message": f"Input fingerprint failed: {exc}"}
        )
    sketch_uuid = uuid.UUID(sketch_id)
    job_status = str(getattr(job.status, "value", job.status) or "")
    evidence_outcome = _evidence_outcome(
        outcome, enricher_payload, after, created_ids, changed_ids,
        scan_id=scan_id,
    )
    evidence = _create_run_evidence(
        session, sketch_id, owner_id, job, enricher_name,
        job_status or "succeeded", records_returned,
        created_ids, changed_ids, evidence_outcome,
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
    if job_status == EnrichmentJobStatus.FAILED.value:
        # Attempt evidence + delta are recorded above; a crashed
        # run launches no AI review or prerequisite work. The
        # pair is settled and investigator-retryable.
        return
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

    # Automatic follow-ups (Track H1): no prerequisite chains
    # launch and no follow-up re-runs dispatch — the pair is
    # settled. Incomplete jobs record the no-launch outcome;
    # legacy queued follow-ups are cancelled; then the AI
    # reviews the graph delta. None of this may fail the job.
    try:
        from ..core.services.post_enrichment_review import (
            launch_prerequisite_workflow,
            maybe_dispatch_followup,
            review_enrichment_delta,
        )

        # Cancel any legacy pre-H1 follow-up awaiting this job.
        maybe_dispatch_followup(session, job)
        if isinstance(outcome, dict) and outcome.get("status") == "incomplete":
            launch_prerequisite_workflow(session, job, outcome)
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
    before: dict = {}
    edge_map_before: dict = {}
    enricher = None
    scan_id = None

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
            _record_cancelled_attempt(
                session, self.request.id, sketch_id, owner_id,
                enricher_name, scan_id=scan_id,
            )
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

        outcome = getattr(enricher, "_job_outcome", None)
        if isinstance(outcome, dict) and outcome.get("status") == "failed":
            # execute() caught a crash: the scan failed too, and
            # _finalize_job closes the job FAILED with attempt
            # evidence (never a silent succeeded close).
            scan.status = EventLevel.FAILED
            scan.error = str(outcome.get("error") or "Enricher failed")
        else:
            scan.status = EventLevel.COMPLETED
        scan.details = to_json_serializable(results)
        session.commit()

        try:
            _finalize_job(
                session, self.request.id, sketch_id, owner_id,
                enricher_name, results, before, (nodes_before, edges_before),
                outcome=outcome,
                edges_before=edge_map_before,
                enricher_payload=getattr(enricher, "_evidence_payload", None),
                scan_id=scan_id,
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

        # Failed job + partial delta + attempt evidence (error
        # and sources tried), so the crash stays traceable.
        _record_failure_evidence(
            session, self.request.id, sketch_id, owner_id,
            enricher_name, error_logs, before, edge_map_before,
            enricher_payload=(
                getattr(enricher, "_evidence_payload", None)
                if enricher is not None else None
            ),
            scan_id=scan_id,
        )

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
    before: dict = {}
    edge_map_before: dict = {}
    enricher = None
    scan_id = None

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
            _record_cancelled_attempt(
                session, self.request.id, sketch_id, owner_id,
                template_name, scan_id=scan_id,
            )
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

        outcome = getattr(enricher, "_job_outcome", None)
        if isinstance(outcome, dict) and outcome.get("status") == "failed":
            scan.status = EventLevel.FAILED
            scan.error = str(outcome.get("error") or "Enricher failed")
        else:
            scan.status = EventLevel.COMPLETED
        scan.details = to_json_serializable(results)
        session.commit()

        try:
            _finalize_job(
                session, self.request.id, sketch_id, owner_id,
                template_name, results, before, (nodes_before, edges_before),
                outcome=outcome,
                edges_before=edge_map_before,
                enricher_payload=getattr(enricher, "_evidence_payload", None),
                scan_id=scan_id,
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

        # Same failure bookkeeping as registry enrichers: delta
        # plus attempt evidence, not a bare failed flag.
        _record_failure_evidence(
            session, self.request.id, sketch_id, owner_id,
            template_name, error_logs, before, edge_map_before,
            enricher_payload=(
                getattr(enricher, "_evidence_payload", None)
                if enricher is not None else None
            ),
            scan_id=scan_id,
        )

        self.update_state(state=states.FAILURE)
        raise ex

    finally:
        session.close()
