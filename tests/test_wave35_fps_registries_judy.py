"""Unit tests for Wave 3.5 P1: FPS (T152), registries (T155),
JudyRecords (T175), and Wave 3.5 phasing.

Parser tests run against live-captured fixtures (2026-12-02,
Britney Labaume / Emily Smith / Donald Trump captures). Enricher
tests run through the stub harness with the host API mocked at
the transport boundary: the FPS verification gate must refuse
unverified fan-out, registry corroboration must gate partner
fan-out (namesakes stay Document leads), and Judy corroboration
must gate CourtCase graphing. Phasing tests assert the Wave 3.5
tool order and entity suppression rules.

Run: python -m pytest tests/test_wave35_fps_registries_judy.py -q
"""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scrapers"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import enricher_harness as harness  # noqa: E402

HANDLES = harness.install_stubs()
T = HANDLES["types"]

FIXTURES = ROOT / "tests" / "fixtures"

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

UNVERIFIED = {
    "verified": False,
    "ambiguous": True,
    "chosen_verdict": None,
    "candidate_verdicts": [
        {"verified": False, "score": 0.4, "name_agreement": "first_last",
         "corroborators": [], "rejects": [],
         "reasons": ["no corroborator"]},
    ],
}


class FpsParserTests(unittest.TestCase):
    def test_search_fixture(self) -> None:
        import fastpeoplesearch as fps

        candidates = fps.parse_search_html(
            (FIXTURES / "wave35_fps_search.html").read_text()
        )
        self.assertEqual(len(candidates), 1)
        cand = candidates[0]
        self.assertEqual(cand["name"], "Britney Labaume")
        self.assertEqual(cand["age"], 24)
        self.assertEqual(cand["city"], "Brazil")
        self.assertEqual(cand["state"], "IN")
        self.assertIn("James Labaume", cand["relatives"])
        streets = {a["street"] for a in cand["addresses"]}
        self.assertIn("403 W Logan St", streets)
        self.assertTrue(cand["detail_url"].endswith("G934885097751995237"))

    def test_detail_fixture(self) -> None:
        import fastpeoplesearch as fps

        detail = fps.parse_detail_html(
            (FIXTURES / "wave35_fps_detail.html").read_text()
        )
        self.assertEqual(detail["full_name"], "Britney Marie Labaume")
        self.assertEqual(detail["birth_year"], 2001)
        self.assertEqual(detail["birth_month"], 12)
        self.assertEqual(detail["current_since"], "2019-09")
        current = detail["current_address"]
        self.assertEqual(current["street"], "403 W Logan St")
        self.assertEqual(current["zip"], "47834")
        self.assertEqual(detail["property"]["year_built"], "1958")
        phones = {p["number"]: p for p in detail["phones"]}
        self.assertEqual(len(phones), 4)
        current_phone = phones["812-841-0883"]
        self.assertTrue(current_phone["is_current"])
        self.assertEqual(current_phone["first_reported"], "2020-01")
        self.assertEqual(current_phone["last_reported"], "2026-11")
        self.assertIn("T-Mobile", current_phone["carrier"])
        self.assertIn("britneymarie1012141@gmail.com", detail["emails"])
        self.assertEqual(len(detail["previous_addresses"]), 2)
        relatives = {r["name"]: r for r in detail["relatives"]}
        self.assertEqual(relatives["James Labaume"]["birth_year"], 1954)
        self.assertEqual(relatives["James Labaume"]["birth_month"], 9)
        associates = {a["name"] for a in detail["associates"]}
        self.assertIn("Devon Dash", associates)
        self.assertEqual(
            detail["employment"]["employer"], "HEARTLAND AUTOMOTIVE"
        )


class RegistryParserTests(unittest.TestCase):
    def test_knot_fixture(self) -> None:
        import registries

        regs = registries.parse_knot_html(
            (FIXTURES / "wave35_knot_results.html").read_text()
        )
        self.assertGreaterEqual(len(regs), 10)
        first = regs[0]
        self.assertEqual(first["registrant"], "Ilarie Ionescu")
        self.assertEqual(first["co_registrant"], "Emily Smith")
        self.assertEqual(first["event_date"], "2026-05-01")
        self.assertTrue(first["registry_url"].startswith("https://"))
        ohio = next(r for r in regs if r["location_state"] == "OH")
        self.assertEqual(ohio["co_registrant"], "Emily Smith")

    def test_knot_no_match(self) -> None:
        import registries

        regs = registries.parse_knot_html(
            (FIXTURES / "wave35_knot_nomatch.html").read_text()
        )
        self.assertEqual(regs, [])

    def test_bump_fixture(self) -> None:
        import registries

        regs = registries.parse_bump_html(
            (FIXTURES / "wave35_bump_results.html").read_text()
        )
        self.assertGreaterEqual(len(regs), 10)
        self.assertEqual(regs[0]["registry_type"], "baby")
        self.assertEqual(regs[0]["event_date"], "2027-01-02")
        self.assertEqual(
            registries.parse_bump_html(
                (FIXTURES / "wave35_bump_nomatch.html").read_text()
            ),
            [],
        )

    def test_match_count(self) -> None:
        import registries

        self.assertEqual(
            registries._match_count(
                (FIXTURES / "wave35_knot_results.html").read_text()
            ),
            191,
        )
        self.assertEqual(
            registries._match_count(
                (FIXTURES / "wave35_knot_nomatch.html").read_text()
            ),
            0,
        )
        self.assertEqual(
            registries._match_count(
                (FIXTURES / "wave35_bump_results.html").read_text()
            ),
            46,
        )
        self.assertEqual(
            registries._match_count(
                (FIXTURES / "wave35_bump_nomatch.html").read_text()
            ),
            0,
        )

    def test_corroboration_split(self) -> None:
        import registries

        subject = ["Britney Labaume"]
        in_state = registries.corroborate_registry(
            {"registrant": "Britney Labaume",
             "co_registrant": "Devon Dash",
             "location_state": "IN", "location_city": "Brazil"},
            subject, ["Brazil"], ["IN"], ["Roberta Labaume"],
        )
        self.assertTrue(in_state["corroborated"])
        self.assertEqual(in_state["partner_name"], "Devon Dash")

        namesake = registries.corroborate_registry(
            {"registrant": "Britney Labaume",
             "co_registrant": "John Smith",
             "location_state": "OH", "location_city": ""},
            subject, ["Brazil"], ["IN"], ["Roberta Labaume"],
        )
        self.assertFalse(namesake["corroborated"])

        partner_relative = registries.corroborate_registry(
            {"registrant": "Britney Labaume",
             "co_registrant": "Roberta Labaume",
             "location_state": "OH", "location_city": ""},
            subject, ["Brazil"], ["IN"], ["Roberta Labaume"],
        )
        self.assertTrue(partner_relative["corroborated"])

        wrong_person = registries.corroborate_registry(
            {"registrant": "Emily Smith", "co_registrant": "John Smith",
             "location_state": "IN", "location_city": "Brazil"},
            subject, ["Brazil"], ["IN"], ["Roberta Labaume"],
        )
        self.assertFalse(wrong_person["corroborated"])


class JudyParserTests(unittest.TestCase):
    def test_results_fixture(self) -> None:
        import judyrecords

        parsed = judyrecords.parse_results_html(
            (FIXTURES / "wave35_judy_results.html").read_text()
        )
        self.assertEqual(parsed["total_results"], 1)
        self.assertEqual(parsed["pages"], 1)
        self.assertEqual(len(parsed["cases"]), 1)
        case = parsed["cases"][0]
        self.assertEqual(case["state"], "IN")
        self.assertEqual(case["case_type"], "if - infraction")
        self.assertEqual(
            case["caption"], "state of indiana v. britney marie labaume"
        )
        names = {p["name"] for p in case["parties"]}
        self.assertIn("britney marie labaume", names)

    def test_many_results_fixture(self) -> None:
        import judyrecords

        parsed = judyrecords.parse_results_html(
            (FIXTURES / "wave35_judy_many.html").read_text()
        )
        self.assertEqual(parsed["total_results"], 3030)
        self.assertEqual(parsed["pages"], 303)
        self.assertEqual(len(parsed["cases"]), 10)
        self.assertEqual(parsed["cases"][0]["state"], "NV")

    def test_case_fixture(self) -> None:
        import judyrecords

        detail = judyrecords.parse_case_html(
            (FIXTURES / "wave35_judy_case.html").read_text()
        )
        self.assertEqual(detail["case_number"], "64D06-1401-IF-000250")
        self.assertEqual(detail["case_type"], "IF - Infraction")
        self.assertEqual(detail["filing_date"], "2014-01-14")
        self.assertEqual(detail["court"], "Porter County Superior Court 6")
        defendant = next(
            p for p in detail["parties"] if p["role"] == "Defendant"
        )
        self.assertEqual(defendant["name"], "Donald H Trump")
        self.assertIn("DEMOTTE, IN 46310", defendant["address"])
        self.assertEqual(
            detail["charges"], ["9-18-2-7/IFC: Expired Plates"]
        )
        self.assertIn("Dismissal", detail["disposition"])

    def test_query_order(self) -> None:
        import judyrecords

        self.assertEqual(
            judyrecords._queries("Britney", "Labaume", ["Marie"]),
            [
                "Britney Marie Labaume,,,",
                "Britney Labaume,,,",
                "Britney Marie Labaume,,",
                "Britney Labaume,,",
            ],
        )
        self.assertEqual(
            judyrecords._queries("Britney", "Labaume", []),
            ["Britney Labaume,,,", "Britney Labaume,,"],
        )


class HostMock:
    """Transport-level host mock with per-test responses."""

    def __init__(self, responses: Dict[str, Dict[str, Any]]) -> None:
        self.responses = responses
        self.calls: List[str] = []
        self.payloads: Dict[str, Any] = {}

    def post(self, url: str, json: Any = None, timeout: int = 300) -> Any:
        path = next(
            (k for k in self.responses if url.endswith(k)),
            "/" + url.rstrip("/").split("/")[-1],
        )
        self.calls.append(path)
        self.payloads[path] = json or {}

        class _Resp:
            status_code = 200

            def __init__(self, payload: Dict[str, Any]) -> None:
                self._payload = payload

            def json(self) -> Dict[str, Any]:
                return self._payload

        return _Resp(self.responses.get(path, {}))


def authorized_individual() -> Any:
    """Primary-subject Jane Q Public stub."""
    return T["Individual"](
        full_name="Jane Q Public", first_name="Jane", middle_name="Q",
        last_name="Public", investigation_role="primary_subject",
        enrichment_allowed=True, place_of_residence="Terre Haute, IN",
    )


def run_enricher(path: str, inputs: List[Any], mock: HostMock) -> Any:
    """Load an enricher, wire the mock, execute, return instance."""
    cls = harness.load_enricher(path)
    HANDLES["host_api_client"].post = mock.post
    enricher = cls()
    enricher._results = asyncio.run(enricher.execute(list(inputs)))
    return enricher


FPS_DETAIL = {
    "full_name": "Jane Q Public",
    "age": 41, "birth_month": 3, "birth_year": 1985,
    "city": "Terre Haute", "state": "IN",
    "current_address": {"street": "1 Main St", "city": "Terre Haute",
                        "state": "IN", "zip": "47805",
                        "county": "Vigo County"},
    "current_since": "2019-09",
    "property": {"bedrooms": "2", "year_built": "1958"},
    "phones": [{"number": "812-555-0100", "line_type": "Wireless",
                "carrier": "T-Mobile", "first_reported": "2020-01",
                "last_reported": "2026-11", "is_current": True}],
    "emails": ["jane@example.com"],
    "aliases": ["Jane Public"],
    "previous_addresses": [
        {"street": "9 Old Rd", "city": "Terre Haute", "state": "IN",
         "zip": "47802", "county": "Vigo County", "recorded": "2024-11"},
    ],
    "relatives": [{"name": "John Public", "age": 45,
                   "birth_year": 1981, "birth_month": 6}],
    "associates": [{"name": "Sam Side", "age": 30,
                    "birth_year": 1996, "birth_month": 1}],
    "marital_status": "not likely married",
    "employment": {"employer": "ACME", "city": "Terre Haute",
                   "state": "IN", "title": "OPERATOR"},
    "work_experience": [],
    "partial_phones": [], "partial_emails": [],
}


class FpsEnricherTests(unittest.TestCase):
    def test_verified_fans_out(self) -> None:
        mock = HostMock({"/trigger-fastpeoplesearch": {
            "verification": VERIFIED,
            "candidates": [{"name": "Jane Q Public", "score": 0.92}],
            "chosen": {
                "name": "Jane Q Public", "score": 0.92,
                "aliases": ["Jane Public"], "age": 41,
                "detail_url": "https://www.fastpeoplesearch.com/jane-public_id_G1",
                "detail": FPS_DETAIL,
            },
            "search_url": "https://www.fastpeoplesearch.com/name/jane-public",
        }})
        enr = run_enricher(
            "enrichers/individual/individual_to_fastpeoplesearch.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-fastpeoplesearch", mock.calls)
        for node in enr.created_nodes:
            self.assertTrue(getattr(node, "collected_at", None))
        individuals = [
            n for n in enr.created_nodes if type(n).__name__ == "Individual"
        ]
        subject = next(n for n in individuals if n.full_name == "Jane Q Public")
        self.assertEqual(subject.birth_date, "1985-03")
        relative = next(n for n in individuals if n.full_name == "John Public")
        self.assertEqual(relative.investigation_role, "family_member")
        self.assertTrue(relative.enrichment_allowed)
        self.assertEqual(relative.birth_date, "1981-06")
        associate = next(n for n in individuals if n.full_name == "Sam Side")
        self.assertFalse(associate.enrichment_allowed)
        phones = [n for n in enr.created_nodes if type(n).__name__ == "Phone"]
        self.assertEqual([p.number for p in phones], ["812-555-0100"])
        labels = {r["label"] for r in enr.created_relationships}
        self.assertTrue(
            {"HAS_PHONE", "HAS_EMAIL", "LIVES_AT", "LIVED_AT",
             "ASSOCIATED_WITH", "HAS_RECORD"} <= labels
        )
        has_phone = next(
            r for r in enr.created_relationships if r["label"] == "HAS_PHONE"
        )
        self.assertEqual(has_phone["properties"]["carrier"], "T-Mobile")
        self.assertEqual(has_phone["properties"]["valid_from"], "2020-01")
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertIn("identity_verification", docs[0].description)

    def test_unverified_writes_nothing(self) -> None:
        mock = HostMock({"/trigger-fastpeoplesearch": {
            "verification": UNVERIFIED,
            "candidates": [{"name": "Jane Q Public", "score": 0.4}],
            "chosen": None,
            "search_url": "https://www.fastpeoplesearch.com/name/jane-public",
        }})
        enr = run_enricher(
            "enrichers/individual/individual_to_fastpeoplesearch.py",
            [authorized_individual()], mock,
        )
        # No fan-out: only the candidate-leads Document.
        non_doc = [
            n for n in enr.created_nodes
            if type(n).__name__ != "Document"
        ]
        self.assertEqual(non_doc, [])
        outcome = getattr(enr, "_job_outcome", None) or {}
        self.assertEqual(outcome.get("status"), "incomplete")
        self.assertTrue(all(
            r.get("label") == "HAS_RECORD"
            for r in enr.created_relationships
        ))


class RegistriesEnricherTests(unittest.TestCase):
    def test_corroborated_partner_is_restricted_inferred(self) -> None:
        mock = HostMock({"/trigger-registries": {
            "registries": [{
                "source": "theknot", "registry_type": "wedding",
                "registrant": "Jane Q Public",
                "co_registrant": "John Doe",
                "subject_role": "registrant",
                "partner_name": "John Doe",
                "event_date": "2026-06-01",
                "location_raw": "IN", "location_city": "",
                "location_state": "IN",
                "registry_url": "https://theknot.com/janeandjohn/registry",
                "website_url": "https://theknot.com/janeandjohn",
                "corroborated": True,
                "corroboration_reasons": ["registry state IN matches"],
            }],
            "knot_count": 1, "bump_count": 0,
            "knot_search_url": "https://theknot.com/registry/couplesearch",
            "bump_search_url": "https://registry.thebump.com/babyregistrysearch",
            "source_errors": {},
        }})
        enr = run_enricher(
            "enrichers/individual/individual_to_registries.py",
            [authorized_individual()], mock,
        )
        individuals = [
            n for n in enr.created_nodes if type(n).__name__ == "Individual"
        ]
        partner = next(n for n in individuals if n.full_name == "John Doe")
        self.assertFalse(partner.enrichment_allowed)
        related = [
            r for r in enr.created_relationships if r["label"] == "RELATED_TO"
        ]
        self.assertEqual(len(related), 1)
        props = related[0]["properties"]
        self.assertEqual(props["information_classification"], "inferred")
        self.assertTrue(props["needs_review"])
        self.assertIn("theknot", props["inference_basis"])
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertEqual(docs[0].doc_type, "Gift Registry")
        subject = next(n for n in individuals if n.full_name == "Jane Q Public")
        self.assertEqual(subject.wedding_date, "2026-06-01")

    def test_uncorroborated_is_document_only(self) -> None:
        mock = HostMock({"/trigger-registries": {
            "registries": [{
                "source": "theknot", "registry_type": "wedding",
                "registrant": "Jane Q Public",
                "co_registrant": "Bob Namesake",
                "subject_role": "registrant",
                "partner_name": "Bob Namesake",
                "event_date": "2026-06-01",
                "location_raw": "OH", "location_city": "",
                "location_state": "OH",
                "registry_url": "https://theknot.com/x/registry",
                "website_url": "",
                "corroborated": False,
                "corroboration_reasons": ["possible namesake"],
            }],
            "knot_count": 1, "bump_count": 0,
            "knot_search_url": "https://theknot.com/registry/couplesearch",
            "bump_search_url": "https://registry.thebump.com/babyregistrysearch",
            "source_errors": {},
        }})
        enr = run_enricher(
            "enrichers/individual/individual_to_registries.py",
            [authorized_individual()], mock,
        )
        individuals = [
            n for n in enr.created_nodes if type(n).__name__ == "Individual"
        ]
        self.assertEqual(individuals, [])
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0].doc_type, "Gift Registry Review")
        self.assertIn("Bob Namesake", docs[0].description)

    def test_no_match_records_coverage(self) -> None:
        mock = HostMock({"/trigger-registries": {
            "registries": [], "knot_count": 0, "bump_count": 0,
            "knot_search_url": "https://theknot.com/registry/couplesearch",
            "bump_search_url": "https://registry.thebump.com/babyregistrysearch",
            "source_errors": {},
        }})
        enr = run_enricher(
            "enrichers/individual/individual_to_registries.py",
            [authorized_individual()], mock,
        )
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertEqual(len(docs), 1)
        self.assertIn("No gift registries found", docs[0].description)


JUDY_CASE_CORROBORATED = {
    "record_id": "abc123", "record_url": "https://www.judyrecords.com/record/abc123",
    "title": "Indiana Court Record", "court": "Vigo County Superior Court",
    "state": "IN", "case_number": "84D01-2501-IF-000001",
    "case_type": "IF - Infraction", "filing_date": "2025-01-05",
    "caption": "State of Indiana v. Jane Q Public",
    "parties": [
        {"name": "Jane Q Public", "role": "Defendant",
         "address": "1 MAIN ST TERRE HAUTE, IN 47805"},
        {"name": "State of Indiana", "role": "State Plaintiff", "address": ""},
    ],
    "charges": ["9-25-8-2/IFA: Operating Without Insurance"],
    "status": "", "disposition": "Disposition: Judgment",
    "events": [], "snippet": "state of indiana v. jane q public",
    "detail_fetched": True, "preliminary_corroborated": True,
}

JUDY_CASE_NAMESAKE = {
    "record_id": "xyz789", "record_url": "https://www.judyrecords.com/record/xyz789",
    "title": "Clark County, Nevada Court Record",
    "court": "Clark County, Nevada", "state": "NV",
    "case_number": "", "case_type": "Civil", "filing_date": None,
    "caption": "Jane Q Public vs. Casino Inc",
    "parties": [
        {"name": "Jane Q Public", "role": "", "address": ""},
        {"name": "Casino Inc", "role": "", "address": ""},
    ],
    "charges": [], "status": "", "disposition": "", "events": [],
    "snippet": "jane q public vs. casino inc",
    "detail_fetched": False, "preliminary_corroborated": False,
}


class JudyEnricherTests(unittest.TestCase):
    def test_corroboration_split_unit(self) -> None:
        cls = harness.load_enricher(
            "enrichers/individual/individual_to_judyrecords.py"
        )
        module = sys.modules[cls.__module__]
        ok, _reasons = module._corroborate_case(
            JUDY_CASE_CORROBORATED, ["Jane Q Public"], ["IN"],
            ["Terre Haute"], [], [],
        )
        self.assertTrue(ok)
        ok, reasons = module._corroborate_case(
            JUDY_CASE_NAMESAKE, ["Jane Q Public"], ["IN"],
            ["Terre Haute"], [], [],
        )
        self.assertFalse(ok)

    def test_corroborated_case_graphs(self) -> None:
        mock = HostMock({"/trigger-judyrecords": {
            "cases": [JUDY_CASE_CORROBORATED, JUDY_CASE_NAMESAKE],
            "total_results": 2, "pages": 1,
            "query_used": "Jane Q Public,,,",
            "search_url": "https://www.judyrecords.com/getSearchResults/?page=1",
        }})
        enr = run_enricher(
            "enrichers/individual/individual_to_judyrecords.py",
            [authorized_individual()], mock,
        )
        cases = [
            n for n in enr.created_nodes if type(n).__name__ == "CourtCase"
        ]
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0].case_number, "84D01-2501-IF-000001")
        labels = {r["label"] for r in enr.created_relationships}
        self.assertIn("INVOLVED_IN", labels)
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertEqual(len(docs), 1)
        self.assertIn("possible_matches", docs[0].description)
        self.assertIn("MyCase remains authoritative", docs[0].description)

    def test_namesake_only_graphs_nothing(self) -> None:
        mock = HostMock({"/trigger-judyrecords": {
            "cases": [JUDY_CASE_NAMESAKE],
            "total_results": 1, "pages": 1,
            "query_used": "Jane Q Public,,,",
            "search_url": "https://www.judyrecords.com/getSearchResults/?page=1",
        }})
        enr = run_enricher(
            "enrichers/individual/individual_to_judyrecords.py",
            [authorized_individual()], mock,
        )
        cases = [
            n for n in enr.created_nodes if type(n).__name__ == "CourtCase"
        ]
        self.assertEqual(cases, [])
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertEqual(len(docs), 1)


class PhasingTests(unittest.TestCase):
    def _phasing(self) -> Any:
        import importlib.util

        path = (
            ROOT / "docker" / "patches" / "collections" / "flowsint-core"
            / "src" / "flowsint_core" / "core" / "services"
            / "enrichment_phasing.py"
        )
        spec = importlib.util.spec_from_file_location(
            "enrichment_phasing_wave35", path
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_person_order(self) -> None:
        phasing = self._phasing()
        order = phasing.PERSON_TOOL_ORDER
        self.assertLess(
            order.index("individual_to_imll"),
            order.index("individual_to_judyrecords"),
        )
        self.assertLess(
            order.index("individual_to_judyrecords"),
            order.index("individual_to_thatsthem"),
        )
        self.assertLess(
            order.index("individual_to_idcrawl"),
            order.index("individual_to_fastpeoplesearch"),
        )
        self.assertLess(
            order.index("individual_to_fastpeoplesearch"),
            order.index("individual_to_email_permutations"),
        )
        self.assertLess(
            order.index("individual_to_legacy"),
            order.index("individual_to_registries"),
        )
        self.assertLess(
            order.index("individual_to_registries"),
            order.index("individual_to_family_graph"),
        )

    def test_entity_order(self) -> None:
        phasing = self._phasing()
        phone = phasing.ENTITY_TOOL_ORDER["phone"]
        self.assertLess(
            phone.index("phone_to_variants"), phone.index("phone_to_cnam")
        )
        self.assertLess(
            phone.index("phone_to_cnam"), phone.index("phone_to_oldphonebook")
        )
        email = phasing.ENTITY_TOOL_ORDER["email"]
        self.assertIn("email_to_emailrep", email)
        location = phasing.ENTITY_TOOL_ORDER["location"]
        self.assertEqual(
            location[:4],
            ("location_to_geocode", "location_to_imagery",
             "location_to_birdseye", "location_to_historic_imagery"),
        )
        self.assertEqual(
            phasing.ENTITY_TOOL_ORDER["image"], ("image_to_yandex",)
        )
        self.assertEqual(
            phasing.ENTITY_TOOL_ORDER["website"], ("website_to_evidence",)
        )

    def test_titles(self) -> None:
        phasing = self._phasing()
        self.assertEqual(
            phasing.enrich_title("individual_to_fastpeoplesearch", "Britney"),
            "Enrich Britney — Fast People Search corroboration sweep",
        )
        self.assertEqual(
            phasing.enrich_title("phone_to_cnam", "(812) 555-0100"),
            "Enrich (812) 555-0100 — caller-ID name (CNAM) lookup",
        )


if __name__ == "__main__":
    unittest.main()
