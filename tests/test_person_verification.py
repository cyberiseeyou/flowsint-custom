"""Tests for the person-verification gate (person_verification.py).

Mat ran individual_to_anywho and it grabbed the wrong person.
These tests pin the gate that prevents that: no people-search
candidate may be chosen unless the name agrees AND at least one
corroborating fact ties the candidate to the subject; hard
rejects (name mismatch, age/birth-year conflict) always block;
two verified candidates within the ambiguity margin choose
neither; detail pages are re-verified before their data is
trusted.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scrapers"))
sys.path.insert(0, str(ROOT / "enrichers"))

FIXTURES = ROOT / "tests" / "fixtures"

import partial_identifiers as pi  # noqa: E402
import person_verification as pv  # noqa: E402


def _load_scraper(name: str):
    """Load a scraper module by path under a private name.

    Immune to sys.modules stubs other test files install (e.g.
    test_host_api stubs "tps"). Sibling imports still resolve
    through the scrapers/ sys.path entry. Cached so classes
    (e.g. tps.Candidate) keep one identity across tests.
    """
    import importlib.util

    if name not in _LOADED_SCRAPERS:
        spec = importlib.util.spec_from_file_location(
            f"_pv_test_{name}", ROOT / "scrapers" / f"{name}.py"
        )
        module = importlib.util.module_from_spec(spec)
        # Register before exec: dataclasses resolve string
        # annotations through sys.modules[cls.__module__].
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _LOADED_SCRAPERS[name] = module
    return _LOADED_SCRAPERS[name]


_LOADED_SCRAPERS: dict = {}


def _ensure_ftn_deps() -> None:
    """Stub lxml/scrapling when absent (ftn.py imports them at top).

    The gate tests stub ftn's parsers, so the real libraries are
    never exercised; minimal stand-ins let the module load.
    """
    try:
        import lxml.html  # noqa: F401
        from scrapling.fetchers import StealthyFetcher  # noqa: F401

        return
    except ImportError:
        pass
    import types

    lxml = types.ModuleType("lxml")
    lxml_html = types.ModuleType("lxml.html")
    lxml_html.fromstring = lambda html: None  # noqa: ARG005
    lxml.html = lxml_html
    sys.modules.setdefault("lxml", lxml)
    sys.modules.setdefault("lxml.html", lxml_html)
    scrapling = types.ModuleType("scrapling")
    fetchers = types.ModuleType("scrapling.fetchers")
    fetchers.StealthyFetcher = object
    scrapling.fetchers = fetchers
    sys.modules.setdefault("scrapling", scrapling)
    sys.modules.setdefault("scrapling.fetchers", fetchers)


def mat_facts() -> pv.SubjectFacts:
    """Subject facts for the running example (Mat, Terre Haute)."""
    return pv.SubjectFacts.from_dict({
        "first": "Mathew",
        "last": "Conder",
        "birth_year": 1991,
        "age": 35,
        "cities": ["Terre Haute"],
        "states": ["IN"],
        "streets": ["1911 Spang Ave"],
        "phones": ["812-251-6879"],
        "emails": ["mathewconder3@gmail.com"],
        "relative_names": ["Denise Conder", "Rhonda Conder"],
    })


class VerifyCandidateTests(unittest.TestCase):
    def test_namesake_same_state_no_corroborator_not_verified(self) -> None:
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "Mathew Conder",
            "cities": ["Indianapolis"],
            "states": ["IN"],
        })
        self.assertFalse(verdict["verified"])
        self.assertEqual(verdict["name_agreement"], "exact")
        self.assertEqual(verdict["corroborators"], [])
        self.assertEqual(verdict["rejects"], [])

    def test_state_alone_is_not_corroboration(self) -> None:
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "Mathew Conder", "states": ["IN"],
        })
        self.assertFalse(verdict["verified"])

    def test_age_conflict_hard_rejects_despite_city(self) -> None:
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "Mathew Conder", "age": 60,
            "cities": ["Terre Haute"], "states": ["IN"],
        })
        self.assertFalse(verdict["verified"])
        self.assertIn("age_conflict", verdict["rejects"])

    def test_birth_year_conflict_hard_rejects(self) -> None:
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "Mathew Conder", "birth_year": 1975,
            "cities": ["Terre Haute"],
        })
        self.assertFalse(verdict["verified"])
        self.assertIn("birth_year_conflict", verdict["rejects"])

    def test_age_diff_three_neither_corroborates_nor_rejects(self) -> None:
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "Mathew Conder", "age": 38,
        })
        self.assertFalse(verdict["verified"])
        self.assertEqual(verdict["rejects"], [])
        self.assertNotIn("age", verdict["corroborators"])

    def test_correct_person_verified(self) -> None:
        # Seed carries strong anchors (street/phone/relatives), so
        # verification needs a strong match — here the street.
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "Mathew Logan Conder", "age": 35,
            "cities": ["Terre Haute"], "states": ["IN"],
            "streets": ["1911 Spang Ave"],
        })
        self.assertTrue(verdict["verified"])
        self.assertEqual(verdict["name_agreement"], "first_last")
        self.assertIn("age", verdict["corroborators"])
        self.assertIn("city_state", verdict["corroborators"])
        self.assertEqual(verdict["tier"], "strong")

    def test_age_and_city_only_is_lead_when_strong_anchors_exist(self) -> None:
        # The Farrah E failure mode: exact name + agreeing age +
        # city must NOT verify when the seed carries strong
        # anchors the candidate matches none of.
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "Mathew Logan Conder", "age": 35,
            "cities": ["Terre Haute"], "states": ["IN"],
        })
        self.assertFalse(verdict["verified"])
        self.assertEqual(verdict["tier"], "weak")
        self.assertEqual(verdict["rejects"], [])
        self.assertTrue(
            any("strong anchors" in r for r in verdict["reasons"])
        )

    def test_nickname_plus_city_verified(self) -> None:
        # No strong anchors on this seed: two weak corroborators
        # (city + age) verify a nickname agreement.
        facts = pv.SubjectFacts.from_dict({
            "first": "Jim", "last": "Behnke", "cities": ["Terre Haute"],
            "age": 60,
        })
        verdict = pv.verify_candidate(facts, {
            "name": "James Behnke", "cities": ["Terre Haute"], "age": 61,
        })
        self.assertTrue(verdict["verified"])
        self.assertEqual(verdict["name_agreement"], "nickname")
        self.assertIn("city", verdict["corroborators"])

    def test_nickname_plus_city_only_is_lead(self) -> None:
        facts = pv.SubjectFacts.from_dict({
            "first": "Jim", "last": "Behnke", "cities": ["Terre Haute"],
        })
        verdict = pv.verify_candidate(facts, {
            "name": "James Behnke", "cities": ["Terre Haute"],
        })
        self.assertFalse(verdict["verified"])
        self.assertEqual(verdict["name_agreement"], "nickname")

    def test_partial_phone_corroboration_verified(self) -> None:
        # 7 visible digits = strong partial -> strong corroborator.
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "Mathew Conder",
            "partial_phones": [pi.parse_partial_phone("812-251-6")],
        })
        self.assertTrue(verdict["verified"])
        self.assertIn("partial_identifiers", verdict["corroborators"])
        self.assertEqual(verdict["tier"], "strong")

    def test_weak_partial_alone_is_lead_when_strong_anchors_exist(self) -> None:
        # 6 visible digits = weak partial; the seed has strong
        # anchors, so this is a lead, not a verification.
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "Mathew Conder",
            "partial_phones": [pi.parse_partial_phone("812-251-")],
        })
        self.assertFalse(verdict["verified"])
        self.assertEqual(verdict["tier"], "weak")

    def test_full_phone_equality_verified(self) -> None:
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "Mathew Conder", "phones": ["(812) 251-6879"],
        })
        self.assertTrue(verdict["verified"])
        self.assertIn("identifier", verdict["corroborators"])

    def test_relative_overlap_verified(self) -> None:
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "Mathew Conder",
            "relatives": ["Denise Conder", "Someone Else"],
        })
        self.assertTrue(verdict["verified"])
        self.assertIn("relative_overlap", verdict["corroborators"])

    def test_street_overlap_verified(self) -> None:
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "Mathew Conder", "streets": ["1911 Spang Avenue"],
        })
        self.assertTrue(verdict["verified"])
        self.assertIn("street_address", verdict["corroborators"])
        self.assertEqual(verdict["tier"], "strong")

    def test_masked_street_needs_city_too(self) -> None:
        # Street name without house number is only a weak match.
        # mat_facts carries strong anchors, so weak-only stays a
        # lead even with the city.
        no_city = pv.verify_candidate(mat_facts(), {
            "name": "Mathew Conder", "streets": ["Spang Ave"],
        })
        self.assertFalse(no_city["verified"])
        with_city = pv.verify_candidate(mat_facts(), {
            "name": "Mathew Conder", "streets": ["Spang Ave"],
            "cities": ["Terre Haute"],
        })
        self.assertFalse(with_city["verified"])
        self.assertIn("street_name", with_city["corroborators"])

    def test_masked_street_verifies_without_strong_anchors(self) -> None:
        # Seed street has no house number either: street-name +
        # city are two weak corroborators and verify.
        facts = pv.SubjectFacts.from_dict({
            "first": "Mathew", "last": "Conder",
            "streets": ["Spang Ave"], "cities": ["Terre Haute"],
        })
        verdict = pv.verify_candidate(facts, {
            "name": "Mathew Conder", "streets": ["Spang Ave"],
            "cities": ["Terre Haute"],
        })
        self.assertTrue(verdict["verified"])
        self.assertIn("street_name", verdict["corroborators"])

    def test_surname_substring_never_agrees(self) -> None:
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "Mathew Conderman", "age": 35,
            "cities": ["Terre Haute"],
        })
        self.assertFalse(verdict["verified"])
        self.assertEqual(verdict["name_agreement"], "none")
        self.assertIn("name_mismatch", verdict["rejects"])

    def test_surname_only_never_agrees(self) -> None:
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "John Conder", "age": 35,
            "cities": ["Terre Haute"],
        })
        self.assertFalse(verdict["verified"])
        self.assertEqual(verdict["name_agreement"], "none")

    def test_candidate_alias_can_agree(self) -> None:
        # Candidate-asserted alias agreement is the weak "alias"
        # tier: it verifies only with a strong corroborator.
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "M Conder", "aliases": ["Mathew Conder"],
            "cities": ["Terre Haute"], "phones": ["(812) 251-6879"],
        })
        self.assertTrue(verdict["verified"])
        self.assertEqual(verdict["name_agreement"], "alias")

    def test_candidate_alias_with_weak_only_is_lead(self) -> None:
        verdict = pv.verify_candidate(mat_facts(), {
            "name": "M Conder", "aliases": ["Mathew Conder"],
            "cities": ["Terre Haute"], "age": 35,
        })
        self.assertFalse(verdict["verified"])
        self.assertEqual(verdict["name_agreement"], "alias")

    def test_hyphenated_surname_agrees(self) -> None:
        facts = pv.SubjectFacts.from_dict({
            "first": "Jane", "last": "Public",
            "cities": ["Terre Haute"], "states": ["IN"],
        })
        verdict = pv.verify_candidate(facts, {
            "name": "Jane Public-Smith",
            "cities": ["Terre Haute"], "states": ["IN"],
        })
        self.assertTrue(verdict["verified"])


class SelectVerifiedTests(unittest.TestCase):
    def test_two_verified_within_margin_ambiguous(self) -> None:
        selection = pv.select_verified(mat_facts(), [
            {"name": "Mathew Conder", "age": 35,
             "cities": ["Terre Haute"], "states": ["IN"],
             "streets": ["1911 Spang Ave"]},
            {"name": "Mathew Conder", "age": 36,
             "cities": ["Terre Haute"], "states": ["IN"],
             "streets": ["1911 Spang Ave"]},
        ])
        self.assertTrue(selection["ambiguous"])
        self.assertIsNone(selection["chosen"])
        self.assertEqual(len(selection["verdicts"]), 2)

    def test_clear_winner_chosen(self) -> None:
        selection = pv.select_verified(mat_facts(), [
            {"name": "Mathew Conder", "cities": ["Terre Haute"]},
            {"name": "Mathew Conder", "age": 35,
             "cities": ["Terre Haute"], "states": ["IN"],
             "relatives": ["Denise Conder"]},
        ])
        self.assertFalse(selection["ambiguous"])
        self.assertEqual(selection["chosen_index"], 1)

    def test_none_verified_chooses_none(self) -> None:
        selection = pv.select_verified(mat_facts(), [
            {"name": "Mathew Conder", "cities": ["Indianapolis"]},
            {"name": "John Conder", "age": 35, "cities": ["Terre Haute"]},
        ])
        self.assertFalse(selection["ambiguous"])
        self.assertIsNone(selection["chosen"])


class SubjectFactsTests(unittest.TestCase):
    def test_legacy_keys_accepted(self) -> None:
        facts = pv.SubjectFacts.from_dict({
            "full_name": "Jane Q Public",
            "birth_date": "1985-03-04",
            "city": "Terre Haute",
            "state": "IN",
            "known_phones": ["812-555-0100"],
            "known_partial_phones": [pi.parse_partial_phone("812-555-")],
        })
        self.assertEqual(facts.first, "Jane")
        self.assertEqual(facts.last, "Public")
        self.assertEqual(facts.birth_year, 1985)
        self.assertEqual(facts.cities, ["Terre Haute"])
        self.assertEqual(facts.states, ["IN"])
        self.assertEqual(facts.phones, ["812-555-0100"])
        self.assertEqual(len(facts.partial_phones), 1)

    def test_osint_common_subject_facts_with_graph(self) -> None:
        import enricher_harness

        enricher_harness.install_stubs()
        from flowsint_enrichers import osint_common

        individual = {
            "first_name": "Jane", "last_name": "Public",
            "full_name": "Jane Q Public", "birth_date": "1985-03",
            "age": 41, "place_of_residence": "Terre Haute, IN",
            "aliases": ["Jane Public"],
        }
        nodes = [
            {"id": "1", "type": "individual",
             "props": {"full_name": "Jane Q Public", "birth_date": "1985-03", "age": 41}},
            {"id": "2", "type": "location",
             "props": {"address": "1911 Spang Ave", "city": "Terre Haute", "state": "IN"}},
            {"id": "3", "type": "phone", "props": {"number": "812-555-0100"}},
            {"id": "4", "type": "individual", "props": {"full_name": "John Public"}},
            {"id": "5", "type": "individual", "props": {"full_name": "Sam Side"}},
        ]
        edges = [
            {"source": "1", "target": "2", "label": "LIVES_AT", "properties": {}},
            {"source": "1", "target": "3", "label": "HAS_PHONE", "properties": {}},
            {"source": "1", "target": "4", "label": "RELATED_TO", "properties": {}},
            {"source": "1", "target": "5", "label": "ASSOCIATED_WITH", "properties": {}},
        ]
        facts = osint_common.subject_facts(individual, nodes, edges)
        self.assertEqual(facts["first"], "Jane")
        self.assertEqual(facts["birth_year"], 1985)
        self.assertIn("Terre Haute", facts["cities"])
        self.assertIn("1911 Spang Ave", facts["streets"])
        self.assertIn("812-555-0100", facts["phones"])
        self.assertEqual(facts["relative_names"], ["John Public"])


class AnyWhoGateTests(unittest.TestCase):
    def _search_html(self) -> str:
        return (FIXTURES / "wave2c_anywho_results.html").read_text()

    def test_verified_candidate_detail_reverified_ok(self) -> None:
        anywho = _load_scraper("anywho")

        detail = {
            "name": "Mathew Conder", "age": 35, "aliases": [],
            "addresses": [{"street": "Spang Ave", "city": "Terre Haute",
                           "state": "IN"}],
            "relatives": [{"name": "Rhonda Stevens", "age": 63}],
            "partial_phones": [], "partial_emails": [],
        }
        with mock.patch.object(
            anywho, "_fetch_cdp", side_effect=[self._search_html(), "<html>detail</html>"]
        ), mock.patch.object(anywho, "parse_detail_html", return_value=detail):
            result = anywho.search_person(
                "Mathew", "Conder", age=35, city="Terre Haute", state="IN"
            )
        self.assertIsNotNone(result["chosen"])
        self.assertTrue(result["verification"]["verified"])
        self.assertIsNotNone(result["verification"]["chosen_verdict"])

    def test_detail_age_conflict_rejects_chosen(self) -> None:
        anywho = _load_scraper("anywho")

        detail = {
            "name": "Mathew Conder", "age": 60, "aliases": [],
            "addresses": [], "relatives": [],
            "partial_phones": [], "partial_emails": [],
        }
        with mock.patch.object(
            anywho, "_fetch_cdp", side_effect=[self._search_html(), "<html>detail</html>"]
        ), mock.patch.object(anywho, "parse_detail_html", return_value=detail):
            result = anywho.search_person(
                "Mathew", "Conder", age=35, city="Terre Haute", state="IN"
            )
        self.assertIsNone(result["chosen"])
        self.assertFalse(result["verification"]["verified"])
        self.assertIn(
            "age_conflict",
            result["verification"]["detail_verdict"]["rejects"],
        )

    def test_unverified_candidate_never_fetches_detail(self) -> None:
        anywho = _load_scraper("anywho")

        # Subject is 60 and in Indianapolis: the fixture card
        # (35, Terre Haute) hard-rejects on age.
        with mock.patch.object(
            anywho, "_fetch_cdp", return_value=self._search_html()
        ) as fetch:
            result = anywho.search_person(
                "Mathew", "Conder", age=60, city="Indianapolis", state="IN"
            )
        self.assertIsNone(result["chosen"])
        self.assertFalse(result["verification"]["verified"])
        self.assertEqual(fetch.call_count, 1)


class ThatsThemPhoneGateTests(unittest.TestCase):
    def _candidates(self) -> list:
        return [
            {"name": "Mathew Conder", "phones_full": [],
             "partial_phones": [pi.parse_partial_phone("812-251-")],
             "partial_emails": []},
            {"name": "Other Person", "phones_full": [],
             "partial_phones": [pi.parse_partial_phone("317-555-")],
             "partial_emails": []},
        ]

    def test_only_number_tied_record_chosen(self) -> None:
        tt = _load_scraper("thatsthem")

        with mock.patch.object(tt, "_fetch_cdp", return_value="<html>x</html>"), \
                mock.patch.object(tt, "parse_search_html", return_value=self._candidates()):
            result = tt.search_phone("812-251-6879")
        self.assertEqual(result["chosen"]["name"], "Mathew Conder")
        self.assertTrue(result["verification"]["verified"])

    def test_untied_records_never_chosen(self) -> None:
        tt = _load_scraper("thatsthem")

        with mock.patch.object(tt, "_fetch_cdp", return_value="<html>x</html>"), \
                mock.patch.object(tt, "parse_search_html", return_value=self._candidates()):
            result = tt.search_phone("765-555-0100")
        self.assertIsNone(result["chosen"])
        self.assertFalse(result["verification"]["verified"])


class FtnGateTests(unittest.TestCase):
    def _candidate(self, **overrides) -> dict:
        cand = {
            "name": "Mathew Conder", "first": "Mathew", "middle": "",
            "last": "Conder", "birth_month": 10, "birth_year": 1991,
            "age": 35, "city": "Terre Haute", "state": "IN",
            "relatives": [], "detail_url": "https://ftn.example/detail",
            "perma_link": "",
        }
        cand.update(overrides)
        return cand

    def test_unverified_candidate_no_profile_fetch(self) -> None:
        _ensure_ftn_deps()
        ftn = _load_scraper("ftn")

        calls = []

        def fake_fetch(browser, url):
            calls.append(url)
            return {"status": 200, "html": "<html>results</html>"}

        with mock.patch.object(ftn, "_fetch_any", side_effect=fake_fetch), \
                mock.patch.object(
                    ftn, "parse_search_html",
                    return_value=[self._candidate(age=60, birth_year=1966)],
                ), mock.patch.object(ftn.time, "sleep", return_value=None):
            result = ftn._search_person_with(
                None, "Mathew", "", "Conder", "Terre Haute, IN", age=35
            )
        self.assertEqual(result["status"], "no_verified_match")
        self.assertFalse(result["verification"]["verified"])
        # Warmup + search only: no profile fetch for an unverified card.
        self.assertEqual(len(calls), 2)

    def test_profile_conflict_rejected(self) -> None:
        _ensure_ftn_deps()
        ftn = _load_scraper("ftn")

        profile = {
            "name": "Mathew Conder", "age": 60, "birth_year": 1966,
            "aliases": [], "current_address": None, "past_addresses": [],
            "phones": [], "relatives": [], "associates": [],
        }
        with mock.patch.object(
            ftn, "_fetch_any", return_value={"status": 200, "html": "<html>x</html>"}
        ), mock.patch.object(
            ftn, "parse_search_html", return_value=[self._candidate()]
        ), mock.patch.object(
            ftn, "parse_profile_html", return_value=profile
        ), mock.patch.object(ftn.time, "sleep", return_value=None):
            result = ftn._search_person_with(
                None, "Mathew", "", "Conder", "Terre Haute, IN", age=35
            )
        self.assertEqual(result["status"], "no_verified_match")
        self.assertIn(
            "age_conflict",
            result["verification"]["detail_verdict"]["rejects"],
        )


class TpsGateTests(unittest.TestCase):
    def _cand(self, name: str, age=None, city=None, state=None) -> object:
        tps = _load_scraper("tps")

        return tps.Candidate(
            name=name, age=age, current_city=city, current_state=state,
            prior_locations=[], relatives_preview=[],
            detail_url="https://tps.example/x",
        )

    def test_sole_exact_name_candidate_is_lead_not_selected(self) -> None:
        # No sole-candidate bypass: an exact-name card with no
        # corroboration is a lead, never auto-selected.
        tps = _load_scraper("tps")

        chosen, index, _scores = tps.select_best_candidate(
            [self._cand("Mathew Conder", city="Phoenix", state="AZ")],
            query_name="Mathew Conder",
        )
        self.assertIsNone(chosen)
        self.assertIsNone(index)
        selection = tps.verify_tps_candidates(
            [self._cand("Mathew Conder", city="Phoenix", state="AZ")],
            query_name="Mathew Conder",
        )
        self.assertFalse(selection["verdicts"][0]["verified"])
        self.assertEqual(len(selection["leads"]), 1)
        self.assertEqual(selection["leads"][0]["name"], "Mathew Conder")

    def test_location_match_selects_among_namesakes(self) -> None:
        tps = _load_scraper("tps")

        chosen, index, _scores = tps.select_best_candidate(
            [
                self._cand("Mathew Conder", city="Phoenix", state="AZ"),
                self._cand("Mathew Conder", city="Terre Haute", state="IN"),
            ],
            query_name="Mathew Conder",
            query_location="Terre Haute, IN",
        )
        self.assertEqual(index, 2)

    def test_two_verified_within_margin_no_selection(self) -> None:
        tps = _load_scraper("tps")

        chosen, index, _scores = tps.select_best_candidate(
            [
                self._cand("Mathew Conder", age=35, city="Terre Haute", state="IN"),
                self._cand("Mathew Conder", age=36, city="Terre Haute", state="IN"),
            ],
            query_name="Mathew Conder",
            query_location="Terre Haute, IN",
            query_age=35,
        )
        self.assertIsNone(chosen)
        self.assertIsNone(index)

    def test_age_conflict_blocks_despite_location(self) -> None:
        tps = _load_scraper("tps")

        chosen, _index, _scores = tps.select_best_candidate(
            [self._cand("Mathew Conder", age=60, city="Terre Haute", state="IN")],
            query_name="Mathew Conder",
            query_location="Terre Haute, IN",
            query_age=35,
        )
        self.assertIsNone(chosen)

    def test_verified_candidate_survives_age_filter_in_scores(self) -> None:
        tps = _load_scraper("tps")

        # Age 36 vs query 35: score_candidates excludes it (exact-age
        # filter), but verification (age within 2 + location) selects
        # it; its score entry must be appended for candidate emission.
        chosen, index, scores = tps.select_best_candidate(
            [self._cand("Mathew Conder", age=36, city="Terre Haute", state="IN")],
            query_name="Mathew Conder",
            query_location="Terre Haute, IN",
            query_age=35,
        )
        self.assertIsNotNone(chosen)
        self.assertIn(index, [s.index for s in scores])

    def test_lookup_detail_reverification_rejects(self) -> None:
        tps = _load_scraper("tps")

        client = tps.TruePeopleSearch.__new__(tps.TruePeopleSearch)
        # Sentinel browser: _ensure_chrome runs the method directly
        # instead of opening a real Chrome session.
        client._cdp_browser = object()
        cand = self._cand("Mathew Conder", age=35, city="Terre Haute", state="IN")
        search_outcome = tps.SearchOutcome(
            tool_name="tps", query_name="Mathew Conder",
            query_location="Terre Haute, IN", search_url="https://tps.example/s",
            http_status=200, candidates=[cand],
        )
        client.search = lambda name, citystatezip=None: search_outcome

        def fake_attach(outcome, selected, *, subject_name, searched_location=None):
            outcome.person = {
                "name": "Mathew Conder", "age": 60, "born": "1966",
                "aliases": [], "current_address": None,
                "previous_addresses": [], "phones": [], "emails": [],
                "possible_relatives": [], "possible_associates": [],
            }
            outcome.match_status = "selected"
            outcome.match_found = True

        client._attach_detail = fake_attach
        outcome = client.lookup(
            "Mathew Conder", citystatezip="Terre Haute, IN",
            query_age=35, auto_select_best=True,
        )
        self.assertEqual(outcome.match_status, "no_match")
        self.assertFalse(outcome.match_found)
        self.assertIsNone(outcome.person)
        self.assertIn(
            "age_conflict",
            outcome.verification["detail_verdict"]["rejects"],
        )

    def test_lookup_unverified_is_selection_required(self) -> None:
        tps = _load_scraper("tps")

        client = tps.TruePeopleSearch.__new__(tps.TruePeopleSearch)
        # Sentinel browser: _ensure_chrome runs the method directly
        # instead of opening a real Chrome session.
        client._cdp_browser = object()
        cands = [
            self._cand("Mathew Conder", age=35, city="Terre Haute", state="IN"),
            self._cand("Mathew Conder", age=36, city="Terre Haute", state="IN"),
        ]
        search_outcome = tps.SearchOutcome(
            tool_name="tps", query_name="Mathew Conder",
            query_location="Terre Haute, IN", search_url="https://tps.example/s",
            http_status=200, candidates=cands,
        )
        client.search = lambda name, citystatezip=None: search_outcome
        outcome = client.lookup(
            "Mathew Conder", citystatezip="Terre Haute, IN",
            query_age=35, auto_select_best=True,
        )
        self.assertEqual(outcome.match_status, "selection_required")
        self.assertFalse(outcome.match_found)
        self.assertTrue(outcome.verification["ambiguous"])


if __name__ == "__main__":
    unittest.main()
