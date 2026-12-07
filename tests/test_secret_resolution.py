"""Tests for vault-backed secret resolution (Track C).

Covers ``Enricher.resolve_params`` ordering (vault → environment
→ default), required-secret failure, and the EmailRep enricher's
vaultSecret wiring (key reaches the ``Key`` header; keyless
closes incomplete honestly).

Run: python -m pytest tests/test_secret_resolution.py -q
"""
from __future__ import annotations

import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from typing import Any, Dict, Optional
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CORE = (
    ROOT / "docker" / "patches" / "collections"
    / "flowsint-core" / "src" / "flowsint_core" / "core"
)


def _load_module(name: str, path: Path) -> types.ModuleType:
    """Load one module from a file path under a dotted name."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load_enricher_base() -> types.ModuleType:
    """Load enricher_base with stubbed upstream dependencies."""
    touched = (
        "flowsint_core",
        "flowsint_core.core",
        "flowsint_core.utils",
        "flowsint_core.core.graph",
        "flowsint_core.core.logger",
        "flowsint_core.core.vault",
        "flowsint_core.core.enricher_base",
    )
    prior = {name: sys.modules.get(name) for name in touched}
    try:
        for pkg_name in ("flowsint_core", "flowsint_core.core"):
            pkg = types.ModuleType(pkg_name)
            pkg.__path__ = []  # type: ignore[attr-defined]
            sys.modules[pkg_name] = pkg

        utils = types.ModuleType("flowsint_core.utils")
        utils.resolve_type = lambda info, schema: "string"  # type: ignore[attr-defined]
        sys.modules["flowsint_core.utils"] = utils

        graph = types.ModuleType("flowsint_core.core.graph")

        class GraphService:  # noqa: D401 - stub
            """Stub graph service."""

        graph.GraphService = GraphService  # type: ignore[attr-defined]
        graph.create_graph_service = lambda **kw: None  # type: ignore[attr-defined]
        sys.modules["flowsint_core.core.graph"] = graph

        logger = types.ModuleType("flowsint_core.core.logger")

        class Logger:  # noqa: D401 - stub
            """Stub logger."""

            @staticmethod
            def info(*args: Any, **kwargs: Any) -> None:
                pass

        logger.Logger = Logger  # type: ignore[attr-defined]
        sys.modules["flowsint_core.core.logger"] = logger

        vault = types.ModuleType("flowsint_core.core.vault")

        class VaultProtocol:  # noqa: D401 - stub
            """Stub vault protocol."""

        vault.VaultProtocol = VaultProtocol  # type: ignore[attr-defined]
        sys.modules["flowsint_core.core.vault"] = vault

        return _load_module(
            "flowsint_core.core.enricher_base", CORE / "enricher_base.py"
        )
    finally:
        for name, module in prior.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


enricher_base = _load_enricher_base()


class _FakeVault:
    """Vault double returning preset secrets by name."""

    def __init__(self, secrets: Optional[Dict[str, str]] = None) -> None:
        self._secrets = secrets or {}

    def get_secret(self, name: str) -> Optional[str]:
        return self._secrets.get(name)


def _make_enricher(
    schema: Any,
    vault: Optional[_FakeVault] = None,
    params: Optional[Dict[str, Any]] = None,
) -> Any:
    """Build a minimal Enricher subclass instance for resolution."""
    base = enricher_base.Enricher

    class _Probe(base):  # type: ignore[valid-type,misc]
        """Probe enricher."""

        @classmethod
        def name(cls) -> str:
            return "probe"

        @classmethod
        def category(cls) -> str:
            return "Email"

        @classmethod
        def key(cls) -> str:
            return "email"

        async def scan(self, values: Any) -> Any:
            return []

    probe = _Probe.__new__(_Probe)
    probe.params_schema = schema
    probe.params = params or {}
    probe.vault = vault
    return probe


SECRET_SCHEMA = [
    {
        "name": "EMAILREP_API_KEY",
        "type": "vaultSecret",
        "description": "key",
        "default": None,
        "required": False,
    }
]
REQUIRED_SCHEMA = [
    {
        "name": "SOME_API_KEY",
        "type": "vaultSecret",
        "description": "key",
        "default": None,
        "required": True,
    }
]


class ResolveParamsTests(unittest.TestCase):
    """vault → env → default ordering for vaultSecret params."""

    def test_vault_wins_over_env(self) -> None:
        probe = _make_enricher(
            SECRET_SCHEMA, vault=_FakeVault({"EMAILREP_API_KEY": "vault-key"})
        )
        with mock.patch.dict(os.environ, {"EMAILREP_API_KEY": "env-key"}):
            resolved = probe.resolve_params()
        self.assertEqual(resolved["EMAILREP_API_KEY"], "vault-key")

    def test_env_fallback_when_vault_empty(self) -> None:
        probe = _make_enricher(SECRET_SCHEMA, vault=_FakeVault())
        with mock.patch.dict(os.environ, {"EMAILREP_API_KEY": "env-key"}):
            resolved = probe.resolve_params()
        self.assertEqual(resolved["EMAILREP_API_KEY"], "env-key")

    def test_env_fallback_without_vault(self) -> None:
        probe = _make_enricher(SECRET_SCHEMA, vault=None)
        with mock.patch.dict(os.environ, {"EMAILREP_API_KEY": "env-key"}):
            resolved = probe.resolve_params()
        self.assertEqual(resolved["EMAILREP_API_KEY"], "env-key")

    def test_missing_optional_secret_omitted(self) -> None:
        probe = _make_enricher(SECRET_SCHEMA, vault=_FakeVault())
        with mock.patch.dict(os.environ, {}, clear=True):
            resolved = probe.resolve_params()
        self.assertNotIn("EMAILREP_API_KEY", resolved)

    def test_missing_required_secret_raises_with_guidance(self) -> None:
        probe = _make_enricher(REQUIRED_SCHEMA, vault=_FakeVault())
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(Exception) as ctx:
                probe.resolve_params()
        self.assertIn("SOME_API_KEY", str(ctx.exception))
        self.assertIn("Vault", str(ctx.exception))

    def test_required_secret_satisfied_by_env(self) -> None:
        probe = _make_enricher(REQUIRED_SCHEMA, vault=_FakeVault())
        with mock.patch.dict(os.environ, {"SOME_API_KEY": "env-key"}):
            resolved = probe.resolve_params()
        self.assertEqual(resolved["SOME_API_KEY"], "env-key")

    def test_explicit_vault_reference_wins(self) -> None:
        probe = _make_enricher(
            SECRET_SCHEMA,
            vault=_FakeVault({"my-ref": "ref-key", "EMAILREP_API_KEY": "named"}),
            params={"EMAILREP_API_KEY": "my-ref"},
        )
        resolved = probe.resolve_params()
        self.assertEqual(resolved["EMAILREP_API_KEY"], "ref-key")

    def test_default_used_when_nothing_configured(self) -> None:
        schema = [
            {
                "name": "EMAILREP_API_KEY",
                "type": "vaultSecret",
                "description": "key",
                "default": "fallback",
                "required": False,
            }
        ]
        probe = _make_enricher(schema, vault=_FakeVault())
        with mock.patch.dict(os.environ, {}, clear=True):
            resolved = probe.resolve_params()
        self.assertEqual(resolved["EMAILREP_API_KEY"], "fallback")


def _load_emailrep() -> types.ModuleType:
    """Load the EmailRep enricher module with stubbed imports."""
    touched = (
        "flowsint_core",
        "flowsint_core.core",
        "flowsint_core.core.enricher_base",
        "flowsint_core.core.logger",
        "flowsint_types",
        "flowsint_enrichers",
        "flowsint_enrichers.registry",
        "flowsint_enrichers.osint_common",
    )
    prior = {name: sys.modules.get(name) for name in touched}
    try:
        core_pkg = types.ModuleType("flowsint_core.core")
        core_pkg.__path__ = []  # type: ignore[attr-defined]
        sys.modules.setdefault("flowsint_core", types.ModuleType("flowsint_core"))
        sys.modules["flowsint_core.core"] = core_pkg
        sys.modules["flowsint_core.core.enricher_base"] = enricher_base

        logger_mod = types.ModuleType("flowsint_core.core.logger")

        class Logger:  # noqa: D401 - stub
            """Stub logger."""

            @staticmethod
            def info(*args: Any, **kwargs: Any) -> None:
                pass

        logger_mod.Logger = Logger  # type: ignore[attr-defined]
        sys.modules["flowsint_core.core.logger"] = logger_mod

        ftypes = types.ModuleType("flowsint_types")

        class _Type:
            """Minimal flowsint type double."""

            def __init__(self, **kwargs: Any) -> None:
                self.__dict__.update(kwargs)

        for type_name in ("Document", "Email", "SocialAccount", "Website"):
            setattr(ftypes, type_name, _Type)
        sys.modules["flowsint_types"] = ftypes

        enrichers_pkg = types.ModuleType("flowsint_enrichers")
        enrichers_pkg.__path__ = []  # type: ignore[attr-defined]
        sys.modules["flowsint_enrichers"] = enrichers_pkg

        registry = types.ModuleType("flowsint_enrichers.registry")
        registry.flowsint_enricher = lambda cls: cls  # type: ignore[attr-defined]
        sys.modules["flowsint_enrichers.registry"] = registry

        common = types.ModuleType("flowsint_enrichers.osint_common")

        class RelationshipTracker:  # noqa: D401 - stub
            """Stub tracker."""

        common.RelationshipTracker = RelationshipTracker  # type: ignore[attr-defined]
        common.provenance = lambda source: {"source": source}  # type: ignore[attr-defined]
        common.set_node_prop = lambda node, k, v: setattr(node, k, v)  # type: ignore[attr-defined]
        common.stamp = lambda node, source=None: node  # type: ignore[attr-defined]
        common.attach_record_url = lambda *a, **k: None  # type: ignore[attr-defined]
        common.direct_url_for = lambda *a, **k: None  # type: ignore[attr-defined]
        common.mark_url_suspect = lambda *a, **k: None  # type: ignore[attr-defined]
        sys.modules["flowsint_enrichers.osint_common"] = common

        return _load_module(
            "email_to_emailrep_under_test",
            ROOT / "enrichers" / "email" / "email_to_emailrep.py",
        )
    finally:
        for name, module in prior.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


emailrep = _load_emailrep()


class EmailrepWiringTests(unittest.TestCase):
    """EmailRep declares and uses the vaultSecret key."""

    def test_schema_declares_optional_vault_secret(self) -> None:
        schema = emailrep.EmailToEmailrepEnricher.get_params_schema()
        self.assertEqual(len(schema), 1)
        entry = schema[0]
        self.assertEqual(entry["name"], "EMAILREP_API_KEY")
        self.assertEqual(entry["type"], "vaultSecret")
        self.assertFalse(entry["required"])
        self.assertEqual(entry["provider"], "EmailRep")

    def test_key_sent_as_header(self) -> None:
        fake = mock.MagicMock()
        fake.status_code = 200
        fake.json.return_value = {"status": "success", "reputation": "high"}
        with mock.patch.object(
            emailrep.requests, "get", return_value=fake
        ) as get:
            outcome = emailrep.fetch_emailrep(
                "mathewconder3@gmail.com", api_key="secret-value"
            )
        self.assertTrue(outcome["ok"])
        headers = get.call_args.kwargs["headers"]
        self.assertEqual(headers["Key"], "secret-value")

    def test_keyless_sends_no_key_header(self) -> None:
        fake = mock.MagicMock()
        fake.status_code = 429
        fake.json.return_value = {
            "status": "fail",
            "reason": "the unauthenticated API is currently disabled",
        }
        with mock.patch.object(
            emailrep.requests, "get", return_value=fake
        ) as get:
            outcome = emailrep.fetch_emailrep("mathewconder3@gmail.com")
        self.assertFalse(outcome["ok"])
        self.assertNotIn("Key", get.call_args.kwargs["headers"])

    def test_scan_uses_resolved_secret(self) -> None:
        enricher = emailrep.EmailToEmailrepEnricher.__new__(
            emailrep.EmailToEmailrepEnricher
        )
        enricher.params = {"EMAILREP_API_KEY": "vault-key"}
        enricher.sketch_id = "sketch-1"
        fake = mock.MagicMock()
        fake.status_code = 200
        fake.json.return_value = {
            "status": "success",
            "reputation": "high",
            "details": {"profiles": []},
        }
        import asyncio

        email = types.SimpleNamespace(email="mathewconder3@gmail.com")
        with mock.patch.object(
            emailrep.requests, "get", return_value=fake
        ) as get:
            asyncio.run(enricher.scan([email]))
        self.assertEqual(get.call_args.kwargs["headers"]["Key"], "vault-key")


if __name__ == "__main__":
    unittest.main()
