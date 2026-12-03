"""Tests for the per-step flow input cap (fan-out bound)."""
import random
import uuid

import pytest
from flowsint_enrichers import load_all_enrichers

from flowsint_core.core.flow_limits import resolve_max_step_inputs
from flowsint_core.core.orchestrator import FlowOrchestrator, apply_input_cap
from flowsint_core.core.types import FlowBranch, FlowStep

load_all_enrichers()


class FakeRecorder:
    """Records orchestrator hook calls for assertions."""

    def __init__(self):
        self.started = []
        self.started_inputs = []
        self.cap_skipped = []
        self.finished = []
        self.failed = []
        self.skipped = []

    def should_stop(self):
        return False

    def step_started(self, branch_id, branch_name, node_id, enricher_name,
                     depth, inputs, skipped_inputs=None,
                     max_step_inputs=None, **kwargs):
        self.started.append(enricher_name)
        self.started_inputs.append(inputs)
        self.cap_skipped.append(list(skipped_inputs or []))
        return uuid.uuid4()

    def step_finished(self, step_id, outputs, enricher=None, cache_hit=False):
        self.finished.append(outputs)
        return 0

    def step_failed(self, step_id, error):
        self.failed.append(error)

    def step_skipped(self, branch_id, branch_name, node_id, enricher_name,
                     depth, reason, **kwargs):
        self.skipped.append((enricher_name, reason))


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


def _emails(count):
    return [{"email": f"u{i:03d}@example.com"} for i in range(count)]


def _make_orchestrator(tmp_path, monkeypatch, cap):
    monkeypatch.chdir(tmp_path)
    recorder = FakeRecorder()
    orch = FlowOrchestrator(
        sketch_id=str(uuid.uuid4()),
        scan_id=str(uuid.uuid4()),
        enricher_branches=[_email_branch()],
        step_recorder=recorder,
        max_step_inputs=cap,
    )
    return orch, recorder


# ----------------------------------------------------------
# apply_input_cap (pure function)
# ----------------------------------------------------------


def test_cap_splits_at_limit_with_label_ordering():
    items = [{"domain": f"d{i:03d}.example.com"} for i in range(250)]
    kept, skipped = apply_input_cap(items, 200)
    assert len(kept) == 200
    assert len(skipped) == 50
    assert kept[0]["domain"] == "d000.example.com"
    assert kept[-1]["domain"] == "d199.example.com"
    assert skipped[0]["domain"] == "d200.example.com"
    assert skipped[-1]["domain"] == "d249.example.com"


def test_cap_zero_is_unlimited():
    items = _emails(250)
    kept, skipped = apply_input_cap(items, 0)
    assert kept is items
    assert skipped == []


def test_cap_at_or_under_limit_preserves_order():
    items = [{"domain": "z.example.com"}, {"domain": "a.example.com"}]
    kept, skipped = apply_input_cap(items, 200)
    assert kept is items  # untouched, upstream order kept
    assert skipped == []


def test_cap_ignores_non_list_payloads():
    kept, skipped = apply_input_cap({"domain": "a.example.com"}, 1)
    assert kept == {"domain": "a.example.com"}
    assert skipped == []
    kept, skipped = apply_input_cap("example.com", 1)
    assert kept == "example.com"
    assert skipped == []


def test_cap_ordering_is_deterministic_under_shuffle():
    items = [{"domain": f"d{i:03d}.example.com"} for i in range(250)]
    shuffled = items[:]
    random.Random(42).shuffle(shuffled)
    kept_a, skipped_a = apply_input_cap(items, 200)
    kept_b, skipped_b = apply_input_cap(shuffled, 200)
    assert kept_a == kept_b
    assert skipped_a == skipped_b


def test_resolve_max_step_inputs_precedence(monkeypatch):
    monkeypatch.delenv("FLOW_MAX_STEP_INPUTS", raising=False)
    assert resolve_max_step_inputs(None) == 200
    assert resolve_max_step_inputs(5) == 5
    assert resolve_max_step_inputs(0) == 0
    assert resolve_max_step_inputs(-3) == 200  # invalid falls through

    monkeypatch.setenv("FLOW_MAX_STEP_INPUTS", "50")
    assert resolve_max_step_inputs(None) == 50
    assert resolve_max_step_inputs(5) == 5  # flow setting wins
    assert resolve_max_step_inputs(0) == 0

    monkeypatch.setenv("FLOW_MAX_STEP_INPUTS", "not-a-number")
    assert resolve_max_step_inputs(None) == 200


# ----------------------------------------------------------
# Orchestrator enforcement
# ----------------------------------------------------------


def test_orchestrator_caps_first_step_inputs(tmp_path, monkeypatch):
    orch, recorder = _make_orchestrator(tmp_path, monkeypatch, cap=200)

    async def identity(values):
        return values

    orch.enrichers["email_to_domain-2"].execute = identity
    orch.enrichers["domain_to_root_domain-3"].execute = identity

    results = orch.scan(values=_emails(250))

    # Step 1 processed 200, recorded 50 cap-skipped.
    assert len(recorder.started_inputs[0]) == 200
    assert len(recorder.cap_skipped[0]) == 50
    assert recorder.cap_skipped[0][0]["email"] == "u200@example.com"
    # Step 2 received only step 1's outputs (200) — uncapped.
    assert len(recorder.started_inputs[1]) == 200
    assert recorder.cap_skipped[1] == []
    # Both steps completed; the cap is annotated on step 1.
    steps = results["branches"][0]["steps"]
    assert [s["status"] for s in steps] == ["completed", "completed"]
    assert steps[0]["input_cap"] == {
        "cap": 200,
        "processed": 200,
        "skipped": 50,
        "reason": "input_cap",
    }
    assert "input_cap" not in steps[1]


def test_orchestrator_caps_downstream_fanout(tmp_path, monkeypatch):
    orch, recorder = _make_orchestrator(tmp_path, monkeypatch, cap=200)

    async def fanout(values):
        return [{"domain": f"d{i:03d}.example.com"} for i in range(250)]

    async def identity(values):
        return values

    orch.enrichers["email_to_domain-2"].execute = fanout
    orch.enrichers["domain_to_root_domain-3"].execute = identity

    orch.scan(values=[{"email": "user@example.com"}])

    # Step 1: 1 input, no cap. Step 2: 250 outputs capped.
    assert recorder.cap_skipped[0] == []
    assert len(recorder.started_inputs[1]) == 200
    assert len(recorder.cap_skipped[1]) == 50
    assert recorder.started_inputs[1][0]["domain"] == "d000.example.com"
    assert recorder.cap_skipped[1][-1]["domain"] == "d249.example.com"


def test_orchestrator_cap_zero_processes_everything(tmp_path, monkeypatch):
    orch, recorder = _make_orchestrator(tmp_path, monkeypatch, cap=0)

    async def identity(values):
        return values

    orch.enrichers["email_to_domain-2"].execute = identity
    orch.enrichers["domain_to_root_domain-3"].execute = identity

    orch.scan(values=_emails(250))

    assert len(recorder.started_inputs[0]) == 250
    assert recorder.cap_skipped == [[], []]


def test_orchestrator_default_cap_is_200(tmp_path, monkeypatch):
    monkeypatch.delenv("FLOW_MAX_STEP_INPUTS", raising=False)
    orch, recorder = _make_orchestrator(tmp_path, monkeypatch, cap=None)
    assert orch.max_step_inputs == 200

    async def identity(values):
        return values

    orch.enrichers["email_to_domain-2"].execute = identity
    orch.enrichers["domain_to_root_domain-3"].execute = identity

    orch.scan(values=_emails(201))
    assert len(recorder.started_inputs[0]) == 200
    assert len(recorder.cap_skipped[0]) == 1
