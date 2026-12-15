"""Flowsint enricher: Indiana statewide parcel record for an address.

Input: a Location node. Output: the parcel Location enriched
from official statewide sources beyond Beacon Schneider:

- IGIO/IndianaMap parcel FeatureServer (address -> parcel id,
  situs, taxing units, centroid, harvest load date), then
- Indiana DLGF Assessment Search by parcel+county (owner,
  mailing address, assessed value/year) when it responds.

Beacon rule: only the street address is sent to the parcel
search; city/state/zip are verified from the returned record.
A city/state mismatch, or multiple exact-street parcels the
seed city/zip cannot disambiguate, fails closed: candidates
are kept as a leads Document and no owner/parcel edges are
written. A DLGF failure (its search returned a generic error
page for every probe on 2026-12-15) is a named partial cause:
the IGIO parcel still lands, owner/assessed fields stay empty,
and the job ends incomplete naming the DLGF cause.

Address observations carry the source-reported date (IGIO
harvest ``loaddate`` / DLGF assessment date) on the Location
(``source_reported_at``/``last_reported``) and on OWNS/LIVES_AT
edges, with tier-1 source names (``indiana_parcel_assessor_*``)
so address_verdict scores them as official-record evidence.
Every parcel also gets an evidence Document whose
``evidence_sha256`` hashes the canonical merged record.
"""

import json
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual, Location

from flowsint_enrichers import partial_identifiers as _pi
from flowsint_enrichers.individual.individual_to_beacon import (
    parse_beacon_owner,
)
from flowsint_enrichers.osint_common import (
    ROLE_RELATED_PERSON,
    RelationshipTracker,
    attach_record_url,
    extract_street_address,
    mark_related,
    person_key,
    provenance,
    stamp,
)
from flowsint_enrichers.parcel_indiana import (
    IGIO_CREDIT,
    SOURCE_DLGF,
    SOURCE_IGIO,
    ParcelSourceError,
    dlgf_fetch_detail,
    dlgf_search,
    evidence_sha256,
    igio_query_url,
    igio_search_by_street,
    merge_parcel_records,
)
from flowsint_enrichers.registry import flowsint_enricher

SOURCE = SOURCE_IGIO


def parcel_record_to_location(record: Dict[str, Any]) -> Location:
    """Build the enriched parcel Location from a merged record.

    Args:
        record: Merged IGIO+DLGF parcel record.

    Returns:
        Location with parcel/assessor props, stamped with the
        IGIO source and its reported (harvest load) date.
    """
    loc = Location(
        address=record.get("street", ""),
        city=record.get("city", ""),
        state=record.get("state", "IN"),
        country="US",
        zip=record.get("zip", ""),
        parcel_id=record.get("parcel_id", ""),
        state_parcel_id=record.get("state_parcel_id", ""),
        local_id=record.get("local_id", ""),
        county_name=record.get("county_name", ""),
        county_id=record.get("county_id", ""),
        property_class_code=record.get("property_class_code", ""),
        property_type=record.get("property_type", ""),
        tax_district_code=record.get("tax_district_code", ""),
        tax_township=record.get("tax_township", ""),
        owner_name=record.get("owner_name", ""),
        mailing_address=record.get("mailing_address", ""),
        assessed_value=record.get("assessed_value", ""),
        assessed_year=record.get("assessed_year", ""),
        transfer_date=record.get("transfer_date", ""),
        appraisal_date=record.get("appraisal_date", ""),
        legal_description=record.get("legal_description", ""),
        latitude=record.get("latitude"),
        longitude=record.get("longitude"),
        parcel_source_credit=IGIO_CREDIT,
        evidence_sha256=evidence_sha256(record),
        last_reported=record.get("reported_date", ""),
    )
    return stamp(
        loc,
        source=SOURCE,
        source_reported_at=record.get("reported_date") or None,
    )


def verify_city_state(
    seed: Location, record: Dict[str, Any]
) -> Optional[str]:
    """Verify a parcel record against the seed city/state/zip.

    Args:
        seed: Input Location (city/state/zip may be partial).
        record: Candidate parcel record from street-only search.

    Returns:
        ``None`` when verified or the seed carries nothing to
        check against; otherwise a mismatch description. The
        record's values are never silently overwritten.
    """
    seed_city = (seed.city or "").strip()
    seed_state = str(getattr(seed, "state", "") or "").strip()
    seed_zip = (seed.zip or "").strip()[:5]
    problems: List[str] = []
    if seed_city and record.get("city") and (
        seed_city.lower() != str(record["city"]).lower()
    ):
        problems.append(
            f"city seed={seed_city} parcel={record['city']}"
        )
    if seed_state and record.get("state") and (
        seed_state.upper() != str(record["state"]).upper()
    ):
        problems.append(
            f"state seed={seed_state} parcel={record['state']}"
        )
    if seed_zip and record.get("zip") and seed_zip != record["zip"]:
        problems.append(f"zip seed={seed_zip} parcel={record['zip']}")
    return "; ".join(problems) if problems else None


@flowsint_enricher
class LocationToIndianaParcelEnricher(Enricher):
    """[Indiana Parcel] Takes an address and finds its statewide parcel record."""

    InputType = Location
    OutputType = Location

    def __init__(
        self,
        sketch_id: Optional[str] = None,
        scan_id: Optional[str] = None,
        vault=None,
        params: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            sketch_id=sketch_id,
            scan_id=scan_id,
            params_schema=self.get_params_schema(),
            vault=vault,
            params=params,
        )

    @classmethod
    def required_params(cls) -> bool:
        return False

    @classmethod
    def get_params_schema(cls) -> List[Dict[str, Any]]:
        return [
            {
                "name": "assessment_year",
                "type": "string",
                "default": "",
                "description": (
                    "DLGF assessment year override (blank = "
                    "latest year the DLGF form offers)."
                ),
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "location_to_indiana_parcel"

    @classmethod
    def category(cls) -> str:
        return "Location"

    @classmethod
    def key(cls) -> str:
        return "address"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, str):
                cleaned.append(Location(
                    address=item.strip(), city="", state="",
                    zip="", country="US",
                ))
            elif isinstance(item, dict) and item.get("address"):
                cleaned.append(Location(
                    **{"city": "", "state": "", "zip": "",
                       "country": "US", **item}
                ))
            elif isinstance(item, Location):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[Indiana Parcel] The input type did not match."},
            )
        return cleaned

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Resolve each address to its Indiana parcel record."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        failures: List[str] = []
        year = str(self.params.get("assessment_year") or "").strip()

        for loc in data:
            street = extract_street_address(loc.address or "")
            if not street:
                failures.append(
                    f"{loc.address}: street_address_required"
                )
                continue
            try:
                candidates = igio_search_by_street(street)
            except ParcelSourceError as exc:
                failures.append(f"{street}: {exc.cause} ({exc.detail})")
                continue
            if not candidates:
                failures.append(
                    f"{street}: no_indiana_parcel_match "
                    "(IGIO 2025 harvest has no exact-street parcel)"
                )
                continue
            verified = [
                record for record in candidates
                if verify_city_state(loc, record) is None
            ]
            if len(verified) != 1:
                # Ambiguous or city/state mismatch: leads only,
                # never a guessed parcel or owner edge.
                reason = (
                    "ambiguous_parcel_candidates"
                    if len(verified) > 1
                    else "city_state_mismatch"
                )
                failures.append(
                    f"{street}: {reason} "
                    f"({len(candidates)} exact-street candidate(s), "
                    f"{len(verified)} verified against seed "
                    "city/state/zip)"
                )
                self._extracted_data.append({
                    "location": loc, "record": None,
                    "leads": candidates, "lead_reason": reason,
                })
                continue

            igio_record = verified[0]
            dlgf_record: Optional[Dict[str, Any]] = None
            county_id = str(igio_record.get("county_id") or "")
            # DLGF parcel search keys on the 18-digit state
            # parcel id (dashed form returned no rows live);
            # fall back to exact street search within the county.
            state_parcel_id = str(
                igio_record.get("state_parcel_id") or ""
            )
            if county_id and (state_parcel_id or street):
                try:
                    dlgf_rows = (
                        dlgf_search(
                            county_id,
                            parcel_id=state_parcel_id,
                            assessment_year=year,
                        )
                        if state_parcel_id else []
                    )
                    if not dlgf_rows:
                        dlgf_rows = dlgf_search(
                            county_id,
                            street=street,
                            assessment_year=year,
                        )
                    dlgf_record = next(
                        (
                            row for row in dlgf_rows
                            if row.get("parcel_id") == state_parcel_id
                        ),
                        None,
                    )
                    if dlgf_rows and dlgf_record is None:
                        failures.append(
                            f"{street}: dlgf_parcel_mismatch "
                            "(DLGF rows did not carry the IGIO "
                            "state parcel id; owner/value left empty)"
                        )
                    if dlgf_record is not None and dlgf_record.get(
                        "detail_url"
                    ):
                        try:
                            detail = dlgf_fetch_detail(
                                str(dlgf_record["detail_url"])
                            )
                            dlgf_record = {**dlgf_record, **{
                                key: value
                                for key, value in detail.items()
                                if value not in ("", None)
                            }}
                        except ParcelSourceError as exc:
                            failures.append(
                                f"{street}: {exc.cause} "
                                f"({exc.detail}); DLGF row kept, "
                                "detail fields unchecked"
                            )
                except ParcelSourceError as exc:
                    failures.append(
                        f"{street}: {exc.cause} ({exc.detail}); "
                        "IGIO parcel kept, owner/assessed unchecked"
                    )
            record = merge_parcel_records(igio_record, dlgf_record)
            enriched_loc = parcel_record_to_location(record)
            record_url = str(record.get("detail_url") or "") or igio_query_url(
                str(record.get("parcel_id") or "")
            )
            attach_record_url(
                enriched_loc, record_url,
                enricher="location_to_indiana_parcel", source=SOURCE,
            )
            self._extracted_data.append({
                "location": loc, "enriched": enriched_loc,
                "record": record, "leads": [], "lead_reason": "",
                "record_url": record_url,
            })
            enriched.append(enriched_loc)

        if failures:
            self._job_outcome = {
                "status": "incomplete",
                "reason": "indiana parcel incomplete: " + "; ".join(failures),
                "sources_checked": [SOURCE_IGIO, SOURCE_DLGF],
                "sources_unchecked": [],
                "suggested_prerequisites": [],
            }
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write parcel, evidence, and owner nodes/edges.

        Owners are related people (enrichment blocked). LIVES_AT
        is written only when the DLGF mailing address contains
        the situs street, mirroring the Beacon enricher.
        """
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            loc = extraction["location"]
            record = extraction.get("record")
            loc_key = (
                f"address:{loc.address}_{loc.city}_{loc.zip}".lower()
            )
            if not tracker.node_seen(loc_key):
                tracker.mark_node(loc_key)
                self.create_node(stamp(loc, source=SOURCE))

            if record is None:
                leads = extraction.get("leads") or []
                doc = stamp(Document(
                    title=(
                        f"Indiana parcel leads for {loc.address} "
                        f"({extraction.get('lead_reason')})"
                    ),
                    doc_type="parcel_leads",
                    needs_review=True,
                    lead_reason=extraction.get("lead_reason", ""),
                    candidates_json=json.dumps(leads, default=str),
                ), source=SOURCE)
                doc_key = f"doc:parcel-leads:{loc_key}"
                if not tracker.node_seen(doc_key):
                    tracker.mark_node(doc_key)
                    self.create_node(doc)
                if tracker.should_create_relationship(
                    loc_key, doc_key, "HAS_RECORD"
                ):
                    self.create_relationship(
                        loc, doc, "HAS_RECORD",
                        properties=provenance(SOURCE),
                    )
                continue

            enriched = extraction["enriched"]
            parcel_key = f"parcel:{record.get('parcel_id') or enriched.address}"
            # Fold onto the input node when it is the same full
            # address; otherwise link SAME_AS (Beacon pattern).
            canonical = enriched
            same_node = False
            try:
                in_components = _pi.address_components_from_props({
                    "address": getattr(loc, "address", "") or "",
                    "city": getattr(loc, "city", "") or "",
                    "state": getattr(loc, "state", "") or "",
                    "zip": getattr(loc, "zip", "") or "",
                    "address_partial": getattr(
                        loc, "address_partial", False
                    ),
                })
                parcel_components = _pi.parse_address_components({
                    "street": record.get("street", ""),
                    "city": record.get("city", ""),
                    "state": record.get("state", ""),
                    "zip": record.get("zip", ""),
                })
                if (
                    in_components and parcel_components
                    and in_components.get("complete")
                    and parcel_components.get("complete")
                    and _pi.addresses_equivalent(
                        in_components, parcel_components
                    )
                ):
                    for field in (
                        "parcel_id", "state_parcel_id", "local_id",
                        "county_name", "county_id",
                        "property_class_code", "property_type",
                        "tax_district_code", "tax_township",
                        "owner_name", "mailing_address",
                        "assessed_value", "assessed_year",
                        "transfer_date", "appraisal_date",
                        "legal_description", "latitude", "longitude",
                        "evidence_sha256", "last_reported",
                        "source_reported_at",
                    ):
                        setattr(loc, field, getattr(enriched, field, ""))
                    stamp(
                        loc, source=SOURCE,
                        source_reported_at=record.get("reported_date")
                        or None,
                    )
                    canonical = loc
                    same_node = True
            except Exception as exc:  # noqa: BLE001 - SAME_AS fallback
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Indiana Parcel] canonical fold fell back: {exc}"},
                )
            if not tracker.node_seen(parcel_key):
                tracker.mark_node(parcel_key)
                self.create_node(canonical)
            if not same_node and tracker.should_create_relationship(
                parcel_key, loc_key, "SAME_AS"
            ):
                self.create_relationship(
                    enriched, loc, "SAME_AS",
                    properties=provenance(SOURCE),
                )

            evidence = stamp(Document(
                title=(
                    f"Indiana parcel evidence "
                    f"{record.get('parcel_id') or record.get('street')}"
                ),
                doc_type="parcel_evidence",
                source_url=extraction.get("record_url", ""),
                parcel_id=record.get("parcel_id", ""),
                evidence_sha256=evidence_sha256(record),
                record_json=json.dumps(record, sort_keys=True, default=str),
                reported_date=record.get("reported_date", ""),
                source_credit=IGIO_CREDIT,
            ), source=SOURCE)
            evidence_key = (
                f"doc:parcel-evidence:{record.get('parcel_id')}"
            )
            if not tracker.node_seen(evidence_key):
                tracker.mark_node(evidence_key)
                self.create_node(evidence)
            if tracker.should_create_relationship(
                parcel_key, evidence_key, "HAS_RECORD"
            ):
                self.create_relationship(
                    canonical, evidence, "HAS_RECORD",
                    properties=provenance(SOURCE),
                )

            owner_name = str(record.get("owner_name") or "")
            # County rolls render "LAST FIRST [& co-owner]" (or
            # comma form); normalize comma form to that shape.
            owner_search = owner_name.replace(",", " ")
            for person in parse_beacon_owner(owner_search):
                full = person["full"]
                if not full:
                    continue
                owner_ind = Individual(
                    first_name=person["first"],
                    middle_name=person["middle"],
                    last_name=person["last"],
                    full_name=full,
                    owner_name_raw=owner_name,
                )
                mark_related(owner_ind, ROLE_RELATED_PERSON)
                attach_record_url(
                    owner_ind, extraction.get("record_url"),
                    source=SOURCE_DLGF, own_record=False,
                )
                owner_key = person_key(full, None)
                if not tracker.node_seen(owner_key):
                    tracker.mark_node(owner_key)
                    self.create_node(stamp(owner_ind, source=SOURCE_DLGF))
                edge_props = {
                    **provenance(SOURCE_DLGF),
                    "reported_date": record.get("reported_date", ""),
                    "last_reported": record.get("reported_date", ""),
                    "source_reported_at": record.get("reported_date", ""),
                    "assessed_year": record.get("assessed_year", ""),
                    "evidence_sha256": evidence_sha256(record),
                }
                if tracker.should_create_relationship(
                    owner_key, parcel_key, "OWNS"
                ):
                    self.create_relationship(
                        owner_ind, canonical, "OWNS",
                        properties=edge_props,
                    )
                mailing = str(record.get("mailing_address") or "")
                street = str(record.get("street") or "")
                if mailing and street and street.lower() in mailing.lower():
                    if tracker.should_create_relationship(
                        owner_key, parcel_key, "LIVES_AT"
                    ):
                        self.create_relationship(
                            owner_ind, canonical, "LIVES_AT",
                            properties=edge_props,
                        )
        return results
