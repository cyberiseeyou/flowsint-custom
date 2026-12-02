"""Tests for flow executions, step recording, and seed flows."""
import uuid

import pytest

from flowsint_core.core.enums import EnrichmentJobStatus
from flowsint_core.core.models import (
    EnrichmentJob,
    Flow,
    FlowExecution,
    FlowStepExecution,
    Investigation,
    Profile,
    Sketch,
)
from flowsint_core.core.services.flow_execution_service import (
    FlowStepRecorder,
    create_flow_execution_service,
    summarize_items,
)
from flowsint_core.core.services.flow_seed_service import (
    SEED_FLOWS,
    build_seed_schema,
    create_flow_seed_service,
)


def _make_world(db):
    user = Profile(email="flow@test.local", hashed_password="x")
    db.add(user)
    db.commit()
    investigation = Investigation(name="Flow inv", owner_id=user.id)
    db.add(investigation)
    db.commit()
    sketch = Sketch(title="Flow sketch", investigation_id=investigation.id)
    db.add(sketch)
    db.commit()
    flow = Flow(name="Test flow", description="", category=["Domain"],
                flow_schema={"nodes": [], "edges": []})
    db.add(flow)
    db.commit()
    return user, investigation, sketch, flow


def _add_step(db, execution, index, status, created_nodes=0):
    step = FlowStepExecution(
        execution_id=execution.id,
        branch_id="branch-0",
        branch_name="Main Flow",
        node_id=f"domain_to_whois-{index}",
        enricher_name="domain_to_whois",
        step_index=index,
        depth=0,
        status=status,
        created_node_count=created_nodes,
        created_edge_count=0,
    )
    db.add(step)
    db.commit()
    return step


def test_summarize_items_bounds_and_labels():
    assert summarize_items(None) == {"count": 0, "labels": []}
    summary = summarize_items([{"domain": "a.com"}, {"domain": "b.com"}])
    assert summary["count"] == 2
    assert summary["labels"] == ["a.com", "b.com"]

    many = summarize_items([{"email": f"u{i}@x.com"} for i in range(25)])
    assert many["count"] == 25
    assert len(many["labels"]) == 10
    assert many["truncated"] is True

    single = summarize_items({"nodeLabel": "example.com"})
    assert single["count"] == 1
    assert single["labels"] == ["example.com"]


def test_finalize_derives_status_from_steps(db_session):
    user, _inv, sketch, flow = _make_world(db_session)
    service = create_flow_execution_service(db_session)

    def run_case(statuses, **finalize_kwargs):
        execution = service.create_execution(
            flow=flow,
            sketch_id=sketch.id,
            target_node_uuids=[],
            target_labels=["example.com"],
            created_by=user.id,
        )
        for i, status in enumerate(statuses):
            _add_step(db_session, execution, i, status, created_nodes=1)
        finalized = service.finalize(execution.id, **finalize_kwargs)
        return finalized

    assert run_case(["succeeded", "succeeded"]).status == "succeeded"
    assert run_case(["succeeded", "failed"]).status == "partial"
    assert run_case(["succeeded", "skipped"]).status == "partial"
    assert run_case(["succeeded", "incomplete"]).status == "partial"
    assert run_case(["failed", "skipped"]).status == "failed"
    assert run_case(["failed"], error="task blew up").status == "failed"
    assert run_case(["succeeded"], stopped=True).status == "cancelled"

    summary = run_case(["succeeded", "failed"]).summary
    assert summary["total_steps"] == 2
    assert summary["created_nodes"] == 2


def test_reap_stale_execution(db_session):
    from datetime import datetime, timedelta, timezone

    user, _inv, sketch, flow = _make_world(db_session)
    service = create_flow_execution_service(db_session)
    execution = service.create_execution(
        flow=flow,
        sketch_id=sketch.id,
        target_node_uuids=[],
        target_labels=["example.com"],
        created_by=user.id,
    )
    service.mark_running(execution.id)
    step = _add_step(db_session, execution, 0, "running")
    stale = datetime.now(timezone.utc) - timedelta(hours=2)
    step.started_at = stale
    execution.started_at = stale
    db_session.commit()

    full = service._execution_repo.get_with_steps(execution.id)
    assert service.reap_if_stale(full) is True

    db_session.refresh(execution)
    db_session.refresh(step)
    assert execution.status == "failed"
    assert "Worker interrupted" in execution.error
    assert step.status == "failed"
    assert step.duration_ms is not None

    # A fresh running execution is left alone.
    fresh = service.create_execution(
        flow=flow,
        sketch_id=sketch.id,
        target_node_uuids=[],
        target_labels=["example.com"],
        created_by=user.id,
    )
    service.mark_running(fresh.id)
    full_fresh = service._execution_repo.get_with_steps(fresh.id)
    assert service.reap_if_stale(full_fresh) is False


def test_seed_schemas_build_with_valid_chains():
    for definition in SEED_FLOWS:
        schema = build_seed_schema(definition)
        nodes = schema["nodes"]
        edges = schema["edges"]
        assert schema["seeded"] is True
        type_nodes = [n for n in nodes if n["data"]["type"] == "type"]
        assert len(type_nodes) == 1
        assert type_nodes[0]["data"]["outputs"]["type"] == definition["input_type"]

        enricher_nodes = [n for n in nodes if n["data"]["type"] == "enricher"]
        expected_steps = sum(len(chain) for chain in definition["branches"])
        assert len(enricher_nodes) == expected_steps
        assert len(edges) == expected_steps

        # Every enricher node is reachable from the type node.
        reachable = {type_nodes[0]["id"]}
        frontier = list(reachable)
        while frontier:
            current = frontier.pop()
            for edge in edges:
                if edge["source"] == current and edge["target"] not in reachable:
                    reachable.add(edge["target"])
                    frontier.append(edge["target"])
        assert reachable == {n["id"] for n in nodes}


def test_seed_flows_idempotent(db_session):
    service = create_flow_seed_service(db_session)
    first = service.seed_flows()
    assert {r["action"] for r in first} == {"created"}
    assert db_session.query(Flow).count() == len(SEED_FLOWS)

    second = service.seed_flows()
    assert {r["action"] for r in second} == {"exists"}
    assert db_session.query(Flow).count() == len(SEED_FLOWS)

    names = {f.name for f in db_session.query(Flow).all()}
    assert names == {d["name"] for d in SEED_FLOWS}


@pytest.fixture
def recorder(db_session, monkeypatch):
    user, _inv, sketch, flow = _make_world(db_session)
    service = create_flow_execution_service(db_session)
    execution = service.create_execution(
        flow=flow,
        sketch_id=sketch.id,
        target_node_uuids=[],
        target_labels=["example.com"],
        created_by=user.id,
    )
    rec = FlowStepRecorder(
        db=db_session,
        execution_id=execution.id,
        sketch_id=str(sketch.id),
        owner_id=str(user.id),
        flow_id=flow.id,
    )
    # Canned graph snapshots: before = {a}, after = {a, b} + 1 edge.
    snapshots = iter(
        [
            ({"a": {}}, 1, 0, {}),
            ({"a": {}, "b": {}}, 2, 1, {"e1": ("a", "b", "REL")}),
        ]
    )
    monkeypatch.setattr(rec, "_snapshot", lambda: next(snapshots))
    monkeypatch.setattr(
        "flowsint_core.core.services.post_enrichment_review.review_enrichment_delta",
        lambda *args, **kwargs: None,
    )
    return rec, execution, sketch


def test_recorder_step_lifecycle(recorder, db_session):
    rec, execution, _sketch = recorder
    step_id = rec.step_started(
        branch_id="branch-0",
        branch_name="Main Flow",
        node_id="domain_to_whois-123",
        enricher_name="domain_to_whois",
        depth=0,
        inputs=[{"domain": "example.com"}],
    )
    assert step_id is not None

    step = db_session.get(FlowStepExecution, step_id)
    assert step.status == "running"
    assert step.items_in == 1
    assert step.input_summary["labels"] == ["example.com"]

    job = db_session.get(EnrichmentJob, step.job_id)
    assert job.status == EnrichmentJobStatus.RUNNING
    assert job.outcome["workflow"]["flow_step"] is True
    assert job.outcome["workflow"]["flow_execution_id"] == str(execution.id)

    rec.step_finished(step_id, [{"domain": "example.com"}], enricher=None)

    db_session.refresh(step)
    assert step.status == "succeeded"
    assert step.items_out == 1
    assert step.created_node_count == 1
    assert step.created_edge_count == 1
    assert step.created_node_ids == ["b"]
    assert step.duration_ms is not None

    db_session.refresh(job)
    assert job.status == EnrichmentJobStatus.SUCCEEDED
    assert job.outcome["graph_delta"]["created_node_ids"] == ["b"]
    assert job.records_returned == 1


def test_recorder_failed_and_skipped_steps(recorder, db_session, monkeypatch):
    rec, execution, _sketch = recorder
    # Fresh snapshot pair for the failing step.
    snapshots = iter([({"a": {}}, 1, 0, {}), ({"a": {}}, 1, 0, {})])
    monkeypatch.setattr(rec, "_snapshot", lambda: next(snapshots))

    step_id = rec.step_started(
        branch_id="branch-0",
        branch_name="Main Flow",
        node_id="domain_to_dns-456",
        enricher_name="domain_to_dns",
        depth=0,
        inputs=[{"domain": "example.com"}],
    )
    rec.step_failed(step_id, "DNS exploded")

    step = db_session.get(FlowStepExecution, step_id)
    assert step.status == "failed"
    assert step.error == "DNS exploded"
    job = db_session.get(EnrichmentJob, step.job_id)
    assert job.status == EnrichmentJobStatus.FAILED

    rec.step_skipped(
        branch_id="branch-0",
        branch_name="Main Flow",
        node_id="ip_to_infos-789",
        enricher_name="ip_to_infos",
        depth=1,
        reason="Upstream step failed: domain_to_dns",
    )
    skipped = (
        db_session.query(FlowStepExecution)
        .filter_by(execution_id=execution.id, status="skipped")
        .one()
    )
    assert skipped.job_id is None
    assert skipped.step_index == 1
