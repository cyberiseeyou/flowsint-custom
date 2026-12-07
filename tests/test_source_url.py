"""Track I1 tests: source-URL persistence + direct-fetch.

Covers the core source_url module (attach/union/direct/suspect),
entity-resolution merge union, ThatsThem city+state search URLs
and direct-fetch (mocked CDP fetch), TPS direct-fetch (search
must not run; gate rejects a contradicting record), enricher
persistence through the stub harness (TPS, ThatsThem, EmailRep),
direct-fetch suspect flagging, and the Document backfill.

Run: python3 -m unittest tests.test_source_url -v
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "scrapers"))

import enricher_harness as harness  # noqa: E402

HANDLES = harness.install_stubs()
T = HANDLES["types"]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


su = _load(
    "source_url_under_test",
    ROOT / "docker" / "patches" / "collections" / "flowsint-core"
    / "src" / "flowsint_core" / "core" / "source_url.py",
)

TPS_URL = "https://www.truepeoplesearch.com/find/person/abc123"
TT_URL = "https://thatsthem.com/name/Matthew-R-Conder"
REG_URL = "https://www.theknot.com/registry/jane-public-john-public"

VERIFIED = {
    "verified": True,
    "ambiguous": False,
    "chosen_verdict": {
        "verified": True, "score": 0.92, "name_agreement": "exact",
        "corroborators": ["age", "city_state"], "rejects": [],
        "reasons": ["name matches exactly"],
    },
    "candidate_verdicts": [],
}

REJECTED = {
    "verified": False,
    "ambiguous": False,
    "chosen_verdict": None,
    "candidate_verdicts": [],
    "detail_verdict": {
        "verified": False, "score": 0.2, "name_agreement": "exact",
        "corroborators": [], "rejects": ["birth_conflict"],
        "reasons": ["birth year 1950 conflicts with record 1980"],
    },
}


class CoreSourceUrlTests(unittest.TestCase):
    def test_attach_sets_primary_list_and_by_enricher(self) -> None:
        props: Dict[str, Any] = {}
        changed = su.attach_source_url(
            props, TPS_URL, enricher="individual_to_tps",
            source="truepeoplesearch",
        )
        self.assertTrue(changed)
        self.assertEqual(props["source_url"], TPS_URL)
        self.assertEqual(props["source_urls"], [TPS_URL])
        mapping = su.parse_source_url_by_enricher(
            props["source_url_by_enricher"]
        )
        self.assertEqual(mapping["individual_to_tps"], TPS_URL)

    def test_attach_is_idempotent(self) -> None:
        props: Dict[str, Any] = {}
        su.attach_source_url(props, TPS_URL, enricher="individual_to_tps")
        self.assertFalse(
            su.attach_source_url(props, TPS_URL, enricher="individual_to_tps")
        )

    def test_provenance_attach_skips_by_enricher(self) -> None:
        props: Dict[str, Any] = {}
        su.attach_source_url(
            props, TPS_URL, source="truepeoplesearch", own_record=False
        )
        self.assertEqual(props["source_urls"], [TPS_URL])
        self.assertNotIn("source_url_by_enricher", props)

    def test_union_merges_lists_and_maps(self) -> None:
        a: Dict[str, Any] = {}
        su.attach_source_url(a, TPS_URL, enricher="individual_to_tps")
        b: Dict[str, Any] = {}
        su.attach_source_url(b, TT_URL, enricher="individual_to_thatsthem")
        merged = su.union_source_url_props(a, b)
        self.assertEqual(set(merged["source_urls"]), {TPS_URL, TT_URL})
        mapping = su.parse_source_url_by_enricher(
            merged["source_url_by_enricher"]
        )
        self.assertEqual(mapping["individual_to_tps"], TPS_URL)
        self.assertEqual(mapping["individual_to_thatsthem"], TT_URL)

    def test_direct_url_for_by_enricher_then_source(self) -> None:
        props: Dict[str, Any] = {}
        su.attach_source_url(props, TT_URL, enricher="individual_to_thatsthem")
        self.assertEqual(
            su.direct_url_for(props, enricher="individual_to_thatsthem"),
            TT_URL,
        )
        self.assertEqual(
            su.direct_url_for(props, source="thatsthem"), TT_URL
        )
        self.assertIsNone(
            su.direct_url_for(props, enricher="individual_to_anywho")
        )

    def test_suspect_url_never_direct_fetched(self) -> None:
        props: Dict[str, Any] = {}
        su.attach_source_url(props, TT_URL, enricher="individual_to_thatsthem")
        su.mark_source_url_suspect(props, TT_URL, "gate rejected")
        self.assertTrue(props["source_url_suspect"])
        self.assertIsNone(
            su.direct_url_for(props, enricher="individual_to_thatsthem")
        )

    def test_record_url_from_result_prefers_record_url(self) -> None:
        self.assertEqual(
            su.record_url_from_result(
                {"record_url": TT_URL, "search_url": "https://x/search"}
            ),
            TT_URL,
        )
        self.assertEqual(
            su.record_url_from_result({"chosen": {"detail_url": TPS_URL}}),
            TPS_URL,
        )
        self.assertIsNone(su.record_url_from_result({}))


class MergeUnionTests(unittest.TestCase):
    def test_entity_resolution_merge_unions_urls(self) -> None:
        import entity_resolution as er

        canonical = {
            "full_name": "Jane Public",
            "source_url": TPS_URL,
            "source_urls": [TPS_URL],
            "source_url_by_enricher": json.dumps(
                {"individual_to_tps": TPS_URL}
            ),
            "collected_at": "2026-12-01T00:00:00Z",
        }
        duplicate = {
            "full_name": "Jane Public",
            "source_url": TT_URL,
            "source_urls": [TT_URL],
            "source_url_by_enricher": json.dumps(
                {"individual_to_thatsthem": TT_URL}
            ),
            "collected_at": "2026-12-02T00:00:00Z",
        }
        merged, _notes = er.merge_properties(canonical, duplicate)
        self.assertEqual(set(merged["source_urls"]), {TPS_URL, TT_URL})
        mapping = su.parse_source_url_by_enricher(
            merged["source_url_by_enricher"]
        )
        self.assertEqual(mapping["individual_to_tps"], TPS_URL)
        self.assertEqual(mapping["individual_to_thatsthem"], TT_URL)


class ThatsThemScraperTests(unittest.TestCase):
    def test_search_urls_carry_city_and_state(self) -> None:
        import thatsthem

        urls = thatsthem._search_urls(
            "Mathew", "Conder", "Terre Haute", "IN"
        )
        self.assertEqual(
            urls[0],
            "https://thatsthem.com/name/Mathew-Conder/IN/Terre-Haute",
        )
        self.assertIn("/IN", urls[0])
        self.assertIn("Terre-Haute", urls[0])
        self.assertEqual(
            urls[1], "https://thatsthem.com/name/Mathew-Conder/IN"
        )

    def test_fixture_cards_carry_record_url(self) -> None:
        import thatsthem

        html = (ROOT / "tests" / "fixtures" / "thatsthem_0.html").read_text()
        candidates = thatsthem.parse_search_html(html)
        self.assertTrue(candidates)
        self.assertEqual(candidates[0]["record_url"], TT_URL)

    def test_direct_fetch_skips_search_and_verifies(self) -> None:
        import thatsthem

        html = (ROOT / "tests" / "fixtures" / "thatsthem_0.html").read_text()
        fetched: List[str] = []

        def fake_fetch(url: str, wait_selector: str = "div.record"):
            fetched.append(url)
            return html

        with mock.patch.object(thatsthem, "_fetch_cdp", fake_fetch):
            result = thatsthem.search_person(
                "Matthew", "Conder",
                subject_facts={
                    "first": "Matthew", "last": "Conder",
                    "birth_year": 1980, "birth_month": 9,
                    "cities": ["Spencer"], "states": ["IN"],
                },
                direct_url=TT_URL,
            )
        self.assertEqual(fetched, [TT_URL])
        self.assertTrue(result["direct_fetch"])
        self.assertIsNotNone(result["chosen"])
        self.assertEqual(result["record_url"], TT_URL)

    def test_direct_fetch_gate_rejects_contradicting_record(self) -> None:
        import thatsthem

        html = (ROOT / "tests" / "fixtures" / "thatsthem_0.html").read_text()
        with mock.patch.object(
            thatsthem, "_fetch_cdp", lambda url, wait_selector="div.record": html
        ):
            result = thatsthem.search_person(
                "Matthew", "Conder",
                subject_facts={
                    "first": "Matthew", "last": "Conder",
                    "birth_year": 1950, "birth_month": 1,
                    "cities": ["Miami"], "states": ["FL"],
                },
                direct_url=TT_URL,
            )
        self.assertTrue(result["direct_fetch"])
        self.assertIsNone(result["chosen"])
        self.assertFalse(result["verification"]["verified"])
        self.assertIsNotNone(result["verification"].get("detail_verdict"))


class TpsDirectFetchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Other test modules stub sys.modules["tps"] at
        # collection time; load the real scraper explicitly.
        _load("tps", ROOT / "scrapers" / "tps.py")

    def _client(self, person: Dict[str, Any]):
        import tps

        client = tps.TruePeopleSearch(Path(tempfile.mkdtemp()))

        def boom(*_a: Any, **_k: Any) -> Any:
            raise AssertionError("search must not run on direct fetch")

        client.search = boom  # type: ignore[method-assign]

        def fake_attach(outcome, selected, *, subject_name, searched_location=None):
            outcome.person = dict(person)
            outcome.match_status = "selected"
            outcome.match_found = True
            outcome.detail_url = selected.detail_url

        client._attach_detail = fake_attach  # type: ignore[method-assign]
        return client

    def test_direct_fetch_verified_without_search(self) -> None:
        client = self._client({
            "name": "Jane Q Public", "age": 41, "born": "March 1985",
            "current_address": {
                "street": "1 Main St", "city": "Terre Haute",
                "state": "IN", "zip": "47805",
            },
            "detail_url": TPS_URL,
        })
        outcome = client.lookup(
            "Jane Q Public",
            citystatezip="Terre Haute, IN",
            query_age=41,
            direct_url=TPS_URL,
        )
        self.assertTrue(outcome.direct_fetch)
        self.assertEqual(outcome.direct_url, TPS_URL)
        self.assertEqual(outcome.match_status, "selected")
        self.assertTrue(outcome.verification["verified"])

    def test_direct_fetch_gate_rejects_contradicting_record(self) -> None:
        client = self._client({
            "name": "Jane Q Public", "age": 72, "born": "June 1953",
            "current_address": {
                "street": "9 Palm Ave", "city": "Miami",
                "state": "FL", "zip": "33101",
            },
            "detail_url": TPS_URL,
        })
        outcome = client.lookup(
            "Jane Q Public",
            citystatezip="Terre Haute, IN",
            query_age=41,
            subject_facts={
                "first": "Jane", "last": "Public", "age": 41,
                "birth_year": 1985, "birth_month": 3,
                "cities": ["Terre Haute"], "states": ["IN"],
            },
            direct_url=TPS_URL,
        )
        self.assertEqual(outcome.match_status, "no_match")
        self.assertFalse(outcome.match_found)
        self.assertIsNone(outcome.person)
        self.assertFalse(outcome.verification["verified"])
        self.assertIsNotNone(outcome.verification.get("detail_verdict"))


class RegistriesDirectFetchTests(unittest.TestCase):
    def _facts(self) -> Dict[str, Any]:
        return {
            "first": "Jane", "last": "Public",
            "cities": ["Terre Haute"], "states": ["IN"],
            "relative_names": ["John Public"],
        }

    def test_direct_fetch_skips_search_and_corroborates(self) -> None:
        import registries

        html = (
            "<html><head><title>Jane Q Public &amp; John Public "
            "Wedding Registry</title></head><body>"
            "<h1>Jane Q Public &amp; John Public</h1>"
            "<p>Wedding Date: June 6, 2026</p>"
            "<p>Terre Haute, IN</p>"
            "<p>Welcome to our wedding registry.</p>"
            "</body></html>"
        )
        calls: List[Any] = []

        def fake_fetch(url: str, timeout_ms: int = 60000, detail: bool = False):
            calls.append((url, detail))
            return html

        with mock.patch.object(registries, "_fetch_cdp", fake_fetch):
            result = registries.search_registries(
                "Jane", "Public", city="Terre Haute", state="IN",
                subject_facts=self._facts(), direct_url=REG_URL,
            )
        self.assertEqual(calls, [(REG_URL, True)])
        self.assertTrue(result["direct_fetch"])
        self.assertEqual(result["record_url"], REG_URL)
        self.assertEqual(len(result["registries"]), 1)
        registry = result["registries"][0]
        self.assertTrue(registry["corroborated"])
        self.assertEqual(registry["record_url"], REG_URL)
        self.assertEqual(registry["event_date"], "2026-06-06")
        self.assertTrue(result["verification"]["verified"])

    def test_direct_fetch_rejects_contradicting_registry(self) -> None:
        import registries

        html = (
            "<html><head><title>Mary Other &amp; Bob Other "
            "Wedding Registry</title></head><body>"
            "<h1>Mary Other &amp; Bob Other</h1>"
            "<p>Wedding Date: July 4, 2026</p>"
            "<p>Austin, TX</p>"
            "<p>Welcome to our wedding registry.</p>"
            "</body></html>"
        )
        calls: List[Any] = []

        def fake_fetch(url: str, timeout_ms: int = 60000, detail: bool = False):
            calls.append((url, detail))
            return html

        with mock.patch.object(registries, "_fetch_cdp", fake_fetch):
            result = registries.search_registries(
                "Jane", "Public", city="Terre Haute", state="IN",
                subject_facts=self._facts(), direct_url=REG_URL,
            )
        self.assertEqual(calls, [(REG_URL, True)])
        self.assertTrue(result["direct_fetch"])
        self.assertFalse(result["direct_verdict"]["verified"])
        self.assertFalse(result["verification"]["verified"])
        self.assertEqual(len(result["registries"]), 1)
        self.assertFalse(result["registries"][0]["corroborated"])


class _HostMock:
    """Host API mock returning per-path canned responses."""

    def __init__(self, responses: Dict[str, Any]) -> None:
        self.responses = responses
        self.payloads: Dict[str, Any] = {}
        self.calls: List[str] = []

    def post(self, url: str, json: Any = None, timeout: int = 300):
        path = "/" + url.rstrip("/").split("/")[-1]
        for known in self.responses:
            if url.endswith(known):
                path = known
                break
        self.calls.append(path)
        self.payloads[path] = json or {}

        class _Resp:
            status_code = 200

            def __init__(self, payload: Any) -> None:
                self._payload = payload

            def json(self) -> Any:
                return self._payload

        return _Resp(self.responses.get(path, {}))


def _run(path: str, inputs: List[Any], mock_host: _HostMock) -> Any:
    cls = harness.load_enricher(path)
    HANDLES["host_api_client"].post = mock_host.post
    enricher = cls()
    enricher._results = asyncio.run(enricher.execute(list(inputs)))
    return enricher


def _subject(**extra: Any) -> Any:
    return T["Individual"](
        full_name="Jane Q Public", first_name="Jane", middle_name="Q",
        last_name="Public", investigation_role="primary_subject",
        enrichment_allowed=True, age=41,
        place_of_residence="Terre Haute, IN",
        **extra,
    )


def _by_type(enricher: Any, type_name: str) -> List[Any]:
    return [
        n for n in enricher.created_nodes if type(n).__name__ == type_name
    ]


class EnricherPersistenceTests(unittest.TestCase):
    def test_tps_persists_record_url_on_created_nodes(self) -> None:
        person = {
            "name": "Jane Q Public", "born": "March 1985", "age": 41,
            "detail_url": TPS_URL,
            "phones": [{"number": "8125550100"}],
            "emails": ["jane@example.com"],
            "current_address": {
                "street": "1 Main St", "city": "Terre Haute",
                "state": "IN", "zip": "47805",
                "url": "https://www.truepeoplesearch.com/find/address/1-main",
            },
            "previous_addresses": [],
            "possible_relatives": [
                {"name": "John Public", "age": 45,
                 "url": "https://www.truepeoplesearch.com/find/person/john"}
            ],
            "possible_associates": [],
        }
        host = _HostMock({
            "/trigger-tps": {
                "match_found": True, "match_status": "selected",
                "person": person, "verification": VERIFIED,
                "detail_url": TPS_URL, "record_url": TPS_URL,
            }
        })
        subject = _subject()
        enricher = _run(
            "enrichers/individual/individual_to_tps.py", [subject], host
        )
        self.assertEqual(subject.source_url, TPS_URL)
        mapping = su.parse_source_url_by_enricher(
            subject.source_url_by_enricher
        )
        self.assertEqual(mapping["individual_to_tps"], TPS_URL)
        phones = _by_type(enricher, "Phone")
        self.assertTrue(phones)
        self.assertIn(TPS_URL, phones[0].source_urls)
        locations = _by_type(enricher, "Location")
        self.assertTrue(locations)
        loc_map = su.parse_source_url_by_enricher(
            locations[0].source_url_by_enricher
        )
        self.assertEqual(
            loc_map["location_to_tps"],
            "https://www.truepeoplesearch.com/find/address/1-main",
        )
        relatives = [
            n for n in _by_type(enricher, "Individual")
            if getattr(n, "full_name", "") == "John Public"
        ]
        self.assertTrue(relatives)
        rel_map = su.parse_source_url_by_enricher(
            relatives[0].source_url_by_enricher
        )
        self.assertEqual(
            rel_map["individual_to_tps"],
            "https://www.truepeoplesearch.com/find/person/john",
        )

    def test_thatsthem_sends_city_state_and_persists_url(self) -> None:
        chosen = {
            "name": "Jane Q Public", "score": 0.9, "age": 41,
            "birth_year": 1985, "birth_month": 3, "aliases": [],
            "city": "Terre Haute", "state": "IN",
            "record_url": TT_URL,
            "partial_phones": [], "partial_emails": [],
            "phones_full": ["8125550100"],
            "current_address": {
                "street": "Main St", "city": "Terre Haute",
                "state": "IN", "zip": "47805",
            },
            "previous_addresses": [],
            "family": ["John Public"], "associates": [],
            "phone_prefixes": [], "masked_emails": [],
            "partial_corroboration": {},
        }
        host = _HostMock({
            "/trigger-thatsthem": {
                "candidates": [chosen], "chosen": chosen,
                "verification": VERIFIED, "record_url": TT_URL,
                "search_url": "https://thatsthem.com/name/Jane-Public/IN/Terre-Haute",
            }
        })
        subject = _subject()
        enricher = _run(
            "enrichers/individual/individual_to_thatsthem.py", [subject], host
        )
        payload = host.payloads["/trigger-thatsthem"]
        self.assertEqual(payload["city"], "Terre Haute")
        self.assertEqual(payload["state"], "IN")
        self.assertEqual(subject.source_url, TT_URL)
        phones = _by_type(enricher, "Phone")
        self.assertTrue(phones)
        self.assertIn(TT_URL, phones[0].source_urls)
        docs = _by_type(enricher, "Document")
        self.assertTrue(docs)
        self.assertEqual(docs[0].source_url, TT_URL)

    def test_thatsthem_direct_rejection_flags_suspect(self) -> None:
        host = _HostMock({
            "/trigger-thatsthem": {
                "candidates": [], "chosen": None,
                "verification": REJECTED,
                "direct_fetch": True, "direct_url": TT_URL,
                "record_url": None,
            }
        })
        subject = _subject(
            source_url=TT_URL,
            source_urls=[TT_URL],
            source_url_by_enricher=json.dumps(
                {"individual_to_thatsthem": TT_URL}
            ),
        )
        enricher = _run(
            "enrichers/individual/individual_to_thatsthem.py", [subject], host
        )
        payload = host.payloads["/trigger-thatsthem"]
        self.assertEqual(payload["direct_url"], TT_URL)
        self.assertTrue(subject.source_url_suspect)
        self.assertEqual(subject.source_url_suspect_url, TT_URL)
        outcome = enricher._job_outcome
        self.assertEqual(outcome["status"], "incomplete")
        self.assertTrue(outcome["direct_fetch"])
        self.assertEqual(outcome["direct_url"], TT_URL)
        self.assertTrue(outcome["source_url_suspect"])
        # No fan-out: no Phone/Location nodes were created.
        self.assertEqual(_by_type(enricher, "Phone"), [])
        self.assertEqual(_by_type(enricher, "Location"), [])

    def test_thatsthem_direct_success_logs_outcome(self) -> None:
        chosen = {
            "name": "Jane Q Public", "score": 0.9, "age": 41,
            "birth_year": 1985, "birth_month": 3, "aliases": [],
            "city": "Terre Haute", "state": "IN",
            "record_url": TT_URL,
            "partial_phones": [], "partial_emails": [],
            "phones_full": [], "current_address": None,
            "previous_addresses": [], "family": [], "associates": [],
            "phone_prefixes": [], "masked_emails": [],
            "partial_corroboration": {},
        }
        host = _HostMock({
            "/trigger-thatsthem": {
                "candidates": [chosen], "chosen": chosen,
                "verification": VERIFIED, "record_url": TT_URL,
                "direct_fetch": True, "direct_url": TT_URL,
            }
        })
        subject = _subject(
            source_url=TT_URL,
            source_urls=[TT_URL],
            source_url_by_enricher=json.dumps(
                {"individual_to_thatsthem": TT_URL}
            ),
        )
        enricher = _run(
            "enrichers/individual/individual_to_thatsthem.py",
            [subject], host,
        )
        outcome = enricher._job_outcome
        self.assertEqual(outcome["status"], "succeeded")
        self.assertTrue(outcome["direct_fetch"])
        self.assertEqual(outcome["direct_url"], TT_URL)
        self.assertFalse(getattr(subject, "source_url_suspect", False))

    def test_registries_direct_rejection_flags_suspect(self) -> None:
        verdict = {
            "verified": False, "name_agreement": "none",
            "rejects": ["neither registrant nor co-registrant agrees"],
            "reasons": [
                "neither registrant nor co-registrant agrees with "
                "the subject name"
            ],
        }
        host = _HostMock({
            "/trigger-registries": {
                "registries": [{
                    "source": "theknot", "registry_type": "wedding",
                    "registrant": "Mary Other",
                    "co_registrant": "Bob Other",
                    "event_date": "2026-07-04",
                    "location_city": "Austin", "location_state": "TX",
                    "registry_url": REG_URL, "record_url": REG_URL,
                    "corroborated": False,
                    "corroboration_reasons": verdict["reasons"],
                }],
                "direct_fetch": True, "direct_url": REG_URL,
                "record_url": REG_URL,
                "direct_verdict": {
                    "verified": False, "fetch_failed": False,
                    "reasons": verdict["reasons"],
                },
                "verification": {
                    "verified": False, "ambiguous": False,
                    "chosen_verdict": None,
                    "detail_verdict": verdict,
                    "candidate_verdicts": [verdict],
                    "leads": [{
                        "name": "Mary Other & Bob Other",
                        "city": "Austin", "state": "TX",
                        "verdict": verdict,
                    }],
                },
            }
        })
        subject = _subject(
            source_url=REG_URL,
            source_urls=[REG_URL],
            source_url_by_enricher=json.dumps(
                {"individual_to_registries": REG_URL}
            ),
        )
        enricher = _run(
            "enrichers/individual/individual_to_registries.py",
            [subject], host,
        )
        payload = host.payloads["/trigger-registries"]
        self.assertEqual(payload["direct_url"], REG_URL)
        self.assertEqual(payload["city"], "Terre Haute")
        self.assertEqual(payload["state"], "IN")
        self.assertTrue(subject.source_url_suspect)
        self.assertEqual(subject.source_url_suspect_url, REG_URL)
        outcome = enricher._job_outcome
        self.assertEqual(outcome["status"], "incomplete")
        self.assertTrue(outcome["direct_fetch"])
        self.assertEqual(outcome["direct_url"], REG_URL)
        self.assertTrue(outcome["source_url_suspect"])
        partners = [
            n for n in _by_type(enricher, "Individual")
            if getattr(n, "full_name", "") in ("John Public", "Bob Other")
        ]
        self.assertEqual(partners, [])
        docs = _by_type(enricher, "Document")
        self.assertTrue(docs)

    def test_emailrep_persists_record_url(self) -> None:
        cls = harness.load_enricher("enrichers/email/email_to_emailrep.py")
        module = sys.modules[cls.__module__]

        class _Resp:
            status_code = 200

            def json(self) -> Any:
                return {
                    "status": "success",
                    "email": "jane@example.com",
                    "reputation": "high", "suspicious": False,
                    "references": 3,
                    "details": {
                        "profiles": ["github"],
                        "first_seen": "01/01/2020",
                        "last_seen": "01/01/2026",
                    },
                }

        email = T["Email"](email="jane@example.com")
        with mock.patch.object(
            module.requests, "get", return_value=_Resp()
        ):
            enricher = cls()
            enricher.get_secret = lambda name: None  # stub base lacks it
            asyncio.run(enricher.execute([email]))
        self.assertEqual(
            email.source_url, "https://emailrep.io/jane@example.com"
        )
        mapping = su.parse_source_url_by_enricher(
            email.source_url_by_enricher
        )
        self.assertEqual(
            mapping["email_to_emailrep"],
            "https://emailrep.io/jane@example.com",
        )
        websites = _by_type(enricher, "Website")
        self.assertTrue(websites)
        self.assertIn(
            "https://emailrep.io/jane@example.com", websites[0].source_urls
        )

    def test_emailrep_direct_mismatch_flags_suspect(self) -> None:
        cls = harness.load_enricher("enrichers/email/email_to_emailrep.py")
        module = sys.modules[cls.__module__]
        stored = "https://emailrep.io/jane@example.com"

        class _Resp:
            status_code = 200

            def json(self) -> Any:
                return {
                    "status": "success",
                    "email": "someone-else@example.com",
                    "reputation": "low", "details": {"profiles": []},
                }

        email = T["Email"](
            email="jane@example.com",
            source_url=stored,
            source_urls=[stored],
            source_url_by_enricher=json.dumps(
                {"email_to_emailrep": stored}
            ),
        )
        with mock.patch.object(
            module.requests, "get", return_value=_Resp()
        ) as get:
            enricher = cls()
            enricher.get_secret = lambda name: None  # stub base lacks it
            asyncio.run(enricher.execute([email]))
        self.assertEqual(get.call_args.args[0], stored)
        self.assertTrue(email.source_url_suspect)
        self.assertEqual(enricher._job_outcome["status"], "incomplete")
        self.assertTrue(enricher._job_outcome["direct_fetch"])


class BackfillTests(unittest.TestCase):
    def _graph(self):
        nodes = [
            {"id": "p1", "type": "Individual", "props": {
                "full_name": "Jane Q Public",
                "tps_url": TPS_URL,
            }},
            {"id": "d1", "type": "Document", "props": {
                "title": "That's Them record: Jane Q Public",
                "author": "thatsthem",
                "source_url": "https://thatsthem.com/name/Jane-Public/IN/Terre-Haute",
                "description": json.dumps({"record_url": TT_URL}),
            }},
            {"id": "d2", "type": "Document", "props": {
                "title": "AnyWho search",
                "author": "anywho",
                "source_url": "https://www.anywho.com/search?name=Jane",
            }},
            {"id": "c1", "type": "CourtCase", "props": {
                "case_number": "84D01-2001-CC-000001",
                "url": "https://public.courts.in.gov/mycase/CaseSummary/84D01-2001-CC-000001",
                "sources": ["indiana_mycase"],
            }},
        ]
        edges = [
            {"source": "p1", "target": "d1", "label": "HAS_RECORD"},
            {"source": "p1", "target": "d2", "label": "HAS_RECORD"},
        ]
        return nodes, edges

    def test_backfill_derives_urls_and_skips_search(self) -> None:
        backfill = _load(
            "source_url_backfill_under_test",
            ROOT / "docker" / "patches" / "collections" / "flowsint-core"
            / "src" / "flowsint_core" / "core" / "services"
            / "source_url_backfill.py",
        )
        nodes, edges = self._graph()
        updates, report = backfill.derive_source_url_updates(nodes, edges)
        self.assertIn("p1", updates)
        mapping = su.parse_source_url_by_enricher(
            updates["p1"]["source_url_by_enricher"]
        )
        self.assertEqual(mapping["individual_to_thatsthem"], TT_URL)
        self.assertEqual(mapping["individual_to_tps"], TPS_URL)
        self.assertIn("c1", updates)
        self.assertEqual(report["documents_skipped_search_url"], 1)

    def test_backfill_idempotent(self) -> None:
        backfill = _load(
            "source_url_backfill_under_test",
            ROOT / "docker" / "patches" / "collections" / "flowsint-core"
            / "src" / "flowsint_core" / "core" / "services"
            / "source_url_backfill.py",
        )
        nodes, edges = self._graph()
        updates, _report = backfill.derive_source_url_updates(nodes, edges)
        for node in nodes:
            if node["id"] in updates:
                node["props"].update(updates[node["id"]])
        second, report = backfill.derive_source_url_updates(nodes, edges)
        self.assertEqual(second, {})
        self.assertEqual(report["nodes_updated"], 0)


if __name__ == "__main__":
    unittest.main()
