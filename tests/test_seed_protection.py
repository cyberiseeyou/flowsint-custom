"""Seed protection, exclusion fan-out, and anchor persistence tests.

Covers the 2026-12-02 Farrah wrong-match fixes beyond the gate:
investigator-seeded identity fields survive enricher writes,
merge conflicts prefer the seeded side, exclusion fan-out
computation keeps corroborated nodes, create_primary_subject
persists structured anchors, and host merge-check errors surface
with their error text/code.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CORE = (
    ROOT / "docker" / "patches" / "collections"
    / "flowsint-core" / "src" / "flowsint_core" / "core"
)
sys.path.insert(0, str(ROOT / "scrapers"))
sys.path.insert(0, str(ROOT / "enrichers"))


def _load_module(name: str, path: Path) -> types.ModuleType:
    """Load one module from a file path under a dotted name."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _install_core_stubs() -> dict:
    """Stub upstream packages; load the patched core modules."""
    for pkg_name in (
        "flowsint_core",
        "flowsint_core.core",
        "flowsint_core.core.graph",
        "flowsint_core.core.services",
        "flowsint_core.utils",
    ):
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = []  # type: ignore[attr-defined]
        sys.modules[pkg_name] = pkg

    utils = sys.modules["flowsint_core.utils"]
    utils.flatten = lambda d, **kw: d  # type: ignore[attr-defined]
    utils.unflatten = lambda d, **kw: d  # type: ignore[attr-defined]

    ftypes = types.ModuleType("flowsint_types")

    class FlowsintType:  # noqa: D101 - test stub
        pass

    ftypes.FlowsintType = FlowsintType  # type: ignore[attr-defined]
    sys.modules["flowsint_types"] = ftypes

    _load_module("flowsint_core.core.enums", CORE / "enums.py")
    _load_module("flowsint_core.core.graph.types", CORE / "graph" / "types.py")
    _load_module(
        "flowsint_core.core.graph.serializer", CORE / "graph" / "serializer.py"
    )

    repo_mod = types.ModuleType("flowsint_core.core.graph.repository")
    repo_mod.Neo4jGraphRepository = type("Neo4jGraphRepository", (), {})  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.graph.repository"] = repo_mod
    proto_mod = types.ModuleType("flowsint_core.core.graph.repository_protocol")
    proto_mod.GraphRepositoryProtocol = object  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.graph.repository_protocol"] = proto_mod

    graph_pkg = sys.modules["flowsint_core.core.graph"]
    graph_pkg.create_graph_service = lambda **kw: None  # type: ignore[attr-defined]

    models = types.ModuleType("flowsint_core.core.models")
    for model_name in (
        "CandidateExclusion", "CollectionMember", "Observation",
        "PrimarySubject", "Profile",
    ):
        setattr(models, model_name, type(model_name, (), {}))
    sys.modules["flowsint_core.core.models"] = models

    repos = types.ModuleType("flowsint_core.core.repositories")
    for repo_name in ("SketchRepository", "PrimarySubjectRepository"):
        setattr(repos, repo_name, type(repo_name, (), {}))
    sys.modules["flowsint_core.core.repositories"] = repos

    base = types.ModuleType("flowsint_core.core.services.base")

    class BaseService:
        """Minimal base: stores db, permission check is a no-op."""

        def __init__(self, db: Any = None, **kwargs: Any) -> None:
            self._db = db
            self.db = db

        def _check_permission(self, *args: Any, **kwargs: Any) -> None:
            return None

    base.BaseService = BaseService  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.base"] = base

    exceptions = types.ModuleType("flowsint_core.core.services.exceptions")
    exceptions.NotFoundError = type("NotFoundError", (Exception,), {})  # type: ignore[attr-defined]
    exceptions.ValidationError = type("ValidationError", (Exception,), {})  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.exceptions"] = exceptions

    activity = types.ModuleType("flowsint_core.core.services.activity_service")
    activity.record_activity = lambda *a, **kw: None  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.activity_service"] = activity

    audit = types.ModuleType("flowsint_core.core.services.audit_service")
    audit.AuditService = type("AuditService", (), {})  # type: ignore[attr-defined]
    audit.create_audit_service = lambda db: None  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.services.audit_service"] = audit

    return {
        "graph_service": _load_module(
            "flowsint_core.core.graph.service", CORE / "graph" / "service.py"
        ),
        "merge_execution": _load_module(
            "flowsint_core.core.services.merge_execution_service",
            CORE / "services" / "merge_execution_service.py",
        ),
        "exclusion": _load_module(
            "flowsint_core.core.services.exclusion_service",
            CORE / "services" / "exclusion_service.py",
        ),
        "chat_tools": _load_module(
            "flowsint_core.core.services.chat_tools",
            CORE / "services" / "chat_tools.py",
        ),
    }


CORE_MODULES = _install_core_stubs()


class SeedProtectionTests(unittest.TestCase):
    """GraphService._protect_seed_identity with a fake repository."""

    def _service(self, existing):
        graph_service_mod = CORE_MODULES["graph_service"]
        repo = mock.Mock()
        repo.get_node_by_type_label.return_value = existing
        service = graph_service_mod.GraphService.__new__(
            graph_service_mod.GraphService
        )
        service._sketch_id = "sketch-1"
        service._repository = repo
        service.record_observations = False
        return service

    def _existing_seed(self):
        return {
            "uuid": "seed-uuid",
            "nodeProperties.full_name": "Farrah L Johnson",
            "nodeProperties.first_name": "Farrah",
            "nodeProperties.middle_name": "L",
            "nodeProperties.last_name": "Johnson",
            "nodeProperties.place_of_residence": "Terre Haute, IN 47807",
            "nodeProperties.current_address.street": "1007 Gilbert Ave",
            "nodeProperties.current_address.city": "Terre Haute",
            "nodeProperties.current_address.state": "IN",
            "nodeProperties.sources": ["investigator_seed"],
            "nodeProperties.source": "investigator_seed",
        }

    def test_enricher_write_cannot_overwrite_seed_identity(self) -> None:
        service = self._service(self._existing_seed())
        incoming = {
            "nodeType": "individual",
            "nodeLabel": "Farrah L Johnson",
            "nodeProperties.full_name": "Farrah E Johnson",
            "nodeProperties.middle_name": "E",
            "nodeProperties.birth_date": "1977-01",
            "nodeProperties.current_address.street": "609 N Midvale Blvd #1",
            "nodeProperties.current_address.city": "Madison",
            "nodeProperties.current_address.state": "WI",
            "nodeProperties.source": "truepeoplesearch",
            "nodeProperties.sources": ["truepeoplesearch"],
        }
        service._protect_seed_identity(incoming)
        self.assertEqual(
            incoming["nodeProperties.full_name"], "Farrah L Johnson"
        )
        self.assertEqual(incoming["nodeProperties.middle_name"], "L")
        self.assertEqual(
            incoming["nodeProperties.current_address.city"], "Terre Haute"
        )
        # birth_date: seed had none, so the enricher value fills in.
        self.assertEqual(incoming["nodeProperties.birth_date"], "1977-01")
        # Provenance union keeps the seed marker.
        self.assertIn(
            "investigator_seed", incoming["nodeProperties.sources"]
        )
        self.assertIn(
            "truepeoplesearch", incoming["nodeProperties.sources"]
        )
        conflicts = json.loads(incoming["nodeProperties.seed_conflicts"])
        fields = {c["field"] for c in conflicts}
        self.assertIn("full_name", fields)
        self.assertIn("middle_name", fields)
        self.assertIn("current_address", fields)
        name_conflict = next(c for c in conflicts if c["field"] == "full_name")
        self.assertEqual(name_conflict["incoming_value"], "Farrah E Johnson")
        self.assertEqual(name_conflict["source"], "truepeoplesearch")

    def test_investigator_write_is_not_protected_against_itself(self) -> None:
        service = self._service(self._existing_seed())
        incoming = {
            "nodeType": "individual",
            "nodeLabel": "Farrah L Johnson",
            "nodeProperties.full_name": "Farrah Lynn Johnson",
            "nodeProperties.source": "investigator_seed",
        }
        service._protect_seed_identity(incoming)
        self.assertEqual(
            incoming["nodeProperties.full_name"], "Farrah Lynn Johnson"
        )
        self.assertNotIn("nodeProperties.seed_conflicts", incoming)

    def test_unseeded_node_untouched(self) -> None:
        existing = {
            "uuid": "u1",
            "nodeProperties.full_name": "Farrah E Johnson",
            "nodeProperties.sources": ["truepeoplesearch"],
        }
        service = self._service(existing)
        incoming = {
            "nodeType": "individual",
            "nodeLabel": "Farrah E Johnson",
            "nodeProperties.full_name": "Farrah E Lott Johnson",
            "nodeProperties.source": "thatsthem",
        }
        service._protect_seed_identity(incoming)
        self.assertEqual(
            incoming["nodeProperties.full_name"], "Farrah E Lott Johnson"
        )

    def test_entity_attrs_restored(self) -> None:
        service = self._service(self._existing_seed())
        entity = mock.Mock()
        entity.full_name = "Farrah E Johnson"
        entity.middle_name = "E"
        entity.sources = ["truepeoplesearch"]
        incoming = {
            "nodeType": "individual",
            "nodeLabel": "Farrah L Johnson",
            "nodeProperties.full_name": "Farrah E Johnson",
            "nodeProperties.middle_name": "E",
            "nodeProperties.source": "truepeoplesearch",
        }
        service._protect_seed_identity(incoming, entity=entity)
        self.assertEqual(entity.full_name, "Farrah L Johnson")
        self.assertEqual(entity.middle_name, "L")


class MergePreferSeedTests(unittest.TestCase):
    def test_core_merge_prefers_seeded_identity(self) -> None:
        merge_mod = CORE_MODULES["merge_execution"]
        canonical = {
            "full_name": "Farrah E Johnson",
            "middle_name": "E",
            "birth_date": "1977-01",
            "sources": ["truepeoplesearch"],
            "collected_at": "2026-12-02T00:00:00+00:00",
        }
        duplicate = {
            "full_name": "Farrah L Johnson",
            "middle_name": "L",
            "sources": ["investigator_seed"],
            "collected_at": "2026-12-01T00:00:00+00:00",
        }
        merged, _changed = merge_mod.merge_node_properties(
            canonical, duplicate
        )
        self.assertEqual(merged["full_name"], "Farrah L Johnson")
        self.assertEqual(merged["middle_name"], "L")
        # Non-identity value present only on canonical survives.
        self.assertEqual(merged["birth_date"], "1977-01")

    def test_host_merge_prefers_seeded_identity(self) -> None:
        import entity_resolution as er

        canonical = {
            "full_name": "Farrah E Johnson",
            "middle_name": "E",
            "sources": ["truepeoplesearch"],
            "collected_at": "2026-12-02T00:00:00+00:00",
        }
        duplicate = {
            "full_name": "Farrah L Johnson",
            "middle_name": "L",
            "sources": ["investigator_seed"],
            "collected_at": "2026-12-01T00:00:00+00:00",
        }
        merged, _changed = er.merge_properties(canonical, duplicate)
        self.assertEqual(merged["full_name"], "Farrah L Johnson")
        self.assertEqual(merged["middle_name"], "L")


class ComputeFanoutTests(unittest.TestCase):
    def test_farrah_fanout_keeps_seed_and_corroborated(self) -> None:
        mod = CORE_MODULES["exclusion"]
        nodes = [
            {"uuid": "seed", "sources": ["investigator_seed", "truepeoplesearch"]},
            {"uuid": "wrong", "sources": ["thatsthem", "truepeoplesearch"]},
            {"uuid": "phone608", "sources": ["truepeoplesearch"]},
            {"uuid": "madison", "sources": ["truepeoplesearch"]},
            {"uuid": "relative", "sources": ["truepeoplesearch"]},
            # Corroborated by another source: stays.
            {"uuid": "shared", "sources": ["truepeoplesearch", "mycase"]},
            # No provenance: stays.
            {"uuid": "unknown", "sources": []},
        ]
        edges = [
            {"uuid": "e1", "source_uuid": "seed", "target_uuid": "phone608",
             "source": "truepeoplesearch"},
            {"uuid": "e2", "source_uuid": "wrong", "target_uuid": "madison",
             "source": "truepeoplesearch"},
            {"uuid": "e3", "source_uuid": "wrong", "target_uuid": "relative",
             "source": "truepeoplesearch"},
            {"uuid": "e4", "source_uuid": "seed", "target_uuid": "shared",
             "source": "mycase"},
            {"uuid": "e5", "source_uuid": "wrong", "target_uuid": "shared",
             "source": "truepeoplesearch"},
        ]
        result = mod.compute_fanout(
            nodes, edges, "wrong", ["truepeoplesearch", "thatsthem"],
            retained_uuids=["seed"],
        )
        self.assertEqual(
            set(result["fanout_uuids"]),
            {"wrong", "phone608", "madison", "relative"},
        )
        self.assertIn("seed", result["retained_uuids"])
        self.assertIn("shared", result["retained_uuids"])
        self.assertIn("unknown", result["retained_uuids"])

    def test_wrong_edge_reachability_does_not_retain(self) -> None:
        mod = CORE_MODULES["exclusion"]
        nodes = [
            {"uuid": "seed", "sources": ["investigator_seed"]},
            {"uuid": "wrong", "sources": ["truepeoplesearch"]},
            {"uuid": "onlywrong", "sources": ["truepeoplesearch"]},
        ]
        edges = [
            # Seed connects to onlywrong ONLY through a wrong-source
            # edge: not retained-reachable.
            {"uuid": "e1", "source_uuid": "seed", "target_uuid": "onlywrong",
             "source": "truepeoplesearch"},
        ]
        result = mod.compute_fanout(
            nodes, edges, "wrong", ["truepeoplesearch"],
            retained_uuids=["seed"],
        )
        self.assertIn("onlywrong", result["fanout_uuids"])

    def test_fingerprint_from_props(self) -> None:
        mod = CORE_MODULES["exclusion"]
        fp = mod.fingerprint_from_props({
            "full_name": "Farrah E Johnson",
            "middle_name": "E",
            "birth_date": "1977-01",
            "current_address": "609 N Midvale Blvd #1, Madison, WI 53705",
        })
        self.assertEqual(fp["first"], "farrah")
        self.assertEqual(fp["last"], "johnson")
        self.assertEqual(fp["middles"], ["e"])
        self.assertEqual(fp["birth_year"], 1977)
        self.assertEqual(fp["birth_month"], 1)
        self.assertEqual(fp["city"], "madison")
        self.assertEqual(fp["state"], "wi")


class SeedAnchorPersistenceTests(unittest.TestCase):
    def test_anchor_props_round_trip(self) -> None:
        chat_tools = CORE_MODULES["chat_tools"]
        anchors = chat_tools._build_seed_anchors(
            middle_names=["L"],
            known_addresses=[{
                "street": "1007 Gilbert Ave", "city": "Terre Haute",
                "state": "IN", "zip": "47807",
            }],
            prior_cities=[{"city": "Destin", "state": "FL"}],
            employment=[{
                "employer": "Fantastic Sams Cut and Color",
                "period": "2006-01 to 2011-06",
            }],
            descriptors={"sex": "female", "height": "5'4\""},
            birth_date=None,
            age=50,
        )
        props = chat_tools._anchor_props(anchors)
        stored = json.loads(props["seed_anchors"])
        self.assertEqual(stored["middle_names"], ["L"])
        self.assertEqual(stored["addresses"][0]["street"], "1007 Gilbert Ave")
        self.assertEqual(props["middle_name"], "L")
        self.assertEqual(
            props["current_address"],
            "1007 Gilbert Ave, Terre Haute, IN 47807",
        )
        self.assertEqual(props["sex"], "female")
        # The gate reads these anchors back.
        import person_verification as pv

        facts = pv.SubjectFacts.from_dict(
            pv.seed_anchors({"nodeProperties": {
                "full_name": "Farrah L Johnson", **props,
            }})
        )
        self.assertEqual(facts.middle_names, ["L"])
        self.assertTrue(facts.has_strong_anchors())
        self.assertEqual(facts.seed_states(), {"in", "fl"})


class MergeCheckSurfacingTests(unittest.TestCase):
    def test_host_403_maps_to_error_code(self) -> None:
        import entity_resolution as er

        def _raise_403(*_args, **_kwargs):
            import urllib.error

            raise urllib.error.HTTPError(
                "http://x", 403, "Forbidden", None, None
            )

        with mock.patch("urllib.request.urlopen", side_effect=_raise_403):
            result = er.resolve_sketch(
                "sketch", None, "http://api", "token"
            )
        self.assertEqual(result["status"], "error")
        self.assertEqual(
            result["error_code"], "investigation_access_denied"
        )
        self.assertIn("403", result["error"])


if __name__ == "__main__":
    unittest.main()
