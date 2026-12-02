"""Tests for memorial/obituary matching (Find a Grave, Legacy, That's Them).

Mat found James Arthur Labaume's memorial and obituary online
while the enrichers reported nothing: the graph stored his
surname as "A Labaume" (middle initial inside last_name), so
searches used the wrong surname and substring scoring against
"James Arthur Labaume" never reached threshold. These tests pin
the repair: name normalization, token-based matching with
corroboration, birth-year conflict caps, Find a Grave sized
photo URLs, Legacy detail extraction, and enricher payloads
that send the normalized surname.

Run: python -m pytest tests/test_memorial_matching.py -q
"""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scrapers"))
sys.path.insert(0, str(ROOT / "enrichers"))

import person_verification as pv  # noqa: E402

import enricher_harness as harness  # noqa: E402

HANDLES = harness.install_stubs()
T = HANDLES["types"]

_LOADED: Dict[str, Any] = {}


def load_scraper(name: str) -> Any:
    """Load a scraper module by path under a private name."""
    import importlib.util

    if name not in _LOADED:
        spec = importlib.util.spec_from_file_location(
            f"_mm_test_{name}", ROOT / "scrapers" / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _LOADED[name] = module
    return _LOADED[name]


class NameNormalizationTests(unittest.TestCase):
    """normalize_name_parts / name_match repair initial-in-surname."""

    def test_initial_inside_surname_moves_to_middle(self) -> None:
        parts = pv.normalize_name_parts("James", "A Labaume", "James A Labaume")
        self.assertEqual(parts["first"], "James")
        self.assertEqual(parts["last"], "Labaume")
        self.assertEqual(parts["middles"], ["a"])

    def test_alias_supplies_full_middle_variant(self) -> None:
        parts = pv.normalize_name_parts(
            "James", "A Labaume", "James A Labaume",
            aliases=["James Arthur Labaume"],
        )
        self.assertIn("James Arthur Labaume", parts["variants"])
        self.assertIn("arthur", parts["middles"])

    def test_name_match_expands_middle_initial(self) -> None:
        parts = pv.normalize_name_parts("James", "A Labaume", "James A Labaume")
        match = pv.name_match("James Arthur Labaume", parts)
        self.assertTrue(match["agrees"])
        self.assertTrue(match["middle_match"])
        self.assertEqual(match["score"], 0.75)

    def test_name_match_rejects_other_surname(self) -> None:
        parts = pv.normalize_name_parts("James", "A Labaume", "James A Labaume")
        match = pv.name_match("James Welch", parts)
        self.assertFalse(match["agrees"])


class FindAGraveMatchingTests(unittest.TestCase):
    """Find a Grave scoring + photo URL handling."""

    def setUp(self) -> None:
        self.fg = load_scraper("findagrave")

    def test_james_arthur_scores_choosable(self) -> None:
        cand = {
            "name": "James Arthur Labaume",
            "birth_year": 1954, "death_year": 2026,
            "cemetery": "Edgar Cemetery", "card_text": "Paris, Illinois",
        }
        score = self.fg.score_candidate(
            cand, "James", "A Labaume", birth_year=1954,
            location="Brazil, IN",
        )
        self.assertGreaterEqual(score, 0.6)
        self.assertTrue(cand["name_agrees"])
        self.assertTrue(cand["corroborated"])

    def test_birth_year_conflict_caps_score(self) -> None:
        cand = {
            "name": "James Arthur Labaume",
            "birth_year": 1930, "death_year": 2001,
            "cemetery": "", "card_text": "",
        }
        score = self.fg.score_candidate(
            cand, "James", "Labaume", birth_year=1954)
        self.assertLessEqual(score, 0.4)

    def test_sized_photo_url_normalized_to_full(self) -> None:
        html = """
        <html><head><title>James Arthur Labaume (1954-2026)</title></head>
        <body>
          <img src="https://images.findagrave.com/photos250/photos/2026/133/300260244_abc.jpeg">
          <img src="https://images.findagrave.com/photos/photoThumbnails/2026/133/thumb.jpeg">
        </body></html>
        """
        memorial = self.fg.parse_memorial(
            html, "https://www.findagrave.com/memorial/300260244/james-arthur-labaume")
        self.assertEqual(
            memorial["photos"],
            ["https://images.findagrave.com/photos/2026/133/300260244_abc.jpeg"],
        )


class LegacyMatchingTests(unittest.TestCase):
    """Legacy scoring + detail extraction."""

    def setUp(self) -> None:
        self.legacy = load_scraper("legacy")

    def test_james_arthur_scores_choosable(self) -> None:
        cand = {
            "name": "James Arthur Labaume",
            "death_date": "2026", "death_year": 2026, "birth_year": 1954,
            "location": "Brazil, Indiana", "city": "Brazil", "state": "Indiana",
            "snippet": "James Arthur Labaume, 71, of Brazil, Indiana passed away. He was born on September 1, 1954 in Lincoln, Illinois.",
            "url": "https://www.legacy.com/person/james-arthur-labaume-61363888",
        }
        score = self.legacy.score_candidate(
            cand, "James", "A Labaume", city="Brazil", state="IN",
            birth_year=1954,
        )
        self.assertGreaterEqual(score, 0.55)
        self.assertTrue(cand["name_agrees"])
        self.assertTrue(cand["corroborated"])

    def test_namesake_scores_low(self) -> None:
        cand = {
            "name": "James Welch",
            "death_date": "2026", "death_year": 2026, "birth_year": 1938,
            "location": "", "city": "", "state": "",
            "snippet": "James Welch 1938 - 2026 passed away.",
            "url": "https://www.legacy.com/person/james-welch-62984053",
        }
        score = self.legacy.score_candidate(
            cand, "James", "Labaume", birth_year=1954)
        self.assertLess(score, 0.55)
        self.assertFalse(cand["name_agrees"])

    def test_detail_extracts_vitals_from_h1_and_text(self) -> None:
        html = """
        <html><body><main>
        <h1>James Labaume Obituary, Age 71 - May 9, 2026 - Brazil, Indiana</h1>
        <p>James Arthur Labaume, 71, of Brazil, Indiana passed away in his
        home on Saturday, May 9, 2026. He was born on September 1, 1954
        in Lincoln, Illinois. He worked as a mechanic.</p>
        <p>Read the full obituary on our trusted partner sites below.</p>
        <a href="https://www.samaritanfunerals.com/obituaries/james-labaume">Samaritan Affordable Funeral And Cremation Services</a>
        </main></body></html>
        """
        detail = self.legacy.parse_detail_html(html)
        self.assertEqual(detail["name"], "James Labaume")
        self.assertEqual(detail["age"], 71)
        self.assertEqual(detail["death_date"], "2026-05-09")
        self.assertEqual(detail["birth_date"], "1954-09-01")
        self.assertEqual(detail["location"], "Brazil, Indiana")
        self.assertTrue(detail["truncated"])
        self.assertIn("samaritanfunerals.com", detail["partner_url"])


class ThatsThemUrlTests(unittest.TestCase):
    """That's Them search URL uses the normalized surname."""

    def test_search_url_normalizes_surname(self) -> None:
        tt = load_scraper("thatsthem")
        captured: Dict[str, str] = {}

        def fake_fetch(url: str, **_kw: Any) -> str:
            captured["url"] = url
            return "<html><body></body></html>"

        with mock.patch.object(tt, "_fetch_cdp", fake_fetch):
            result = tt.search_person("James", "A Labaume", birth_year=1954)
        self.assertTrue(captured["url"].endswith("/name/James-Labaume"))
        self.assertEqual(result["name_parts"]["last"], "Labaume")


def make_james(**overrides: Any) -> Any:
    """Authorized Individual stub carrying the bad surname shape."""
    kwargs: Dict[str, Any] = {
        "full_name": "James A Labaume",
        "first_name": "James",
        "last_name": "A Labaume",
        "birth_date": "1954-09",
        "age": 72,
        "investigation_role": "primary_subject",
        "enrichment_allowed": True,
        "current_address": {"city": "Brazil", "state": "IN"},
    }
    kwargs.update(overrides)
    return T["Individual"](**kwargs)


class EnricherPayloadTests(unittest.TestCase):
    """Enrichers send normalized names + corroboration facts."""

    def _run(self, path: str, individual: Any) -> Any:
        cls = harness.load_enricher(path)
        return cls(sketch_id="sketch-1")

    def test_findagrave_payload_normalized(self) -> None:
        enricher = self._run(
            "enrichers/individual/individual_to_findagrave.py", make_james())
        with mock.patch.object(
            sys.modules["test_enricher_individual_to_findagrave"],
            "host_api_post", return_value=(200, {"candidates": [], "chosen": None}),
        ) as post:
            enricher._run_on_host(make_james())
        payload = post.call_args[0][1]
        self.assertEqual(payload["first"], "James")
        self.assertEqual(payload["last"], "Labaume")
        self.assertEqual(payload["birth_year"], 1954)
        self.assertIn("Brazil", payload["location"])

    def test_legacy_payload_normalized_with_birth_year(self) -> None:
        enricher = self._run(
            "enrichers/individual/individual_to_legacy.py", make_james())
        module = sys.modules["test_enricher_individual_to_legacy"]
        with mock.patch.object(
            module, "host_api_post",
            return_value=(200, {"candidates": [], "chosen": None}),
        ) as post:
            asyncio.run(enricher.scan([make_james()]))
        payload = post.call_args[0][1]
        self.assertEqual(payload["last"], "Labaume")
        self.assertEqual(payload["birth_year"], 1954)
        self.assertEqual(payload["city"], "Brazil")
        self.assertEqual(payload["state"], "IN")

    def test_thatsthem_payload_normalized(self) -> None:
        enricher = self._run(
            "enrichers/individual/individual_to_thatsthem.py", make_james())
        module = sys.modules["test_enricher_individual_to_thatsthem"]
        with mock.patch.object(
            module, "host_api_post",
            return_value=(200, {"candidates": [], "chosen": None}),
        ) as post:
            asyncio.run(enricher.scan([make_james()]))
        payload = post.call_args[0][1]
        self.assertEqual(payload["last"], "Labaume")
        self.assertEqual(payload["city"], "Brazil")
        self.assertEqual(payload["subject_facts"]["last"], "Labaume")


if __name__ == "__main__":
    unittest.main()


class VitalPlaceTests(unittest.TestCase):
    """Birth/death place sits in a wider container than the date."""

    def test_place_found_in_grandparent_container(self) -> None:
        findagrave = load_scraper("findagrave")
        html = (
            "<html><head><title>James Arthur Labaume (1954-2026) - "
            "Find a Grave Memorial</title></head><body>"
            "<div class='vital'><span>Birth</span>"
            "<div class='date'>1 Sep 1954</div>"
            "<div class='place'>Lincoln, Logan County, Illinois, USA</div>"
            "</div>"
            "<div class='vital'><span>Death</span>"
            "<div class='date'>8 May 2026 (aged 71)</div>"
            "<div class='place'>Brazil, Clay County, Indiana, USA</div>"
            "</div></body></html>"
        )
        memorial = findagrave.parse_memorial(
            html,
            "https://www.findagrave.com/memorial/300260244/"
            "james-arthur-labaume",
        )
        self.assertEqual(memorial["birth_date"], "1954-09-01")
        self.assertIn("Lincoln", memorial["birth_place"])
        self.assertEqual(memorial["death_date"], "2026-05-08")
        self.assertIn("Brazil", memorial["death_place"])
