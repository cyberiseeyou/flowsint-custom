"""Track J tests: surname-variant pooling in ThatsThem + AnyWho.

People-search tools that search only the primary surname miss
records filed under a maiden/married/former name (the Racheal
Kimberling/Strickland case). These tests pin the pooling
contract for thatsthem.py and anywho.py:

* every surname form from ``pv.search_name_forms`` (primary +
  variants from the subject facts) is searched with the same
  city/state URL scheme;
* each candidate carries ``searched_surname`` /
  ``variant_source`` / ``also_found_via``;
* candidates are pooled, deduped, and verified in ONE gate
  pass (a variant match still needs corroborators and shows
  ``matched_variant`` in its verdict);
* the result records ``searched_names`` at top level and
  inside the verification block;
* a fetch failure on one form never discards other forms'
  candidates, while failure on every form keeps the existing
  error semantics;
* a single-surname subject behaves exactly as before.

Network access is stubbed at each module's ``_fetch_cdp``
boundary with canned pages, mirroring test_person_verification.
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

import person_verification as pv  # noqa: E402


def _load_scraper(name: str):
    """Load a scraper module by path under a private name.

    Immune to sys.modules stubs other test files install.
    Sibling imports still resolve through the scrapers/
    sys.path entry. Cached so module identity is stable.
    """
    import importlib.util

    if name not in _LOADED_SCRAPERS:
        spec = importlib.util.spec_from_file_location(
            f"_variant_pooling_{name}", ROOT / "scrapers" / f"{name}.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _LOADED_SCRAPERS[name] = module
    return _LOADED_SCRAPERS[name]


_LOADED_SCRAPERS: dict = {}


def racheal_facts() -> dict:
    """Subject facts: Racheal Strickland, maiden name Kimberling."""
    return {
        "first": "Racheal",
        "last": "Strickland",
        "name_variants": [
            {"surname": "Kimberling", "source": "investigator_seed"},
        ],
        "age": 40,
        "cities": ["Terre Haute"],
        "states": ["IN"],
    }


EXPECTED_SEARCHED_NAMES = [
    {"surname": "Strickland", "full_name": "Racheal Strickland",
     "source": "primary"},
    {"surname": "Kimberling", "full_name": "Racheal Kimberling",
     "source": "investigator_seed"},
]


class SearchNameFormsContractTests(unittest.TestCase):
    def test_forms_primary_first_then_variants(self) -> None:
        facts = pv.SubjectFacts.from_dict(racheal_facts())
        self.assertEqual(
            [v["surname"] for v in facts.surname_variants()],
            ["Kimberling"],
        )
        forms = pv.search_name_forms("Racheal", "Strickland", racheal_facts())
        self.assertEqual(
            [(f["surname"], f["source"], f["is_primary"]) for f in forms],
            [("Strickland", "primary", True),
             ("Kimberling", "investigator_seed", False)],
        )
        self.assertEqual(forms[1]["first"], "Racheal")
        self.assertEqual(forms[1]["last"], "Kimberling")


# ---------------------------------------------------------------------------
# That's Them
# ---------------------------------------------------------------------------

def _tt_cand(name, age=40, city="Terre Haute", state="IN", record_url=None):
    """One That's Them candidate dict in parse_record's shape."""
    return {
        "name": name,
        "record_url": record_url,
        "detail_url": record_url,
        "aliases": [],
        "city": city,
        "state": state,
        "birth_month": None,
        "birth_year": None,
        "age": age,
        "phone_prefixes": [],
        "partial_phones": [],
        "partial_emails": [],
        "phones_full": [],
        "current_address": None,
        "previous_addresses": [],
        "masked_emails": [],
        "family": [],
        "associates": [],
    }


class _TtFetch:
    """URL-routing _fetch_cdp stub recording every URL tried."""

    def __init__(self, pages, fail_markers=()):
        self.pages = pages  # url substring -> canned html
        self.fail_markers = fail_markers
        self.urls = []

    def __call__(self, url, wait_selector="div.record"):
        self.urls.append(url)
        for marker in self.fail_markers:
            if marker in url:
                raise RuntimeError("boom")
        for marker, html in self.pages.items():
            if marker in url:
                return html
        return "<html>empty</html>"


def _tt_search(pages, parse_map, fail_markers=(), **kwargs):
    """Run thatsthem.search_person with stubbed fetch + parser."""
    tt = _load_scraper("thatsthem")
    fetch = _TtFetch(pages, fail_markers)

    def fake_parse(html):
        return parse_map[html]()

    with mock.patch.object(tt, "_fetch_cdp", fetch), \
            mock.patch.object(tt, "parse_search_html", side_effect=fake_parse):
        result = tt.search_person(
            "Racheal", "Strickland",
            subject_facts=racheal_facts(), **kwargs,
        )
    return result, fetch


TT_PAGES = {
    "Racheal-Strickland": "STRICKLAND_PAGE",
    "Racheal-Kimberling": "KIMBERLING_PAGE",
}
TT_STRICKLAND_URL = (
    "https://thatsthem.com/name/Racheal-Strickland/Terre-Haute-IN"
)
TT_KIMBERLING_URL = (
    "https://thatsthem.com/name/Racheal-Kimberling/Terre-Haute-IN"
)


class ThatsThemVariantPoolingTests(unittest.TestCase):
    def test_two_forms_searched_pooled_and_annotated(self) -> None:
        result, fetch = _tt_search(TT_PAGES, {
            "STRICKLAND_PAGE": lambda: [_tt_cand("Racheal Strickland")],
            "KIMBERLING_PAGE": lambda: [_tt_cand("Racheal Kimberling")],
        })
        # Both surname forms searched, city+state scheme per form.
        self.assertEqual(fetch.urls, [TT_STRICKLAND_URL, TT_KIMBERLING_URL])
        self.assertEqual(result["searched_names"], EXPECTED_SEARCHED_NAMES)
        self.assertEqual(
            result["verification"]["searched_names"], EXPECTED_SEARCHED_NAMES
        )
        self.assertEqual(len(result["candidates"]), 2)
        by_surname = {c["searched_surname"]: c for c in result["candidates"]}
        self.assertEqual(set(by_surname), {"Strickland", "Kimberling"})
        self.assertEqual(by_surname["Strickland"]["variant_source"], "primary")
        self.assertEqual(
            by_surname["Kimberling"]["variant_source"], "investigator_seed"
        )
        for cand in result["candidates"]:
            self.assertEqual(cand["also_found_via"], [])
        # Inline records: record_url is the producing variant page.
        self.assertEqual(by_surname["Strickland"]["record_url"], TT_STRICKLAND_URL)
        self.assertEqual(by_surname["Kimberling"]["record_url"], TT_KIMBERLING_URL)
        # One gate pass over the pool: both verify within the
        # ambiguity margin, so neither is chosen.
        self.assertTrue(result["verification"]["ambiguous"])
        self.assertIsNone(result["chosen"])
        kimberling_verdict = by_surname["Kimberling"]["verification"]
        self.assertTrue(kimberling_verdict["verified"])
        self.assertEqual(kimberling_verdict["name_basis"], "surname_variant")
        self.assertEqual(
            kimberling_verdict["matched_variant"]["surname"], "Kimberling"
        )
        self.assertEqual(kimberling_verdict["searched_surname"], "Kimberling")

    def test_variant_only_match_is_chosen(self) -> None:
        result, fetch = _tt_search(TT_PAGES, {
            "STRICKLAND_PAGE": lambda: [],
            "KIMBERLING_PAGE": lambda: [_tt_cand("Racheal Kimberling")],
        })
        # Primary chain exhausted (3 URLs), variant found on its first.
        self.assertEqual(len(fetch.urls), 4)
        self.assertEqual(fetch.urls[-1], TT_KIMBERLING_URL)
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["name"], "Racheal Kimberling")
        self.assertEqual(result["chosen"]["searched_surname"], "Kimberling")
        self.assertEqual(result["record_url"], TT_KIMBERLING_URL)
        self.assertEqual(result["search_url"], TT_KIMBERLING_URL)
        self.assertIsNone(result["error"])
        chosen_verdict = result["verification"]["chosen_verdict"]
        self.assertTrue(chosen_verdict["verified"])
        self.assertEqual(
            chosen_verdict["matched_variant"]["surname"], "Kimberling"
        )
        self.assertEqual(chosen_verdict["name_basis"], "surname_variant")

    def test_same_record_under_both_surnames_deduped(self) -> None:
        decoded = "https://thatsthem.com/name/Racheal-Strickland"
        result, _fetch = _tt_search(TT_PAGES, {
            "STRICKLAND_PAGE": lambda: [
                _tt_cand("Racheal Strickland", record_url=decoded)
            ],
            "KIMBERLING_PAGE": lambda: [
                _tt_cand("Racheal Strickland", record_url=decoded)
            ],
        })
        self.assertEqual(len(result["candidates"]), 1)
        cand = result["candidates"][0]
        self.assertEqual(cand["searched_surname"], "Strickland")
        self.assertEqual(cand["also_found_via"], ["Kimberling"])
        # Decoded canonical record URL is preserved.
        self.assertEqual(cand["record_url"], decoded)
        self.assertIs(result["chosen"], cand)

    def test_shared_candidate_dicts_do_not_corrupt_annotations(self) -> None:
        # A parser returning the same dict objects for both
        # forms must not let the variant annotation overwrite
        # the primary's (pooling copies before annotating).
        tt = _load_scraper("thatsthem")
        shared = [_tt_cand("Racheal Strickland")]
        fetch = _TtFetch(TT_PAGES)
        with mock.patch.object(tt, "_fetch_cdp", fetch), \
                mock.patch.object(tt, "parse_search_html", return_value=shared):
            result = tt.search_person(
                "Racheal", "Strickland", subject_facts=racheal_facts()
            )
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["searched_surname"], "Strickland")
        self.assertEqual(result["candidates"][0]["also_found_via"], ["Kimberling"])
        self.assertNotIn("searched_surname", shared[0])

    def test_distinct_same_name_records_not_collapsed(self) -> None:
        # Two different people share the name-page record_url;
        # dedupe identity is name+age+city, so both survive.
        decoded = "https://thatsthem.com/name/Racheal-Strickland"
        result, _fetch = _tt_search(TT_PAGES, {
            "STRICKLAND_PAGE": lambda: [
                _tt_cand("Racheal Strickland", record_url=decoded),
                _tt_cand("Racheal Strickland", age=52, city="Hampton",
                         state="VA", record_url=decoded),
            ],
            "KIMBERLING_PAGE": lambda: [],
        })
        self.assertEqual(len(result["candidates"]), 2)
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["age"], 40)
        self.assertEqual(result["chosen"]["city"], "Terre Haute")

    def test_single_surname_behaves_as_before(self) -> None:
        tt = _load_scraper("thatsthem")
        fetch = _TtFetch(TT_PAGES)
        facts = {
            "first": "Racheal", "last": "Strickland", "age": 40,
            "cities": ["Terre Haute"], "states": ["IN"],
        }
        with mock.patch.object(tt, "_fetch_cdp", fetch), \
                mock.patch.object(
                    tt, "parse_search_html",
                    return_value=[_tt_cand("Racheal Strickland")],
                ):
            result = tt.search_person(
                "Racheal", "Strickland", subject_facts=facts
            )
        self.assertEqual(fetch.urls, [TT_STRICKLAND_URL])
        self.assertEqual(result["searched_names"], [EXPECTED_SEARCHED_NAMES[0]])
        self.assertEqual(
            result["verification"]["searched_names"],
            [EXPECTED_SEARCHED_NAMES[0]],
        )
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["search_url"], TT_STRICKLAND_URL)
        cand = result["candidates"][0]
        self.assertEqual(cand["searched_surname"], "Strickland")
        self.assertEqual(cand["variant_source"], "primary")
        self.assertEqual(cand["also_found_via"], [])

    def test_variant_fetch_failure_keeps_primary_candidates(self) -> None:
        result, _fetch = _tt_search(
            TT_PAGES,
            {"STRICKLAND_PAGE": lambda: [_tt_cand("Racheal Strickland")]},
            fail_markers=("Racheal-Kimberling",),
        )
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["name"], "Racheal Strickland")
        self.assertEqual(len(result["candidates"]), 1)
        self.assertIsNone(result["error"])
        self.assertEqual(result["searched_names"], EXPECTED_SEARCHED_NAMES)

    def test_all_forms_fetch_failure_is_error(self) -> None:
        result, fetch = _tt_search(
            TT_PAGES, {}, fail_markers=("Racheal-",),
        )
        self.assertEqual(result["error"], "boom")
        self.assertEqual(result["candidates"], [])
        self.assertIsNone(result["chosen"])
        self.assertEqual(len(fetch.urls), 6)  # 3-URL chain x 2 forms
        self.assertEqual(result["searched_names"], EXPECTED_SEARCHED_NAMES)
        self.assertEqual(
            result["verification"]["searched_names"], EXPECTED_SEARCHED_NAMES
        )

    def test_direct_fetch_candidates_annotated_primary(self) -> None:
        tt = _load_scraper("thatsthem")
        direct = "https://thatsthem.com/name/Racheal-Strickland"
        with mock.patch.object(
            tt, "_fetch_cdp", return_value="DIRECT_PAGE"
        ), mock.patch.object(
            tt, "parse_search_html",
            return_value=[_tt_cand("Racheal Strickland")],
        ):
            result = tt.search_person(
                "Racheal", "Strickland",
                subject_facts=racheal_facts(), direct_url=direct,
            )
        self.assertTrue(result["direct_fetch"])
        self.assertIsNotNone(result["chosen"])
        cand = result["candidates"][0]
        self.assertEqual(cand["searched_surname"], "Strickland")
        self.assertEqual(cand["variant_source"], "primary")
        self.assertEqual(cand["also_found_via"], [])
        # Direct fetch searched no surname form.
        self.assertEqual(result["searched_names"], [])
        self.assertEqual(result["verification"]["searched_names"], [])


# ---------------------------------------------------------------------------
# AnyWho
# ---------------------------------------------------------------------------

def _aw_cand(name, age=40, detail_url="", city="Terre Haute", state="IN"):
    """One AnyWho candidate dict in parse_search_html's shape."""
    return {
        "name": name,
        "age": age,
        "aliases": [],
        "detail_url": detail_url,
        "record_url": detail_url,
        "lives_in": {
            "street": "S Bell St", "city": city, "state": state,
            "zip": "", "partial": True,
        },
        "previous": [],
        "phone_prefixes": [],
        "partial_phones": [],
        "related": [],
        "counts": {},
    }


def _aw_detail(name, age=40):
    """One AnyWho detail dict in parse_detail_html's shape."""
    return {
        "name": name,
        "age": age,
        "aliases": [],
        "phones": [],
        "masked_emails": [],
        "addresses": [{
            "street": "S Bell St", "city": "Terre Haute",
            "state": "IN", "zip": "", "partial": True,
        }],
        "relatives": [],
        "online_presence": "",
        "legal_records": None,
        "partial_phones": [],
        "partial_emails": [],
    }


class _AwFetch:
    """URL-routing _fetch_cdp stub recording every URL tried."""

    def __init__(self, pages):
        self.pages = pages  # url substring -> canned html
        self.urls = []

    def __call__(self, url, wait_ms=5000, timeout_ms=45000):
        self.urls.append(url)
        for marker, html in self.pages.items():
            if marker in url:
                return html
        return "<html>empty</html>"


AW_STRICKLAND_URL = (
    "https://www.anywho.com/people/racheal+strickland/indiana/terre+haute"
)
AW_KIMBERLING_URL = (
    "https://www.anywho.com/people/racheal+kimberling/indiana/terre+haute"
)
AW_DETAIL_STRICKLAND = (
    "https://www.anywho.com/people/racheal+strickland/indiana/terre+haute/a111"
)
AW_DETAIL_KIMBERLING = (
    "https://www.anywho.com/people/racheal+kimberling/indiana/terre+haute/a222"
)
INTERSTITIAL = (
    "<html><body>Checking your browser "
    "window.onTurnstileReady=function(){}; sentinel:turnstile-ready"
    "</body></html>"
)


def _aw_search(pages, parse_map, detail, **kwargs):
    """Run anywho.search_person with stubbed fetch + parsers."""
    anywho = _load_scraper("anywho")
    fetch = _AwFetch(pages)

    def fake_parse(html):
        return parse_map[html]()

    with mock.patch.object(anywho, "_fetch_cdp", fetch), \
            mock.patch.object(
                anywho, "parse_search_html", side_effect=fake_parse
            ), mock.patch.object(
                anywho, "parse_detail_html", return_value=detail
            ):
        result = anywho.search_person(
            "Racheal", "Strickland",
            subject_facts=racheal_facts(), **kwargs,
        )
    return result, fetch


AW_PAGES = {
    "/a111": "DETAIL_PAGE",
    "/a222": "DETAIL_PAGE",
    "racheal+strickland": "STRICKLAND_PAGE",
    "racheal+kimberling": "KIMBERLING_PAGE",
}


class AnyWhoVariantPoolingTests(unittest.TestCase):
    def test_two_forms_searched_pooled_variant_chosen(self) -> None:
        result, fetch = _aw_search(AW_PAGES, {
            "STRICKLAND_PAGE": lambda: [
                _aw_cand("Racheal Strickland", age=60,
                         detail_url=AW_DETAIL_STRICKLAND)
            ],
            "KIMBERLING_PAGE": lambda: [
                _aw_cand("Racheal Kimberling", age=40,
                         detail_url=AW_DETAIL_KIMBERLING)
            ],
        }, detail=_aw_detail("Racheal Kimberling"))
        self.assertEqual(
            result["search_urls_tried"],
            [AW_STRICKLAND_URL, AW_KIMBERLING_URL],
        )
        self.assertEqual(result["searched_names"], EXPECTED_SEARCHED_NAMES)
        self.assertEqual(
            result["verification"]["searched_names"], EXPECTED_SEARCHED_NAMES
        )
        self.assertEqual(len(result["candidates"]), 2)
        by_surname = {c["searched_surname"]: c for c in result["candidates"]}
        self.assertEqual(by_surname["Strickland"]["variant_source"], "primary")
        self.assertEqual(
            by_surname["Kimberling"]["variant_source"], "investigator_seed"
        )
        for cand in result["candidates"]:
            self.assertEqual(cand["also_found_via"], [])
        # Primary card hard-rejects on age; the variant card
        # verifies, its detail is fetched once and re-verified.
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["name"], "Racheal Kimberling")
        self.assertEqual(result["chosen"]["searched_surname"], "Kimberling")
        self.assertEqual(
            fetch.urls,
            [AW_STRICKLAND_URL, AW_KIMBERLING_URL, AW_DETAIL_KIMBERLING],
        )
        chosen_verdict = result["verification"]["chosen_verdict"]
        self.assertTrue(chosen_verdict["verified"])
        self.assertEqual(chosen_verdict["name_basis"], "surname_variant")
        self.assertEqual(
            chosen_verdict["matched_variant"]["surname"], "Kimberling"
        )
        self.assertEqual(chosen_verdict["searched_surname"], "Kimberling")

    def test_same_record_deduped_by_detail_url(self) -> None:
        result, fetch = _aw_search(AW_PAGES, {
            "STRICKLAND_PAGE": lambda: [
                _aw_cand("Racheal Strickland", detail_url=AW_DETAIL_STRICKLAND)
            ],
            "KIMBERLING_PAGE": lambda: [
                _aw_cand("Racheal Strickland", detail_url=AW_DETAIL_STRICKLAND)
            ],
        }, detail=_aw_detail("Racheal Strickland"))
        self.assertEqual(len(result["candidates"]), 1)
        cand = result["candidates"][0]
        self.assertEqual(cand["searched_surname"], "Strickland")
        self.assertEqual(cand["also_found_via"], ["Kimberling"])
        self.assertIsNotNone(result["chosen"])
        # Detail fetched once for the single pooled record.
        self.assertEqual(fetch.urls.count(AW_DETAIL_STRICKLAND), 1)

    def test_single_surname_fixture_behaves_as_before(self) -> None:
        anywho = _load_scraper("anywho")
        detail = {
            "name": "Mathew Conder", "age": 35, "aliases": [],
            "addresses": [{"street": "Spang Ave", "city": "Terre Haute",
                           "state": "IN"}],
            "relatives": [{"name": "Rhonda Stevens", "age": 63}],
            "partial_phones": [], "partial_emails": [],
        }
        search_html = (FIXTURES / "wave2c_anywho_results.html").read_text()
        with mock.patch.object(
            anywho, "_fetch_cdp",
            side_effect=[search_html, "<html>detail</html>"],
        ) as fetch, mock.patch.object(
            anywho, "parse_detail_html", return_value=detail
        ):
            result = anywho.search_person(
                "Mathew", "Conder", age=35, city="Terre Haute", state="IN"
            )
        self.assertEqual(fetch.call_count, 2)  # search + detail
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["searched_names"], [{
            "surname": "Conder", "full_name": "Mathew Conder",
            "source": "primary",
        }])
        self.assertEqual(
            result["verification"]["searched_names"], result["searched_names"]
        )
        cand = result["candidates"][0]
        self.assertEqual(cand["searched_surname"], "Conder")
        self.assertEqual(cand["variant_source"], "primary")
        self.assertEqual(cand["also_found_via"], [])

    def test_variant_interstitial_keeps_primary(self) -> None:
        pages = dict(AW_PAGES)
        pages["racheal+kimberling"] = INTERSTITIAL
        result, _fetch = _aw_search(pages, {
            "STRICKLAND_PAGE": lambda: [
                _aw_cand("Racheal Strickland", detail_url=AW_DETAIL_STRICKLAND)
            ],
        }, detail=_aw_detail("Racheal Strickland"))
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["name"], "Racheal Strickland")
        self.assertEqual(len(result["candidates"]), 1)
        self.assertIsNone(result["error"])
        self.assertEqual(result["searched_names"], EXPECTED_SEARCHED_NAMES)

    def test_all_forms_interstitial_is_error(self) -> None:
        anywho = _load_scraper("anywho")
        with mock.patch.object(anywho, "_fetch_cdp", return_value=INTERSTITIAL):
            result = anywho.search_person(
                "Racheal", "Strickland", subject_facts=racheal_facts()
            )
        self.assertIn("interstitial", result["error"])
        self.assertEqual(result["candidates"], [])
        self.assertIsNone(result["chosen"])
        self.assertEqual(result["searched_names"], EXPECTED_SEARCHED_NAMES)
        self.assertEqual(
            result["verification"]["searched_names"], EXPECTED_SEARCHED_NAMES
        )

    def test_direct_fetch_annotation(self) -> None:
        anywho = _load_scraper("anywho")
        with mock.patch.object(
            anywho, "_fetch_cdp", return_value="<html>detail</html>"
        ), mock.patch.object(
            anywho, "parse_detail_html",
            return_value=_aw_detail("Racheal Strickland"),
        ):
            result = anywho.search_person(
                "Racheal", "Strickland",
                subject_facts=racheal_facts(),
                direct_url=AW_DETAIL_STRICKLAND,
            )
        self.assertTrue(result["direct_fetch"])
        self.assertIsNotNone(result["chosen"])
        cand = result["candidates"][0]
        self.assertEqual(cand["searched_surname"], "Strickland")
        self.assertEqual(cand["variant_source"], "primary")
        self.assertEqual(cand["also_found_via"], [])
        self.assertEqual(result["searched_names"], [])
        self.assertEqual(result["verification"]["searched_names"], [])


if __name__ == "__main__":
    unittest.main()
