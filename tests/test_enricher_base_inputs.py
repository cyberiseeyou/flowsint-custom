"""Tests for enricher_base empty-primary input hardening.

Loads the real ``enricher_base.py`` with stub graph/logger/vault
modules and exercises the input partition + execute() outcome
routing: inputs with an empty primary value (a Username node
with no ``value``) must close the job INCOMPLETE with an
explicit reason — never a silent success (live bug 2026-12-02).

Run: python -m pytest tests/test_enricher_base_inputs.py -q
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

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


def _install_stubs() -> types.ModuleType:
    """Stub enricher_base's imports; load and return the module."""
    for pkg_name in ("flowsint_core", "flowsint_core.core"):
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = []  # type: ignore[attr-defined]
        sys.modules[pkg_name] = pkg

    utils = types.ModuleType("flowsint_core.utils")
    utils.resolve_type = lambda info, schema: "string"  # type: ignore[attr-defined]
    sys.modules["flowsint_core.utils"] = utils

    graph = types.ModuleType("flowsint_core.core.graph")

    class _GraphService:
        def flush(self) -> None:
            pass

    graph.GraphService = _GraphService  # type: ignore[attr-defined]
    graph.create_graph_service = (  # type: ignore[attr-defined]
        lambda sketch_id=None, enable_batching=False: _GraphService()
    )
    sys.modules["flowsint_core.core.graph"] = graph

    logger = types.ModuleType("flowsint_core.core.logger")

    class _Logger:
        @staticmethod
        def info(*_a: Any, **_k: Any) -> None:
            pass

        @staticmethod
        def warn(*_a: Any, **_k: Any) -> None:
            pass

        @staticmethod
        def error(*_a: Any, **_k: Any) -> None:
            pass

        @staticmethod
        def completed(*_a: Any, **_k: Any) -> None:
            pass

    logger.Logger = _Logger  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.logger"] = logger

    vault = types.ModuleType("flowsint_core.core.vault")
    vault.VaultProtocol = object  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.vault"] = vault

    return _load_module(
        "flowsint_core.core.enricher_base", CORE / "enricher_base.py"
    )


enricher_base = _install_stubs()


class Username(BaseModel):
    """Username stand-in with the real primary field."""

    value: str = Field(..., json_schema_extra={"primary": True})


class Person(BaseModel):
    """Individual stand-in: optional full_name primary + parts."""

    full_name: Optional[str] = Field(
        None, json_schema_extra={"primary": True}
    )
    first_name: Optional[str] = None
    middle_name: Optional[str] = None
    last_name: Optional[str] = None


class _RecordingEnricher(enricher_base.Enricher):
    """Minimal enricher recording scan calls."""

    InputType = Username
    OutputType = Username

    def __init__(self) -> None:
        super().__init__(sketch_id="test", scan_id="test")
        self.scanned: List[Any] = []

    @classmethod
    def name(cls) -> str:
        return "test_recording"

    @classmethod
    def category(cls) -> str:
        return "Username"

    @classmethod
    def key(cls) -> str:
        return "value"

    async def scan(self, values: List[Any]) -> List[Any]:
        self.scanned = list(values)
        return list(values)


class _PersonEnricher(_RecordingEnricher):
    InputType = Person
    OutputType = Person

    @classmethod
    def name(cls) -> str:
        return "test_person"


class PrimaryFieldTests(unittest.TestCase):
    def test_primary_field_detection(self) -> None:
        self.assertEqual(_RecordingEnricher()._primary_field_name(), "value")
        self.assertEqual(_PersonEnricher()._primary_field_name(), "full_name")

    def test_empty_primary_values(self) -> None:
        is_empty = enricher_base.Enricher._is_empty_primary
        self.assertTrue(is_empty(None))
        self.assertTrue(is_empty(""))
        self.assertTrue(is_empty("   "))
        self.assertTrue(is_empty([]))
        self.assertFalse(is_empty("janeq"))
        self.assertFalse(is_empty(0))

    def test_person_name_synthesized_from_parts(self) -> None:
        enricher = _PersonEnricher()
        person = Person(first_name="Jane", last_name="Public")
        self.assertEqual(enricher._primary_value(person), "Jane Public")
        blank = Person()
        self.assertTrue(
            enricher_base.Enricher._is_empty_primary(
                enricher._primary_value(blank)
            )
        )


class ExecuteOutcomeTests(unittest.TestCase):
    def test_empty_username_closes_incomplete(self) -> None:
        enricher = _RecordingEnricher()
        results = asyncio.run(enricher.execute([Username(value="")]))
        self.assertEqual(results, [])
        self.assertEqual(enricher.scanned, [])
        outcome = enricher._job_outcome
        self.assertIsNotNone(outcome)
        assert outcome is not None
        self.assertEqual(outcome["status"], "incomplete")
        self.assertIn("empty primary", outcome["reason"])
        self.assertIn("value", outcome["reason"])
        self.assertEqual(outcome["sources_checked"], [])
        self.assertEqual(outcome["sources_unchecked"], [])

    def test_no_inputs_closes_incomplete(self) -> None:
        enricher = _RecordingEnricher()
        asyncio.run(enricher.execute([]))
        outcome = enricher._job_outcome
        self.assertIsNotNone(outcome)
        assert outcome is not None
        self.assertIn("no input nodes", outcome["reason"])

    def test_mixed_inputs_scan_only_usable(self) -> None:
        enricher = _RecordingEnricher()
        results = asyncio.run(enricher.execute([
            Username(value=""), Username(value="janeq"),
        ]))
        self.assertIsNone(enricher._job_outcome)
        self.assertEqual([u.value for u in results], ["janeq"])
        self.assertEqual([u.value for u in enricher.scanned], ["janeq"])

    def test_person_with_parts_is_usable(self) -> None:
        enricher = _PersonEnricher()
        results = asyncio.run(enricher.execute([
            Person(first_name="Jane", last_name="Public"),
        ]))
        self.assertIsNone(enricher._job_outcome)
        self.assertEqual(len(results), 1)


if __name__ == "__main__":
    unittest.main()
