"""Tests for conditional flow recipes (conditions + stable step IDs)."""
import json
import uuid

import pytest
from flowsint_enrichers import load_all_enrichers

from flowsint_core.core.flow_conditions import (
    as_items,
    evaluate_conditions,
    rebuild_like,
    validate_conditions,
)
from flowsint_core.core.flow_schema import (
    ensure_step_ids,
    validate_flow_conditions,
)
from flowsint_core.core.orchestrator import FlowOrchestrator
from flowsint_core.core.types import FlowBranch, FlowStep

load_all_enrichers()


def _verified_person(name="Verified Vera"):
    return {
        "full_name": name,
        "identity_verification": json.dumps(
            {"verified": True, "score": 0.9, "tier": "strong"}
        ),
    }


def _unverified_person(name="Unverified Uma"):
    return {
        "full_name": name,
        "identity_verification": json.dumps(
            {"verified": False, "score": 0.2, "rejects": ["name_mismatch"]}
        ),
    }


# ----------------------------------------------------------
# Condition evaluation (pure)
# ----------------------------------------------------------


def test_verified_only_filters_unverified_and_unstamped():
    items = [
        _verified_person(),
        _unverified_person(),
        {"full_name": "No Stamp Ned"},
    ]
    evaluation = evaluate_conditions([{"type": "verified_only"}], items)
    assert [i["full_name"] for i in evaluation.kept] == ["Verified Vera"]
    assert evaluation.filtered_count == 2
    assert evaluation.skip_reason is None
    result = evaluation.results[0]
    assert result.reason == "condition_unverified"
    assert result.passed_count == 1
    assert result.filtered_count == 2


def test_verified_only_all_filtered_skips_with_reason():
    evaluation = evaluate_conditions(
        [{"type": "verified_only"}], [_unverified_person()]
    )
    assert evaluation.kept == []
    assert evaluation.skip_reason == "condition_unverified"
    assert evaluation.may_run is False
    summary = evaluation.to_summary()
    assert summary["skip_reason"] == "condition_unverified"
    assert summary["filtered_count"] == 1


def test_verified_only_accepts_dict_and_object_forms():
    class Person:
        full_name = "Object Olga"
        identity_verification = {"verified": True, "score": 0.8}

    evaluation = evaluate_conditions(
        [{"type": "verified_only"}], [Person(), {"full_name": "Dict Dan"}]
    )
    assert len(evaluation.kept) == 1
    assert evaluation.kept[0].full_name == "Object Olga"


def test_if_property_exists_equals_contains_and_dotted():
    items = [
        {"email": "a@example.com", "current_address": {"city": "Terre Haute"}},
        {"email": "b@other.org", "current_address": {"city": "Brazil"}},
        {"email": "", "current_address": {}},
    ]
    exists = evaluate_conditions(
        [{"type": "if_property", "key": "email", "op": "exists"}], items
    )
    assert len(exists.kept) == 2

    equals = evaluate_conditions(
        [
            {
                "type": "if_property",
                "key": "current_address.city",
                "op": "equals",
                "value": "terre haute",
            }
        ],
        items,
    )
    assert len(equals.kept) == 1
    assert equals.results[0].reason == "condition_property"

    contains = evaluate_conditions(
        [
            {
                "type": "if_property",
                "key": "email",
                "op": "contains",
                "value": "EXAMPLE",
            }
        ],
        items,
    )
    assert len(contains.kept) == 1


def test_min_confidence_field_score_fallback_and_missing():
    items = [
        {"full_name": "Explicit", "confidence": 0.95},
        _verified_person("Scored"),  # verification score 0.9
        {"full_name": "Low", "confidence": 0.3},
        {"full_name": "None"},
    ]
    evaluation = evaluate_conditions(
        [{"type": "min_confidence", "threshold": 0.8}], items
    )
    assert [i["full_name"] for i in evaluation.kept] == ["Explicit", "Scored"]
    assert evaluation.results[0].reason == "condition_confidence"


def test_if_inputs_at_least_gate_counts_filtered_set():
    items = [_verified_person(), _unverified_person()]
    evaluation = evaluate_conditions(
        [
            {"type": "verified_only"},
            {"type": "if_inputs_at_least", "count": 2},
        ],
        items,
    )
    # One input survives the filter; the gate needs two.
    assert evaluation.skip_reason == "condition_inputs_below_min"
    assert evaluation.kept == []
    assert len(evaluation.rejected) == 2  # fail track gets everything


def test_if_new_nodes_gate_reads_branch_created_count():
    blocked = evaluate_conditions(
        [{"type": "if_new_nodes"}], [{"email": "a@x.com"}],
        branch_created_nodes=0,
    )
    assert blocked.skip_reason == "condition_no_new_nodes"

    allowed = evaluate_conditions(
        [{"type": "if_new_nodes"}], [{"email": "a@x.com"}],
        branch_created_nodes=3,
    )
    assert allowed.skip_reason is None
    assert len(allowed.kept) == 1


def test_conditions_compose_as_and():
    items = [
        _verified_person("Both Pass"),
        {**_verified_person("Low Score"), "confidence": 0.1},
        _unverified_person(),
    ]
    evaluation = evaluate_conditions(
        [
            {"type": "verified_only"},
            {"type": "min_confidence", "threshold": 0.5},
        ],
        items,
    )
    # "Low Score" carries verification score 0.9 but explicit
    # confidence 0.1 wins — filtered by min_confidence.
    assert [i["full_name"] for i in evaluation.kept] == ["Both Pass"]
    assert evaluation.filtered_count == 2


def test_invalid_condition_fails_closed():
    evaluation = evaluate_conditions(
        [{"type": "bogus"}], [{"email": "a@x.com"}]
    )
    assert evaluation.skip_reason == "condition_invalid"
    assert evaluation.kept == []

    assert validate_conditions([{"type": "bogus"}])
    assert validate_conditions(
        [{"type": "if_property", "key": "email", "op": "equals"}]
    )
    assert validate_conditions([{"type": "verified_only"}]) == []


def test_as_items_and_rebuild_like():
    assert as_items(None) == []
    assert as_items({"a": 1}) == [{"a": 1}]
    assert as_items([1, 2]) == [1, 2]
    assert rebuild_like([1, 2], [1]) == [1]
    assert rebuild_like({"a": 1}, [{"a": 1}]) == {"a": 1}
    assert rebuild_like({"a": 1}, []) == []


# ----------------------------------------------------------
# Stable step IDs (schema normalization)
# ----------------------------------------------------------


def _schema_with_steps():
    return {
        "nodes": [
            {"id": "Individual-1", "data": {"type": "type", "name": "Individual"}},
            {
                "id": "individual_to_tps-2",
                "data": {"type": "enricher", "name": "individual_to_tps"},
            },
            {
                "id": "individual_to_mycase-3",
                "data": {
                    "type": "enricher",
                    "name": "individual_to_mycase",
                    "label": "MyCase",
                    "conditions": [{"type": "verified_only"}],
                },
            },
        ],
        "edges": [],
    }


def test_ensure_step_ids_assigns_and_preserves():
    schema = _schema_with_steps()
    normalized, changed = ensure_step_ids(schema)
    assert changed is True
    ids = [
        n["data"]["step_id"]
        for n in normalized["nodes"]
        if n["data"]["type"] == "enricher"
    ]
    assert len(set(ids)) == 2
    assert all(uuid.UUID(i) for i in ids)

    # Second pass: stable, no changes.
    again, changed_again = ensure_step_ids(normalized)
    assert changed_again is False
    assert [n["data"]["step_id"] for n in again["nodes"][1:]] == ids


def test_rename_keeps_step_id_and_duplicates_are_repaired():
    schema = _schema_with_steps()
    ensure_step_ids(schema)
    mycase = schema["nodes"][2]["data"]
    original_id = mycase["step_id"]

    # Rename = label change only; identity survives.
    mycase["label"] = "Court records (renamed)"
    ensure_step_ids(schema)
    assert mycase["step_id"] == original_id

    # Copy-paste duplicate IDs get repaired, first wins.
    schema["nodes"][1]["data"]["step_id"] = original_id
    _normalized, changed = ensure_step_ids(schema)
    assert changed is True
    assert schema["nodes"][2]["data"]["step_id"] != original_id
    assert schema["nodes"][1]["data"]["step_id"] == original_id


def test_validate_flow_conditions_names_the_step():
    schema = _schema_with_steps()
    schema["nodes"][2]["data"]["conditions"] = [{"type": "nope"}]
    problems = validate_flow_conditions(schema)
    assert problems and "MyCase" in problems[0]


# ----------------------------------------------------------
# Orchestrator integration
# ----------------------------------------------------------


class FakeRecorder:
    """Records orchestrator hook calls for assertions."""

    def __init__(self, created_per_step=0):
        self.started = []
        self.started_inputs = []
        self.cap_skipped = []
        self.condition_summaries = []
        self.finished = []
        self.failed = []
        self.skipped = []
        self.skipped_summaries = []
        self.condition_steps = []
        self.created_per_step = created_per_step

    def should_stop(self):
        return False

    def step_started(self, branch_id, branch_name, node_id, enricher_name,
                     depth, inputs, skipped_inputs=None,
                     max_step_inputs=None, **kwargs):
        self.started.append(enricher_name)
        self.started_inputs.append(inputs)
        self.cap_skipped.append(list(skipped_inputs or []))
        self.condition_summaries.append(kwargs.get("condition_summary"))
        return uuid.uuid4()

    def step_finished(self, step_id, outputs, enricher=None, cache_hit=False):
        self.finished.append(enricher.name() if enricher else None)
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
            (condition_summary.get("route"), items_in, items_out,
             condition_summary)
        )


def _step(node_id, step_type, depth, conditions=None, route=None,
          branch_id="branch-0"):
    return FlowStep(
        nodeId=node_id,
        step_id=str(uuid.uuid4()),
        params={},
        type=step_type,
        inputs={},
        outputs={},
        status="pending",
        branchId=branch_id,
        depth=depth,
        conditions=conditions,
        route=route,
    )


def _make_orchestrator(tmp_path, monkeypatch, branches, recorder,
                       max_step_inputs=None):
    monkeypatch.chdir(tmp_path)
    return FlowOrchestrator(
        sketch_id=str(uuid.uuid4()),
        scan_id=str(uuid.uuid4()),
        enricher_branches=branches,
        step_recorder=recorder,
        max_step_inputs=max_step_inputs,
    )


def _stub_execute(orch, node_id, outputs):
    async def execute(values):
        return outputs

    orch.enrichers[node_id].execute = execute


def test_orchestrator_verified_only_filters_before_execute(
    tmp_path, monkeypatch
):
    recorder = FakeRecorder()
    branch = FlowBranch(
        id="branch-0",
        name="Main Flow",
        steps=[
            _step("Email-1", "type", 0),
            _step("email_to_domain-2", "enricher", 1),
            _step(
                "domain_to_root_domain-3",
                "enricher",
                2,
                conditions=[{"type": "verified_only"}],
            ),
        ],
    )
    orch = _make_orchestrator(tmp_path, monkeypatch, [branch], recorder)
    _stub_execute(
        orch,
        "email_to_domain-2",
        [_verified_person(), _unverified_person()],
    )
    received = {}

    async def capture(values):
        received["values"] = values
        return values

    orch.enrichers["domain_to_root_domain-3"].execute = capture
    results = orch.scan(values=[{"email": "user@mail.example.com"}])

    assert [v["full_name"] for v in received["values"]] == ["Verified Vera"]
    summary = recorder.condition_summaries[-1]
    assert summary["filtered_count"] == 1
    assert summary["conditions"][0]["reason"] == "condition_unverified"
    statuses = [s["status"] for s in results["branches"][0]["steps"]]
    assert statuses == ["completed", "completed"]


def test_orchestrator_condition_skip_propagates_downstream(
    tmp_path, monkeypatch
):
    recorder = FakeRecorder()
    branch = FlowBranch(
        id="branch-0",
        name="Main Flow",
        steps=[
            _step("Email-1", "type", 0),
            _step("email_to_domain-2", "enricher", 1),
            _step(
                "domain_to_root_domain-3",
                "enricher",
                2,
                conditions=[{"type": "verified_only"}],
            ),
            _step("domain_to_whois-4", "enricher", 3),
        ],
    )
    orch = _make_orchestrator(tmp_path, monkeypatch, [branch], recorder)
    _stub_execute(orch, "email_to_domain-2", [_unverified_person()])
    results = orch.scan(values=[{"email": "user@mail.example.com"}])

    assert recorder.started == ["email_to_domain"]
    skipped_names = [name for name, _ in recorder.skipped]
    assert skipped_names == ["domain_to_root_domain", "domain_to_whois"]
    # Both skips carry the condition reason (second propagated).
    for summary in recorder.skipped_summaries:
        assert summary["skip_reason"] == "condition_unverified"
    assert recorder.skipped_summaries[1]["propagated"] is True
    statuses = [s["status"] for s in results["branches"][0]["steps"]]
    assert statuses == ["completed", "skipped", "skipped"]


def test_orchestrator_if_new_nodes_gate(tmp_path, monkeypatch):
    def build(recorder):
        branch = FlowBranch(
            id="branch-0",
            name="Main Flow",
            steps=[
                _step("Email-1", "type", 0),
                _step("email_to_domain-2", "enricher", 1),
                _step(
                    "domain_to_root_domain-3",
                    "enricher",
                    2,
                    conditions=[{"type": "if_new_nodes"}],
                ),
            ],
        )
        orch = _make_orchestrator(tmp_path, monkeypatch, [branch], recorder)
        _stub_execute(orch, "email_to_domain-2", [{"domain": "example.com"}])
        return orch

    blocked_recorder = FakeRecorder(created_per_step=0)
    build(blocked_recorder).scan(values=[{"email": "u@mail.example.com"}])
    assert blocked_recorder.started == ["email_to_domain"]
    assert (
        blocked_recorder.skipped_summaries[0]["skip_reason"]
        == "condition_no_new_nodes"
    )

    allowed_recorder = FakeRecorder(created_per_step=4)
    build(allowed_recorder).scan(values=[{"email": "u@mail.example.com"}])
    assert allowed_recorder.started == [
        "email_to_domain",
        "domain_to_root_domain",
    ]


def test_orchestrator_condition_step_routes_pass_and_fail(
    tmp_path, monkeypatch
):
    recorder = FakeRecorder()

    def branch(branch_id, route, enricher_node):
        return FlowBranch(
            id=branch_id,
            name=f"Main Flow ({route} track)",
            steps=[
                _step("Email-1", "type", 0, branch_id=branch_id),
                _step("email_to_domain-2", "enricher", 1,
                      branch_id=branch_id),
                _step(
                    "condition-9",
                    "condition",
                    2,
                    conditions=[{"type": "verified_only"}],
                    route=route,
                    branch_id=branch_id,
                ),
                _step(enricher_node, "enricher", 3, branch_id=branch_id),
            ],
        )

    branches = [
        branch("branch-0", "pass", "domain_to_root_domain-3"),
        branch("branch-1", "fail", "domain_to_whois-4"),
    ]
    orch = _make_orchestrator(tmp_path, monkeypatch, branches, recorder)
    _stub_execute(
        orch,
        "email_to_domain-2",
        [_verified_person(), _unverified_person()],
    )
    received = {}

    async def capture_pass(values):
        received["pass"] = values
        return values

    async def capture_fail(values):
        received["fail"] = values
        return values

    orch.enrichers["domain_to_root_domain-3"].execute = capture_pass
    orch.enrichers["domain_to_whois-4"].execute = capture_fail
    orch.scan(values=[{"email": "user@mail.example.com"}])

    assert [v["full_name"] for v in received["pass"]] == ["Verified Vera"]
    assert [v["full_name"] for v in received["fail"]] == ["Unverified Uma"]
    routes = [(r, i, o) for r, i, o, _s in recorder.condition_steps]
    assert routes == [("pass", 2, 1), ("fail", 2, 1)]


def test_orchestrator_condition_filter_then_cap_order(
    tmp_path, monkeypatch
):
    recorder = FakeRecorder()
    branch = FlowBranch(
        id="branch-0",
        name="Main Flow",
        steps=[
            _step("Email-1", "type", 0),
            _step(
                "email_to_domain-2",
                "enricher",
                1,
                conditions=[
                    {
                        "type": "if_property",
                        "key": "email",
                        "op": "contains",
                        "value": "keep",
                    }
                ],
            ),
        ],
    )
    orch = _make_orchestrator(
        tmp_path, monkeypatch, [branch], recorder, max_step_inputs=2
    )
    received = {}

    async def capture(values):
        received["values"] = values
        return values

    orch.enrichers["email_to_domain-2"].execute = capture
    orch.scan(
        values=[
            {"email": "keep1@example.com"},
            {"email": "drop1@example.com"},
            {"email": "keep2@example.com"},
            {"email": "drop2@example.com"},
            {"email": "keep3@example.com"},
        ]
    )
    # Condition filter first (5 → 3), then cap (3 → 2).
    assert len(received["values"]) == 2
    assert recorder.condition_summaries[0]["filtered_count"] == 2
    assert len(recorder.cap_skipped[0]) == 1


def test_orchestrator_invalid_condition_never_executes(
    tmp_path, monkeypatch
):
    recorder = FakeRecorder()
    branch = FlowBranch(
        id="branch-0",
        name="Main Flow",
        steps=[
            _step("Email-1", "type", 0),
            _step(
                "email_to_domain-2",
                "enricher",
                1,
                conditions=[{"type": "bogus"}],
            ),
        ],
    )
    orch = _make_orchestrator(tmp_path, monkeypatch, [branch], recorder)
    orch.scan(values=[{"email": "user@mail.example.com"}])
    assert recorder.started == []
    assert recorder.skipped_summaries[0]["skip_reason"] == "condition_invalid"


# ----------------------------------------------------------
# Seeded conditional recipe
# ----------------------------------------------------------


def test_person_verify_seed_schema():
    from flowsint_core.core.services.flow_seed_service import (
        SEED_FLOWS,
        build_seed_schema,
    )

    definition = next(
        d for d in SEED_FLOWS if d["name"] == "Person Verify → Deepen"
    )
    schema = build_seed_schema(definition)
    assert validate_flow_conditions(schema) == []

    step_nodes = [
        n for n in schema["nodes"] if n["data"]["type"] == "enricher"
    ]
    assert [n["data"]["name"] for n in step_nodes] == [
        "individual_to_tps",
        "individual_to_thatsthem",
        "individual_to_mycase",
    ]
    step_ids = [n["data"]["step_id"] for n in step_nodes]
    assert len(set(step_ids)) == 3
    assert step_nodes[1]["data"]["conditions"] == [
        {"type": "verified_only"}
    ]
    assert step_nodes[2]["data"]["conditions"] == [
        {"type": "verified_only"},
        {"type": "if_new_nodes"},
    ]


def test_all_seeds_carry_step_ids():
    from flowsint_core.core.services.flow_seed_service import (
        SEED_FLOWS,
        build_seed_schema,
    )

    for definition in SEED_FLOWS:
        schema = build_seed_schema(definition)
        for node in schema["nodes"]:
            if node["data"]["type"] == "enricher":
                assert node["data"]["step_id"], definition["name"]
