"""Unit tests for Wave 1 scrapers and report builders.

Covers parsers against live-captured fixtures (Find a Grave,
Behind the Email, That's Them), phone normalization/variants,
WhatsMyName check logic, Zehef breach flattening, photo hashing,
and the deterministic dossier/timeline builders. Network calls are
mocked at the requests boundary; fixture HTML is real page captures
from 2026-12-01.
"""
from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scrapers"))
sys.path.insert(0, str(ROOT / "enrichers"))

FIXTURES = ROOT / "tests" / "fixtures"


class BehindTheEmailParserTests(unittest.TestCase):
    def test_parse_fixture(self) -> None:
        import behindtheemail as bte

        result = bte.parse_result_html(
            (FIXTURES / "bte_result.html").read_text()
        )
        self.assertEqual(result["accounts_found"], 19)
        self.assertEqual(result["display_name"], "Mathew “Mat” Conder")
        self.assertIn("Terre Haute, Indiana, United States", result["locations"])
        self.assertEqual(result["masked"]["usernames"], 4)
        self.assertEqual(result["masked"]["phone_numbers"], 3)
        self.assertEqual(result["photo_count"], 5)
        services = {s["service"]: s for s in result["services"]}
        self.assertIn("GitHub", services)
        self.assertEqual(services["GitHub"]["fields"]["joined"], "Feb 8, 2023")
        self.assertEqual(services["GitHub"]["fields"]["public_repos"], "2")
        self.assertIn("Owner at Wabash Valley IT", services["LinkedIn"]["details"])
        has = {a["service"] for a in result["has_accounts"]}
        self.assertIn("Spotify", has)

    def test_parse_empty(self) -> None:
        import behindtheemail as bte

        result = bte.parse_result_html("<html><body>nothing</body></html>")
        self.assertEqual(result["services"], [])
        self.assertIsNone(result["accounts_found"])


class ThatsThemParserTests(unittest.TestCase):
    def test_parse_and_score_fixture(self) -> None:
        import thatsthem as tt

        candidates = tt.parse_search_html(
            (FIXTURES / "thatsthem_0.html").read_text()
        )
        self.assertEqual(len(candidates), 12)
        for cand in candidates:
            cand["score"] = tt.score_candidate(
                cand, "Mathew", "Conder",
                birth_year=1991, age=35, city="Terre Haute", state="IN",
            )
        candidates.sort(key=lambda c: c["score"], reverse=True)
        top = candidates[0]
        self.assertEqual(top["name"], "Mathew Conder")
        self.assertEqual(top["birth_year"], 1991)
        self.assertEqual(top["birth_month"], 10)
        self.assertIn("Mathew Logan Conder", top["aliases"])
        self.assertIn("812-251-", top["phone_prefixes"])
        self.assertIn("m@yahoo.com", top["masked_emails"])
        self.assertIn("Michael Conder", top["family"])
        self.assertGreater(top["score"], candidates[1]["score"])

    def test_score_rejects_wrong_birth_year(self) -> None:
        import thatsthem as tt

        cand = {"name": "Jane Public", "aliases": [], "birth_year": 1970,
                "age": 56, "city": "Elsewhere", "state": "OH",
                "previous_addresses": []}
        score = tt.score_candidate(cand, "Jane", "Public", birth_year=1985, age=41)
        self.assertLess(score, 0.5)


class PhoneToolsTests(unittest.TestCase):
    def test_normalize_and_variants(self) -> None:
        import phone_tools as pt

        norm = pt.normalize_phone("(812) 297-8184")
        self.assertEqual(norm["e164"], "+18122978184")
        self.assertTrue(norm["valid"])
        self.assertIn("812-297-8184", norm["variants"])
        self.assertIn("+18122978184", norm["variants"])
        self.assertEqual(len(norm["variants"]), 8)

    def test_parse_thisnumber_fixture_text(self) -> None:
        import phone_tools as pt

        html = (
            "<html><body><p>Country United States Location Indiana "
            "Rate Center EVANSVILLE (Evansville) Carrier YMAX COMMUNICATIONS "
            "CORP. - IN FTC Complaints We didn't find any FTC Do Not Call "
            "or robocall complaints for 812-297-8184</p></body></html>"
        )
        parsed = pt.parse_thisnumber(html)
        self.assertEqual(parsed["carrier"], "YMAX COMMUNICATIONS CORP. - IN")
        self.assertEqual(parsed["rate_center"], "EVANSVILLE (Evansville)")
        self.assertEqual(parsed["complaints"], 0)


class WhatsMyNameTests(unittest.TestCase):
    def _site(self) -> dict:
        return {
            "name": "Example", "uri_check": "https://example.com/{account}",
            "e_code": 200, "e_string": "profile-header",
            "m_code": 404, "m_string": "not found", "cat": "social",
        }

    def test_found_requires_e_string(self) -> None:
        import whatsmyname as wmn

        fake = mock.Mock(status_code=200, text="welcome profile-header here")
        with mock.patch("requests.get", return_value=fake):
            hit = wmn._check_site(self._site(), "janeq")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["url"], "https://example.com/janeq")

    def test_missing_marker_rejects(self) -> None:
        import whatsmyname as wmn

        fake = mock.Mock(status_code=200, text="profile-header but not found")
        with mock.patch("requests.get", return_value=fake):
            self.assertIsNone(wmn._check_site(self._site(), "janeq"))

    def test_wrong_status_rejects(self) -> None:
        import whatsmyname as wmn

        fake = mock.Mock(status_code=404, text="profile-header")
        with mock.patch("requests.get", return_value=fake):
            self.assertIsNone(wmn._check_site(self._site(), "janeq"))


class ZehefTests(unittest.TestCase):
    def test_breach_flattening(self) -> None:
        import zehef

        def fake_get_json(url: str, timeout: int = 25):
            if "check-email" in url:
                return {"status": "success", "breaches": [["Adobe", "LinkedIn"]]}
            return {"breaches_count": 2, "breaches_details": [
                {"breach": "Adobe", "xposed_records": 10, "xposed_date": "2013", "domain": "adobe.com"},
            ]}

        with mock.patch.object(zehef, "_get_json", side_effect=fake_get_json):
            out = zehef._xposedornot("jane@example.com")
        self.assertEqual(out["breach_names"], ["Adobe", "LinkedIn"])
        self.assertEqual(out["count"], 2)
        self.assertEqual(out["details"][0]["breach"], "Adobe")

    def test_invalid_email(self) -> None:
        import zehef

        out = zehef.lookup_email("not-an-email")
        self.assertIn("input", out["errors"])


class PhotoCollectorTests(unittest.TestCase):
    def _png_bytes(self, color: tuple) -> bytes:
        from PIL import Image

        image = Image.new("RGB", (32, 32), color)
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()

    def test_collect_dedupes_identical(self) -> None:
        import photo_collector as pc

        data = self._png_bytes((200, 30, 30))
        with mock.patch.object(pc, "_download_http", return_value=data), \
                mock.patch.object(pc, "_download_cdp", return_value=None):
            result = pc.collect_photos("Test Person", [
                {"url": "https://example.com/a.png", "source": "test"},
                {"url": "https://example.com/b.png", "source": "test"},
            ])
        self.assertEqual(len(result["photos"]), 1)
        self.assertEqual(len(result["duplicates"]), 1)
        self.assertTrue(Path(result["photos"][0]["file"]).exists())

    def test_collect_rejects_non_image(self) -> None:
        import photo_collector as pc

        with mock.patch.object(pc, "_download_http", return_value=b"not an image"), \
                mock.patch.object(pc, "_download_cdp", return_value=None):
            result = pc.collect_photos("Test Person", [
                {"url": "https://example.com/x", "source": "test"},
            ])
        self.assertEqual(result["photos"], [])
        self.assertEqual(len(result["failures"]), 1)


class ReportBuilderTests(unittest.TestCase):
    def _graph(self):
        nodes = [
            {"id": "1", "type": "individual", "props": {
                "full_name": "Jane Q Public", "birth_date": "1985-03",
                "source": "tps", "collected_at": "2026-12-01T10:00:00Z",
                "photo_url": "https://example.com/jane.jpg",
            }},
            {"id": "2", "type": "individual", "props": {
                "full_name": "John Public", "source": "tps",
            }},
            {"id": "3", "type": "phone", "props": {
                "number": "+18125550100", "source": "tps",
                "collected_at": "2026-12-01T10:00:00Z",
            }},
            {"id": "4", "type": "courtcase", "props": {
                "case_number": "84D01-2001-CC-000001",
                "filing_date": "2020-01-15", "source": "mycase",
            }},
        ]
        edges = [
            {"source": "1", "target": "2", "label": "RELATED_TO",
             "properties": {"relationship": "spouse", "relationship_basis": "stated", "source": "tps"}},
            {"source": "1", "target": "3", "label": "HAS_PHONE", "properties": {}},
            {"source": "1", "target": "4", "label": "PARTY_TO", "properties": {}},
        ]
        return nodes, edges

    def test_dossier_sections(self) -> None:
        import report_builder as rb

        nodes, edges = self._graph()
        dossier = rb.build_dossier("1", nodes, edges)
        self.assertIn("# Dossier: Jane Q Public", dossier["markdown"])
        self.assertIn("John Public — spouse", dossier["markdown"])
        self.assertIn("No birth date on file for family member John Public", dossier["markdown"])
        self.assertEqual(dossier["counts"]["phones"], 1)

    def test_timeline_order_and_precision(self) -> None:
        import report_builder as rb

        nodes, edges = self._graph()
        timeline = rb.build_timeline("1", nodes, edges)
        dates = [e["date"] for e in timeline["events"]]
        self.assertEqual(dates[0], "1985-03")
        self.assertIn("2020-01-15", dates)
        birth = timeline["events"][0]
        self.assertEqual(birth["precision"], "month")

    def test_photo_candidates(self) -> None:
        import report_builder as rb

        nodes, edges = self._graph()
        nodes.append({"id": "5", "type": "email", "props": {"email": "jane@example.com"}})
        edges.append({"source": "1", "target": "5", "label": "HAS_EMAIL", "properties": {}})
        candidates = rb.collect_photo_candidates("1", nodes, edges)
        urls = [c["url"] for c in candidates]
        self.assertIn("https://example.com/jane.jpg", urls)
        self.assertTrue(any("gravatar.com/avatar" in u for u in urls))

    def test_find_anchor(self) -> None:
        import report_builder as rb

        nodes, _edges = self._graph()
        anchor = rb.find_anchor(nodes, "Jane Q Public", birth_date="1985-03")
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor["id"], "1")
        self.assertIsNone(rb.find_anchor(nodes, "Nobody Here"))


class FindAGraveParserTests(unittest.TestCase):
    def test_parse_fixtures(self) -> None:
        import findagrave as fag

        candidates = fag.parse_search_results(
            (FIXTURES / "fag_search.html").read_text()
        )
        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["name"], "Abraham Lincoln")
        memorial = fag.parse_memorial(
            (FIXTURES / "fag_memorial.html").read_text(),
            "https://www.findagrave.com/memorial/10324/abraham-lincoln",
        )
        self.assertEqual(memorial["name"], "Abraham Lincoln")
        self.assertTrue(memorial["photos"])
        self.assertIn("parent", memorial["family"])
        self.assertEqual(len(memorial["family"]["parent"]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
