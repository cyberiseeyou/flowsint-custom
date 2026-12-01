"""Unit tests for Wave 2 scrapers and parsers.

Covers AnyWho/IDCrawl/DeepFind/TikTok/Instagram/X parsers against
live-captured fixtures (2026-12-01), Nuwber block detection and
direct-route parsing (synthetic detail modeled on the researched
page structure), Legacy search/detail parsing (synthetic Next.js
payload modeled on the verified structure), GitHub email
extraction, email permutations, HIBP unifiedsearch parsing
(fail-loud), XposedOrNot reuse, dork SERP parsers, the records
directory, reverse-image launchers/parsers, EXIF extraction, and
SocialScan availability classification. Network calls are mocked
at the requests boundary.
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


class AnyWhoParserTests(unittest.TestCase):
    def test_parse_results_fixture(self) -> None:
        import anywho

        candidates = anywho.parse_search_html(
            (FIXTURES / "wave2c_anywho_results.html").read_text()
        )
        self.assertEqual(len(candidates), 1)
        cand = candidates[0]
        self.assertEqual(cand["name"], "Mathew Conder")
        self.assertEqual(cand["age"], 35)
        score = anywho.score_candidate(
            cand, "Mathew", "Conder", age=35, city="Terre Haute", state="IN"
        )
        self.assertGreaterEqual(score, 0.9)

    def test_parse_detail_fixture(self) -> None:
        import anywho

        detail = anywho.parse_detail_html(
            (FIXTURES / "wave2d_anywho_detail.html").read_text()
        )
        self.assertEqual(detail["name"], "Mathew Conder")
        self.assertEqual(len(detail["phones"]), 5)
        self.assertTrue(
            any("AT&T" in p["carrier"] for p in detail["phones"])
        )
        self.assertEqual(len(detail["addresses"]), 9)
        spang = next(
            a for a in detail["addresses"] if "Spang" in a["street"]
        )
        self.assertEqual(spang["valid_from"], "2008")
        self.assertEqual(spang["valid_until"], "2026")
        relatives = {r["name"]: r["age"] for r in detail["relatives"]}
        self.assertEqual(relatives.get("Rhonda Stevens"), 63)
        self.assertEqual(detail["legal_records"], 3)
        self.assertEqual(len(detail["masked_emails"]), 4)

    def test_interstitial_is_explicit_error(self) -> None:
        # Live 2026-12-01: AnyWho served a Turnstile "Checking your
        # browser" page; it must surface as an error, not 0 results.
        import anywho

        challenge = (
            "<html><body>Checking your browser "
            "window.onTurnstileReady=function(){}; sentinel:turnstile-ready"
            "</body></html>"
        )
        self.assertTrue(anywho._is_interstitial(challenge))
        with mock.patch.object(anywho, "_fetch_cdp", return_value=challenge):
            result = anywho.search_person("Mathew", "Conder", age=35)
        self.assertEqual(result["candidates"], [])
        self.assertIn("interstitial", result["error"])


class IdcrawlParserTests(unittest.TestCase):
    def test_parse_fixture(self) -> None:
        import idcrawl

        result = idcrawl.parse_people_html(
            (FIXTURES / "wave2c_idcrawl_results.html").read_text()
        )
        self.assertEqual(result["people_found"], 35)
        self.assertEqual(len(result["background_records"]), 5)
        self.assertEqual(len(result["public_records"]), 7)
        self.assertEqual(len(result["social_profiles"]), 29)
        self.assertEqual(len(result["linkedin_profiles"]), 9)
        self.assertEqual(len(result["usernames"]), 36)
        self.assertIn("mathewconder3", result["usernames"])
        best = max(
            result["background_records"],
            key=lambda r: idcrawl.score_record(
                r, "Mathew", "Conder", age=35, city="Terre Haute", state="IN"
            ),
        )
        self.assertEqual(best["name"], "Mathew Logan Conder")
        self.assertIn("Denise Conder", best["relatives"])
        # Sponsor-prefix stripping: no record name starts with Service.
        for record in result["background_records"]:
            self.assertFalse(record["name"].startswith("Service "))


class DeepFindParserTests(unittest.TestCase):
    def test_parse_fixture(self) -> None:
        import deepfind

        found = deepfind.parse_results_html(
            (FIXTURES / "wave2b_deepfind_result.html").read_text(),
            "cyberiseeyou",
        )
        self.assertEqual(len(found), 18)
        by_platform = {f["platform"]: f for f in found}
        self.assertEqual(
            by_platform["GitHub"]["url"], "https://github.com/cyberiseeyou"
        )
        self.assertEqual(by_platform["GitHub"]["category"], "Professional")
        self.assertEqual(by_platform["Instagram"]["category"], "Social")


class SocialProfileParserTests(unittest.TestCase):
    def test_tiktok_fixture(self) -> None:
        import social_profiles

        result = social_profiles.parse_tiktok_html(
            (FIXTURES / "wave2b_tiktok_nasa.html").read_text()
        )
        self.assertTrue(result["found"])
        self.assertEqual(result["handle"], "nasa")
        self.assertEqual(result["followers"], 2300000)
        self.assertEqual(result["video_count"], 70)
        self.assertTrue(result["verified"])

    def test_tiktok_not_found(self) -> None:
        import social_profiles

        result = social_profiles.parse_tiktok_html(
            "<html><body>Couldn't find this account</body></html>"
        )
        self.assertFalse(result["found"])

    def test_instagram_fixture(self) -> None:
        import social_profiles

        result = social_profiles.parse_instagram_html(
            (FIXTURES / "wave2b_instagram_nasa.html").read_text()
        )
        self.assertTrue(result["found"])
        self.assertEqual(result["handle"], "nasa")
        self.assertEqual(result["followers"], 104000000)
        self.assertEqual(result["post_count"], 5034)
        self.assertTrue(result["avatar_url"])

    def test_x_fixture(self) -> None:
        import social_profiles

        result = social_profiles.parse_x_html(
            (FIXTURES / "wave2b_x_nasa.html").read_text()
        )
        self.assertTrue(result["found"])
        self.assertEqual(result["handle"], "NASA")
        self.assertEqual(result["followers"], 92000000)
        self.assertEqual(len(result["posts"]), 5)
        self.assertIn("Cygnus", result["posts"][0]["text"])

    def test_parse_count(self) -> None:
        import social_profiles

        self.assertEqual(social_profiles.parse_count("2.3M"), 2300000)
        self.assertEqual(social_profiles.parse_count("107.8K"), 107800)
        self.assertEqual(social_profiles.parse_count("5,034"), 5034)
        self.assertIsNone(social_profiles.parse_count("many"))


class NuwberParserTests(unittest.TestCase):
    def test_block_detection(self) -> None:
        import nuwber

        self.assertTrue(nuwber.is_blocked(
            "<title>Attention Required! | Cloudflare</title>"
            "Sorry, you have been blocked"
        ))
        self.assertFalse(nuwber.is_blocked("<html>normal page</html>"))
        self.assertEqual(nuwber.parse_list_html(
            "Sorry, you have been blocked"
        ), [])

    def test_parse_list_and_detail_synthetic(self) -> None:
        import nuwber

        list_html = """
        <html><body>
        <div class="card"><a href="/person/0123456789abcdef01234567">Jane Q Public</a>
        <p>41 years old, Terre Haute, IN</p></div>
        </body></html>
        """
        candidates = nuwber.parse_list_html(list_html)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["person_id"], "0123456789abcdef01234567")
        self.assertEqual(candidates[0]["age"], 41)

        detail_html = """
        <html><body>
        <h1>Jane Q Public</h1>
        <p>41 years old</p>
        <table>
          <tr><th>Date of Birth</th><td>March 4, 1985</td></tr>
          <tr><td>Current Address</td><td>1911 Spang Ave, Terre Haute, IN 47804</td></tr>
          <tr><th>Home Value</th><td>$120,000</td></tr>
        </table>
        <p>Phone: (812) 555-0100</p>
        <h2>Address History</h2>
        <p>1911 Spang Ave, Terre Haute, IN 47804 (2019-2026)</p>
        <h2>FAQ</h2>
        <p>Who is Jane Q Public's spouse? Jane Q Public's spouse is John Public.</p>
        </body></html>
        """
        detail = nuwber.parse_detail_html(detail_html)
        self.assertEqual(detail["dob"], "1985-03-04")
        self.assertEqual(detail["phones"], ["812-555-0100"])
        self.assertEqual(
            detail["current_address"]["street"], "1911 Spang Ave"
        )
        self.assertFalse(detail["current_address"]["partial"])
        self.assertEqual(detail["address_history"][0]["valid_from"], "2019")
        relatives = {r["name"]: r["relationship"] for r in detail["relatives"]}
        self.assertEqual(relatives.get("John Public"), "spouse")
        self.assertTrue(detail["property"])


class LegacyParserTests(unittest.TestCase):
    def test_parse_search_next_data(self) -> None:
        import legacy

        html = """
        <html><head><script id="__NEXT_DATA__" type="application/json">
        {"props":{"pageProps":{"results":[
          {"name":"James Doe","deathDate":"2020-05-06",
           "location":{"city":"Terre Haute","state":"IN"},
           "text":"James Doe passed away. He is survived by his son Jon Doe.",
           "personId":"12345","slug":"james-doe"}
        ]}}}
        </script></head><body></body></html>
        """
        candidates = legacy.parse_search_html(html)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["name"], "James Doe")
        self.assertIn("/person/james-doe-12345", candidates[0]["url"])
        score = legacy.score_candidate(
            candidates[0], "James", "Doe", city="Terre Haute", state="IN"
        )
        self.assertGreaterEqual(score, 0.7)

    def test_parse_search_headline_name(self) -> None:
        # Live Legacy shape (2026-12-01): the JSON name field can
        # carry a combined headline with lifespan + snippet text.
        import legacy

        html = """
        <html><head><script id="__NEXT_DATA__" type="application/json">
        {"props":{"pageProps":{"results":[
          {"name":"Abraham Lincoln 1963 - 2023 Abraham Lincoln, 60, of Uniontown, Pa, passed away on October 15, 2023. Visitation will be held on Wednesday.",
           "personId":"999","slug":"abraham-lincoln"}
        ]}}}
        </script></head><body></body></html>
        """
        candidates = legacy.parse_search_html(html)
        self.assertEqual(len(candidates), 1)
        cand = candidates[0]
        self.assertEqual(cand["name"], "Abraham Lincoln")
        self.assertEqual(cand["death_year"], 2023)
        self.assertEqual(cand["city"], "Uniontown")
        self.assertIn("passed away", cand["snippet"])
        score = legacy.score_candidate(
            cand, "Abraham", "Lincoln", death_year=2023
        )
        self.assertGreaterEqual(score, 0.5)

    def test_parse_search_anchor_card_slug_name(self) -> None:
        # Live anchor-card shape: the /person/ link wraps the whole
        # headline; the name must come from the slug.
        import legacy

        html = """
        <html><body><div class="card">
          <a href="/person/abraham-lincoln-53259968">Abraham Lincoln
          1963 - 2023 Abraham Lincoln, 60, of Uniontown, Pa, passed
          away on October 15, 2023. Visitation will be held.</a>
        </div></body></html>
        """
        candidates = legacy.parse_search_html(html)
        self.assertEqual(len(candidates), 1)
        cand = candidates[0]
        self.assertEqual(cand["name"], "Abraham Lincoln")
        self.assertEqual(cand["death_year"], 2023)
        self.assertEqual(cand["city"], "Uniontown")
        score = legacy.score_candidate(
            cand, "Abraham", "Lincoln", death_year=2023
        )
        self.assertGreaterEqual(score, 0.5)

    def test_parse_detail_truncation(self) -> None:
        import legacy

        html = """
        <html><body><h1>James Doe</h1><article>
        <p>James Doe, 80, passed away. He is survived by his son Jon Doe
        and daughter Jane Smith. Read the full obituary on our trusted
        partner sites.</p></article></body></html>
        """
        detail = legacy.parse_detail_html(html)
        self.assertEqual(detail["name"], "James Doe")
        self.assertTrue(detail["truncated"])
        self.assertIn("survived by his son Jon Doe", detail["obituary_text"])


class GithubEmailsTests(unittest.TestCase):
    def test_emails_from_events(self) -> None:
        import github_emails

        events = [{
            "type": "PushEvent",
            "repo": {"name": "janeq/demo"},
            "payload": {"commits": [{
                "author": {"name": "Jane Q", "email": "jane@example.com"},
                "committer": {"name": "Jane Q", "email": "123+janeq@users.noreply.github.com"},
            }]},
        }, {"type": "WatchEvent", "payload": {}}]
        found = github_emails.emails_from_events(events)
        self.assertEqual(len(found), 2)
        by_email = {f["email"]: f for f in found}
        self.assertFalse(by_email["jane@example.com"]["noreply"])
        self.assertTrue(by_email["123+janeq@users.noreply.github.com"]["noreply"])

    def test_find_emails_mocked(self) -> None:
        import github_emails

        def fake_get(url: str):
            if url.endswith("/users/janeq"):
                return ({"login": "janeq", "name": "Jane Q Public",
                         "html_url": "https://github.com/janeq",
                         "email": None}, None)
            if "events/public" in url:
                return ([{"type": "PushEvent", "repo": {"name": "janeq/demo"},
                          "payload": {"commits": [
                              {"author": {"name": "Jane", "email": "jane@example.com"}}
                          ]}}], None)
            return (None, "unexpected")

        with mock.patch.object(github_emails, "_get_json", side_effect=fake_get):
            result = github_emails.find_emails("janeq")
        self.assertEqual(result["profile"]["login"], "janeq")
        self.assertEqual([e["email"] for e in result["emails"]], ["jane@example.com"])


class EmailPermutationTests(unittest.TestCase):
    def test_generate_patterns(self) -> None:
        import email_permutations

        perms = email_permutations.generate_permutations(
            "Jane", "Public", domains=["example.com"], birth_year=1985
        )
        self.assertIn("jane.public@example.com", perms)
        self.assertIn("jpublic@example.com", perms)
        self.assertIn("jane.public1985@example.com", perms)
        self.assertEqual(len(perms), len(set(perms)))

    def test_check_validates_gravatar(self) -> None:
        import email_permutations

        def fake_gravatar(email: str) -> bool:
            return email == "jane.public@example.com"

        with mock.patch.object(
            email_permutations, "gravatar_exists", side_effect=fake_gravatar
        ):
            result = email_permutations.check_permutations(
                "Jane", "Public", domains=["example.com"]
            )
        self.assertEqual(
            [v["email"] for v in result["validated"]],
            ["jane.public@example.com"],
        )
        self.assertIn("gravatar_profile", result["validated"][0]["signals"])


class HibpTests(unittest.TestCase):
    def test_parse_unifiedsearch(self) -> None:
        import hibp

        parsed = hibp.parse_unifiedsearch({
            "Breaches": [{
                "Name": "Example", "Title": "Example", "Domain": "example.com",
                "BreachDate": "2020-01-01", "PwnCount": 100,
                "DataClasses": ["Email addresses"], "IsVerified": True,
            }],
            "Pastes": [{"Source": "Pastebin", "Id": "abc", "EmailCount": 5}],
        })
        self.assertEqual(parsed["breaches"][0]["name"], "Example")
        self.assertEqual(parsed["pastes"][0]["source"], "Pastebin")

    def test_parse_fail_loud(self) -> None:
        import hibp

        with self.assertRaises(ValueError):
            hibp.parse_unifiedsearch({"unexpected": True})
        with self.assertRaises(ValueError):
            hibp.parse_unifiedsearch("not a dict")


class XposedOrNotTests(unittest.TestCase):
    def test_lookup_reuses_zehef_shape(self) -> None:
        import xposedornot

        result = xposedornot.lookup_email("not-an-email")
        self.assertEqual(result["error"], "invalid email")

        with mock.patch(
            "zehef._xposedornot",
            return_value={"breach_names": ["Example"], "details": [], "count": 1},
        ):
            result = xposedornot.lookup_email("jane@example.com")
        self.assertEqual(result["count"], 1)
        self.assertIsNone(result["error"])


class DorkRunnerTests(unittest.TestCase):
    def test_build_dorks(self) -> None:
        import dork_runner

        name_dorks = dork_runner.build_dorks("name", "Jane Q Public")
        self.assertIn('"Jane Q Public" obituary', name_dorks)
        phone_dorks = dork_runner.build_dorks("phone", "8125550100")
        self.assertIn('"812-555-0100"', phone_dorks)

    def test_parse_bing(self) -> None:
        import dork_runner

        html = """
        <ol><li class="b_algo"><h2><a href="https://example.com/jane">Jane</a></h2>
        <p>Jane Q Public listing</p></li></ol>
        """
        results = dork_runner.parse_bing_results(html)
        self.assertEqual(results[0]["url"], "https://example.com/jane")
        self.assertIn("listing", results[0]["snippet"])

    def test_parse_google(self) -> None:
        import dork_runner

        html = """
        <div><a href="https://example.com/jane"><h3>Jane Q Public</h3></a>
        <span>Result snippet text here</span></div>
        """
        results = dork_runner.parse_google_results(html)
        self.assertEqual(results[0]["url"], "https://example.com/jane")
        self.assertEqual(results[0]["title"], "Jane Q Public")

    def test_parse_yandex_redirect(self) -> None:
        import dork_runner

        html = """
        <li class="serp-item"><a href="https://yandex.com/clck/jsredir?url=https%3A%2F%2Fexample.com%2Fjane">Jane</a>
        <div>Snippet</div></li>
        """
        results = dork_runner.parse_yandex_results(html)
        self.assertEqual(results[0]["url"], "https://example.com/jane")


class RecordsDirectoryTests(unittest.TestCase):
    def test_lookup_indiana(self) -> None:
        import records_directory

        entries = records_directory.lookup("IN", "court")
        sources = {e["source"] for e in entries}
        self.assertIn("Indiana MyCase (Odyssey)", sources)
        built = records_directory.build_markdown("IN", None, "Jane Q Public")
        self.assertIn("Jane Q Public", built["markdown"])
        self.assertIn("court", built["record_types"])


class ReverseImageTests(unittest.TestCase):
    def test_launchers(self) -> None:
        import reverse_image

        urls = reverse_image.launcher_urls("https://example.com/a.jpg")
        self.assertIn("lens.google.com", urls["google_lens"])
        self.assertIn("tineye.com", urls["tineye"])
        self.assertIn("yandex.com", urls["yandex"])

    def test_parse_tineye(self) -> None:
        import reverse_image

        html = """
        <div>3 results</div>
        <div class="match"><a href="https://example.com/photo">Match</a></div>
        """
        parsed = reverse_image.parse_tineye_results(html)
        self.assertEqual(parsed["matches"], 3)
        self.assertEqual(parsed["results"][0]["url"], "https://example.com/photo")


class ExifToolsTests(unittest.TestCase):
    def test_extract_from_generated_jpeg(self) -> None:
        import exif_tools
        from PIL import Image

        img = Image.new("RGB", (40, 30), color=(120, 40, 200))
        exif = img.getexif()
        exif[271] = "TestMake"   # Make
        exif[272] = "TestModel"  # Model
        exif[315] = "Jane Q"     # Artist
        buf = io.BytesIO()
        img.save(buf, format="JPEG", exif=exif.tobytes())
        path = Path(self._tmpdir()) / "test.jpg"
        path.write_bytes(buf.getvalue())
        result = exif_tools.extract_metadata(file_path=str(path))
        self.assertIsNone(result["error"])
        self.assertEqual(result["make"], "TestMake")
        self.assertEqual(result["model"], "TestModel")
        self.assertEqual(result["author"], "Jane Q")

    def test_missing_file(self) -> None:
        import exif_tools

        result = exif_tools.extract_metadata(file_path="/nonexistent/x.jpg")
        self.assertEqual(result["error"], "file not found")

    def _tmpdir(self) -> str:
        import tempfile

        return tempfile.mkdtemp(prefix="exif_test_")


class SocialScanTests(unittest.TestCase):
    def test_classify(self) -> None:
        import socialscan

        self.assertEqual(socialscan.classify(404, "", ["x"], ["y"]), "available")
        self.assertEqual(
            socialscan.classify(200, "page not found", ["x"], ["page not found"]),
            "available",
        )
        self.assertEqual(
            socialscan.classify(200, "followers 10", ["followers"], ["nope"]),
            "taken",
        )
        self.assertEqual(socialscan.classify(200, "blank", ["x"], ["y"]), "unknown")
        self.assertEqual(socialscan.classify(None, "", ["x"], ["y"]), "unknown")

    def test_check_username_mocked(self) -> None:
        import socialscan

        def fake_fetch(url: str):
            if "github.com" in url:
                return 200, "contributions followers"
            return 404, ""

        with mock.patch.object(socialscan, "_fetch", side_effect=fake_fetch):
            result = socialscan.check_username("janeq", platforms=["GitHub", "GitLab"])
        self.assertEqual(result["taken"], ["GitHub"])
        self.assertEqual(result["available"], ["GitLab"])


class ThatsThemFullPhoneTests(unittest.TestCase):
    def test_no_full_digits_in_fixture(self) -> None:
        import thatsthem

        candidates = thatsthem.parse_search_html(
            (FIXTURES / "thatsthem_0.html").read_text()
        )
        # Masking is server-side: attribute scan finds no full numbers.
        self.assertTrue(all(c["phones_full"] == [] for c in candidates))
        self.assertTrue(any(c["phone_prefixes"] for c in candidates))

    def test_full_phone_from_tel_href(self) -> None:
        import thatsthem
        from bs4 import BeautifulSoup

        html = """
        <div class="record"><h2>Jane Public</h2>
        <a href="tel:+18125550100">call</a></div>
        """
        card = BeautifulSoup(html, "html.parser").select_one("div.record")
        self.assertEqual(thatsthem._full_phones_in_card(card), ["812-555-0100"])


if __name__ == "__main__":
    unittest.main()
