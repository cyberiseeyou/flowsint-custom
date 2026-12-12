"""Unit tests for flowsint_core.core.llm.input_cleaning."""

from flowsint_core.core.llm.input_cleaning import (
    Fact,
    build_fact_table,
    cleaned_context,
    dedupe_facts,
    enricher_lists,
    facts_from_graph,
    overlap_verdict,
    temporal_lines,
)


def test_dedupe_and_lead_filtering() -> None:
    """Duplicates collapse; leads excluded by default."""
    facts = [
        Fact("Racheal Kimberling", "address", "651 N Bruce St"),
        Fact("Racheal Kimberling", "address", "651 N Bruce St"),
        Fact("Racheal Kimberling", "phone", "(317) 555-0100",
             confidence="lead"),
    ]
    assert len(dedupe_facts(facts)) == 2
    table = build_fact_table(facts)
    assert table.count("651 N Bruce") == 1
    assert "555-0100" not in table
    assert "[F1]" in table
    with_leads = build_fact_table(facts, include_leads=True)
    assert "LEAD - not verified" in with_leads


def test_temporal_lines_current_vs_past() -> None:
    """Period facts produce explicit CURRENT/PAST verdicts."""
    facts = [
        Fact("Racheal", "address", "651 N Bruce St",
             valid_from="2020-04"),
        Fact("Racheal", "address", "11786 S 375 E",
             valid_from="2015-08", valid_until="2017-05"),
    ]
    lines = temporal_lines(facts)
    assert any(line.startswith("CURRENT") for line in lines)
    assert any("not current" in line for line in lines)


def test_overlap_verdicts() -> None:
    """Overlap and no-overlap are stated explicitly."""
    no = overlap_verdict("Subject", "2019-01", "2021-06",
                         "Person X", "2021-09", "")
    assert "do NOT overlap" in no
    assert "sequential" in no
    yes = overlap_verdict("Subject", "2020", "2022",
                          "Person Y", "2020", "2022")
    assert "OVERLAP" in yes


def test_enricher_lists() -> None:
    """ALREADY RUN vs ELIGIBLE with re-eligible exception."""
    text = enricher_lists(
        [
            {"enricher": "mycase", "status": "succeeded"},
            {"enricher": "familytreenow", "status": "succeeded",
             "reeligible_reason": "new surname variant: Strickland"},
        ],
        ["email_discovery"],
    )
    assert "ALREADY RUN" in text
    assert "RE-ELIGIBLE" in text
    assert "ELIGIBLE" in text and "email_discovery" in text


def test_facts_from_graph_primary() -> None:
    """Primary facts extracted with residence periods."""
    nodes = [
        {"id": "1", "nodeType": "Individual",
         "nodeLabel": "Racheal Kimberling",
         "nodeProperties": {"investigation_role": "primary_subject",
                            "birth_date": "1993-12"}},
        {"id": "2", "nodeType": "Location",
         "nodeLabel": "651 N Bruce St, Ladoga, IN",
         "nodeProperties": {}},
        {"id": "3", "nodeType": "Phone",
         "nodeLabel": "(765) 795-2358", "nodeProperties": {}},
    ]
    edges = [
        {"source": "1", "target": "2",
         "edgeProperties": {"valid_from": "2020-04",
                            "is_current": True}},
        {"source": "1", "target": "3", "edgeProperties": {}},
    ]
    facts = facts_from_graph(nodes, edges)
    values = [fact.value for fact in facts]
    assert "651 N Bruce St, Ladoga, IN" in values
    assert "(765) 795-2358" in values
    context = cleaned_context(facts, [], ["photo_search"])
    assert "CURRENT address" in context
    assert "photo_search" in context
