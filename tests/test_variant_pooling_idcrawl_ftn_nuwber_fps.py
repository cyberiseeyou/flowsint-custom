"""Track J variant-pooling tests: IDCrawl, FTN, Nuwber, FPS.

Each people-search scraper must search every known surname
variant (primary + alternates from subject facts), annotate
candidates with the surname that produced them, pool and
dedupe, and run the person-verification gate once over the
pool. These tests pin, per module: both surnames searched and
pooled with annotation, cross-surname dedupe with
also_found_via, single-surname behavior unchanged, and one
form's failure never discarding the other form's candidates
(while failure on every form still errors).
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scrapers"))
sys.path.insert(0, str(ROOT / "enrichers"))


def _load_scraper(name: str):
    """Load a scraper module by path under a private name."""
    import importlib.util

    if name not in _LOADED_SCRAPERS:
        spec = importlib.util.spec_from_file_location(
            f"_variant_test_{name}", ROOT / "scrapers" / f"{name}.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _LOADED_SCRAPERS[name] = module
    return _LOADED_SCRAPERS[name]


_LOADED_SCRAPERS: dict = {}


def _ensure_ftn_deps() -> None:
    """Stub lxml/scrapling when absent (ftn.py imports them at top)."""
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


def variant_facts() -> dict:
    """Subject facts: primary Strickland, variant Kimberling."""
    return {
        "first": "Racheal",
        "last": "Strickland",
        "age": 40,
        "cities": ["Terre Haute"],
        "states": ["IN"],
        "name_variants": [
            {"surname": "Kimberling", "source": "investigator_seed"}
        ],
    }


def plain_facts() -> dict:
    """Subject facts with no surname variants."""
    return {
        "first": "Racheal",
        "last": "Strickland",
        "age": 40,
        "cities": ["Terre Haute"],
        "states": ["IN"],
    }


def assert_searched_both(test: unittest.TestCase, result: dict) -> None:
    """searched_names lists primary + variant, mirrored in verification."""
    surnames = [entry["surname"] for entry in result["searched_names"]]
    test.assertEqual(surnames, ["Strickland", "Kimberling"])
    test.assertEqual(
        result["searched_names"][1]["source"], "investigator_seed"
    )
    test.assertEqual(
        result["verification"]["searched_names"], result["searched_names"]
    )


# ---------------------------------------------------------------- IDCrawl


def idcrawl_page(records) -> str:
    """IDCrawl name page HTML for (name, age, city, state) records."""
    text = " ".join(
        f"{name}, age {age}, {city}, {state} Lived in: {city}, {state} "
        f"Relatives: John Kimberling View full report"
        for name, age, city, state in records
    )
    return (
        f"<html><body>Found {len(records)} people named Racheal "
        f"Background Check {len(records)} records found {text} "
        f"Public Records 0 records found</body></html>"
    )


class IdcrawlVariantTests(unittest.TestCase):
    def _run(self, pages, facts=None, **kwargs):
        idcrawl = _load_scraper("idcrawl")
        calls = []

        def fake_fetch(url, **_kw):
            calls.append(url)
            for marker, html in pages.items():
                if marker in url:
                    return html
            return None

        with mock.patch.object(idcrawl, "_fetch_cdp", side_effect=fake_fetch):
            result = idcrawl.search_person(
                "Racheal", "Strickland", age=40, city="Terre Haute",
                state="IN", subject_facts=facts or variant_facts(),
                **kwargs,
            )
        return result, calls

    def test_two_surnames_searched_pooled_annotated(self) -> None:
        result, calls = self._run({
            "racheal-strickland": idcrawl_page(
                [("Racheal Strickland", 65, "Indianapolis", "IN")]
            ),
            "racheal-kimberling": idcrawl_page(
                [("Racheal Kimberling", 40, "Terre Haute", "IN")]
            ),
        })
        self.assertEqual(len(calls), 2)
        assert_searched_both(self, result)
        self.assertEqual(len(result["background_records"]), 2)
        by_surname = {
            r["searched_surname"]: r for r in result["background_records"]
        }
        self.assertEqual(
            by_surname["Kimberling"]["variant_source"], "investigator_seed"
        )
        self.assertEqual(by_surname["Kimberling"]["also_found_via"], [])
        self.assertEqual(by_surname["Strickland"]["variant_source"], "primary")
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["name"], "Racheal Kimberling")
        verdict = result["chosen"]["verification"]
        self.assertEqual(verdict["searched_surname"], "Kimberling")
        self.assertEqual(verdict["name_basis"], "surname_variant")
        self.assertEqual(verdict["matched_variant"]["surname"], "Kimberling")

    def test_same_record_deduped_with_also_found_via(self) -> None:
        page = idcrawl_page([("Racheal Strickland", 40, "Terre Haute", "IN")])
        result, _calls = self._run({
            "racheal-strickland": page, "racheal-kimberling": page,
        })
        self.assertEqual(len(result["background_records"]), 1)
        record = result["background_records"][0]
        self.assertEqual(record["searched_surname"], "Strickland")
        self.assertEqual(record["also_found_via"], ["Kimberling"])
        self.assertIsNotNone(result["chosen"])

    def test_single_surname_unchanged(self) -> None:
        result, calls = self._run(
            {"racheal-strickland": idcrawl_page(
                [("Racheal Strickland", 40, "Terre Haute", "IN")]
            )},
            facts=plain_facts(),
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            [e["surname"] for e in result["searched_names"]], ["Strickland"]
        )
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["searched_surname"], "Strickland")
        self.assertEqual(result["chosen"]["variant_source"], "primary")

    def test_one_form_failure_keeps_pool(self) -> None:
        result, _calls = self._run({
            "racheal-kimberling": idcrawl_page(
                [("Racheal Kimberling", 40, "Terre Haute", "IN")]
            ),
        })
        self.assertIsNone(result["error"])
        assert_searched_both(self, result)
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["name"], "Racheal Kimberling")

    def test_all_forms_fail_errors(self) -> None:
        result, _calls = self._run({})
        self.assertEqual(result["error"], "page fetch failed")
        self.assertIsNone(result["chosen"])
        assert_searched_both(self, result)

    def test_direct_fetch_annotation(self) -> None:
        idcrawl = _load_scraper("idcrawl")
        page = idcrawl_page([("Racheal Strickland", 40, "Terre Haute", "IN")])
        with mock.patch.object(idcrawl, "_fetch_cdp", return_value=page):
            result = idcrawl.search_person(
                "Racheal", "Strickland", age=40, city="Terre Haute",
                state="IN", subject_facts=variant_facts(),
                direct_url="https://www.idcrawl.com/racheal-strickland",
                direct_record_key="racheal strickland|40|terre haute|IN",
            )
        self.assertEqual(result["searched_names"], [])
        self.assertEqual(result["verification"]["searched_names"], [])
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["searched_surname"], "")
        self.assertEqual(result["chosen"]["also_found_via"], [])


# -------------------------------------------------------------------- FTN


def ftn_cand(name, detail_url, age=40, birth_year=1986,
             city="Terre Haute", state="IN") -> dict:
    parts = name.split()
    return {
        "name": name, "first": parts[0], "middle": "",
        "last": parts[-1], "birth_month": 1, "birth_year": birth_year,
        "age": age, "city": city, "state": state, "relatives": [],
        "detail_url": detail_url, "perma_link": "",
    }


def ftn_profile(name) -> dict:
    return {
        "name": name, "age": 40, "birth_year": 1986, "aliases": [],
        "current_address": {
            "street": "123 Main St", "city": "Terre Haute",
            "state": "IN", "zip": "47801", "county": "",
            "property": "", "date_range": "",
        },
        "past_addresses": [], "phones": [], "relatives": [],
        "associates": [],
    }


class FtnVariantTests(unittest.TestCase):
    def _run(self, search_map, profile=None, facts=None, **kwargs):
        _ensure_ftn_deps()
        ftn = _load_scraper("ftn")
        calls = []

        def fake_fetch(browser, url):
            calls.append(url)
            if url == ftn.BASE + "/":
                return {"status": 200, "html": "<html>home</html>"}
            if url.startswith("https://ftn.example/"):
                return {"status": 200, "html": "PROFILE"}
            for surname, (status, _cands) in search_map.items():
                if f"last={surname}" in url:
                    if status == "raise":
                        raise RuntimeError("search boom")
                    return {"status": status, "html": f"SEARCH:{surname}"}
            return {"status": 404, "html": ""}

        def fake_parse(html):
            surname = html.split(":", 1)[1]
            return [dict(c) for c in search_map[surname][1]]

        with mock.patch.object(ftn, "_fetch_any", side_effect=fake_fetch), \
                mock.patch.object(
                    ftn, "parse_search_html", side_effect=fake_parse
                ), mock.patch.object(
                    ftn, "parse_profile_html",
                    return_value=dict(profile or ftn_profile("Racheal Kimberling")),
                ), mock.patch.object(ftn.time, "sleep", return_value=None):
            result = ftn._search_person_with(
                None, "Racheal", "", "Strickland", "Terre Haute, IN",
                age=40, subject_facts=facts or variant_facts(), **kwargs,
            )
        return result, calls

    def test_two_surnames_searched_pooled_annotated(self) -> None:
        result, calls = self._run({
            "Strickland": (200, [ftn_cand(
                "Racheal Strickland", "https://ftn.example/a",
                age=65, birth_year=1961, city="Indianapolis",
            )]),
            "Kimberling": (200, [ftn_cand(
                "Racheal Kimberling", "https://ftn.example/b",
            )]),
        })
        self.assertEqual(result["status"], "success")
        assert_searched_both(self, result)
        self.assertEqual(len(result["candidates"]), 2)
        self.assertEqual(result["selected"]["searched_surname"], "Kimberling")
        self.assertEqual(
            result["selected"]["variant_source"], "investigator_seed"
        )
        verdict = result["verification"]["chosen_verdict"]
        self.assertEqual(verdict["searched_surname"], "Kimberling")
        self.assertEqual(verdict["matched_variant"]["surname"], "Kimberling")
        search_calls = [c for c in calls if "genealogy" in c]
        self.assertEqual(len(search_calls), 2)

    def test_same_record_deduped_with_also_found_via(self) -> None:
        cand = ftn_cand("Racheal Strickland", "https://ftn.example/same")
        result, _calls = self._run(
            {"Strickland": (200, [cand]), "Kimberling": (200, [cand])},
            profile=ftn_profile("Racheal Strickland"),
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["also_found_via"], ["Kimberling"])
        self.assertEqual(
            result["candidates"][0]["searched_surname"], "Strickland"
        )

    def test_single_surname_unchanged(self) -> None:
        result, calls = self._run(
            {"Strickland": (200, [ftn_cand(
                "Racheal Strickland", "https://ftn.example/a",
            )])},
            profile=ftn_profile("Racheal Strickland"),
            facts=plain_facts(),
        )
        self.assertEqual(result["status"], "success")
        # Warmup + one search + one profile fetch, as before.
        self.assertEqual(len(calls), 3)
        self.assertEqual(
            [e["surname"] for e in result["searched_names"]], ["Strickland"]
        )

    def test_one_form_http_failure_keeps_pool(self) -> None:
        result, _calls = self._run({
            "Strickland": (500, []),
            "Kimberling": (200, [ftn_cand(
                "Racheal Kimberling", "https://ftn.example/b",
            )]),
        })
        self.assertEqual(result["status"], "success")
        assert_searched_both(self, result)

    def test_all_forms_http_fail_errors(self) -> None:
        result, _calls = self._run({
            "Strickland": (500, []), "Kimberling": (503, []),
        })
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error"], "search HTTP 500")
        self.assertEqual(
            [e["surname"] for e in result["searched_names"]],
            ["Strickland", "Kimberling"],
        )

    def test_lone_form_exception_still_propagates(self) -> None:
        with self.assertRaises(RuntimeError):
            self._run({"Strickland": ("raise", [])}, facts=plain_facts())

    def test_direct_fetch_annotation(self) -> None:
        result, _calls = self._run(
            {}, profile=ftn_profile("Racheal Strickland"),
            direct_url="https://ftn.example/stored",
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["searched_names"], [])
        self.assertEqual(result["verification"]["searched_names"], [])
        self.assertEqual(result["selected"]["searched_surname"], "")
        self.assertEqual(result["selected"]["also_found_via"], [])


# ----------------------------------------------------------------- Nuwber

BLOCKED_HTML = "<html><body>Sorry, you have been blocked</body></html>"


def nuwber_list(entries) -> str:
    """Nuwber list page for (person_id, name, age, city, state)."""
    cards = "".join(
        f'<div><a href="/person/{pid}">{name}</a>'
        f"<p>{age} years old {city}, {state}</p></div>"
        for pid, name, age, city, state in entries
    )
    return f"<html><body>{cards}</body></html>"


def nuwber_detail(name) -> str:
    return (
        f"<html><body><h1>{name}</h1><p>40 years old</p>"
        "<table>"
        "<tr><th>Date of Birth</th><td>January 5, 1986</td></tr>"
        "<tr><th>Current Address</th>"
        "<td>123 Main St, Terre Haute, IN 47801</td></tr>"
        "</table></body></html>"
    )


class NuwberVariantTests(unittest.TestCase):
    def _run(self, pages, details=None, facts=None, **kwargs):
        nuwber = _load_scraper("nuwber")
        calls = []

        def fake_fetch(url, **_kw):
            calls.append(url)
            for marker, html in (details or {}).items():
                if marker in url:
                    return html
            for marker, html in pages.items():
                if marker in url:
                    return html
            return None

        with mock.patch.object(nuwber, "_fetch_cdp", side_effect=fake_fetch):
            result = nuwber.search_person(
                "Racheal", "Strickland", age=40, city="Terre Haute",
                state="IN", subject_facts=facts or variant_facts(),
                **kwargs,
            )
        return result, calls

    def test_two_surnames_searched_pooled_annotated(self) -> None:
        result, calls = self._run(
            {
                "racheal-strickland": nuwber_list(
                    [("a" * 24, "Racheal Strickland", 65, "Indianapolis", "IN")]
                ),
                "racheal-kimberling": nuwber_list(
                    [("b" * 24, "Racheal Kimberling", 40, "Terre Haute", "IN")]
                ),
            },
            details={"b" * 24: nuwber_detail("Racheal Kimberling")},
        )
        self.assertIsNone(result["error"])
        assert_searched_both(self, result)
        self.assertEqual(len(result["candidates"]), 2)
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["name"], "Racheal Kimberling")
        self.assertEqual(result["chosen"]["searched_surname"], "Kimberling")
        self.assertEqual(
            result["chosen"]["variant_source"], "investigator_seed"
        )
        verdict = result["verification"]["chosen_verdict"]
        self.assertEqual(verdict["searched_surname"], "Kimberling")
        self.assertEqual(verdict["matched_variant"]["surname"], "Kimberling")
        list_calls = [c for c in calls if "/name/" in c]
        self.assertEqual(len(list_calls), 2)

    def test_same_record_deduped_with_also_found_via(self) -> None:
        page = nuwber_list(
            [("c" * 24, "Racheal Strickland", 40, "Terre Haute", "IN")]
        )
        result, _calls = self._run(
            {"racheal-strickland": page, "racheal-kimberling": page},
            details={"c" * 24: nuwber_detail("Racheal Strickland")},
        )
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["also_found_via"], ["Kimberling"])
        self.assertIsNotNone(result["chosen"])

    def test_single_surname_unchanged(self) -> None:
        result, calls = self._run(
            {"racheal-strickland": nuwber_list(
                [("a" * 24, "Racheal Strickland", 40, "Terre Haute", "IN")]
            )},
            details={"a" * 24: nuwber_detail("Racheal Strickland")},
            facts=plain_facts(),
        )
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(
            [e["surname"] for e in result["searched_names"]], ["Strickland"]
        )
        self.assertEqual(len([c for c in calls if "/name/" in c]), 1)

    def test_one_form_blocked_keeps_pool(self) -> None:
        result, _calls = self._run(
            {
                "racheal-strickland": BLOCKED_HTML,
                "racheal-kimberling": nuwber_list(
                    [("b" * 24, "Racheal Kimberling", 40, "Terre Haute", "IN")]
                ),
            },
            details={"b" * 24: nuwber_detail("Racheal Kimberling")},
        )
        self.assertIsNone(result["error"])
        self.assertIsNotNone(result["chosen"])
        assert_searched_both(self, result)

    def test_all_forms_blocked_errors(self) -> None:
        result, _calls = self._run({
            "racheal-strickland": BLOCKED_HTML,
            "racheal-kimberling": BLOCKED_HTML,
        })
        self.assertIn("blocked", result["error"])
        self.assertIsNone(result["chosen"])
        assert_searched_both(self, result)

    def test_direct_fetch_annotation(self) -> None:
        direct = "https://nuwber.com/person/" + "c" * 24
        result, _calls = self._run(
            {}, details={"c" * 24: nuwber_detail("Racheal Strickland")},
            direct_url=direct,
        )
        self.assertEqual(result["searched_names"], [])
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["searched_surname"], "")
        self.assertEqual(result["chosen"]["also_found_via"], [])


# --------------------------------------------------------- FastPeopleSearch

INTERSTITIAL_HTML = "<html><body>Just a moment...</body></html>"


def fps_card(name, pid, age=40, city="Terre Haute", state="IN") -> str:
    slug = name.lower().replace(" ", "-")
    return (
        f'<div class="card-block"><a href="/{slug}_id_{pid}">{name}</a>'
        f"<span>Age {age} • {city}, {state}</span>"
        f"<span>Addresses:</span><span>{city}, {state}</span></div>"
    )


def fps_page(cards) -> str:
    return "<html><body>" + "".join(cards) + "</body></html>"


def fps_detail(name) -> str:
    return (
        f"<html><body><h2>Full Name: {name}</h2>"
        "<p>Age 40, Born January 1986</p>"
        "<p>Lives in Terre Haute, IN</p>"
        "<h2>Current Address</h2>"
        "<div><span>123 Main St</span>"
        "<span>Terre Haute IN 47801</span></div>"
        "</body></html>"
    )


class FpsVariantTests(unittest.TestCase):
    def _run(self, city_pages, national_pages, details=None,
             facts=None, **kwargs):
        fps = _load_scraper("fastpeoplesearch")
        calls = []

        def fake_fetch(url, **_kw):
            calls.append(url)
            for marker, html in (details or {}).items():
                if marker in url:
                    return html
            surname = "kimberling" if "kimberling" in url else "strickland"
            if "_in-terre-haute" in url:
                return city_pages.get(surname)
            return national_pages.get(surname)

        with mock.patch.object(fps, "_fetch_cdp", side_effect=fake_fetch):
            result = fps.search_person(
                "Racheal", "Strickland", age=40, city="Terre Haute",
                state="IN", subject_facts=facts or variant_facts(),
                **kwargs,
            )
        return result, calls

    def test_city_pool_two_surnames_national_skipped(self) -> None:
        result, calls = self._run(
            city_pages={
                "strickland": fps_page([fps_card(
                    "Racheal Strickland", "G1", age=65, city="Indianapolis",
                )]),
                "kimberling": fps_page([fps_card("Racheal Kimberling", "G2")]),
            },
            national_pages={},
            details={"G2": fps_detail("Racheal Kimberling")},
        )
        self.assertIsNone(result["error"])
        assert_searched_both(self, result)
        self.assertEqual(len(result["candidates"]), 2)
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["name"], "Racheal Kimberling")
        self.assertEqual(result["chosen"]["searched_surname"], "Kimberling")
        verdict = result["verification"]["chosen_verdict"]
        self.assertEqual(verdict["searched_surname"], "Kimberling")
        self.assertEqual(verdict["matched_variant"]["surname"], "Kimberling")
        national_calls = [
            c for c in calls
            if "/name/" in c and "_in-terre-haute" not in c
        ]
        self.assertEqual(national_calls, [])

    def test_national_merge_when_city_verifies_nobody(self) -> None:
        empty = fps_page([])
        result, calls = self._run(
            city_pages={"strickland": empty, "kimberling": empty},
            national_pages={
                "strickland": fps_page([fps_card(
                    "Racheal Strickland", "G1", age=65, city="Indianapolis",
                )]),
                "kimberling": fps_page([fps_card("Racheal Kimberling", "G2")]),
            },
            details={"G2": fps_detail("Racheal Kimberling")},
        )
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["searched_surname"], "Kimberling")
        assert_searched_both(self, result)
        self.assertEqual(len(result["candidates"]), 2)

    def test_same_record_deduped_with_also_found_via(self) -> None:
        card = fps_card("Racheal Strickland", "G9")
        result, _calls = self._run(
            city_pages={
                "strickland": fps_page([card]),
                "kimberling": fps_page([card]),
            },
            national_pages={},
            details={"G9": fps_detail("Racheal Strickland")},
        )
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["candidates"][0]["also_found_via"], ["Kimberling"])
        self.assertIsNotNone(result["chosen"])

    def test_single_surname_unchanged(self) -> None:
        result, calls = self._run(
            city_pages={
                "strickland": fps_page([fps_card("Racheal Strickland", "G1")]),
            },
            national_pages={},
            details={"G1": fps_detail("Racheal Strickland")},
            facts=plain_facts(),
        )
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(
            [e["surname"] for e in result["searched_names"]], ["Strickland"]
        )
        search_calls = [c for c in calls if "/name/" in c]
        self.assertEqual(len(search_calls), 1)
        self.assertIn("_in-terre-haute", search_calls[0])

    def test_one_form_failure_keeps_pool(self) -> None:
        result, _calls = self._run(
            city_pages={
                "strickland": INTERSTITIAL_HTML,
                "kimberling": fps_page([fps_card("Racheal Kimberling", "G2")]),
            },
            national_pages={"strickland": INTERSTITIAL_HTML},
            details={"G2": fps_detail("Racheal Kimberling")},
        )
        self.assertIsNone(result["error"])
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["searched_surname"], "Kimberling")
        assert_searched_both(self, result)

    def test_all_forms_fail_errors(self) -> None:
        result, _calls = self._run(
            city_pages={
                "strickland": INTERSTITIAL_HTML,
                "kimberling": INTERSTITIAL_HTML,
            },
            national_pages={
                "strickland": INTERSTITIAL_HTML,
                "kimberling": INTERSTITIAL_HTML,
            },
        )
        self.assertIn("Cloudflare check did not clear", result["error"])
        self.assertEqual(result["candidates"], [])
        assert_searched_both(self, result)

    def test_direct_fetch_annotation(self) -> None:
        fps = _load_scraper("fastpeoplesearch")
        direct = "https://www.fastpeoplesearch.com/racheal-strickland_id_G5"
        with mock.patch.object(
            fps, "_fetch_cdp", return_value=fps_detail("Racheal Strickland")
        ):
            result = fps.search_person(
                "Racheal", "Strickland", age=40, city="Terre Haute",
                state="IN", subject_facts=variant_facts(),
                direct_url=direct,
            )
        self.assertEqual(result["searched_names"], [])
        self.assertEqual(result["verification"]["searched_names"], [])
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["searched_surname"], "")
        self.assertEqual(result["chosen"]["also_found_via"], [])


if __name__ == "__main__":
    unittest.main()
