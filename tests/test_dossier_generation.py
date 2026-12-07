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
        "## Occupation",
        "## Court Records",
        "## Social Media",
        "## Visual Identification",
        "## Timeline",
        "## Investigation Path",
        "## Verification / Validation",
        "## Excluded Hypotheses",
        "## Pending OSINT",
        "## Sources",
        "## Graph Intelligence",
        "## Confidence Assessment",
        "## Fact Index",
    ):
        assert heading in markdown, f"missing section {heading}"
    assert "Hypothesis (not a recorded relationship)" in markdown
    assert "confidence:" in markdown
    assert "facts-only" in markdown  # fallback note
    assert "No data in sketch." in markdown  # occupation lane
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
    assert "# LLM Dossier — Jon Doe" in markdown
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
    for key in ("uid:", "tags:", "investigations:", "provenance:",
                "relatives:", "linked_addresses:", "linked_phones:",
                "validation:", "confidence:"):
        assert key in frontmatter, f"frontmatter missing {key}"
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
