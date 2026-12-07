"""AI assistant autonomy tests (chat tools + prompt).

Covers the 2026-12-01 autonomy model: enrichment, role promotion,
and relationship acceptance execute immediately; only node/edge
removal stays two-step. Layout algorithms, style palettes, the
graph summary builder, batch-run validation, and tool schemas are
unit-tested without a database by driving ChatToolExecutor with
monkeypatched graph/sketch-service boundaries.

Run: python3 -m pytest tests/test_chat_autonomy.py -q
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def _load_chat_tools():
    """Import docker/patches/chat_tools.py as a standalone module."""
    spec = importlib.util.spec_from_file_location(
        "chat_tools_under_test", ROOT / "docker" / "patches" / "chat_tools.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ct = _load_chat_tools()


# -- synthetic graph fixtures ----------------------------------------------


def node(
    nid: str,
    ntype: str,
    label: str,
    props: Optional[Dict[str, Any]] = None,
    uuid: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a graph-payload node dict."""
    return {
        "id": nid,
        "uuid": uuid or f"uuid-{nid}",
        "nodeType": ntype,
        "nodeLabel": label,
        "nodeProperties": props or {},
        "x": 0.0,
        "y": 0.0,
    }


def edge(
    eid: str,
    source: str,
    target: str,
    label: str,
    props: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build a graph-payload edge dict."""
    return {
        "id": eid,
        "uuid": f"uuid-{eid}",
        "source": source,
        "target": target,
        "label": label,
        "properties": props or {},
    }


def family_graph() -> Dict[str, List[Dict[str, Any]]]:
    """Subject + mother + father + spouse + child + phone + location."""
    nodes = [
        node("subj", "Individual", "Jon Doe", {
            "full_name": "Jon Doe",
            "investigation_role": "primary_subject",
            "enrichment_allowed": True,
            "birth_date": "1990-05-01",
            "partial_phones": json.dumps([{"pattern": "812251????"}]),
        }),
        node("mom", "Individual", "Jane Doe", {
            "full_name": "Jane Doe",
            "investigation_role": "family_member",
            "enrichment_allowed": True,
            "birth_date": "1965-03-02",
            "photo_url": "https://example.invalid/jane.jpg",
        }),
        node("dad", "Individual", "John Doe Sr", {
            "full_name": "John Doe Sr",
            "investigation_role": "family_member",
            "enrichment_allowed": True,
        }),
        node("wife", "Individual", "Jenny Doe", {
            "full_name": "Jenny Doe",
            "investigation_role": "associate",
            "enrichment_allowed": False,
        }),
        node("kid", "Individual", "Jimmy Doe", {
            "full_name": "Jimmy Doe",
            "investigation_role": "family_member",
            "enrichment_allowed": True,
            "birth_date": "2015-07-04",
        }),
        node("ph1", "Phone", "812-555-0100"),
        node("loc1", "Location", "1 Main St", {"years": "2009-2012"}),
        node("doc1", "Document", "Obituary", {"date": "2020-01-15"}),
    ]
    edges = [
        edge("e1", "subj", "mom", "RELATED_TO", {"relationship": "mother"}),
        edge("e2", "subj", "dad", "RELATED_TO", {"relationship": "father"}),
        edge("e3", "subj", "wife", "RELATED_TO", {"relationship": "spouse"}),
        edge("e4", "subj", "kid", "RELATED_TO", {"relationship": "son"}),
        edge("e5", "subj", "ph1", "HAS_PHONE"),
        edge("e6", "subj", "loc1", "LIVES_AT"),
        edge("e7", "mom", "doc1", "MENTIONED_IN"),
    ]
    return {"nds": nodes, "rls": edges}


class FakeSketchService:
    """Records sketch-service calls instead of touching Neo4j/PG."""

    def __init__(self) -> None:
        self.position_calls: List[Any] = []
        self.update_calls: List[Any] = []
        self.deleted_nodes: List[Any] = []
        self.deleted_relationships: List[Any] = []
        self.added_nodes: List[Any] = []
        self.added_relationships: List[Any] = []
        self.created_sketches: List[Any] = []
        # Set by make_executor so add_node/add_relationship mutate the
        # same graph dict the executor reads back.
        self.graph: Optional[Dict[str, Any]] = None

    def add_node(self, sketch_id, user_id, node):
        self.added_nodes.append(node)
        element_id = f"el-{len(self.added_nodes)}"
        node.id = element_id
        if self.graph is not None:
            self.graph["nds"].append({
                "id": element_id,
                "uuid": f"uuid-{element_id}",
                "nodeType": node.nodeType,
                "nodeLabel": node.nodeLabel,
                "nodeProperties": dict(node.nodeProperties),
                "x": node.x,
                "y": node.y,
            })
        return {"status": "node added", "node": node}

    def add_relationship(self, sketch_id, user_id, source, target, label):
        self.added_relationships.append((source, target, label))
        edge_id = f"edge-{len(self.added_relationships)}"
        if self.graph is not None:
            self.graph["rls"].append({
                "id": edge_id, "source": source, "target": target,
                "label": label, "properties": {},
            })
        return {"status": "edge added", "edge": {"id": edge_id}}

    def create(self, title, description, investigation_id, owner_id):
        import types as _types

        sketch = _types.SimpleNamespace(id=uuid4(), title=title)
        self.created_sketches.append(sketch)
        return sketch

    def update_node_positions(self, sketch_id, user_id, positions):
        self.position_calls.append(positions)
        return {"status": "positions updated", "count": len(positions)}

    def update_node(self, sketch_id, user_id, node_id, updates):
        self.update_calls.append((node_id, updates))
        return {"status": "node updated", "node": {"id": node_id}}

    def delete_nodes(self, sketch_id, user_id, node_ids):
        self.deleted_nodes.append(node_ids)
        return {"status": "nodes deleted", "count": len(node_ids)}

    def delete_relationships(self, sketch_id, user_id, relationship_ids):
        self.deleted_relationships.append(relationship_ids)
        return {"status": "relationships deleted", "count": len(relationship_ids)}


def make_executor(graph: Dict[str, Any]) -> Any:
    """ChatToolExecutor wired to a fake graph + fake sketch service."""
    executor = ct.ChatToolExecutor(
        db=None,
        user_id=uuid4(),
        investigation_id=uuid4(),
        sketch_id=str(uuid4()),
        enricher_catalog=[
            {"name": "individual_to_tps", "inputs": {"Individual": {}}},
            {"name": "individual_to_thatsthem", "inputs": {"Individual": {}}},
        ],
    )
    fake_service = FakeSketchService()
    fake_service.graph = graph
    executor._get_graph_raw = lambda: graph  # type: ignore[method-assign]
    executor._sketch_service = lambda: fake_service  # type: ignore[method-assign]
    executor.fake_service = fake_service
    return executor


# -- layout algorithms -------------------------------------------------------


def test_grid_layout_covers_all_nodes_sorted_by_type() -> None:
    graph = family_graph()
    positions = ct.compute_layout(graph["nds"], graph["rls"], "grid")
    assert set(positions) == {n["id"] for n in graph["nds"]}
    # Individuals sort before Phone/Location/Document in reading order.
    ordered = sorted(positions.items(), key=lambda kv: (kv[1][1], kv[1][0]))
    first_types = [
        next(n["nodeType"] for n in graph["nds"] if n["id"] == nid)
        for nid, _pos in ordered[:5]
    ]
    assert first_types == ["Individual"] * 5


def test_clusters_layout_separates_types() -> None:
    graph = family_graph()
    positions = ct.compute_layout(graph["nds"], graph["rls"], "clusters")
    assert set(positions) == {n["id"] for n in graph["nds"]}
    # The Phone node sits in its own region, away from Individuals.
    ind_xs = [positions[n["id"]][0] for n in graph["nds"] if n["nodeType"] == "Individual"]
    phone_x, phone_y = positions["ph1"]
    assert not (min(ind_xs) <= phone_x <= max(ind_xs) and phone_y < 800)


def test_family_tree_generations() -> None:
    graph = family_graph()
    positions = ct.compute_layout(graph["nds"], graph["rls"], "family_tree")
    assert set(positions) == {n["id"] for n in graph["nds"]}
    subj_y = positions["subj"][1]
    assert positions["mom"][1] < subj_y  # parent above
    assert positions["dad"][1] < subj_y
    assert positions["wife"][1] == subj_y  # spouse same row
    assert positions["kid"][1] > subj_y  # child below
    # Non-Individuals are below the whole tree.
    assert positions["ph1"][1] > positions["kid"][1]
    assert positions["loc1"][1] > positions["kid"][1]


def test_radial_layout_centers_primary_subject() -> None:
    graph = family_graph()
    positions = ct.compute_layout(graph["nds"], graph["rls"], "radial")
    assert positions["subj"] == (0.0, 0.0)
    # Direct neighbors are one ring out; the obituary (2 hops via mom) farther.
    mom_dist = sum(v * v for v in positions["mom"]) ** 0.5
    doc_dist = sum(v * v for v in positions["doc1"]) ** 0.5
    assert doc_dist > mom_dist > 0


def test_timeline_layout_orders_by_year() -> None:
    graph = family_graph()
    positions = ct.compute_layout(graph["nds"], graph["rls"], "timeline")
    # mom (1965) < subj (1990) < kid (2015) on x.
    assert positions["mom"][0] < positions["subj"][0] < positions["kid"][0]
    # Location years 2009-2012 -> 2009; document 2020 after it.
    assert positions["loc1"][0] < positions["doc1"][0]
    # Undated phone sits right of every dated node.
    dated_max = max(positions[nid][0] for nid in ("mom", "subj", "kid", "loc1", "doc1"))
    assert positions["ph1"][0] > dated_max


def test_unknown_layout_rejected() -> None:
    try:
        ct.compute_layout([], [], "spiral")
    except ValueError as exc:
        assert "unknown layout" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


def test_kinship_deltas() -> None:
    assert ct._kinship_delta("mother") == -1
    assert ct._kinship_delta("Father") == -1
    assert ct._kinship_delta("son") == 1
    assert ct._kinship_delta("spouse") == 0
    assert ct._kinship_delta("sibling") == 0
    assert ct._kinship_delta("grandparent") == -2
    assert ct._kinship_delta("relative") == 0
    assert ct._kinship_delta(None) == 0


# -- styling -----------------------------------------------------------------


def test_style_palettes_cover_core_types() -> None:
    for ntype in ("Individual", "Phone", "Email", "Username", "Location",
                  "Document", "CourtCase", "SocialAccount"):
        assert ntype in ct.TYPE_COLORS
        assert ntype in ct.TYPE_ICONS
    # Icons mirror the frontend TYPE_TO_ICON values.
    assert ct.TYPE_ICONS["Individual"] == "User"
    assert ct.TYPE_ICONS["Location"] == "MapPin"
    assert ct.TYPE_ICONS["SocialAccount"] == "Share2"
    assert ct.ROLE_COLORS["primary_subject"] != ct.ROLE_COLORS["family_member"]


def test_degree_size_bounds() -> None:
    assert ct.degree_size(0, 10) == 14
    assert ct.degree_size(10, 10) == 44
    assert ct.degree_size(5, 10) == 29
    assert ct.degree_size(3, 0) == 20  # no edges at all


def test_style_nodes_by_type_writes_top_level_fields() -> None:
    graph = family_graph()
    executor = make_executor(graph)
    result = executor.style_nodes("by_type")
    assert result == {"mode": "by_type", "nodes_styled": len(graph["nds"])}
    calls = dict(executor.fake_service.update_calls)
    assert calls["subj"]["nodeColor"] == ct.TYPE_COLORS["Individual"]
    assert calls["subj"]["nodeIcon"] == "User"
    assert calls["ph1"]["nodeColor"] == ct.TYPE_COLORS["Phone"]
    # Style fields are top-level, never nested under nodeProperties.
    for _nid, updates in executor.fake_service.update_calls:
        assert "nodeProperties" not in updates


def test_style_nodes_by_role_and_degree() -> None:
    graph = family_graph()
    executor = make_executor(graph)
    executor.style_nodes("by_role")
    calls = dict(executor.fake_service.update_calls)
    assert calls["subj"]["nodeColor"] == ct.ROLE_COLORS["primary_subject"]
    assert calls["mom"]["nodeColor"] == ct.ROLE_COLORS["family_member"]
    assert calls["wife"]["nodeColor"] == ct.ROLE_COLORS["associate"]
    # Non-Individuals keep their type color.
    assert calls["ph1"]["nodeColor"] == ct.TYPE_COLORS["Phone"]

    executor2 = make_executor(graph)
    executor2.style_nodes("by_degree", node_ids=["subj", "ph1"])
    calls2 = dict(executor2.fake_service.update_calls)
    assert set(calls2) == {"subj", "ph1"}
    assert calls2["subj"]["nodeSize"] == 44  # highest degree
    assert 14 <= calls2["ph1"]["nodeSize"] < 44


def test_style_nodes_unknown_mode_rejected() -> None:
    executor = make_executor(family_graph())
    try:
        executor.style_nodes("rainbow")
    except ValueError as exc:
        assert "unknown style mode" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


def test_organize_graph_persists_positions() -> None:
    graph = family_graph()
    executor = make_executor(graph)
    result = executor.organize_graph("family_tree")
    assert result["layout"] == "family_tree"
    assert result["nodes_positioned"] == len(graph["nds"])
    positions = executor.fake_service.position_calls[0]
    assert {p["nodeId"] for p in positions} == {n["id"] for n in graph["nds"]}
    for entry in positions:
        assert set(entry) == {"nodeId", "x", "y"}
        assert isinstance(entry["x"], float) and isinstance(entry["y"], float)


# -- immediate execution -----------------------------------------------------


def test_run_enricher_gate_error_guides_promotion() -> None:
    graph = family_graph()
    executor = make_executor(graph)
    # wife is an associate with enrichment disabled.
    try:
        executor.run_enricher("individual_to_tps", "wife")
    except ValueError as exc:
        message = str(exc)
        assert "enrichment is blocked" in message
        assert "set_investigation_role" in message
    else:  # pragma: no cover
        raise AssertionError("expected gate ValueError")


def test_run_enricher_no_longer_returns_approval_required() -> None:
    """An authorized node proceeds past the gate (celery path stubbed)."""
    graph = family_graph()
    executor = make_executor(graph)
    # Stub the flowsint_core modules run_enricher imports lazily.
    import types as _types

    celery_mod = _types.ModuleType("flowsint_core.core.celery")

    class _Task:
        id = "task-1"

        def ready(self):
            return True

        def successful(self):
            return True

        result = None

    celery_mod.celery = _types.SimpleNamespace(
        send_task=lambda *a, **k: _Task()
    )
    graph_mod = _types.ModuleType("flowsint_core.core.graph")

    class _Entity:
        def model_dump(self, mode=None, serialize_as_any=False):
            return {"id": "subj"}

    class _GraphService:
        def get_nodes_by_ids_for_task(self, ids):
            return [_Entity()]

    graph_mod.create_graph_service = lambda **k: _GraphService()
    registry_mod = _types.ModuleType(
        "flowsint_core.core.services.type_registry_service"
    )
    registry_mod.create_type_registry_service = lambda db: _types.SimpleNamespace(
        build_type_resolver=lambda uid: None,
        build_graph_type_resolver=lambda uid: None,
    )
    services_mod = _types.ModuleType("flowsint_core.core.services")

    class _Job:
        id = uuid4()
        celery_task_id = None

    services_mod.create_enrichment_job_service = lambda db: _types.SimpleNamespace(
        create_job=lambda *a, **k: _Job(),
        attach_task=lambda *a, **k: None,
    )
    ledger_mod = _types.ModuleType(
        "flowsint_core.core.services.run_ledger"
    )
    ledger_mod.resolve_canonical = (  # type: ignore[attr-defined]
        lambda uuid_, aliases: uuid_
    )
    activity_mod = _types.ModuleType(
        "flowsint_core.core.services.activity_service"
    )
    activity_mod.is_stop_requested = (  # type: ignore[attr-defined]
        lambda sketch_id, db=None: False
    )
    # Nothing executed yet: the no-rerun guard passes.
    executor._run_ledger = lambda: ({}, {}, {})  # type: ignore[method-assign]
    core_mod = _types.ModuleType("flowsint_core.core")
    root_mod = _types.ModuleType("flowsint_core")
    saved = {}
    for name, mod in {
        "flowsint_core": root_mod,
        "flowsint_core.core": core_mod,
        "flowsint_core.core.celery": celery_mod,
        "flowsint_core.core.graph": graph_mod,
        "flowsint_core.core.services": services_mod,
        "flowsint_core.core.services.type_registry_service": registry_mod,
        "flowsint_core.core.services.run_ledger": ledger_mod,
        "flowsint_core.core.services.activity_service": activity_mod,
    }.items():
        saved[name] = sys.modules.get(name)
        sys.modules[name] = mod
    try:
        result = executor.run_enricher("individual_to_tps", "subj", approved=False)
    finally:
        for name, mod in saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
    assert result["status"] == "completed"
    assert result["status"] != "approval_required"


def test_set_investigation_role_applies_immediately() -> None:
    graph = family_graph()
    executor = make_executor(graph)
    # wife has a uuid -> PG write-through would import flowsint_core;
    # drop the uuid so the test exercises the graph write path only.
    for n in graph["nds"]:
        if n["id"] == "wife":
            n["uuid"] = None
            n["nodeProperties"].pop("uuid", None)
    result = executor.set_investigation_role("wife", "family_member", approved=False)
    assert result["status"] == "updated"
    assert result["investigation_role"] == "family_member"
    assert result["enrichment_allowed"] is True
    _nid, updates = executor.fake_service.update_calls[-1]
    props = updates["nodeProperties"]
    assert props["investigation_role"] == "family_member"
    observation = props["ai_observations"][-1]
    assert "autonomously at investigator direction" in observation


def test_accept_relationship_suggestion_applies_immediately() -> None:
    graph = family_graph()
    executor = make_executor(graph)
    accepted: Dict[str, Any] = {}

    class FakeReview:
        def suggest_relationships(self, sketch_id, user_id):
            return [{
                "node_a_uuid": "uuid-subj",
                "node_b_uuid": "uuid-wife",
                "evidence": "shared phone",
            }]

        def accept_relationship_suggestion(self, sketch_id, user_id, a, b, label=None, actor_type=None):
            accepted["pair"] = (a, b)
            accepted["label"] = label
            return {"status": "accepted", "edge_id": "e-new"}

    executor._review_service = lambda: FakeReview()  # type: ignore[method-assign]
    # AuditActorType import happens inside the method; stub the enums module.
    import types as _types

    enums_mod = _types.ModuleType("flowsint_core.core.enums")
    enums_mod.AuditActorType = _types.SimpleNamespace(AI_ASSISTANT="ai")
    core_mod = _types.ModuleType("flowsint_core.core")
    root_mod = _types.ModuleType("flowsint_core")
    saved = {name: sys.modules.get(name) for name in
             ("flowsint_core", "flowsint_core.core", "flowsint_core.core.enums")}
    sys.modules["flowsint_core"] = root_mod
    sys.modules["flowsint_core.core"] = core_mod
    sys.modules["flowsint_core.core.enums"] = enums_mod
    try:
        result = executor.accept_relationship_suggestion(
            "uuid-subj", "uuid-wife", approved=False
        )
    finally:
        for name, mod in saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
    assert result["status"] == "accepted"
    assert accepted["pair"] == ("uuid-subj", "uuid-wife")


# -- batch enrichment --------------------------------------------------------


def test_run_enrichers_cap_and_validation() -> None:
    executor = make_executor(family_graph())
    too_many = [
        {"enricher_name": "individual_to_tps", "node_id": "subj"}
        for _ in range(ct.MAX_BATCH_RUNS + 1)
    ]
    try:
        executor.run_enrichers(too_many)
    except ValueError as exc:
        assert "max 8" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected cap ValueError")
    try:
        executor.run_enrichers([])
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected empty-batch ValueError")


def test_run_enrichers_sequential_results_and_counts() -> None:
    executor = make_executor(family_graph())
    calls: List[str] = []

    def fake_run(enricher_name: str, node_id: str, approved: bool = False,
                 force: bool = False):
        calls.append(node_id)
        if node_id == "wife":
            raise ValueError("enrichment is blocked for 'Jenny Doe'")
        return {"status": "completed", "enricher": enricher_name, "node_id": node_id}

    executor.run_enricher = fake_run  # type: ignore[method-assign]
    result = executor.run_enrichers([
        {"enricher_name": "individual_to_tps", "node_id": "subj"},
        {"enricher_name": "individual_to_tps", "node_id": "wife"},
        {"enricher_name": "individual_to_thatsthem", "node_id": "mom"},
    ])
    assert calls == ["subj", "wife", "mom"]  # sequential, batch not aborted
    assert result["requested"] == 3
    assert result["counts"] == {
        "completed": 2, "running": 0, "failed": 0, "error": 1,
        "already_executed": 0,
    }
    assert result["status"] == "partial"
    assert result["results"][1]["status"] == "error"


def test_run_enricher_refuses_duplicate_via_ledger() -> None:
    """Track H1: any executed pair is refused; force never overrides."""
    import types as _types

    executor = make_executor(family_graph())
    node = executor._find_node("subj")
    node_uuid = str(node.get("uuid") or "")

    ledger_mod = _types.ModuleType("flowsint_core.core.services.run_ledger")

    class _Entry:
        enricher = "individual_to_tps"
        target_uuid = node_uuid
        state = "executed"
        last_status = "failed"
        last_run_at = "2026-12-01T10:05:00+00:00"
        last_job_id = "job-1"
        run_count = 1
        retryable = True

        def refusal_payload(self):
            return {
                "status": "already_executed",
                "enricher": self.enricher,
                "target_uuid": self.target_uuid,
                "last_status": self.last_status,
                "last_run_at": self.last_run_at,
                "job_id": self.last_job_id,
                "run_count": self.run_count,
                "retryable": self.retryable,
            }

    ledger_mod.STATE_EXECUTED = "executed"  # type: ignore[attr-defined]
    ledger_mod.resolve_canonical = (  # type: ignore[attr-defined]
        lambda uuid_, aliases: uuid_
    )
    _previous = sys.modules.get("flowsint_core.core.services.run_ledger")
    sys.modules["flowsint_core.core.services.run_ledger"] = ledger_mod
    ledger = {("individual_to_tps", node_uuid): _Entry()}
    executor._run_ledger = lambda: (ledger, {}, {})  # type: ignore[method-assign]

    try:
        refusal = executor._ledger_refusal("individual_to_tps", node)
        assert refusal is not None
        assert refusal["status"] == "already_executed"
        assert refusal["last_status"] == "failed"
        assert refusal["job_id"] == "job-1"
        assert refusal["retryable"] is True
        assert "never re-run" in refusal["note"]
        assert "investigator" in refusal["note"]

        # force=true is ignored: run_enricher still refuses.
        forced = executor.run_enricher(
            "individual_to_tps", "subj", force=True
        )
        assert forced["status"] == "already_executed"

        # A different tool on the same node is not refused.
        assert executor._ledger_refusal("individual_to_anywho", node) is None

        # A ledger failure blocks the launch (fail-closed).
        def _boom():
            raise RuntimeError("ledger down")

        executor._run_ledger = _boom  # type: ignore[method-assign]
        blocked = executor._ledger_refusal("individual_to_tps", node)
        assert blocked is not None
        assert blocked["status"] == "ledger_unavailable"
    finally:
        if _previous is not None:
            sys.modules["flowsint_core.core.services.run_ledger"] = _previous
        else:
            sys.modules.pop(
                "flowsint_core.core.services.run_ledger", None
            )


# -- two-step removal --------------------------------------------------------


def test_delete_nodes_two_step() -> None:
    graph = family_graph()
    executor = make_executor(graph)
    proposal = executor.delete_nodes(["ph1", "doc1"], approved=False)
    assert proposal["status"] == "approval_required"
    labels = {item["label"] for item in proposal["proposal"]["nodes"]}
    assert labels == {"812-555-0100", "Obituary"}
    assert executor.fake_service.deleted_nodes == []  # nothing deleted yet

    done = executor.delete_nodes(["ph1", "doc1"], approved=True)
    assert done["status"] == "deleted"
    assert done["count"] == 2
    assert executor.fake_service.deleted_nodes == [["ph1", "doc1"]]


def test_delete_nodes_unknown_id_rejected() -> None:
    executor = make_executor(family_graph())
    try:
        executor.delete_nodes(["nope"], approved=True)
    except ValueError as exc:
        assert "not found" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")
    assert executor.fake_service.deleted_nodes == []


def test_delete_relationships_two_step() -> None:
    graph = family_graph()
    executor = make_executor(graph)
    proposal = executor.delete_relationships(["e5"], approved=False)
    assert proposal["status"] == "approval_required"
    item = proposal["proposal"]["relationships"][0]
    assert item["label"] == "HAS_PHONE"
    assert item["from"] == "Jon Doe" and item["to"] == "812-555-0100"
    assert executor.fake_service.deleted_relationships == []

    done = executor.delete_relationships(["e5"], approved=True)
    assert done["status"] == "deleted" and done["count"] == 1
    assert executor.fake_service.deleted_relationships == [["e5"]]


# -- collections + analysis --------------------------------------------------


def test_create_collection_resolves_filters() -> None:
    graph = family_graph()
    executor = make_executor(graph)
    import types as _types

    added: List[str] = []

    class FakeCollectionService:
        def create_collection(self, sketch_id, user_id, name):
            return _types.SimpleNamespace(id=uuid4(), name=name)

        def add_member(self, sketch_id, user_id, collection_id, member_type, member_id):
            added.append(member_id)
            return _types.SimpleNamespace(id=uuid4())

    enums_mod = _types.ModuleType("flowsint_core.core.enums")
    enums_mod.CollectionMemberType = _types.SimpleNamespace(NODE="node")
    services_mod = _types.ModuleType("flowsint_core.core.services")
    services_mod.create_collection_service = lambda db: FakeCollectionService()
    core_mod = _types.ModuleType("flowsint_core.core")
    root_mod = _types.ModuleType("flowsint_core")
    names = ("flowsint_core", "flowsint_core.core",
             "flowsint_core.core.enums", "flowsint_core.core.services")
    saved = {name: sys.modules.get(name) for name in names}
    sys.modules["flowsint_core"] = root_mod
    sys.modules["flowsint_core.core"] = core_mod
    sys.modules["flowsint_core.core.enums"] = enums_mod
    sys.modules["flowsint_core.core.services"] = services_mod
    try:
        result = executor.create_collection("Family", role="family_member")
    finally:
        for name, mod in saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
    assert result["status"] == "created"
    assert result["members_added"] == 3  # mom, dad, kid
    assert set(added) == {"uuid-mom", "uuid-dad", "uuid-kid"}


def test_create_collection_no_members_rejected() -> None:
    executor = make_executor(family_graph())
    try:
        executor.create_collection("Empty", node_type="CourtCase")
    except ValueError as exc:
        assert "no members selected" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


def test_create_analysis_unavailable_service_errors_clearly() -> None:
    executor = make_executor(family_graph())
    # Force the analysis_generation import to fail (other suite
    # tests may leave flowsint_core stubs in sys.modules): a None
    # entry makes the import raise ImportError deterministically.
    key = "flowsint_core.core.services.analysis_generation"
    saved = sys.modules.get(key)
    sys.modules[key] = None  # type: ignore[assignment]
    try:
        executor.create_analysis("Family overview")
    except ValueError as exc:
        assert "analysis" in str(exc).lower()
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")
    finally:
        if saved is None:
            sys.modules.pop(key, None)
        else:
            sys.modules[key] = saved


# -- graph summary -----------------------------------------------------------


def test_build_graph_summary_content() -> None:
    graph = family_graph()
    steps = [
        {"kind": "review_merge_candidates", "count": 2,
         "detail": "Merge candidates await a decision"},
        {"kind": "enrich_subject", "node_uuid": "uuid-mom",
         "title": "Enrich Jane Doe", "enricher": "individual_to_tps"},
    ]
    summary = ct.build_graph_summary(graph["nds"], graph["rls"], steps)
    assert "8 nodes, 7 edges" in summary
    assert "Individual 5" in summary
    assert "Jon Doe [primary_subject, b.1990]" in summary
    assert "phones:1" in summary and "locations:1" in summary
    assert "partials:1" in summary
    assert "Jane Doe [family_member, b.1965]" in summary
    assert "photo:yes" in summary
    assert "2 merge candidates pending" in summary
    assert "Enrich Jane Doe (enricher: individual_to_tps)" in summary
    assert len(summary) <= ct.GRAPH_SUMMARY_MAX_CHARS + 40


def test_build_graph_summary_truncates() -> None:
    nodes = [
        node(f"n{i}", "Individual", f"Person Number {i} With A Long Name",
             {"investigation_role": "associate"})
        for i in range(400)
    ]
    summary = ct.build_graph_summary(nodes, [], None)
    assert len(summary) <= ct.GRAPH_SUMMARY_MAX_CHARS + 40
    assert "showing 25 of 400" in summary


def test_describe_context_includes_summary() -> None:
    graph = family_graph()
    executor = make_executor(graph)

    class FakeReview:
        def suggest_next_steps(self, sketch_id, user_id):
            return [{"kind": "enrich_subject", "title": "Enrich Jane Doe",
                     "enricher": "individual_to_tps"}]

    executor._review_service = lambda: FakeReview()  # type: ignore[method-assign]
    executor._investigation_id = None  # skip the multi-sketch note
    context = executor.describe_context()
    assert "Tools operate on sketch" in context
    assert "Graph summary: 8 nodes, 7 edges" in context
    assert "Enrich Jane Doe" in context


def test_describe_context_survives_summary_failure() -> None:
    graph = family_graph()
    executor = make_executor(graph)
    executor._investigation_id = None

    def boom(*args, **kwargs):
        raise RuntimeError("review service down")

    executor._review_service = boom  # type: ignore[method-assign]
    context = executor.describe_context()
    assert "Tools operate on sketch" in context
    assert "Graph summary" in context  # summary still built without steps


# -- schemas + dispatch ------------------------------------------------------


def test_tool_schemas_cover_autonomy_tools() -> None:
    names = {s["function"]["name"] for s in ct.CHAT_TOOL_SCHEMAS}
    expected = {
        "get_graph", "list_sketches", "list_enrichers", "get_node",
        "update_node_properties", "add_note", "merge_nodes",
        "run_enricher", "run_enrichers", "find_contradictions",
        "review_contradictions", "resolve_contradiction",
        "get_next_steps", "suggest_next_steps", "suggest_relationships",
        "accept_relationship_suggestion", "set_investigation_role",
        "organize_graph", "style_nodes", "create_collection",
        "create_analysis", "delete_nodes", "delete_relationships",
    }
    assert expected <= names


def test_schemas_have_no_two_step_language_except_deletes() -> None:
    by_name = {s["function"]["name"]: s["function"] for s in ct.CHAT_TOOL_SCHEMAS}
    for name in ("run_enricher", "set_investigation_role",
                 "accept_relationship_suggestion"):
        description = by_name[name]["description"]
        assert "TWO-STEP" not in description
        assert "approved=false" not in description
    for name in ("delete_nodes", "delete_relationships"):
        assert "TWO-STEP" in by_name[name]["description"]
    # get_next_steps advertises advisory steps (I6): executable
    # when they fit the gap analysis, never a mechanical run list.
    assert "run_enrichers" in by_name["get_next_steps"]["description"]
    assert "Advisory input, not an order" in by_name["get_next_steps"]["description"]


def test_execute_dispatches_new_tools() -> None:
    graph = family_graph()
    executor = make_executor(graph)
    executor._audit_tool = lambda *a, **k: None  # type: ignore[method-assign]

    out = json.loads(executor.execute("organize_graph", json.dumps({"layout": "grid"})))
    assert out["nodes_positioned"] == len(graph["nds"])

    out = json.loads(executor.execute(
        "delete_nodes", json.dumps({"node_ids": ["ph1"], "approved": False})
    ))
    assert out["status"] == "approval_required"

    out = json.loads(executor.execute(
        "run_enrichers",
        json.dumps({"runs": [
            {"enricher_name": "individual_to_tps", "node_id": "wife"}
        ]}),
    ))
    assert out["counts"]["error"] == 1  # gate blocks the associate


def test_get_next_steps_passes_through_review_steps() -> None:
    executor = make_executor(family_graph())

    class FakeReview:
        def suggest_next_steps(self, sketch_id, user_id):
            return [{"id": "s1", "kind": "launch_enricher",
                     "title": "Run TPS on Jane Doe",
                     "enricher": "individual_to_tps", "node_id": "mom"}]

    executor._review_service = lambda: FakeReview()  # type: ignore[method-assign]
    result = executor.get_next_steps()
    assert result["count"] == 1
    assert result["next_steps"][0]["enricher"] == "individual_to_tps"
    # Alias returns the same payload.
    assert executor.suggest_next_steps() == result


def test_enrichment_gate_individuals_unchanged() -> None:
    graph = family_graph()
    executor = make_executor(graph)
    by_id = {n["id"]: n for n in graph["nds"]}
    assert executor._enrichment_gate_error(by_id["subj"]) is None
    assert executor._enrichment_gate_error(by_id["mom"]) is None
    wife_error = executor._enrichment_gate_error(by_id["wife"])
    assert wife_error and "set_investigation_role" in wife_error


def test_enrichment_gate_identifiers_authorized_through_owner() -> None:
    graph = family_graph()
    # A phone belonging to the associate wife, and an orphan email.
    graph["nds"].append(node("ph2", "phone", "812-555-0199"))
    graph["nds"].append(node("em1", "email", "unknown@example.com"))
    graph["rls"].append(edge("e8", "wife", "ph2", "HAS_PHONE"))
    executor = make_executor(graph)
    by_id = {n["id"]: n for n in graph["nds"]}
    # Subject's phone and location: allowed through the subject.
    assert executor._enrichment_gate_error(by_id["ph1"]) is None
    assert executor._enrichment_gate_error(by_id["loc1"]) is None
    # Orphan identifier: allowed (enriching it finds the owner).
    assert executor._enrichment_gate_error(by_id["em1"]) is None
    # Associate's phone: blocked, with promotion guidance.
    blocked = executor._enrichment_gate_error(by_id["ph2"])
    assert blocked and "restricted" in blocked
    assert "set_investigation_role" in blocked
    # Explicitly disabled identifier: blocked even for the subject.
    by_id["ph1"]["nodeProperties"]["enrichment_allowed"] = False
    disabled = executor._enrichment_gate_error(by_id["ph1"])
    assert disabled and "explicitly false" in disabled


# -- investigation start (creation tools) ------------------------------------


def _stub_creation_modules(designations: List[Any]) -> Dict[str, Any]:
    """Install fake flowsint_core modules the creation tools import lazily.

    Returns the saved sys.modules entries so the caller can restore them.
    """
    import types as _types

    class FakeGraphNode:
        def __init__(self, id=None, nodeType="", nodeLabel="",
                     nodeMetadata=None, nodeProperties=None, x=100.0, y=100.0):
            self.id = id
            self.nodeType = nodeType
            self.nodeLabel = nodeLabel
            self.nodeMetadata = nodeMetadata
            self.nodeProperties = nodeProperties or {}
            self.x = x
            self.y = y

    class FakeNodeMetadata:
        pass

    class FakeRole:
        def __init__(self, value: str):
            self.value = value

    class FakeSubjectService:
        def designate(self, sketch_id, node_uuid, role, user_id,
                      via="api", actor_type=None):
            designations.append({
                "sketch_id": sketch_id, "node_uuid": node_uuid,
                "role": role.value, "via": via,
            })
            return {"role": role.value}

    graph_mod = _types.ModuleType("flowsint_core.core.graph")
    graph_mod.GraphNode = FakeGraphNode
    graph_types_mod = _types.ModuleType("flowsint_core.core.graph.types")
    graph_types_mod.NodeMetadata = FakeNodeMetadata
    enums_mod = _types.ModuleType("flowsint_core.core.enums")
    enums_mod.AuditActorType = _types.SimpleNamespace(AI_ASSISTANT="ai")
    enums_mod.InvestigationRole = FakeRole
    services_mod = _types.ModuleType("flowsint_core.core.services")
    services_mod.create_subject_service = lambda db: FakeSubjectService()
    core_mod = _types.ModuleType("flowsint_core.core")
    root_mod = _types.ModuleType("flowsint_core")
    mods = {
        "flowsint_core": root_mod,
        "flowsint_core.core": core_mod,
        "flowsint_core.core.graph": graph_mod,
        "flowsint_core.core.graph.types": graph_types_mod,
        "flowsint_core.core.enums": enums_mod,
        "flowsint_core.core.services": services_mod,
    }
    saved = {name: sys.modules.get(name) for name in mods}
    sys.modules.update(mods)
    return saved


def _restore_modules(saved: Dict[str, Any]) -> None:
    for name, mod in saved.items():
        if mod is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = mod


def test_create_primary_subject_seeds_and_designates() -> None:
    graph: Dict[str, Any] = {"nds": [], "rls": []}
    executor = make_executor(graph)
    designations: List[Any] = []
    saved = _stub_creation_modules(designations)
    try:
        result = executor.create_primary_subject(
            "Kenny Ingram", place_of_residence="Terre Haute, IN"
        )
    finally:
        _restore_modules(saved)
    assert result["status"] == "created"
    assert result["investigation_role"] == "primary_subject"
    assert result["enrichment_allowed"] is True
    assert result["node_id"] == "el-1"
    assert "individual_to_tps" in result["suggested_enrichers"]
    # Node persisted with investigator-seed provenance.
    assert len(graph["nds"]) == 1
    props = graph["nds"][0]["nodeProperties"]
    assert props["full_name"] == "Kenny Ingram"
    assert props["first_name"] == "Kenny"
    assert props["last_name"] == "Ingram"
    assert props["place_of_residence"] == "Terre Haute, IN"
    assert props["city"] == "Terre Haute"
    assert props["state"] == "IN"
    assert props["source"] == "investigator_seed"
    assert props["information_classification"] == "reported"
    assert props["collected_at"]
    # First node lands at the origin, not the (100,100) default pile.
    assert (graph["nds"][0]["x"], graph["nds"][0]["y"]) == (0.0, 0.0)
    # Designation went through the subject service as the AI assistant.
    assert designations and designations[0]["role"] == "primary_subject"
    assert designations[0]["via"] == "chat"
    assert designations[0]["node_uuid"] == "uuid-el-1"


def test_create_primary_subject_reuses_existing_person() -> None:
    graph = {
        "nds": [node("p1", "individual", "Kenny Ingram",
                     {"full_name": "Kenny Ingram"})],
        "rls": [],
    }
    executor = make_executor(graph)
    designations: List[Any] = []
    saved = _stub_creation_modules(designations)
    try:
        result = executor.create_primary_subject("kenny  ingram")
    finally:
        _restore_modules(saved)
    assert result["status"] == "already_exists"
    assert result["node_id"] == "p1"
    assert executor.fake_service.added_nodes == []
    assert len(graph["nds"]) == 1
    assert designations[0]["role"] == "primary_subject"


def test_create_primary_subject_rejects_bad_seed_values() -> None:
    executor = make_executor({"nds": [], "rls": []})
    for kwargs in (
        {"birth_date": "16/10/1991"},
        {"age": 200},
        {"age": "old"},
        {"email": "not-an-email"},
        {"phone": "123"},
    ):
        try:
            executor.create_primary_subject("Kenny Ingram", **kwargs)
        except ValueError:
            pass
        else:  # pragma: no cover
            raise AssertionError(f"expected ValueError for {kwargs}")
    try:
        executor.create_primary_subject("   ")
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected ValueError for empty name")


def test_create_node_duplicate_guard_and_validation() -> None:
    graph: Dict[str, Any] = {"nds": [], "rls": []}
    executor = make_executor(graph)
    saved = _stub_creation_modules([])
    try:
        created = executor.create_node(
            "phone", "812-555-0100", {"phone_number": "8125550100"}
        )
        again = executor.create_node("Phone", "812-555-0100")
        try:
            executor.create_node(
                "individual", "X", {"investigation_role": "primary_subject"}
            )
        except ValueError as exc:
            assert "may not be set at creation" in str(exc)
        else:  # pragma: no cover
            raise AssertionError("expected blocked-property ValueError")
        try:
            executor.create_node("spaceship", "NCC-1701")
        except ValueError as exc:
            assert "unsupported node type" in str(exc)
        else:  # pragma: no cover
            raise AssertionError("expected unsupported-type ValueError")
    finally:
        _restore_modules(saved)
    assert created["status"] == "created"
    assert created["node_type"] == "phone"
    assert again["status"] == "already_exists"
    assert again["node_id"] == created["node_id"]
    assert len(graph["nds"]) == 1
    assert graph["nds"][0]["nodeProperties"]["source"] == "ai_assistant"


def test_create_relationship_guards() -> None:
    graph: Dict[str, Any] = {"nds": [], "rls": []}
    executor = make_executor(graph)
    saved = _stub_creation_modules([])
    try:
        person = executor.create_primary_subject("Kenny Ingram")
        phone = executor.create_node("phone", "812-555-0100")
        made = executor.create_relationship(
            person["node_id"], phone["node_id"], "has phone"
        )
        dup = executor.create_relationship(
            person["node_id"], phone["node_id"], "HAS_PHONE"
        )
        for args in (
            (person["node_id"], person["node_id"], "SELF"),
            (person["node_id"], "missing", "HAS_PHONE"),
            (person["node_id"], phone["node_id"], "bad label!"),
        ):
            try:
                executor.create_relationship(*args)
            except ValueError:
                pass
            else:  # pragma: no cover
                raise AssertionError(f"expected ValueError for {args}")
    finally:
        _restore_modules(saved)
    assert made["status"] == "created"
    assert made["label"] == "HAS_PHONE"
    assert dup["status"] == "already_exists"
    assert len(graph["rls"]) == 1


def test_create_sketch_switches_active_sketch() -> None:
    executor = make_executor({"nds": [], "rls": []})
    previous = executor.resolve_sketch()
    # Switching sketches requires the investigator's explicit ask
    # (2026-12-07 gate); without it create_sketch is refused.
    result = executor.create_sketch(
        "Kenny Ingram investigation", investigator_requested_new=True
    )
    assert result["status"] == "created"
    assert result["previous_sketch_id"] == previous
    assert executor.resolve_sketch() == result["sketch_id"]
    assert result["sketch_id"] != previous


def test_describe_context_empty_sketch_guides_creation() -> None:
    import types as _types

    executor = make_executor({"nds": [], "rls": []})
    # describe_context lists sibling sketches via SketchRepository when
    # an investigation is bound; stub it (no siblings).
    repo_mod = _types.ModuleType(
        "flowsint_core.core.repositories.sketch_repository"
    )

    class FakeSketchRepository:
        def __init__(self, db):
            pass

        def get_by_investigation(self, investigation_id):
            return []

    repo_mod.SketchRepository = FakeSketchRepository
    saved = _stub_creation_modules([])
    sys.modules["flowsint_core.core.repositories.sketch_repository"] = repo_mod
    try:
        context = executor.describe_context()
    finally:
        sys.modules.pop(
            "flowsint_core.core.repositories.sketch_repository", None
        )
        _restore_modules(saved)
    assert "EMPTY" in context
    assert "create_primary_subject" in context


def test_creation_tools_in_schemas() -> None:
    names = {s["function"]["name"] for s in ct.CHAT_TOOL_SCHEMAS}
    assert {
        "create_primary_subject", "create_node",
        "create_relationship", "create_sketch",
    } <= names
    by_name = {s["function"]["name"]: s["function"] for s in ct.CHAT_TOOL_SCHEMAS}
    assert "never invent" in by_name["create_primary_subject"]["description"]


# -- prompt (chat_service.py, text-level) ------------------------------------


def test_chat_service_autonomy_prompt() -> None:
    text = (ROOT / "docker" / "patches" / "chat_service.py").read_text()
    assert "MAX_TOOL_ROUNDS = 12" in text
    addendum_start = text.index("TOOL_SYSTEM_PROMPT_ADDENDUM")
    addendum = text[addendum_start:text.index("MAX_TOOL_ROUNDS")]
    # Autonomy rules (a)-(i) from the directive.
    assert "EXECUTE them with tools" in addendum
    assert "Never ask 'shall" in addendum
    assert "ONLY actions that require asking first are deleting" in addendum
    assert "get_next_steps" in addendum
    assert "mother and father" in addendum
    assert "lived with X from" in addendum
    assert "never call someone a wife" in addendum
    assert "partial" in addendum
    assert "report every promotion" in addendum
    assert "'running'" in addendum
    # The old two-step instructions are gone.
    assert "approved=false, show the proposal" not in addendum
    assert "Never approve a role change" not in addendum
    # Investigation-start guidance: the assistant leads from empty.
    assert "Starting an investigation" in addendum
    assert "create_primary_subject" in addendum
    assert "create_sketch" in addendum
    assert "never tell the user a node must exist" in addendum


class TestToolResultSerialization:
    """Tool results must stay valid JSON within the size cap."""

    def test_oversized_result_stays_valid_json(self) -> None:
        """A 40-step next-steps payload serializes to parseable JSON."""
        import json as _json

        steps = [
            {"id": str(i), "title": "x" * 120, "detail": "y" * 300}
            for i in range(40)
        ]
        text = ct._serialize_tool_result(
            {"next_steps": steps, "count": 40})
        parsed = _json.loads(text)
        assert len(text) <= ct.MAX_TOOL_RESULT_CHARS
        assert parsed.get("truncated") is True

    def test_small_result_unchanged(self) -> None:
        """Small results pass through without a truncation marker."""
        import json as _json

        text = ct._serialize_tool_result({"status": "completed"})
        assert _json.loads(text) == {"status": "completed"}


class TestLowercaseNodeTypes:
    """Graph reads return lowercase nodeType values; tools must cope."""

    def test_canonical_helpers(self) -> None:
        """Type canonicalization handles lowercase graph values."""
        assert ct._canonical_type("individual") == "individual"
        assert ct._canonical_type("Individual") == "individual"
        assert ct._is_individual({"nodeType": "individual"})
        assert ct._is_individual({"nodeType": "Individual"})
        assert not ct._is_individual({"nodeType": "phone"})

    def test_primary_subject_ids_lowercase(self) -> None:
        """Primary-subject detection works with lowercase types."""
        nodes = [
            {"id": "1", "nodeType": "individual", "nodeLabel": "A",
             "nodeProperties": {"investigation_role": "primary_subject"}},
            {"id": "2", "nodeType": "individual", "nodeLabel": "B",
             "nodeProperties": {"investigation_role": "family_member"}},
            {"id": "3", "nodeType": "phone", "nodeLabel": "555",
             "nodeProperties": {"investigation_role": "primary_subject"}},
        ]
        assert ct._primary_subject_ids(nodes) == ["1"]

    def test_family_tree_lowercase(self) -> None:
        """Family-tree layout layers lowercase individuals by generation."""
        nodes = [
            {"id": "p", "nodeType": "individual", "nodeLabel": "Parent",
             "nodeProperties": {"investigation_role": "primary_subject"}},
            {"id": "c", "nodeType": "individual", "nodeLabel": "Child",
             "nodeProperties": {"investigation_role": "family_member"}},
            {"id": "ph", "nodeType": "phone", "nodeLabel": "555",
             "nodeProperties": {}},
        ]
        edges = [
            {"source": "p", "target": "c", "label": "RELATED_TO",
             "properties": {"relationship": "son"}},
            {"source": "p", "target": "ph", "label": "HAS_PHONE",
             "properties": {}},
        ]
        positions = ct.compute_layout(nodes, edges, "family_tree")
        assert positions["c"][1] > positions["p"][1]
        assert positions["ph"][1] > positions["c"][1]


# -- search_nodes + summary visibility (Charlene Cosby case) ----------------
#
# 2026-12-01: the assistant told Mat a person was "not in the graph"
# when she was its most-connected node. The summary capped at 25
# individuals (family crowded her out) and get_graph capped at 60
# nodes in arbitrary order; no name-search tool existed. These tests
# pin the fix.


def crowded_graph() -> Dict[str, List[Dict[str, Any]]]:
    """Subject + 35 family + one high-degree restricted holder."""
    nodes = [
        node("subj", "Individual", "Kenny Ingram", {
            "full_name": "Kenny Ingram",
            "investigation_role": "primary_subject",
            "enrichment_allowed": True,
        }),
        node("holder", "Individual", "Charlene Cosby", {
            "full_name": "Charlene Cosby",
            "investigation_role": "related_person",
            "enrichment_allowed": False,
            "holder_kind": "current",
            "temporal_relevance": "non_overlapping",
            "temporal_basis": "the number changed hands",
            "aliases": ["Connie Cosby"],
        }),
        node("phone", "Phone", "+18128414949"),
    ]
    edges = [
        edge("hp1", "subj", "phone", "HAS_PHONE"),
        edge("hp2", "holder", "phone", "HAS_PHONE"),
    ]
    for i in range(35):
        nodes.append(node(f"fam{i}", "Individual", f"Family Member {i:02d}", {
            "full_name": f"Family Member {i:02d}",
            "investigation_role": "family_member",
            "enrichment_allowed": True,
        }))
        edges.append(edge(f"ef{i}", "subj", f"fam{i}", "RELATED_TO"))
    for i in range(30):
        nodes.append(node(f"hn{i}", "Phone", f"+1812555{i:04d}"))
        edges.append(edge(f"eh{i}", "holder", f"hn{i}", "HAS_PHONE"))
    return {"nds": nodes, "rls": edges}


def test_search_nodes_finds_high_degree_holder() -> None:
    executor = make_executor(crowded_graph())
    result = executor.search_nodes("Charlene Cosby")
    assert result["total_matches"] == 1
    match = result["matches"][0]
    assert match["id"] == "holder"
    assert match["degree"] == 31
    assert match["investigation_role"] == "related_person"
    assert match["temporal_relevance"] == "non_overlapping"
    assert any("+18128414949" in n for n in match["neighbors"])


def test_search_nodes_alias_and_partial() -> None:
    executor = make_executor(crowded_graph())
    assert executor.search_nodes("Connie")["total_matches"] == 1
    assert executor.search_nodes("cosby")["total_matches"] == 1
    assert executor.search_nodes("841-4949")["total_matches"] == 1
    missing = executor.search_nodes("Nobody Here")
    assert missing["total_matches"] == 0
    assert "not in this sketch" in missing["note"]


def test_search_nodes_type_filter() -> None:
    executor = make_executor(crowded_graph())
    result = executor.search_nodes("Cosby", node_type="Phone")
    assert result["total_matches"] == 0


def test_summary_surfaces_most_connected() -> None:
    graph = crowded_graph()
    summary = ct.build_graph_summary(graph["nds"], graph["rls"])
    assert "Most connected individuals:" in summary
    assert "Charlene Cosby (degree 31, related_person)" in summary
    assert "partial list" in summary
    assert "search_nodes" in summary


def test_get_graph_ranking_keeps_holder_visible() -> None:
    graph = crowded_graph()
    executor = make_executor(graph)
    result = executor.get_graph()
    assert result["nodes_truncated"] is True
    labels = [n["label"] for n in result["nodes"]]
    assert "Charlene Cosby" in labels
    assert "search_nodes" in result["note"]


def test_search_nodes_tool_registered() -> None:
    names = {
        schema["function"]["name"] for schema in ct.CHAT_TOOL_SCHEMAS
    }
    assert "search_nodes" in names
    executor = make_executor(crowded_graph())
    import json as _json

    raw = executor.execute("search_nodes", _json.dumps({"query": "Cosby"}))
    parsed = _json.loads(raw)
    assert parsed["total_matches"] == 1


# --- I6: selection from current data ---------------------------------------


def test_prompt_selects_from_current_data_not_next_steps() -> None:
    """Prompt construction: gap-first selection, advisory steps (I6)."""
    source = (ROOT / "docker" / "patches" / "chat_service.py").read_text()
    assert "Select tools from current data" in source
    assert "name the gaps" in source
    assert "advisory input, not an order" in source
    assert "selection rationale" in source
    assert "depart from" in source and "stated reason" in source
    # Mechanical defaults removed.
    assert "then follow get_next_steps" not in source
    assert "run the suggested people-search enrichers" not in source
    assert "run those steps instead of only listing them" not in source
    # Settled-pair absoluteness retained (H1).
    assert "Settled pairs are absolute" in source


def test_annotate_advisory_steps_filters_settled() -> None:
    steps = [
        {"id": "s1", "kind": "launch_enricher", "enricher": "individual_to_tps",
         "node_uuid": "u1", "node_id": "n1", "title": "TPS"},
        {"id": "s2", "kind": "launch_enricher", "enricher": "individual_to_mycase",
         "node_uuid": "u1", "node_id": "n1", "title": "MyCase"},
        {"id": "s3", "kind": "review_merge_candidates", "enricher": None,
         "node_uuid": None, "title": "Merges"},
    ]
    executed = [{"enricher": "individual_to_tps", "target_uuid": "u1"}]
    guidance = {
        "individual_to_mycase": {
            "purpose": "Search Indiana court records.",
            "when_to_use": ["the person has any Indiana tie"],
        },
    }
    actionable, settled = ct.annotate_advisory_steps(steps, executed, guidance)
    assert [s["id"] for s in settled] == ["s1"]
    assert settled[0]["settled"] is True
    assert [s["id"] for s in actionable] == ["s2", "s3"]
    assert actionable[0]["guidance_purpose"] == "Search Indiana court records."
    assert "depart with a stated reason" in actionable[0]["selection_hint"]
    assert all(s["advisory"] is True for s in actionable)


def test_graph_summary_labels_steps_advisory() -> None:
    graph = family_graph()
    summary = ct.build_graph_summary(
        graph["nds"], graph["rls"],
        [{"kind": "launch_enricher", "title": "Run TPS on Jon Doe",
          "enricher": "individual_to_tps"}],
    )
    assert "Advisory next steps" in summary
    assert "not an order" in summary
    assert "Top next steps" not in summary


def test_create_primary_subject_candidates_not_run_list(monkeypatch) -> None:
    executor = make_executor(family_graph())
    monkeypatch.setattr(
        executor, "_find_node_by_type_label", lambda *a, **k: None
    )
    monkeypatch.setattr(
        executor, "_add_graph_node",
        lambda *a, **k: {"node_id": "n1", "uuid": "u1"},
    )
    monkeypatch.setattr(
        executor, "set_investigation_role",
        lambda *a, **k: {"investigation_role": "primary_subject",
                         "enrichment_allowed": True},
    )
    result = executor.create_primary_subject(
        "Jon Doe", place_of_residence="Terre Haute, IN"
    )
    assert result["candidate_enrichers"] == result["suggested_enrichers"]
    assert "follow them" not in result["next_action"]
    assert "guidance" in result["next_action"]
    assert "advisory" in result["next_action"]


# -- create_sketch gate (2026-12-07 defect) ----------------------------------


def test_create_sketch_refused_when_sketch_exists() -> None:
    """Existing sketch + no explicit request -> corrective refusal."""
    executor = make_executor({"nds": [], "rls": []})
    import pytest as _pytest

    with _pytest.raises(ValueError) as excinfo:
        executor.create_sketch("Racheal investigation")
    message = str(excinfo.value)
    assert "already exists" in message
    assert "create_primary_subject" in message
    assert "investigator_requested_new" in message
    assert executor.fake_service.created_sketches == []


def test_create_sketch_allowed_when_investigator_asked() -> None:
    """Explicit investigator request for a new sketch passes."""
    executor = make_executor({"nds": [], "rls": []})
    result = executor.create_sketch(
        "Fresh sketch", investigator_requested_new=True
    )
    assert result["status"] == "created"
    assert len(executor.fake_service.created_sketches) == 1


def test_create_sketch_allowed_when_no_sketch_resolves() -> None:
    """No existing sketch -> creation proceeds without the flag."""
    executor = make_executor({"nds": [], "rls": []})
    executor._explicit_sketch_id = None
    executor._sketch_id = None
    executor._sketch_resolved = True  # resolved to None (no sketches)
    result = executor.create_sketch("First sketch")
    assert result["status"] == "created"


# -- completed-run outcome surfacing (2026-12-07 defect) ----------------------


class _FakeJobService:
    """Job-service stub returning a fixed outcome."""

    def __init__(self, status: str, outcome: Dict[str, Any]) -> None:
        import types as _types

        self._job = _types.SimpleNamespace(status=status, outcome=outcome)

    def get_job(self, job_id: Any) -> Any:
        return self._job


def test_completed_run_result_surfaces_incomplete_reason() -> None:
    """Zero-write incomplete runs carry status + reason + leads."""
    executor = make_executor({"nds": [], "rls": []})
    result = executor._completed_run_result(
        enricher_name="individual_to_tps",
        task_id="t1",
        job_id="j1",
        job_service=_FakeJobService(
            "incomplete",
            {
                "status": "incomplete",
                "reason": "no name-agreeing candidate; 7 lead(s) recorded",
                "leads": [{"name": "A"}, {"name": "B"}],
            },
        ),
        before={"nds": [{"id": "n1"}], "rls": []},
        current={"nds": [{"id": "n1"}], "rls": []},
        before_counts=(1, 0),
        after_counts=(1, 0),
    )
    assert result["outcome_status"] == "incomplete"
    assert "no name-agreeing candidate" in result["outcome_reason"]
    assert result["leads_count"] == 2
    assert "no graph writes" in result["outcome_summary"]
    assert "outcome_summary" in result["report_to_investigator"]


def test_completed_run_result_lists_created_labels() -> None:
    """Created nodes are named in the outcome payload."""
    executor = make_executor({"nds": [], "rls": []})
    result = executor._completed_run_result(
        enricher_name="individual_to_mycase",
        task_id="t2",
        job_id="j2",
        job_service=_FakeJobService("succeeded", {"status": "succeeded"}),
        before={"nds": [{"id": "n1"}], "rls": []},
        current={
            "nds": [
                {"id": "n1"},
                {
                    "id": "n2",
                    "nodeLabel": "Case 84D01",
                    "nodeProperties": {"full_name": "84D01-2209-DN-005902"},
                },
            ],
            "rls": [{"id": "e1"}],
        },
        before_counts=(1, 0),
        after_counts=(2, 1),
    )
    assert result["nodes_added"] == 1
    assert result["created_node_labels"] == ["84D01-2209-DN-005902"]
    assert "succeeded" in result["outcome_summary"]
