"""Host API integration tests over real HTTP on an ephemeral port.

Covers: health, fail-closed auth (503 unconfigured / 401 wrong
token), unknown route 404, malformed JSON 400, source allowlist,
rate limiting (429), request validation on /trigger-tps, and the
/execute-merge-candidate flow with entity resolution stubbed.

Run: python3 tests/test_host_api.py
"""
from __future__ import annotations

import http.client
import importlib.util
import json
import os
import sys
import threading
import types
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Tuple

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "test-token-123"


def _load_host_api():
    # Stub the scraper module the host API imports at top level.
    tps = types.ModuleType("tps")
    tps.TruePeopleSearch = object  # type: ignore[attr-defined]
    sys.modules.setdefault("tps", tps)
    # Wave 2 _run_* functions import scraper modules lazily; make
    # them importable the way tps_project is on Kali.
    sys.path.insert(0, str(ROOT / "scrapers"))
    os.environ["TPS_HOST_API_TOKEN"] = TOKEN
    spec = importlib.util.spec_from_file_location(
        "tps_host_api_under_test", ROOT / "host-api" / "tps_host_api.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


HOST = _load_host_api()


class HostApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), HOST._Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()

    def _request(
        self,
        method: str,
        path: str,
        body: Any = None,
        token: str | None = TOKEN,
        raw: bytes | None = None,
    ) -> Tuple[int, Dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        payload = raw if raw is not None else (
            json.dumps(body).encode() if body is not None else None
        )
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        try:
            parsed = json.loads(data.decode() or "{}")
        except json.JSONDecodeError:
            parsed = {"raw": data.decode(errors="replace")}
        return resp.status, parsed

    def test_health_open(self) -> None:
        status, body = self._request("GET", "/health", token=None)
        self.assertEqual(status, 200)
        self.assertEqual(body.get("status"), "ok")

    def test_unknown_get_404(self) -> None:
        status, _ = self._request("GET", "/nope", token=None)
        self.assertEqual(status, 404)

    def test_post_requires_token(self) -> None:
        status, _ = self._request("POST", "/trigger-tps", {}, token=None)
        self.assertEqual(status, 401)
        status, _ = self._request("POST", "/trigger-tps", {}, token="wrong")
        self.assertEqual(status, 401)

    def test_post_fail_closed_when_unconfigured(self) -> None:
        original = HOST.HOST_API_TOKEN
        HOST.HOST_API_TOKEN = ""
        try:
            status, body = self._request("POST", "/trigger-tps", {})
            self.assertEqual(status, 503)
            self.assertIn("not configured", body.get("error", ""))
        finally:
            HOST.HOST_API_TOKEN = original

    def test_unknown_post_404(self) -> None:
        status, _ = self._request("POST", "/trigger-nope", {})
        self.assertEqual(status, 404)

    def test_malformed_json_400(self) -> None:
        status, _ = self._request("POST", "/trigger-tps", raw=b"{not json")
        self.assertEqual(status, 400)

    def test_non_object_json_400(self) -> None:
        status, _ = self._request("POST", "/trigger-tps", raw=b"[1,2]")
        self.assertEqual(status, 400)

    def test_tps_validation_error_without_browser(self) -> None:
        status, body = self._request("POST", "/trigger-tps", {})
        self.assertEqual(status, 200)
        self.assertFalse(body.get("match_found"))
        self.assertIn("required", body.get("error", ""))

    def test_wave2_validation_errors_without_browser(self) -> None:
        cases = [
            ("/trigger-anywho", {}),
            ("/trigger-idcrawl", {}),
            ("/trigger-nuwber", {}),
            ("/trigger-deepfind", {}),
            ("/trigger-social-profile", {}),
            ("/trigger-bluesky", {}),
            ("/trigger-legacy", {}),
            ("/trigger-github-emails", {}),
            ("/trigger-email-permutations", {}),
            ("/trigger-xposedornot", {}),
            ("/trigger-hibp", {}),
            ("/trigger-socialscan", {}),
            ("/trigger-dorks", {}),
            ("/trigger-reverse-image", {}),
            ("/trigger-exif", {}),
        ]
        for path, payload in cases:
            with self.subTest(path=path):
                status, body = self._request("POST", path, payload)
                self.assertEqual(status, 200)
                error = body.get("error") or (body.get("errors") or {}).get("input", "")
                self.assertIn("required", str(error))

    def test_records_directory_defaults(self) -> None:
        status, body = self._request("POST", "/trigger-records-directory", {})
        self.assertEqual(status, 200)
        self.assertEqual(body.get("jurisdiction"), "IN")
        self.assertIn("Indiana MyCase", body.get("markdown", ""))

    def test_social_profile_unknown_platform(self) -> None:
        status, body = self._request(
            "POST", "/trigger-social-profile",
            {"platform": "myspace", "handle": "janeq"},
        )
        self.assertEqual(status, 200)
        self.assertFalse(body.get("found"))
        self.assertIn("unknown platform", body.get("error", ""))

    def test_execute_merge_candidate_missing_fields(self) -> None:
        status, body = self._request(
            "POST", "/execute-merge-candidate", {"sketch_id": "s1"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(body.get("status"), "failed")

    def test_execute_merge_candidate_happy_path(self) -> None:
        calls = []

        def fake_execute(sketch_id, a, b, base, token):
            calls.append((sketch_id, a, b, base, token))
            return {
                "status": "success", "merge_operation_id": "merge-test",
                "canonical_uuid": a, "duplicate_uuid": b,
                "warnings": [], "reconciliation": {"verified": True},
            }

        fake_er = types.ModuleType("entity_resolution")
        fake_er.execute_merge_candidate = fake_execute  # type: ignore[attr-defined]
        sys.modules["entity_resolution"] = fake_er
        original_token_fn = HOST._flowsint_token
        HOST._flowsint_token = lambda: "flowsint-token"  # type: ignore[assignment]
        try:
            status, body = self._request(
                "POST", "/execute-merge-candidate",
                {
                    "candidate_id": "c1", "sketch_id": "s1",
                    "node_a_uuid": "uuid-a", "node_b_uuid": "uuid-b",
                },
            )
        finally:
            HOST._flowsint_token = original_token_fn  # type: ignore[assignment]
            del sys.modules["entity_resolution"]
        self.assertEqual(status, 200)
        self.assertEqual(body.get("status"), "success")
        self.assertEqual(calls[0][:3], ("s1", "uuid-a", "uuid-b"))
        self.assertEqual(calls[0][4], "flowsint-token")

    def test_source_allowlist(self) -> None:
        self.assertTrue(HOST._source_allowed("127.0.0.1"))
        self.assertTrue(HOST._source_allowed("172.18.0.5"))
        self.assertTrue(HOST._source_allowed("100.76.40.93"))
        self.assertFalse(HOST._source_allowed("8.8.8.8"))
        self.assertFalse(HOST._source_allowed("192.168.1.50"))
        self.assertFalse(HOST._source_allowed("not-an-ip"))

    def test_rate_limit_returns_429(self) -> None:
        original_burst = HOST._RATE_BURST
        original_rate = HOST._RATE_PER_MINUTE
        HOST._RATE_BURST = 2
        HOST._RATE_PER_MINUTE = 1
        HOST._RATE_BUCKETS.clear()
        try:
            statuses = [
                self._request("POST", "/trigger-tps", {})[0] for _ in range(5)
            ]
        finally:
            HOST._RATE_BURST = original_burst
            HOST._RATE_PER_MINUTE = original_rate
            HOST._RATE_BUCKETS.clear()
        self.assertIn(429, statuses)
        self.assertEqual(statuses[0], 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
