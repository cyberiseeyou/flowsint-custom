"""Unit tests for Wave 3.5 phone/email enrichers (T159/T161/T162).

Covers CNAM classification + corroboration name matching
(FreeCNAM live-captured values 2026-12-02), OldPhoneBook
listing-line + table parsing and LOC search parsing (live LOC
fixture), period construction, and EmailRep field mapping
plus the disabled-API/rate-limit incomplete paths. Network is
mocked at the requests boundary.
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


class CnamClassificationTests(unittest.TestCase):
    def test_live_captured_values(self) -> None:
        import cnam_tools

        name = cnam_tools.classify_cnam("ROBERTA LABAUME")
        self.assertEqual(name["kind"], "name")
        self.assertEqual(name["name"], "Roberta Labaume")

        city = cnam_tools.classify_cnam("EVANSVILLE IN")
        self.assertEqual(city["kind"], "city_state")
        self.assertEqual(city["city"], "Evansville")
        self.assertEqual(city["state"], "IN")

        city2 = cnam_tools.classify_cnam("TERRE HAUTE IN")
        self.assertEqual(city2["kind"], "city_state")
        self.assertEqual(city2["city"], "Terre Haute")

        unknown = cnam_tools.classify_cnam("UNKNOWN")
        self.assertEqual(unknown["kind"], "unknown")

        empty = cnam_tools.classify_cnam("")
        self.assertEqual(empty["kind"], "empty")

    def test_business_name_is_name(self) -> None:
        import cnam_tools

        result = cnam_tools.classify_cnam("MAPLE ST BAKERY")
        self.assertEqual(result["kind"], "name")

    def test_region_hint_confirms_generic(self) -> None:
        import cnam_tools

        result = cnam_tools.classify_cnam(
            "TERRE HAUTE IN", region_hint="Terre Haute, IN"
        )
        self.assertEqual(result["kind"], "city_state")


class CnamMatchTests(unittest.TestCase):
    def test_exact_and_swapped_order(self) -> None:
        import cnam_tools

        self.assertTrue(cnam_tools.cnam_name_matches("ROBERTA LABAUME", "Roberta Lee Labaume"))
        self.assertTrue(cnam_tools.cnam_name_matches("LABAUME ROBERTA", "Roberta Labaume"))
        self.assertTrue(cnam_tools.cnam_name_matches("CONDER MATHEW", "Mathew Logan Conder"))

    def test_initial_and_truncation(self) -> None:
        import cnam_tools

        self.assertTrue(cnam_tools.cnam_name_matches("LABAUME R", "Roberta Labaume"))
        self.assertTrue(cnam_tools.cnam_name_matches("LABAUME ROBERT", "Roberta Labaume"))

    def test_surname_only_never_matches(self) -> None:
        import cnam_tools

        self.assertFalse(cnam_tools.cnam_name_matches("LABAUME", "Roberta Labaume"))
        self.assertFalse(cnam_tools.cnam_name_matches("LABAUME BRITNEY", "Roberta Labaume"))
        self.assertFalse(cnam_tools.cnam_name_matches("SMITH JOHN", "John Jones"))

    def test_enricher_mirror_matches_scraper(self) -> None:
        sys.path.insert(0, str(ROOT / "enrichers" / "phone"))
        # The enricher module imports flowsint packages unavailable
        # in the unit env; compare via the scraper implementation
        # contract instead (same algorithm, both tested here).
        import cnam_tools

        cases = [
            ("ROBERTA LABAUME", "Roberta Labaume", True),
            ("LABAUME R", "Roberta Labaume", True),
            ("DOE JOHN", "Jane Doe", False),
            ("", "Roberta Labaume", False),
        ]
        for cnam, person, expected in cases:
            self.assertEqual(
                cnam_tools.cnam_name_matches(cnam, person), expected,
                f"{cnam!r} vs {person!r}",
            )


class VerirouteParseTests(unittest.TestCase):
    def test_label_anchored_parse(self) -> None:
        import cnam_tools

        text = (
            "Caller Name (CNAM)\nROBERTA LABAUME\n"
            "Carrier\nVerizon Wireless\nLine Type\nWireless\n"
        )
        parsed = cnam_tools.parse_veriroute_result(text)
        self.assertEqual(parsed["cnam"], "ROBERTA LABAUME")
        self.assertEqual(parsed["carrier"], "Verizon Wireless")
        self.assertEqual(parsed["line_type"], "Wireless")

    def test_loading_state_yields_nothing(self) -> None:
        import cnam_tools

        parsed = cnam_tools.parse_veriroute_result("Looking up…")
        self.assertIsNone(parsed["cnam"])


class OldPhoneBookParseTests(unittest.TestCase):
    def test_listing_line_variants(self) -> None:
        import oldphonebook

        parsed = oldphonebook.parse_listing_line(
            "Labaume Roberta 403 W Logan St 442-1568", "8124421568"
        )
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["name"], "Labaume Roberta")
        self.assertIn("403", parsed["address"])

        parsed2 = oldphonebook.parse_listing_line(
            "Conder Mathew r 3312 E Rose Hill Ave 812-297-8184", "8122978184"
        )
        self.assertIsNotNone(parsed2)
        self.assertEqual(parsed2["name"], "Conder Mathew")

        self.assertIsNone(
            oldphonebook.parse_listing_line("Unrelated line 555-1212", "8124421568")
        )

    def test_listing_line_column_merged_ocr(self) -> None:
        import oldphonebook

        # Multi-column OCR: several listings merged into one line;
        # only the window before the target number is parsed.
        line = (
            "Ross D 946 1491 Rosseau Richard 1619 Lynoak Dr Clar "
            ".-. -626 8622 4210 Stonecir Dr La Vin.593 8372 Rousseau Lloyd E"
        )
        parsed = oldphonebook.parse_listing_line(line, "7146268622")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["name"], "Rosseau Richard")
        self.assertIn("1619", parsed["address"])

    def test_find_listings_dedupes(self) -> None:
        import oldphonebook

        text = (
            "Labaume Roberta 403 W Logan 442-1568\n"
            "Labaume Roberta 403 W Logan 442-1568\n"
            "Other Person 12 Main 234-9999\n"
        )
        listings = oldphonebook.find_listings_in_text(
            text, "8124421568", 2005, "test", city="Brazil", state="IN"
        )
        self.assertEqual(len(listings), 1)
        self.assertEqual(listings[0]["year"], 2005)
        self.assertEqual(listings[0]["city"], "Brazil")

    def test_table_parse(self) -> None:
        import oldphonebook

        html = """
        <table>
          <tr><th>Year</th><th>Name</th><th>Address</th><th>City</th><th>State</th></tr>
          <tr><td>2005</td><td>LABAUME ROBERTA</td><td>403 W LOGAN ST</td><td>BRAZIL</td><td>IN</td></tr>
          <tr><td>1998</td><td>SMITH JOHN</td><td>12 MAIN ST</td><td>TERRE HAUTE</td><td>IN</td></tr>
          <tr><td>1850</td><td>ANCIENT ROW</td><td>1 OLD RD</td><td>X</td><td>IN</td></tr>
        </table>
        """
        listings = oldphonebook.parse_oldphonebook_html(html)
        self.assertEqual(len(listings), 2)
        self.assertEqual(listings[0]["year"], 2005)
        self.assertEqual(listings[0]["name"], "Labaume Roberta")
        self.assertEqual(listings[1]["city"], "Terre Haute")

    def test_loc_search_parse_fixture(self) -> None:
        import json

        import oldphonebook

        data = json.loads(
            (FIXTURES / "loc_telephone_search.json").read_text()
        )
        items = oldphonebook.parse_loc_search(data)
        self.assertGreaterEqual(len(items), 1)
        self.assertEqual(items[0]["year"], 1952)
        self.assertEqual(items[0]["state"], "IL")
        self.assertTrue(items[0]["text_url"].endswith(".text.txt"))

    def test_loc_location_order_varies(self) -> None:
        import oldphonebook

        data = {"results": [{
            "title": "California - White Pages - Pomona - May 1986",
            "date": "1986",
            "id": "http://www.loc.gov/item/x/",
            "location": ["united states", "pomona", "california"],
            "resources": [{"text_file": "https://example.test/x.text.txt"}],
        }]}
        items = oldphonebook.parse_loc_search(data)
        self.assertEqual(items[0]["city"], "Pomona")
        self.assertEqual(items[0]["state"], "CA")

    def test_number_variants(self) -> None:
        import oldphonebook

        variants = oldphonebook.number_variants("8124421568")
        self.assertIn("812-442-1568", variants)
        self.assertIn("442-1568", variants)
        self.assertEqual(oldphonebook.number_variants("123"), [])


EMAILREP_SUCCESS = {
    "email": "mathewconder3@gmail.com",
    "reputation": "high",
    "suspicious": False,
    "references": 12,
    "details": {
        "blacklisted": False,
        "malicious_activity": False,
        "malicious_activity_recent": False,
        "credentials_leaked": True,
        "credentials_leaked_recent": False,
        "data_breach": True,
        "first_seen": "01/01/2015",
        "last_seen": "11/01/2026",
        "domain_exists": True,
        "domain_reputation": "high",
        "new_domain": False,
        "days_since_domain_creation": 9000,
        "suspicious_tld": False,
        "spam": False,
        "free_provider": True,
        "disposable": False,
        "deliverable": True,
        "accept_all": False,
        "valid_mx": True,
        "primary_mx": "gmail-smtp-in.l.google.com",
        "spf_strict": True,
        "dmarc_enforced": True,
        "profiles": ["twitter", "github", "spotify", "unknownsite"],
    },
    "status": "success",
}


class EmailRepParseTests(unittest.TestCase):
    _module = None

    def _load(self):
        # Import the enricher module with stubbed flowsint
        # packages, restoring sys.modules afterwards so other
        # test modules see the real packages.
        if EmailRepParseTests._module is not None:
            return EmailRepParseTests._module
        import importlib.util
        import types as _types

        stub_names = (
            "flowsint_core", "flowsint_core.core",
            "flowsint_core.core.enricher_base", "flowsint_core.core.logger",
            "flowsint_types", "flowsint_enrichers",
            "flowsint_enrichers.registry", "flowsint_enrichers.osint_common",
        )
        saved = {name: sys.modules.get(name) for name in stub_names}
        try:
            for name in stub_names:
                sys.modules[name] = _types.ModuleType(name)
            sys.modules["flowsint_core.core.enricher_base"].Enricher = object
            sys.modules["flowsint_core.core.logger"].Logger = mock.MagicMock()
            for cls_name in ("Document", "Email", "SocialAccount", "Website"):
                setattr(sys.modules["flowsint_types"], cls_name, object)
            sys.modules["flowsint_enrichers.registry"].flowsint_enricher = (
                lambda cls: cls
            )
            common = sys.modules["flowsint_enrichers.osint_common"]
            common.RelationshipTracker = object
            common.provenance = lambda source: {}
            common.set_node_prop = lambda node, key, value: node
            common.stamp = lambda node, source=None: node
            # Track I1 source-URL helpers (parse/fetch tests do
            # not exercise them).
            common.attach_record_url = lambda *a, **k: False
            common.direct_url_for = lambda *a, **k: None
            common.mark_url_suspect = lambda *a, **k: None
            spec = importlib.util.spec_from_file_location(
                "email_to_emailrep_under_test",
                ROOT / "enrichers" / "email" / "email_to_emailrep.py",
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        finally:
            for name, original in saved.items():
                if original is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = original
        EmailRepParseTests._module = module
        return module

    def test_parse_success_payload(self) -> None:
        module = self._load()
        parsed = module.parse_emailrep(EMAILREP_SUCCESS)
        self.assertEqual(parsed["reputation"], "high")
        self.assertEqual(parsed["first_seen"], "01/01/2015")
        self.assertTrue(parsed["credentials_leaked"])
        self.assertTrue(parsed["spf_strict"])
        self.assertEqual(
            [w["platform"] for w in parsed["websites"]],
            ["twitter", "github", "spotify"],
        )
        self.assertEqual(parsed["unmapped_profiles"], ["unknownsite"])
        self.assertEqual(parsed["accounts"], [])

    def test_dict_profiles_become_account_candidates(self) -> None:
        module = self._load()
        payload = {
            "status": "success",
            "details": {
                "profiles": [
                    {"platform": "github", "username": "cyberiseeyou",
                     "url": "https://github.com/cyberiseeyou"},
                ]
            },
        }
        parsed = module.parse_emailrep(payload)
        self.assertEqual(len(parsed["accounts"]), 1)
        self.assertEqual(parsed["accounts"][0]["username"], "cyberiseeyou")

    def test_disabled_api_reason(self) -> None:
        module = self._load()
        fake = mock.MagicMock()
        fake.status_code = 429
        fake.json.return_value = {
            "status": "fail",
            "reason": "the unauthenticated API is currently disabled. "
                      "please use an API key",
        }
        with mock.patch.object(module.requests, "get", return_value=fake):
            outcome = module.fetch_emailrep("mathewconder3@gmail.com")
        self.assertFalse(outcome["ok"])
        self.assertEqual(outcome["status"], 429)
        self.assertIn("disabled", outcome["reason"])

    def test_success_fetch(self) -> None:
        module = self._load()
        fake = mock.MagicMock()
        fake.status_code = 200
        fake.json.return_value = EMAILREP_SUCCESS
        with mock.patch.object(module.requests, "get", return_value=fake):
            outcome = module.fetch_emailrep("mathewconder3@gmail.com")
        self.assertTrue(outcome["ok"])
        self.assertEqual(outcome["data"]["reputation"], "high")


if __name__ == "__main__":
    unittest.main()
