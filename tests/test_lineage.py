"""Lineage computation + enricher tree aggregation tests."""
from __future__ import annotations

import importlib.util
import sys
import types
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = (
    ROOT / "docker" / "patches" / "collections"
    / "flowsint-core" / "src" / "flowsint_core" / "core"
)


def _package(name: str) -> types.ModuleType:
    pkg = types.ModuleType(name)
    pkg.__path__ = []  # type: ignore[attr-defined]
    sys.modules[name] = pkg
    return pkg


def _load_lineage():
    _package("flowsint_core")
    _package("flowsint_core.core")
    _package("flowsint_core.core.services")
    _package("flowsint_core.core.graph")
    graph_types = _package("flowsint_core.core.graph.types")
    graph_types.GraphData = object  # type: ignore[attr-defined]
    graph_types.node_props_dict = lambda node: {}  # type: ignore[attr-defined]
    repos = _package("flowsint_core.core.repositories")
    for name in (
        "EnrichmentJobRepository", "InvestigationRepository",
        "PrimarySubjectRepository", "SketchRepository",
    ):
        setattr(repos, name, object)
    base = _package("flowsint_core.core.services.collection_base")

    class _StubBase:  # minimal stand-in for SketchScopedService
        pass

    base.SketchScopedService = _StubBase  # type: ignore[attr-defined]
    spec = importlib.util.spec_from_file_location(
        "flowsint_core.core.services.lineage_service",
        CORE / "services" / "lineage_service.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


lineage_service = _load_lineage()
build_enricher_tree = lineage_service.build_enricher_tree
compute_lineage = lineage_service.compute_lineage
enricher_source_tags = lineage_service.enricher_source_tags
is_record_document = lineage_service.is_record_document


def _dt(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _node(uuid, label, type_="individual", source=None, collected=None, props=None):
    merged = dict(props or {})
    if source:
        merged["source"] = source
    sources = set()
    if source:
        _normalize_tag = lineage_service._normalize_tag

        sources.add(_normalize_tag(source))
    return {
        "uuid": uuid,
        "element_id": f"el-{uuid}",
        "label": label,
        "type": type_,
        "props": merged,
        "sources": sources,
        "collected_at": _dt(collected) if collected else None,
    }


def _edge(eid, source, target, label="RELATED", source_tag=None, collected=None):
    _normalize_tag = lineage_service._normalize_tag

    return {
        "id": eid,
        "element_id": f"el-{eid}",
        "source": source,
        "target": target,
        "label": label,
        "props": {},
        "source_tag": _normalize_tag(source_tag) if source_tag else "",
        "collected_at": _dt(collected) if collected else None,
    }


def _job(jid, enricher, targets, started, completed, status="succeeded",
         created=None, recorded=False, before=None, after=None,
         changed=None, outcome=None, error=None):
    return {
        "id": jid,
        "enricher": enricher,
        "targets": targets,
        "target_labels": [],
        "status": status,
        "started_at": _dt(started),
        "completed_at": _dt(completed),
        "created_at": _dt(started),
        "nodes_before": before,
        "nodes_after": after,
        "records_returned": None,
        "error": error,
        "outcome": outcome or {},
        "outcome_reason": (outcome or {}).get("reason"),
        "sources_checked": (outcome or {}).get("sources_checked") or [],
        "sources_unchecked": (outcome or {}).get("sources_unchecked") or [],
        "suggested_prerequisites": (
            (outcome or {}).get("suggested_prerequisites") or []
        ),
        "recorded": recorded,
        "created_node_ids": created or [],
        "created_edge_ids": [],
        "changed_node_ids": changed or [],
        "evidence_id": None,
    }


def _farrah_graph():
    nodes = [
        _node("farrah", "Farrah L Johnson", source="investigator_seed",
              collected="2026-12-02T13:47:04Z",
              props={"investigation_role": "primary_subject"}),
        _node("case1", "84D01-2209-DN-005902", "courtcase",
              source="indiana_mycase", collected="2026-12-02T14:30:04Z"),
        _node("kover", "Zoltan Kover", source="indiana_mycase",
              collected="2026-12-02T14:30:05Z"),
        _node("leads", "TPS candidate leads: Farrah L Johnson", "document",
              source="truepeoplesearch", collected="2026-12-02T14:32:53Z",
              props={"doc_type": "People Search Leads"}),
        _node("orphan", "Disconnected", collected="2026-12-02T15:00:00Z"),
    ]
    edges = [
        _edge("e1", "farrah", "case1", "INVOLVED_IN", "indiana_mycase",
              "2026-12-02T14:30:04Z"),
        _edge("e2", "case1", "kover", "INVOLVED_IN", "indiana_mycase",
              "2026-12-02T14:30:05Z"),
        _edge("e3", "farrah", "leads", "HAS_RECORD", "truepeoplesearch",
              "2026-12-02T14:32:53Z"),
    ]
    return nodes, edges


def test_source_tag_aliases():
    assert "truepeoplesearch" in enricher_source_tags("individual_to_tps")
    assert "indianamycase" in enricher_source_tags("individual_to_mycase")
    assert "indianamarriagelicenses" in enricher_source_tags("individual_to_imll")


def test_reconstructed_mycase_lineage_depths():
    nodes, edges = _farrah_graph()
    jobs = [
        _job("job-mycase", "individual_to_mycase", ["farrah"],
             "2026-12-02T14:29:43Z", "2026-12-02T14:30:04Z", before=2, after=31),
        _job("job-tps", "individual_to_tps", ["farrah"],
             "2026-12-02T14:32:44Z", "2026-12-02T14:32:53Z",
             status="incomplete", before=42, after=43),
    ]
    lineage = compute_lineage(nodes, edges, jobs, ["farrah"])
    entries = lineage["nodes"]
    assert entries["farrah"]["depth"] == 0
    assert entries["farrah"]["basis"] == "seed"
    assert entries["case1"]["parent_uuid"] == "farrah"
    assert entries["case1"]["basis"] == "reconstructed"
    assert entries["case1"]["via_job_id"] == "job-mycase"
    # Kover hangs below the case that produced him, not the root.
    assert entries["kover"]["parent_uuid"] == "case1"
    assert entries["kover"]["depth"] == 2
    assert entries["leads"]["parent_uuid"] == "farrah"
    assert entries["leads"]["via_enricher"] == "individual_to_tps"
    assert entries["orphan"]["orphan"] is True
    assert entries["orphan"]["depth"] == lineage["stats"]["max_depth"]
    assert lineage["orphans"] == ["orphan"]


def test_spouse_hangs_below_license_record():
    """Live Farrah shape: the spouse individual is created by the
    marriage-license job (linked MARRIED_TO the primary) but was
    discovered through the license record, so he hangs below the
    license, not directly below the primary."""
    nodes = [
        _node("farrah", "Farrah L Johnson", collected="2026-12-02T13:47:04Z",
              props={"investigation_role": "primary_subject"}),
        _node("license", "Marriage - . 2019-0000648", "license",
              source="indiana_marriage_licenses", collected="2026-12-02T14:30:40Z"),
        _node("kover", "Zoltan Kover", source="indiana_marriage_licenses",
              collected="2026-12-02T14:31:45Z"),
        _node("case1", "84D01-2209-DN-005902", "courtcase",
              source="indiana_mycase", collected="2026-12-02T14:30:04Z"),
    ]
    edges = [
        _edge("e1", "farrah", "license", "HOLDS_LICENSE",
              "indiana_marriage_licenses", "2026-12-02T14:30:40Z"),
        _edge("e2", "farrah", "kover", "MARRIED_TO",
              "indiana_marriage_licenses", "2026-12-02T14:30:40Z"),
        _edge("e3", "kover", "license", "HOLDS_LICENSE",
              "indiana_marriage_licenses", "2026-12-02T14:30:40Z"),
        _edge("e4", "farrah", "case1", "INVOLVED_IN", "indiana_mycase",
              "2026-12-02T14:30:04Z"),
        _edge("e5", "kover", "case1", "INVOLVED_IN", "indiana_mycase",
              "2026-12-02T14:30:04Z"),
    ]
    jobs = [
        _job("job-mycase", "individual_to_mycase", ["farrah"],
             "2026-12-02T14:29:43Z", "2026-12-02T14:30:04Z", before=2, after=31),
        _job("job-imll", "individual_to_imll", ["farrah"],
             "2026-12-02T14:30:13Z", "2026-12-02T14:30:40Z", before=31, after=36),
    ]
    lineage = compute_lineage(nodes, edges, jobs, ["farrah"])
    assert lineage["nodes"]["license"]["parent_uuid"] == "farrah"
    assert lineage["nodes"]["kover"]["via_job_id"] == "job-imll"
    assert lineage["nodes"]["kover"]["parent_uuid"] == "license"
    assert lineage["nodes"]["kover"]["depth"] == 2
    assert lineage["nodes"]["case1"]["parent_uuid"] == "farrah"


def test_strict_window_beats_grace_window_for_back_to_back_runs():
    """Two runs of one enricher minutes apart: a node collected
    during the second run belongs to it, not to the first run's
    grace window."""
    nodes = [
        _node("farrah", "Farrah L Johnson", collected="2026-12-02T13:47:04Z",
              props={"investigation_role": "primary_subject"}),
        _node("leads", "TPS candidate leads", "document",
              source="truepeoplesearch", collected="2026-12-02T14:32:53Z",
              props={"doc_type": "People Search Leads"}),
    ]
    edges = [
        _edge("e1", "farrah", "leads", "HAS_RECORD", "truepeoplesearch",
              "2026-12-02T14:32:53Z"),
    ]
    jobs = [
        _job("job-early", "individual_to_tps", ["farrah"],
             "2026-12-02T14:28:33Z", "2026-12-02T14:29:34Z", before=2, after=2),
        _job("job-late", "individual_to_tps", ["farrah"],
             "2026-12-02T14:32:44Z", "2026-12-02T14:32:53Z",
             status="incomplete", before=42, after=43),
    ]
    lineage = compute_lineage(nodes, edges, jobs, ["farrah"])
    assert lineage["nodes"]["leads"]["via_job_id"] == "job-late"


def test_orphan_subtree_hangs_below_orphan():
    """A job target disconnected from the roots is an orphan; its
    created children must sit below it, not above."""
    nodes = [
        _node("root", "Root", collected="2026-12-02T10:00:00Z",
              props={"investigation_role": "primary_subject"}),
        _node("a", "A", collected="2026-12-02T10:05:00Z"),
        _node("stray", "Stray Target", collected="2026-12-02T09:00:00Z"),
        _node("stray-child", "Stray Child", source="truepeoplesearch",
              collected="2026-12-02T10:10:00Z"),
    ]
    edges = [
        _edge("e1", "root", "a"),
        _edge("e2", "stray", "stray-child", source_tag="truepeoplesearch",
              collected="2026-12-02T10:10:00Z"),
    ]
    jobs = [
        _job("job-stray", "individual_to_tps", ["stray"],
             "2026-12-02T10:09:00Z", "2026-12-02T10:11:00Z", before=3, after=4),
    ]
    lineage = compute_lineage(nodes, edges, jobs, ["root"])
    assert lineage["nodes"]["stray"]["orphan"] is True
    assert lineage["nodes"]["stray-child"]["parent_uuid"] == "stray"
    assert (
        lineage["nodes"]["stray-child"]["depth"]
        > lineage["nodes"]["stray"]["depth"]
    )
    assert lineage["nodes"]["stray"]["depth"] > lineage["nodes"]["a"]["depth"]


def test_recorded_delta_beats_reconstruction():
    nodes, edges = _farrah_graph()
    jobs = [
        _job("job-old", "individual_to_mycase", ["farrah"],
             "2026-12-02T14:29:43Z", "2026-12-02T14:30:04Z"),
        _job("job-new", "individual_to_mycase", ["farrah"],
             "2026-12-02T16:00:00Z", "2026-12-02T16:01:00Z",
             created=["case1", "kover"], recorded=True),
    ]
    lineage = compute_lineage(nodes, edges, jobs, ["farrah"])
    assert lineage["nodes"]["case1"]["basis"] == "recorded"
    assert lineage["nodes"]["case1"]["via_job_id"] == "job-new"
    assert lineage["nodes"]["kover"]["parent_uuid"] == "case1"


def test_bfs_fallback_parent_is_earliest_neighbor():
    nodes = [
        _node("root", "Root", collected="2026-12-02T10:00:00Z",
              props={"investigation_role": "primary_subject"}),
        _node("a", "A", collected="2026-12-02T10:05:00Z"),
        _node("b", "B", collected="2026-12-02T10:06:00Z"),
    ]
    edges = [
        _edge("e1", "root", "b"),
        _edge("e2", "root", "a"),
        _edge("e3", "a", "b"),
    ]
    lineage = compute_lineage(nodes, edges, [], ["root"])
    assert lineage["nodes"]["a"]["basis"] == "bfs"
    assert lineage["nodes"]["a"]["parent_uuid"] == "root"
    assert lineage["nodes"]["b"]["parent_uuid"] == "root"
    assert lineage["nodes"]["b"]["depth"] == 1


def test_enricher_tree_counts_and_record_documents():
    nodes, edges = _farrah_graph()
    jobs = [
        _job("job-mycase", "individual_to_mycase", ["farrah"],
             "2026-12-02T14:29:43Z", "2026-12-02T14:30:04Z", before=2, after=31),
        _job("job-tps", "individual_to_tps", ["farrah"],
             "2026-12-02T14:32:44Z", "2026-12-02T14:32:53Z",
             status="incomplete", before=42, after=43),
    ]
    lineage = compute_lineage(nodes, edges, jobs, ["farrah"])
    tree = build_enricher_tree(jobs, lineage, nodes, edges)
    by_name = {g["enricher"]: g for g in tree}
    mycase_run = by_name["individual_to_mycase"]["runs"][0]
    assert mycase_run["target"]["label"] == "Farrah L Johnson"
    assert mycase_run["created_count"] == 2
    assert mycase_run["created_edges"] == 2
    assert mycase_run["basis"] == "reconstructed"
    tps_run = by_name["individual_to_tps"]["runs"][0]
    # Leads document is listed but does not count as a created entity.
    assert tps_run["created_count"] == 0
    assert tps_run["record_documents"] == 1
    assert tps_run["created_total"] == 1
    assert tps_run["status"] == "incomplete"


def test_record_document_detection():
    leads = _node("d1", "TPS candidate leads", "document",
                  props={"doc_type": "People Search Leads"})
    evidence = _node("d2", "Evidence capture", "document",
                     props={"doc_type": "evidence_capture"})
    assert is_record_document(leads) is True
    assert is_record_document(evidence) is False


def test_multi_target_job_partitions_created_nodes():
    nodes = [
        _node("r1", "Root One", collected="2026-12-02T10:00:00Z",
              props={"investigation_role": "primary_subject"}),
        _node("r2", "Root Two", collected="2026-12-02T10:00:00Z",
              props={"investigation_role": "primary_subject"}),
        _node("c1", "Child One", source="truepeoplesearch",
              collected="2026-12-02T10:05:00Z"),
        _node("c2", "Child Two", source="truepeoplesearch",
              collected="2026-12-02T10:06:00Z"),
    ]
    edges = [
        _edge("e1", "r1", "c1", source_tag="truepeoplesearch",
              collected="2026-12-02T10:05:00Z"),
        _edge("e2", "r2", "c2", source_tag="truepeoplesearch",
              collected="2026-12-02T10:06:00Z"),
    ]
    jobs = [
        _job("job-batch", "individual_to_tps", ["r1", "r2"],
             "2026-12-02T10:04:00Z", "2026-12-02T10:07:00Z",
             created=["c1", "c2"], recorded=True),
    ]
    lineage = compute_lineage(nodes, edges, jobs, ["r1", "r2"])
    tree = build_enricher_tree(jobs, lineage, nodes, edges)
    runs = tree[0]["runs"]
    assert len(runs) == 2
    by_target = {r["target"]["uuid"]: r for r in runs}
    assert [n["uuid"] for n in by_target["r1"]["created_nodes"]] == ["c1"]
    assert [n["uuid"] for n in by_target["r2"]["created_nodes"]] == ["c2"]
    # runs_count counts expanded run entries; jobs_count the jobs.
    assert tree[0]["runs_count"] == 2
    assert tree[0]["jobs_count"] == 1
    assert tree[0]["settled_pairs"] == 2


def _multi_level_graph():
    """Primary -> TPS creates phone + record doc -> phone run
    creates a location; a reconstructed MyCase run adds a case."""
    nodes = [
        _node("primary", "Jane Doe", collected="2026-12-02T10:00:00Z",
              props={"investigation_role": "primary_subject"}),
        _node("phone", "812-555-0100", "phone", source="truepeoplesearch",
              collected="2026-12-02T10:05:00Z"),
        _node("record", "TPS search record: Jane Doe", "document",
              source="truepeoplesearch", collected="2026-12-02T10:05:00Z",
              props={"doc_type": "People Search Record"}),
        _node("loc", "Terre Haute, IN", "location", source="carrier_lookup",
              collected="2026-12-02T10:10:00Z"),
        _node("case1", "84D01-2209-DN-005902", "courtcase",
              source="indiana_mycase", collected="2026-12-02T10:21:00Z"),
    ]
    edges = [
        _edge("e1", "primary", "phone", "HAS_PHONE", "truepeoplesearch",
              "2026-12-02T10:05:00Z"),
        _edge("e2", "primary", "record", "HAS_RECORD", "truepeoplesearch",
              "2026-12-02T10:05:00Z"),
        _edge("e3", "phone", "loc", "LOCATED_AT", "carrier_lookup",
              "2026-12-02T10:10:00Z"),
        _edge("e4", "primary", "case1", "INVOLVED_IN", "indiana_mycase",
              "2026-12-02T10:21:00Z"),
    ]
    jobs = [
        _job("job-tps", "individual_to_tps", ["primary"],
             "2026-12-02T10:04:00Z", "2026-12-02T10:06:00Z",
             created=["phone", "record"], changed=["primary"],
             recorded=True, before=1, after=3),
        _job("job-phone", "phone_to_validator", ["phone"],
             "2026-12-02T10:09:00Z", "2026-12-02T10:11:00Z",
             status="incomplete", created=["loc"], changed=["phone"],
             recorded=True, before=3, after=4,
             outcome={
                 "status": "incomplete",
                 "reason": "carrier lookup unavailable",
                 "sources_checked": ["thisnumber"],
                 "sources_unchecked": [
                     {"source": "carrier", "reason": "no key configured"}
                 ],
             }),
        _job("job-mycase", "individual_to_mycase", ["primary"],
             "2026-12-02T10:20:00Z", "2026-12-02T10:22:00Z",
             before=4, after=5),
        _job("job-update", "individual_to_thatsthem", ["primary"],
             "2026-12-02T10:30:00Z", "2026-12-02T10:31:00Z",
             created=[], changed=["primary"], recorded=True,
             before=5, after=5),
    ]
    return nodes, edges, jobs


def test_multi_level_tree_settled_updated_and_evidence():
    nodes, edges, jobs = _multi_level_graph()
    lineage = compute_lineage(nodes, edges, jobs, ["primary"])
    entries = lineage["nodes"]
    assert entries["phone"]["depth"] == 1
    assert entries["record"]["depth"] == 1
    assert entries["loc"]["parent_uuid"] == "phone"
    assert entries["loc"]["depth"] == 2
    assert entries["case1"]["basis"] == "reconstructed"

    tree = build_enricher_tree(
        jobs, lineage, nodes, edges,
        evidence_by_job={"job-tps": "ev-tps", "job-phone": "ev-phone"},
    )
    by_name = {g["enricher"]: g for g in tree}
    tps_run = by_name["individual_to_tps"]["runs"][0]
    assert tps_run["created_count"] == 1
    assert tps_run["record_documents"] == 1
    assert [n["uuid"] for n in tps_run["updated_nodes"]] == ["primary"]
    assert tps_run["updated_count"] == 1
    assert tps_run["state"] == "executed"
    assert tps_run["last_status"] == "succeeded"
    assert tps_run["retryable"] is False
    assert tps_run["run_count"] == 1
    assert tps_run["is_latest"] is True
    assert tps_run["evidence_id"] == "ev-tps"
    assert tps_run["canonical_target_uuid"] == "primary"

    phone_run = by_name["phone_to_validator"]["runs"][0]
    assert [n["uuid"] for n in phone_run["created_nodes"]] == ["loc"]
    assert [n["uuid"] for n in phone_run["updated_nodes"]] == ["phone"]
    assert phone_run["status"] == "incomplete"
    assert phone_run["outcome_reason"] == "carrier lookup unavailable"
    assert phone_run["sources_unchecked"] == [
        {"source": "carrier", "reason": "no key configured"}
    ]
    assert phone_run["evidence_id"] == "ev-phone"

    # Update-only run: visible through updated_nodes, not a no-op.
    update_run = by_name["individual_to_thatsthem"]["runs"][0]
    assert update_run["created_count"] == 0
    assert update_run["updated_count"] == 1
    assert by_name["individual_to_thatsthem"]["total_updated"] == 1


def test_settled_pair_run_count_and_retryable():
    nodes, edges, _jobs = _multi_level_graph()
    jobs = [
        _job("job-fail", "individual_to_tps", ["primary"],
             "2026-12-02T10:04:00Z", "2026-12-02T10:05:00Z",
             status="failed", created=[], changed=[], recorded=True,
             error="chrome exploded"),
        _job("job-retry", "individual_to_tps", ["primary"],
             "2026-12-02T11:04:00Z", "2026-12-02T11:06:00Z",
             status="succeeded", created=["phone"], recorded=True),
        _job("job-hibp-fail", "email_to_hibp", ["primary"],
             "2026-12-02T12:00:00Z", "2026-12-02T12:01:00Z",
             status="failed", created=[], recorded=True,
             error="rate limited"),
    ]
    lineage = compute_lineage(nodes, edges, jobs, ["primary"])
    tree = build_enricher_tree(jobs, lineage, nodes, edges)
    by_name = {g["enricher"]: g for g in tree}
    tps_runs = {r["job_id"]: r for r in by_name["individual_to_tps"]["runs"]}
    assert tps_runs["job-fail"]["run_count"] == 2
    assert tps_runs["job-fail"]["is_latest"] is False
    assert tps_runs["job-retry"]["is_latest"] is True
    assert tps_runs["job-retry"]["retryable"] is False
    # Latest job succeeded, so the pair is not retryable.
    assert by_name["individual_to_tps"]["retryable_pairs"] == 0
    assert by_name["individual_to_tps"]["settled_pairs"] == 1
    hibp_run = by_name["email_to_hibp"]["runs"][0]
    assert hibp_run["retryable"] is True
    assert hibp_run["error"] == "rate limited"
    assert by_name["email_to_hibp"]["retryable_pairs"] == 1


def test_merged_target_canonicalizes_to_survivor():
    nodes = [
        _node("survivor", "Jane Doe", collected="2026-12-02T10:00:00Z",
              props={
                  "investigation_role": "primary_subject",
                  "merged_from": [{"uuid": "dup-uuid"}],
              }),
        _node("breach", "Breach: Example", "breach", source="hibp",
              collected="2026-12-02T10:05:00Z"),
    ]
    edges = [
        _edge("e1", "survivor", "breach", "FOUND_IN_BREACH", "hibp",
              "2026-12-02T10:05:00Z"),
    ]
    jobs = [
        _job("job-hibp", "email_to_hibp", ["dup-uuid"],
             "2026-12-02T10:04:00Z", "2026-12-02T10:06:00Z",
             created=["breach"], recorded=True),
    ]
    lineage = compute_lineage(nodes, edges, jobs, ["survivor"])
    assert lineage["nodes"]["breach"]["parent_uuid"] == "survivor"
    tree = build_enricher_tree(jobs, lineage, nodes, edges)
    run = tree[0]["runs"][0]
    assert run["canonical_target_uuid"] == "survivor"
    assert run["target"]["uuid"] == "survivor"
    assert [n["uuid"] for n in run["created_nodes"]] == ["breach"]


def test_bfs_fallback_attributes_to_parent_job():
    nodes = [
        _node("root", "Root", collected="2026-12-02T10:00:00Z",
              props={"investigation_role": "primary_subject"}),
        _node("a", "A", source="truepeoplesearch",
              collected="2026-12-02T10:05:00Z"),
        # Collected long after the job window (reconstruction
        # tiers skip it) but carries the enricher's source tag.
        _node("b", "B", source="truepeoplesearch",
              collected="2026-12-02T18:00:00Z"),
    ]
    edges = [
        _edge("e1", "root", "a", source_tag="truepeoplesearch",
              collected="2026-12-02T10:05:00Z"),
        _edge("e2", "a", "b", source_tag="truepeoplesearch",
              collected="2026-12-02T18:00:00Z"),
    ]
    jobs = [
        _job("job-tps", "individual_to_tps", ["root"],
             "2026-12-02T10:04:00Z", "2026-12-02T10:06:00Z",
             created=["a"], recorded=True),
    ]
    lineage = compute_lineage(nodes, edges, jobs, ["root"])
    assert lineage["nodes"]["b"]["basis"] == "bfs"
    assert lineage["nodes"]["b"]["via_job_id"] == "job-tps"
    tree = build_enricher_tree(jobs, lineage, nodes, edges)
    created = [n["uuid"] for n in tree[0]["runs"][0]["created_nodes"]]
    assert created == ["a", "b"]


def test_deep_chain_depths_are_iterative():
    depth_target = 3000
    nodes = [
        _node("n0", "Root", collected="2026-12-02T10:00:00Z",
              props={"investigation_role": "primary_subject"}),
    ]
    edges = []
    for index in range(1, depth_target + 1):
        nodes.append(_node(f"n{index}", f"Node {index}",
                           collected="2026-12-02T10:00:00Z"))
        edges.append(_edge(f"e{index}", f"n{index - 1}", f"n{index}"))
    lineage = compute_lineage(nodes, edges, [], ["n0"])
    assert lineage["nodes"][f"n{depth_target}"]["depth"] == depth_target
    assert lineage["stats"]["max_depth"] == depth_target
