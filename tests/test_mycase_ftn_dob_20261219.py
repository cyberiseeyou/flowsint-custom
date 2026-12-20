"""Regression tests: MyCase/FTN DOB extraction defects (2026-12-19).

Mat's order: "My case enricher should return DOB or even Family
Tree Now might as well." Defects covered, all with synthetic
fixtures (no real person's DOB):

* host _handle_mycase dropped party DOB/address/description;
* MyCase enricher had no DOB handling and swallowed host
  errors as succeeded-empty;
* FTN parser/enricher dropped day precision and the subject
  fold was fill-only, so 1963 never extended to 1963-11;
* graph seed protection reverted precision extensions;
* ThatsThem/FPS fabricated January for year-only sources.
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

import enricher_harness as harness  # noqa: E402

HANDLES = harness.install_stubs()
T = HANDLES["types"]
OC = HANDLES["osint_common"]
ROOT = Path(__file__).resolve().parents[1]
VERIFIED = {"verified": True, "ambiguous": False,
            "chosen_verdict": {"verified": True}, "candidate_verdicts": []}


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class _FakeResponse:
    def __init__(self, status: int, payload: Dict[str, Any]) -> None:
        self.status_code = status
        self._payload = payload
        self.text = str(payload)

    def json(self) -> Dict[str, Any]:
        return self._payload


class HostMock:
    """host_api_client.post mock keyed by endpoint path."""

    def __init__(
        self,
        responses: Dict[str, Any],
        status: int = 200,
    ) -> None:
        self.responses = responses
        self.status = status
        self.calls: List[str] = []

    def post(self, url: str, json: Any = None, timeout: int = 300,
             headers: Any = None) -> _FakeResponse:
        path = next(
            (known for known in self.responses if url.endswith(known)),
            "/" + url.rstrip("/").split("/")[-1],
        )
        self.calls.append(path)
        return _FakeResponse(self.status, self.responses.get(path, {}))


def run_enricher(path: str, inputs: List[Any], mock: HostMock) -> Any:
    cls = harness.load_enricher(path)
    HANDLES["host_api_client"].post = mock.post
    enricher = cls()
    enricher._results = asyncio.run(enricher.execute(list(inputs)))
    return enricher


def subject(**overrides: Any) -> Any:
    props = {
        "full_name": "Jane Q Public", "first_name": "Jane",
        "middle_name": "Q", "last_name": "Public",
        "investigation_role": "primary_subject",
        "enrichment_allowed": True,
        "birth_date": "1985-03",
        "place_of_residence": "Terre Haute, IN",
    }
    props.update(overrides)
    return T["Individual"](**props)


def mycase_case(
    case_number: str = "84D01-2001-CC-000001",
    case_type: str = "Civil Collection",
    parties: Optional[List[Dict[str, Any]]] = None,
    docket_text: str = "",
) -> Dict[str, Any]:
    parties = parties if parties is not None else [{
        "name": "PUBLIC, JANE Q", "role": "Defendant",
        "dob": "03/04/1985",
        "address": "1 Main St, Terre Haute, IN 47805",
    }]
    return {
        "case_number": case_number, "status": "Open",
        "court": "Vigo Superior Court 1", "filing_date": "2020-01-15",
        "case_type": case_type,
        "parties": [p["name"] for p in parties],
        "party_details": parties, "charges": [],
        "docket_text": docket_text,
        "detail_url": "https://mycase.example/case/1",
    }


def run_mycase(cases: List[Dict[str, Any]], ind: Any = None) -> Any:
    mock = HostMock({"/trigger-mycase": {"processed": cases}})
    return run_enricher(
        "enrichers/individual/individual_to_mycase.py",
        [ind or subject()], mock,
    )


# ---------------------------------------------------------------------------
# Shared birth-date precision helper
# ---------------------------------------------------------------------------

def test_normalize_birth_date_forms() -> None:
    n = OC.normalize_birth_date
    assert n("03/04/1985") == "1985-03-04"
    assert n("1985-03-04") == "1985-03-04"
    assert n("1985-03-04T00:00:00") == "1985-03-04"
    assert n("03/1985") == "1985-03"
    assert n("1985-03") == "1985-03"
    assert n("1985") == "1985"
    assert n("Mar 1985") == "1985-03"
    assert n("March 4, 1985") == "1985-03-04"
    assert n("4 Mar 1985") == "1985-03-04"
    assert n(None) is None
    assert n("") is None
    assert n("02/30/1985") is None
    assert n("1985-13") is None
    assert n("not a date") is None


def test_precision_fill_extend_conflict_downgrade() -> None:
    apply_ = OC.apply_birth_date_precision
    assert apply_(None, "1985-03-04") == ("1985-03-04", "fill")
    assert apply_("1985", "1985-03") == ("1985-03", "extend")
    assert apply_("1985-03", "1985-03-04") == ("1985-03-04", "extend")
    assert apply_("1985-03-04", "1985-03-04") == ("1985-03-04", "unchanged")
    assert apply_("1985-03-04", "1985-03") == (
        "1985-03-04", "downgrade_refused",
    )
    assert apply_("1985-03", "1985-04-04") == ("1985-03", "conflict")
    assert apply_("1985-03", "garbage") == ("1985-03", "invalid")
    # Year-only source never fabricates a month.
    assert OC.birth_date_from_parts(1985, None, None) == "1985"
    assert OC.birth_date_from_parts(1985, None, 4) == "1985"
    assert OC.birth_date_from_parts(1985, "Mar", 4) == "1985-03-04"


def test_merge_conflict_records_seed_conflicts() -> None:
    ind = subject()
    assert OC.merge_birth_date_into(ind, "1985-04-04", source="x") == "conflict"
    assert ind.birth_date == "1985-03"
    assert "1985-04-04" in ind.seed_conflicts
    assert OC.merge_birth_date_into(ind, "1985-03-04", source="x") == "extend"
    assert ind.birth_date == "1985-03-04"


# ---------------------------------------------------------------------------
# Host MyCase party passthrough + redaction
# ---------------------------------------------------------------------------

def _host_module():
    sys.path.insert(0, str(ROOT / "host-api"))
    sys.path.insert(0, str(ROOT / "scrapers"))
    import tps_host_api

    return tps_host_api


def test_host_party_detail_passthrough() -> None:
    host = _host_module()
    detail = host._mycase_party_detail({
        "Name": "PUBLIC, JANE Q", "ExtConnCodeDesc": "Defendant",
        "ActiveWarrants": 0, "DOB": "03/04/1985", "DOD": None,
        "Description": "Female", "ExtendedName": "PUBLIC, JANE QUINN",
        "PartyKey": "P123",
        "Address": "1 Main St, Terre Haute, IN 47805",
    })
    assert detail["dob"] == "03/04/1985"
    assert detail["address"].startswith("1 Main St")
    assert detail["description"] == "Female"
    assert detail["extended_name"] == "PUBLIC, JANE QUINN"
    assert detail["party_key"] == "P123"


def test_host_handle_mycase_carries_dob_and_redacts_docket(monkeypatch) -> None:
    host = _host_module()
    summary = {
        "CaseNumber": "84D01-2001-CC-000001",
        "Parties": [
            {"Name": "PUBLIC, JANE Q", "ExtConnCodeDesc": "Defendant",
             "DOB": "03/04/1985", "Address": "1 Main St"},
            {"Name": "DOE, JOHN", "ExtConnCodeDesc": "Plaintiff",
             "DOB": "07/08/1980", "Address": "2 Oak St"},
        ],
        "Events": [], "Charges": [], "CrossRefs": [],
    }
    fake_mycase = types.SimpleNamespace(
        MyCaseClient=lambda: types.SimpleNamespace(
            search_case_summaries=lambda query: [{
                "summary": summary,
                "search_row": {"CaseNumber": summary["CaseNumber"]},
                "detail_url": "https://mycase.example/case/1",
                "case_token": "tok",
            }]
        ),
        MyCaseSearchQuery=lambda **kw: kw,
        case_summary_to_text=lambda s, case_token=None: (
            "Defendant DOB 03/04/1985; plaintiff born 1980-07-08."
        ),
    )
    fake_pv = types.SimpleNamespace(
        search_name_forms=lambda first, last, facts: [{
            "first": first, "last": last, "surname": last,
            "full_name": f"{first} {last}", "source": "primary",
        }]
    )
    monkeypatch.setattr(
        host, "_import_scraper",
        lambda name: fake_mycase if name == "mycase_indiana" else fake_pv,
    )
    result = host._handle_mycase(
        {"first": "Jane", "last": "Public"}, None
    )
    processed = result["processed"]
    assert len(processed) == 1
    details = processed[0]["party_details"]
    assert details[0]["dob"] == "03/04/1985"
    assert details[1]["dob"] == "07/08/1980"
    # Docket/evidence text carries no party DOB in any form.
    assert "03/04/1985" not in processed[0]["docket_text"]
    assert "1980-07-08" not in processed[0]["docket_text"]
    assert "[DOB redacted]" in processed[0]["docket_text"]


# ---------------------------------------------------------------------------
# MyCase enricher DOB gating
# ---------------------------------------------------------------------------

def test_mycase_gated_consistent_dob_writes_full_date() -> None:
    ind = subject()
    enr = run_mycase([
        mycase_case(),
        mycase_case(case_number="84D01-2002-CC-000002"),
    ], ind)
    assert ind.birth_date == "1985-03-04"
    assert ind.birth_date_source == "indiana_mycase"
    report = enr._job_outcome["dob"][0]
    assert report["written"]["birth_date"] == "1985-03-04"
    assert report["written"]["action"] == "extend"


def test_mycase_prefix_conflict_no_write() -> None:
    ind = subject()  # known 1985-03; DOB says April, address anchors
    case = mycase_case(parties=[{
        "name": "PUBLIC, JANE Q", "role": "Defendant",
        "dob": "04/04/1985",
        "address": "1 Main St, Terre Haute, IN 47805",
    }])
    enr = run_mycase([case], ind)
    assert ind.birth_date == "1985-03"
    report = enr._job_outcome["dob"][0]
    assert report["written"] is None
    assert report["conflicts"]


def test_mycase_disagreeing_gated_cases_no_write() -> None:
    ind = subject(birth_date="1985")
    enr = run_mycase([
        mycase_case(parties=[{
            "name": "PUBLIC, JANE Q", "role": "Defendant",
            "dob": "03/04/1985", "address": "Terre Haute, IN",
        }]),
        mycase_case(
            case_number="84D01-2002-CC-000002",
            parties=[{
                "name": "PUBLIC, JANE Q", "role": "Defendant",
                "dob": "03/05/1985", "address": "Terre Haute, IN",
            }],
        ),
    ], ind)
    assert ind.birth_date == "1985"
    report = enr._job_outcome["dob"][0]
    assert report["written"] is None
    assert "disagree" in report["reason"]


def test_mycase_dissolution_context_lead_only() -> None:
    ind = subject(full_name="Jane Q Smith", last_name="Smith")
    case = mycase_case(
        case_type="Dissolution of Marriage",
        parties=[
            {"name": "PUBLIC, JANE Q", "role": "Petitioner",
             "dob": "03/04/1985", "address": "Terre Haute, IN"},
            {"name": "PUBLIC, JOHN", "role": "Respondent",
             "dob": "07/08/1980", "address": "Terre Haute, IN"},
        ],
    )
    enr = run_mycase([case], ind)
    assert ind.birth_date == "1985-03"  # unchanged: lead only
    report = enr._job_outcome["dob"][0]
    assert report["written"] is None
    assert report["leads"][0]["basis"] == "dissolution_context"


def test_mycase_no_anchor_lead_only() -> None:
    ind = subject(birth_date=None, place_of_residence="Elsewhere, IL",
                  middle_name="Z")
    case = mycase_case(parties=[{
        "name": "PUBLIC, JANE Q", "role": "Defendant",
        "dob": "03/04/1985", "address": "9 Far Away, Chicago, IL",
    }])
    enr = run_mycase([case], ind)
    assert not ind.birth_date
    assert enr._job_outcome["dob"][0]["leads"]


def test_mycase_child_and_attorney_dob_never_written() -> None:
    ind = subject()
    case = mycase_case(
        case_type="Dissolution of Marriage",
        parties=[
            {"name": "PUBLIC, JANE Q", "role": "Petitioner",
             "dob": "03/04/1985", "address": "Terre Haute, IN"},
            {"name": "PUBLIC, KID", "role": "Minor Child",
             "dob": "01/02/2015", "address": ""},
            {"name": "LAWYER, LOU", "role": "Attorney",
             "dob": "05/06/1970", "address": ""},
            {"name": "DOE, JOHN", "role": "Respondent",
             "dob": "07/08/1980", "address": "2 Oak St"},
        ],
    )
    enr = run_mycase([case], ind)
    by_name = {
        getattr(n, "full_name", ""): n
        for n in enr.created_nodes
        if type(n).__name__ == "Individual"
    }
    assert not getattr(by_name["Kid Public"], "birth_date", None)
    assert not getattr(by_name["Lou Lawyer"], "birth_date", None)
    # Non-subject adult party DOB on its own node, with provenance.
    assert by_name["John Doe"].birth_date == "1980-07-08"
    assert by_name["John Doe"].birth_date_source == "indiana_mycase"


def test_mycase_host_500_incomplete_not_succeeded_empty() -> None:
    mock = HostMock(
        {"/trigger-mycase": {"error": "host exploded"}}, status=500
    )
    enr = run_enricher(
        "enrichers/individual/individual_to_mycase.py",
        [subject()], mock,
    )
    assert enr._job_outcome["status"] == "incomplete"
    assert enr._job_outcome["host_failures"]


def test_mycase_host_200_error_incomplete() -> None:
    mock = HostMock({"/trigger-mycase": {
        "error": "lookup failed", "status": "error",
    }})
    enr = run_enricher(
        "enrichers/individual/individual_to_mycase.py",
        [subject()], mock,
    )
    assert enr._job_outcome["status"] == "incomplete"


def test_mycase_processed_empty_succeeded_checked() -> None:
    enr = run_mycase([])
    assert enr._job_outcome["status"] == "succeeded"
    assert enr._job_outcome["checked_zero"] is True
    assert "0 cases" in enr._job_outcome["reason"]


# ---------------------------------------------------------------------------
# FTN parser + enricher precision
# ---------------------------------------------------------------------------

def _ftn_scraper():
    # Stub browser-only deps; parser functions are pure.
    scrapling = types.ModuleType("scrapling")
    fetchers = types.ModuleType("scrapling.fetchers")
    fetchers.StealthyFetcher = object
    scrapling.fetchers = fetchers
    sys.modules.setdefault("scrapling", scrapling)
    sys.modules.setdefault("scrapling.fetchers", fetchers)
    pv_stub = types.ModuleType("person_verification")
    pv_stub.SubjectFacts = object  # annotation evaluated at def time
    sys.modules["person_verification"] = pv_stub
    return _load("ftn_scraper_dob_test", ROOT / "scrapers" / "ftn.py")


def test_ftn_parse_born_precisions() -> None:
    ftn = _ftn_scraper()
    assert ftn._parse_born("Nov 1963") == {
        "birth_month": "Nov", "birth_day": None, "birth_year": 1963,
    }
    assert ftn._parse_born("Nov 15, 1963")["birth_day"] == 15
    assert ftn._parse_born("November 15, 1963")["birth_day"] == 15
    assert ftn._parse_born("15 Nov 1963")["birth_day"] == 15
    assert ftn._parse_born("11/15/1963") == {
        "birth_month": "Nov", "birth_day": 15, "birth_year": 1963,
    }
    assert ftn._parse_born("1963") == {
        "birth_month": None, "birth_day": None, "birth_year": 1963,
    }
    # Invalid day is dropped, never stored or mangled into month.
    bad = ftn._parse_born("Nov 31, 1963")
    assert bad["birth_day"] is None and bad["birth_month"] == "Nov"


def run_canonical_ftn(ind: Any, mock: HostMock) -> Any:
    """Run the canonical FTN enricher against canonical osint_common.

    The harness loads the stale overlay osint_common (missing
    apply_found_name); swap in the package copy for this run.
    """
    # Canonical FTN imports flowsint_types.name_normalization
    # mid-scan; the harness types stub is not a package.
    _load(
        "flowsint_types.name_normalization",
        ROOT / "flowsint-types" / "src" / "flowsint_types"
        / "name_normalization.py",
    )
    canonical = _load(
        "flowsint_enrichers.osint_common",
        ROOT / "flowsint-enrichers" / "src" / "flowsint_enrichers"
        / "osint_common.py",
    )
    try:
        # Load directly: harness.load_enricher reinstalls the
        # overlay osint_common, undoing the swap.
        module = _load(
            "canonical_ftn_enricher",
            ROOT / "flowsint-enrichers" / "src"
            / "flowsint_enrichers" / "individual"
            / "individual_to_ftn.py",
        )
        HANDLES["host_api_client"].post = mock.post
        enricher = module.IndividualToFtnEnricher()
        enricher._results = asyncio.run(enricher.execute([ind]))
        return enricher
    finally:
        sys.modules["flowsint_enrichers.osint_common"] = OC
        assert canonical is not OC


def test_ftn_enricher_composes_day_and_extends_seed() -> None:
    ind = subject(birth_date="1985")
    mock = HostMock({"/trigger-ftn": {
        "status": "success", "verification": VERIFIED,
        "person": {
            "name": "Jane Q Public", "age": 41,
            "birth_month": "Mar", "birth_day": 4, "birth_year": 1985,
            "current_address": {}, "past_addresses": [],
            "phones": [], "relatives": [], "associates": [],
            "aliases": [],
        },
    }})
    run_canonical_ftn(ind, mock)
    assert ind.birth_date == "1985-03-04"


def test_ftn_month_year_extends_year_seed() -> None:
    ind = subject(birth_date="1985")
    mock = HostMock({"/trigger-ftn": {
        "status": "success", "verification": VERIFIED,
        "person": {
            "name": "Jane Q Public", "age": 41,
            "birth_month": "Mar", "birth_year": 1985,
            "current_address": {}, "past_addresses": [],
            "phones": [], "relatives": [], "associates": [],
            "aliases": [],
        },
    }})
    run_canonical_ftn(ind, mock)
    assert ind.birth_date == "1985-03"


# ---------------------------------------------------------------------------
# ThatsThem / FPS: no fabricated January
# ---------------------------------------------------------------------------

def test_thatsthem_year_only_no_january() -> None:
    ind = subject(birth_date=None)
    mock = HostMock({"/trigger-thatsthem": {
        "chosen": {"birth_year": 1985, "birth_month": None,
                   "aliases": []},
        "verification": VERIFIED, "candidates": [],
    }})
    run_enricher(
        "enrichers/individual/individual_to_thatsthem.py", [ind], mock
    )
    assert ind.birth_date == "1985"


def test_fps_year_only_no_january() -> None:
    ind = subject(birth_date=None)
    mock = HostMock({"/trigger-fastpeoplesearch": {
        "chosen": {"detail": {"birth_year": 1985, "birth_month": None},
                   "aliases": []},
        "verification": VERIFIED, "candidates": [],
    }})
    run_enricher(
        "enrichers/individual/individual_to_fastpeoplesearch.py",
        [ind], mock,
    )
    assert ind.birth_date == "1985"


# ---------------------------------------------------------------------------
# Graph seed protection: extension allowed, replacement blocked
# ---------------------------------------------------------------------------

def test_graph_seed_birth_date_extension_vs_replacement() -> None:
    from flowsint_core.core.graph.service import GraphService

    assert GraphService._is_birth_date_extension("1985", "1985-03")
    assert GraphService._is_birth_date_extension("1985", "1985-03-04")
    assert GraphService._is_birth_date_extension("1985-03", "1985-03-04")
    assert not GraphService._is_birth_date_extension("1985", "1986-03-04")
    assert not GraphService._is_birth_date_extension("1985-03", "1985-04-04")
    assert not GraphService._is_birth_date_extension("1985-03-04", "1985-03")
    assert not GraphService._is_birth_date_extension("1985", "1985-13-01")

    existing = {
        "nodeType": "individual", "nodeLabel": "Jane Q Public",
        "uuid": "seed-uuid",
        "nodeProperties.sources": ["investigator_seed"],
        "nodeProperties.source": "investigator_seed",
        "nodeProperties.birth_date": "1985",
        "nodeProperties.full_name": "Jane Q Public",
    }
    repo = types.SimpleNamespace(
        get_node_by_type_label=lambda *a, **kw: dict(existing)
    )
    service = GraphService(
        sketch_id="sketch-1", repository=repo, enable_batching=False
    )
    service.record_observations = False

    extension = {
        "nodeType": "individual", "nodeLabel": "Jane Q Public",
        "nodeProperties.source": "familytreenow",
        "nodeProperties.birth_date": "1985-03",
        "nodeProperties.full_name": "Jane Q Public",
    }
    service._protect_seed_identity(extension)
    assert extension["nodeProperties.birth_date"] == "1985-03"
    assert "nodeProperties.seed_conflicts" not in extension

    replacement = {
        "nodeType": "individual", "nodeLabel": "Jane Q Public",
        "nodeProperties.source": "familytreenow",
        "nodeProperties.birth_date": "1986-03-04",
        "nodeProperties.full_name": "Jane Q Public",
    }
    service._protect_seed_identity(replacement)
    assert replacement["nodeProperties.birth_date"] == "1985"
    assert "1986-03-04" in replacement["nodeProperties.seed_conflicts"]
