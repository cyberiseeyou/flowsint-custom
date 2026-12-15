"""Indiana statewide parcel/assessor enricher tests.

Fixtures are synthetic records in the live-verified IGIO
attribute shape and the documented DLGF result-table shape;
no real person's parcel data is committed. Live verification
(2026-12-15, known Terre Haute ground truth) is reported in
the track handoff, not encoded here.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from enricher_harness import install_stubs, load_enricher  # noqa: E402

handles = install_stubs()
parcel = sys.modules["flowsint_enrichers.parcel_indiana"]
Individual = handles["types"]["Individual"]
Location = handles["types"]["Location"]

IGIO_ATTRS = {
    "state_parcel_id": "840602154003000099",
    "parcel_id": "84-06-02-154-003.000-099",
    "local_id": "9999",
    "prop_add": None,
    "prop_city": None,
    "prop_state": None,
    "prop_zip": None,
    "dlgf_prop_address": "123 MAIN ST",
    "dlgf_prop_address_city": "TERRE HAUTE",
    "dlgf_prop_address_state": "IN",
    "dlgf_prop_address_zip": "47805",
    "dlgf_prop_class_code": "510",
    "county_fips": "18167",
    "county_id": "84",
    "esri_zip": "47805",
    "tax_county": "VIGO COUNTY",
    "tax_township": "HARRISON TOWNSHIP",
    "tax_city": "TERRE HAUTE CIVIL CITY",
    "latitude": 39.5,
    "longitude": -87.4,
    "source_originator": "Vigo County",
    "loaddate": 1757376000000,  # 2025-09-09 UTC
}

DLGF_HTML = """
<html><body><table class="datagrid">
<tr><th>PARCEL</th><th>OWNER</th><th>ADDRESS</th><th>CITY</th>
<th>ZIP</th><th>Details</th></tr>
<tr><td>840602154003000099</td>
<td>PUBLIC JANE Q &amp; JOHN</td><td>123 MAIN ST</td>
<td>TERRE HAUTE</td><td>47805</td>
<td><a href="AssessmentDetail.aspx?ID=111">Details</a></td></tr>
<tr><td>840602154004000099</td><td>PUBLIC ROBERT</td>
<td>125 MAIN ST</td><td>TERRE HAUTE</td><td>47805</td>
<td><a href="AssessmentDetail.aspx?ID=112">Details</a></td></tr>
</table></body></html>
"""

DLGF_DETAIL_HTML = """
<html><body><table>
<tr><td>Parcel</td><td>840602154003000099</td></tr>
<tr><td>Assessment Year</td><td>2025</td></tr>
<tr><td>Owner</td><td>PUBLIC JANE Q &amp; JOHN</td></tr>
<tr><td>Property Address</td><td>123 MAIN ST</td></tr>
<tr><td>Property City</td><td>TERRE HAUTE</td></tr>
<tr><td>Property Zip</td><td>47805</td></tr>
<tr><td>Property Class Code</td><td>510</td></tr>
<tr><td>Legal Description</td><td>EXAMPLE SUB LOTS 1-2</td></tr>
<tr><td>Owner Address</td><td>123 Main St</td></tr>
<tr><td>Owner City</td><td>Terre Haute</td></tr>
<tr><td>Owner State</td><td>IN</td></tr>
<tr><td>Owner Zip</td><td>47805-0001</td></tr>
<tr><td>Date Transferred to Owner</td><td>07/14/1989</td></tr>
<tr><td>Current Assessed Value Total Land</td><td>$11,300.00</td></tr>
<tr><td>Current Assessed Value Total Improvements</td><td>$84,200.00</td></tr>
<tr><td>Assessed Value Total Land and Improvements</td><td>$95,500.00</td></tr>
<tr><td>Appraisal Date</td><td>1/1/2025 12:00:00 AM</td></tr>
</table></body></html>
"""


def test_parse_igio_feature_dlgf_address_fallback() -> None:
    """Vigo-style rows populate dlgf_* situs fields, not prop_*."""
    record = parcel.parse_igio_feature(IGIO_ATTRS)
    assert record["street"] == "123 Main St"
    assert record["city"] == "Terre Haute"
    assert record["state"] == "IN"
    assert record["zip"] == "47805"
    assert record["county_id"] == "84"
    assert record["reported_date"] == "2025-09-09"
    assert record["owner_name"] == ""  # IGIO carries no owners


def test_parse_dlgf_results_and_error_page() -> None:
    """DLGF table maps by header; error page fails closed."""
    rows = parcel.parse_dlgf_results_html(DLGF_HTML)
    assert len(rows) == 2
    assert rows[0]["owner_name"] == "PUBLIC JANE Q & JOHN"
    assert rows[0]["parcel_id"] == "840602154003000099"
    assert rows[0]["city"] == "TERRE HAUTE"
    assert rows[0]["detail_id"] == "111"
    assert rows[0]["detail_url"].endswith("AssessmentDetail.aspx?ID=111")
    with pytest.raises(parcel.ParcelSourceError) as excinfo:
        parcel.parse_dlgf_results_html(
            "<html>An error has occured!</html>"
        )
    assert excinfo.value.cause == "dlgf_error_page"


def test_parse_dlgf_detail() -> None:
    """Detail page: mailing, transfer date, assessed total."""
    detail = parcel.parse_dlgf_detail_html(DLGF_DETAIL_HTML)
    assert detail["mailing_address"].startswith("123 Main St")
    assert detail["transfer_date"] == "1989-07-14"
    assert detail["assessed_value"] == "$95,500.00"
    assert detail["assessed_land"] == "$11,300.00"
    assert detail["appraisal_date"] == "2025-01-01"
    assert detail["reported_date"] == "2025-01-01"
    assert detail["legal_description"] == "EXAMPLE SUB LOTS 1-2"


def test_merge_and_evidence_hash() -> None:
    """Merge keeps IGIO situs + DLGF owner/value; hash is stable."""
    igio = parcel.parse_igio_feature(IGIO_ATTRS)
    dlgf = parcel.parse_dlgf_results_html(DLGF_HTML)[0]
    dlgf.update(parcel.parse_dlgf_detail_html(DLGF_DETAIL_HTML))
    merged = parcel.merge_parcel_records(igio, dlgf)
    assert merged["street"] == "123 Main St"
    assert merged["owner_name"] == "PUBLIC JANE Q & JOHN"
    assert merged["assessed_value"] == "$95,500.00"
    assert merged["transfer_date"] == "1989-07-14"
    assert merged["reported_date"] == "2025-09-09"  # latest wins
    digest = parcel.evidence_sha256(merged)
    canonical = json.dumps(
        merged, sort_keys=True, separators=(",", ":"), default=str
    )
    assert digest == hashlib.sha256(canonical.encode()).hexdigest()
    assert parcel.evidence_sha256(dict(merged)) == digest


def test_county_resolution_never_guesses() -> None:
    """County param/inference resolves Vigo; unknown stays empty."""
    assert parcel.county_code_for("Vigo") == "84"
    assert parcel.county_code_for("Vigo County") == "84"
    assert parcel.county_code_for("84") == "84"
    assert parcel.county_code_for("Nowhere") == ""
    assert parcel.county_code_for("") == ""


def test_source_names_are_tier1() -> None:
    """Source names carry parcel/assessor tier-1 markers."""
    for source in (parcel.SOURCE_IGIO, parcel.SOURCE_DLGF):
        assert "parcel" in source or "assessor" in source


def _patch_sources(monkeypatch, module, **replacements) -> None:
    """Patch source functions on a loaded enricher module."""
    for name, func in replacements.items():
        monkeypatch.setattr(module, name, func)


def test_location_enricher_verified_parcel_and_owner(monkeypatch) -> None:
    """Address -> IGIO parcel + DLGF owner, OWNS/LIVES_AT, evidence."""
    cls = load_enricher(
        "enrichers/location/location_to_indiana_parcel.py"
    )
    module = sys.modules[cls.__module__]
    igio = parcel.parse_igio_feature(IGIO_ATTRS)
    dlgf = parcel.parse_dlgf_results_html(DLGF_HTML)[0]
    dlgf.update({"assessed_year": "2025", "reported_date": "2025-01-01"})
    detail = parcel.parse_dlgf_detail_html(DLGF_DETAIL_HTML)
    _patch_sources(
        monkeypatch, module,
        igio_search_by_street=lambda street: [igio],
        dlgf_search=lambda county, **kw: [dlgf],
        dlgf_fetch_detail=lambda url: detail,
    )
    enricher = cls()
    seed = Location(
        address="123 Main St", city="Terre Haute", state="IN",
        zip="47805", country="US",
    )
    results = asyncio.run(enricher.execute([seed]))
    assert len(results) == 1
    assert results[0].parcel_id == "84-06-02-154-003.000-099"
    assert results[0].source_reported_at == "2025-09-09"
    assert results[0].transfer_date == "1989-07-14"
    assert results[0].assessed_value == "$95,500.00"
    assert results[0].evidence_sha256
    labels = [rel["label"] for rel in enricher.created_relationships]
    assert labels.count("OWNS") == 2  # Jane + co-owner John
    assert "LIVES_AT" in labels  # mailing == situs street
    assert "HAS_RECORD" in labels  # evidence document
    owns = [
        rel for rel in enricher.created_relationships
        if rel["label"] == "OWNS"
    ][0]
    assert owns["properties"]["source"] == parcel.SOURCE_DLGF
    assert owns["properties"]["last_reported"] == "2025-09-09"
    assert enricher._job_outcome is None


def test_location_enricher_city_mismatch_leads_only(monkeypatch) -> None:
    """City mismatch fails closed: leads doc, no OWNS, incomplete."""
    cls = load_enricher(
        "enrichers/location/location_to_indiana_parcel.py"
    )
    module = sys.modules[cls.__module__]
    igio = parcel.parse_igio_feature(IGIO_ATTRS)
    _patch_sources(
        monkeypatch, module,
        igio_search_by_street=lambda street: [igio],
    )
    enricher = cls()
    seed = Location(
        address="123 Main St", city="Indianapolis", state="IN",
        zip="46204", country="US",
    )
    results = asyncio.run(enricher.execute([seed]))
    assert results == []
    assert enricher._job_outcome["status"] == "incomplete"
    assert "city_state_mismatch" in enricher._job_outcome["reason"]
    labels = [rel["label"] for rel in enricher.created_relationships]
    assert "OWNS" not in labels
    assert "HAS_RECORD" in labels


def test_location_enricher_dlgf_blocked_partial(monkeypatch) -> None:
    """DLGF error page: IGIO parcel lands, incomplete names cause."""
    cls = load_enricher(
        "enrichers/location/location_to_indiana_parcel.py"
    )
    module = sys.modules[cls.__module__]
    igio = parcel.parse_igio_feature(IGIO_ATTRS)

    def blocked(county, **kw):
        raise parcel.ParcelSourceError("dlgf_error_page", "probe")

    _patch_sources(
        monkeypatch, module,
        igio_search_by_street=lambda street: [igio],
        dlgf_search=blocked,
    )
    enricher = cls()
    seed = Location(
        address="123 Main St", city="Terre Haute", state="IN",
        zip="47805", country="US",
    )
    results = asyncio.run(enricher.execute([seed]))
    assert len(results) == 1
    assert results[0].owner_name == ""
    assert enricher._job_outcome["status"] == "incomplete"
    assert "dlgf_error_page" in enricher._job_outcome["reason"]


def test_individual_enricher_owner_gate(monkeypatch) -> None:
    """Seed-matched row -> OWNS; same-surname row stays a lead."""
    cls = load_enricher(
        "enrichers/individual/individual_to_indiana_parcel.py"
    )
    module = sys.modules[cls.__module__]
    rows = parcel.parse_dlgf_results_html(DLGF_HTML)
    for row in rows:
        row.update({
            "assessed_year": "2025", "reported_date": "2025-01-01",
            "city": "Terre Haute", "zip": "47805",
        })
    igio = parcel.parse_igio_feature(IGIO_ATTRS)
    detail = parcel.parse_dlgf_detail_html(DLGF_DETAIL_HTML)
    _patch_sources(
        monkeypatch, module,
        dlgf_search=lambda county, **kw: rows,
        dlgf_fetch_detail=lambda url: detail,
        igio_search_by_parcel=lambda parcel_id: [igio],
    )
    enricher = cls(params={"county": "Vigo"})
    seed = Individual(
        first_name="Jane", middle_name="Q", last_name="Public",
        full_name="Jane Q Public",
        investigation_role="primary_subject",
        enrichment_allowed=True,
    )
    results = asyncio.run(enricher.execute([seed]))
    assert len(results) == 1
    assert results[0].parcel_id == "84-06-02-154-003.000-099"
    labels = [rel["label"] for rel in enricher.created_relationships]
    assert "OWNS" in labels
    # Robert Public (wrong person) is a leads document only.
    docs = [
        node for node in enricher.created_nodes
        if type(node).__name__ == "Document"
        and getattr(node, "doc_type", "") == "parcel_leads"
    ]
    assert len(docs) == 1
    assert "ROBERT" in docs[0].candidates_json


def test_individual_enricher_county_required(monkeypatch) -> None:
    """No county param and no seed city: incomplete, no search."""
    cls = load_enricher(
        "enrichers/individual/individual_to_indiana_parcel.py"
    )
    module = sys.modules[cls.__module__]

    def forbidden(county, **kw):  # pragma: no cover - must not run
        raise AssertionError("DLGF searched without a county")

    _patch_sources(monkeypatch, module, dlgf_search=forbidden)
    enricher = cls()
    seed = Individual(
        first_name="Jane", last_name="Public",
        full_name="Jane Public",
        investigation_role="primary_subject",
        enrichment_allowed=True,
    )
    results = asyncio.run(enricher.execute([seed]))
    assert results == []
    assert "county_required" in enricher._job_outcome["reason"]
