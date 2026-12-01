"""Tests for temporal relevance + reverse-lookup holder discipline.

The Charlene Cosby case (2026-12-01): a phone reverse lookup on the
subject's old number returned its current holder, and the system
imported her entire record (164 edges) as if she were tied to the
subject. These tests pin the fix: shared identifiers only imply a
possible connection when the holdings overlap in time.
"""

from __future__ import annotations

import unittest
from typing import Any, Dict, List

import enricher_harness as harness

HANDLES = harness.install_stubs()

from flowsint_enrichers import temporal_relevance as tr  # noqa: E402
from flowsint_enrichers.osint_common import (  # noqa: E402
    graph_identifier_owners,
    same_person,
    tps_candidate_facts,
)

NOW = tr.month_index(2026, 12)


class ParseMonthTests(unittest.TestCase):
    def test_shapes(self) -> None:
        self.assertEqual(tr.parse_month("Jan 2019"), tr.month_index(2019, 1))
        self.assertEqual(tr.parse_month("January 2019"), tr.month_index(2019, 1))
        self.assertEqual(tr.parse_month("2019-01"), tr.month_index(2019, 1))
        self.assertEqual(tr.parse_month("2019"), tr.month_index(2019, 1))
        self.assertEqual(tr.parse_month("01/2019"), tr.month_index(2019, 1))
        self.assertEqual(tr.parse_month("Mar 5, 2020"), tr.month_index(2020, 3))
        self.assertEqual(tr.parse_month("2020-03-05"), tr.month_index(2020, 3))

    def test_unparseable(self) -> None:
        self.assertIsNone(tr.parse_month(None))
        self.assertIsNone(tr.parse_month(""))
        self.assertIsNone(tr.parse_month("sometime last year"))
        self.assertIsNone(tr.parse_month("2019-13"))

    def test_format_roundtrip(self) -> None:
        self.assertEqual(
            tr.format_month_index(tr.month_index(2020, 3)), "2020-03"
        )
        self.assertIsNone(tr.format_month_index(None))


class PeriodTests(unittest.TestCase):
    def test_tps_reported_period_dict(self) -> None:
        period = tr.period_from_reported(
            {"start": "Jan 2015", "end": "Dec 2020", "raw": "(Jan 2015 - Dec 2020)"}
        )
        self.assertEqual(period.start, tr.month_index(2015, 1))
        self.assertEqual(period.end, tr.month_index(2020, 12))
        self.assertFalse(period.current)

    def test_year_range_end_is_december(self) -> None:
        period = tr.period_from_reported("2019-2023")
        self.assertEqual(period.start, tr.month_index(2019, 1))
        self.assertEqual(period.end, tr.month_index(2023, 12))

    def test_present_is_current(self) -> None:
        period = tr.period_from_reported("Jan 2015 - Present")
        self.assertTrue(period.current)
        self.assertEqual(period.start, tr.month_index(2015, 1))

    def test_overlap_requires_known_bounds(self) -> None:
        known = tr.Period(tr.month_index(2019, 1), tr.month_index(2021, 12))
        unknown = tr.Period()
        self.assertEqual(
            tr.periods_overlap(known, unknown, NOW), tr.VERDICT_UNKNOWN
        )

    def test_disjoint_proven_by_bounds(self) -> None:
        a = tr.Period(tr.month_index(2008, 1), tr.month_index(2012, 12))
        b = tr.Period(tr.month_index(2019, 1), tr.month_index(2021, 12))
        self.assertEqual(tr.periods_overlap(a, b, NOW), tr.VERDICT_NO_OVERLAP)

    def test_intersecting_periods_overlap(self) -> None:
        a = tr.Period(tr.month_index(2019, 1), tr.month_index(2021, 12))
        b = tr.Period(tr.month_index(2020, 6), tr.month_index(2023, 3))
        self.assertEqual(tr.periods_overlap(a, b, NOW), tr.VERDICT_OVERLAP)

    def test_current_period_overlaps_recent(self) -> None:
        current = tr.Period(start=tr.month_index(2024, 1), current=True)
        recent = tr.Period(tr.month_index(2025, 1), tr.month_index(2025, 12))
        self.assertEqual(
            tr.periods_overlap(current, recent, NOW), tr.VERDICT_OVERLAP
        )


class PhoneTenureTests(unittest.TestCase):
    def test_sequential_holders_do_not_overlap(self) -> None:
        verdict, basis = tr.phone_tenure_verdict(
            "2019-05", "Nov 2026", holder_current=True, now_index=NOW
        )
        self.assertEqual(verdict, tr.VERDICT_NO_OVERLAP)
        self.assertIn("changed hands", basis)

    def test_recent_both_sides_overlap(self) -> None:
        verdict, _basis = tr.phone_tenure_verdict(
            "2026-06", "2026-11", holder_current=True, now_index=NOW
        )
        self.assertEqual(verdict, tr.VERDICT_OVERLAP)

    def test_missing_dates_unknown(self) -> None:
        verdict, _basis = tr.phone_tenure_verdict(
            None, "2026-11", holder_current=True, now_index=NOW
        )
        self.assertEqual(verdict, tr.VERDICT_UNKNOWN)

    def test_reported_dates_win_over_current_label(self) -> None:
        # Charlene Cosby case: TPS lists her first ("current") but
        # her last reported association (2021-04) predates the
        # subject's (2025-12) by 56 months: sequential tenure.
        verdict, basis = tr.phone_tenure_verdict(
            "2025-12", "2021-04", holder_current=True, now_index=NOW
        )
        self.assertEqual(verdict, tr.VERDICT_NO_OVERLAP)
        self.assertIn("changed hands", basis)


class ResidenceOverlapTests(unittest.TestCase):
    def test_no_shared_place(self) -> None:
        verdict, basis = tr.residence_overlap_verdict(
            [("Terre Haute, IN", tr.Period(current=True))],
            [("Battle Creek, MI", tr.Period(current=True))],
            NOW,
        )
        self.assertEqual(verdict, tr.VERDICT_NO_OVERLAP)
        self.assertIn("no shared place", basis)

    def test_shared_place_disjoint_periods(self) -> None:
        verdict, _basis = tr.residence_overlap_verdict(
            [("Terre Haute, IN", tr.Period(tr.month_index(2019, 1), tr.month_index(2021, 12)))],
            [("Terre Haute, IN", tr.Period(tr.month_index(2008, 1), tr.month_index(2012, 12)))],
            NOW,
        )
        self.assertEqual(verdict, tr.VERDICT_NO_OVERLAP)

    def test_shared_place_unknown_timing(self) -> None:
        verdict, _basis = tr.residence_overlap_verdict(
            [("Terre Haute, IN", tr.Period(current=True))],
            [("Terre Haute, IN", tr.Period())],
            NOW,
        )
        self.assertEqual(verdict, tr.VERDICT_UNKNOWN)


class HolderVerdictTests(unittest.TestCase):
    def test_direct_evidence_outweighs_timing(self) -> None:
        verdict = tr.holder_verdict(
            tr.VERDICT_NO_OVERLAP, "sequential",
            tr.VERDICT_NO_OVERLAP, "disjoint",
            direct_reasons=["subject named in holder's relatives"],
        )
        self.assertEqual(verdict["verdict"], tr.VERDICT_OVERLAP)

    def test_both_disjoint_is_non_overlapping(self) -> None:
        verdict = tr.holder_verdict(
            tr.VERDICT_NO_OVERLAP, "sequential",
            tr.VERDICT_NO_OVERLAP, "disjoint",
        )
        self.assertEqual(verdict["verdict"], tr.VERDICT_NO_OVERLAP)

    def test_mixed_evidence_is_unknown(self) -> None:
        verdict = tr.holder_verdict(
            tr.VERDICT_NO_OVERLAP, "sequential",
            tr.VERDICT_UNKNOWN, "timing incomplete",
        )
        self.assertEqual(verdict["verdict"], tr.VERDICT_UNKNOWN)


def _owner_facts() -> Dict[str, Any]:
    return {
        "node_id": "1",
        "name": "Kenny Ingram",
        "aliases": ["Kenneth R Ingram"],
        "birth_year": 1991,
        "age": 35,
        "role": "primary_subject",
        "authorized": True,
        "cities": {"Terre Haute, IN"},
        "streets": {"2125 n 26th st"},
        "phones": {"8128414949", "8122293812"},
        "emails": {"ikenneth38@yahoo.com"},
        "relatives": {"bobbie r ingram"},
        "residence_periods": [
            ("Terre Haute, IN", tr.Period(tr.month_index(2019, 1), tr.month_index(2021, 12)))
        ],
        "identifier_last_reported": "2019-05",
    }


class SamePersonTests(unittest.TestCase):
    def test_nickname_plus_city_verifies(self) -> None:
        cand = tps_candidate_facts({
            "name": "Kenneth R Ingram",
            "born": "August 1991",
            "age": 35,
            "current_address": {"street": "2125 N 26th St", "city": "Terre Haute", "state": "IN"},
            "phones": [{"number": "8128414949", "last_reported": "Jun 2024"}],
        })
        verified, reasons = same_person(
            _owner_facts(), cand, exclude_phone_digits="8128414949"
        )
        self.assertTrue(verified, reasons)

    def test_different_holder_rejected(self) -> None:
        cand = tps_candidate_facts({
            "name": "Charlene Cosby",
            "born": "March 1967",
            "age": 59,
            "current_address": {"street": "897 Michigan Ave", "city": "Battle Creek", "state": "MI"},
            "phones": [{"number": "8128414949", "last_reported": "Nov 2026"}],
        })
        verified, reasons = same_person(
            _owner_facts(), cand, exclude_phone_digits="8128414949"
        )
        self.assertFalse(verified)
        self.assertIn("does not name-match", reasons[0])

    def test_shared_lookup_phone_never_corroborates(self) -> None:
        # Same name, but the only shared fact is the lookup number
        # itself and birth years conflict -> not the same person.
        cand = tps_candidate_facts({
            "name": "Kenneth Ingram",
            "born": "March 1967",
            "age": 59,
            "current_address": {"street": "1 Elsewhere", "city": "Battle Creek", "state": "MI"},
            "phones": [{"number": "8128414949", "last_reported": "Nov 2026"}],
        })
        verified, reasons = same_person(
            _owner_facts(), cand, exclude_phone_digits="8128414949"
        )
        self.assertFalse(verified)
        self.assertTrue(any("conflict" in r for r in reasons))


class GraphOwnerResolutionTests(unittest.TestCase):
    def test_owner_facts_from_normalized_graph(self) -> None:
        nodes: List[Dict[str, Any]] = [
            {"id": "1", "type": "individual", "props": {
                "full_name": "Kenny Ingram", "birth_date": "1991-08", "age": 35,
                "investigation_role": "primary_subject", "enrichment_allowed": True,
                "phones": ["(812) 841-4949"], "emails": ["ikenneth38@yahoo.com"],
            }},
            {"id": "2", "type": "phone", "props": {"number": "+18128414949"}},
            {"id": "3", "type": "location", "props": {
                "address": "2550 N 6th St", "city": "Terre Haute", "state": "IN",
            }},
            {"id": "4", "type": "location", "props": {
                "address": "2125 N 26th St", "city": "Terre Haute", "state": "IN",
            }},
        ]
        edges: List[Dict[str, Any]] = [
            {"source": "1", "target": "2", "label": "HAS_PHONE",
             "properties": {"last_reported": "2019-05"}},
            {"source": "1", "target": "3", "label": "LIVED_AT",
             "properties": {"valid_from": "2019-01", "valid_until": "2021-12"}},
            {"source": "1", "target": "4", "label": "LIVES_AT",
             "properties": {"is_current": True}},
        ]
        owners = graph_identifier_owners(
            nodes, edges, "HAS_PHONE",
            lambda n: (n.get("props") or {}).get("number") == "+18128414949",
        )
        self.assertEqual(len(owners), 1)
        owner = owners[0]
        self.assertEqual(owner["name"], "Kenny Ingram")
        self.assertTrue(owner["authorized"])
        self.assertEqual(owner["identifier_last_reported"], "2019-05")
        self.assertIn("Terre Haute, IN", owner["cities"])
        starts = [p.start for _k, p in owner["residence_periods"]]
        self.assertIn(tr.month_index(2019, 1), starts)


class CandidateFactsTests(unittest.TestCase):
    def test_periods_and_phone_dates(self) -> None:
        cand = tps_candidate_facts({
            "name": "Charlene Cosby",
            "born": "March 1967",
            "age": 59,
            "current_address": {"street": "897 Michigan Ave", "city": "Battle Creek", "state": "MI"},
            "previous_addresses": [{
                "street": "1 Old St", "city": "Terre Haute", "state": "IN",
                "reported_period": {"start": "Jan 2008", "end": "Dec 2012", "raw": "(Jan 2008 - Dec 2012)"},
            }],
            "phones": [{"number": "(812) 841-4949", "last_reported": "Nov 2026"}],
            "possible_relatives": [{"name": "Someone Cosby", "age": 40}],
        })
        self.assertEqual(cand["birth_year"], 1967)
        self.assertEqual(cand["phones"]["8128414949"], "Nov 2026")
        periods = dict(cand["residence_periods"])
        self.assertEqual(periods["Terre Haute, IN"].end, tr.month_index(2012, 12))
        self.assertTrue(periods["Battle Creek, MI"].current)
        self.assertIn("someone cosby", cand["relatives"])


if __name__ == "__main__":
    unittest.main()
