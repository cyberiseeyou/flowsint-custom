"""Track J tests: surname variants, J3 settlement, backfill.

Covers (2026-12-07):
- Gate variant agreement (verify with corroborators, reject on
  middle conflict, zero-corroborator variant match never
  verifies, scorecard provenance text).
- Run-ledger J3: searched-variant union from stamped input
  summaries; new variant re-eligibles name-searching pairs
  with reason "new surname variant: X"; identical variant set
  stays settled; non-name-searching enrichers never
  re-eligible; summary_diff reason text.
- Execution guard: partition_targets / executed_entries_for
  treat re-eligible pairs as launchable only when nodes are
  supplied (fail-closed otherwise).
- Seed capture: _clean_name_variants normalization,
  _build_seed_anchors/_anchor_props persistence shape,
  create_primary_subject schema carries alternate_surnames.
- Backfill: derive_variants from dissolution + marriage
  license evidence (subject entry only, middle-conflict skip,
  spouse surname inferred, already-known variants skipped).
- TPS pooling: variant search finds candidates the primary
  search missed; searched_names recorded; gate verdict shows
  matched_variant.

Run: python3 -m unittest tests.test_track_j_variants -v
"""
from __future__ import annotations

import enum
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

REPO = Path(__file__).resolve().parents[1]
CORE = (
    REPO / "docker" / "patches" / "collections" / "flowsint-core"
    / "src" / "flowsint_core" / "core"
)

RACHEAL = "22222222-2222-2222-2222-222222222222"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _install_stubs():
    """Stub packages the guard imports; load real ledger/backfill."""
    sqlalchemy = types.ModuleType("sqlalchemy")
    orm = types.ModuleType("sqlalchemy.orm")
    orm.Session = object  # type: ignore[attr-defined]
    sqlalchemy.orm = orm  # type: ignore[attr-defined]
    sys.modules.setdefault("sqlalchemy", sqlalchemy)
    sys.modules.setdefault("sqlalchemy.orm", orm)

    for pkg in (
        "flowsint_core",
        "flowsint_core.core",
        "flowsint_core.core.services",
        "flowsint_core.core.graph",
    ):
        module = types.ModuleType(pkg)
        module.__path__ = []  # type: ignore[attr-defined]
        sys.modules[pkg] = module

    enums = types.ModuleType("flowsint_core.core.enums")

    class ActivityKind(enum.Enum):
        INFO = "info"

    class ActivityStatus(enum.Enum):
        DONE = "done"

    class AuditActorType(enum.Enum):
        SYSTEM = "system"
        INVESTIGATOR = "investigator"
        AI_ASSISTANT = "ai_assistant"

    enums.ActivityKind = ActivityKind  # type: ignore[attr-defined]
    enums.ActivityStatus = ActivityStatus  # type: ignore[attr-defined]
    enums.AuditActorType = AuditActorType  # type: ignore[attr-defined]
    sys.modules["flowsint_core.core.enums"] = enums

    graph_types = types.ModuleType("flowsint_core.core.graph.types")
    graph_types.node_props_dict = (  # type: ignore[attr-defined]
        lambda node: dict(getattr(node, "nodeProperties", {}) or {})
    )
    sys.modules["flowsint_core.core.graph.types"] = graph_types

    _load(
        "flowsint_core.core.services.run_ledger",
        CORE / "services" / "run_ledger.py",
    )
    _load(
        "flowsint_core.core.services.name_variant_backfill",
        CORE / "services" / "name_variant_backfill.py",
    )
    return _load(
        "flowsint_core.core.services.execution_guard",
        CORE / "services" / "execution_guard.py",
    )


EG = _install_stubs()
RL = sys.modules["flowsint_core.core.services.run_ledger"]
BF = sys.modules["flowsint_core.core.services.name_variant_backfill"]
CT = _load("chat_tools_track_j", REPO / "docker" / "patches" / "chat_tools.py")
sys.path.insert(0, str(REPO / "scrapers"))
PV = _load("person_verification_track_j", REPO / "scrapers" / "person_verification.py")
TPS = _load("tps_track_j", REPO / "scrapers" / "tps.py")


def _job(
    enricher: str,
    targets: List[str],
    status: str = "succeeded",
    outcome: Any = None,
    updated: str = "2026-12-01T10:05:00+00:00",
) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"job-{enricher}-{status}-{updated}",
        enricher_name=enricher,
        target_node_uuids=list(targets),
        status=status,
        outcome=outcome,
        error=None,
        created_at="2026-12-01T10:00:00+00:00",
        updated_at=updated,
        completed_at=updated,
    )


def _racheal_node(variants: Any = None) -> Dict[str, Any]:
    props: Dict[str, Any] = {
        "full_name": "Racheal Kimberling",
        "first_name": "Racheal",
        "last_name": "Kimberling",
    }
    if variants is not None:
        props["name_variants"] = json.dumps(variants)
        props["alternate_surnames"] = [v["surname"] for v in variants]
    return {"label": "Racheal Kimberling", "type": "individual", "props": props}


STRICKLAND = {
    "surname": "Strickland",
    "surname_key": "strickland",
    "full_name": "Racheal Strickland",
    "source": "investigator_seed",
    "source_url": "",
    "collected_at": "2026-12-07T17:10:00+00:00",
    "inferred": False,
    "citation": "divorced, retained married name Strickland",
}


class GateVariantTests(unittest.TestCase):
    """Person-verification gate: variant agreement semantics."""

    def _facts(self, **overrides: Any):
        data = {
            "first": "Racheal",
            "last": "Kimberling",
            "cities": ["Terre Haute"],
            "states": ["IN"],
            "name_variants": [STRICKLAND],
        }
        data.update(overrides)
        return PV.SubjectFacts.from_dict(data)

    def test_variant_match_verifies_with_corroborators(self) -> None:
        verdict = PV.verify_candidate(self._facts(), {
            "name": "Racheal Strickland",
            "places": [{"city": "Terre Haute", "state": "IN"}],
            "cities": ["Terre Haute"], "states": ["IN"],
            "searched_surname": "Strickland",
        })
        self.assertTrue(verdict["verified"])
        self.assertEqual(verdict["name_basis"], "surname_variant")
        self.assertEqual(
            verdict["matched_variant"]["surname"], "Strickland"
        )
        self.assertIn(
            "matched via alternate surname: Strickland "
            "(investigator-seeded)",
            verdict["reasons"],
        )

    def test_variant_match_zero_corroborators_never_verifies(self) -> None:
        verdict = PV.verify_candidate(self._facts(), {
            "name": "Racheal Strickland",
            "places": [], "cities": [], "states": [],
            "searched_surname": "Strickland",
        })
        self.assertFalse(verdict["verified"])
        self.assertEqual(verdict["name_agreement"], "first_last")

    def test_variant_middle_conflict_hard_rejects(self) -> None:
        facts = self._facts(middle_names=["Lynn"])
        verdict = PV.verify_candidate(facts, {
            "name": "Racheal E Strickland",
            "places": [{"city": "Terre Haute", "state": "IN"}],
            "cities": ["Terre Haute"], "states": ["IN"],
            "searched_surname": "Strickland",
        })
        self.assertFalse(verdict["verified"])
        self.assertTrue(verdict["rejects"])

    def test_primary_match_unaffected(self) -> None:
        verdict = PV.verify_candidate(self._facts(), {
            "name": "Racheal Kimberling",
            "places": [{"city": "Terre Haute", "state": "IN"}],
            "cities": ["Terre Haute"], "states": ["IN"],
        })
        self.assertTrue(verdict["verified"])
        self.assertEqual(verdict["name_basis"], "primary")

    def test_search_name_forms_primary_first(self) -> None:
        forms = PV.search_name_forms("Racheal", "Kimberling", {
            "first": "Racheal", "last": "Kimberling",
            "name_variants": [STRICKLAND],
        })
        self.assertEqual([f["surname"] for f in forms],
                         ["Kimberling", "Strickland"])
        self.assertTrue(forms[0]["is_primary"])
        self.assertEqual(forms[1]["source"], "investigator_seed")


class VariantProvenanceTests(unittest.TestCase):
    """Dedupe richness: cited provenance beats bare flat entries."""

    def test_cited_inference_beats_bare_flat_surname(self) -> None:
        inferred = {
            "surname": "Strickland",
            "full_name": "Racheal Strickland",
            "source": "marriage_license",
            "inferred": True,
            "citation": "license ML-1 lists spouse applicant",
        }
        variants = PV.parse_name_variants(
            [inferred], ["Strickland"], primary_surname="Kimberling"
        )
        self.assertEqual(len(variants), 1)
        self.assertEqual(variants[0]["source"], "marriage_license")
        self.assertTrue(variants[0]["inferred"])
        self.assertEqual(
            variants[0]["citation"], "license ML-1 lists spouse applicant"
        )

    def test_cited_seed_beats_cited_inference(self) -> None:
        inferred = {
            "surname": "Strickland",
            "source": "marriage_license",
            "inferred": True,
            "citation": "license ML-1 lists spouse applicant",
        }
        variants = PV.parse_name_variants(
            [inferred], [STRICKLAND], primary_surname="Kimberling"
        )
        self.assertEqual(len(variants), 1)
        self.assertEqual(variants[0]["source"], "investigator_seed")
        self.assertFalse(variants[0]["inferred"])


class LedgerJ3Tests(unittest.TestCase):
    """Run ledger: surname-variant settlement (Track J3)."""

    def test_new_variant_reeligibles_name_searching_pair(self) -> None:
        nodes = {RACHEAL: _racheal_node([STRICKLAND])}
        jobs = [_job("individual_to_tps", [RACHEAL])]
        ledger = RL.build_ledger(jobs, nodes, [])
        entry = ledger[("individual_to_tps", RACHEAL)]
        found = RL.variant_reeligibility(entry, nodes)
        self.assertIsNotNone(found)
        displays, reason = found
        self.assertEqual(displays, ["Strickland"])
        self.assertEqual(reason, "new surname variant: Strickland")

    def test_same_variant_set_stays_settled(self) -> None:
        nodes = {RACHEAL: _racheal_node([STRICKLAND])}
        outcome = {
            "input_summaries": {
                RACHEAL: {"surname_variants": ["strickland"]}
            }
        }
        jobs = [_job("individual_to_tps", [RACHEAL], outcome=outcome)]
        ledger = RL.build_ledger(jobs, nodes, [])
        entry = ledger[("individual_to_tps", RACHEAL)]
        self.assertEqual(entry.searched_surname_variants, {"strickland"})
        self.assertIsNone(RL.variant_reeligibility(entry, nodes))

    def test_searched_union_across_jobs(self) -> None:
        nodes = {RACHEAL: _racheal_node([STRICKLAND])}
        older = _job(
            "individual_to_tps", [RACHEAL],
            outcome={"input_summaries": {RACHEAL: {"surname_variants": []}}},
            updated="2026-12-01T10:05:00+00:00",
        )
        newer = _job(
            "individual_to_tps", [RACHEAL],
            outcome={
                "input_summaries": {
                    RACHEAL: {"surname_variants": ["strickland"]}
                }
            },
            updated="2026-12-02T10:05:00+00:00",
        )
        ledger = RL.build_ledger([older, newer], nodes, [])
        entry = ledger[("individual_to_tps", RACHEAL)]
        self.assertEqual(entry.searched_surname_variants, {"strickland"})
        self.assertIsNone(RL.variant_reeligibility(entry, nodes))

    def test_non_name_searching_never_reeligible(self) -> None:
        nodes = {RACHEAL: _racheal_node([STRICKLAND])}
        jobs = [_job("individual_to_photos", [RACHEAL])]
        ledger = RL.build_ledger(jobs, nodes, [])
        entry = ledger[("individual_to_photos", RACHEAL)]
        self.assertIsNone(RL.variant_reeligibility(entry, nodes))

    def test_no_variant_no_reeligibility(self) -> None:
        nodes = {RACHEAL: _racheal_node()}
        jobs = [_job("individual_to_tps", [RACHEAL])]
        ledger = RL.build_ledger(jobs, nodes, [])
        entry = ledger[("individual_to_tps", RACHEAL)]
        self.assertIsNone(RL.variant_reeligibility(entry, nodes))

    def test_input_summary_carries_surname_variants(self) -> None:
        nodes = {RACHEAL: _racheal_node([STRICKLAND])}
        summary = RL.input_summary(RACHEAL, nodes, [])
        self.assertEqual(summary.get("surname_variants"), ["strickland"])

    def test_summary_diff_reason_text(self) -> None:
        changes = RL.summary_diff(
            {}, {"surname_variants": ["strickland"]}
        )
        self.assertEqual(changes, ["new surname variant: Strickland"])

    def test_executed_summary_marks_reeligible(self) -> None:
        nodes = {RACHEAL: _racheal_node([STRICKLAND])}
        jobs = [_job("individual_to_tps", [RACHEAL])]
        ledger = RL.build_ledger(jobs, nodes, [])
        rows = RL.executed_summary(ledger, nodes)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["reeligible"])
        self.assertEqual(
            rows[0]["reeligible_reason"], "new surname variant: Strickland"
        )

    def test_partition_targets_launchable_with_nodes(self) -> None:
        nodes = {RACHEAL: _racheal_node([STRICKLAND])}
        jobs = [_job("individual_to_tps", [RACHEAL])]
        ledger = RL.build_ledger(jobs, nodes, [])
        kept, executed = EG.partition_targets(
            ledger, {}, "individual_to_tps", [RACHEAL], nodes
        )
        self.assertEqual(kept, [RACHEAL])
        self.assertEqual(executed, [])

    def test_partition_targets_fail_closed_without_nodes(self) -> None:
        nodes = {RACHEAL: _racheal_node([STRICKLAND])}
        jobs = [_job("individual_to_tps", [RACHEAL])]
        ledger = RL.build_ledger(jobs, nodes, [])
        kept, executed = EG.partition_targets(
            ledger, {}, "individual_to_tps", [RACHEAL]
        )
        self.assertEqual(kept, [])
        self.assertEqual(len(executed), 1)

    def test_executed_entries_for_excludes_reeligible(self) -> None:
        nodes = {RACHEAL: _racheal_node([STRICKLAND])}
        jobs = [_job("individual_to_tps", [RACHEAL])]
        ledger = RL.build_ledger(jobs, nodes, [])
        entries = EG.executed_entries_for(
            ledger, {}, "individual_to_tps", [RACHEAL], nodes
        )
        self.assertEqual(entries, [])


class SeedCaptureTests(unittest.TestCase):
    """create_primary_subject alternate-surname seed capture."""

    def test_clean_name_variants_normalizes(self) -> None:
        variants = CT._clean_name_variants(
            [
                {"surname": "strickland",
                 "source_note": "divorced, kept the married name"},
                "Kimberling",
                {"surname": "Strickland"},
            ],
            primary_surname="Kimberling",
        )
        self.assertEqual(len(variants), 1)
        self.assertEqual(variants[0]["surname"], "Strickland")
        self.assertEqual(variants[0]["source"], "investigator_seed")
        self.assertEqual(
            variants[0]["citation"], "divorced, kept the married name"
        )
        self.assertTrue(variants[0]["collected_at"])

    def test_clean_name_variants_rejects_garbage(self) -> None:
        with self.assertRaises(ValueError):
            CT._clean_name_variants("Strickland")
        with self.assertRaises(ValueError):
            CT._clean_name_variants([{"full_name": ""}])

    def test_anchor_props_persist_variants(self) -> None:
        variants = CT._clean_name_variants(
            [{"surname": "Strickland"}], primary_surname="Kimberling"
        )
        anchors = CT._build_seed_anchors(
            middle_names=[], known_addresses=[], prior_cities=[],
            employment=[], descriptors={}, name_variants=variants,
        )
        self.assertEqual(anchors["alternate_surnames"], ["Strickland"])
        props = CT._anchor_props(anchors)
        self.assertEqual(props["alternate_surnames"], ["Strickland"])
        stored = json.loads(props["name_variants"])
        self.assertEqual(stored[0]["surname_key"], "strickland")
        seed = json.loads(props["seed_anchors"])
        self.assertEqual(seed["name_variants"][0]["surname"], "Strickland")

    def test_merge_seed_variants_unions(self) -> None:
        existing_props = {
            "name_variants": json.dumps([STRICKLAND]),
        }
        new = CT._clean_name_variants(
            [{"surname": "Doe"}], primary_surname="Kimberling"
        )
        merged = CT._merge_seed_variants(existing_props, new)
        self.assertEqual(
            [v["surname"] for v in merged], ["Doe", "Strickland"]
        )

    def test_tool_schema_carries_alternate_surnames(self) -> None:
        schemas = {
            s["function"]["name"]: s["function"]
            for s in CT.CHAT_TOOL_SCHEMAS
        }
        params = schemas["create_primary_subject"]["parameters"]["properties"]
        self.assertIn("alternate_surnames", params)
        self.assertIn("derive_name_variants", schemas)


class BackfillTests(unittest.TestCase):
    """derive_variants from marriage/divorce evidence."""

    def _graph(self, evidence_node: Dict[str, Any], label: str):
        nodes = {
            RACHEAL: _racheal_node(),
            "evidence-1": evidence_node,
        }
        edges = [{
            "source": RACHEAL, "target": "evidence-1",
            "label": label, "props": {},
        }]
        return nodes, edges

    def test_dissolution_subject_party_adds_variant(self) -> None:
        nodes, edges = self._graph(
            {
                "label": "84D02-2201-DN-000001",
                "type": "courtcase",
                "props": {
                    "case_number": "84D02-2201-DN-000001",
                    "case_type": "Dissolution of Marriage",
                    "parties": ["Racheal Strickland", "John Strickland"],
                    "source_url": "https://mycase.example/case/1",
                },
            },
            "INVOLVED_IN",
        )
        derived = BF.derive_variants(nodes, edges)
        variants = derived[RACHEAL]
        self.assertEqual(len(variants), 1)
        self.assertEqual(variants[0]["surname"], "Strickland")
        self.assertEqual(variants[0]["source"], "mycase_dissolution")
        self.assertIn("84D02-2201-DN-000001", variants[0]["citation"])

    def test_counterparty_only_yields_nothing(self) -> None:
        nodes, edges = self._graph(
            {
                "label": "84D02-2201-DN-000002",
                "type": "courtcase",
                "props": {
                    "case_number": "84D02-2201-DN-000002",
                    "case_type": "Dissolution of Marriage",
                    "parties": ["John Strickland", "Jane Strickland"],
                },
            },
            "INVOLVED_IN",
        )
        self.assertEqual(BF.derive_variants(nodes, edges), {})

    def test_middle_conflict_party_skipped(self) -> None:
        nodes, edges = self._graph(
            {
                "label": "84D02-2201-DN-000003",
                "type": "courtcase",
                "props": {
                    "case_number": "84D02-2201-DN-000003",
                    "case_type": "Dissolution of Marriage",
                    "parties": ["Racheal E Strickland", "John Strickland"],
                },
            },
            "INVOLVED_IN",
        )
        nodes[RACHEAL]["props"]["middle_name"] = "Lynn"
        self.assertEqual(BF.derive_variants(nodes, edges), {})

    def test_license_subject_and_spouse_variants(self) -> None:
        nodes, edges = self._graph(
            {
                "label": "ML-2014-1101",
                "type": "license",
                "props": {
                    "license_number": "ML-2014-1101",
                    "license_type": "Marriage",
                    "applicant_1": "Racheal Kimberling",
                    "applicant_2": "John Strickland",
                    "source_url": "https://mlpl.example/ML-2014-1101",
                },
            },
            "HOLDS_LICENSE",
        )
        derived = BF.derive_variants(nodes, edges)
        variants = derived[RACHEAL]
        self.assertEqual(len(variants), 1)
        self.assertEqual(variants[0]["surname"], "Strickland")
        self.assertEqual(variants[0]["source"], "marriage_license")
        self.assertTrue(variants[0]["inferred"])

    def test_license_subject_under_variant_direct(self) -> None:
        nodes, edges = self._graph(
            {
                "label": "ML-2020-0007",
                "type": "license",
                "props": {
                    "license_number": "ML-2020-0007",
                    "license_type": "Marriage",
                    "applicant_1": "Racheal Strickland",
                    "applicant_2": "Tom Doe",
                },
            },
            "HOLDS_LICENSE",
        )
        derived = BF.derive_variants(nodes, edges)
        by_surname = {v["surname"]: v for v in derived[RACHEAL]}
        self.assertFalse(by_surname["Strickland"]["inferred"])
        self.assertTrue(by_surname["Doe"]["inferred"])

    def test_surname_first_license_applicants(self) -> None:
        nodes, edges = self._graph(
            {
                "label": "2019-0000648",
                "type": "license",
                "props": {
                    "license_number": "2019-0000648",
                    "license_type": "Marriage",
                    "applicant_1": "KIMBERLING, RACHEAL",
                    "applicant_2": "STRICKLAND, JOHN",
                },
            },
            "HOLDS_LICENSE",
        )
        derived = BF.derive_variants(nodes, edges)
        variants = derived[RACHEAL]
        self.assertEqual(len(variants), 1)
        self.assertEqual(variants[0]["surname"], "Strickland")
        self.assertEqual(variants[0]["full_name"], "Racheal Strickland")
        self.assertTrue(variants[0]["inferred"])

    def test_surname_first_dissolution_party(self) -> None:
        nodes, edges = self._graph(
            {
                "label": "84D01-2209-DN-000009",
                "type": "courtcase",
                "props": {
                    "case_number": "84D01-2209-DN-000009",
                    "case_type": "DN - Domestic Relations without Children",
                    "parties": ["STRICKLAND, RACHEAL", "STRICKLAND, JOHN"],
                },
            },
            "INVOLVED_IN",
        )
        derived = BF.derive_variants(nodes, edges)
        variants = derived[RACHEAL]
        self.assertEqual(len(variants), 1)
        self.assertEqual(variants[0]["surname"], "Strickland")
        self.assertEqual(variants[0]["source"], "mycase_dissolution")
        self.assertFalse(variants[0]["inferred"])

    def test_surname_first_middle_conflict_skipped(self) -> None:
        nodes, edges = self._graph(
            {
                "label": "2010-0000611",
                "type": "license",
                "props": {
                    "license_number": "2010-0000611",
                    "license_type": "Marriage",
                    "applicant_1": "ALEXANDER, PATRICK A.",
                    "applicant_2": "KIMBERLING, RACHEAL M.",
                },
            },
            "HOLDS_LICENSE",
        )
        nodes[RACHEAL]["props"]["middle_name"] = "Lynn"
        self.assertEqual(BF.derive_variants(nodes, edges), {})

    def test_known_variant_not_rederived(self) -> None:
        nodes, edges = self._graph(
            {
                "label": "84D02-2201-DN-000001",
                "type": "courtcase",
                "props": {
                    "case_number": "84D02-2201-DN-000001",
                    "case_type": "Dissolution of Marriage",
                    "parties": ["Racheal Strickland", "John Strickland"],
                },
            },
            "INVOLVED_IN",
        )
        nodes[RACHEAL] = _racheal_node([STRICKLAND])
        self.assertEqual(BF.derive_variants(nodes, edges), {})


class AdvisoryStepsJ3Tests(unittest.TestCase):
    """Chat advisory filtering: re-eligible pairs stay actionable."""

    def test_reeligible_pair_actionable_with_reason(self) -> None:
        steps = [{
            "id": "s1", "kind": "run_enricher",
            "enricher": "individual_to_tps", "node_uuid": RACHEAL,
            "title": "Enrich Racheal Kimberling — people search",
            "detail": "Available again — new surname variant: Strickland.",
        }]
        executed = [{
            "enricher": "individual_to_tps",
            "target_uuid": RACHEAL,
            "reeligible": True,
            "reeligible_reason": "new surname variant: Strickland",
        }]
        actionable, settled = CT.annotate_advisory_steps(
            steps, executed, {}
        )
        self.assertEqual(len(actionable), 1)
        self.assertEqual(settled, [])
        self.assertEqual(
            actionable[0]["rerun_reason"], "new surname variant: Strickland"
        )
        self.assertFalse(actionable[0]["settled"])

    def test_settled_pair_still_filtered(self) -> None:
        steps = [{
            "id": "s1", "kind": "run_enricher",
            "enricher": "individual_to_tps", "node_uuid": RACHEAL,
            "title": "Enrich Racheal Kimberling — people search",
            "detail": "",
        }]
        executed = [{
            "enricher": "individual_to_tps",
            "target_uuid": RACHEAL,
        }]
        actionable, settled = CT.annotate_advisory_steps(
            steps, executed, {}
        )
        self.assertEqual(actionable, [])
        self.assertEqual(len(settled), 1)


class TpsPoolingTests(unittest.TestCase):
    """TPS lookup searches surname variants and pools."""

    def _client(self, by_name: Dict[str, list]):
        client = TPS.TruePeopleSearch.__new__(TPS.TruePeopleSearch)
        client._cdp_browser = object()
        calls: List[str] = []

        def fake_search(name, citystatezip=None):
            calls.append(name)
            return TPS.SearchOutcome(
                tool_name="tps", query_name=name,
                query_location=citystatezip,
                search_url="https://tps.example/s",
                http_status=200,
                candidates=list(by_name.get(name, [])),
            )

        client.search = fake_search
        return client, calls

    def _cand(self, name, age=40, city="Terre Haute", state="IN",
              url="https://tps.example/p/1"):
        return TPS.Candidate(
            name=name, age=age, current_city=city, current_state=state,
            prior_locations=[], relatives_preview=[], detail_url=url,
        )

    def test_variant_search_finds_what_primary_missed(self) -> None:
        client, calls = self._client({
            "Racheal Kimberling": [],
            "Racheal Strickland": [self._cand("Racheal Strickland")],
        })
        attached = {}

        def fake_attach(outcome, selected, *, subject_name,
                        searched_location=None):
            attached["selected"] = selected
            outcome.person = {
                "name": "Racheal Strickland", "age": 40,
                "aliases": [],
                "current_address": {
                    "street": "1 Main St", "city": "Terre Haute",
                    "state": "IN", "zip": "47801",
                },
                "previous_addresses": [], "phones": [], "emails": [],
                "possible_relatives": [], "possible_associates": [],
            }
            outcome.match_status = "selected"
            outcome.match_found = True

        client._attach_detail = fake_attach
        outcome = client.lookup(
            "Racheal Kimberling",
            citystatezip="Terre Haute, IN",
            auto_select_best=True,
            subject_facts={
                "first": "Racheal", "last": "Kimberling",
                "cities": ["Terre Haute"], "states": ["IN"],
                "name_variants": [STRICKLAND],
            },
        )
        self.assertEqual(
            calls, ["Racheal Kimberling", "Racheal Strickland"]
        )
        self.assertEqual(
            [s["surname"] for s in outcome.searched_names],
            ["Kimberling", "Strickland"],
        )
        self.assertTrue(outcome.match_found)
        verdict = outcome.verification["chosen_verdict"]
        self.assertEqual(
            verdict["matched_variant"]["surname"], "Strickland"
        )
        self.assertEqual(
            attached["selected"].searched_surname, "Strickland"
        )

    def test_same_record_deduped_across_surnames(self) -> None:
        client, _calls = self._client({
            "Racheal Kimberling": [self._cand("Racheal Strickland")],
            "Racheal Strickland": [self._cand("Racheal Strickland")],
        })
        outcome = client.lookup(
            "Racheal Kimberling",
            citystatezip="Terre Haute, IN",
            list_only=True,
            subject_facts={
                "first": "Racheal", "last": "Kimberling",
                "cities": ["Terre Haute"], "states": ["IN"],
                "name_variants": [STRICKLAND],
            },
        )
        self.assertEqual(len(outcome.candidates), 1)
        self.assertEqual(
            outcome.candidates[0].also_found_via, ["Strickland"]
        )


if __name__ == "__main__":
    unittest.main()
