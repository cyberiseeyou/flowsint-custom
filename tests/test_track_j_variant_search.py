"""Track J surname-variant searching + auto-discovery tests.

Covers the court/marriage/memorial slice:

- mlpl: variant search pools + dedupes by LicenseID, spouse
  found when the subject is an applicant under a variant
  surname, single-surname behavior preserved.
- judyrecords / findagrave / legacy: variant pooling smoke
  tests with stubbed fetches (annotations, dedupe, searched_names).
- individual_to_imll: subject applicant under another surname
  adds a marriage_license variant; the spouse surname adds an
  inferred variant; outcome notes record the additions.
- individual_to_mycase: a dissolution whose subject party
  entry carries a different surname adds a mycase_dissolution
  variant with the case citation; the counterparty alone never
  adds one; a marriage case uses mycase_marriage.

Run: cd tests && /tmp/jvenv/bin/python -m unittest test_track_j_variant_search -v
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scrapers"))
sys.path.insert(0, str(ROOT / "enrichers"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

# mlpl imports httpx + lxml at module level; the test venv has
# neither. Stub both (the mlpl tests patch the per-form search,
# so no real HTTP or HTML parsing runs through them).
if importlib.util.find_spec("httpx") is None:
    _httpx = types.ModuleType("httpx")

    class _HTTPError(Exception):
        pass

    class _Client:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        def __enter__(self) -> "_Client":
            return self

        def __exit__(self, *a: Any) -> bool:
            return False

    class _URL:
        def __init__(self, url: str) -> None:
            self.url = url

        def join(self, other: str) -> str:
            return other

    _httpx.HTTPError = _HTTPError  # type: ignore[attr-defined]
    _httpx.Client = _Client  # type: ignore[attr-defined]
    _httpx.URL = _URL  # type: ignore[attr-defined]
    sys.modules["httpx"] = _httpx
if importlib.util.find_spec("lxml") is None:
    _lxml = types.ModuleType("lxml")
    _html = types.ModuleType("lxml.html")
    _html.fromstring = lambda s: (_ for _ in ()).throw(  # type: ignore[attr-defined]
        AssertionError("lxml stub: parsing not available in tests")
    )
    _lxml.html = _html  # type: ignore[attr-defined]
    sys.modules["lxml"] = _lxml
    sys.modules["lxml.html"] = _html

FACTS: Dict[str, Any] = {
    "first": "Racheal",
    "last": "Kimberling",
    "name_variants": [
        {"surname": "Strickland", "source": "investigator_seed"},
    ],
    "cities": ["Terre Haute"],
    "states": ["IN"],
    "birth_year": 1985,
    "birth_year_exact": True,
}


def _fake_chrome_cdp(page: Any = None) -> types.ModuleType:
    """chrome_cdp stub whose ChromeSession yields a fake browser."""
    mod = types.ModuleType("chrome_cdp")

    class _Ctx:
        def new_page(self) -> Any:
            return page

    class _Browser:
        contexts = [_Ctx()]

    class ChromeSession:
        def __enter__(self) -> _Browser:
            return _Browser()

        def __exit__(self, *a: Any) -> bool:
            return False

    mod.ChromeSession = ChromeSession  # type: ignore[attr-defined]
    return mod


class MlplVariantTests(unittest.TestCase):
    def setUp(self) -> None:
        import mlpl

        self.mlpl = mlpl

    def _rec(self, lid: str, a1: str, a2: str) -> Any:
        return self.mlpl.MarriageRecord(
            license_id=lid, applicant1=a1, applicant2=a2,
            marriage_date="06/01/2010", county="Vigo",
        )

    def test_variant_search_pools_and_dedupes(self) -> None:
        mlpl = self.mlpl
        rec1 = self._rec("1", "KIMBERLING, RACHEAL", "STRICKLAND, JOHN")
        rec1_dup = self._rec("1", "KIMBERLING, RACHEAL", "STRICKLAND, JOHN")
        rec2 = self._rec("2", "STRICKLAND, RACHEAL", "DOE, JOHN")

        def fake_form(client: Any, form: Dict[str, Any], first_name: Any, **kw: Any) -> List[Any]:
            if form["surname"] == "Kimberling":
                rec1.searched_surname = "Kimberling"
                rec1.variant_source = "primary"
                return [rec1]
            rec1_dup.searched_surname = "Strickland"
            rec1_dup.variant_source = "investigator_seed"
            rec2.searched_surname = "Strickland"
            rec2.variant_source = "investigator_seed"
            return [rec1_dup, rec2]

        with mock.patch.object(mlpl, "_search_one_form", side_effect=fake_form):
            records = mlpl.search_licenses(
                "Kimberling", "Racheal", fetch_detail=False,
                subject_facts=FACTS,
            )
        self.assertEqual([r.license_id for r in records], ["1", "2"])
        self.assertEqual(records[0].searched_surname, "Kimberling")
        self.assertEqual(records[0].also_found_via, ["Strickland"])
        self.assertEqual(records[1].searched_surname, "Strickland")
        self.assertEqual(records[1].variant_source, "investigator_seed")
        self.assertEqual(records[1].to_dict()["searched_surname"], "Strickland")

    def test_single_surname_search_unchanged(self) -> None:
        mlpl = self.mlpl
        seen_forms: List[str] = []

        def fake_form(client: Any, form: Dict[str, Any], first_name: Any, **kw: Any) -> List[Any]:
            seen_forms.append(form["surname"])
            return []

        with mock.patch.object(mlpl, "_search_one_form", side_effect=fake_form):
            records = mlpl.search_licenses(
                "Kimberling", "Racheal", fetch_detail=False,
            )
        self.assertEqual(records, [])
        self.assertEqual(seen_forms, ["Kimberling"])

    def test_spouse_found_when_subject_under_variant(self) -> None:
        mlpl = self.mlpl
        rec = self._rec("2", "STRICKLAND, RACHEAL", "DOE, JOHN")
        self.assertEqual(
            mlpl.record_spouse(rec, "Kimberling", "Racheal", subject_facts=FACTS),
            "DOE, JOHN",
        )
        self.assertEqual(
            mlpl.subject_applicant(rec, "Kimberling", "Racheal", subject_facts=FACTS),
            "STRICKLAND, RACHEAL",
        )
        # The searched-surname annotation alone also identifies
        # the subject (host direct-fetch without facts).
        rec.searched_surname = "Strickland"
        rec.variant_source = "investigator_seed"
        self.assertEqual(
            mlpl.record_spouse(rec, "Kimberling", "Racheal"),
            "DOE, JOHN",
        )
        # Primary-surname behavior preserved.
        rec2 = self._rec("3", "KIMBERLING, RACHEAL", "DOE, JOHN")
        self.assertEqual(
            mlpl.record_spouse(rec2, "Kimberling", "Racheal"), "DOE, JOHN"
        )
        # A different Racheal (surname not a subject form) is not
        # the subject.
        rec3 = self._rec("4", "SMITH, RACHEAL", "DOE, JOHN")
        self.assertIsNone(
            mlpl.record_spouse(rec3, "Kimberling", "Racheal", subject_facts=FACTS)
        )

    def test_searched_names_for(self) -> None:
        names = self.mlpl.searched_names_for("Racheal", "Kimberling", FACTS)
        self.assertEqual(
            names,
            [
                {"surname": "Kimberling", "full_name": "Racheal Kimberling",
                 "source": "primary"},
                {"surname": "Strickland", "full_name": "Racheal Strickland",
                 "source": "investigator_seed"},
            ],
        )


def _judy_results_html(record_id: str, caption: str, case_no: str) -> str:
    return f"""
    <html><body>
    <div>Page 1 of 3 of 25 total results</div>
    <div class="searchResultItem">
      <a href="/record/{record_id}">Indiana Court Record</a>
      <div class="snippet">{caption} Case Type: Dissolution Date Filed: 03/01/2022 Case Number: {case_no} Party Information</div>
    </div>
    </body></html>
    """


class JudyVariantTests(unittest.TestCase):
    def test_variant_pooling_and_dedupe(self) -> None:
        import judyrecords

        class FakePage:
            url = "https://www.judyrecords.com/getSearchResults/?page=1"

            def goto(self, *a: Any, **k: Any) -> None:
                pass

            def wait_for_timeout(self, *a: Any) -> None:
                pass

            def content(self) -> str:
                return "<html><body><article class='record'></article></body></html>"

            def close(self) -> None:
                pass

        def fake_search(page: Any, query: str) -> str:
            if "Strickland" in query:
                # Same case 111 (dup) plus a Strickland-only case.
                return _judy_results_html(
                    "111", "Racheal Strickland v. John Strickland",
                    "84D01-2203-DN-000111",
                ).replace(
                    "</body>",
                    _judy_results_html(
                        "222", "Racheal Strickland v. John Strickland",
                        "84D01-2203-DN-000222",
                    ).split('<div class="searchResultItem">')[1].join(
                        ['<div class="searchResultItem">', "</body>"]
                    ),
                )
            return _judy_results_html(
                "111", "Racheal Kimberling v. John Strickland",
                "84D01-2203-DN-000111",
            )

        with mock.patch.dict(sys.modules, {"chrome_cdp": _fake_chrome_cdp(FakePage())}):
            with mock.patch.object(judyrecords, "_run_search", side_effect=fake_search):
                result = judyrecords.search_cases(
                    "Racheal", "Kimberling", subject_facts=FACTS,
                )
        self.assertIsNone(result["error"], result["error"])
        ids = [c["record_id"] for c in result["cases"]]
        self.assertEqual(sorted(ids), ["111", "222"])
        by_id = {c["record_id"]: c for c in result["cases"]}
        self.assertEqual(by_id["111"]["searched_surname"], "Kimberling")
        self.assertEqual(by_id["111"].get("also_found_via"), ["Strickland"])
        self.assertEqual(by_id["222"]["searched_surname"], "Strickland")
        self.assertEqual(by_id["222"]["variant_source"], "investigator_seed")
        self.assertEqual(
            [n["surname"] for n in result["searched_names"]],
            ["Kimberling", "Strickland"],
        )
        self.assertTrue(any("Kimberling" in q for q in result["queries_used"]))
        self.assertTrue(any("Strickland" in q for q in result["queries_used"]))
        self.assertEqual(result["totals_by_surname"]["Strickland"], 25)


def _fag_search_html(mid: str, name: str, years: str) -> str:
    return f"""
    <html><body>
    <div class="memorial-item">
      <a href="/memorial/{mid}/racheal-strickland">
        <h2 class="name-grave"><i>{name}</i></h2>
      </a>
      <span>{years}</span>
      <a href="/cemetery/55/highland">Highland Cemetery, Terre Haute</a>
    </div>
    </body></html>
    """


class FindAGraveVariantTests(unittest.TestCase):
    def test_variant_search_finds_married_name_memorial(self) -> None:
        import findagrave

        memorial_html = """
        <html><head><title>Racheal Strickland (1985-2020)</title></head>
        <body><div>Birth 1985 Terre Haute Death 2020 Terre Haute</div></body></html>
        """

        def fake_fetch(self: Any, browser: Any, url: str) -> str:
            if "/memorial/search" in url:
                if "lastname=Strickland" in url:
                    return _fag_search_html("999", "Racheal Strickland", "1985 - 2020")
                return "<html><body>no results</body></html>"
            return memorial_html

        with mock.patch.dict(sys.modules, {"chrome_cdp": _fake_chrome_cdp()}):
            with mock.patch.object(findagrave.FindAGrave, "_fetch", fake_fetch):
                result = findagrave.FindAGrave().search(
                    "Racheal", "Kimberling", birth_year=1985,
                    location="Terre Haute", subject_facts=FACTS,
                )
        self.assertIsNone(result["error"], result["error"])
        self.assertEqual(len(result["candidates"]), 1)
        cand = result["candidates"][0]
        self.assertEqual(cand["searched_surname"], "Strickland")
        self.assertEqual(cand["variant_source"], "investigator_seed")
        self.assertTrue(cand["name_agrees"])
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["searched_surname"], "Strickland")
        self.assertEqual(
            [n["surname"] for n in result["searched_names"]],
            ["Kimberling", "Strickland"],
        )


def _legacy_search_html(records: List[Dict[str, Any]]) -> str:
    data = {"props": {"pageProps": {"results": records}}}
    return (
        '<html><body><script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(data)
        + "</script></body></html>"
    )


class LegacyVariantTests(unittest.TestCase):
    def test_variant_pooling_dedupe_and_choice(self) -> None:
        import legacy

        weak = {
            "name": "Racheal Kimberling", "deathDate": "2020",
            "location": "Terre Haute, IN",
            "obituary": "Racheal Kimberling, of Terre Haute, IN, passed away in 2020. Born in 1970.",
            "personId": "111", "slug": "racheal-kimberling",
        }
        strong = {
            "name": "Racheal Strickland", "deathDate": "2020",
            "location": "Terre Haute, IN",
            "obituary": "Racheal Strickland, of Terre Haute, IN, passed away in 2020. Born in 1985.",
            "personId": "222", "slug": "racheal-strickland",
        }
        detail_html = """
        <html><body><main>
        <h1>Racheal Strickland Obituary, Age 35 - May 9, 2020 - Terre Haute, Indiana</h1>
        <p>Racheal Strickland passed away on May 9, 2020. She is survived by her husband John.</p>
        </main></body></html>
        """

        def fake_fetch(url: str) -> Any:
            if "/obituaries/search" in url:
                if "Strickland" in url:
                    return _legacy_search_html([strong, weak])
                return _legacy_search_html([weak])
            return detail_html

        with mock.patch.object(legacy, "fetch_page", side_effect=fake_fetch):
            result = legacy.search_obituaries(
                "Racheal", "Kimberling", city="Terre Haute", state="IN",
                birth_year=1985, subject_facts=FACTS,
            )
        self.assertIsNone(result["error"], result["error"])
        urls = [c["url"] for c in result["candidates"]]
        self.assertEqual(len(urls), 2)  # weak deduped across forms
        by_name = {c["name"]: c for c in result["candidates"]}
        self.assertEqual(by_name["Racheal Kimberling"].get("also_found_via"), ["Strickland"])
        self.assertEqual(by_name["Racheal Strickland"]["searched_surname"], "Strickland")
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["chosen"]["name"], "Racheal Strickland")
        self.assertEqual(result["chosen"]["searched_surname"], "Strickland")
        self.assertEqual(
            [n["surname"] for n in result["searched_names"]],
            ["Kimberling", "Strickland"],
        )


import enricher_harness as harness  # noqa: E402

HANDLES = harness.install_stubs()
T = HANDLES["types"]
OC = HANDLES["osint_common"]


def _subject() -> Any:
    return T["Individual"](
        full_name="Racheal Kimberling", first_name="Racheal",
        last_name="Kimberling", investigation_role="primary_subject",
        enrichment_allowed=True,
    )


def _run_enricher(path: str, subject: Any, response: Dict[str, Any]) -> Any:
    cls = harness.load_enricher(path)
    module = sys.modules[cls.__module__]
    calls: List[Dict[str, Any]] = []

    def fake_post(url: str, payload: Dict[str, Any], timeout: float = 300) -> Any:
        calls.append({"url": url, "payload": payload})
        return 200, response

    module.host_api_post = fake_post
    enricher = cls()
    asyncio.run(enricher.execute([subject]))
    enricher._host_calls = calls
    return enricher


class ImllVariantTests(unittest.TestCase):
    def test_subject_under_variant_and_spouse_surname(self) -> None:
        subject = _subject()
        response = {
            "records": [{
                "license_number": "ML-2010-55",
                "license_id": "55",
                "marriage_date": "2010-06-01",
                "issuing_county": "Vigo",
                "applicant_1": "STRICKLAND, RACHEAL",
                "applicant_2": "DOE, JOHN",
                "spouse": "",
                "officiant": "",
                "record_url": "https://mlpl.example/55",
                "searched_surname": "Strickland",
                "variant_source": "investigator_seed",
            }],
            "searched_names": [
                {"surname": "Kimberling", "full_name": "Racheal Kimberling", "source": "primary"},
                {"surname": "Strickland", "full_name": "Racheal Strickland", "source": "investigator_seed"},
            ],
        }
        enr = _run_enricher(
            "enrichers/individual/individual_to_imll.py", subject, response
        )
        # Assert on the stored name_variants JSON (what
        # add_name_variant wrote). NOTE: osint_common's
        # name_variants_for read-back currently lets the flat
        # alternate_surnames list outrank inferred structured
        # entries (richness ordering), degrading inferred
        # provenance — parent-owned fix pending.
        stored = {v["surname"]: v for v in json.loads(subject.name_variants)}
        self.assertIn("Strickland", stored)
        self.assertEqual(stored["Strickland"]["source"], "marriage_license")
        self.assertFalse(stored["Strickland"]["inferred"])
        self.assertIn("ML-2010-55", stored["Strickland"]["citation"])
        self.assertIn("Doe", stored)
        self.assertTrue(stored["Doe"]["inferred"])
        self.assertIn("ML-2010-55", stored["Doe"]["citation"])
        # Surname presence survives read-back for searching.
        self.assertEqual(
            sorted(OC.alternate_surnames_for(subject)), ["Doe", "Strickland"]
        )
        # Subject identified under Strickland: legal name set,
        # spouse is John Doe (not the subject herself).
        self.assertEqual(subject.legal_name, "Racheal Strickland")
        spouse = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "John Doe"
        )
        self.assertEqual(spouse.legal_name, "John Doe")
        married = [r for r in enr.created_relationships if r["label"] == "MARRIED_TO"]
        self.assertEqual(len(married), 1)
        # Outcome notes record the additions.
        outcome = enr._job_outcome
        self.assertEqual(outcome["status"], "succeeded")
        added = {n["surname"] for n in outcome["name_variants_added"]}
        self.assertEqual(added, {"Strickland", "Doe"})
        # Payload carries subject facts for host variant search.
        payload = enr._host_calls[0]["payload"]
        self.assertIn("subject_facts", payload)

    def test_spouse_surname_inferred_from_primary_license(self) -> None:
        subject = _subject()
        response = {
            "records": [{
                "license_number": "ML-2010-56",
                "marriage_date": "2010-06-01",
                "issuing_county": "Vigo",
                "applicant_1": "KIMBERLING, RACHEAL",
                "applicant_2": "STRICKLAND, JOHN",
                "spouse": "STRICKLAND, JOHN",
                "officiant": "",
                "record_url": "https://mlpl.example/56",
            }],
        }
        enr = _run_enricher(
            "enrichers/individual/individual_to_imll.py", subject, response
        )
        stored = {v["surname"]: v for v in json.loads(subject.name_variants)}
        self.assertEqual(set(stored), {"Strickland"})
        self.assertTrue(stored["Strickland"]["inferred"])
        self.assertIn("spouse", stored["Strickland"]["citation"].lower())
        self.assertEqual(subject.legal_name, "Racheal Kimberling")
        self.assertEqual(enr._job_outcome["status"], "succeeded")


class MyCaseVariantTests(unittest.TestCase):
    def _dissolution(self, case_type: str = "Dissolution of Marriage") -> Dict[str, Any]:
        return {
            "processed": [{
                "case_number": "84D01-2203-DN-000777",
                "status": "Closed",
                "court": "Vigo Superior Court 1",
                "filing_date": "2022-03-01",
                "case_type": case_type,
                "parties": ["Racheal Strickland", "John Strickland"],
                "party_details": [
                    {"name": "STRICKLAND, RACHEAL", "role": "Petitioner"},
                    {"name": "STRICKLAND, JOHN", "role": "Respondent"},
                ],
                "charges": [],
                "docket_text": "",
                "detail_url": "https://mycase.example/case/777",
                "record_url": "https://mycase.example/case/777",
            }],
        }

    def test_dissolution_party_surname_adds_variant(self) -> None:
        subject = _subject()
        enr = _run_enricher(
            "enrichers/individual/individual_to_mycase.py",
            subject, self._dissolution(),
        )
        variants = {v["surname"]: v for v in OC.name_variants_for(subject)}
        self.assertIn("Strickland", variants)
        self.assertEqual(variants["Strickland"]["source"], "mycase_dissolution")
        self.assertFalse(variants["Strickland"]["inferred"])
        self.assertIn("84D01-2203-DN-000777", variants["Strickland"]["citation"])
        self.assertEqual(
            variants["Strickland"]["source_url"],
            "https://mycase.example/case/777",
        )
        self.assertEqual(subject.legal_name, "Racheal Strickland")
        # The subject party entry is the subject, not a separate
        # related person; the counterparty is the former spouse.
        individuals = [
            n for n in enr.created_nodes if type(n).__name__ == "Individual"
        ]
        names = sorted(getattr(n, "full_name", "") for n in individuals)
        self.assertEqual(names, ["John Strickland", "Racheal Kimberling"])
        married = [r for r in enr.created_relationships if r["label"] == "MARRIED_TO"]
        self.assertEqual(len(married), 1)
        outcome = enr._job_outcome
        self.assertEqual(outcome["status"], "succeeded")
        self.assertEqual(outcome["name_variants_added"][0]["surname"], "Strickland")
        self.assertEqual(
            outcome["name_variants_added"][0]["case_number"],
            "84D01-2203-DN-000777",
        )
        payload = enr._host_calls[0]["payload"]
        self.assertIn("subject_facts", payload)

    def test_counterparty_alone_never_adds_variant(self) -> None:
        subject = T["Individual"](
            full_name="Jane Q Public", first_name="Jane", middle_name="Q",
            last_name="Public", investigation_role="primary_subject",
            enrichment_allowed=True,
        )
        response = {
            "processed": [{
                "case_number": "84D01-2001-DN-000001",
                "status": "Closed", "court": "Vigo Superior Court 1",
                "filing_date": "2020-01-15",
                "case_type": "Dissolution of Marriage",
                "parties": ["Jane Q Public", "John Doe"],
                "party_details": [
                    {"name": "PUBLIC, JANE Q", "role": "Petitioner"},
                    {"name": "DOE, JOHN", "role": "Respondent"},
                ],
                "charges": [], "docket_text": "",
                "detail_url": "https://mycase.example/case/1",
            }],
        }
        enr = _run_enricher(
            "enrichers/individual/individual_to_mycase.py", subject, response
        )
        self.assertEqual(OC.name_variants_for(subject), [])
        self.assertIsNone(getattr(enr, "_job_outcome", None))

    def test_marriage_case_uses_mycase_marriage_source(self) -> None:
        subject = _subject()
        enr = _run_enricher(
            "enrichers/individual/individual_to_mycase.py",
            subject, self._dissolution(case_type="Marriage"),
        )
        variants = {v["surname"]: v for v in OC.name_variants_for(subject)}
        self.assertEqual(variants["Strickland"]["source"], "mycase_marriage")
        self.assertEqual(enr._job_outcome["status"], "succeeded")


if __name__ == "__main__":
    unittest.main()
