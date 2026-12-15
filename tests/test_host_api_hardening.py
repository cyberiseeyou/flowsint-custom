"""Unit tests for the hardened in-repo host API (host-api/).

Covers allowlist validation (option/path injection), safe report
paths, per-resource locks, bearer + caller-JWT auth (including
requester_email impersonation rejection), dispatch error shapes,
CLI argument construction, and the scrapers/tps.py StealthyFetcher
fallback failure mode. No live Chrome, CLI tools, or network: CLI
subprocess and scraper delegates are mocked at the module boundary.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HOST_API = ROOT / "host-api"
sys.path.insert(0, str(HOST_API))
sys.path.insert(0, str(ROOT / "scrapers"))

import locks as host_locks  # noqa: E402
import security  # noqa: E402
import tps_host_api as host_api  # noqa: E402


def _make_jwt(claims: dict, secret: str = "test-secret",
              alg: str = "HS256") -> str:
    """Mint a JWT for tests only (the host API itself never mints)."""
    def b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    header = b64(json.dumps({"alg": alg, "typ": "JWT"}).encode())
    payload = b64(json.dumps(claims).encode())
    sig = b64(hmac.new(
        secret.encode(), f"{header}.{payload}".encode(), hashlib.sha256
    ).digest())
    return f"{header}.{payload}.{sig}"


class ValidationTests(unittest.TestCase):
    """Allowlist validators reject injection shapes, accept real data."""

    def test_username_accepts_normal(self) -> None:
        self.assertEqual(security.validate_username("john.doe_1"), "john.doe_1")

    def test_username_rejects_option_and_path_injection(self) -> None:
        for bad in ("--help", "-oProxyCommand=x", "/etc/passwd",
                    "..\\windows", "a..b", "a/b", "a b", "a;rm",
                    "$(id)", "", "a" * 65, ".hidden"):
            with self.assertRaises(security.ValidationError, msg=bad):
                security.validate_username(bad)

    def test_email_validation(self) -> None:
        self.assertEqual(
            security.validate_email("a.b+tag@example.co.uk"),
            "a.b+tag@example.co.uk",
        )
        for bad in ("-a@example.com", "a@example", "a b@example.com",
                    "../a@example.com", "a@example.com;id", ""):
            with self.assertRaises(security.ValidationError, msg=bad):
                security.validate_email(bad)

    def test_phone_validation(self) -> None:
        self.assertEqual(security.validate_phone("+1 (812) 555-0100"),
                         "+1 (812) 555-0100")
        for bad in ("-8125550100", "123", "812-CALL-NOW", "/8125550100"):
            with self.assertRaises(security.ValidationError, msg=bad):
                security.validate_phone(bad)

    def test_name_and_freetext_validation(self) -> None:
        self.assertEqual(security.validate_person_name("Mary-Jane", "first"),
                         "Mary-Jane")
        self.assertEqual(
            security.validate_freetext("1911 Spang Ave", "address"),
            "1911 Spang Ave",
        )
        for bad in ("-John", "John;id", "John$(id)"):
            with self.assertRaises(security.ValidationError, msg=bad):
                security.validate_person_name(bad, "first")
        with self.assertRaises(security.ValidationError):
            security.validate_freetext("../../etc/passwd", "address")

    def test_case_number_and_id_validation(self) -> None:
        self.assertEqual(
            security.validate_case_number("84D01-2401-CM-000001"),
            "84D01-2401-CM-000001",
        )
        self.assertEqual(
            security.validate_id("29b692a5-1234-5678-9abc-def012345678",
                                 "sketch_id"),
            "29b692a5-1234-5678-9abc-def012345678",
        )
        for bad in ("../x", "-x", "a/b", "a b"):
            with self.assertRaises(security.ValidationError, msg=bad):
                security.validate_id(bad, "sketch_id")

    def test_url_validation(self) -> None:
        self.assertEqual(
            security.validate_url("https://example.com/a?b=1"),
            "https://example.com/a?b=1",
        )
        for bad in ("file:///etc/passwd", "https://user:pw@example.com/",
                    "javascript:alert(1)", "https://exa mple.com"):
            with self.assertRaises(security.ValidationError, msg=bad):
                security.validate_url(bad)

    def test_target_mode_validation(self) -> None:
        self.assertEqual(security.validate_target("bob", "username"), "bob")
        with self.assertRaises(security.ValidationError):
            security.validate_target("bob", "phone")


class SafePathTests(unittest.TestCase):
    """Report paths cannot escape their base directory."""

    def test_safe_report_path_inside_base(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = security.safe_report_path(
                Path(tmp) / "reports", "john.doe",
                prefix="report_", suffix="_simple.json",
            )
            self.assertEqual(path.name, "report_john.doe_simple.json")
            self.assertEqual(path.parent, Path(tmp) / "reports")

    def test_safe_report_path_rejects_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ("../escape", "..", "/abs", "a/b", "a\\b", "-x"):
                with self.assertRaises(security.ValidationError, msg=bad):
                    security.safe_report_path(Path(tmp), bad)

    def test_safe_child_path_rejects_components(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                security.safe_child_path(Path(tmp), "out"),
                Path(tmp) / "out",
            )
            for bad in ("..", ".", "/etc", "a/b", ""):
                with self.assertRaises(security.ValidationError, msg=bad):
                    security.safe_child_path(Path(tmp), bad)


class LockTests(unittest.TestCase):
    """Per-resource locks: Blackbird no longer blocks Chrome work."""

    def test_endpoint_lock_mapping(self) -> None:
        self.assertEqual(host_locks.lock_for_endpoint("/trigger-tps"),
                         "chrome_cdp")
        self.assertEqual(host_locks.lock_for_endpoint("/trigger-blackbird"),
                         "blackbird")
        # Stateless CLI endpoints take no resource lock.
        for path in ("/trigger-sherlock", "/trigger-holehe",
                     "/trigger-maigret", "/trigger-tookie",
                     "/trigger-phoneinfoga", "/trigger-merge",
                     "/trigger-cnam"):
            self.assertIsNone(host_locks.lock_for_endpoint(path), path)

    def test_blackbird_lock_does_not_block_chrome(self) -> None:
        resource_locks = host_locks.ResourceLocks()
        with resource_locks.blackbird_slot(timeout=1):
            # Chrome lock is independent: acquires immediately.
            with resource_locks.chrome_slot(timeout=1):
                pass

    def test_chrome_lock_serializes_and_times_out(self) -> None:
        resource_locks = host_locks.ResourceLocks()
        with resource_locks.chrome_slot(timeout=1):
            with self.assertRaises(host_locks.LockBusyError):
                with resource_locks.chrome_slot(timeout=0.05):
                    pass

    def test_rate_limiter(self) -> None:
        limiter = host_locks.RateLimiter(per_minute=60, burst=2)
        self.assertFalse(limiter.limited("127.0.0.1"))
        self.assertFalse(limiter.limited("127.0.0.1"))
        self.assertTrue(limiter.limited("127.0.0.1"))
        self.assertFalse(limiter.limited("127.0.0.2"))


class AuthTests(unittest.TestCase):
    """Bearer auth fails closed; caller JWTs are validated, not minted."""

    def test_bearer_check(self) -> None:
        self.assertTrue(security.check_bearer("Bearer s3cret", "s3cret"))
        self.assertFalse(security.check_bearer("Bearer wrong", "s3cret"))
        self.assertFalse(security.check_bearer("s3cret", "s3cret"))
        self.assertFalse(security.check_bearer(None, "s3cret"))
        # Empty configured token never authorizes (fail closed).
        self.assertFalse(security.check_bearer("Bearer anything", ""))

    def test_source_allowlist(self) -> None:
        networks = security.parse_allow_networks(
            "127.0.0.0/8,100.64.0.0/10,bogus"
        )
        self.assertTrue(security.source_allowed("127.0.0.1", networks))
        self.assertTrue(security.source_allowed("100.76.40.93", networks))
        self.assertFalse(security.source_allowed("8.8.8.8", networks))
        self.assertFalse(security.source_allowed("not-an-ip", networks))

    def test_caller_jwt_valid(self) -> None:
        token = _make_jwt({"sub": "mat@example.com",
                           "exp": int(time.time()) + 600})
        claims = security.validate_caller_jwt(token, secret="test-secret")
        self.assertEqual(claims["sub"], "mat@example.com")

    def test_caller_jwt_rejections(self) -> None:
        now = int(time.time())
        expired = _make_jwt({"sub": "a@b.c", "exp": now - 10})
        with self.assertRaises(security.ValidationError):
            security.validate_caller_jwt(expired, secret="test-secret")
        no_exp = _make_jwt({"sub": "a@b.c"})
        with self.assertRaises(security.ValidationError):
            security.validate_caller_jwt(no_exp, secret="test-secret")
        wrong_sig = _make_jwt({"sub": "a@b.c", "exp": now + 600},
                              secret="other-secret")
        with self.assertRaises(security.ValidationError):
            security.validate_caller_jwt(wrong_sig, secret="test-secret")
        wrong_alg = _make_jwt({"sub": "a@b.c", "exp": now + 600},
                              alg="none")
        with self.assertRaises(security.ValidationError):
            security.validate_caller_jwt(wrong_alg, secret="test-secret")
        with self.assertRaises(security.ValidationError):
            security.validate_caller_jwt(None)
        with self.assertRaises(security.ValidationError):
            security.validate_caller_jwt("not-a-jwt")

    def test_caller_jwt_audience(self) -> None:
        now = int(time.time())
        token = _make_jwt({"sub": "a@b.c", "exp": now + 600,
                           "aud": "flowsint"})
        security.validate_caller_jwt(
            token, secret="test-secret", expected_audience="flowsint"
        )
        with self.assertRaises(security.ValidationError):
            security.validate_caller_jwt(
                token, secret="test-secret", expected_audience="other"
            )


class DispatchTests(unittest.TestCase):
    """Dispatch preserves shapes; merge impersonation is rejected."""

    def test_validation_error_keeps_contract_shape(self) -> None:
        status, payload = host_api.dispatch(
            "/trigger-sherlock", {"username": "--output=/tmp/x"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["found"], [])
        self.assertEqual(payload["count"], 0)
        self.assertEqual(payload["error_code"], "validation_failed")

    def test_unknown_endpoint_404(self) -> None:
        status, _payload = host_api.dispatch("/trigger-nope", {})
        self.assertEqual(status, 404)

    def test_merge_rejects_requester_email_impersonation(self) -> None:
        status, payload = host_api.dispatch(
            "/trigger-merge",
            {"sketch_id": "abc-123", "requester_email": "victim@example.com"},
        )
        self.assertEqual(status, 401)
        self.assertEqual(payload["status"], "error")
        self.assertIn("X-Flowsint-Token", payload["error"])

    def test_merge_rejects_missing_and_expired_token(self) -> None:
        status, _ = host_api.dispatch("/trigger-merge", {"sketch_id": "abc"})
        self.assertEqual(status, 401)
        expired = _make_jwt({"sub": "a@b.c", "exp": int(time.time()) - 5})
        status, _ = host_api.dispatch(
            "/trigger-merge", {"sketch_id": "abc"}, expired
        )
        self.assertEqual(status, 401)

    def test_merge_passes_caller_token_through(self) -> None:
        token = _make_jwt({"sub": "mat@example.com",
                           "exp": int(time.time()) + 600})
        fake_module = types.SimpleNamespace(
            resolve_sketch=mock.Mock(return_value={"status": "ok"})
        )
        with mock.patch.object(
            host_api, "_import_scraper", return_value=fake_module
        ), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AUTH_SECRET", None)
            os.environ.pop("FLOWSINT_AUTH_SECRET", None)
            status, payload = host_api.dispatch(
                "/trigger-merge",
                {"sketch_id": "abc-123", "node_id": None,
                 "requester_email": "ignored@example.com"},
                token,
            )
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"status": "ok"})
        # The exact caller token is passed; nothing is minted.
        args = fake_module.resolve_sketch.call_args[0]
        self.assertEqual(args[3], token)

    def test_unavailable_delegate_is_501_with_shape(self) -> None:
        with mock.patch.object(
            host_api, "_import_scraper",
            side_effect=host_api.DelegateUnavailable("module x unavailable"),
        ):
            status, payload = host_api.dispatch(
                "/trigger-thatsthem", {"first": "John", "last": "Doe"}
            )
        self.assertEqual(status, 501)
        self.assertEqual(payload["candidates"], [])
        self.assertEqual(payload["error_code"], "delegate_unavailable")

    def test_all_old_endpoints_registered(self) -> None:
        expected = {
            "/trigger-tps", "/trigger-tps-phone", "/trigger-tps-email",
            "/trigger-tps-address", "/trigger-mycase",
            "/trigger-mycase-case", "/trigger-mycase-docs",
            "/trigger-imll", "/trigger-indiana-voter",
            "/trigger-sherlock", "/trigger-holehe",
            "/trigger-maigret", "/trigger-tookie",
            "/trigger-phoneinfoga", "/trigger-blackbird", "/trigger-ftn",
            "/trigger-findagrave", "/trigger-phone-validate",
            "/trigger-cnam", "/trigger-oldphonebook",
            "/trigger-phone-variants", "/trigger-behindtheemail",
            "/trigger-zehef", "/trigger-whatsmyname",
            "/trigger-thatsthem", "/trigger-fastpeoplesearch",
            "/trigger-registries", "/trigger-judyrecords",
            "/trigger-photo-collect", "/trigger-maps-imagery",
            "/trigger-historic-imagery", "/trigger-yandex-reverse",
            "/trigger-evidence-capture", "/trigger-obituary-parse",
            "/trigger-anywho", "/trigger-idcrawl", "/trigger-nuwber",
            "/trigger-deepfind", "/trigger-social-profile",
            "/trigger-bluesky", "/trigger-legacy",
            "/trigger-github-emails", "/trigger-email-permutations",
            "/trigger-xposedornot", "/trigger-hibp",
            "/trigger-socialscan", "/trigger-dorks",
            "/trigger-records-directory", "/trigger-reverse-image",
            "/trigger-exif", "/trigger-beacon-name",
            "/trigger-beacon-address", "/trigger-merge",
            "/execute-merge-candidate",
        }
        self.assertEqual(set(host_api.HANDLERS), expected)
        # Every endpoint has a contract error shape and a lock entry
        # decision (chrome/blackbird/stateless).
        for path in expected:
            self.assertIn(path, host_api._ERROR_SHAPES, path)


class ScraperImportTests(unittest.TestCase):
    """Repo scrapers/ fallback when override dir lacks the module.

    Live TPS_HOST_API_SCRAPERS_DIR points at tps_project, whose
    diverged copies must keep precedence, while indiana_voter.py
    exists only in the repo scrapers/ tree.
    """

    def _import_fresh(self, override_dir: str):
        saved = sys.modules.pop("indiana_voter", None)
        try:
            with mock.patch.dict(
                os.environ,
                {"TPS_HOST_API_SCRAPERS_DIR": override_dir},
            ):
                module = host_api._import_scraper("indiana_voter")
            return module, saved
        except Exception:
            if saved is not None:
                sys.modules["indiana_voter"] = saved
            raise

    def test_falls_back_to_repo_scrapers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            module, saved = self._import_fresh(tmp)
            try:
                self.assertTrue(
                    str(module.__file__).startswith(
                        str(ROOT / "scrapers")
                    )
                )
                # Override dir stays ahead of repo on sys.path so
                # lazy chrome_cdp imports resolve to the live copy.
                self.assertLess(
                    sys.path.index(tmp),
                    sys.path.index(str(ROOT / "scrapers")),
                )
            finally:
                sys.modules.pop("indiana_voter", None)
                if saved is not None:
                    sys.modules["indiana_voter"] = saved

    def test_override_copy_wins_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "indiana_voter.py").write_text(
                "MARKER = 'override'\n", encoding="utf-8"
            )
            module, saved = self._import_fresh(tmp)
            try:
                self.assertEqual(module.MARKER, "override")
            finally:
                sys.modules.pop("indiana_voter", None)
                if saved is not None:
                    sys.modules["indiana_voter"] = saved


class CliRunnerTests(unittest.TestCase):
    """CLI runners use argv lists, '--', timeouts, scrubbed env."""

    def _fake_proc(self, returncode: int = 0, stdout: str = "",
                   stderr: str = "") -> types.SimpleNamespace:
        return types.SimpleNamespace(
            returncode=returncode, stdout=stdout, stderr=stderr
        )

    def test_sherlock_argv_and_parse(self) -> None:
        def fake_run(argv, **kwargs):
            self.assertEqual(argv[-2:], ["--", "john.doe"])
            self.assertFalse(kwargs["shell"])
            self.assertEqual(kwargs["timeout"], 180)
            self.assertNotIn("TPS_HOST_API_TOKEN", kwargs["env"])
            out = Path(argv[argv.index("--output") + 1])
            out.write_text("https://github.com/john.doe\n")
            return self._fake_proc()

        with mock.patch.dict(os.environ,
                             {"TPS_HOST_API_TOKEN": "secret"}), \
                mock.patch.object(host_api.subprocess, "run", fake_run):
            result = host_api.run_sherlock("john.doe")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["found"][0]["site"], "github.com")

    def test_holehe_argv_and_parse(self) -> None:
        def fake_run(argv, **kwargs):
            self.assertEqual(argv[-2:], ["--", "a@example.com"])
            return self._fake_proc(stdout="[+] example.com\n[+] Email used\n")

        with mock.patch.object(host_api.subprocess, "run", fake_run):
            result = host_api.run_holehe("a@example.com")
        self.assertEqual(result["registered"], [{"site": "example.com"}])

    def test_maigret_report_path_and_claimed_filter(self) -> None:
        def fake_run(argv, **kwargs):
            self.assertEqual(argv[-2:], ["--", "john"])
            report = (Path(kwargs["cwd"]) / "reports"
                      / "report_john_simple.json")
            report.parent.mkdir(parents=True)
            report.write_text(json.dumps({
                "GitHub": {"url_user": "https://github.com/john",
                           "status": {"status": "Claimed", "ids": {}}},
                "Other": {"url_user": "https://example.com/john",
                          "status": {"status": "Available", "ids": {}}},
            }))
            return self._fake_proc()

        with mock.patch.object(host_api.subprocess, "run", fake_run):
            result = host_api.run_maigret("john")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["found"][0]["site"], "GitHub")

    def test_cli_timeout_and_missing_binary(self) -> None:
        import subprocess as sp

        with mock.patch.object(
            host_api.subprocess, "run",
            side_effect=sp.TimeoutExpired(cmd="sherlock", timeout=180),
        ):
            result = host_api.run_sherlock("john")
        self.assertIn("timed out", result["error"])
        with mock.patch.object(
            host_api.subprocess, "run", side_effect=FileNotFoundError
        ):
            result = host_api.run_holehe("a@example.com")
        self.assertIn("not installed", result["error"])

    def test_blackbird_ignores_stale_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "blackbird.py").write_text("# dummy\n")
            old_dir = root / "results" / "old_01_01_2026_blackbird"
            old_dir.mkdir(parents=True)
            (old_dir / "old.json").write_text(json.dumps([
                {"status": "FOUND", "name": "Stale",
                 "url": "https://example.com/stale", "category": "x",
                 "metadata": None},
            ]))

            def fake_run(argv, **kwargs):
                self.assertEqual(argv[2:4], ["-u", "john"])
                new_dir = root / "results" / "john_01_02_2026_blackbird"
                new_dir.mkdir(parents=True)
                (new_dir / "john.json").write_text(json.dumps([
                    {"status": "FOUND", "name": "GitHub",
                     "url": "https://github.com/john", "category": "coding",
                     "metadata": None},
                    {"status": "NOT FOUND", "name": "Other",
                     "url": "https://example.com/john", "category": "x",
                     "metadata": None},
                ]))
                return self._fake_proc()

            with mock.patch.dict(os.environ, {"BLACKBIRD_DIR": tmp}), \
                    mock.patch.object(host_api.subprocess, "run", fake_run):
                result = host_api.run_blackbird("john", "username")
            self.assertEqual(result["count"], 1)
            self.assertEqual(result["found"][0]["site"], "GitHub")

    def test_blackbird_unconfigured(self) -> None:
        with mock.patch.dict(
            os.environ, {"BLACKBIRD_DIR": "/nonexistent-blackbird-dir"}
        ):
            result = host_api.run_blackbird("john", "username")
        self.assertEqual(result["found"], [])
        self.assertIn("not installed", result["error"])


class TpsFallbackTests(unittest.TestCase):
    """CDP failure + StealthyFetcher failure fails cleanly, with causes."""

    def test_fetch_page_preserves_both_causes(self) -> None:
        import tps

        with tempfile.TemporaryDirectory() as tmp:
            client = tps.TruePeopleSearch(capture_dir=Path(tmp))
            client._cdp_browser = object()
            client._fetch_via_cdp = mock.Mock(
                side_effect=TimeoutError("cdp goto timeout")
            )
            fake_fetchers = types.ModuleType("scrapling.fetchers")
            fake_fetchers.StealthyFetcher = types.SimpleNamespace(
                fetch=mock.Mock(side_effect=RuntimeError("stealth boom"))
            )
            fake_scrapling = types.ModuleType("scrapling")
            with mock.patch.dict(
                sys.modules,
                {"scrapling": fake_scrapling,
                 "scrapling.fetchers": fake_fetchers},
            ):
                with self.assertRaises(tps.PageFetchError) as ctx:
                    client._fetch_page("https://example.com", "results")
            message = str(ctx.exception)
            self.assertIn("cdp goto timeout", message)
            self.assertIn("stealth boom", message)

    def test_tps_handler_returns_search_error_not_500(self) -> None:
        fake_client = types.SimpleNamespace(
            lookup=mock.Mock(side_effect=RuntimeError("fetch died"))
        )
        with mock.patch.object(
            host_api, "_build_tps_client", return_value=fake_client
        ):
            status, payload = host_api.dispatch(
                "/trigger-tps", {"first": "John", "last": "Doe"}
            )
        self.assertEqual(status, 200)
        self.assertEqual(payload["match_status"], "search_error")
        self.assertFalse(payload["match_found"])
        self.assertIn("fetch died", payload["error"])


class HttpAuthTests(unittest.TestCase):
    """FastAPI layer: bearer required, health public to allowed nets."""

    def test_http_auth(self) -> None:
        try:
            from fastapi.testclient import TestClient
        except ImportError:
            self.skipTest("fastapi/httpx not installed")
        if host_api.app is None:
            self.skipTest("fastapi app unavailable")
        client = TestClient(host_api.app, raise_server_exceptions=False,
                            client=("127.0.0.1", 12345))
        self.assertEqual(client.get("/health").status_code, 200)
        with mock.patch.dict(os.environ,
                             {"TPS_HOST_API_TOKEN": "s3cret"}):
            denied = client.post(
                "/trigger-sherlock", json={"username": "john"}
            )
            self.assertEqual(denied.status_code, 401)
            # Valid bearer + invalid username: contract error shape,
            # no CLI execution.
            allowed = client.post(
                "/trigger-sherlock",
                json={"username": "--help"},
                headers={"Authorization": "Bearer s3cret"},
            )
            self.assertEqual(allowed.status_code, 200)
            self.assertEqual(allowed.json()["error_code"],
                             "validation_failed")


if __name__ == "__main__":
    unittest.main()
