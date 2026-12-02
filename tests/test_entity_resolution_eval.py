"""Synthetic entity-resolution evaluation: FP/FN measurement.

Labeled pairs cover the failure modes that matter for person
resolution: nickname variants, married-name changes, twins, Jr/Sr,
household-shared phones/addresses, same-name strangers, conflicting
births, and missing identifiers.

Acceptance criteria:
- No false auto-merge: a "merge" verdict on a different-person
  pair is a failure (auto-merge must never fuse two real people).
- No missed duplicate: every same-person pair must come back at
  least "review" (strong or review), never "distinct".
- Report precision/recall for the merge tier and review tier.

Run: python3 tests/test_entity_resolution_eval.py
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scrapers"))

import entity_resolution as er  # noqa: E402


def person(**kw: Any) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "full_name": "", "first_name": "", "middle_name": "",
        "last_name": "", "birth_date": "", "age": None,
        "phones": [], "emails": [], "addresses": [], "aliases": [],
    }
    base.update(kw)
    return base


# (label_same_person, a, b, description)
PAIRS: List[Tuple[bool, Dict[str, Any], Dict[str, Any], str]] = [
    # --- same person: must reach strong or review ---
    (True,
     person(full_name="James Behnke", first_name="James", last_name="Behnke",
            birth_date="1980-05", phones=["8125550100"]),
     person(full_name="James Behnke", first_name="James", last_name="Behnke",
            birth_date="1980-05", phones=["8125550100"]),
     "exact duplicate"),
    (True,
     person(full_name="Jim Behnke", first_name="Jim", last_name="Behnke",
            birth_date="1980-05"),
     person(full_name="James Behnke", first_name="James", last_name="Behnke",
            birth_date="1980-05"),
     "nickname variant Jim/James with same birth"),
    (True,
     person(full_name="James R Behnke", first_name="James", middle_name="R",
            last_name="Behnke", birth_date="1980-05"),
     person(full_name="James Behnke", first_name="James", last_name="Behnke",
            birth_date="1980-05"),
     "middle name present vs absent"),
    (True,
     person(full_name="Jane Public", first_name="Jane", last_name="Public",
            birth_date="1985-03", emails=["jane@example.com"]),
     person(full_name="Jane Doe", first_name="Jane", last_name="Doe",
            birth_date="1985-03", emails=["jane@example.com"]),
     "married-name change, same birth + email"),
    (True,
     person(full_name="Robert Smith", first_name="Robert", last_name="Smith",
            phones=["8125550111"], addresses=["1 Main St"]),
     person(full_name="Bob Smith", first_name="Bob", last_name="Smith",
            phones=["8125550111"], addresses=["1 Main St"]),
     "nickname Bob/Robert, same phone + address, no birth"),
    (True,
     person(full_name="Katherine Jones", first_name="Katherine",
            last_name="Jones", birth_date="1990-11"),
     person(full_name="Kate Jones", first_name="Kate", last_name="Jones",
            birth_date="1990-11"),
     "nickname Kate/Katherine with same birth"),
    (True,
     person(full_name="Mathew Conder", first_name="Mathew", last_name="Conder",
            birth_date="1991-10", phones=["8125550123"]),
     person(full_name="Mat Conder", first_name="Mat", last_name="Conder",
            birth_date="1991-10", phones=["8125550123"]),
     "short form Mat/Mathew"),
    (True,
     person(full_name="Susan Lee", first_name="Susan", last_name="Lee",
            age=52, addresses=["44 Oak Ave"]),
     person(full_name="Susan Lee", first_name="Susan", last_name="Lee",
            age=52, addresses=["44 Oak Ave"], phones=["8125550133"]),
     "same name/age/address, one has extra phone"),
    # --- different people: must never be strong ---
    (False,
     person(full_name="James Behnke", first_name="James", last_name="Behnke",
            birth_date="1980-05"),
     person(full_name="James Behnke", first_name="James", last_name="Behnke",
            birth_date="1955-02"),
     "Jr/Sr: same name, different birth"),
    (False,
     person(full_name="John Public", first_name="John", last_name="Public",
            birth_date="1985-03", phones=["8125550100"],
            addresses=["1 Main St"]),
     person(full_name="Jane Public", first_name="Jane", last_name="Public",
            birth_date="1985-03", phones=["8125550100"],
            addresses=["1 Main St"]),
     "twins sharing household phone/address/birth month"),
    (False,
     person(full_name="John Public", first_name="John", last_name="Public",
            birth_date="1980-01", phones=["8125550100"],
            addresses=["1 Main St"]),
     person(full_name="Jane Public", first_name="Jane", last_name="Public",
            birth_date="1985-03", phones=["8125550100"],
            addresses=["1 Main St"]),
     "spouses sharing phone/address"),
    (False,
     person(full_name="Michael Conder", first_name="Michael", last_name="Conder",
            birth_date="1990-06"),
     person(full_name="Mathew Conder", first_name="Mathew", last_name="Conder",
            birth_date="1991-10"),
     "siblings, similar names, different birth"),
    (False,
     person(full_name="David Smith", first_name="David", last_name="Smith",
            birth_date="1975-04", addresses=["9 Elm St"]),
     person(full_name="David Smith", first_name="David", last_name="Smith",
            birth_date="1988-09", addresses=["77 Pine Rd"]),
     "same-name strangers"),
    (False,
     person(full_name="James Behnke", first_name="James", last_name="Behnke",
            birth_date="1980-05", phones=["8125550100"]),
     person(full_name="James Behnke", first_name="James", last_name="Behnke",
            birth_date="1980-06", phones=["8125550100"]),
     "same name+phone, conflicting birth month"),
    (False,
     person(full_name="Robert Smith", first_name="Robert", last_name="Smith",
            birth_date="1960-01", addresses=["1 Main St"]),
     person(full_name="Robert Smith Jr", first_name="Robert", last_name="Smith",
            birth_date="1992-07", addresses=["1 Main St"]),
     "father/son at same address"),
    (False,
     person(full_name="Ann Lee", first_name="Ann", last_name="Lee",
            emails=["family@example.com"], addresses=["5 Birch Ln"]),
     person(full_name="Ben Lee", first_name="Ben", last_name="Lee",
            emails=["family@example.com"], addresses=["5 Birch Ln"]),
     "siblings sharing family email/address"),
]


class EntityResolutionEvalTests(unittest.TestCase):
    def test_no_false_auto_merge_and_no_missed_duplicate(self) -> None:
        strong_tp = strong_fp = strong_fn = 0
        review_or_better_tp = review_or_better_fn = 0
        failures: List[str] = []
        for same, a, b, desc in PAIRS:
            result = er.score_pair(a, b)
            verdict = result.get("verdict", "")
            if same and verdict == "merge":
                strong_tp += 1
            if not same and verdict == "merge":
                strong_fp += 1
                failures.append(f"FALSE AUTO-MERGE: {desc} -> {result}")
            if same and verdict != "merge":
                strong_fn += 1
            if same and verdict in ("merge", "review"):
                review_or_better_tp += 1
            if same and verdict not in ("merge", "review"):
                review_or_better_fn += 1
                failures.append(f"MISSED DUPLICATE: {desc} -> {result}")
        total_same = sum(1 for s, *_ in PAIRS if s)
        precision = strong_tp / (strong_tp + strong_fp) if (strong_tp + strong_fp) else 1.0
        recall_strong = strong_tp / total_same if total_same else 1.0
        recall_review = review_or_better_tp / total_same if total_same else 1.0
        print(
            f"\nER eval over {len(PAIRS)} pairs ({total_same} same-person): "
            f"merge precision={precision:.2f} merge recall={recall_strong:.2f} "
            f"review-tier recall={recall_review:.2f} "
            f"(merge TP={strong_tp} FP={strong_fp} FN={strong_fn}; "
            f"missed entirely={review_or_better_fn})"
        )
        self.assertEqual(failures, [], "\n".join(failures))
        self.assertEqual(strong_fp, 0)
        self.assertEqual(review_or_better_fn, 0)

    def test_legal_name_match_is_strong_agreement(self) -> None:
        # Display names differ (preferred vs court name) but the
        # court-sourced legal name matches: strong name agreement.
        a = person(
            full_name="Kenny Ingram", first_name="Kenny",
            last_name="Ingram", birth_date="1991-08",
            phones=["8125550100"],
        )
        b = person(
            full_name="Kenneth R Ingram", first_name="Kenneth",
            last_name="Ingram", birth_date="1991-08",
            legal_name="Kenneth Robert Ingram",
            legal_name_source="mycase",
        )
        result = er.score_pair(a, b)
        self.assertIn(result["verdict"], ("merge", "review"))
        self.assertNotEqual(result["verdict"], "distinct")

    def test_structured_identifiers_reported(self) -> None:
        a = person(full_name="James Behnke", first_name="James",
                   last_name="Behnke", birth_date="1980-05",
                   phones=["8125550100"])
        b = person(full_name="Jim Behnke", first_name="Jim",
                   last_name="Behnke", birth_date="1980-05",
                   phones=["8125550100"])
        result = er.score_pair(a, b)
        self.assertIn("matching_identifiers", result)
        self.assertIn("conflicting_identifiers", result)
        self.assertTrue(result["matching_identifiers"])

    def test_conflicting_birth_blocks_merge(self) -> None:
        a = person(full_name="James Behnke", first_name="James",
                   last_name="Behnke", birth_date="1980-05")
        b = person(full_name="James Behnke", first_name="James",
                   last_name="Behnke", birth_date="1955-02")
        result = er.score_pair(a, b)
        self.assertNotEqual(result.get("verdict"), "merge")
        self.assertTrue(
            any(
                c.get("field") == "birth_date"
                for c in result.get("conflicting_identifiers", [])
            ),
            f"birth conflict not reported: {result}",
        )

    def test_age_agrees_with_birth_year_corroborates(self) -> None:
        # Mat's live case: "Roberta Lee Labaume" (age 57, no
        # DOB) vs "Roberta L Labaume" (born 1969-09). The
        # middle initial expands to Lee, and age 57 reported
        # in 2026 agrees with birth 1969 — a merge candidate,
        # not a shrug.
        a = person(
            full_name="Roberta Lee Labaume", first_name="Roberta",
            last_name="Labaume", age=57,
            collected_at="2026-12-01T00:00:00+00:00",
        )
        b = person(
            full_name="Roberta L Labaume", first_name="Roberta",
            last_name="L Labaume", birth_date="1969-09", age=57,
            collected_at="2026-12-01T00:00:00+00:00",
        )
        result = er.score_pair(a, b)
        self.assertEqual(result["verdict"], "merge", result)
        self.assertTrue(
            any("age 57" in r for r in result["reasons"]), result
        )

    def test_age_birth_disagreement_does_not_corroborate(self) -> None:
        a = person(
            full_name="Roberta Lee Labaume", first_name="Roberta",
            last_name="Labaume", age=40,
            collected_at="2026-12-01T00:00:00+00:00",
        )
        b = person(
            full_name="Roberta L Labaume", first_name="Roberta",
            last_name="L Labaume", birth_date="1969-09",
            collected_at="2026-12-01T00:00:00+00:00",
        )
        result = er.score_pair(a, b)
        self.assertNotEqual(result["verdict"], "merge", result)

    def test_conflicting_middle_initials_not_same_name(self) -> None:
        a = person(
            full_name="James A Smith", first_name="James",
            last_name="Smith", age=40,
            collected_at="2026-12-01T00:00:00+00:00",
        )
        b = person(
            full_name="James B Smith", first_name="James",
            last_name="Smith", birth_date="1986-03",
            collected_at="2026-12-01T00:00:00+00:00",
        )
        result = er.score_pair(a, b)
        # Middles conflict (A vs B), so the full names do not
        # count as the same name; age/birth agreement still
        # surfaces the pair for review rather than dropping it.
        self.assertIn(result["verdict"], ("merge", "review"), result)
        self.assertFalse(
            er._middles_compatible("a", "b")
        )
        self.assertTrue(er._middles_compatible("l", "lee"))


class AuthorizedPairTests(unittest.TestCase):
    """Restricted duplicates resolve into authorized people.

    A related_person node duplicating a family_member must be
    mergeable (the merge removes the duplicate; it does not
    enrich the restricted person), while two restricted nodes
    are never merged with each other.
    """

    def _individual(self, element_id: str, **kw: Any) -> Dict[str, Any]:
        props = person(**kw)
        props["element_id"] = element_id
        props["node_uuid"] = f"uuid-{element_id}"
        props["node_label"] = props["full_name"]
        return props

    def test_restricted_duplicate_of_authorized_is_flagged(self) -> None:
        authorized = self._individual(
            "a1", full_name="Roberta Lee Labaume", age=57,
            collected_at="2026-12-01T00:00:00+00:00",
        )
        restricted = self._individual(
            "b1", full_name="Roberta L Labaume",
            birth_date="1969-09", age=57,
            collected_at="2026-12-01T00:00:00+00:00",
        )
        outcome = er.resolve_individuals(
            [authorized, restricted], use_llm=False,
            authorized_ids={"a1"},
        )
        flagged = outcome["flagged"] + outcome["merges"]
        self.assertEqual(len(flagged), 1, outcome)
        entry = flagged[0]
        self.assertEqual(
            {entry.get("a_id"), entry.get("b_id")} - {None},
            {"a1", "b1"},
        )

    def test_two_restricted_never_merged(self) -> None:
        a = self._individual(
            "a1", full_name="Roberta Lee Labaume", age=57,
            collected_at="2026-12-01T00:00:00+00:00",
        )
        b = self._individual(
            "b1", full_name="Roberta L Labaume",
            birth_date="1969-09", age=57,
            collected_at="2026-12-01T00:00:00+00:00",
        )
        outcome = er.resolve_individuals(
            [a, b], use_llm=False, authorized_ids=set(),
        )
        self.assertEqual(outcome["flagged"], [])
        self.assertEqual(outcome["merges"], [])
        self.assertEqual(outcome["reviewed"], 0)

    def test_authorized_side_is_canonical(self) -> None:
        authorized = self._individual(
            "a1", full_name="Roberta Lee Labaume", age=57,
            collected_at="2026-12-01T00:00:00+00:00",
        )
        restricted = self._individual(
            "b1", full_name="Roberta L Labaume",
            birth_date="1969-09", age=57,
            phones=["8126914605"],
            collected_at="2026-12-01T00:00:00+00:00",
        )
        canon_id, dup_id, _c, _d = er._pick_canonical(
            "b1", "a1", restricted, authorized, {"a1"},
        )
        self.assertEqual(canon_id, "a1")
        self.assertEqual(dup_id, "b1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
