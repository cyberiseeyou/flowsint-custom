"""Tests for the retired FLM summary enricher (Track H3).

The enricher must perform no LLM call, write nothing to the graph,
and close INCOMPLETE with the retirement reason pointing at the
user-initiated LLM dossier tool.
"""
from __future__ import annotations

import asyncio
import inspect

from flowsint_types import Individual

from flowsint_enrichers.individual import individual_to_flm_summary as to_flm
from flowsint_enrichers.individual.individual_to_flm_summary import IndividualToFLMSummaryEnricher


def _enricher() -> IndividualToFLMSummaryEnricher:
    return IndividualToFLMSummaryEnricher(
        sketch_id="5893fd38-0000-4000-8000-000000000001", scan_id="scan-1"
    )


def test_scan_closes_incomplete_with_retirement_reason():
    enricher = _enricher()
    subject = Individual(first_name="Jon", last_name="Doe")
    results = asyncio.run(enricher.scan([subject]))
    assert results == []
    outcome = enricher._job_outcome
    assert outcome["status"] == "incomplete"
    assert "retired" in outcome["reason"]
    assert "Build dossier" in outcome["reason"]
    assert outcome["sources_checked"] == []
    assert enricher.postprocess([], [subject]) == []


def test_retired_enricher_has_no_llm_path():
    source = inspect.getsource(to_flm)
    assert "import requests" not in source
    assert "requests.post" not in source
    assert "chat/completions" not in source
    assert "create_relationship" not in source
    assert "create_node" not in source
    assert IndividualToFLMSummaryEnricher.name() == "individual_to_flm_summary"
    assert "retired" in (IndividualToFLMSummaryEnricher.__doc__ or "").lower()
