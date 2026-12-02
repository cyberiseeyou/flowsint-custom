"""Anchored-gate regression tests (Farrah Johnson wrong-match, 2026-12-02).

Mat seeded Farrah L Johnson (1007 Gilbert Ave, Terre Haute IN;
previously Destin FL; ~50; Fantastic Sams Terre Haute 2006-2011).
TPS matched Farrah E (Lott) Johnson of Madison WI and the old
gate verified her on name+age. These tests pin the hardened
gate: middle-initial conflict hard-rejects, state mismatch with
address history hard-rejects, alias agreement never overrides a
middle conflict, strong seed anchors demand a strong match, and
the correct Farrah L verifies on street/prior-city/employment.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scrapers"))
sys.path.insert(0, str(ROOT / "enrichers"))

import person_verification as pv  # noqa: E402


def farrah_facts() -> pv.SubjectFacts:
    """Mat's seed anchors for Farrah L Johnson."""
    return pv.SubjectFacts.from_dict({
        "first": "Farrah",
        "last": "Johnson",
        "anchors": {
            "middle_names": ["L"],
            "age": 50,
            "addresses": [{
                "street": "1007 Gilbert Ave",
                "city": "Terre Haute",
                "state": "IN",
                "zip": "47807",
                "kind": "last_known",
            }],
            "prior_cities": [{"city": "Destin", "state": "FL"}],
            "employment": [{
                "employer": "Fantastic Sams Cut and Color",
                "city": "Terre Haute",
                "period": "2006-01 to 2011-06",
            }],
            "descriptors": {
                "sex": "female", "height": "5'4\"", "weight": "120 lbs",
                "ethnicity": "white",
            },
        },
    })


def farrah_e_candidate() -> dict:
    """The wrong TPS match: Farrah E (Lott) Johnson, Madison WI."""
    return {
        "name": "Farrah E Johnson",
        "aliases": ["Farrah E Lott", "Farrah L Johnson"],
        "age": 49,
        "birth_year": 1977,
        "birth_month": 1,
        "cities": ["Madison", "Milwaukee"],
        "states": ["WI"],
        "places": [
            {"city": "Madison", "state": "WI"},
            {"city": "Milwaukee", "state": "WI"},
        ],
        "addresses": [{
            "street": "609 N Midvale Blvd #1",
            "city": "Madison", "state": "WI", "zip": "53705",
        }],
        "phones": ["608-555-0100"],
        "emails": ["farrah.lott@example.com"],
        "sex": "female",
    }


def farrah_l_candidate() -> dict:
    """A correct Farrah L Johnson profile."""
    return {
        "name": "Farrah L Johnson",
        "age": 50,
        "cities": ["Terre Haute", "Destin"],
        "states": ["IN", "FL"],
        "places": [
            {"city": "Terre Haute", "state": "IN"},
            {"city": "Destin", "state": "FL"},
        ],
        "addresses": [{
            "street": "1007 Gilbert Ave",
            "city": "Terre Haute", "state": "IN", "zip": "47807",
        }],
        "employment": [{"employer": "Fantastic Sams"}],
        "sex": "female",
    }


class FarrahGateTests(unittest.TestCase):
    def test_farrah_e_rejected_middle_and_state(self) -> None:
        verdict = pv.verify_candidate(farrah_facts(), farrah_e_candidate())
        self.assertFalse(verdict["verified"])
        self.assertIn("middle_name_conflict", verdict["rejects"])
        self.assertIn("state_mismatch_no_overlap", verdict["rejects"])
        contradicted = {c["anchor"] for c in verdict["anchors_contradicted"]}
        self.assertIn("middle_name", contradicted)
        self.assertIn("place", contradicted)

    def test_alias_does_not_override_middle_conflict(self) -> None:
        # The wrong candidate's alias list contains the subject's
        # exact name; that must not rescue her.
        cand = farrah_e_candidate()
        verdict = pv.verify_candidate(farrah_facts(), cand)
        self.assertEqual(verdict["name_agreement"], "none")
        agreement = pv.name_agreement(
            ["Farrah L Johnson"], ["Farrah E Johnson", "Farrah L Johnson"]
        )
        self.assertEqual(agreement, "none")

    def test_correct_farrah_l_verifies_strong(self) -> None:
        verdict = pv.verify_candidate(farrah_facts(), farrah_l_candidate())
        self.assertTrue(verdict["verified"], verdict["reasons"])
        self.assertEqual(verdict["name_agreement"], "exact")
        self.assertEqual(verdict["tier"], "strong")
        matched = {m["anchor"] for m in verdict["anchors_matched"]}
        self.assertIn("street_address", matched)
        self.assertIn("prior_city", matched)
        self.assertIn("employment", matched)
        self.assertEqual(verdict["rejects"], [])

    def test_age_only_farrah_is_lead_not_verified(self) -> None:
        # Name + agreeing age + sex, nothing else: lead only.
        verdict = pv.verify_candidate(farrah_facts(), {
            "name": "Farrah Johnson", "age": 49, "sex": "female",
        })
        self.assertFalse(verdict["verified"])
        self.assertEqual(verdict["rejects"], [])
        self.assertIn("street_address", verdict["anchors_unchecked"])
        self.assertIn("employment", verdict["anchors_unchecked"])

    def test_selection_picks_farrah_l_over_farrah_e(self) -> None:
        selection = pv.select_verified(
            farrah_facts(), [farrah_e_candidate(), farrah_l_candidate()]
        )
        self.assertEqual(selection["chosen_index"], 1)
        self.assertFalse(selection["ambiguous"])

    def test_state_mismatch_without_history_blocks(self) -> None:
        # Single current place, no history: soft contradiction,
        # still never verifies on weak corroboration.
        verdict = pv.verify_candidate(farrah_facts(), {
            "name": "Farrah L Johnson", "age": 50,
            "places": [{"city": "Madison", "state": "WI"}],
            "sex": "female",
        })
        self.assertFalse(verdict["verified"])
        self.assertIn("state_mismatch_unconfirmed", verdict["contradictions"])
        self.assertNotIn("state_mismatch_no_overlap", verdict["rejects"])

    def test_middle_full_name_compatible_with_initial(self) -> None:
        verdict = pv.verify_candidate(farrah_facts(), {
            "name": "Farrah Lynn Johnson",
            "addresses": [{
                "street": "1007 Gilbert Ave",
                "city": "Terre Haute", "state": "IN",
            }],
        })
        self.assertTrue(verdict["verified"], verdict["reasons"])
        self.assertEqual(verdict["name_agreement"], "exact")

    def test_exclusion_blocks_farrah_e(self) -> None:
        facts = farrah_facts()
        facts.exclusions = [pv.exclusion_fingerprint(
            "Farrah E Johnson", birth_year=1977, birth_month=1,
            city="Madison", state="WI",
            reason="wrong match — not Farrah L Johnson of Terre Haute",
        )]
        verdict = pv.verify_candidate(facts, farrah_e_candidate())
        self.assertFalse(verdict["verified"])
        self.assertIn("excluded_by_investigator", verdict["rejects"])
        # The real Farrah L is not blocked by the exclusion.
        verdict_l = pv.verify_candidate(facts, farrah_l_candidate())
        self.assertTrue(verdict_l["verified"], verdict_l["reasons"])

    def test_exclusion_needs_discriminator_beyond_name(self) -> None:
        facts = farrah_facts()
        facts.exclusions = [pv.exclusion_fingerprint(
            "Farrah E Johnson", birth_year=1977, state="WI",
        )]
        # Same first+last, no middle/birth/state data: not
        # excluded on name alone.
        verdict = pv.verify_candidate(facts, {"name": "Farrah Johnson"})
        self.assertNotIn("excluded_by_investigator", verdict["rejects"])
        # The matching middle initial IS a discriminator.
        verdict_e = pv.verify_candidate(facts, {"name": "Farrah E Johnson"})
        self.assertIn("excluded_by_investigator", verdict_e["rejects"])


class SeedAnchorsTests(unittest.TestCase):
    def test_seed_anchors_from_seed_anchors_prop(self) -> None:
        node = {"nodeProperties": {
            "full_name": "Farrah L Johnson",
            "seed_anchors": (
                '{"middle_names": ["L"], "age": 50,'
                ' "addresses": [{"street": "1007 Gilbert Ave",'
                ' "city": "Terre Haute", "state": "IN", "zip": "47807"}],'
                ' "prior_cities": [{"city": "Destin", "state": "FL"}],'
                ' "employment": [{"employer": "Fantastic Sams"}],'
                ' "descriptors": {"sex": "female"}}'
            ),
        }}
        anchors = pv.seed_anchors(node)
        self.assertEqual(anchors["middle_names"], ["L"])
        self.assertEqual(anchors["addresses"][0]["street"], "1007 Gilbert Ave")
        self.assertEqual(anchors["prior_cities"][0]["city"], "Destin")
        facts = pv.SubjectFacts.from_dict(anchors)
        self.assertTrue(facts.has_strong_anchors())
        self.assertEqual(facts.seed_states(), {"in", "fl"})

    def test_seed_anchors_falls_back_to_structured_fields(self) -> None:
        node = {"nodeProperties": {
            "full_name": "Farrah L Johnson",
            "middle_name": "L",
            "current_address": "1007 Gilbert Ave, Terre Haute, IN 47807",
            "age": 50,
        }}
        anchors = pv.seed_anchors(node)
        self.assertEqual(anchors["middle_names"], ["L"])
        self.assertEqual(anchors["addresses"][0]["street"], "1007 Gilbert Ave")
        self.assertEqual(anchors["addresses"][0]["state"], "IN")

    def test_seed_anchors_ignores_investigator_notes_prose(self) -> None:
        node = {"nodeProperties": {
            "full_name": "Farrah L Johnson",
            "investigator_notes": "Lived at 1007 Gilbert Ave, worked at Fantastic Sams",
        }}
        anchors = pv.seed_anchors(node)
        self.assertEqual(anchors["addresses"], [])
        self.assertEqual(anchors["employment"], [])


if __name__ == "__main__":
    unittest.main()
