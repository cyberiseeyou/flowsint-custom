"""Regression tests for the 2026-12-19 merge-generation outage.

Root cause: every /trigger-merge caller passes the Neo4j
elementId (``4:<uuid>:1230``) as ``node_id``, but the hardened
host validator rejected colons, so duplicate checks failed for
every anchor and no merge candidate was ever created; the host
rate limiter then 429'd the tail of a 62-anchor resolve-all, and
validation errors rode in HTTP 200 bodies that masqueraded as
success. These tests pin the repaired contract end to end:
elementId/UUID anchor acceptance (scoped to node_id), merge
validation failures as HTTP 400, 429 retry/pacing, resolver
candidate production for a same-person pair, and resolve-all
candidate counting with per-node errors surfaced.

Run: python -m pytest tests/test_merge_fix_20261219.py -q
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import types
import unittest
import urllib.error
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HOST_API = ROOT / "host-api"
CORE = ROOT / "flowsint-core" / "src" / "flowsint_core" / "core"
sys.path.insert(0, str(HOST_API))
sys.path.insert(0, str(ROOT / "scrapers"))

import locks as host_locks  # noqa: E402
import security  # noqa: E402
import tps_host_api as host_api  # noqa: E402

ELEMENT_ID = "4:758db782-1234-5678-9abc-def012345678:1230"
NODE_UUID = "e891aede-1234-5678-9abc-def012345678"
SKETCH_UUID = "3ae7f8e5-ca88-4679-8b1b-245d269cca0c"


def _load_module(name: str, path: Path) -> types.ModuleType:
    """Load one module from a file path under a dotted name."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class NodeIdValidationTests(unittest.TestCase):
    """ElementId accepted for node_id only; other ids stay strict."""

    def test_element_id_and_uuid_accepted_for_node_id(self) -> None:
        self.assertEqual(security.validate_node_id(ELEMENT_ID), ELEMENT_ID)
        self.assertEqual(security.validate_node_id(NODE_UUID), NODE_UUID)

    def test_element_id_still_rejected_for_other_id_fields(self) -> None:
        with self.assertRaises(security.ValidationError):
            security.validate_id(ELEMENT_ID, "sketch_id")
        with self.assertRaises(security.ValidationError):
            security.validate_id(ELEMENT_ID, "node_a_uuid")

    def test_malformed_node_ids_rejected(self) -> None:
        for bad in (
            "4:not-a-uuid:1230",
            "4:758db782-1234-5678-9abc-def012345678",
            "4:758db782-1234-5678-9abc-def012345678:abc",
            "a:b:c",
            "../x",
            "-x",
            "a/b",
            "a b",
            "x;id",
            "",
        ):
            with self.assertRaises(security.ValidationError, msg=bad):
                security.validate_node_id(bad)


class MergeDispatchTests(unittest.TestCase):
    """Dispatch: elementId reaches the resolver; errors are 400."""

    def _token(self) -> str:
        import base64
        import hashlib
        import hmac
        import time

        def b64(data: bytes) -> str:
            return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

        header = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
        payload = b64(json.dumps(
            {"sub": "mat@example.com", "exp": int(time.time()) + 600}
        ).encode())
        sig = b64(hmac.new(
            b"test-secret", f"{header}.{payload}".encode(), hashlib.sha256
        ).digest())
        return f"{header}.{payload}.{sig}"

    def test_trigger_merge_accepts_element_id_anchor(self) -> None:
        fake_module = types.SimpleNamespace(
            resolve_sketch=mock.Mock(return_value={"status": "success"})
        )
        with mock.patch.object(
            host_api, "_import_scraper", return_value=fake_module
        ), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTH_SECRET", None)
            os.environ.pop("FLOWSINT_AUTH_SECRET", None)
            status, payload = host_api.dispatch(
                "/trigger-merge",
                {"sketch_id": SKETCH_UUID, "node_id": ELEMENT_ID,
                 "propose_only": True},
                self._token(),
            )
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"status": "success"})
        args = fake_module.resolve_sketch.call_args[0]
        self.assertEqual(args[0], SKETCH_UUID)
        self.assertEqual(args[1], ELEMENT_ID)

    def test_trigger_merge_validation_failure_is_400(self) -> None:
        status, payload = host_api.dispatch(
            "/trigger-merge",
            {"sketch_id": SKETCH_UUID, "node_id": "a:b:c"},
            self._token(),
        )
        self.assertEqual(status, 400)
        self.assertEqual(payload["status"], "error")
        self.assertEqual(payload["error_code"], "validation_failed")
        self.assertIn("node_id", payload["error"])

    def test_execute_merge_validation_failure_is_400(self) -> None:
        status, payload = host_api.dispatch(
            "/execute-merge-candidate",
            {"sketch_id": SKETCH_UUID, "node_a_uuid": ELEMENT_ID,
             "node_b_uuid": NODE_UUID},
            self._token(),
        )
        self.assertEqual(status, 400)
        self.assertEqual(payload["status"], "failed")
        self.assertTrue(payload["warnings"])

    def test_scraper_validation_keeps_200_contract_shape(self) -> None:
        status, payload = host_api.dispatch(
            "/trigger-sherlock", {"username": "--output=/tmp/x"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["error_code"], "validation_failed")


class RateLimiterTests(unittest.TestCase):
    """Retry-After math for the token bucket."""

    def test_retry_after_zero_when_tokens_available(self) -> None:
        limiter = host_locks.RateLimiter(per_minute=120, burst=30)
        self.assertEqual(limiter.retry_after_seconds("100.87.217.110"), 0.0)

    def test_retry_after_positive_when_drained(self) -> None:
        limiter = host_locks.RateLimiter(per_minute=120, burst=2)
        self.assertFalse(limiter.limited("100.87.217.110"))
        self.assertFalse(limiter.limited("100.87.217.110"))
        self.assertTrue(limiter.limited("100.87.217.110"))
        wait = limiter.retry_after_seconds("100.87.217.110")
        self.assertGreater(wait, 0.0)
        self.assertLessEqual(wait, 0.5)  # 2 tokens/second refill


class HostApiClientRetryTests(unittest.TestCase):
    """429s are waited out; other HTTP errors keep their detail."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.client = _load_module(
            "host_api_client_under_test", CORE / "host_api_client.py"
        )

    def _http_error(self, code: int, body: Dict[str, Any],
                    headers: Optional[Dict[str, str]] = None
                    ) -> urllib.error.HTTPError:
        return urllib.error.HTTPError(
            "http://host/trigger-merge", code, "error",
            headers or {}, io.BytesIO(json.dumps(body).encode()),
        )

    def test_429_retry_then_success(self) -> None:
        calls: List[int] = []
        sleeps: List[float] = []

        def fake_urlopen(request: Any, timeout: float = 0) -> Any:
            calls.append(1)
            if len(calls) <= 2:
                raise self._http_error(
                    429, {"error": "rate limit exceeded",
                          "retry_after_seconds": 0.25},
                    {"Retry-After": "1"},
                )
            return io.BytesIO(json.dumps({"status": "success"}).encode())

        with mock.patch(
            "urllib.request.urlopen", side_effect=fake_urlopen
        ):
            result = self.client.post_json_with_429_retry(
                "http://host/trigger-merge", {"sketch_id": "x"}, {},
                timeout=5, sleep=sleeps.append,
            )
        self.assertEqual(result, {"status": "success"})
        self.assertEqual(len(calls), 3)
        self.assertEqual(len(sleeps), 2)
        self.assertTrue(all(0 < wait <= 30 for wait in sleeps))

    def test_429_exhaustion_raises(self) -> None:
        def fake_urlopen(request: Any, timeout: float = 0) -> Any:
            raise self._http_error(429, {"error": "rate limit exceeded"})

        with mock.patch(
            "urllib.request.urlopen", side_effect=fake_urlopen
        ):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self.client.post_json_with_429_retry(
                    "http://host/trigger-merge", {}, {}, timeout=5,
                    sleep=lambda _s: None, max_attempts=3,
                )
        self.assertEqual(ctx.exception.code, 429)

    def test_non_429_not_retried_and_detail_extracted(self) -> None:
        calls: List[int] = []

        def fake_urlopen(request: Any, timeout: float = 0) -> Any:
            calls.append(1)
            raise self._http_error(
                400, {"error": "node_id is not a valid identifier"}
            )

        with mock.patch(
            "urllib.request.urlopen", side_effect=fake_urlopen
        ):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self.client.post_json_with_429_retry(
                    "http://host/trigger-merge", {}, {}, timeout=5,
                    sleep=lambda _s: None,
                )
        self.assertEqual(len(calls), 1)
        self.assertIn(
            "node_id is not a valid identifier",
            self.client.http_error_detail(
                self._http_error(
                    400, {"error": "node_id is not a valid identifier"}
                )
            ),
        )
        self.assertEqual(ctx.exception.code, 400)


class EntityResolutionAnchorTests(unittest.TestCase):
    """Same-person pair anchored by elementId/UUID -> candidate."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.er = _load_module(
            "entity_resolution_under_test",
            ROOT / "scrapers" / "entity_resolution.py",
        )

    def _graph(self) -> Dict[str, Any]:
        def person(element_id: str, node_uuid: str, name: str) -> Dict[str, Any]:
            return {
                "id": element_id,
                "uuid": node_uuid,
                "nodeLabel": name,
                "nodeType": "Individual",
                "nodeProperties": {
                    "full_name": name,
                    "birth_date": "1963",
                    "phones": ["8122236426"],
                    "emails": ["scottlstevens@yahoo.com"],
                    "investigation_role": "primary_subject",
                    "enrichment_allowed": True,
                    "collected_at": "2026-12-19T12:00:00Z",
                },
            }

        return {
            "nds": [
                person(ELEMENT_ID, NODE_UUID, "Scott Stevens"),
                person(
                    "4:758db782-1234-5678-9abc-def012345678:1231",
                    "436229a6-1234-5678-9abc-def012345678",
                    "Scott L Stevens",
                ),
            ],
            "rls": [],
        }

    def _resolve(self, anchor_id: str) -> Dict[str, Any]:
        posts: List[str] = []

        def fake_urlopen(request: Any, timeout: float = 0) -> Any:
            url = request.full_url
            method = request.get_method()
            if method == "GET" and url.endswith("/graph"):
                return io.BytesIO(json.dumps(self._graph()).encode())
            posts.append(f"{method} {url}")
            if url.endswith("/merge-candidates"):
                return io.BytesIO(json.dumps({"id": "cand-1"}).encode())
            return io.BytesIO(json.dumps({"ok": True}).encode())

        with mock.patch(
            "urllib.request.urlopen", side_effect=fake_urlopen
        ):
            result = self.er.resolve_sketch(
                SKETCH_UUID, anchor_id, "http://api/api", "token",
                use_llm=False, propose_only=True,
            )
        result["_posts"] = posts
        return result

    def test_element_id_anchor_produces_candidate(self) -> None:
        result = self._resolve(ELEMENT_ID)
        self.assertNotEqual(result["status"], "error", result)
        self.assertEqual(len(result["flagged"]), 1, result)
        self.assertEqual(result["flagged"][0]["candidate_id"], "cand-1")
        self.assertTrue(
            any(p.endswith("/merge-candidates") for p in result["_posts"])
        )

    def test_uuid_anchor_produces_candidate(self) -> None:
        result = self._resolve(NODE_UUID)
        self.assertNotEqual(result["status"], "error", result)
        self.assertEqual(len(result["flagged"]), 1, result)


def _load_canonical_commands_service() -> types.ModuleType:
    """Load canonical sketch_commands_service with stub seams."""
    touched = (
        "flowsint_core", "flowsint_core.core",
        "flowsint_core.core.enums", "flowsint_core.core.graph",
        "flowsint_core.core.graph.types",
        "flowsint_core.core.host_merge_auth",
        "flowsint_core.core.host_api_client",
        "flowsint_core.core.repositories",
        "flowsint_core.core.services",
        "flowsint_core.core.services.exceptions",
        "flowsint_core.core.services.collection_base",
        "flowsint_core.core.services.sketch_commands_service",
    )
    prior = {name: sys.modules.get(name) for name in touched}
    try:
        for pkg_name in (
            "flowsint_core", "flowsint_core.core",
            "flowsint_core.core.graph", "flowsint_core.core.services",
        ):
            pkg = types.ModuleType(pkg_name)
            pkg.__path__ = []  # type: ignore[attr-defined]
            sys.modules[pkg_name] = pkg
        _load_module("flowsint_core.core.enums", CORE / "enums.py")
        _load_module(
            "flowsint_core.core.graph.types", CORE / "graph" / "types.py"
        )
        _load_module(
            "flowsint_core.core.host_merge_auth",
            CORE / "host_merge_auth.py",
        )
        _load_module(
            "flowsint_core.core.host_api_client",
            CORE / "host_api_client.py",
        )
        repos = types.ModuleType("flowsint_core.core.repositories")
        for repo_name in (
            "EnrichmentJobRepository", "InvestigationRepository",
            "MergeCandidateRepository", "SketchRepository",
        ):
            setattr(repos, repo_name, type(repo_name, (), {}))
        sys.modules["flowsint_core.core.repositories"] = repos
        exceptions = types.ModuleType(
            "flowsint_core.core.services.exceptions"
        )
        for exc_name in (
            "NotFoundError", "ValidationError", "PermissionDeniedError",
            "DatabaseError", "ConflictError",
        ):
            setattr(exceptions, exc_name, type(exc_name, (Exception,), {}))
        sys.modules["flowsint_core.core.services.exceptions"] = exceptions
        base = types.ModuleType(
            "flowsint_core.core.services.collection_base"
        )

        class SketchScopedService:
            """Minimal base: permission passes, graph is injected."""

            def __init__(self, *args: Any, **kwargs: Any) -> None:
                self._db = args[0] if args else None
                self._graph_service_factory = kwargs.get(
                    "graph_service_factory"
                )
                self._test_graph: Any = None

            def _get_sketch_with_permission(
                self, sketch_id: Any, user_id: Any, perms: Any
            ) -> Any:
                return SimpleNamespace(
                    id=sketch_id, investigation_id=uuid.uuid4()
                )

            def _get_graph(self, sketch_id: Any) -> Any:
                return self._test_graph

        base.SketchScopedService = SketchScopedService  # type: ignore[attr-defined]
        sys.modules[
            "flowsint_core.core.services.collection_base"
        ] = base
        return _load_module(
            "flowsint_core.core.services.sketch_commands_service",
            CORE / "services" / "sketch_commands_service.py",
        )
    finally:
        for name, module in prior.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


class ResolveAllCanonicalTests(unittest.TestCase):
    """Resolve-all over elementId anchors creates candidates."""

    def test_resolve_all_produces_candidates_and_surfaces_errors(
        self,
    ) -> None:
        scs = _load_canonical_commands_service()
        graph_types = _load_module(
            "graph_types_under_test", CORE / "graph" / "types.py"
        )

        def node(element_id: str, label: str, node_uuid: str,
                 role: str) -> Any:
            return graph_types.GraphNode(
                id=element_id, uuid=node_uuid, nodeLabel=label,
                nodeType="individual",
                nodeMetadata=graph_types.NodeMetadata(),
                nodeProperties={
                    "full_name": label,
                    "investigation_role": role,
                    "enrichment_allowed": True,
                },
            )

        graph = graph_types.GraphData(
            nodes=[
                node(ELEMENT_ID, "Scott Stevens", NODE_UUID,
                     "primary_subject"),
                node("4:758db782-1234-5678-9abc-def012345678:1231",
                     "Scott L Stevens",
                     "436229a6-1234-5678-9abc-def012345678",
                     "primary_subject"),
                node("4:758db782-1234-5678-9abc-def012345678:1232",
                     "Jane Doe",
                     "11111111-2222-3333-4444-555555555555",
                     "family_member"),
            ],
            edges=[],
        )
        calls: List[str] = []

        def flagging_host(sketch_id: str, node_id: str) -> Dict[str, Any]:
            calls.append(node_id)
            # The host now accepts elementIds; assert the caller
            # really sends that form (the outage regression).
            security.validate_node_id(node_id)
            if node_id.endswith(":1232"):
                return {"status": "error",
                        "error": "merge service HTTP 400: boom"}
            return {
                "status": "review_required", "merges": [],
                "flagged": [{
                    "a_id": ELEMENT_ID,
                    "b_id": "4:758db782-1234-5678-9abc-def012345678:1231",
                    "a_uuid": NODE_UUID,
                    "b_uuid": "436229a6-1234-5678-9abc-def012345678",
                    "a_label": "Scott Stevens",
                    "b_label": "Scott L Stevens",
                    "reasons": ["same phone"],
                    "confidence": 0.95,
                    "candidate_id": "cand-1",
                }],
                "distinct": [], "reviewed": 2,
            }

        class FakeCandidateRepo:
            """No open candidates."""

            def get_by_sketch(self, sketch_id: Any,
                              status: Any = None) -> List[Any]:
                return []

        activity: List[Dict[str, Any]] = []
        service = scs.SketchCommandsService(
            db=None,
            sketch_repo=SimpleNamespace(),
            investigation_repo=SimpleNamespace(),
            merge_candidate_repo=FakeCandidateRepo(),
            host_merge_caller=flagging_host,
            activity_recorder=lambda *a, **kw: activity.append(kw),
        )
        service._test_graph = graph
        with mock.patch.object(scs.time, "sleep", lambda _s: None):
            summary = service.resolve_all_merges(uuid.uuid4(), uuid.uuid4())
        self.assertEqual(summary["individuals_checked"], 3)
        self.assertEqual(summary["candidates_created"], 1)
        self.assertEqual(summary["candidates_existing"], 1)
        self.assertEqual(len(summary["errors"]), 1)
        self.assertEqual(summary["errors"][0]["label"], "Jane Doe")
        self.assertIn("boom", summary["errors"][0]["error"])
        self.assertEqual(len(calls), 3)


if __name__ == "__main__":
    unittest.main()
