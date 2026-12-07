"""Tests for the enrichment run ledger (Track H1, 2026-12-07).

Mat's rule: NOTHING ever re-runs against the same node. An
(enricher, canonical target) pair with ANY execution record —
succeeded, failed, incomplete, cancelled, running, or queued —
is settled forever. New inputs and completed prerequisites
never re-eligible a pair; the only re-execution path in the
system is an investigator retry of a FAILED job (UI only).

Run: python tests/test_run_ledger.py
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

REPO = Path(__file__).resolve().parents[1]
CORE = (
    REPO / "docker" / "patches" / "collections" / "flowsint-core"
    / "src" / "flowsint_core" / "core"
)


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


RL = _load(
    "flowsint_core.core.services.run_ledger",
    CORE / "services" / "run_ledger.py",
)


def node(uuid_: str, label: str, props: Optional[Dict[str, Any]] = None,
         ntype: str = "individual") -> Dict[str, Any]:
    """Phasing-shaped node dict."""
    return {"label": label, "type": ntype, "props": dict(props or {})}


def job(enricher: str, targets: List[str], status: str = "succeeded",
        outcome: Optional[Dict[str, Any]] = None,
        created: str = "2026-12-01T10:00:00+00:00",
        updated: str = "2026-12-01T10:05:00+00:00") -> SimpleNamespace:
    """Fake EnrichmentJob row."""
    return SimpleNamespace(
        id=f"job-{enricher}-{updated}",
        enricher_name=enricher,
        target_node_uuids=list(targets),
        status=status,
        outcome=outcome,
        error=None,
        created_at=created,
        updated_at=updated,
        completed_at=updated,
    )


PERSON = "11111111-1111-1111-1111-111111111111"
PHONE = "22222222-2222-2222-2222-222222222222"


def base_nodes() -> Dict[str, Dict[str, Any]]:
    return {
        PERSON: node(PERSON, "Jane Doe", {"full_name": "Jane Doe"}),
    }


class SettledSemanticsTests(unittest.TestCase):
    """Every status settles; absence means never executed."""

    def test_succeeded_is_executed(self) -> None:
        ledger = RL.build_ledger(
            [job("individual_to_tps", [PERSON])], base_nodes(), []
        )
        entry = ledger[("individual_to_tps", PERSON)]
        self.assertEqual(entry.state, RL.STATE_EXECUTED)
        self.assertEqual(entry.last_status, "succeeded")
        self.assertFalse(entry.retryable)

    def test_never_run_has_no_entry(self) -> None:
        ledger = RL.build_ledger([], base_nodes(), [])
        self.assertIsNone(
            RL.ledger_entry(ledger, "individual_to_tps", PERSON)
        )
        self.assertFalse(
            RL.is_executed(ledger, "individual_to_tps", PERSON)
        )

    def test_every_status_settles(self) -> None:
        for status in (
            "succeeded", "failed", "incomplete",
            "cancelled", "running", "queued",
        ):
            ledger = RL.build_ledger(
                [job("individual_to_tps", [PERSON], status=status)],
                base_nodes(), [],
            )
            entry = ledger[("individual_to_tps", PERSON)]
            self.assertEqual(entry.state, RL.STATE_EXECUTED, status)
            self.assertEqual(entry.last_status, status)

    def test_failed_is_retryable_others_are_not(self) -> None:
        for status in (
            "succeeded", "incomplete", "cancelled", "running", "queued",
        ):
            ledger = RL.build_ledger(
                [job("individual_to_tps", [PERSON], status=status)],
                base_nodes(), [],
            )
            self.assertFalse(
                ledger[("individual_to_tps", PERSON)].retryable, status
            )
        ledger = RL.build_ledger(
            [job("individual_to_tps", [PERSON], status="failed")],
            base_nodes(), [],
        )
        self.assertTrue(
            ledger[("individual_to_tps", PERSON)].retryable
        )

    def test_incomplete_with_unchecked_sources_still_settles(self) -> None:
        outcome = {
            "sources_unchecked": ["gravatar"],
            "suggested_prerequisites": ["individual_to_tps"],
        }
        ledger = RL.build_ledger(
            [job("individual_to_photos", [PERSON], status="incomplete",
                 outcome=outcome)],
            base_nodes(), [],
        )
        entry = ledger[("individual_to_photos", PERSON)]
        self.assertEqual(entry.state, RL.STATE_EXECUTED)
        self.assertEqual(entry.unchecked_sources, ["gravatar"])
        self.assertFalse(entry.retryable)

    def test_prerequisite_completion_never_reeligibles(self) -> None:
        # The Farrah photos loop under H1: photos incomplete,
        # prerequisite runs later — photos stays settled.
        outcome = {
            "sources_unchecked": ["gravatar"],
            "suggested_prerequisites": ["individual_to_tps"],
        }
        ledger = RL.build_ledger(
            [
                job("individual_to_photos", [PERSON],
                    status="incomplete", outcome=outcome,
                    updated="2026-12-01T10:05:00+00:00"),
                job("individual_to_tps", [PERSON],
                    updated="2026-12-01T11:00:00+00:00"),
            ],
            base_nodes(), [],
        )
        entry = ledger[("individual_to_photos", PERSON)]
        self.assertEqual(entry.state, RL.STATE_EXECUTED)
        self.assertEqual(entry.last_status, "incomplete")

    def test_new_inputs_never_reeligible(self) -> None:
        # A phone collected after the run changes nothing.
        nodes = base_nodes()
        nodes[PHONE] = node(
            PHONE, "+18125550123",
            {"number": "+18125550123",
             "collected_at": "2026-12-02T09:00:00+00:00"},
            ntype="phone",
        )
        edges = [{
            "source": PERSON, "target": PHONE,
            "label": "HAS_PHONE", "props": {},
        }]
        ledger = RL.build_ledger(
            [job("individual_to_tps", [PERSON],
                 updated="2026-12-01T10:05:00+00:00")],
            nodes, edges,
        )
        self.assertEqual(
            ledger[("individual_to_tps", PERSON)].state,
            RL.STATE_EXECUTED,
        )

    def test_latest_job_wins(self) -> None:
        ledger = RL.build_ledger(
            [
                job("individual_to_tps", [PERSON], status="failed",
                    updated="2026-12-01T10:05:00+00:00"),
                job("individual_to_tps", [PERSON], status="succeeded",
                    updated="2026-12-01T12:00:00+00:00"),
            ],
            base_nodes(), [],
        )
        entry = ledger[("individual_to_tps", PERSON)]
        self.assertEqual(entry.last_status, "succeeded")
        self.assertEqual(entry.run_count, 2)
        self.assertFalse(entry.retryable)

    def test_refailed_retry_is_retryable_again(self) -> None:
        ledger = RL.build_ledger(
            [
                job("individual_to_tps", [PERSON], status="failed",
                    updated="2026-12-01T10:05:00+00:00"),
                job("individual_to_tps", [PERSON], status="failed",
                    updated="2026-12-01T12:00:00+00:00"),
            ],
            base_nodes(), [],
        )
        entry = ledger[("individual_to_tps", PERSON)]
        self.assertEqual(entry.run_count, 2)
        self.assertTrue(entry.retryable)

    def test_refusal_payload_shape(self) -> None:
        ledger = RL.build_ledger(
            [job("individual_to_tps", [PERSON], status="failed")],
            base_nodes(), [],
        )
        payload = ledger[("individual_to_tps", PERSON)].refusal_payload()
        self.assertEqual(payload["status"], "already_executed")
        self.assertEqual(payload["enricher"], "individual_to_tps")
        self.assertEqual(payload["target_uuid"], PERSON)
        self.assertEqual(payload["last_status"], "failed")
        self.assertTrue(payload["last_run_at"])
        self.assertTrue(payload["job_id"])
        self.assertTrue(payload["retryable"])

    def test_multi_target_job_settles_each_pair(self) -> None:
        other = "44444444-4444-4444-4444-444444444444"
        nodes = base_nodes()
        nodes[other] = node(other, "John Roe", {"full_name": "John Roe"})
        ledger = RL.build_ledger(
            [job("individual_to_tps", [PERSON, other])], nodes, []
        )
        self.assertTrue(RL.is_executed(ledger, "individual_to_tps", PERSON))
        self.assertTrue(RL.is_executed(ledger, "individual_to_tps", other))
        self.assertEqual(
            RL.executed_pairs(ledger),
            {("individual_to_tps", PERSON), ("individual_to_tps", other)},
        )


class CanonicalTests(unittest.TestCase):
    """Merged-node history follows the canonical node."""

    def test_merged_alias_history_settles_canonical(self) -> None:
        alias = "33333333-3333-3333-3333-333333333333"
        nodes = base_nodes()
        nodes[PERSON]["props"]["merged_from"] = [{"uuid": alias}]
        ledger = RL.build_ledger(
            [job("individual_to_tps", [alias])], nodes, []
        )
        self.assertEqual(
            ledger[("individual_to_tps", PERSON)].state,
            RL.STATE_EXECUTED,
        )
        aliases = RL.canonical_uuid_map(nodes)
        self.assertTrue(
            RL.is_executed(ledger, "individual_to_tps", alias, aliases)
        )

    def test_summary_lists_executed_pairs(self) -> None:
        ledger = RL.build_ledger(
            [job("individual_to_tps", [PERSON], status="failed")],
            base_nodes(), [],
        )
        summary = RL.executed_summary(ledger, base_nodes())
        self.assertEqual(len(summary), 1)
        self.assertEqual(summary[0]["enricher"], "individual_to_tps")
        self.assertEqual(summary[0]["state"], RL.STATE_EXECUTED)
        self.assertEqual(summary[0]["target"], "Jane Doe")
        self.assertEqual(summary[0]["last_status"], "failed")
        self.assertTrue(summary[0]["retryable"])
        # Back-compat alias returns the same rows.
        self.assertEqual(
            RL.already_run_summary(ledger, base_nodes()), summary
        )


class FingerprintProvenanceTests(unittest.TestCase):
    """Fingerprint helpers remain for provenance, not eligibility."""

    def test_fingerprint_helpers_still_work(self) -> None:
        nodes = base_nodes()
        summary = RL.input_summary(PERSON, nodes, [])
        fingerprint = RL.fingerprint_of(summary)
        self.assertTrue(fingerprint)
        outcome = {"input_fingerprints": {PERSON: fingerprint}}
        ledger = RL.build_ledger(
            [job("individual_to_tps", [PERSON], outcome=outcome)],
            nodes, [],
        )
        entry = ledger[("individual_to_tps", PERSON)]
        self.assertEqual(entry.fingerprint, fingerprint)
        self.assertEqual(entry.state, RL.STATE_EXECUTED)


if __name__ == "__main__":
    unittest.main()
