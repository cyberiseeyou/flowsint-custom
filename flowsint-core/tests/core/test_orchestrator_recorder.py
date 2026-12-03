"""Tests for FlowOrchestrator step-recorder hooks and branch behavior."""
import uuid

import pytest
from flowsint_enrichers import load_all_enrichers

from flowsint_core.core.orchestrator import FlowOrchestrator
from flowsint_core.core.types import FlowBranch, FlowStep

load_all_enrichers()


class FakeRecorder:
    """Records orchestrator hook calls for assertions."""

    def __init__(self, stopped=False, created_per_step=0):
        self.started = []
        self.started_inputs = []
        self.cap_skipped = []
        self.condition_summaries = []
        self.finished = []
        self.failed = []
        self.skipped = []
        self.skipped_summaries = []
        self.condition_steps = []
        self._stopped = stopped
        self._counter = 0
        # Created-node count reported per finished step
        # (drives if_new_nodes branch tracking).
        self.created_per_step = created_per_step

    def should_stop(self):
        return self._stopped

    def step_started(self, branch_id, branch_name, node_id, enricher_name,
                     depth, inputs, skipped_inputs=None,
                     max_step_inputs=None, **kwargs):
        self._counter += 1
        self.started.append(enricher_name)
        self.started_inputs.append(inputs)
        self.cap_skipped.append(list(skipped_inputs or []))
        self.condition_summaries.append(kwargs.get("condition_summary"))
        return uuid.uuid4()

    def step_finished(self, step_id, outputs, enricher=None, cache_hit=False):
        self.finished.append((len(outputs) if isinstance(outputs, list) else outputs,
                              cache_hit))
        return self.created_per_step

    def step_failed(self, step_id, error):
        self.failed.append(error)

    def step_skipped(self, branch_id, branch_name, node_id, enricher_name,
                     depth, reason, **kwargs):
        self.skipped.append((enricher_name, reason))
        self.skipped_summaries.append(kwargs.get("condition_summary"))

    def condition_evaluated(self, branch_id, branch_name, node_id, depth,
                            condition_summary, items_in, items_out,
                            **kwargs):
        self.condition_steps.append(
            (condition_summary.get("route"), items_in, items_out)
        )


def _step(node_id, step_type, depth):
    return FlowStep(
        nodeId=node_id,
        params={},
        type=step_type,
        inputs={},
        outputs={},
        status="pending",
        branchId="branch-0",
        depth=depth,
    )


def _email_branch():
    return FlowBranch(
        id="branch-0",
        name="Main Flow",
        steps=[
            _step("Email-1", "type", 0),
            _step("email_to_domain-2", "enricher", 1),
            _step("domain_to_root_domain-3", "enricher", 2),
        ],
    )


@pytest.fixture
def orchestrator(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    recorder = FakeRecorder()
    orch = FlowOrchestrator(
        sketch_id=str(uuid.uuid4()),
        scan_id=str(uuid.uuid4()),
        enricher_branches=[_email_branch()],
        step_recorder=recorder,
    )
    return orch, recorder


def test_recorder_hooks_fire_for_each_step(orchestrator):
    orch, recorder = orchestrator
    results = orch.scan(values=[{"email": "user@mail.example.com"}])

    assert recorder.started == ["email_to_domain", "domain_to_root_domain"]
    assert len(recorder.finished) == 2
    assert recorder.failed == []
    assert recorder.skipped == []

    branch = results["branches"][0]
    assert [s["status"] for s in branch["steps"]] == ["completed", "completed"]


def test_empty_outputs_skip_downstream_steps(orchestrator):
    orch, recorder = orchestrator

    async def empty_execute(values):
        return []

    orch.enrichers["email_to_domain-2"].execute = empty_execute
    results = orch.scan(values=[{"email": "user@mail.example.com"}])

    assert recorder.started == ["email_to_domain"]
    assert recorder.skipped == [
        ("domain_to_root_domain", "No inputs — upstream step produced nothing")
    ]
    statuses = [s["status"] for s in results["branches"][0]["steps"]]
    assert statuses == ["completed", "skipped"]


def test_step_failure_aborts_only_its_branch(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    recorder = FakeRecorder()
    branch_a = _email_branch()
    branch_b = FlowBranch(
        id="branch-1",
        name="Branch 1",
        steps=[
            _step("Email-1", "type", 0),
            _step("email_to_username-4", "enricher", 1),
        ],
    )
    orch = FlowOrchestrator(
        sketch_id=str(uuid.uuid4()),
        scan_id=str(uuid.uuid4()),
        enricher_branches=[branch_a, branch_b],
        step_recorder=recorder,
    )

    async def boom(values):
        raise RuntimeError("kaboom")

    orch.enrichers["email_to_domain-2"].execute = boom
    results = orch.scan(values=[{"email": "user@mail.example.com"}])

    assert len(recorder.failed) == 1
    assert "kaboom" in recorder.failed[0]
    assert recorder.skipped == [
        ("domain_to_root_domain", "Upstream step failed: email_to_domain")
    ]
    # The other branch still ran to completion.
    assert "email_to_username" in recorder.started
    assert results["branches"][1]["steps"][0]["status"] == "completed"


def test_stop_requested_skips_all_steps(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    recorder = FakeRecorder(stopped=True)
    orch = FlowOrchestrator(
        sketch_id=str(uuid.uuid4()),
        scan_id=str(uuid.uuid4()),
        enricher_branches=[_email_branch()],
        step_recorder=recorder,
    )
    results = orch.scan(values=[{"email": "user@mail.example.com"}])

    assert recorder.started == []
    assert [name for name, _reason in recorder.skipped] == [
        "email_to_domain",
        "domain_to_root_domain",
    ]
    assert all(
        s["status"] == "skipped" for s in results["branches"][0]["steps"]
    )
