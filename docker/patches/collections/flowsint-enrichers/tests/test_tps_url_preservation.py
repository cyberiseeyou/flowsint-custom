"""Tests for preserving and reusing direct TruePeopleSearch profile URLs."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Tuple
from unittest.mock import MagicMock

from flowsint_core.core.graph.serializer import GraphSerializer
from flowsint_types import Individual

from flowsint_enrichers.individual.individual_to_tps import IndividualToTpsEnricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    extract_tps_url,
    fan_out_tps_person,
    normalize_tps_url,
)


def test_normalize_and_extract_tps_url():
    """normalize_tps_url and extract_tps_url handle direct, relative, and dict forms."""
    assert (
        normalize_tps_url("/find/person/px12345")
        == "https://www.truepeoplesearch.com/find/person/px12345"
    )
    assert (
        normalize_tps_url("https://www.truepeoplesearch.com/find/person/px999?foo=bar")
        == "https://www.truepeoplesearch.com/find/person/px999"
    )
    assert normalize_tps_url("https://example.com/find/person/px123") is None

    ind_direct = Individual(first_name="Jane", last_name="Doe", tps_url="/find/person/px111")
    assert extract_tps_url(ind_direct) == "https://www.truepeoplesearch.com/find/person/px111"

    ind_dict = Individual(
        first_name="Jane",
        last_name="Doe",
        source_urls={"truepeoplesearch": "https://www.truepeoplesearch.com/find/person/px222"},
    )
    assert extract_tps_url(ind_dict) == "https://www.truepeoplesearch.com/find/person/px222"


def test_fan_out_tps_person_persists_tps_url_and_survives_serializer():
    """Relatives, associates, and the primary person keep tps_url across Neo4j serialization."""
    created_nodes: List[Any] = []

    enricher = MagicMock()
    enricher.create_node.side_effect = lambda node: created_nodes.append(node)

    subject = Individual(first_name="John", last_name="Doe", age=45)
    tps_data = {
        "detail_url": "https://www.truepeoplesearch.com/find/person/px_john",
        "phones": [],
        "emails": [],
        "previous_addresses": [],
        "possible_relatives": [
            {
                "name": "Jane Doe",
                "age": 42,
                "url": "https://www.truepeoplesearch.com/find/person/px_jane",
                "detail_url": "https://www.truepeoplesearch.com/find/person/px_jane",
            }
        ],
        "possible_associates": [
            {
                "name": "Bob Smith",
                "age": 50,
                "url": "/find/person/px_bob",
            }
        ],
    }

    fan_out_tps_person(
        enricher,
        subject,
        tps_data,
        RelationshipTracker(),
        source="truepeoplesearch",
        fan_out_level="full",
        subject_authorized=True,
    )

    by_name = {getattr(n, "full_name", ""): n for n in created_nodes}
    assert (
        getattr(by_name["Jane Doe"], "tps_url", None)
        == "https://www.truepeoplesearch.com/find/person/px_jane"
    )
    assert (
        getattr(by_name["Bob Smith"], "tps_url", None)
        == "https://www.truepeoplesearch.com/find/person/px_bob"
    )
    assert (
        getattr(by_name["John Doe"], "tps_url", None)
        == "https://www.truepeoplesearch.com/find/person/px_john"
    )

    # Verify Neo4j GraphSerializer preserves tps_url cleanly
    neo4j_flat = GraphSerializer.flowsint_type_to_neo4j_dict(by_name["Jane Doe"])
    assert (
        neo4j_flat["nodeProperties.tps_url"]
        == "https://www.truepeoplesearch.com/find/person/px_jane"
    )
    round_trip = GraphSerializer.neo4j_dict_to_graph_node(
        {"id": "42", "data": neo4j_flat}
    )
    assert (
        getattr(round_trip.nodeProperties, "tps_url", None)
        == "https://www.truepeoplesearch.com/find/person/px_jane"
    )


def test_individual_to_tps_sends_detail_url_when_present(monkeypatch):
    """individual_to_tps uses preserved tps_url as detail_url in /trigger-tps."""
    recorded_calls: List[Tuple[str, Dict[str, Any]]] = []

    def fake_host_api_post(path: str, payload: Dict[str, Any], timeout: int = 300):
        recorded_calls.append((path, payload))
        return 200, {
            "match_found": True,
            "match_status": "selected",
            "detail_url": "https://www.truepeoplesearch.com/find/person/px_jane",
            "verification": {"verified": True, "chosen_verdict": {"verified": True}},
            "person": {
                "name": "Jane Doe",
                "age": 42,
                "phones": [],
                "emails": [],
                "previous_addresses": [],
                "possible_relatives": [],
                "possible_associates": [],
            },
        }

    monkeypatch.setattr(
        "flowsint_enrichers.individual.individual_to_tps.host_api_post",
        fake_host_api_post,
    )

    enricher = IndividualToTpsEnricher(sketch_id="sketch-1", scan_id="scan-1")
    relative = Individual(
        first_name="Jane",
        last_name="Doe",
        age=42,
        investigation_role="family_member",
        enrichment_allowed=True,
        tps_url="https://www.truepeoplesearch.com/find/person/px_jane",
    )

    results = asyncio.run(enricher.scan([relative]))
    assert len(results) == 1
    assert recorded_calls[0][0] == "/trigger-tps"
    assert (
        recorded_calls[0][1]["detail_url"]
        == "https://www.truepeoplesearch.com/find/person/px_jane"
    )
    assert (
        getattr(results[0], "tps_url", None)
        == "https://www.truepeoplesearch.com/find/person/px_jane"
    )
