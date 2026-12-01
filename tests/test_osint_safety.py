"""Regression tests for investigation boundaries and identity safety."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import os
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


entity_resolution = load_module(
    "osint_entity_resolution", ROOT / "scrapers" / "entity_resolution.py"
)
osint_policy = load_module(
    "osint_policy", ROOT / "enrichers" / "osint_policy.py"
)
osint_common = load_module(
    "osint_common", ROOT / "enrichers" / "osint_common.py"
)


def test_related_person_is_not_an_entity_resolution_candidate():
    assert entity_resolution._is_individual({
        "node_type": "Individual",
        "investigation_role": "related_person",
        "enrichment_allowed": False,
    }) is False


def test_unclassified_individual_is_not_an_enrichment_candidate():
    assert entity_resolution._is_individual({
        "node_type": "Individual",
        "full_name": "Example Person",
    }) is False


def test_explicit_primary_subject_is_an_enrichment_candidate():
    assert entity_resolution._is_individual({
        "node_type": "Individual",
        "full_name": "Example Person",
        "investigation_role": "primary_subject",
        "enrichment_allowed": True,
    }) is True


def test_deterministic_match_is_reviewed_not_automatically_merged():
    old_setting = entity_resolution.AUTO_MERGE_ENABLED
    entity_resolution.AUTO_MERGE_ENABLED = False
    try:
        result = entity_resolution.resolve_individuals(
            [
                {
                    "element_id": "a",
                    "full_name": "Alex Example",
                    "birth_date": "1980-05",
                    "phone": "3175550100",
                },
                {
                    "element_id": "b",
                    "full_name": "Alex Example",
                    "birth_date": "1980-05",
                    "phone": "3175550100",
                },
            ],
            use_llm=False,
        )
        assert result["merges"] == []
        assert len(result["flagged"]) == 1
        assert result["flagged"][0]["recommended_action"] == "review_merge_candidate"
    finally:
        entity_resolution.AUTO_MERGE_ENABLED = old_setting


def test_conflicting_birth_months_are_not_a_merge_candidate():
    result = entity_resolution.score_pair(
        {"full_name": "Alex Example", "birth_date": "1980-05"},
        {"full_name": "Alex Example", "birth_date": "1981-05"},
    )
    assert result["verdict"] == "distinct"


def test_enrichment_policy_blocks_related_people():
    class Related:
        full_name = "Related Person"
        investigation_role = "related_person"
        enrichment_allowed = False

    try:
        osint_policy.assert_enrichment_allowed(Related())
    except ValueError as exc:
        assert "disabled" in str(exc)
    else:
        raise AssertionError("related person should not be enrichable")


def test_enrichment_policy_requires_explicit_primary_subject():
    class Legacy:
        full_name = "Legacy POI"
        investigation_role = None
        enrichment_allowed = None

    try:
        osint_policy.assert_enrichment_allowed(Legacy())
    except ValueError as exc:
        assert "primary_subject" in str(exc)
    else:
        raise AssertionError("unclassified entities must be blocked")


def test_enrichment_policy_allows_explicit_primary_subject():
    class Primary:
        full_name = "Primary POI"
        investigation_role = "primary_subject"
        enrichment_allowed = True

    osint_policy.assert_enrichment_allowed(Primary())


def test_enrichment_policy_allows_family_member():
    # Relatives are unrestricted (Mat, 2026-12-01).
    class Relative:
        full_name = "Relative POI"
        investigation_role = "family_member"
        enrichment_allowed = True

    osint_policy.assert_enrichment_allowed(Relative())
    assert osint_policy.is_enrichment_allowed(
        {"investigation_role": "family_member", "enrichment_allowed": "true"}
    )


def test_enrichment_policy_blocks_associate_even_if_flagged():
    class Associate:
        full_name = "Associate POI"
        investigation_role = "associate"
        enrichment_allowed = True

    try:
        osint_policy.assert_enrichment_allowed(Associate())
    except ValueError as exc:
        assert "disabled" in str(exc)
    else:
        raise AssertionError("associates must stay restricted")


def test_mark_family_and_mark_related_interplay():
    class Node:
        investigation_role = "associate"
        enrichment_allowed = False

    node = osint_common.mark_family(Node())
    assert node.investigation_role == "family_member"
    assert node.enrichment_allowed is True
    # A later associate marking must not downgrade family status.
    node = osint_common.mark_related(node, osint_common.ROLE_ASSOCIATE)
    assert node.investigation_role == "family_member"
    assert node.enrichment_allowed is True


def test_host_api_client_fails_closed_without_token():
    client = load_module(
        "osint_host_api_client", ROOT / "enrichers" / "host_api_client.py"
    )
    with patch.dict(os.environ, {}, clear=True):
        try:
            client.post("http://localhost:8000/trigger-tps", json={})
        except RuntimeError as exc:
            assert "TPS_HOST_API_TOKEN" in str(exc)
        else:
            raise AssertionError("host API client must fail closed without token")


def test_stamp_adds_timezone_aware_collection_timestamp():
    class Node:
        pass

    node = osint_common.stamp(Node())
    from datetime import datetime

    parsed = datetime.fromisoformat(node.collected_at)
    assert parsed.tzinfo is not None


def test_host_api_client_attaches_bearer_token():
    client = load_module(
        "osint_host_api_client_auth", ROOT / "enrichers" / "host_api_client.py"
    )
    sentinel = object()
    with patch.dict(os.environ, {"TPS_HOST_API_TOKEN": "test-secret"}):
        with patch.object(client.requests, "post", return_value=sentinel) as mocked:
            result = client.post(
                "http://localhost:8000/trigger-tps",
                json={"first": "Example"},
                timeout=5,
            )
    assert result is sentinel
    assert mocked.call_args.kwargs["headers"]["Authorization"] == "Bearer test-secret"


def test_host_api_rejects_unauthenticated_post():
    import http.server
    import threading
    import types
    import urllib.error
    import urllib.request

    fake_tps = types.ModuleType("tps")

    class FakeTruePeopleSearch:
        pass

    fake_tps.TruePeopleSearch = FakeTruePeopleSearch
    with patch.dict(sys.modules, {"tps": fake_tps}):
        host_api = load_module(
            "osint_host_api_test",
            ROOT / "host-api" / "tps_host_api.py",
        )

    host_api.HOST_API_TOKEN = "unit-test-token"
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), host_api._Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/not-a-real-endpoint"
    try:
        request = urllib.request.Request(
            url, data=b"{}", headers={"Content-Type": "application/json"}, method="POST"
        )
        try:
            urllib.request.urlopen(request, timeout=3)
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
        else:
            raise AssertionError("unauthenticated POST should be rejected")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

# --- Reconciliation additions (2026-12-01): policy normalization,
# STRONG tightening, relationship tracking, provenance stamping. ---


def test_policy_accepts_string_true_from_ui_round_trip():
    class Primary:
        full_name = "Primary POI"
        investigation_role = "primary_subject"
        enrichment_allowed = "true"

    osint_policy.assert_enrichment_allowed(Primary())
    assert osint_policy.is_enrichment_allowed(Primary()) is True


def test_policy_rejects_string_false_and_missing_role():
    assert osint_policy.is_enrichment_allowed({
        "investigation_role": "primary_subject",
        "enrichment_allowed": "false",
    }) is False
    assert osint_policy.is_enrichment_allowed({
        "enrichment_allowed": True,
    }) is False


def test_shared_phone_and_birth_without_name_match_is_review_only():
    result = entity_resolution.score_pair(
        {
            "full_name": "Jane Smith",
            "birth_date": "1980-05",
            "phone": "3175550100",
        },
        {
            "full_name": "Janet Jones",
            "birth_date": "1980-05",
            "phone": "3175550100",
        },
    )
    assert result["verdict"] == "review"


def test_nickname_variant_with_birth_and_phone_is_strong():
    result = entity_resolution.score_pair(
        {
            "full_name": "Jim Behnke",
            "birth_date": "1975-03",
            "phone": "8125550100",
        },
        {
            "full_name": "James Behnke",
            "birth_date": "1975-03",
            "phone": "8125550100",
        },
    )
    assert result["verdict"] == "merge"


def test_relationship_tracker_preserves_shared_node_relationships():
    tracker = osint_common.RelationshipTracker()
    # Two different people share one phone node: both edges must be kept.
    assert tracker.should_create_relationship("person-a", "phone-1", "HAS_PHONE")
    assert tracker.should_create_relationship("person-b", "phone-1", "HAS_PHONE")
    # The exact same triple is a duplicate.
    assert not tracker.should_create_relationship("person-a", "phone-1", "HAS_PHONE")
    # Node dedupe is tracked separately from relationship dedupe.
    assert not tracker.node_seen("phone-1")
    tracker.mark_node("phone-1")
    assert tracker.node_seen("phone-1")


def test_stamp_provenance_corroborates_on_second_source():
    class Node:
        pass

    node = osint_common.stamp(Node(), source="truepeoplesearch")
    assert node.information_classification == "observed"
    assert node.sources == ["truepeoplesearch"]
    osint_common.stamp(node, source="familytreenow")
    assert node.information_classification == "corroborated"
    assert node.sources == ["familytreenow", "truepeoplesearch"]


def test_stamp_never_downgrades_verified():
    class Node:
        information_classification = "verified"

    node = osint_common.stamp(Node(), source="truepeoplesearch")
    assert node.information_classification == "verified"


def test_mark_related_never_downgrades_primary_subject():
    class Node:
        investigation_role = "primary_subject"
        enrichment_allowed = True

    node = osint_common.mark_related(Node())
    assert node.investigation_role == "primary_subject"
    assert node.enrichment_allowed is True


def test_host_api_post_delegates_with_token_and_returns_status():
    import types

    fake_client = types.ModuleType("flowsint_enrichers.host_api_client")
    captured = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"match_found": True}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return FakeResponse()

    fake_client.post = fake_post
    fake_pkg = types.ModuleType("flowsint_enrichers")
    fake_pkg.host_api_client = fake_client
    with patch.dict(
        sys.modules,
        {
            "flowsint_enrichers": fake_pkg,
            "flowsint_enrichers.host_api_client": fake_client,
        },
    ):
        status, data = osint_common.host_api_post(
            "/trigger-tps", {"first": "Example"}, timeout=5
        )
    assert status == 200
    assert data == {"match_found": True}
    assert captured["url"].endswith("/trigger-tps")
    assert captured["kwargs"]["json"] == {"first": "Example"}
