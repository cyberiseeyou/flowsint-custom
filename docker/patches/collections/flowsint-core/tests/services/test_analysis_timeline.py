"""Tests for the structured timeline builders (Wave 3 F3)."""
from flowsint_core.core.services.analysis_generation import (
    _parse_date_value,
    build_timeline,
    build_timeline_activity,
    build_timeline_events,
    build_timeline_highlights,
    build_timeline_lanes,
)


def _node(node_id, uuid, label, node_type, props=None):
    return {
        "id": node_id,
        "uuid": uuid,
        "nodeLabel": label,
        "nodeType": node_type,
        "nodeProperties": props or {},
    }


def _edge(edge_id, uuid, source, target, label, props=None):
    return {
        "id": edge_id,
        "uuid": uuid,
        "source": source,
        "target": target,
        "label": label,
        "properties": props or {},
    }


def _farrah_graph():
    farrah = _node(
        "n-farrah",
        "u-farrah",
        "Farrah L Johnson",
        "individual",
        {"investigation_role": "primary_subject", "age": 50},
    )
    kover = _node("n-kover", "u-kover", "Zoltan Kover", "individual", {})
    case = _node(
        "n-case",
        "u-case",
        "84D01-2209-DN-005902",
        "courtcase",
        {
            "filing_date": "09/19/2022",
            "case_type": "DN - Domestic Relations without Children",
            "status": "Decided",
            "parties": ["Johnson, Farrah", "Kover, Zoltan"],
            "source": "indiana_mycase",
            "evidence": (
                "CaseStatusDate: 11/22/2022\n"
                "1. EventDate=09/20/2022; EventType=PDM; "
                "Description=Petition for Dissolution of Marriage Filed\n"
                "2. EventDate=11/22/2022; EventType=ORD; "
                "Description=Decree of Dissolution Issued\n"
            ),
        },
    )
    license_node = _node(
        "n-license",
        "u-license",
        "Marriage - . 2019-0000648",
        "license",
        {
            "license_type": "Marriage",
            "issued_date": "12/13/2019",
            "source": "indiana_marriage_licenses",
        },
    )
    old_case = _node(
        "n-old",
        "u-old",
        "84E05-9901-SC-000300",
        "courtcase",
        {"filing_date": "01/20/1999", "source": "indiana_mycase"},
    )
    nodes = [farrah, kover, case, license_node, old_case]
    edges = [
        _edge("e1", "ue1", "n-farrah", "n-case", "INVOLVED_IN"),
        _edge("e2", "ue2", "n-kover", "n-case", "INVOLVED_IN"),
        _edge("e3", "ue3", "n-farrah", "n-license", "HOLDS_LICENSE"),
        _edge("e4", "ue4", "n-kover", "n-license", "HOLDS_LICENSE"),
        _edge(
            "e5",
            "ue5",
            "n-farrah",
            "n-kover",
            "MARRIED_TO",
            {"source_reported_at": "12/13/2019", "source": "indiana_marriage_licenses"},
        ),
        _edge("e6", "ue6", "n-farrah", "n-old", "INVOLVED_IN"),
    ]
    return nodes, edges


def test_parse_us_court_date_and_year_precision():
    parsed = _parse_date_value("09/19/2022")
    assert parsed == {
        "start": "2022-09-19",
        "end": "2022-09-19",
        "precision": "day",
        "label": "2022-09-19",
    }
    year = _parse_date_value("2019")
    assert year["start"] == "2019-01-01"
    assert year["end"] == "2019-12-31"
    assert year["precision"] == "year"
    assert _parse_date_value("not a date") is None


def test_dissolution_event_focuses_spouse_and_carries_evidence():
    nodes, edges = _farrah_graph()
    events = build_timeline_events(nodes, edges)
    dissolution = [
        e for e in events if e["kind"] == "dissolution" and e["start"] == "2022-09-19"
    ]
    assert len(dissolution) == 1
    event = dissolution[0]
    assert event["focus_node_id"] == "n-kover"
    assert "n-case" in event["entity_ids"]
    assert "u-kover" in event["entity_uuids"]
    assert event["evidence"][0]["label"] == "84D01-2209-DN-005902"
    assert "primary subject" in event["who"]
    assert "spouse of Farrah L Johnson" in event["who"]
    assert "legal end of a marriage" in event["why"]


def test_marriage_license_event_and_text_timeline_include_us_dates():
    nodes, edges = _farrah_graph()
    events = build_timeline_events(nodes, edges)
    marriage = [e for e in events if e["kind"] == "marriage_license"]
    assert len(marriage) == 1
    assert marriage[0]["start"] == "2019-12-13"
    assert marriage[0]["focus_node_id"] == "n-kover"

    text_events = build_timeline(nodes, edges)
    dates = [e["date"] for e in text_events]
    assert "2022-09-19" in dates
    assert "1999-01-20" in dates


def test_activity_intervals_support_2019_2022_brush():
    nodes, edges = _farrah_graph()
    events = build_timeline_events(nodes, edges)
    activity = build_timeline_activity(nodes, edges, events)

    def overlaps(interval, start, end):
        return interval["start"] <= end and interval["end"] >= start

    active_nodes = {
        i["node_id"]
        for i in activity["nodes"]
        if overlaps(i, "2019-01-01", "2022-12-31")
    }
    assert "n-kover" in active_nodes
    assert "n-case" in active_nodes
    assert "n-old" not in active_nodes

    active_edges = {
        i["edge_id"]
        for i in activity["edges"]
        if overlaps(i, "2019-01-01", "2022-12-31")
    }
    assert "e2" in active_edges
    assert "e6" not in active_edges


def test_lanes_primary_first_and_highlights_have_who_why_evidence():
    nodes, edges = _farrah_graph()
    events = build_timeline_events(nodes, edges)
    lanes = build_timeline_lanes(events, nodes)
    assert lanes[0]["label"] == "Farrah L Johnson"
    assert lanes[0]["rank"] == 0

    highlights = build_timeline_highlights(events)
    kinds = [h["kind"] for h in highlights]
    assert "marriage_license" in kinds
    assert "dissolution" in kinds
    dissolution = next(h for h in highlights if h["kind"] == "dissolution")
    assert dissolution["who"]
    assert dissolution["why"]
    assert dissolution["evidence"]


def test_observation_reported_event_and_record_doc_not_historical():
    nodes, edges = _farrah_graph()
    nodes.append(
        _node(
            "n-doc",
            "u-doc",
            "TPS candidate leads: Farrah L Johnson",
            "document",
            {"collected_at": "2026-12-02T20:54:49+00:00", "source": "truepeoplesearch"},
        )
    )
    observations = [
        {
            "node_uuid": "u-farrah",
            "property_name": "current_address",
            "value": "1007 Gilbert Ave",
            "source": "truepeoplesearch",
            "source_reported_at": "2020-05-01",
        }
    ]
    events = build_timeline_events(nodes, edges, observations)
    observation_events = [e for e in events if e["kind"] == "observation"]
    assert len(observation_events) == 1
    assert observation_events[0]["start"] == "2020-05-01"

    doc_events = [e for e in events if e["entity"]["id"] == "n-doc"]
    assert doc_events and doc_events[0]["historical"] is False


def test_addresses_and_zips_never_parse_as_years():
    assert _parse_date_value("1007 Gilbert Ave") is None
    assert _parse_date_value("47807") is None
    assert _parse_date_value(47807) is None
    assert _parse_date_value("1007") is None
    assert _parse_date_value("2019")["start"] == "2019-01-01"


def test_spouse_wording_respects_marriage_dates():
    nodes, edges = _farrah_graph()
    nodes.append(
        _node(
            "n-patrick",
            "u-patrick",
            "Patrick A. Alexander",
            "individual",
            {"investigation_role": "family_member"},
        )
    )
    nodes.append(
        _node(
            "n-lic2010",
            "u-lic2010",
            "Marriage License 2010",
            "license",
            {
                "license_type": "marriage",
                "issued_date": "09/18/2010",
                "source": "indiana_marriage_licenses",
            },
        )
    )
    edges += [
        _edge("e-fp", "ue-fp", "n-farrah", "n-patrick", "MARRIED_TO"),
        _edge("e-fl10", "ue-fl10", "n-farrah", "n-lic2010", "HOLDS_LICENSE"),
        _edge("e-pl10", "ue-pl10", "n-patrick", "n-lic2010", "HOLDS_LICENSE"),
    ]
    events = build_timeline_events(nodes, edges)
    case_1999 = next(
        e for e in events if e["kind"] == "court_case" and e["start"] == "1999-01-20"
    )
    assert "spouse of Patrick" not in case_1999["who"]
    marriage_2019 = next(e for e in events if e["start"] == "2019-12-13")
    assert "spouse of Zoltan Kover" in marriage_2019["who"]


def test_status_date_dedupes_against_docket_milestone():
    nodes, edges = _farrah_graph()
    events = build_timeline_events(nodes, edges)
    decisions_2022 = [
        e
        for e in events
        if e["kind"] == "court_decision" and e["start"] == "2022-11-22"
    ]
    assert len(decisions_2022) == 1
    assert "order" in decisions_2022[0]["title"].lower()
