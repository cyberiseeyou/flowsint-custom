"""Tests for AI analysis generation (analysis_generation service).

The service module is loaded as part of a stub ``flowsint_core``
package so its lazy relative imports resolve to fakes; the pure
fact/render functions are exercised directly, and ``generate_analysis``
runs end to end against fake services.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

REPO = Path(__file__).resolve().parents[1]
SERVICES_DIR = (
    REPO
    / "docker/patches/collections/flowsint-core/src/flowsint_core/core/services"
)
MODULE_PATH = SERVICES_DIR / "analysis_generation.py"


def _load_module(llm_provider_factory=None):
    """Load analysis_generation under a stub flowsint_core package.

    Args:
        llm_provider_factory: Optional replacement for the stub
            ``create_llm_provider`` (defaults to one that raises).

    Returns:
        The loaded module plus a namespace of fake-service recorders.
    """
    recorders = SimpleNamespace(
        created=None, audit=None, contradictions_calls=0, steps_calls=0
    )

    class FakeSketchService:
        def get_graph(self, sketch_id, user_id):
            return fake_graph()

    class FakeReviewService:
        def find_contradictions(self, sketch_id, user_id):
            recorders.contradictions_calls += 1
            return [
                {
                    "kind": "conflicting_values",
                    "node_uuid": "u-jon",
                    "property": "birth_date",
                    "values": [
                        {"value": "1991-10-16", "sources": ["tps"]},
                        {"value": "1991-10-17", "sources": ["ftn"]},
                    ],
                }
            ]

        def suggest_next_steps(self, sketch_id, user_id):
            recorders.steps_calls += 1
            return [
                {
                    "kind": "enrich_subject",
                    "label": "Jon Doe",
                    "detail": "Primary subject has no enrichment job yet",
                },
                {
                    "kind": "resolve_contradictions",
                    "count": 1,
                    "detail": "Conflicting values need review",
                },
            ]

    class FakeAnalysisService:
        def create(self, title, description, content, investigation_id, owner_id):
            recorders.created = {
                "title": title,
                "description": description,
                "content": content,
                "investigation_id": investigation_id,
                "owner_id": owner_id,
            }
            return SimpleNamespace(id=uuid4(), title=title)

    class FakeAuditService:
        def record(self, **kwargs):
            recorders.audit = kwargs
            return SimpleNamespace(id=uuid4())

    class FakeSketchRepository:
        def __init__(self, db):
            pass

        def get_by_id(self, sketch_id):
            return SimpleNamespace(title="Test Sketch")

    class FakeInvestigationRepository:
        def __init__(self, db):
            pass

        def get_by_id(self, investigation_id):
            return SimpleNamespace(name="Test Investigation")

    def _raising_provider(**kwargs):
        raise RuntimeError("no LLM configured")

    core = types.ModuleType("flowsint_core")
    core.__path__ = []
    core_pkg = types.ModuleType("flowsint_core.core")
    core_pkg.__path__ = []
    services_pkg = types.ModuleType("flowsint_core.core.services")
    services_pkg.__path__ = [str(SERVICES_DIR)]
    services_pkg.create_sketch_service = lambda db: FakeSketchService()
    services_pkg.create_review_service = lambda db: FakeReviewService()
    services_pkg.create_analysis_service = lambda db: FakeAnalysisService()
    services_pkg.create_audit_service = lambda db: FakeAuditService()

    repositories = types.ModuleType("flowsint_core.core.repositories")
    repositories.SketchRepository = FakeSketchRepository
    repositories.InvestigationRepository = FakeInvestigationRepository

    enums = types.ModuleType("flowsint_core.core.enums")
    enums.AuditActorType = SimpleNamespace(AI_ASSISTANT="ai_assistant")

    llm = types.ModuleType("flowsint_core.core.llm")

    class _MessageRole:
        SYSTEM = "system"
        USER = "user"

    class _ChatMessage:
        def __init__(self, role, content):
            self.role = role
            self.content = content

    llm.MessageRole = _MessageRole
    llm.ChatMessage = _ChatMessage
    llm.create_llm_provider = llm_provider_factory or _raising_provider

    sys.modules.update(
        {
            "flowsint_core": core,
            "flowsint_core.core": core_pkg,
            "flowsint_core.core.services": services_pkg,
            "flowsint_core.core.repositories": repositories,
            "flowsint_core.core.enums": enums,
            "flowsint_core.core.llm": llm,
        }
    )
    spec = importlib.util.spec_from_file_location(
        "flowsint_core.core.services.analysis_generation", MODULE_PATH
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module, recorders


def fake_graph():
    """A small graph: subject, mother, associate, phone, home, doc."""
    nodes = [
        {
            "id": "n1",
            "uuid": "u-jon",
            "nodeType": "Individual",
            "nodeLabel": "Jon Doe",
            "nodeProperties": {
                "investigation_role": "primary_subject",
                "birth_date": "1991-10-16",
                "phones": ["8122516879"],
                "partial_phones": [
                    {"pattern": "812814????", "sources": ["thatsthem"]}
                ],
                "completed_partials": [
                    {
                        "partial": {"pattern": "812251????"},
                        "full_value": "8122516879",
                        "completed_by_source": "truepeoplesearch",
                    }
                ],
                "emails": ["jon@example.com"],
                "source": "truepeoplesearch",
                "collected_at": "2026-12-01T10:00:00Z",
            },
        },
        {
            "id": "n2",
            "uuid": "u-jane",
            "nodeType": "Individual",
            "nodeLabel": "Jane Doe",
            "nodeProperties": {
                "investigation_role": "family_member",
                "birth_date": "1963-05-01",
            },
        },
        {
            "id": "n3",
            "uuid": "u-bob",
            "nodeType": "Individual",
            "nodeLabel": "Bob Associate",
            "nodeProperties": {
                "investigation_role": "associate",
                "phones": ["5550102030"],
            },
        },
        {
            "id": "n4",
            "uuid": "u-phone",
            "nodeType": "Phone",
            "nodeLabel": "8122516879",
            "nodeProperties": {"number": "8122516879"},
        },
        {
            "id": "n5",
            "uuid": "u-loc",
            "nodeType": "Location",
            "nodeLabel": "3312 E Rose Hill Ave",
            "nodeProperties": {
                "address": "3312 E Rose Hill Ave",
                "city": "Terre Haute",
                "state": "IN",
                "zip": "47805",
                "country": "US",
                "year_from": 2009,
                "year_to": 2012,
            },
        },
        {
            "id": "n6",
            "uuid": "u-doc",
            "nodeType": "Document",
            "nodeLabel": "TPS report Jon Doe",
            "nodeProperties": {
                "title": "TPS report Jon Doe",
                "source": "truepeoplesearch",
                "collected_at": "2026-12-01T10:00:00Z",
            },
        },
        {
            "id": "n7",
            "uuid": "u-user",
            "nodeType": "Username",
            "nodeLabel": "jondoe",
            "nodeProperties": {"value": "jondoe", "platform": "GitHub"},
        },
        {
            "id": "n8",
            "uuid": "u-flag",
            "nodeType": "Individual",
            "nodeLabel": "Flagged Person",
            "nodeProperties": {"needs_review": True},
        },
    ]
    edges = [
        {
            "id": "e1",
            "source": "n1",
            "target": "n4",
            "label": "HAS_PHONE",
            "properties": {"source": "truepeoplesearch"},
        },
        {"id": "e2", "source": "n1", "target": "n5", "label": "LIVED_AT", "properties": {}},
        {
            "id": "e3",
            "source": "n2",
            "target": "n1",
            "label": "RELATED_TO",
            "properties": {"relationship_basis": "mother — obituary survivor list"},
        },
        {"id": "e4", "source": "n3", "target": "n1", "label": "RELATED_TO", "properties": {}},
        {"id": "e5", "source": "n1", "target": "n7", "label": "HAS_USERNAME", "properties": {}},
        {"id": "e6", "source": "n1", "target": "n6", "label": "HAS_DOCUMENT", "properties": {}},
    ]
    return {"nds": nodes, "rls": edges}


@pytest.fixture(scope="module")
def ag():
    module, _recorders = _load_module()
    return module


# --- Tiptap builders -------------------------------------------------------


def test_tiptap_builders(ag):
    assert ag.text_node("x") == {"type": "text", "text": "x"}
    bold = ag.text_node("x", bold=True)
    assert bold["marks"] == [{"type": "bold"}]

    assert ag.heading(1, "Title")["attrs"]["level"] == 1
    assert ag.heading(9, "Deep")["attrs"]["level"] == 3  # clamped

    para = ag.paragraph([("Name: ", True), ("Jon", False)])
    assert para["type"] == "paragraph"
    assert para["content"][0]["marks"] == [{"type": "bold"}]
    assert "marks" not in para["content"][1]

    bullets = ag.bullet_list(["one", [("two: ", True), ("2", False)]])
    assert bullets["type"] == "bulletList"
    assert bullets["content"][0]["type"] == "listItem"
    assert bullets["content"][0]["content"][0]["content"][0]["text"] == "one"

    ordered = ag.ordered_list(["first"])
    assert ordered["type"] == "orderedList"

    document = ag.doc([ag.heading(1, "T"), ag.paragraph("body")])
    assert document["type"] == "doc"
    json.dumps(document)  # must be JSON-serializable


# --- Deterministic facts ----------------------------------------------------


def test_collect_facts_sections(ag):
    graph = fake_graph()
    facts = ag.collect_facts(
        graph["nds"],
        graph["rls"],
        sketch_title="Test Sketch",
        investigation_name="Test Investigation",
        contradictions=[
            {
                "kind": "conflicting_values",
                "node_uuid": "u-jon",
                "property": "birth_date",
                "values": [
                    {"value": "1991-10-16", "sources": ["tps"]},
                    {"value": "1991-10-17", "sources": ["ftn"]},
                ],
            }
        ],
        next_steps=[
            {"kind": "enrich_subject", "label": "Jon Doe", "detail": "no job yet"}
        ],
    )

    overview = facts["overview"]
    assert overview["node_count"] == 8
    assert overview["edge_count"] == 6
    assert overview["nodes_by_type"]["Individual"] == 4
    assert {s["name"] for s in overview["subjects"]} == {"Jon Doe", "Jane Doe"}

    jon = next(s for s in facts["subjects"] if s["name"] == "Jon Doe")
    assert jon["birth"] == "1991-10-16"
    assert "8122516879" in jon["phones"]
    assert "812814????" in jon["partial_phones"]
    assert jon["completed_partials"] == ["812251???? → 8122516879"]
    assert jon["emails"] == ["jon@example.com"]
    assert any("(2009–2012)" in a for a in jon["addresses"])
    assert jon["photo"] is False
    assert "GitHub: jondoe" in jon["accounts"]
    # Restricted associate gets no profile section.
    assert all(s["name"] != "Bob Associate" for s in facts["subjects"])

    family = facts["family"]
    mother = next(r for r in family if r["from"] == "Jane Doe")
    assert mother["basis"] == "mother — obituary survivor list"
    bob = next(r for r in family if r["from"] == "Bob Associate")
    assert bob["basis"] == "related (basis not recorded)"

    timeline = facts["timeline"]
    assert timeline[0]["date"] == "1963-05-01"  # Jane born first
    assert any("Jon Doe born" in e["event"] for e in timeline)
    assert any(e["date"].startswith("2009") for e in timeline)
    assert any("Document collected" in e["event"] for e in timeline)

    open_q = facts["open_questions"]
    assert any("Jon Doe" in c and "birth_date" in c for c in open_q["contradictions"])
    assert open_q["flagged_nodes"] == ["Flagged Person"]
    assert any("Jon Doe" in u for u in open_q["uncompleted_partials"])
    assert any("Bob Associate" in p for p in open_q["promotion_candidates"])

    assert facts["evidence"] == [
        {
            "title": "TPS report Jon Doe",
            "source": "truepeoplesearch",
            "collected_at": "2026-12-01T10:00:00Z",
        }
    ]
    assert facts["next_steps"] == ["Jon Doe: no job yet"]
    assert "truepeoplesearch" in facts["methodology"]["sources"]
    assert facts["methodology"]["restricted_persons"] == ["Bob Associate"]
    json.dumps(facts)  # facts must serialize for the LLM prompt


def test_partial_display_and_date_key(ag):
    assert ag._partial_display({"pattern": "812251????"}) == "812251????"
    assert (
        ag._partial_display({"local_prefix": "m", "domain": "yahoo.com"})
        == "m***@yahoo.com"
    )
    assert ag._partial_display("raw-mask") == "raw-mask"
    assert ag._date_key("1991-10-16") == (1991, 10, 16)
    assert ag._date_key("2009") == (2009, 1, 1)
    assert ag._date_key("not a date") is None
    assert ag._date_key(None) is None


# --- Narrative fallback ------------------------------------------------------


def test_llm_failure_falls_back(ag):
    graph = fake_graph()
    facts = ag.collect_facts(graph["nds"], graph["rls"])
    # The fixture's provider factory raises → narrative must be None.
    assert ag._llm_narrative(facts) is None

    fallback = ag._fallback_narrative(facts)
    assert any("8 nodes" in p for p in fallback)
    assert any("812814" not in p for p in fallback)  # no invented specifics

    document = ag.render_document(
        "T", facts, fallback, True, datetime(2026, 12, 1, tzinfo=timezone.utc)
    )
    text = json.dumps(document, ensure_ascii=False)
    assert "AI narrative unavailable; deterministic summary shown" in text


def test_render_document_structure(ag):
    graph = fake_graph()
    facts = ag.collect_facts(
        graph["nds"], graph["rls"], sketch_title="Test Sketch"
    )
    document = ag.render_document(
        "AI Analysis — Test Sketch — 2026-12-01 10:00",
        facts,
        ["Summary paragraph."],
        False,
        datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),
    )
    blocks = document["content"]
    assert blocks[0]["type"] == "heading" and blocks[0]["attrs"]["level"] == 1
    headings = [
        b["content"][0]["text"]
        for b in blocks
        if b["type"] == "heading" and b["attrs"]["level"] == 2
    ]
    assert headings == [
        "Executive summary",
        "Overview",
        "Subjects & key persons",
        "Family structure",
        "Timeline highlights",
        "Contradictions & open questions",
        "Evidence inventory",
        "Suggested next steps",
        "Methodology & limitations",
    ]
    text = json.dumps(document, ensure_ascii=False)
    assert "Summary paragraph." in text
    assert "AI narrative unavailable" not in text
    assert "812251???? → 8122516879" in text
    assert "mother — obituary survivor list" in text
    assert "related (basis not recorded)" in text


# --- Title defaulting ---------------------------------------------------------


def test_default_title(ag):
    now = datetime(2026, 12, 1, 10, 30, tzinfo=timezone.utc)
    assert (
        ag.default_title("My Sketch", "My Investigation", now)
        == "AI Analysis — My Sketch — 2026-12-01 10:30"
    )
    assert (
        ag.default_title(None, "My Investigation", now)
        == "AI Analysis — My Investigation — 2026-12-01 10:30"
    )
    assert (
        ag.default_title("", "", now)
        == "AI Analysis — Untitled sketch — 2026-12-01 10:30"
    )


# --- Timeline context --------------------------------------------------------


def _person(node_id, name, role=None, birth=None, **props):
    """Build an Individual node dict for timeline tests."""
    properties = dict(props)
    if role:
        properties["investigation_role"] = role
    if birth:
        properties["birth_date"] = birth
    return {
        "id": node_id,
        "uuid": f"u-{node_id}",
        "nodeType": "Individual",
        "nodeLabel": name,
        "nodeProperties": properties,
    }


def _edge(edge_id, source, target, label, properties=None):
    """Build an edge dict for timeline tests."""
    return {
        "id": edge_id,
        "source": source,
        "target": target,
        "label": label,
        "properties": properties or {},
    }


def _birth_event(timeline, name):
    """Return the birth event text for a person, or None."""
    for event in timeline:
        if event["event"].startswith(f"{name} born"):
            return event["event"]
    return None


def test_timeline_primary_subject_birth_wording(ag):
    nodes = [_person("p1", "Britney Labaume", "primary_subject", "2001-12-05")]
    timeline = ag.build_timeline(nodes, [])
    event = _birth_event(timeline, "Britney Labaume")
    assert event is not None
    assert "(primary subject)" in event
    assert "anchors identity verification and record matching" in event
    assert "bounds when the subject's records can exist" in event


def test_timeline_family_parent_of_with_age_gap(ag):
    nodes = [
        _person("p1", "Britney Labaume", "primary_subject", "2001-12-05"),
        _person("p2", "Roberta Labaume", "family_member", "1969-09-10"),
    ]
    edges = [_edge("e1", "p2", "p1", "PARENT_OF")]
    timeline = ag.build_timeline(nodes, edges)
    event = _birth_event(timeline, "Roberta Labaume")
    assert event is not None
    assert "family member" in event
    assert "parent of Britney Labaume" in event
    assert "32 years older than Britney Labaume — parent generation" in event
    assert "establishes generation and relationship plausibility" in event
    assert "mother of" not in event.lower()


def test_timeline_age_gap_never_asserts_parenthood(ag):
    # Family member 32 years older, but no stated parent edge: the
    # wording may say "parent generation", never "parent of".
    nodes = [
        _person("p1", "Britney Labaume", "primary_subject", "2001-12-05"),
        _person("p2", "Roberta Labaume", "family_member", "1969-09-10"),
    ]
    timeline = ag.build_timeline(nodes, [])
    event = _birth_event(timeline, "Roberta Labaume")
    assert event is not None
    assert "parent generation" in event
    assert "parent of" not in event
    assert "mother" not in event.lower()


def test_timeline_unconnected_associate_omitted(ag):
    nodes = [
        _person("p1", "Britney Labaume", "primary_subject", "2001-12-05"),
        _person("p2", "Random Associate", "associate", "1980-01-01"),
        {
            "id": "loc1",
            "uuid": "u-loc1",
            "nodeType": "Location",
            "nodeLabel": "1 Nowhere Rd",
            "nodeProperties": {"year_from": 2015},
        },
    ]
    edges = [_edge("e1", "p2", "loc1", "LIVED_AT")]
    timeline = ag.build_timeline(nodes, edges)
    assert _birth_event(timeline, "Random Associate") is None
    assert all("Random Associate" not in e["event"] for e in timeline)
    assert _birth_event(timeline, "Britney Labaume") is not None


def test_timeline_associate_sharing_phone_included(ag):
    nodes = [
        _person(
            "p1", "Britney Labaume", "primary_subject", "2001-12-05",
            phones=["8125550100"],
        ),
        _person(
            "p2", "Phone Sharer", "associate", "1995-03-03",
            phones=["+1 (812) 555-0100"],
        ),
    ]
    timeline = ag.build_timeline(nodes, [])
    event = _birth_event(timeline, "Phone Sharer")
    assert event is not None
    assert "associate" in event
    assert "shares a phone number with Britney Labaume" in event
    assert "6 years older than Britney Labaume — same generation" in event
    assert "identity disambiguation" in event
    assert "parent of" not in event


def test_timeline_related_to_stated_relative(ag):
    nodes = [
        _person("p1", "Britney Labaume", "primary_subject", "2001-12-05"),
        _person("p2", "Distant Cousin", "related_person", "1999-06-15"),
    ]
    edges = [
        _edge(
            "e1", "p2", "p1", "RELATED_TO",
            {"relationship_basis": "people-search possible relative"},
        )
    ]
    timeline = ag.build_timeline(nodes, edges)
    event = _birth_event(timeline, "Distant Cousin")
    assert event is not None
    assert "related person" in event
    assert "stated relative of Britney Labaume" in event
    assert "recorded basis: people-search possible relative" in event


def test_timeline_address_event_relationship_context(ag):
    nodes = [
        _person("p1", "Britney Labaume", "primary_subject", "2001-12-05"),
        _person("p2", "Roberta Labaume", "family_member", "1969-09-10"),
        {
            "id": "loc1",
            "uuid": "u-loc1",
            "nodeType": "Location",
            "nodeLabel": "E Oak St, Brazil, IN",
            "nodeProperties": {"year_from": 2019, "year_to": 2021},
        },
    ]
    edges = [
        _edge("e1", "p2", "p1", "PARENT_OF"),
        _edge("e2", "p2", "loc1", "LIVED_AT"),
    ]
    timeline = ag.build_timeline(nodes, edges)
    address_events = [e for e in timeline if "recorded at" in e["event"]]
    assert len(address_events) == 1
    assert address_events[0]["event"].startswith(
        "Roberta Labaume (family member; parent of Britney Labaume) "
        "recorded at E Oak St, Brazil, IN"
    )
    assert "(2019–2021)" in address_events[0]["event"]


def test_timeline_court_and_document_linked_subject(ag):
    nodes = [
        _person("p1", "Britney Labaume", "primary_subject", "2001-12-05"),
        {
            "id": "c1",
            "uuid": "u-c1",
            "nodeType": "CourtCase",
            "nodeLabel": "Case 11D01-2401-CC-000001",
            "nodeProperties": {"filing_date": "2024-01-15"},
        },
        {
            "id": "d1",
            "uuid": "u-d1",
            "nodeType": "Document",
            "nodeLabel": "Marriage license record",
            "nodeProperties": {"document_date": "2020-05-01"},
        },
    ]
    edges = [
        _edge("e1", "p1", "c1", "PARTY_TO"),
        _edge("e2", "p1", "d1", "HAS_DOCUMENT"),
    ]
    timeline = ag.build_timeline(nodes, edges)
    court = next(e for e in timeline if e["event"].startswith("Court record:"))
    assert court["event"] == (
        "Court record: Case 11D01-2401-CC-000001 "
        "(linked to Britney Labaume, primary subject)"
    )
    document = next(e for e in timeline if e["event"].startswith("Document dated:"))
    assert document["event"] == (
        "Document dated: Marriage license record "
        "(linked to Britney Labaume, primary subject)"
    )


def test_timeline_fake_graph_wording(ag):
    graph = fake_graph()
    timeline = ag.build_timeline(graph["nds"], graph["rls"])
    jane = _birth_event(timeline, "Jane Doe")
    assert jane is not None
    assert "family member" in jane
    assert "stated relative of Jon Doe" in jane
    assert "28 years older than Jon Doe — parent generation" in jane
    jon = _birth_event(timeline, "Jon Doe")
    assert jon is not None and "primary subject" in jon
    address = next(e for e in timeline if "recorded at" in e["event"])
    assert address["event"].startswith(
        "Jon Doe (primary subject) recorded at 3312 E Rose Hill Ave"
    )
    document = next(e for e in timeline if "Document collected" in e["event"])
    assert "(linked to Jon Doe, primary subject)" in document["event"]


# --- End-to-end generation -----------------------------------------------------


def test_generate_analysis_with_fallback():
    module, recorders = _load_module()
    analysis = module.generate_analysis(
        db=object(),
        investigation_id=uuid4(),
        sketch_id=uuid4(),
        user_id=uuid4(),
    )
    assert analysis.id is not None
    assert analysis.title.startswith("AI Analysis — Test Sketch — ")

    created = recorders.created
    assert created["description"] == (
        "AI-generated analysis of sketch data (8 nodes, 6 edges)"
    )
    assert created["content"]["type"] == "doc"
    text = json.dumps(created["content"], ensure_ascii=False)
    assert "AI narrative unavailable; deterministic summary shown" in text
    assert "Jon Doe: Primary subject has no enrichment job yet" in text

    assert recorders.audit["action"] == "analysis.generated"
    assert recorders.audit["actor_type"] == "ai_assistant"
    assert recorders.audit["details"]["narrative"] == "fallback"


def test_generate_analysis_with_llm_and_explicit_title():
    class FakeProvider:
        async def complete(self, messages):
            assert "FACTS" in messages[0].content or "facts" in messages[1].content
            return "Jon Doe is the primary subject.\n\nAssessment: gaps remain."

    module, recorders = _load_module(
        llm_provider_factory=lambda **kwargs: FakeProvider()
    )
    analysis = module.generate_analysis(
        db=object(),
        investigation_id=str(uuid4()),
        sketch_id=str(uuid4()),
        user_id=str(uuid4()),
        title="Custom Title",
    )
    assert analysis.title == "Custom Title"
    text = json.dumps(recorders.created["content"], ensure_ascii=False)
    assert "Jon Doe is the primary subject." in text
    assert "Assessment: gaps remain." in text
    assert "AI narrative unavailable" not in text
    assert recorders.audit["details"]["narrative"] == "llm"
