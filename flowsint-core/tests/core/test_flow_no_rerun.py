"""No-rerun rule in flow execution (Track H1, 2026-12-07).

Executed (enricher, target) pairs are skipped with reason
``already_executed`` — never partial failures — cache hits
create no new execution record, and a pair executed earlier in
the same flow run settles for later steps.
"""
import uuid

import pytest
from flowsint_enrichers import load_all_enrichers

from flowsint_core.core.orchestrator import FlowOrchestrator
from flowsint_core.core.services.flow_execution_service import (
    filter_items_by_uuids,
    is_already_executed_skip,
    uuids_from_items,
)
from flowsint_core.core.services.run_ledger import (
    STATE_EXECUTED,
    LedgerEntry,
)
from flowsint_core.core.types import FlowBranch, FlowStep

load_all_enrichers()

PERSON = "11111111-1111-1111-1111-111111111111"
OTHER = "44444444-4444-4444-4444-444444444444"


class FakeRecorder:
    """Records orchestrator hook calls for assertions."""

    def __init__(self):
        self.started = []
        self.started_inputs = []
        self.finished = []
        self.failed = []
        self.skipped = []
        self.skipped_summaries = []
        self.cache_hits = []

    def should_stop(self):
        return False

    def step_started(self, branch_id, branch_name, node_id, enricher_name,
                     depth, inputs, skipped_inputs=None,
                     max_step_inputs=None, **kwargs):
        self.started.append(enricher_name)
        self.started_inputs.append(inputs)
        return uuid.uuid4()

    def step_finished(self, step_id, outputs, enricher=None, cache_hit=False):
        self.finished.append(enricher)
        return 0

    def step_failed(self, step_id, error):
        self.failed.append(error)

    def step_skipped(self, branch_id, branch_name, node_id, enricher_name,
                     depth, reason, **kwargs):
        self.skipped.append((enricher_name, reason))
        self.skipped_summaries.append(kwargs.get("condition_summary"))

    def step_cache_hit(self, branch_id, branch_name, node_id,
                       enricher_name, depth, inputs, outputs, **kwargs):
        self.cache_hits.append(enricher_name)
        return 0

    def condition_evaluated(self, **kwargs):
        pass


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


def _branch(branch_id="branch-0", second_node="email_to_domain-2"):
    return FlowBranch(
        id=branch_id,
        name=branch_id,
        steps=[
            _step("Email-1", "type", 0),
            _step(second_node, "enricher", 1),
            _step("domain_to_root_domain-3", "enricher", 2),
        ],
    )


def _entry(enricher, target, status="succeeded"):
    return LedgerEntry(
        enricher=enricher,
        target_uuid=target,
        state=STATE_EXECUTED,
        last_status=status,
        last_run_at="2026-12-01T10:05:00+00:00",
        last_job_id="job-1",
        run_count=1,
    )


@pytest.fixture
def make_orch(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def _make(branches, ledger=None):
        recorder = FakeRecorder()
        orch = FlowOrchestrator(
            sketch_id=str(uuid.uuid4()),
            scan_id=str(uuid.uuid4()),
            enricher_branches=branches,
            step_recorder=recorder,
        )
        orch._ledger_cache = (ledger or {}, {})
        return orch, recorder

    return _make


def test_executed_step_skipped_with_reason(make_orch):
    ledger = {("email_to_domain", PERSON): _entry("email_to_domain", PERSON)}
    orch, recorder = make_orch([_branch()], ledger=ledger)
    results = orch.scan(values=[{"uuid": PERSON, "email": "a@b.example.com"}])

    assert recorder.started == []
    assert recorder.skipped[0][0] == "email_to_domain"
    summary = recorder.skipped_summaries[0]
    assert summary["skip_reason"] == "already_executed"
    assert summary["executed"][0]["status"] == "already_executed"
    # Downstream step inherits the already_executed reason.
    assert recorder.skipped[1][0] == "domain_to_root_domain"
    assert recorder.skipped_summaries[1]["skip_reason"] == "already_executed"
    statuses = [s["status"] for s in results["branches"][0]["steps"]]
    assert statuses == ["skipped", "skipped"]
    assert recorder.failed == []


def test_partial_filter_runs_kept_targets_only(make_orch):
    ledger = {("email_to_domain", PERSON): _entry("email_to_domain", PERSON)}
    orch, recorder = make_orch([_branch()], ledger=ledger)
    seen = {}

    async def fake_execute(values):
        seen["inputs"] = values
        return [{"domain": "example.com"}]

    orch.enrichers["email_to_domain-2"].execute = fake_execute
    orch.scan(values=[
        {"uuid": PERSON, "email": "a@b.example.com"},
        {"uuid": OTHER, "email": "c@d.example.com"},
    ])

    assert recorder.started == ["email_to_domain", "domain_to_root_domain"]
    kept_uuids = [item.get("uuid") for item in seen["inputs"]]
    assert kept_uuids == [OTHER]


def test_pair_executed_earlier_in_run_settles_later_step(make_orch):
    # Two branches run the same enricher on the same target
    # through different editor nodes: the second is settled by
    # the first execution within this run.
    branch_a = _branch("branch-0", "email_to_domain-2")
    branch_b = _branch("branch-1", "email_to_domain-9")
    orch, recorder = make_orch([branch_a, branch_b], ledger={})

    async def fake_execute(values):
        return [{"domain": "example.com"}]

    orch.enrichers["email_to_domain-2"].execute = fake_execute
    orch.enrichers["email_to_domain-9"].execute = fake_execute
    orch.scan(values=[{"uuid": PERSON, "email": "a@b.example.com"}])

    assert recorder.started.count("email_to_domain") == 1
    assert ("email_to_domain", recorder.skipped[0][1]) == recorder.skipped[0]
    assert "Already executed" in recorder.skipped[0][1]


def test_cache_hit_creates_no_new_step_job(make_orch):
    # Same editor node + same inputs in two branches: the
    # second is served from cache (no step_started, no job).
    branch_a = _branch("branch-0", "email_to_domain-2")
    branch_b = _branch("branch-1", "email_to_domain-2")
    orch, recorder = make_orch([branch_a, branch_b], ledger={})

    async def fake_execute(values):
        return [{"domain": "example.com"}]

    orch.enrichers["email_to_domain-2"].execute = fake_execute
    results = orch.scan(values=[{"uuid": PERSON, "email": "a@b.example.com"}])

    assert recorder.started.count("email_to_domain") == 1
    assert recorder.started.count("domain_to_root_domain") == 1
    # Both shared-prefix steps are cache-served in branch B.
    assert recorder.cache_hits == [
        "email_to_domain", "domain_to_root_domain"
    ]
    assert results["branches"][1]["steps"][0]["status"] == "completed"


def test_uuidless_inputs_resolve_by_identity(make_orch):
    # Flow entity dicts carry no uuid: the guard resolves them
    # against the sketch graph by strong identifiers.
    ledger = {("email_to_domain", PERSON): _entry("email_to_domain", PERSON)}
    orch, recorder = make_orch([_branch()], ledger=ledger)
    orch._graph_index_cache = [
        (PERSON, "individual",
         {"name": "farrah l johnson", "birth": "1975-06"}),
        (OTHER, "individual", {"name": "john roe"}),
    ]
    results = orch.scan(values=[{
        "full_name": "Farrah L Johnson",
        "birth_date": "1975-06-15",
        "email": "a@b.example.com",
    }])
    assert recorder.started == []
    assert recorder.skipped_summaries[0]["skip_reason"] == "already_executed"
    assert results["branches"][0]["steps"][0]["status"] == "skipped"


def test_ambiguous_identity_does_not_skip(make_orch):
    # Two graph nodes share the name: no unique resolution, so
    # the step executes (never a wrong-person skip).
    ledger = {("email_to_domain", PERSON): _entry("email_to_domain", PERSON)}
    orch, recorder = make_orch([_branch()], ledger=ledger)
    orch._graph_index_cache = [
        (PERSON, "individual", {"name": "jane doe"}),
        (OTHER, "individual", {"name": "jane doe"}),
    ]

    async def fake_execute(values):
        return [{"domain": "example.com"}]

    orch.enrichers["email_to_domain-2"].execute = fake_execute
    orch.scan(values=[{"full_name": "Jane Doe", "email": "a@b.example.com"}])
    assert "email_to_domain" in recorder.started


def test_uuid_extraction_and_filtering():
    items = [
        {"uuid": PERSON},
        {"node_uuid": OTHER},
        {"email": "a@b.example.com"},
        {"id": "not-a-uuid"},
        "scalar",
    ]
    assert uuids_from_items(items) == [PERSON, OTHER]
    kept = filter_items_by_uuids(items, [OTHER])
    assert {"uuid": PERSON} not in kept
    assert {"node_uuid": OTHER} in kept
    # Uuid-less items are kept (derived data, not targets).
    assert {"email": "a@b.example.com"} in kept


def test_finalize_excludes_already_executed_from_gaps():
    from types import SimpleNamespace

    from flowsint_core.core.enums import (
        FlowExecutionStatus,
        FlowStepStatus,
    )
    from flowsint_core.core.services.flow_execution_service import (
        FlowExecutionService,
    )

    def _step_row(status, summary=None):
        return SimpleNamespace(
            status=status,
            skipped_input_count=0,
            condition_summary=summary,
            created_node_count=0,
            created_edge_count=0,
            started_at=None,
            completed_at=None,
            duration_ms=None,
        )

    def _finalize(steps):
        execution = SimpleNamespace(
            id=uuid.uuid4(),
            steps=steps,
            summary=None,
            status=FlowExecutionStatus.RUNNING.value,
            error=None,
            completed_at=None,
        )
        service = FlowExecutionService.__new__(FlowExecutionService)
        service._execution_repo = SimpleNamespace(
            get_with_steps=lambda _id: execution
        )
        service._commit = lambda: None
        service._refresh = lambda _obj: None
        return service.finalize(execution.id)

    # Succeeded + already-executed skip: fully succeeded.
    done = _finalize([
        _step_row(FlowStepStatus.SUCCEEDED.value),
        _step_row(
            FlowStepStatus.SKIPPED.value,
            {"skip_reason": "already_executed"},
        ),
    ])
    assert done.status == FlowExecutionStatus.SUCCEEDED.value
    assert done.summary["already_executed_skipped_steps"] == 1

    # Succeeded + unexplained skip: partial (gap remains).
    partial = _finalize([
        _step_row(FlowStepStatus.SUCCEEDED.value),
        _step_row(FlowStepStatus.SKIPPED.value),
    ])
    assert partial.status == FlowExecutionStatus.PARTIAL.value


def test_already_executed_skip_detection():
    from types import SimpleNamespace

    from flowsint_core.core.enums import FlowStepStatus

    skipped = SimpleNamespace(
        status=FlowStepStatus.SKIPPED.value,
        condition_summary={"skip_reason": "already_executed"},
    )
    assert is_already_executed_skip(skipped)
    condition = SimpleNamespace(
        status=FlowStepStatus.SKIPPED.value,
        condition_summary={"skip_reason": "condition_no_match"},
    )
    assert not is_already_executed_skip(condition)
    succeeded = SimpleNamespace(
        status=FlowStepStatus.SUCCEEDED.value,
        condition_summary={"skip_reason": "already_executed"},
    )
    assert not is_already_executed_skip(succeeded)
