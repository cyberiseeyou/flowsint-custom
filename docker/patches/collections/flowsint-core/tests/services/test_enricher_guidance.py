"""Tests for the enricher guidance catalog (Track H2).

Covers: guidance coverage for every registered enricher,
guidance fields matching registry metadata, accuracy spot
checks against verified enricher behavior, catalog/detail
exposure, chat list/guidance tools returning full untruncated
guidance, assistant reachability of every enricher (including
chat creation of ASN/CIDR/CryptoWallet seed nodes), and the
system-prompt tool-selection doctrine.
"""
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from flowsint_enrichers import ENRICHER_REGISTRY, load_all_enrichers

from flowsint_core.core.models import Profile
from flowsint_core.core.services.chat_service import (
    TOOL_SYSTEM_PROMPT_ADDENDUM,
)
from flowsint_core.core.services.chat_tools import (
    CHAT_TOOL_SCHEMAS,
    GUIDANCE_TOOL_RESULT_CHARS,
    ChatToolExecutor,
    _serialize_tool_result,
)
from flowsint_core.core.services.enricher_catalog_service import (
    EnricherCatalogService,
)
from flowsint_core.core.services.enricher_guidance import (
    GUIDANCE,
    compact_index_entry,
    guidance_for,
    unguided_enrichers,
)


@pytest.fixture(scope="module")
def registry_metas():
    load_all_enrichers()
    return ENRICHER_REGISTRY.list()


@pytest.fixture(scope="module")
def metas_by_name(registry_metas):
    return {m["name"]: m for m in registry_metas}


# ------------------------------------------------------------------
# Coverage + structure
# ------------------------------------------------------------------


def test_guidance_covers_every_registered_enricher(registry_metas):
    """Adding an enricher without guidance must fail."""
    names = [m["name"] for m in registry_metas]
    assert unguided_enrichers(names) == []
    assert len(GUIDANCE) >= len(names)


def test_every_guidance_entry_is_complete_and_reviewed(metas_by_name):
    for name, meta in metas_by_name.items():
        guidance = guidance_for(name, meta)
        assert guidance["reviewed"] is True, name
        assert guidance["purpose"].strip(), name
        assert guidance["required_inputs"]["identifier_requirements"], name
        assert guidance["expected_outputs"]["key_data"], name
        assert guidance["when_to_use"], name
        assert guidance["when_not_to_use"], name
        assert isinstance(guidance["prerequisites"], list), name


def test_guidance_types_match_registry_metadata(metas_by_name):
    """Input/output types come from the enricher class, never prose."""
    for name, meta in metas_by_name.items():
        guidance = guidance_for(name, meta)
        assert guidance["input_type"] == meta["inputs"]["type"], name
        assert guidance["output_type"] == meta["outputs"]["type"], name
        assert (
            guidance["required_inputs"]["node_type"]
            == meta["inputs"]["type"]
        ), name
        assert (
            guidance["expected_outputs"]["node_type"]
            == meta["outputs"]["type"]
        ), name


def test_required_vault_keys_appear_in_prerequisites(metas_by_name):
    for name, meta in metas_by_name.items():
        guidance = guidance_for(name, meta)
        joined = " ".join(guidance["prerequisites"])
        for param in meta.get("params_schema") or []:
            if param.get("type") == "vaultSecret" and param.get(
                "required", True
            ):
                assert param["name"] in joined, (name, param["name"])


def test_guidance_fallback_is_unreviewed_for_unknown_enricher():
    guidance = guidance_for(
        "brand_new_enricher",
        {
            "description": "Does a new thing.",
            "inputs": {"type": "Domain"},
            "outputs": {"type": "Ip"},
            "params_schema": [],
        },
    )
    assert guidance["reviewed"] is False
    assert guidance["input_type"] == "Domain"
    assert guidance["output_type"] == "Ip"
    assert any(
        "not yet curated" in item for item in guidance["when_not_to_use"]
    )


# ------------------------------------------------------------------
# Accuracy spot checks (verified against enricher source)
# ------------------------------------------------------------------


def test_mycase_guidance_is_indiana_court_specific(metas_by_name):
    guidance = guidance_for(
        "individual_to_mycase", metas_by_name["individual_to_mycase"]
    )
    assert guidance["input_type"] == "Individual"
    assert guidance["output_type"] == "CourtCase"
    assert "Indiana" in guidance["purpose"]
    assert any("Indiana" in item for item in guidance["when_to_use"])
    assert any(
        "no Indiana" in item for item in guidance["when_not_to_use"]
    )
    assert any(
        "CourtCase" in item
        for item in guidance["expected_outputs"]["key_data"]
    )


def test_phone_to_infos_guidance_names_hardcoded_country_code(
    metas_by_name,
):
    guidance = guidance_for(
        "phone_to_infos", metas_by_name["phone_to_infos"]
    )
    assert any("+33" in item for item in guidance["when_not_to_use"])
    assert "Amazon" in guidance["purpose"]


def test_records_guidance_says_it_fetches_nothing(metas_by_name):
    guidance = guidance_for(
        "individual_to_records", metas_by_name["individual_to_records"]
    )
    assert any(
        "fetches nothing" in item
        for item in guidance["when_not_to_use"]
    )


def test_holehe_guidance_warns_about_reset_endpoints(metas_by_name):
    guidance = guidance_for(
        "email_to_holehe", metas_by_name["email_to_holehe"]
    )
    assert any(
        "reset" in item for item in guidance["when_not_to_use"]
    )


def test_people_search_guidance_names_verification_gate(metas_by_name):
    for name in (
        "individual_to_tps",
        "individual_to_thatsthem",
        "individual_to_anywho",
        "individual_to_ftn",
        "individual_to_idcrawl",
        "individual_to_fastpeoplesearch",
        "individual_to_nuwber",
    ):
        guidance = guidance_for(name, metas_by_name[name])
        joined = " ".join(guidance["expected_outputs"]["key_data"])
        assert "identity_verification" in joined, name
        assert "leads Document" in joined, name


def test_ip_to_ports_guidance_names_default_mode(metas_by_name):
    guidance = guidance_for("ip_to_ports", metas_by_name["ip_to_ports"])
    joined = " ".join(guidance["prerequisites"])
    assert "mode" in joined and "passive" in joined


def test_flm_summary_guidance_marks_it_retired(metas_by_name):
    guidance = guidance_for(
        "individual_to_flm_summary",
        metas_by_name["individual_to_flm_summary"],
    )
    assert "Retired" in guidance["purpose"]
    assert any(
        "retired" in item for item in guidance["when_not_to_use"]
    )


def test_dummy_enrichers_are_marked_synthetic(metas_by_name):
    for name in ("domain_to_dummy", "ip_to_dummy_domains"):
        guidance = guidance_for(name, metas_by_name[name])
        assert "fabricat" in " ".join(guidance["when_not_to_use"])


# ------------------------------------------------------------------
# Catalog exposure
# ------------------------------------------------------------------


class _FakeRegistry:
    def __init__(self, metas):
        self._metas = metas

    def list(self, exclude=None):
        return [m for m in self._metas if m["name"] not in (exclude or [])]


class _FakeKeyService:
    def get_keys_for_user(self, user_id):
        return []


def test_catalog_and_detail_include_guidance(db_session, metas_by_name):
    registry = _FakeRegistry(
        [metas_by_name["individual_to_mycase"], metas_by_name["domain_to_whois"]]
    )
    service = EnricherCatalogService(
        db=db_session, key_service=_FakeKeyService()
    )
    user = Profile(email="guidance@test.local", hashed_password="x")
    db_session.add(user)
    db_session.commit()

    catalog = service.build_catalog(user.id, registry)
    by_name = {e["name"]: e for e in catalog}
    mycase = by_name["individual_to_mycase"]["guidance"]
    assert mycase["reviewed"] is True
    assert "Indiana" in mycase["purpose"]
    assert mycase["required_inputs"]["node_type"] == "Individual"
    assert mycase["expected_outputs"]["node_type"] == "CourtCase"

    detail = service.get_detail("individual_to_mycase", user.id, registry)
    assert detail["guidance"] == mycase
    assert "recent_runs" in detail


# ------------------------------------------------------------------
# Chat tools
# ------------------------------------------------------------------


@pytest.fixture()
def executor(db_session, registry_metas):
    return ChatToolExecutor(
        db=db_session,
        user_id=uuid4(),
        investigation_id=None,
        sketch_id=None,
        enricher_catalog=registry_metas,
    )


def test_list_enrichers_returns_full_index_untruncated(
    executor, registry_metas
):
    result = executor.list_enrichers()
    assert result["count"] == len(registry_metas)
    assert result["total_available"] == len(registry_metas)
    assert len(result["enrichers"]) == len(registry_metas)
    names = {e["name"] for e in result["enrichers"]}
    assert names == {m["name"] for m in registry_metas}
    for entry in result["enrichers"]:
        assert entry["purpose"].strip(), entry["name"]
        assert entry["input_type"], entry["name"]
        assert entry["output_type"], entry["name"]


def test_list_enrichers_serializes_without_truncation(executor):
    raw = executor.execute("list_enrichers", "{}")
    parsed = json.loads(raw)
    assert "truncated" not in parsed
    assert parsed["count"] == parsed["total_available"]
    assert len(parsed["enrichers"]) == parsed["count"]


def test_list_enrichers_filters_by_input_type(executor, registry_metas):
    expected = [
        m for m in registry_metas if m["inputs"]["type"] == "Individual"
    ]
    result = executor.list_enrichers(input_type="Individual")
    assert result["count"] == len(expected)
    assert all(
        e["input_type"] == "Individual" for e in result["enrichers"]
    )


def test_list_enrichers_query_finds_court_tools(executor):
    result = executor.list_enrichers(query="court records")
    names = {e["name"] for e in result["enrichers"]}
    assert "individual_to_mycase" in names
    assert "individual_to_judyrecords" in names


def test_get_enricher_guidance_returns_full_guidance(
    executor, metas_by_name
):
    result = executor.get_enricher_guidance("individual_to_mycase")
    expected = guidance_for(
        "individual_to_mycase", metas_by_name["individual_to_mycase"]
    )
    assert result["guidance"] == expected
    raw = _serialize_tool_result(
        result, max_chars=GUIDANCE_TOOL_RESULT_CHARS
    )
    parsed = json.loads(raw)
    assert "truncated" not in parsed
    assert parsed["guidance"] == expected


def test_get_enricher_guidance_via_execute(executor):
    raw = executor.execute(
        "get_enricher_guidance",
        json.dumps({"enricher_name": "phone_to_tps"}),
    )
    parsed = json.loads(raw)
    assert parsed["enricher"] == "phone_to_tps"
    assert parsed["guidance"]["reviewed"] is True
    assert any(
        "temporal" in item.lower()
        for item in parsed["guidance"]["expected_outputs"]["key_data"]
    )


def test_get_enricher_guidance_unknown_name_raises(executor):
    with pytest.raises(ValueError, match="unknown enricher"):
        executor.get_enricher_guidance("individual_to_nope")


def test_chat_schemas_expose_guidance_tools():
    by_name = {
        s["function"]["name"]: s["function"] for s in CHAT_TOOL_SCHEMAS
    }
    assert "get_enricher_guidance" in by_name
    assert by_name["get_enricher_guidance"]["parameters"]["required"] == [
        "enricher_name"
    ]
    list_props = by_name["list_enrichers"]["parameters"]["properties"]
    assert {"input_type", "category", "query"} <= set(list_props)
    assert "run_enricher" in by_name
    assert "run_enrichers" in by_name


def test_every_enricher_is_reachable_via_chat(executor, registry_metas):
    """No registry entry the assistant cannot invoke by name."""
    catalog_names = {e.get("name") for e in executor._enricher_catalog}
    assert catalog_names == {m["name"] for m in registry_metas}
    for meta in registry_metas:
        entry = compact_index_entry(meta)
        assert entry["name"] == meta["name"]
        assert guidance_for(meta["name"], meta)["reviewed"] is True


def _canonical(node_type):
    return node_type.lower().replace("_", "").replace(" ", "")


def test_chat_can_seed_every_enricher_input_type(registry_metas):
    """create_node covers every input type (except Any/n8n)."""
    input_types = {
        _canonical(m["inputs"]["type"])
        for m in registry_metas
        if m["inputs"]["type"] != "Any"
    }
    assert input_types <= ChatToolExecutor._CREATION_NODE_TYPES


def test_create_node_seeds_primary_fields(executor, monkeypatch):
    captured = {}

    def fake_add(node_type, label, properties):
        captured[node_type] = dict(properties)
        return {"node_id": "node-1", "uuid": "uuid-1"}

    monkeypatch.setattr(
        executor, "_find_node_by_type_label", lambda *a, **k: None
    )
    monkeypatch.setattr(executor, "_add_graph_node", fake_add)

    executor.create_node("asn", "AS15169")
    assert captured["asn"]["asn_str"] == "AS15169"
    executor.create_node("cidr", "8.8.8.0/24")
    assert captured["cidr"]["network"] == "8.8.8.0/24"
    executor.create_node("cryptowallet", "0xabc123")
    assert captured["cryptowallet"]["address"] == "0xabc123"


# ------------------------------------------------------------------
# System prompt doctrine
# ------------------------------------------------------------------


def test_system_prompt_teaches_guidance_based_selection():
    prompt = TOOL_SYSTEM_PROMPT_ADDENDUM
    assert "get_enricher_guidance" in prompt
    assert "list_enrichers" in prompt
    assert "advisory input, not an order" in prompt
    assert "Settled pairs" in prompt and "absolute" in prompt
    assert "individual_to_mycase" in prompt
    assert "Never pick a tool from its" in prompt


# ------------------------------------------------------------------
# I6: guidance thoroughness, posture/catalog fixes, selection flow
# ------------------------------------------------------------------

_PLACEHOLDER_PHRASES = (
    "todo", "tbd", "placeholder", "lorem", "coming soon",
    "run the registered enricher", "not yet curated",
)


def test_every_guidance_entry_is_thorough(metas_by_name):
    """Non-trivial scenarios + limitations for every entry (I6)."""
    for name, meta in metas_by_name.items():
        guidance = guidance_for(name, meta)
        use = guidance["when_to_use"]
        limitations = [
            item for item in guidance["when_not_to_use"]
            if "run ledger" not in item
        ]
        assert len(use) >= 2, (name, use)
        assert len(" ".join(use)) >= 80, name
        assert len(limitations) >= 2, (name, limitations)
        assert len(" ".join(limitations)) >= 80, name
        assert len(guidance["purpose"]) >= 40, name
        blob = " ".join(
            [guidance["purpose"]] + use + limitations
        ).lower()
        for phrase in _PLACEHOLDER_PHRASES:
            assert phrase not in blob, (name, phrase)


def test_phone_to_infos_posture_is_active_with_platform_rationale(
    metas_by_name,
):
    guidance = guidance_for("phone_to_infos", metas_by_name["phone_to_infos"])
    assert guidance["posture"] == "active"
    assert "Amazon" in guidance["posture_rationale"]
    assert "+33" in guidance["posture_rationale"]


def test_dorks_posture_is_standard_with_chrome_rationale(metas_by_name):
    guidance = guidance_for(
        "individual_to_dorks", metas_by_name["individual_to_dorks"]
    )
    assert guidance["posture"] == "standard"
    assert "Chrome" in guidance["posture_rationale"]
    assert "sends no queries" not in guidance["posture_rationale"]


def test_phone_variants_posture_is_standard(metas_by_name):
    guidance = guidance_for(
        "phone_to_variants", metas_by_name["phone_to_variants"]
    )
    assert guidance["posture"] == "standard"
    assert "Chrome" in guidance["posture_rationale"]


def test_catalog_includes_n8n_with_launch_metadata(db_session, metas_by_name):
    """Catalog count == registry count (116); n8n documented (I6)."""
    from flowsint_core.core.services.enricher_catalog_service import (
        LAUNCH_EXCLUDED_ENRICHERS,
    )

    registry = _FakeRegistry(list(metas_by_name.values()))
    service = EnricherCatalogService(
        db=db_session, key_service=_FakeKeyService()
    )
    user = Profile(email="catalog@test.local", hashed_password="x")
    db_session.add(user)
    db_session.commit()

    catalog = service.build_catalog(user.id, registry)
    names = {entry["name"] for entry in catalog}
    assert names == set(metas_by_name)
    assert len(catalog) == len(metas_by_name) == 116
    n8n = next(e for e in catalog if e["name"] == "n8n_connector")
    assert n8n["catalog_included"] is True
    assert n8n["launchable"] is False
    assert "webhook" in n8n["launch_exclusion_reason"]
    assert n8n["guidance"]["reviewed"] is True
    others = [e for e in catalog if e["name"] != "n8n_connector"]
    assert all(e["launchable"] is True for e in others)

    detail = service.get_detail("n8n_connector", user.id, registry)
    assert detail["name"] == "n8n_connector"

    metadata = service.catalog_metadata(registry)
    assert metadata["registry_total"] == 116
    assert metadata["catalog_total"] == 116
    assert metadata["guidance_total"] == 116
    assert metadata["launch_excluded"] == LAUNCH_EXCLUDED_ENRICHERS


def test_prompt_selects_from_current_data_not_next_steps():
    """I6: gap-first selection; next-steps advisory; no mechanical runs."""
    prompt = TOOL_SYSTEM_PROMPT_ADDENDUM
    # (a) reads current graph, (b) gaps vs goal, (c) guidance fit,
    # (d) advisory departure with stated reason.
    assert "Select tools from current data" in prompt
    assert "name the gaps" in prompt
    assert "depart from" in prompt and "stated reason" in prompt
    assert "selection rationale" in prompt
    assert "graph gap" in prompt
    # Mechanical defaults removed.
    assert "then follow get_next_steps" not in prompt
    assert "run the suggested people-search enrichers" not in prompt
    assert "run those steps instead of only listing them" not in prompt
    # Settled-pair absoluteness retained.
    assert "Settled pairs are absolute" in prompt


def test_annotate_advisory_steps_filters_settled_and_annotates():
    """Deterministic filtering: settled pairs out, guidance attached."""
    from flowsint_core.core.services.chat_tools import (
        annotate_advisory_steps,
    )

    steps = [
        {"id": "s1", "kind": "launch_enricher", "enricher": "individual_to_tps",
         "node_uuid": "u1", "node_id": "n1", "title": "TPS"},
        {"id": "s2", "kind": "launch_enricher", "enricher": "individual_to_mycase",
         "node_uuid": "u1", "node_id": "n1", "title": "MyCase"},
        {"id": "s3", "kind": "review_merge_candidates", "enricher": None,
         "node_uuid": None, "title": "Merges"},
    ]
    executed = [{"enricher": "individual_to_tps", "target_uuid": "u1"}]
    guidance = {
        "individual_to_mycase": {
            "purpose": "Search Indiana court records.",
            "when_to_use": ["the person has any Indiana tie"],
        },
        "individual_to_tps": {"purpose": "People search.", "when_to_use": ["x"]},
    }
    actionable, settled = annotate_advisory_steps(steps, executed, guidance)
    assert [s["id"] for s in settled] == ["s1"]
    assert settled[0]["settled"] is True
    assert [s["id"] for s in actionable] == ["s2", "s3"]
    mycase = actionable[0]
    assert mycase["advisory"] is True
    assert mycase["guidance_purpose"] == "Search Indiana court records."
    assert "Indiana" in mycase["guidance_when_to_use"]
    assert "depart with a stated reason" in mycase["selection_hint"]
    assert actionable[1]["advisory"] is True


def test_get_next_steps_is_advisory_with_settled_filter(executor, monkeypatch):
    """get_next_steps returns advisory steps; settled never actionable."""
    steps = [
        {"id": "s1", "kind": "launch_enricher", "title": "Run TPS",
         "detail": "d", "priority": 1, "enricher": "individual_to_tps",
         "node_id": "n1", "node_uuid": "u1", "label": "Jon", "action": {}},
        {"id": "s2", "kind": "launch_enricher", "title": "Run MyCase",
         "detail": "d", "priority": 2, "enricher": "individual_to_mycase",
         "node_id": "n1", "node_uuid": "u1", "label": "Jon", "action": {}},
    ]

    class _Review:
        def suggest_next_steps(self, sketch_id, user_id):
            return steps

    monkeypatch.setattr(executor, "_require_sketch", lambda: str(uuid4()))
    monkeypatch.setattr(executor, "_review_service", lambda: _Review())
    monkeypatch.setattr(
        executor, "_run_ledger",
        lambda: ({("individual_to_tps", "u1"): SimpleNamespace(
            last_status="succeeded", last_run_at="2026-12-01",
            last_job_id="j1", run_count=1, retryable=False)}, {}, {"u1": {"label": "Jon"}}),
    )
    result = executor.get_next_steps()
    assert result["advisory"] is True
    assert "not an order" in result["note"]
    assert [s["id"] for s in result["next_steps"]] == ["s2"]
    assert [s["id"] for s in result["settled_steps"]] == ["s1"]
    assert "Indiana" in result["next_steps"][0]["guidance_purpose"]


def test_create_primary_subject_candidates_not_run_list(executor, monkeypatch):
    """Seed result frames enrichers as candidates to evaluate (I6)."""
    monkeypatch.setattr(
        executor, "_find_node_by_type_label", lambda *a, **k: None
    )
    monkeypatch.setattr(
        executor, "_add_graph_node",
        lambda *a, **k: {"node_id": "n1", "uuid": "u1"},
    )
    monkeypatch.setattr(
        executor, "set_investigation_role",
        lambda *a, **k: {"investigation_role": "primary_subject",
                         "enrichment_allowed": True},
    )
    result = executor.create_primary_subject(
        "Jon Doe", place_of_residence="Terre Haute, IN"
    )
    assert result["candidate_enrichers"] == result["suggested_enrichers"]
    assert "individual_to_tps" in result["candidate_enrichers"]
    assert "follow them" not in result["next_action"]
    assert "guidance" in result["next_action"]
    assert "advisory" in result["next_action"]
