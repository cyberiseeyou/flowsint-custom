"""Tests for the user-initiated LLM dossier tool (Track H3).

Covers deterministic fact extraction with stable IDs, citation
validation (fabricated/unknown citations dropped), hypothesis
labeling, Mat-format sections, user-initiation gating (no
post-enrichment auto-run path), the LLM-unavailable fallback, and
end-to-end generation against fake services.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

REPO = Path(__file__).resolve().parents[1]
SERVICES_DIR = (
    REPO
    / "docker/patches/collections/flowsint-core/src/flowsint_core/core/services"
)


def _load_dossier_generation(monkeypatch=None):
    """Load dossier_generation under a stub flowsint_core package.

    Real analysis_generation + dossier_service modules load from the
    collections tree; repositories/collection_base/provenance/llm
    boundaries are stubbed so the pure pipeline runs without a DB.
    """
    core = types.ModuleType("flowsint_core")
    core.__path__ = []
    core_pkg = types.ModuleType("flowsint_core.core")
    core_pkg.__path__ = []
    services_pkg = types.ModuleType("flowsint_core.core.services")
    services_pkg.__path__ = [str(SERVICES_DIR)]

    repositories = types.ModuleType("flowsint_core.core.repositories")
    for name in (
        "AnalysisRepository",
        "EnrichmentJobRepository",
        "InvestigationRepository",
        "ObservationRepository",
        "SketchRepository",
    ):
        setattr(repositories, name, object)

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

    def _raising_provider(**kwargs):
        raise RuntimeError("no LLM configured")

    llm.MessageRole = _MessageRole
    llm.ChatMessage = _ChatMessage
    llm.create_llm_provider = _raising_provider

    collection_base = types.ModuleType(
        "flowsint_core.core.services.collection_base"
    )

    class _SketchScopedService:
        def __init__(self, *args, **kwargs):
            pass

    collection_base.SketchScopedService = _SketchScopedService

    provenance = types.ModuleType(
        "flowsint_core.core.services.provenance_service"
    )
    provenance._normalize_observation = lambda row: dict(row)

    review_service = types.ModuleType(
        "flowsint_core.core.services.review_service"
    )
    exclusion_service = types.ModuleType(
        "flowsint_core.core.services.exclusion_service"
    )

    _register = (
        (lambda name, module: monkeypatch.setitem(sys.modules, name, module))
        if monkeypatch is not None
        else sys.modules.__setitem__
    )
    for _name, _module in {
            "flowsint_core": core,
            "flowsint_core.core": core_pkg,
            "flowsint_core.core.services": services_pkg,
            "flowsint_core.core.repositories": repositories,
            "flowsint_core.core.enums": enums,
            "flowsint_core.core.llm": llm,
            "flowsint_core.core.services.collection_base": collection_base,
            "flowsint_core.core.services.provenance_service": provenance,
            "flowsint_core.core.services.review_service": review_service,
            "flowsint_core.core.services.exclusion_service": exclusion_service,
    }.items():
        _register(_name, _module)
    for module_name in ("analysis_generation", "dossier_service", "dossier_generation"):
        spec = importlib.util.spec_from_file_location(
            f"flowsint_core.core.services.{module_name}",
            SERVICES_DIR / f"{module_name}.py",
        )
        module = importlib.util.module_from_spec(spec)
        _register(spec.name, module)
        spec.loader.exec_module(module)
        setattr(services_pkg, module_name, module)
    return sys.modules["flowsint_core.core.services.dossier_generation"]


dg = None
_OUR_STUBS = {}


@pytest.fixture(autouse=True)
def _fresh_dossier_modules(monkeypatch):
    """Reload dossier modules under fresh stubs for each test.

    Registration goes through monkeypatch so sys.modules is restored
    after the test, keeping other stub-loading test files isolated.
    """
    global dg, _OUR_STUBS
    dg = _load_dossier_generation(monkeypatch)
    _OUR_STUBS = {
        name: sys.modules[name]
        for name in (
            "flowsint_core",
            "flowsint_core.core",
            "flowsint_core.core.services",
            "flowsint_core.core.repositories",
            "flowsint_core.core.enums",
            "flowsint_core.core.llm",
            "flowsint_core.core.services.collection_base",
            "flowsint_core.core.services.provenance_service",
            "flowsint_core.core.services.review_service",
            "flowsint_core.core.services.exclusion_service",
            "flowsint_core.core.services.analysis_generation",
            "flowsint_core.core.services.dossier_service",
            "flowsint_core.core.services.dossier_generation",
        )
    }
    yield


def _node(node_id, node_type, label, props=None, uuid=None):
    """Build a graph-payload node dict."""
    return {
        "id": node_id,
        "uuid": uuid or f"u-{node_id}",
        "nodeType": node_type,
        "nodeLabel": label,
        "nodeProperties": props or {},
    }


def _edge(edge_id, source, target, label, props=None):
    """Build a graph-payload edge dict."""
    return {
        "id": edge_id,
        "source": source,
        "target": target,
        "label": label,
        "properties": props or {},
    }


def fake_graph():
    """Subject + mother + phone-sharer + prior holder + court + home."""
    nodes = [
        _node("n1", "individual", "Jon Doe", {
            "full_name": "Jon Doe",
            "investigation_role": "primary_subject",
            "enrichment_allowed": True,
            "birth_date": "1991-10-16",
            "aliases": ["Jonathan Doe"],
            "phones": ["8122516879"],
            "emails": ["jon@example.com"],
            "partial_phones": [{"pattern": "812814????", "sources": ["thatsthem"]}],
            "source": "truepeoplesearch",
            "collected_at": "2026-12-01T10:00:00Z",
        }),
        _node("n2", "individual", "Jane Doe", {
            "full_name": "Jane Doe",
            "investigation_role": "family_member",
            "birth_date": "1963-05-01",
            "source": "obituary",
        }),
        _node("n3", "individual", "Bob Associate", {
            "full_name": "Bob Associate",
            "investigation_role": "associate",
        }),
        _node("n4", "phone", "8122516879", {
            "number": "8122516879", "carrier": "Verizon", "line_type": "cell",
            "source": "truepeoplesearch", "collected_at": "2026-12-01T10:00:00Z",
        }),
        _node("n5", "location", "3312 E Rose Hill Ave", {
            "address": "3312 E Rose Hill Ave", "city": "Terre Haute",
            "state": "IN", "zip": "47805", "source": "truepeoplesearch",
        }),
        _node("n6", "document", "TPS report Jon Doe", {
            "title": "TPS report Jon Doe", "doc_type": "report",
            "source": "truepeoplesearch", "collected_at": "2026-12-01T10:00:00Z",
        }),
        _node("n7", "username", "jondoe", {"value": "jondoe", "platform": "GitHub"}),
        _node("n8", "courtcase", "84D02-2001-DC-000096", {
            "case_number": "84D02-2001-DC-000096", "case_type": "DC",
            "status": "decided", "filing_date": "2020-01-27",
            "court": "Vigo Superior 2", "source": "mycase",
        }),
        _node("n9", "phone", "8125550100", {
            "number": "8125550100", "source": "thatsthem",
        }),
        _node("n10", "email", "jon@example.com", {
            "email": "jon@example.com", "source": "holehe",
        }),
    ]
    edges = [
        _edge("e1", "n1", "n4", "HAS_PHONE", {"source": "thatsthem"}),
        _edge("e2", "n1", "n5", "LIVED_AT", {"valid_from": "2009", "valid_until": "2012"}),
        _edge("e3", "n2", "n1", "PARENT_OF", {"relationship_basis": "mother — obituary survivor list", "source": "obituary"}),
        _edge("e4", "n3", "n4", "HAS_PHONE", {"source": "truepeoplesearch"}),
        _edge("e5", "n1", "n7", "HAS_USERNAME", {}),
        _edge("e6", "n1", "n6", "HAS_DOCUMENT", {}),
        _edge("e7", "n1", "n8", "PARTY_TO", {"source": "mycase"}),
        _edge("e8", "n2", "n8", "PARTY_TO", {"source": "mycase"}),
        _edge("e9", "n2", "n5", "LIVED_AT", {"valid_from": "2010", "valid_until": "2013"}),
        _edge("e10", "n1", "n9", "HAS_PHONE", {"holder_kind": "prior_holder", "source": "thatsthem"}),
        _edge("e11", "n1", "n10", "HAS_EMAIL", {"source": "holehe"}),
    ]
    return nodes, edges


CONTRADICTIONS = [
    {
        "kind": "conflicting_values",
        "node_uuid": "u-n1",
        "property": "birth_date",
        "values": [
            {"value": "1991-10-16", "sources": ["tps"]},
            {"value": "1991-10-17", "sources": ["ftn"]},
        ],
    }
]
EXCLUSIONS = [
    {
        "id": "ex1",
        "fingerprint": {"full_name": "Jon Doe Jr"},
        "reason": "wrong person — different birth year",
        "node_uuid": "u-other",
    }
]


@pytest.fixture
def factset():
    nodes, edges = fake_graph()
    return dg.extract_facts(
        nodes,
        edges,
        contradictions=CONTRADICTIONS,
        exclusions=EXCLUSIONS,
        sketch_title="Test Sketch",
        investigation_name="Test Investigation",
        generated_at="2026-12-07T12:00:00+00:00",
    )


def _fact(factset, kind, contains=""):
    for fact in factset["facts"]:
        if fact["kind"] == kind and contains in fact["text"]:
            return fact
    raise AssertionError(f"no {kind} fact containing {contains!r}")


# --- Fact extraction ---------------------------------------------------------


def test_extract_facts_ids_and_kinds(factset):
    ids = [fact["id"] for fact in factset["facts"]]
    assert ids == [f"F{index:03d}" for index in range(1, len(ids) + 1)]
    kinds = {fact["kind"] for fact in factset["facts"]}
    for expected in (
        "identity", "phone", "email", "address", "family", "court",
        "link", "timeline", "gap", "contradiction", "exclusion",
        "excluded_phone", "partial_phone", "overview",
    ):
        assert expected in kinds, f"missing fact kind {expected}"
    phone = _fact(factset, "phone", "8122516879")
    assert phone["confidence"] == "high"  # tps node + thatsthem edge
    assert "truepeoplesearch" in phone["sources"]
    excluded_phone = _fact(factset, "excluded_phone", "8125550100")
    assert excluded_phone["confidence"] == "excluded"
    address = _fact(factset, "address", "3312 E Rose Hill Ave")
    assert "2009" in address["text"]
    link_kinds = {link["kind"] for link in factset["links"]}
    assert "shared_identifier" in link_kinds  # Bob shares the phone node
    assert "court_party" in link_kinds  # Jane shares the court case
    assert "temporal_overlap" in link_kinds  # 2009-2012 vs 2010-2013
    assert factset["dossier"]["subject"]["name"] == "Jon Doe"
    json.dumps(factset["facts"])  # facts must serialize for the prompt


def test_fact_text_is_single_line():
    builder = dg._FactBuilder()
    fact = builder.add(
        "document",
        "Court record\n\n## Parties\n\n- Jon Doe\n## Raw JSON\n{\"a\": 1}",
        sources=["mycase"],
    )
    assert "\n" not in fact["text"]
    assert "## Parties" in fact["text"]  # content kept, structure neutralized
    long_fact = builder.add("document", "x" * 5000, sources=["mycase"])
    assert len(long_fact["text"]) <= 1000


def test_prompt_is_strict_json_with_citations(factset):
    system, user, sent_ids = dg.build_llm_prompt(factset)
    assert "ONLY a JSON object" in system
    assert "fact_ids" in system
    assert "Jon Doe" in user
    assert set(sent_ids) <= set(factset["fact_by_id"])
    assert sent_ids  # facts were sent


# --- Citation validation -------------------------------------------------------


def test_citation_validation_drops_fabricated(factset):
    identity = _fact(factset, "identity", "Subject is Jon Doe")
    link = _fact(factset, "link", "court case")
    llm_payload = {
        "summary_claims": [
            {"text": "Jon Doe is the subject.", "fact_ids": [identity["id"]]},
            {"text": "Jon Doe secretly owns a yacht.", "fact_ids": ["F999"]},
            {"text": "Jon Doe has no citations at all.", "fact_ids": []},
            {
                "text": "Reach Jon at invented@example.com for details.",
                "fact_ids": [identity["id"]],
            },
        ],
        "theories": [
            {
                "title": "Identity attribution",
                "assessment": "The subject record is Jon Doe.",
                "confidence": "high",
                "supporting_fact_ids": [identity["id"]],
                "contradicting_fact_ids": [],
            }
        ],
        "connection_hypotheses": [
            {
                "title": "Jon and Jane share a court case",
                "persons": ["Jon Doe", "Jane Doe"],
                "basis": "court_party",
                "confidence": "medium-high",
                "supporting_fact_ids": [link["id"]],
                "contradicting_fact_ids": [],
                "what_would_confirm": "Read the case party list",
                "suggested_relationship": "RELATED_TO",
            },
            {
                "title": "Jon knows Zed Nobody",
                "persons": ["Jon Doe", "Zed Nobody"],
                "basis": "associate",
                "confidence": "high",
                "supporting_fact_ids": [identity["id"]],
                "contradicting_fact_ids": [],
                "what_would_confirm": "",
                "suggested_relationship": None,
            },
        ],
        "excluded_hypotheses": [
            {
                "title": "Jon Doe Jr is the subject",
                "reason": "Excluded as wrong person",
                "fact_ids": [_fact(factset, "exclusion")["id"]],
            }
        ],
        "graph_intelligence_claims": [],
        "pending_osint": [
            {
                "lane": "visual identification",
                "why": "No photo on file",
                "fact_ids": [_fact(factset, "gap", "photo")["id"]],
            }
        ],
    }
    validated = dg.validate_llm_output(json.dumps(llm_payload), factset)
    assert validated["parse_ok"] is True
    assert [c["text"] for c in validated["summary_claims"]] == [
        "Jon Doe is the subject."
    ]
    assert len(validated["theories"]) == 1
    assert len(validated["connection_hypotheses"]) == 1
    hypothesis = validated["connection_hypotheses"][0]
    assert hypothesis["confidence"] == "medium-high"
    assert hypothesis["suggested_relationship"] == "RELATED_TO"
    assert len(validated["excluded_hypotheses"]) == 1
    assert len(validated["pending_osint"]) == 1
    reasons = " | ".join(entry["reason"] for entry in validated["dropped"])
    assert "unknown" in reasons  # F999 fabricated citation
    assert "no valid fact citations" in reasons
    assert "not present in cited facts" in reasons  # invented email
    assert "not in sketch facts" in reasons  # Zed Nobody
    assert len(validated["dropped"]) == 4


def test_unparseable_llm_output_is_flagged(factset):
    validated = dg.validate_llm_output("not json at all", factset)
    assert validated["parse_ok"] is False
    assert validated["summary_claims"] == []
    assert validated["dropped"][0]["reason"] == "response was not parseable JSON"


# --- Fallback + rendering ------------------------------------------------------


def test_fallback_hypotheses_cite_link_facts(factset):
    fallback = dg.fallback_llm_output(factset)
    assert fallback["summary_claims"]
    for claim in fallback["summary_claims"]:
        assert claim["fact_ids"]
        assert set(claim["fact_ids"]) <= set(factset["fact_by_id"])
    assert fallback["connection_hypotheses"]
    for hypothesis in fallback["connection_hypotheses"]:
        assert hypothesis["supporting_fact_ids"]
        assert hypothesis["confidence"] in dg._CONFIDENCE_LEVELS


def test_render_markdown_format_and_labeling(factset):
    fallback = dg.fallback_llm_output(factset)
    meta = {"run_id": "testrun123", "llm_status": "fallback_unavailable", "dropped_count": 0}
    markdown = dg.render_markdown(factset, fallback, meta)
    assert markdown.startswith("---\n")
    assert "entity_type: \"person\"" in markdown or "entity_type: person" in markdown
    assert "[[PERSON - Jane Doe]]" in markdown
    assert "validation:" in markdown
    assert "discovered_via" in markdown
    for heading in (
        "## Summary",
        "### Theories",
        "## Identity / Identifiers",
        "## Addresses",
        "## Phones",
        "### Removed / not theirs",
        "## Emails",
        "## Family & Relationships",
        "## Associates",
        "## Occupation / Employment",
        "## Court Records",
        "## Public Records",
        "## Owned Assets",
        "## Social Media",
        "## Known Accounts",
        "## Visual Identification",
        "## Timeline",
        "## Verification / Validation",
        "## Notes",
        "### Identity corroboration",
        "### Gaps (prioritized)",
        "### Strong corroborations",
        "### Stale-data / reassignment risk",
        "### Operational flags",
        "### Ethical / scope notes",
        "## Excluded Hypotheses",
        "## Pending OSINT",
        "## Investigation Path",
        "## Sources",
        "## Graph Intelligence",
        "## Confidence Assessment",
        "## Fact Index",
        "## Update 2026-12-07 12:00",
    ):
        assert heading in markdown, f"missing section {heading}"
    assert "Hypothesis (not a recorded relationship)" in markdown
    assert "confidence:" in markdown
    assert "facts-only" in markdown  # fallback note
    assert "None recorded in graph." in markdown  # explicit-empty sections
    assert "First dossier generation for Jon Doe" in markdown
    # Notes subsections render in example order.
    notes_block = markdown.split("## Notes")[1].split("## Excluded Hypotheses")[0]
    subsection_positions = [
        notes_block.index(f"### {label}")
        for _key, label in dg.NOTES_SUBSECTIONS
    ]
    assert subsection_positions == sorted(subsection_positions)
    assert "8125550100" in markdown  # excluded phone kept with reason
    assert "wrong person" in markdown  # exclusion reason intact
    assert "[F001]" in markdown


def test_tiptap_roundtrip_to_markdown(factset):
    fallback = dg.fallback_llm_output(factset)
    meta = {"run_id": "testrun123", "llm_status": "llm", "dropped_count": 0}
    document = dg.render_tiptap(factset, fallback, meta, "LLM Dossier — Jon Doe")
    assert document["type"] == "doc"
    markdown = dg.tiptap_to_markdown(document)
    assert markdown.startswith("---\n")
    assert "# PERSON - Jon Doe" in markdown
    assert "## Summary" in markdown
    assert "## Graph Intelligence" in markdown
    assert "[F001]" in markdown
    assert dg.dossier_markdown_filename("LLM Dossier — Jon Doe") == "llm-dossier-jon-doe.md"


# --- User-initiation gating ------------------------------------------------------


def test_no_post_enrichment_auto_run_path():
    post_review = (SERVICES_DIR / "post_enrichment_review.py").read_text()
    assert "generate_llm_dossier" not in post_review
    assert "build_dossier" not in post_review
    assert "dossier_generation" not in post_review


def test_chat_tool_requires_explicit_request():
    spec = importlib.util.spec_from_file_location(
        "chat_tools_dossier_test", SERVICES_DIR / "chat_tools.py"
    )
    chat_tools = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = chat_tools
    spec.loader.exec_module(chat_tools)
    CHAT_TOOL_SCHEMAS = chat_tools.CHAT_TOOL_SCHEMAS
    ChatToolExecutor = chat_tools.ChatToolExecutor

    schema = next(
        item["function"]
        for item in CHAT_TOOL_SCHEMAS
        if item["function"]["name"] == "build_dossier"
    )
    assert "USER-INITIATED ONLY" in schema["description"]
    assert schema["parameters"]["required"] == ["investigator_request"]
    executor = ChatToolExecutor.__new__(ChatToolExecutor)
    with pytest.raises(ValueError, match="explicit"):
        executor.build_dossier("tell me about Jon Doe")
    with pytest.raises(ValueError, match="explicit"):
        executor.build_dossier("")


# --- End-to-end generation -------------------------------------------------------


def _install_fake_services(monkeypatch):
    """Patch service factories used by generate_llm_dossier."""
    for _name, _module in _OUR_STUBS.items():
        monkeypatch.setitem(sys.modules, _name, _module)
    services_pkg = _OUR_STUBS["flowsint_core.core.services"]
    repositories_pkg = _OUR_STUBS["flowsint_core.core.repositories"]
    review_service = _OUR_STUBS["flowsint_core.core.services.review_service"]
    exclusion_service = _OUR_STUBS["flowsint_core.core.services.exclusion_service"]

    recorders = SimpleNamespace(created=None, audit=None)
    nodes, edges = fake_graph()

    class FakeSketchService:
        def get_graph(self, sketch_id, user_id):
            return {"nds": nodes, "rls": edges}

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

    class FakeReviewService:
        def find_contradictions(self, sketch_id, user_id, _auto_review=True):
            return CONTRADICTIONS

    class FakeExclusionService:
        def list_exclusions(self, sketch_id, user_id=None):
            return EXCLUSIONS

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

    class FakeObservationRepository:
        def __init__(self, db):
            pass

        def get_by_sketch(self, sketch_id, limit=5000):
            return []

    monkeypatch.setattr(services_pkg, "create_sketch_service", lambda db: FakeSketchService(), raising=False)
    monkeypatch.setattr(services_pkg, "create_analysis_service", lambda db: FakeAnalysisService(), raising=False)
    monkeypatch.setattr(services_pkg, "create_audit_service", lambda db: FakeAuditService(), raising=False)
    monkeypatch.setattr(repositories_pkg, "SketchRepository", FakeSketchRepository)
    monkeypatch.setattr(repositories_pkg, "InvestigationRepository", FakeInvestigationRepository)
    monkeypatch.setattr(repositories_pkg, "ObservationRepository", FakeObservationRepository)
    monkeypatch.setattr(review_service, "create_review_service", lambda db: FakeReviewService(), raising=False)
    monkeypatch.setattr(
        exclusion_service, "create_exclusion_service", lambda db: FakeExclusionService(), raising=False
    )
    return recorders


def test_generate_llm_dossier_with_fake_llm(monkeypatch, factset):
    recorders = _install_fake_services(monkeypatch)
    identity = _fact(factset, "identity", "Subject is Jon Doe")
    link = _fact(factset, "link", "court case")

    def fake_llm(system_prompt, user_prompt):
        assert "ONLY a JSON object" in system_prompt
        return json.dumps(
            {
                "summary_claims": [
                    {"text": "Jon Doe is the subject.", "fact_ids": [identity["id"]]}
                ],
                "theories": [],
                "connection_hypotheses": [
                    {
                        "title": "Jon and Jane share a court case",
                        "persons": ["Jon Doe", "Jane Doe"],
                        "basis": "court_party",
                        "confidence": "medium-high",
                        "supporting_fact_ids": [link["id"]],
                        "contradicting_fact_ids": [],
                        "what_would_confirm": "Read the case party list",
                        "suggested_relationship": "RELATED_TO",
                    }
                ],
                "excluded_hypotheses": [],
                "graph_intelligence_claims": [],
                "pending_osint": [],
            }
        )

    analysis = dg.generate_llm_dossier(
        db=object(),
        investigation_id=uuid4(),
        sketch_id=uuid4(),
        user_id=uuid4(),
        llm_complete=fake_llm,
    )
    assert analysis.title.startswith("LLM Dossier — Jon Doe — ")
    assert analysis._dossier_meta["llm_status"] == "llm"
    assert analysis._dossier_meta["hypothesis_count"] == 1
    text = json.dumps(recorders.created["content"], ensure_ascii=False)
    assert "Jon and Jane share a court case" in text
    assert "Hypothesis (not a recorded relationship)" in text
    assert recorders.audit["action"] == "dossier.generated"
    assert recorders.audit["details"]["initiation"] == "user"


def test_generate_llm_dossier_fallback_when_llm_down(monkeypatch):
    recorders = _install_fake_services(monkeypatch)
    analysis = dg.generate_llm_dossier(
        db=object(),
        investigation_id=uuid4(),
        sketch_id=uuid4(),
        user_id=uuid4(),
        llm_complete=lambda system, user: None,
    )
    assert analysis._dossier_meta["llm_status"] == "fallback_unavailable"
    text = json.dumps(recorders.created["content"], ensure_ascii=False)
    assert "facts-only" in text
    assert "Hypothesis (not a recorded relationship)" in text
    assert recorders.audit["details"]["llm_status"] == "fallback_unavailable"


# --- I6 format parity: golden section order + gap closures --------------------


def test_golden_format_canonical_section_order(factset):
    """All canonical PERSON-note sections render, in order."""
    fallback = dg.fallback_llm_output(factset)
    meta = {"run_id": "golden1", "llm_status": "fallback_unavailable", "dropped_count": 0}
    markdown = dg.render_markdown(factset, fallback, meta)
    positions = []
    for heading in dg.CANONICAL_DOSSIER_SECTIONS:
        marker = f"## {heading}\n"
        assert marker in markdown, f"missing canonical section {heading}"
        positions.append(markdown.index(marker))
    assert positions == sorted(positions), "canonical sections out of order"
    # Theories subsection with confidence labeling under Summary.
    summary_block = markdown.split("## Identity / Identifiers")[0]
    assert "### Theories" in summary_block
    # Frontmatter parity keys (Obsidian vault conventions).
    frontmatter = markdown.split("---")[1]
    for key in ("entity_type:", "name:", "uid:", "tags:", "investigations:",
                "provenance:", "aliases:", "dob:", "status:", "created:",
                "last_updated:", "relatives:", "parents:", "linked_addresses:",
                "phone_numbers:", "linked_phones:", "emails:",
                "validation:", "confidence:"):
        assert key in frontmatter, f"frontmatter missing {key}"
    # Provenance maps fields (not fact kinds) to sources.
    assert "phone_numbers:" in frontmatter.split("provenance:")[1]
    # Fields with no data are omitted (no middle name / spouse on file).
    assert "middle_name:" not in frontmatter
    assert "ex_spouse:" not in frontmatter
    assert "marital_status:" not in frontmatter
    # Jane Doe is the subject's parent (PARENT_OF incoming).
    assert "[[PERSON - Jane Doe]]" in frontmatter.split("parents:")[1].split("relatives:")[0]
    # Prior-holder phone is removed, not a live phone_number.
    assert "[[PHONE - 8125550100]]" in frontmatter.split("removed_phones:")[1]
    assert "8125550100" not in frontmatter.split("phone_numbers:")[1].split("linked_phones:")[0]
    assert "[[PERSON - Jane Doe]]" in frontmatter
    # Body wikilinks for addresses/phones/emails/family.
    assert "[[ADDR - " in markdown
    assert "[[PHONE - 8122516879]]" in markdown
    assert "[[EMAIL - jon@example.com]]" in markdown
    # Addresses chronological note + per-address confidence.
    addresses_block = markdown.split("## Addresses")[1].split("## Phones")[0]
    assert "Chronological" in addresses_block
    assert "confidence" in addresses_block
    # Verification section names identity-verification status.
    validation_block = markdown.split("## Verification / Validation")[1]
    assert "Identity verification" in validation_block
    # Deterministic pending lanes render without an LLM.
    pending_block = markdown.split("## Pending OSINT")[1].split("## Sources")[0]
    assert "Suggested next lanes" in pending_block
    # Excluded not-theirs indexed in Excluded Hypotheses.
    excluded_block = markdown.split("## Excluded Hypotheses")[1].split("## Pending OSINT")[0]
    assert "8125550100" in excluded_block
    assert "wrong person" in excluded_block


def test_excluded_email_prior_holder():
    """Prior-holder emails render as excluded, symmetric to phones."""
    nodes, edges = fake_graph()
    nodes.append(_node("n11", "email", "old@example.com", {
        "email": "old@example.com", "source": "thatsthem",
    }))
    edges.append(_edge("e12", "n1", "n11", "HAS_EMAIL",
                       {"holder_kind": "prior_holder", "source": "thatsthem"}))
    fs = dg.extract_facts(nodes, edges, generated_at="2026-12-07T12:00:00+00:00")
    excluded = _fact(fs, "excluded_email", "old@example.com")
    assert excluded["confidence"] == "excluded"
    fallback = dg.fallback_llm_output(fs)
    markdown = dg.render_markdown(
        fs, fallback, {"run_id": "r2", "llm_status": "fallback_unavailable", "dropped_count": 0}
    )
    emails_block = markdown.split("## Emails")[1].split("## Family")[0]
    assert "### Removed / not theirs" in emails_block
    assert "old@example.com" in emails_block
    excluded_block = markdown.split("## Excluded Hypotheses")[1].split("## Pending OSINT")[0]
    assert "Excluded email" in excluded_block


def test_addresses_render_chronologically():
    """Address facts sort by recorded period, undated last."""
    nodes, edges = fake_graph()
    nodes.append(_node("n12", "location", "10 Old St", {
        "address": "10 Old St", "city": "Terre Haute", "state": "IN",
        "zip": "47801", "source": "anywho",
    }))
    nodes.append(_node("n13", "location", "99 Undated Rd", {
        "address": "99 Undated Rd", "city": "Terre Haute", "state": "IN",
        "zip": "47802", "source": "anywho",
    }))
    edges.append(_edge("e13", "n1", "n12", "LIVED_AT",
                       {"valid_from": "2001", "valid_until": "2005"}))
    edges.append(_edge("e14", "n1", "n13", "LIVED_AT", {}))
    fs = dg.extract_facts(nodes, edges, generated_at="2026-12-07T12:00:00+00:00")
    address_texts = [f["text"] for f in fs["facts"] if f["kind"] == "address"]
    old_idx = next(i for i, t in enumerate(address_texts) if "10 Old St" in t)
    rose_idx = next(i for i, t in enumerate(address_texts) if "3312 E Rose Hill" in t)
    undated_idx = next(i for i, t in enumerate(address_texts) if "99 Undated" in t)
    assert old_idx < rose_idx < undated_idx


# --- Example-format gap closures: kinship, records, assets, updates ---------


def _family_graph(*, divorced=False):
    """Subject + parent + spouse + child + sibling + records/assets."""
    nodes, edges = fake_graph()
    nodes[0]["nodeProperties"]["middle_name"] = "Quincy"
    nodes.extend([
        _node("n20", "individual", "Wanda Doe", {
            "full_name": "Wanda Doe", "investigation_role": "family_member",
            "source": "mycase",
        }),
        _node("n21", "individual", "Kid Doe", {
            "full_name": "Kid Doe", "investigation_role": "family_member",
            "source": "obituary",
        }),
        _node("n22", "individual", "Sib Doe", {
            "full_name": "Sib Doe", "investigation_role": "family_member",
            "source": "truepeoplesearch",
        }),
        _node("n23", "vehicle", "2012 GMC Acadia", {
            "make": "GMC", "model": "Acadia", "plate": "ABC123",
            "source": "records",
        }),
        _node("n24", "document", "Marriage license Jon Doe Wanda Doe", {
            "title": "Marriage license Jon Doe Wanda Doe",
            "doc_type": "marriage_license", "source": "imll",
        }),
        _node("n25", "location", "9 Owned Ln", {
            "address": "9 Owned Ln", "city": "Terre Haute", "state": "IN",
            "zip": "47805", "owner": "Jon Doe", "parcel_id": "84-01-001",
            "source": "beacon",
        }),
    ])
    edges.extend([
        _edge("e20", "n1", "n20", "MARRIED_TO", {"source": "imll"}),
        _edge("e21", "n1", "n21", "PARENT_OF", {"source": "obituary"}),
        _edge("e22", "n1", "n22", "SIBLING_OF", {"source": "truepeoplesearch"}),
        _edge("e23", "n1", "n23", "OWNS", {"source": "records"}),
        _edge("e24", "n1", "n24", "HAS_DOCUMENT", {"source": "imll"}),
        _edge("e25", "n1", "n25", "OWNS", {"valid_from": "2015"}),
    ])
    if divorced:
        nodes.append(_node("n26", "courtcase", "84D02-2101-DR-000001", {
            "case_number": "84D02-2101-DR-000001", "case_type": "DR",
            "status": "decided", "filing_date": "2021-01-05",
            "court": "Vigo Superior 2",
            "parties": "Jon Doe v Wanda Doe",
            "summary": "Dissolution of marriage granted",
            "source": "mycase",
        }))
        edges.append(_edge("e26", "n1", "n26", "PARTY_TO", {"source": "mycase"}))
        edges.append(_edge("e27", "n20", "n26", "PARTY_TO", {"source": "mycase"}))
    return nodes, edges


def test_frontmatter_kinship_and_marital_status():
    nodes, edges = _family_graph()
    fs = dg.extract_facts(nodes, edges, generated_at="2026-12-07T12:00:00+00:00")
    markdown = dg.render_markdown(
        fs, dg.fallback_llm_output(fs),
        {"run_id": "kin1", "llm_status": "fallback_unavailable", "dropped_count": 0},
    )
    frontmatter = markdown.split("---")[1]
    assert "middle_name:" in frontmatter
    assert "Quincy" in frontmatter
    assert "marital_status:" in frontmatter
    assert "married to Wanda Doe" in frontmatter
    assert "[[PERSON - Kid Doe]]" in frontmatter.split("children:")[1]
    assert "[[PERSON - Jane Doe]]" in frontmatter.split("parents:")[1]
    assert "[[PERSON - Sib Doe]]" in frontmatter.split("siblings:")[1]
    assert "ex_spouse:" not in frontmatter


def test_frontmatter_ex_spouse_from_dissolution():
    nodes, edges = _family_graph(divorced=True)
    fs = dg.extract_facts(nodes, edges, generated_at="2026-12-07T12:00:00+00:00")
    markdown = dg.render_markdown(
        fs, dg.fallback_llm_output(fs),
        {"run_id": "kin2", "llm_status": "fallback_unavailable", "dropped_count": 0},
    )
    frontmatter = markdown.split("---")[1]
    assert "ex_spouse:" in frontmatter
    assert "[[PERSON - Wanda Doe]]" in frontmatter.split("ex_spouse:")[1]
    assert "divorced from Wanda Doe (84D02-2101-DR-000001)" in frontmatter


def test_ex_spouse_dn_domestic_relations_surname_first_parties():
    """Indiana DN cases: 'Domestic Relations' type + 'Surname, First'
    party lists must still reclassify the spouse as ex-spouse
    (Farrah/Kover live case)."""
    factset = {
        "dossier": {
            "subject": {"name": "Farrah L Johnson"},
            "family": [
                {"name": "Zoltan Kover", "relationship": "spouse",
                 "edge_label": "MARRIED_TO", "direction": "outgoing",
                 "basis": "marriage license"},
            ],
            "court_cases": [
                {"case_number": "84D01-2209-DN-005902",
                 "case_type": "DN - Domestic Relations without Children",
                 "summary": "",
                 "parties": "['Johnson, Farrah', 'Kover, Zoltan']"},
            ],
        },
        "facts": [],
    }
    kinship = dg.derive_kinship(factset)
    assert kinship["ex_spouse"] == ["Zoltan Kover"]
    assert kinship["spouse"] == []
    status = dg.derive_marital_status(factset)
    assert status == "divorced from Zoltan Kover (84D01-2209-DN-005902)"


def test_public_records_owned_assets_known_accounts():
    nodes, edges = _family_graph()
    fs = dg.extract_facts(nodes, edges, generated_at="2026-12-07T12:00:00+00:00")
    kinds = {fact["kind"] for fact in fs["facts"]}
    assert "public_record" in kinds
    assert "asset" in kinds
    assert "investigation" in kinds
    _fact(fs, "public_record", "Marriage license")
    _fact(fs, "public_record", "Property record for 9 Owned Ln")
    _fact(fs, "asset", "Vehicle: 2012 GMC Acadia")
    _fact(fs, "asset", "Owned property: 9 Owned Ln")
    markdown = dg.render_markdown(
        fs, dg.fallback_llm_output(fs),
        {"run_id": "rec1", "llm_status": "fallback_unavailable", "dropped_count": 0},
    )
    public_block = markdown.split("## Public Records")[1].split("## Owned Assets")[0]
    assert "Marriage license" in public_block
    assert "parcel_id" in public_block
    assets_block = markdown.split("## Owned Assets")[1].split("## Social Media")[0]
    assert "2012 GMC Acadia" in assets_block
    accounts_block = markdown.split("## Known Accounts")[1].split("## Visual Identification")[0]
    assert "GitHub account: jondoe" in accounts_block
    assert "Email account:" in accounts_block
    assert "[[EMAIL - jon@example.com]]" in accounts_block
    path_block = markdown.split("## Investigation Path")[1].split("## Sources")[0]
    assert "truepeoplesearch" in path_block
    # Notes gaps no longer flag public records / owned assets.
    notes_block = markdown.split("## Notes")[1].split("## Excluded Hypotheses")[0]
    assert "No public records (marriage license" not in notes_block


def test_llm_notes_citation_validated(factset):
    identity = _fact(factset, "identity", "Subject is Jon Doe")
    payload = {
        "summary_claims": [{"text": "Jon Doe is the subject.", "fact_ids": [identity["id"]]}],
        "theories": [],
        "connection_hypotheses": [],
        "excluded_hypotheses": [],
        "graph_intelligence_claims": [],
        "pending_osint": [],
        "notes": [
            {"subsection": "identity_corroboration",
             "text": "Subject identity is recorded on the sketch node.",
             "fact_ids": [identity["id"]]},
            {"subsection": "gaps", "text": "Uncited gap claim.", "fact_ids": ["F999"]},
            {"subsection": "bogus", "text": "Bad subsection.", "fact_ids": [identity["id"]]},
        ],
    }
    validated = dg.validate_llm_output(json.dumps(payload), factset)
    assert len(validated["notes"]) == 1
    assert validated["notes"][0]["subsection"] == "identity_corroboration"
    assert len(validated["dropped"]) == 2
    markdown = dg.render_markdown(
        factset, validated,
        {"run_id": "notes1", "llm_status": "llm", "dropped_count": 2},
    )
    notes_block = markdown.split("## Notes")[1].split("## Excluded Hypotheses")[0]
    assert "Subject identity is recorded on the sketch node." in notes_block
    assert "Uncited gap claim." not in notes_block


def test_update_sections_preserved_across_generations():
    nodes, edges = fake_graph()
    fs1 = dg.extract_facts(nodes, edges, generated_at="2026-12-07T12:00:00+00:00")
    md1 = dg.render_markdown(
        fs1, dg.fallback_llm_output(fs1),
        {"run_id": "gen1", "llm_status": "fallback_unavailable", "dropped_count": 0},
    )
    prior_updates = dg.extract_update_sections(md1)
    assert len(prior_updates) == 1
    assert prior_updates[0][0] == "Update 2026-12-07 12:00"
    assert "First dossier generation" in prior_updates[0][1]

    # Second generation: add a vehicle so Owned Assets populates.
    nodes2, edges2 = _family_graph()
    fs2 = dg.extract_facts(nodes2, edges2, generated_at="2026-12-08T09:30:00+00:00")
    md2 = dg.render_markdown(
        fs2, dg.fallback_llm_output(fs2),
        {
            "run_id": "gen2",
            "llm_status": "fallback_unavailable",
            "dropped_count": 0,
            "prior_updates": prior_updates,
            "prior_populated_sections": dg._populated_from_markdown(md1),
            "prior_dossier_title": "LLM Dossier — Jon Doe — 2026-12-07 12:00",
        },
    )
    updates2 = dg.extract_update_sections(md2)
    assert [heading for heading, _body in updates2] == [
        "Update 2026-12-07 12:00",
        "Update 2026-12-08 09:30",
    ]
    # Prior update body preserved verbatim.
    assert prior_updates[0][1] in md2
    new_body = updates2[1][1]
    assert "Cited facts:" in new_body
    assert "Owned Assets" in new_body  # newly populated
    assert "Newly populated since previous dossier:" in new_body
    assert "Prior Update sections preserved: 1" in new_body
    # Update sections render after Fact Index.
    assert md2.index("## Fact Index") < md2.index("## Update 2026-12-07 12:00")


def test_generate_preserves_updates_end_to_end(monkeypatch):
    recorders = _install_fake_services(monkeypatch)
    first = dg.generate_llm_dossier(
        db=object(), investigation_id=uuid4(), sketch_id=uuid4(),
        user_id=uuid4(), llm_complete=lambda system, user: None,
    )
    assert first._dossier_meta["prior_update_sections_preserved"] == 0
    first_content = recorders.created["content"]
    first_markdown = dg.tiptap_to_markdown(first_content)
    first_updates = dg.extract_update_sections(first_markdown)
    assert len(first_updates) == 1

    repositories_pkg = _OUR_STUBS["flowsint_core.core.repositories"]

    class FakeAnalysisRepository:
        def __init__(self, db):
            pass

        def get_by_investigation(self, investigation_id):
            return [
                SimpleNamespace(
                    title=first.title,
                    description="User-initiated LLM dossier for Jon Doe",
                    content=first_content,
                    created_at="2026-12-07T12:00:00+00:00",
                )
            ]

    monkeypatch.setattr(repositories_pkg, "AnalysisRepository", FakeAnalysisRepository)
    second = dg.generate_llm_dossier(
        db=object(), investigation_id=uuid4(), sketch_id=uuid4(),
        user_id=uuid4(), llm_complete=lambda system, user: None,
    )
    assert second._dossier_meta["prior_update_sections_preserved"] == 1
    second_markdown = dg.tiptap_to_markdown(recorders.created["content"])
    second_updates = dg.extract_update_sections(second_markdown)
    assert len(second_updates) == 2
    assert second_updates[0][0] == first_updates[0][0]
    assert "Prior Update sections preserved: 1" in second_updates[1][1]
