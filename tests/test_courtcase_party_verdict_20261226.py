"""Regression: courtcase party address + voter snapshot gate.

Scott Stevens, 2026-12-26: MyCase 84D02-2312-DN-008300 party
address 6429 N Fruitridge St (filed 2023-12-15) lived only in
the CourtCase evidence text (no LIVED_AT edge), so the verdict
scored Fruitridge voter-only (1 unit, B2/75) while a voter-
stamped current_address observation snapshot credited the
voter record to 1911 Spang Ave. Gather now reads the party
row under an identity-corroborator gate, and voter snapshot
observations no longer leak onto other addresses.
"""

from datetime import date

from flowsint_core.core.services.address_verdict import (
    address_verdict_for_person,
)

TODAY = date(2026, 12, 26)
FRUIT = "6429 N Fruitridge St, Terre Haute, IN 47805"
SPANG = "1911 Spang Ave, Terre Haute, IN 47805"

EVIDENCE = (
    "# Indiana MyCase Case Detail\n"
    "CaseNumber: 84D02-2312-DN-008300\n"
    "Style: In Re: The Marriage of Rhonda Conder and SCOTT STEVENS\n"
    "FileDate: 12/15/2023\n\n## Parties\n"
    "1. Name=Conder, Rhonda; PartyKey=74383416; Address="
    "{'Line1': '1911 SPANG AVE', 'City': 'Terre Haute', "
    "'State': 'IN', 'Zip': '47805'}\n"
    "2. Name=STEVENS, SCOTT; PartyKey=74383422; Address="
    "{'Line1': '6429 N Fruitridge St', 'City': 'Terre Haute', "
    "'State': 'IN', 'Zip': '47805'}\n"
    "3. Name=Anderson, Erin; PartyKey=73867490\n"
)


def _nodes(with_rhonda=True):
    nodes = [
        {"uuid": "p1", "label": "Scott Stevens", "type": "individual",
         "props": {"full_name": "Scott Lee Stevens",
                   "investigation_role": "primary_subject"}},
        {"uuid": "loc1", "label": FRUIT, "type": "location",
         "props": {"address": "6429 N FRUITRIDGE ST",
                   "city": "TERRE HAUTE", "state": "IN",
                   "zip": "47805",
                   "sources": ["indiana_voter_registration"]}},
        {"uuid": "case1", "label": "84D02-2312-DN-008300",
         "type": "courtcase",
         "props": {"case_number": "84D02-2312-DN-008300",
                   "source": "indiana_mycase",
                   "filing_date": "12/15/2023",
                   "evidence": EVIDENCE}},
    ]
    if with_rhonda:
        nodes.append(
            {"uuid": "r1", "label": "Rhonda L Conder",
             "type": "individual",
             "props": {"full_name": "Rhonda L Conder"}}
        )
    return nodes


def _edges(with_rhonda=True):
    edges = [
        {"source": "p1", "target": "loc1", "label": "REGISTERED_AT",
         "props": {"source": "indiana_voter_registration",
                   "last_reported": "2026-12-26",
                   "is_current": True}},
        {"source": "p1", "target": "case1", "label": "INVOLVED_IN",
         "props": {"source": "indiana_mycase"}},
    ]
    if with_rhonda:
        edges.append(
            {"source": "p1", "target": "r1", "label": "MARRIED_TO",
             "props": {"source": "indiana_mycase"}}
        )
        edges.append(
            {"source": "r1", "target": "case1",
             "label": "INVOLVED_IN",
             "props": {"source": "indiana_mycase"}}
        )
    return edges


def test_fruitridge_court_plus_voter_verified_current():
    result = address_verdict_for_person(
        _nodes(), _edges(), today=TODAY
    )
    top = result["candidates"][0]
    assert "fruitridge" in top["address"].lower()
    assert top["independent_sources"] == 2
    assert top["source_tiers"] == [1]
    assert result["verdict"]["category"] == "verified_current"
    sources = {s["source"] for s in top["sources"]}
    assert "indiana_mycase" in sources
    assert "indiana_voter_registration" in sources
    court = [s for s in top["sources"]
             if s["source"] == "indiana_mycase"][0]
    assert court["reported_date"] == "2023-12-15"


def test_unattributed_case_party_address_context_only():
    # No linked relative and no non-court corroboration of the
    # party address: name match alone never credits court.
    nodes = _nodes(with_rhonda=False)
    nodes = [n for n in nodes if n["uuid"] != "loc1"]
    edges = [e for e in _edges(with_rhonda=False)
             if e["label"] == "INVOLVED_IN"]
    result = address_verdict_for_person(nodes, edges, today=TODAY)
    top = result["candidates"][0]
    assert top["independent_sources"] == 0
    assert result["verdict"]["category"] != "verified_current"
    assert any(
        c["source"] == "indiana_mycase"
        for c in top["context_sources"]
    )


def test_other_party_address_never_credited():
    # Rhonda's Spang party address must not become Scott's
    # court evidence even though the case is attributed.
    result = address_verdict_for_person(
        _nodes(), _edges(), today=TODAY
    )
    for cand in result["candidates"]:
        if "spang" in cand["address"].lower():
            assert all(
                s["source"] != "indiana_mycase"
                for s in cand["sources"]
            )


def test_voter_snapshot_observation_does_not_leak_to_spang():
    observations = [
        {"node_uuid": "p1", "property_name": "current_address",
         "value_json": {"address": "1911 Spang Ave",
                        "city": "Terre Haute", "state": "IN",
                        "zip": "47805", "valid_until": "2026-11"},
         "value_text": None,
         "source": "indiana_voter_registration",
         "source_reported_at": None,
         "collected_at": "2026-12-26"},
        {"node_uuid": "p1",
         "property_name": "voter_residence_address",
         "value_json": None, "value_text": FRUIT,
         "source": "indiana_voter_registration",
         "source_reported_at": None,
         "collected_at": "2026-12-26"},
    ]
    result = address_verdict_for_person(
        _nodes(), _edges(), observations=observations, today=TODAY
    )
    for cand in result["candidates"]:
        if "spang" in cand["address"].lower():
            assert all(
                s["source"] != "indiana_voter_registration"
                for s in cand["sources"]
            )
    assert result["verdict"]["category"] == "verified_current"
