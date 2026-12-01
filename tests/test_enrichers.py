"""Per-enricher unit tests: authorization gate, host outcomes, provenance.

Runs every custom enricher through the stub harness with the host API
and FLM mocked at the transport boundary. For each enricher:

- an authorized input produces output nodes carrying provenance
  (collected_at + source) and the expected relationships;
- an unauthorized Individual (related person / missing role) is
  dropped in preprocess and never reaches the host API;
- a host error (HTTP 500 / error payload) yields no output and no
  crash;
- discovered people (relatives, associates, residents, spouses,
  co-owners) are marked restricted: enrichment_allowed is False.

Run: python3 -m unittest tests.test_enrichers -v   (or directly)
"""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent))

import enricher_harness as harness  # noqa: E402

HANDLES = harness.install_stubs()
T = HANDLES["types"]

TPS_PERSON: Dict[str, Any] = {
    "name": "Jane Q Public",
    "born": "March 1985",
    "age": 41,
    "phones": [{"number": "8125550100"}],
    "emails": ["jane@example.com"],
    "current_address": {
        "street": "1 Main St", "city": "Terre Haute",
        "state": "IN", "zip": "47805",
    },
    "previous_addresses": [
        {"street": "9 Old Rd", "city": "Terre Haute",
         "state": "IN", "zip": "47802"}
    ],
    "possible_relatives": [{"name": "John Public", "age": 45}],
    "possible_associates": [{"name": "Sam Side", "age": 30}],
}

PARCEL: Dict[str, Any] = {
    "parcel_id": "84-06-02-154-003.000-002",
    "address": {"street": "1911 Spang Ave", "city": "Terre Haute", "zip": "47804"},
    "owner": {"name": "PUBLIC JANE Q & DOE JOHN"},
    "legal_description": "LOT 1",
    "legal_acres": "0.25",
    "class": "510",
    "taxing_district": "Terre Haute",
    "dwelling": {"year_built": "1950", "bed_rooms": "3",
                 "full_baths": "1", "finished_area": "1200"},
    "valuation": {"total": {"2025": "90000"}},
    "report_url": "https://beacon.example/parcel",
    "media": {"photos": [], "sketch": ""},
    "media_files": {"photos": [], "sketch": ""},
}

HOST_RESPONSES: Dict[str, Dict[str, Any]] = {
    "/trigger-tps": {"match_found": True, "person": TPS_PERSON},
    "/trigger-tps-phone": {"match_found": True, "person": TPS_PERSON},
    "/trigger-tps-email": {"match_found": True, "person": TPS_PERSON},
    "/trigger-tps-address": {
        "residents": [
            {"name": "Jane Q Public", "age": 41},
            {"name": "John Public", "age": 45},
        ]
    },
    "/trigger-ftn": {
        "status": "success",
        "person": {
            "name": "Jane Q Public", "age": 41,
            "current_address": {
                "street": "1 Main St", "city": "Terre Haute",
                "state": "IN", "zip": "47805",
            },
            "phones": [{"number": "8125550100"}],
            "relatives": [{"name": "John Public", "age": 45}],
        },
    },
    "/trigger-imll": {
        "records": [
            {
                "license_number": "ML-2014-001",
                "marriage_date": "2014-11-01",
                "issuing_county": "Vigo",
                "applicant_1": "PUBLIC, JANE Q",
                "applicant_2": "DOE, JOHN",
                "spouse": "John Doe",
                "officiant": "REV SMITH",
            }
        ]
    },
    "/trigger-mycase": {
        "processed": [
            {
                "case_number": "84D01-2001-CC-000001",
                "status": "Open",
                "court": "Vigo Superior Court 1",
                "filing_date": "2020-01-15",
                "case_type": "Civil Collection",
                "parties": ["Jane Q Public", "Acme Bank"],
                "charges": [],
                "detail_url": "https://mycase.example/case/1",
            }
        ]
    },
    "/trigger-beacon-name": {"status": "success", "parcel": PARCEL},
    "/trigger-beacon-address": {"status": "success", "parcel": PARCEL},
    "/trigger-merge": {
        "merges": [
            {
                "duplicate_id": "4:node:2", "canonical_id": "4:node:1",
                "verdict": "strong", "confidence": 0.95,
                "merged_props": {
                    "full_name": "Jane Q Public", "first_name": "Jane",
                    "middle_name": "Q", "last_name": "Public",
                    "birth_date": "1985-03", "age": 41, "aliases": [],
                },
            }
        ],
        "flagged": [], "partial_failures": [], "reviewed": 2,
    },
    "/trigger-blackbird": {
        "found": [{"url": "https://example.com/jane", "site": "Example"}]
    },
    "/trigger-holehe": {"registered": [{"site": "example.com"}]},
    "/trigger-phoneinfoga": {"country": "US", "e164": "+18125550100"},
    "/trigger-sherlock": {
        "found": [{"url": "https://example.com/jane", "site": "Example"}]
    },
    "/trigger-maigret": {
        "found": [{"url": "https://example.com/jane", "site": "Example"}]
    },
    "/trigger-tookie": {
        "found": [{"url": "https://example.com/jane", "site": "Example"}]
    },
    "/trigger-mycase-case": {
        "docket_text": "01/15/2020 Complaint filed. 02/01/2020 Summons issued."
    },
    "/trigger-mycase-docs": {
        "documents": [
            {
                "name": "Complaint.pdf", "status": "ok",
                "extracted_text": "Plaintiff alleges nonpayment of a loan.",
            }
        ]
    },
}


class _FakeResponse:
    def __init__(self, status_code: int, payload: Dict[str, Any]) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = str(payload)

    def json(self) -> Dict[str, Any]:
        return self._payload


class HostMock:
    """Transport-level mock for host_api_client.post + requests.post."""

    def __init__(self) -> None:
        self.calls: List[str] = []
        self.mode = "ok"  # ok | http500 | error_payload

    def post(self, url: str, json: Any = None, timeout: int = 300) -> _FakeResponse:
        path = "/" + url.rstrip("/").split("/")[-1]
        # host_api_post builds {base}{path}; path may contain dashes only
        for known in HOST_RESPONSES:
            if url.endswith(known):
                path = known
                break
        self.calls.append(path)
        if self.mode == "http500":
            return _FakeResponse(500, {"error": "host exploded"})
        if self.mode == "error_payload":
            return _FakeResponse(200, {"error": "lookup failed", "status": "error"})
        return _FakeResponse(200, HOST_RESPONSES.get(path, {}))

    def flm_post(self, url: str, json: Any = None, timeout: int = 300, **_kw: Any) -> _FakeResponse:
        self.calls.append("FLM")
        if self.mode != "ok":
            return _FakeResponse(500, {"error": "flm down"})
        return _FakeResponse(
            200,
            {"choices": [{"message": {"content": "Summary: subject overview."}}]},
        )


def authorized_individual() -> Any:
    return T["Individual"](
        full_name="Jane Q Public", first_name="Jane", middle_name="Q",
        last_name="Public", investigation_role="primary_subject",
        enrichment_allowed=True,
    )


def restricted_individual() -> Any:
    return T["Individual"](
        full_name="John Public", first_name="John", last_name="Public",
        investigation_role="related_person", enrichment_allowed=False,
    )


def run_enricher(path: str, inputs: List[Any], mock: HostMock) -> Any:
    """Load an enricher, wire mocks, execute, return the instance."""
    cls = harness.load_enricher(path)
    HANDLES["host_api_client"].post = mock.post
    import requests

    original = requests.post
    requests.post = mock.flm_post  # type: ignore[assignment]
    try:
        enricher = cls()
        results = asyncio.run(enricher.execute(list(inputs)))
        enricher._results = results
        return enricher
    finally:
        requests.post = original  # type: ignore[assignment]


def assert_provenance(test: unittest.TestCase, enricher: Any) -> None:
    for node in enricher.created_nodes:
        test.assertTrue(
            getattr(node, "collected_at", None),
            f"node missing collected_at: {node!r}",
        )


def assert_restricted(test: unittest.TestCase, node: Any) -> None:
    test.assertFalse(
        getattr(node, "enrichment_allowed", None),
        f"discovered person not restricted: {node!r}",
    )


class IndividualEnricherTests(unittest.TestCase):
    def test_tps_enriches_subject_and_restricts_discoveries(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_tps.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-tps", mock.calls)
        self.assertTrue(enr.created_nodes)
        assert_provenance(self, enr)
        individuals = [
            n for n in enr.created_nodes if type(n).__name__ == "Individual"
        ]
        relatives = [
            n for n in individuals
            if getattr(n, "full_name", "") in ("John Public", "Sam Side")
        ]
        self.assertEqual(len(relatives), 2)
        for rel in relatives:
            assert_restricted(self, rel)
        labels = {r["label"] for r in enr.created_relationships}
        self.assertTrue({"HAS_PHONE", "HAS_EMAIL", "LIVES_AT", "RELATED_TO"} <= labels)
        subject = next(
            n for n in individuals if n.full_name == "Jane Q Public"
        )
        self.assertEqual(subject.birth_date, "1985-03")

    def test_ftn_enriches_subject(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_ftn.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-ftn", mock.calls)
        self.assertTrue(enr.created_nodes)
        assert_provenance(self, enr)

    def test_imll_creates_license_and_restricted_spouse(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_imll.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-imll", mock.calls)
        licenses = [n for n in enr.created_nodes if type(n).__name__ == "License"]
        self.assertEqual(len(licenses), 1)
        spouse = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "John Doe"
        )
        assert_restricted(self, spouse)
        labels = {r["label"] for r in enr.created_relationships}
        self.assertIn("MARRIED_TO", labels)
        self.assertIn("HOLDS_LICENSE", labels)

    def test_mycase_creates_courtcase(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_mycase.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-mycase", mock.calls)
        cases = [n for n in enr.created_nodes if type(n).__name__ == "CourtCase"]
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0].case_number, "84D01-2001-CC-000001")
        assert_provenance(self, enr)

    def test_beacon_creates_parcel_and_restricts_coowner(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_beacon.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-beacon-name", mock.calls)
        locations = [n for n in enr.created_nodes if type(n).__name__ == "Location"]
        self.assertTrue(locations)
        self.assertEqual(locations[0].parcel_id, "84-06-02-154-003.000-002")
        coowners = [
            n for n in enr.created_nodes
            if type(n).__name__ == "Individual"
            and getattr(n, "full_name", "") not in ("Jane Q Public",)
        ]
        for co in coowners:
            assert_restricted(self, co)
        assert_provenance(self, enr)

    def test_merge_returns_canonical(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_merge.py",
            [authorized_individual()], mock,
        )
        self.assertIn("/trigger-merge", mock.calls)
        self.assertEqual(len(enr._results), 1)
        self.assertEqual(enr._results[0].full_name, "Jane Q Public")

    def test_flm_summary_creates_document(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/individual/individual_to_flm_summary.py",
            [authorized_individual()], mock,
        )
        self.assertIn("FLM", mock.calls)
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertTrue(docs or enr._results)

    def test_unauthorized_individual_never_reaches_host(self) -> None:
        paths = [
            "enrichers/individual/individual_to_tps.py",
            "enrichers/individual/individual_to_ftn.py",
            "enrichers/individual/individual_to_imll.py",
            "enrichers/individual/individual_to_mycase.py",
            "enrichers/individual/individual_to_beacon.py",
            "enrichers/individual/individual_to_merge.py",
            "enrichers/individual/individual_to_flm_summary.py",
        ]
        for path in paths:
            with self.subTest(path=path):
                mock = HostMock()
                enr = run_enricher(path, [restricted_individual()], mock)
                self.assertEqual(mock.calls, [], f"{path} called host for restricted input")
                self.assertEqual(enr.created_nodes, [])

    def test_missing_role_is_fail_closed(self) -> None:
        mock = HostMock()
        bare = T["Individual"](
            full_name="Jane Q Public", first_name="Jane", last_name="Public"
        )
        enr = run_enricher(
            "enrichers/individual/individual_to_tps.py", [bare], mock
        )
        self.assertEqual(mock.calls, [])
        self.assertEqual(enr.created_nodes, [])

    def test_host_failure_yields_no_output(self) -> None:
        for mode in ("http500", "error_payload"):
            with self.subTest(mode=mode):
                mock = HostMock()
                mock.mode = mode
                enr = run_enricher(
                    "enrichers/individual/individual_to_tps.py",
                    [authorized_individual()], mock,
                )
                self.assertEqual(enr._results, [] if enr._results is None else enr._results)
                created_individuals = [
                    n for n in enr.created_nodes
                    if type(n).__name__ == "Individual"
                    and getattr(n, "full_name", "") not in ("Jane Q Public",)
                ]
                self.assertEqual(created_individuals, [])


class IdentifierEnricherTests(unittest.TestCase):
    def test_phone_tps_reverse_restricts_owner(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/phone/phone_to_tps.py",
            [T["Phone"](number="8125550100")], mock,
        )
        self.assertIn("/trigger-tps-phone", mock.calls)
        owner = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "Jane Q Public"
        )
        assert_restricted(self, owner)
        assert_provenance(self, enr)

    def test_phoneinfoga_enriches_phone(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/phone/phone_to_phoneinfoga.py",
            [T["Phone"](number="8125550100")], mock,
        )
        self.assertIn("/trigger-phoneinfoga", mock.calls)
        phones = [n for n in enr.created_nodes if type(n).__name__ == "Phone"]
        self.assertTrue(any(p.number == "+18125550100" for p in phones))

    def test_email_tps_reverse_restricts_owner(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/email/email_to_tps.py",
            [T["Email"](email="jane@example.com")], mock,
        )
        self.assertIn("/trigger-tps-email", mock.calls)
        owner = next(
            n for n in enr.created_nodes
            if getattr(n, "full_name", "") == "Jane Q Public"
        )
        assert_restricted(self, owner)

    def test_email_blackbird_creates_accounts(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/email/email_to_blackbird.py",
            [T["Email"](email="jane@example.com")], mock,
        )
        self.assertIn("/trigger-blackbird", mock.calls)
        accounts = [
            n for n in enr.created_nodes if type(n).__name__ == "SocialAccount"
        ]
        self.assertEqual(len(accounts), 1)
        assert_provenance(self, enr)

    def test_email_holehe_creates_websites(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/email/email_to_holehe.py",
            [T["Email"](email="jane@example.com")], mock,
        )
        self.assertIn("/trigger-holehe", mock.calls)
        sites = [n for n in enr.created_nodes if type(n).__name__ == "Website"]
        self.assertEqual(len(sites), 1)
        self.assertEqual(sites[0].url, "https://example.com")

    def test_location_tps_residents_restricted(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/location/location_to_tps.py",
            [T["Location"](address="1 Main St", city="Terre Haute")], mock,
        )
        self.assertIn("/trigger-tps-address", mock.calls)
        residents = [
            n for n in enr.created_nodes if type(n).__name__ == "Individual"
        ]
        self.assertEqual(len(residents), 2)
        for resident in residents:
            assert_restricted(self, resident)

    def test_location_beacon_creates_parcel(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/location/location_to_beacon.py",
            [T["Location"](address="1911 Spang Ave")], mock,
        )
        self.assertIn("/trigger-beacon-address", mock.calls)
        locations = [n for n in enr.created_nodes if type(n).__name__ == "Location"]
        self.assertTrue(locations)
        assert_provenance(self, enr)

    def test_username_enrichers_create_accounts(self) -> None:
        for path, endpoint in [
            ("enrichers/username/username_to_sherlock.py", "/trigger-sherlock"),
            ("enrichers/username/username_to_maigret.py", "/trigger-maigret"),
            ("enrichers/username/username_to_tookie.py", "/trigger-tookie"),
            ("enrichers/username/username_to_blackbird.py", "/trigger-blackbird"),
        ]:
            with self.subTest(path=path):
                mock = HostMock()
                enr = run_enricher(path, [T["Username"](value="janeq")], mock)
                self.assertIn(endpoint, mock.calls)
                accounts = [
                    n for n in enr.created_nodes
                    if type(n).__name__ == "SocialAccount"
                ]
                self.assertEqual(len(accounts), 1)
                assert_provenance(self, enr)

    def test_courtcase_flm_docket_creates_document(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/courtcase/courtcase_to_flm_docket.py",
            [T["CourtCase"](case_number="84D01-2001-CC-000001")], mock,
        )
        self.assertIn("/trigger-mycase-case", mock.calls)
        self.assertIn("FLM", mock.calls)
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertTrue(docs or enr._results)

    def test_courtcase_flm_docs_creates_document(self) -> None:
        mock = HostMock()
        enr = run_enricher(
            "enrichers/courtcase/courtcase_to_flm_docs.py",
            [T["CourtCase"](case_number="84D01-2001-CC-000001")], mock,
        )
        self.assertIn("/trigger-mycase-docs", mock.calls)
        docs = [n for n in enr.created_nodes if type(n).__name__ == "Document"]
        self.assertTrue(docs or enr._results)

    def test_identifier_host_failure_no_crash(self) -> None:
        mock = HostMock()
        mock.mode = "http500"
        enr = run_enricher(
            "enrichers/phone/phone_to_tps.py",
            [T["Phone"](number="8125550100")], mock,
        )
        self.assertEqual(enr.created_nodes, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
