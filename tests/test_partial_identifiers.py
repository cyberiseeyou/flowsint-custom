"""Partial (masked) identifier tests.

Covers the shared partial_identifiers module (parsing, consistency
checks, corroboration tiers, accumulation, completion), its
integration into entity resolution (masked corroboration as a
merge signal below exact-identifier strength, birth-conflict gate
interaction, merge-time partial union), and the people-search
scraper scoring boost.

Run: python3 -m unittest tests.test_partial_identifiers
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scrapers"))

import entity_resolution as er  # noqa: E402
import partial_identifiers as pi  # noqa: E402


def person(**kw: Any) -> Dict[str, Any]:
    """Build an Individual property dict for ER scoring."""
    base: Dict[str, Any] = {
        "full_name": "", "first_name": "", "middle_name": "",
        "last_name": "", "birth_date": "", "age": None,
        "phones": [], "emails": [], "addresses": [], "aliases": [],
    }
    base.update(kw)
    return base


def partial_prop(raw: str) -> str:
    """JSON prop value holding one parsed phone partial."""
    return json.dumps([pi.parse_partial_phone(raw)])


class TestParsePhone(unittest.TestCase):
    """Masked phone parsing across source shapes."""

    def test_prefix_forms(self) -> None:
        for raw in ("812-297-", "(812) 297-", "812-297"):
            parsed = pi.parse_partial_phone(raw)
            self.assertIsNotNone(parsed, raw)
            self.assertEqual(parsed["pattern"], "812297????")
            self.assertEqual(parsed["area"], "812")
            self.assertEqual(parsed["exchange"], "297")
            self.assertEqual(parsed["last4"], "")
            self.assertEqual(parsed["visible_digits"], 6)
            self.assertFalse(parsed["complete"])

    def test_last4_mask(self) -> None:
        parsed = pi.parse_partial_phone("***-***-8184")
        self.assertEqual(parsed["pattern"], "??????8184")
        self.assertEqual(parsed["last4"], "8184")
        self.assertEqual(parsed["visible_digits"], 4)

    def test_area_and_last4(self) -> None:
        parsed = pi.parse_partial_phone("812-•••-8184")
        self.assertEqual(parsed["pattern"], "812???8184")
        self.assertEqual(parsed["visible_digits"], 7)

    def test_full_number(self) -> None:
        parsed = pi.parse_partial_phone("(812) 297-8184")
        self.assertTrue(parsed["complete"])
        self.assertEqual(parsed["pattern"], "8122978184")

    def test_country_code(self) -> None:
        parsed = pi.parse_partial_phone("+1 812-297-****")
        self.assertEqual(parsed["pattern"], "812297????")

    def test_junk_rejected(self) -> None:
        for raw in ("", "no digits", "********", None):
            self.assertIsNone(pi.parse_partial_phone(raw), repr(raw))


class TestPhoneCheck(unittest.TestCase):
    """Partial-vs-full consistency and strength tiers."""

    def test_prefix_consistent_weak(self) -> None:
        check = pi.phone_partial_check(
            pi.parse_partial_phone("812-297-"), "8122978184"
        )
        self.assertEqual(check["verdict"], "consistent")
        self.assertEqual(check["strength"], "weak")

    def test_area_last4_consistent_strong(self) -> None:
        check = pi.phone_partial_check(
            pi.parse_partial_phone("812-•••-8184"), "8122978184"
        )
        self.assertEqual(check["verdict"], "consistent")
        self.assertEqual(check["strength"], "strong")

    def test_inconsistent(self) -> None:
        check = pi.phone_partial_check(
            pi.parse_partial_phone("812-297-"), "8125558184"
        )
        self.assertEqual(check["verdict"], "inconsistent")

    def test_insufficient_visible(self) -> None:
        check = pi.phone_partial_check(
            pi.parse_partial_phone("812-***-****"), "8122978184"
        )
        self.assertEqual(check["verdict"], "insufficient")

    def test_partials_agree_and_merge(self) -> None:
        check = pi.phone_partials_check(
            pi.parse_partial_phone("812-297-"),
            pi.parse_partial_phone("***-***-8184"),
        )
        # No overlapping visible positions: jointly complete but
        # unproven to be the same line.
        self.assertEqual(check["merged_pattern"], "8122978184")
        self.assertEqual(check["verdict"], "insufficient")

    def test_partials_overlap_agree(self) -> None:
        check = pi.phone_partials_check(
            pi.parse_partial_phone("812-297-"),
            pi.parse_partial_phone("812-•••-8184"),
        )
        self.assertEqual(check["verdict"], "consistent")
        self.assertEqual(check["strength"], "strong")

    def test_partials_conflict(self) -> None:
        check = pi.phone_partials_check(
            pi.parse_partial_phone("812-297-"),
            pi.parse_partial_phone("812-555-"),
        )
        self.assertEqual(check["verdict"], "inconsistent")


class TestEmail(unittest.TestCase):
    """Masked email parsing and checks."""

    def test_first_letter(self) -> None:
        parsed = pi.parse_partial_email("m@yahoo.com")
        self.assertEqual(parsed["local_prefix"], "m")
        self.assertEqual(parsed["domain"], "yahoo.com")
        self.assertFalse(parsed["complete"])
        check = pi.email_partial_check(parsed, "mathewconder3@yahoo.com")
        self.assertEqual(check["verdict"], "consistent")
        self.assertEqual(check["strength"], "weak")

    def test_prefix_and_suffix(self) -> None:
        parsed = pi.parse_partial_email("ma***r3@yahoo.com")
        self.assertEqual(parsed["local_prefix"], "ma")
        self.assertEqual(parsed["local_suffix"], "r3")
        check = pi.email_partial_check(parsed, "mathewconder3@yahoo.com")
        self.assertEqual(check["verdict"], "consistent")
        self.assertEqual(check["strength"], "strong")

    def test_wrong_domain_inconsistent(self) -> None:
        check = pi.email_partial_check(
            pi.parse_partial_email("m@yahoo.com"), "mathewconder3@gmail.com"
        )
        self.assertEqual(check["verdict"], "inconsistent")

    def test_domain_only_insufficient(self) -> None:
        check = pi.email_partial_check(
            pi.parse_partial_email("***@yahoo.com"), "mathewconder3@yahoo.com"
        )
        self.assertEqual(check["verdict"], "insufficient")

    def test_full_email_complete(self) -> None:
        parsed = pi.parse_partial_email("mathewconder3@yahoo.com")
        self.assertTrue(parsed["complete"])


class TestCorroborate(unittest.TestCase):
    """Corroboration tiers: strong, weak, conflict, none."""

    def test_two_weak_make_strong(self) -> None:
        result = pi.corroborate(
            [pi.parse_partial_phone("812-297-")],
            [pi.parse_partial_email("m@yahoo.com")],
            ["8122978184"],
            ["mathewconder3@yahoo.com"],
        )
        self.assertEqual(result["tier"], "strong")
        self.assertEqual(len(result["evidence"]), 2)

    def test_single_weak(self) -> None:
        result = pi.corroborate(
            [pi.parse_partial_phone("812-297-")], [], ["8122978184"], []
        )
        self.assertEqual(result["tier"], "weak")

    def test_same_area_conflict(self) -> None:
        result = pi.corroborate(
            [pi.parse_partial_phone("812-555-")], [], ["8122978184"], []
        )
        self.assertEqual(result["tier"], "conflict")
        self.assertTrue(result["conflicts"])

    def test_other_area_no_conflict(self) -> None:
        # A mask in a different area code is simply another line the
        # subject may hold — no corroboration, no conflict.
        result = pi.corroborate(
            [pi.parse_partial_phone("317-555-")], [], ["8122978184"], []
        )
        self.assertEqual(result["tier"], "none")

    def test_no_knowns_none(self) -> None:
        result = pi.corroborate(
            [pi.parse_partial_phone("812-297-")], [], [], []
        )
        self.assertEqual(result["tier"], "none")


class TestMergeAndComplete(unittest.TestCase):
    """Accumulation across sources and completion by full values."""

    def test_accumulation_assembles(self) -> None:
        merged = pi.merge_phone_partials(
            [pi.parse_partial_phone("812-297-")],
            [pi.parse_partial_phone("***-***-8184")],
            "thatsthem", "2026-12-01T00:00:00+00:00",
        )
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["pattern"], "8122978184")
        self.assertTrue(merged[0]["complete"])
        self.assertTrue(merged[0]["assembled"])

    def test_conflicting_masks_stay_separate(self) -> None:
        merged = pi.merge_phone_partials(
            [pi.parse_partial_phone("812-297-")],
            [pi.parse_partial_phone("812-555-")],
            "anywho", "2026-12-01T00:00:00+00:00",
        )
        self.assertEqual(len(merged), 2)

    def test_sources_union(self) -> None:
        merged = pi.merge_phone_partials(
            [dict(pi.parse_partial_phone("812-297-"), sources=["thatsthem"])],
            [pi.parse_partial_phone("812-297-")],
            "anywho", "2026-12-01T00:00:00+00:00",
        )
        self.assertEqual(merged[0]["sources"], ["thatsthem", "anywho"])

    def test_completion_record(self) -> None:
        record = pi.complete_phone_partial(
            pi.parse_partial_phone("812-297-"), "(812) 297-8184", "tps"
        )
        self.assertIsNotNone(record)
        self.assertEqual(record["full"], "8122978184")
        self.assertEqual(record["completed_by_source"], "tps")
        self.assertIsNone(pi.complete_phone_partial(
            pi.parse_partial_phone("812-297-"), "8125558184", "tps"
        ))

    def test_email_upgrade(self) -> None:
        merged = pi.merge_email_partials(
            [pi.parse_partial_email("m@yahoo.com")],
            [pi.parse_partial_email("ma***@yahoo.com")],
            "anywho", "2026-12-01T00:00:00+00:00",
        )
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["local_prefix"], "ma")


class TestPropsRoundTrip(unittest.TestCase):
    """Reading partials back from node props (canonical + legacy)."""

    def test_canonical_json(self) -> None:
        props = {"partial_phones": partial_prop("812-297-")}
        phones, _ = pi.partials_from_props(props)
        self.assertEqual(phones[0]["pattern"], "812297????")

    def test_legacy_raws(self) -> None:
        props = {
            "phone_prefixes_partial": ["(812) 297-"],
            "masked_emails_partial": [{"masked": "m@yahoo.com"}],
        }
        phones, emails = pi.partials_from_props(props)
        self.assertEqual(phones[0]["pattern"], "812297????")
        self.assertEqual(emails[0]["domain"], "yahoo.com")


class TestEntityResolution(unittest.TestCase):
    """Masked corroboration as a merge signal in score_pair."""

    def test_name_plus_strong_partial_merges(self) -> None:
        a = person(
            full_name="Mathew Conder", first_name="Mathew",
            last_name="Conder", phones=["8122978184"],
        )
        b = person(
            full_name="Mathew Conder", first_name="Mathew",
            last_name="Conder",
            partial_phones=partial_prop("812-•••-8184"),
        )
        result = er.score_pair(a, b)
        self.assertEqual(result["verdict"], "merge")
        self.assertIn("partial_identifier", result["matched_fields"])
        self.assertLess(result["confidence"], 0.93)

    def test_name_plus_weak_partial_reviews(self) -> None:
        a = person(
            full_name="Mathew Conder", first_name="Mathew",
            last_name="Conder", phones=["8122978184"],
        )
        b = person(
            full_name="Mathew Conder", first_name="Mathew",
            last_name="Conder", partial_phones=partial_prop("812-297-"),
        )
        result = er.score_pair(a, b)
        self.assertEqual(result["verdict"], "review")
        self.assertIn("partial_identifier", result["matched_fields"])

    def test_two_weak_partials_merge(self) -> None:
        a = person(
            full_name="Mathew Conder", first_name="Mathew",
            last_name="Conder", phones=["8122978184"],
            emails=["mathewconder3@yahoo.com"],
        )
        b = person(
            full_name="Mathew Conder", first_name="Mathew",
            last_name="Conder",
            partial_phones=partial_prop("812-297-"),
            partial_emails=json.dumps([pi.parse_partial_email("m@yahoo.com")]),
        )
        self.assertEqual(er.score_pair(a, b)["verdict"], "merge")

    def test_partial_conflict_reviews_with_evidence(self) -> None:
        a = person(
            full_name="Mathew Conder", first_name="Mathew",
            last_name="Conder", phones=["8122978184"],
        )
        b = person(
            full_name="Mathew Conder", first_name="Mathew",
            last_name="Conder", partial_phones=partial_prop("812-555-"),
        )
        result = er.score_pair(a, b)
        self.assertEqual(result["verdict"], "review")
        conflicting = result["conflicting_identifiers"]
        self.assertTrue(
            any(e.get("field") == "partial_identifier" for e in conflicting)
        )

    def test_birth_conflict_gate_weighs_partial(self) -> None:
        a = person(
            full_name="Mathew Conder", first_name="Mathew",
            last_name="Conder", birth_date="1991-10",
            phones=["8122978184"],
        )
        b = person(
            full_name="Mathew Conder", first_name="Mathew",
            last_name="Conder", birth_date="1992-03",
            partial_phones=partial_prop("812-•••-8184"),
        )
        result = er.score_pair(a, b)
        # Gate: never merge across a birth conflict; partial
        # corroboration keeps it at review instead of distinct.
        self.assertEqual(result["verdict"], "review")

    def test_no_name_birth_plus_partial_reviews_not_merges(self) -> None:
        a = person(
            full_name="Mathew Conder", first_name="Mathew",
            last_name="Conder", birth_date="1991-10",
            phones=["8122978184"],
        )
        b = person(
            full_name="Michael Conder", first_name="Michael",
            last_name="Conder", birth_date="1991-10",
            partial_phones=partial_prop("812-•••-8184"),
        )
        self.assertEqual(er.score_pair(a, b)["verdict"], "review")

    def test_structured_identifiers_carry_partial_evidence(self) -> None:
        a = person(
            full_name="Mathew Conder", first_name="Mathew",
            last_name="Conder", phones=["8122978184"],
        )
        b = person(
            full_name="Mathew Conder", first_name="Mathew",
            last_name="Conder", partial_phones=partial_prop("812-297-"),
        )
        result = er.score_pair(a, b)
        matching = result["matching_identifiers"]
        entry = next(
            e for e in matching if e.get("field") == "partial_identifier"
        )
        self.assertEqual(entry["tier"], "weak")
        self.assertTrue(entry["evidence"])

    def test_merge_properties_unions_partials(self) -> None:
        canonical = person(
            full_name="Mathew Conder",
            partial_phones=partial_prop("812-297-"),
        )
        duplicate = person(
            full_name="Mathew Conder",
            partial_phones=partial_prop("***-***-8184"),
        )
        merged, changed = er.merge_properties(canonical, duplicate)
        self.assertIn("partial_phones", changed)
        partials = json.loads(merged["partial_phones"])
        self.assertEqual(partials[0]["pattern"], "8122978184")


class TestScraperScoring(unittest.TestCase):
    """People-search candidate scoring partially verifies via masks."""

    def test_thatsthem_boost(self) -> None:
        import thatsthem

        cand = {
            "name": "Mathew Conder", "aliases": [], "birth_year": None,
            "age": None, "city": "Terre Haute", "state": "IN",
            "previous_addresses": [],
            "partial_phones": [pi.parse_partial_phone("812-297-")],
            "partial_emails": [pi.parse_partial_email("m@yahoo.com")],
        }
        base = thatsthem.score_candidate(
            dict(cand), "Mathew", "Conder", city="Terre Haute", state="IN"
        )
        boosted = thatsthem.score_candidate(
            dict(cand), "Mathew", "Conder", city="Terre Haute", state="IN",
            known_phones=["8122978184"],
            known_emails=["mathewconder3@yahoo.com"],
        )
        self.assertGreater(boosted, base)
        self.assertEqual(
            cand.get("partial_corroboration", {}).get("tier"), None
        )

    def test_anywho_boost(self) -> None:
        import anywho

        cand = {
            "name": "Mathew Conder", "aliases": [], "age": None,
            "lives_in": {"city": "Terre Haute", "state": "IN"},
            "previous": [],
            "partial_phones": [pi.parse_partial_phone("(812) 297-")],
        }
        base = anywho.score_candidate(
            dict(cand), "Mathew", "Conder", city="Terre Haute", state="IN"
        )
        boosted = anywho.score_candidate(
            dict(cand), "Mathew", "Conder", city="Terre Haute", state="IN",
            known_phones=["8122978184"],
        )
        self.assertGreater(boosted, base)


class TestSharedCopies(unittest.TestCase):
    """Host-side and container-side copies must stay identical."""

    def test_copies_match(self) -> None:
        host = (ROOT / "scrapers" / "partial_identifiers.py").read_bytes()
        container = (ROOT / "enrichers" / "partial_identifiers.py").read_bytes()
        self.assertEqual(host, container)


if __name__ == "__main__":
    unittest.main()
