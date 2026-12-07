"""Tests for LineageService + enricher tree (Track I3).

Covers the multi-level derivation shape (primary -> TPS run
creates phone + record document -> phone run creates a
location), reconstructed attribution, merged-target
canonicalization, update-only runs surfacing updated_nodes,
H1 settled fields, run-evidence linking, truncation
reporting, and iterative depth computation on deep chains.
"""

from datetime import datetime, timezone

from flowsint_core.core.enums import EnrichmentJobStatus, InvestigationRole
from flowsint_core.core.graph import GraphData
from flowsint_core.core.models import EnrichmentJob, PrimarySubject
from flowsint_core.core.repositories import (
    EnrichmentJobRepository,
    InvestigationRepository,
    PrimarySubjectRepository,
    SketchRepository,
)
from flowsint_core.core.services.evidence_service import create_evidence_service
from flowsint_core.core.services.lineage_service import (
    LineageService,
    build_enricher_tree,
    compute_lineage,
)

from .collections_helpers import (
    fake_graph_factory,
    make_edge,
    make_node,
    make_sketch,
)

PRIMARY = "11111111-1111-1111-1111-111111111111"
PHONE = "22222222-2222-2222-2222-222222222222"
RECORD = "33333333-3333-3333-3333-333333333333"
LOCATION = "44444444-4444-4444-4444-444444444444"
CASE = "55555555-5555-5555-5555-555555555555"
BREACH = "66666666-6666-6666-6666-666666666666"
MERGED_DUP = "77777777-7777-7777-7777-777777777777"


def _dt(hour: int, minute: int) -> datetime:
    return datetime(2026, 12, 2, hour, minute, tzinfo=timezone.utc)


def _graph() -> GraphData:
    nodes = [
        make_node(
            PRIMARY,
            "Jane Doe",
            "individual",
            {
                "investigation_role": "primary_subject",
                "collected_at": "2026-12-02T10:00:00+00:00",
                "merged_from": [{"uuid": MERGED_DUP}],
            },
        ),
        make_node(
            PHONE,
            "812-555-0100",
            "phone",
            {
                "source": "truepeoplesearch",
                "source_url": "https://www.truepeoplesearch.com/results?x=1",
                "collected_at": "2026-12-02T10:05:00+00:00",
            },
        ),
        make_node(
            RECORD,
            "TPS search record: Jane Doe",
            "document",
            {
                "source": "truepeoplesearch",
                "doc_type": "People Search Record",
                "collected_at": "2026-12-02T10:05:00+00:00",
            },
        ),
        make_node(
            LOCATION,
            "Terre Haute, IN",
            "location",
            {
                "source": "carrier_lookup",
                "collected_at": "2026-12-02T10:10:00+00:00",
            },
        ),
        make_node(
            CASE,
            "84D01-2209-DN-005902",
            "courtcase",
            {
                "source": "indiana_mycase",
                "collected_at": "2026-12-02T10:21:00+00:00",
            },
        ),
        make_node(
            BREACH,
            "Breach: Example",
            "breach",
            {
                "source": "hibp",
                "collected_at": "2026-12-02T10:35:00+00:00",
            },
        ),
    ]
    by_uuid = {node.uuid: node for node in nodes}
    edges = [
        make_edge(
            "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            by_uuid[PRIMARY].id,
            by_uuid[PHONE].id,
            "HAS_PHONE",
        ),
        make_edge(
            "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            by_uuid[PRIMARY].id,
            by_uuid[RECORD].id,
            "HAS_RECORD",
        ),
        make_edge(
            "cccccccc-cccc-cccc-cccc-cccccccccccc",
            by_uuid[PHONE].id,
            by_uuid[LOCATION].id,
            "LOCATED_AT",
        ),
        make_edge(
            "dddddddd-dddd-dddd-dddd-dddddddddddd",
            by_uuid[PRIMARY].id,
            by_uuid[CASE].id,
            "INVOLVED_IN",
        ),
        make_edge(
            "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee",
            by_uuid[PRIMARY].id,
            by_uuid[BREACH].id,
            "FOUND_IN_BREACH",
        ),
    ]
    # Edge provenance tags drive reconstructed attribution.
    edges[0].properties = {"source": "truepeoplesearch"}
    edges[1].properties = {"source": "truepeoplesearch"}
    edges[2].properties = {"source": "carrier_lookup"}
    edges[3].properties = {"source": "indiana_mycase"}
    edges[4].properties = {"source": "hibp"}
    return GraphData(nodes=nodes, edges=edges)


def _add_job(db_session, sketch_id, enricher, targets, status, started,
             completed, outcome=None, labels=None, error=None):
    job = EnrichmentJob(
        sketch_id=sketch_id,
        enricher_name=enricher,
        target_node_uuids=list(targets),
        target_labels=list(labels or []),
        status=status,
        outcome=outcome,
        error=error,
        started_at=started,
        completed_at=completed,
        nodes_before=1,
        nodes_after=6,
    )
    db_session.add(job)
    db_session.flush()
    return job


def _service(db_session, graph=None):
    return LineageService(
        db=db_session,
        sketch_repo=SketchRepository(db_session),
        investigation_repo=InvestigationRepository(db_session),
        job_repo=EnrichmentJobRepository(db_session),
        subject_repo=PrimarySubjectRepository(db_session),
        graph_service_factory=fake_graph_factory(graph or _graph()),
    )


def _seed(db_session):
    user_id, sketch_id = make_sketch(db_session)
    db_session.add(
        PrimarySubject(
            sketch_id=sketch_id,
            node_uuid=PRIMARY,
            node_label="Jane Doe",
            role=InvestigationRole.PRIMARY_SUBJECT,
            enrichment_allowed=True,
        )
    )
    jobs = {}
    jobs["tps"] = _add_job(
        db_session, sketch_id, "individual_to_tps", [PRIMARY],
        EnrichmentJobStatus.SUCCEEDED, _dt(10, 4), _dt(10, 6),
        outcome={
            "graph_delta": {
                "created_node_ids": [PHONE, RECORD],
                "created_edge_ids": [],
                "changed_node_ids": [PRIMARY],
            }
        },
        labels=["Jane Doe"],
    )
    jobs["phone"] = _add_job(
        db_session, sketch_id, "phone_to_validator", [PHONE],
        EnrichmentJobStatus.INCOMPLETE, _dt(10, 9), _dt(10, 11),
        outcome={
            "status": "incomplete",
            "reason": "carrier lookup unavailable",
            "sources_checked": ["thisnumber"],
            "sources_unchecked": [
                {"source": "carrier", "reason": "no key configured"}
            ],
            "graph_delta": {
                "created_node_ids": [LOCATION],
                "created_edge_ids": [],
                "changed_node_ids": [PHONE],
            },
        },
        labels=["812-555-0100"],
    )
    jobs["mycase"] = _add_job(
        db_session, sketch_id, "individual_to_mycase", [PRIMARY],
        EnrichmentJobStatus.SUCCEEDED, _dt(10, 20), _dt(10, 22),
        labels=["Jane Doe"],
    )
    jobs["update"] = _add_job(
        db_session, sketch_id, "individual_to_thatsthem", [PRIMARY],
        EnrichmentJobStatus.SUCCEEDED, _dt(10, 30), _dt(10, 31),
        outcome={
            "graph_delta": {
                "created_node_ids": [],
                "created_edge_ids": [],
                "changed_node_ids": [PRIMARY],
            }
        },
        labels=["Jane Doe"],
    )
    jobs["hibp"] = _add_job(
        db_session, sketch_id, "email_to_hibp", [MERGED_DUP],
        EnrichmentJobStatus.SUCCEEDED, _dt(10, 34), _dt(10, 36),
        outcome={
            "graph_delta": {
                "created_node_ids": [BREACH],
                "created_edge_ids": [],
                "changed_node_ids": [],
            }
        },
        labels=["Jane Doe"],
    )
    db_session.commit()
    return user_id, sketch_id, jobs


def test_multi_level_tree_shape_settled_and_updated(db_session):
    user_id, sketch_id, jobs = _seed(db_session)
    evidence = create_evidence_service(db_session).create_run_evidence(
        sketch_id,
        jobs["tps"].id,
        "individual_to_tps",
        ["Jane Doe"],
        [PRIMARY],
        created_node_uuids=[PHONE, RECORD],
        changed_node_uuids=[PRIMARY],
        records_returned=2,
        status="succeeded",
        outcome={
            "source_url": "https://www.truepeoplesearch.com/results?x=1",
            "sources_checked": ["truepeoplesearch"],
        },
        created_by=user_id,
    )

    payload = _service(db_session).get_enricher_tree(sketch_id, user_id)
    assert payload["truncated"] is False
    by_name = {g["enricher"]: g for g in payload["enrichers"]}

    tps_run = by_name["individual_to_tps"]["runs"][0]
    assert tps_run["created_count"] == 1
    assert tps_run["record_documents"] == 1
    assert [n["uuid"] for n in tps_run["updated_nodes"]] == [PRIMARY]
    assert tps_run["state"] == "executed"
    assert tps_run["last_status"] == "succeeded"
    assert tps_run["retryable"] is False
    assert tps_run["run_count"] == 1
    assert tps_run["evidence_id"] == str(evidence.id)
    assert tps_run["canonical_target_uuid"] == PRIMARY

    phone_run = by_name["phone_to_validator"]["runs"][0]
    assert [n["uuid"] for n in phone_run["created_nodes"]] == [LOCATION]
    assert [n["uuid"] for n in phone_run["updated_nodes"]] == [PHONE]
    assert phone_run["outcome_reason"] == "carrier lookup unavailable"
    assert phone_run["sources_unchecked"] == [
        {"source": "carrier", "reason": "no key configured"}
    ]

    mycase_run = by_name["individual_to_mycase"]["runs"][0]
    assert mycase_run["basis"] == "reconstructed"
    assert [n["uuid"] for n in mycase_run["created_nodes"]] == [CASE]

    update_run = by_name["individual_to_thatsthem"]["runs"][0]
    assert update_run["created_count"] == 0
    assert update_run["updated_count"] == 1

    # The hibp job targeted the merged-away duplicate; the tree
    # canonicalizes it onto the surviving primary.
    hibp_run = by_name["email_to_hibp"]["runs"][0]
    assert hibp_run["canonical_target_uuid"] == PRIMARY
    assert hibp_run["target"]["uuid"] == PRIMARY
    assert [n["uuid"] for n in hibp_run["created_nodes"]] == [BREACH]

    lineage = _service(db_session).get_lineage(sketch_id, user_id)
    entries = lineage["nodes"]
    assert entries[PHONE]["depth"] == 1
    assert entries[LOCATION]["parent_uuid"] == PHONE
    assert entries[LOCATION]["depth"] == 2
    assert entries[CASE]["basis"] == "reconstructed"
    assert lineage["truncated"] is False


def test_tree_reports_truncation(db_session):
    user_id, sketch_id, _jobs = _seed(db_session)
    payload = _service(db_session).get_enricher_tree(
        sketch_id, user_id, limit=2
    )
    assert payload["truncated"] is True
    assert payload["job_limit"] == 2
    assert payload["stats"]["jobs_returned"] == 2
    assert payload["stats"]["truncated"] is True


def _plain_node(uuid, label, type_="individual", source=None,
                collected=None, props=None):
    merged = dict(props or {})
    if source:
        merged["source"] = source
    return {
        "uuid": uuid,
        "element_id": f"el-{uuid}",
        "label": label,
        "type": type_,
        "props": merged,
        "sources": {source.replace("-", "").replace("_", "")} if source else set(),
        "collected_at": collected,
    }


def test_deep_chain_depths_iterative():
    depth_target = 2500
    nodes = [
        _plain_node(
            "n0", "Root", collected=_dt(10, 0),
            props={"investigation_role": "primary_subject"},
        )
    ]
    edges = []
    for index in range(1, depth_target + 1):
        nodes.append(_plain_node(f"n{index}", f"Node {index}",
                                 collected=_dt(10, 0)))
        edges.append({
            "id": f"e{index}",
            "element_id": f"el-e{index}",
            "source": f"n{index - 1}",
            "target": f"n{index}",
            "label": "RELATED",
            "props": {},
            "source_tag": "",
            "collected_at": None,
        })
    lineage = compute_lineage(nodes, edges, [], ["n0"])
    assert lineage["nodes"][f"n{depth_target}"]["depth"] == depth_target
    tree = build_enricher_tree([], lineage, nodes, edges)
    assert tree == []
