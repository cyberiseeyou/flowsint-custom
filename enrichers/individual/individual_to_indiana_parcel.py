"""Flowsint enricher: Indiana parcels owned by a person (statewide).

Input: an Individual node. Output: parcel Location nodes they
own, from official statewide sources beyond Beacon Schneider:

- Indiana DLGF Assessment Search owner-name search within one
  county (owner, situs, parcel id, mailing, assessed value),
  then
- IGIO/IndianaMap parcel FeatureServer by parcel id to verify
  situs city/state/zip, taxing units, centroid, and harvest
  load date.

DLGF search is county-scoped, so county comes from the
``county`` param, else an unambiguous seed city inference
(Terre Haute -> Vigo), else the job ends incomplete with
``county_required`` — county is never guessed from a bare
Indiana tie. Surname variants are searched too (a parcel may
be titled under a married/maiden name), pooled by parcel id.

Verification gate (wrong-person prevention): a DLGF row only
becomes an OWNS edge when its owner name matches the seed
(first + surname/variant, formal-name aware). Non-matching
rows are kept as a leads Document for review and create no
person/parcel nodes. Co-owners on a verified parcel are
related people (enrichment blocked).

Address observations carry source-reported dates (DLGF
assessment date / IGIO harvest load date) and tier-1 source
names for address_verdict; each parcel gets an evidence
Document with the merged record's SHA-256.
"""

import json
import re
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual, Location

from flowsint_enrichers.individual.individual_to_beacon import (
    owner_matches_seed,
    parcel_to_location,
    parse_beacon_owner,
)
from flowsint_enrichers.location.location_to_indiana_parcel import (
    parcel_record_to_location,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.osint_common import (
    ROLE_RELATED_PERSON,
    RelationshipTracker,
    alternate_surnames_for,
    attach_record_url,
    formal_first_name,
    mark_related,
    mark_subject,
    person_key,
    provenance,
    stamp,
    write_address_reconciled,
)
from flowsint_enrichers.parcel_indiana import (
    CITY_COUNTY,
    IGIO_CREDIT,
    SOURCE_DLGF,
    SOURCE_IGIO,
    ParcelSourceError,
    county_code_for,
    dlgf_fetch_detail,
    dlgf_search,
    evidence_sha256,
    igio_query_url,
    igio_search_by_parcel,
    merge_parcel_records,
)
from flowsint_enrichers.registry import flowsint_enricher

SOURCE = SOURCE_DLGF
MAX_OWNER_ROWS = 50


def owner_row_matches_seed(seed: Individual, owner_name: str) -> bool:
    """True when a DLGF owner string is the seed person.

    Order-insensitive token gate: the seed surname (or a surname
    variant) plus the seed first name (or its formal form) must
    both appear in the owner string, which handles
    ``LAST FIRST``, ``First Last``, and comma forms. A surname
    alone never verifies — common-surname rows stay leads.

    Args:
        seed: Seed Individual.
        owner_name: Owner string from the assessment roll.

    Returns:
        Whether the row may be attributed to the seed.
    """
    for person in parse_beacon_owner(owner_name.replace(",", " ")):
        if owner_matches_seed(seed, person):
            return True
    tokens = {
        token.lower()
        for token in re.sub(r"[^A-Za-z ]+", " ", owner_name).split()
    }
    seed_first = (seed.first_name or "").strip()
    seed_last = (seed.last_name or "").strip()
    if not seed_first and seed.full_name:
        parts = seed.full_name.strip().split()
        if len(parts) >= 2:
            seed_first, seed_last = parts[0], parts[-1]
    surnames = {seed_last.lower()} | {
        surname.lower() for surname in alternate_surnames_for(seed)
    }
    if not (tokens & surnames):
        return False
    first_forms = {seed_first.lower()}
    formal = formal_first_name(seed_first) if seed_first else None
    if formal:
        first_forms.add(formal.lower())
    return bool(tokens & first_forms)


def seed_county_code(seed: Individual, param_county: str) -> str:
    """Resolve the DLGF county for a seed person.

    Args:
        seed: Seed Individual (city/residence props inspected).
        param_county: Explicit ``county`` param (name or code).

    Returns:
        DLGF county code, or ``""`` when it cannot be known
        without guessing.
    """
    code = county_code_for(param_county)
    if code:
        return code
    texts = [
        str(getattr(seed, "city", "") or ""),
        str(getattr(seed, "place_of_residence", "") or ""),
    ]
    current = getattr(seed, "current_address", None)
    if current is not None:
        texts.append(str(getattr(current, "city", "") or ""))
        if isinstance(current, dict):
            texts.append(str(current.get("city") or ""))
    for text in texts:
        lowered = text.strip().lower()
        for city, city_code in CITY_COUNTY.items():
            if city in lowered:
                return city_code
    return ""


@flowsint_enricher
class IndividualToIndianaParcelEnricher(Enricher):
    """[Indiana Parcel] Takes a person and finds Indiana parcels they own."""

    InputType = Individual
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
                "name": "county",
                "type": "string",
                "default": "",
                "description": (
                    "Indiana county name or DLGF code for the "
                    "owner search (e.g. Vigo / 84). Blank infers "
                    "only unambiguous seed cities (Terre Haute "
                    "-> Vigo); otherwise the run ends incomplete."
                ),
            },
            {
                "name": "assessment_year",
                "type": "string",
                "default": "",
                "description": (
                    "DLGF assessment year override (blank = "
                    "latest year the DLGF form offers)."
                ),
            },
        ]

    @classmethod
    def name(cls) -> str:
        return "individual_to_indiana_parcel"

    @classmethod
    def category(cls) -> str:
        return "Individual"

    @classmethod
    def key(cls) -> str:
        return "full_name"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            try:
                assert_enrichment_allowed(item)
            except ValueError as exc:
                Logger.error(self.sketch_id, {"message": str(exc)})
                continue
            if isinstance(item, str):
                cleaned.append(Individual.from_string(item.strip()))
            elif isinstance(item, dict) and item.get("full_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, Individual):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[Indiana Parcel] The input type did not match."},
            )
        return cleaned

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Search DLGF by owner surname(s), verify, enrich via IGIO."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        failures: List[str] = []
        param_county = str(self.params.get("county") or "").strip()
        year = str(self.params.get("assessment_year") or "").strip()

        for ind in data:
            county_code = seed_county_code(ind, param_county)
            label = ind.full_name or ind.last_name or "person"
            if not county_code:
                failures.append(
                    f"{label}: county_required (DLGF owner search "
                    "is county-scoped; pass county=Vigo or seed a "
                    "Terre Haute residence)"
                )
                continue
            surnames: List[str] = []
            for surname in [ind.last_name or ""] + alternate_surnames_for(ind):
                if surname and surname.lower() not in [
                    known.lower() for known in surnames
                ]:
                    surnames.append(surname)
            if not surnames:
                failures.append(f"{label}: surname_required")
                continue

            rows: List[Dict[str, Any]] = []
            seen_rows: set = set()
            for surname in surnames:
                try:
                    found = dlgf_search(
                        county_code,
                        owner_name=surname,
                        assessment_year=year,
                    )
                except ParcelSourceError as exc:
                    failures.append(
                        f"{label}: {exc.cause} ({exc.detail})"
                    )
                    continue
                for row in found:
                    row_key = (
                        row.get("parcel_id") or "",
                        row.get("owner_name") or "",
                        row.get("street") or "",
                    )
                    if row_key not in seen_rows:
                        seen_rows.add(row_key)
                        rows.append(row)
            if len(rows) > MAX_OWNER_ROWS:
                failures.append(
                    f"{label}: too_many_owner_rows ({len(rows)} "
                    "DLGF rows; narrow by county/year before "
                    "attributing parcels)"
                )
                self._extracted_data.append({
                    "individual": ind, "record": None,
                    "leads": rows, "lead_reason": "too_many_owner_rows",
                })
                continue

            verified_rows = [
                row for row in rows
                if owner_row_matches_seed(
                    ind, str(row.get("owner_name") or "")
                )
            ]
            lead_rows = [row for row in rows if row not in verified_rows]
            if lead_rows:
                self._extracted_data.append({
                    "individual": ind, "record": None,
                    "leads": lead_rows,
                    "lead_reason": "owner_name_mismatch",
                })
            if rows and not verified_rows:
                failures.append(
                    f"{label}: owner_name_mismatch ({len(rows)} "
                    "DLGF row(s) kept as leads; none matched the "
                    "seed first+surname)"
                )
            if not rows and not failures:
                failures.append(
                    f"{label}: no_indiana_parcel_match (DLGF "
                    f"county {county_code} returned no owner rows)"
                )

            for row in verified_rows:
                # Detail page (mailing, transfer date, assessed
                # values) only for seed-verified rows — never
                # fetch wrong-person parcel details.
                if row.get("detail_url"):
                    try:
                        detail = dlgf_fetch_detail(
                            str(row["detail_url"])
                        )
                        row = {**row, **{
                            key: value
                            for key, value in detail.items()
                            if value not in ("", None)
                        }}
                    except ParcelSourceError as exc:
                        failures.append(
                            f"{label}: {exc.cause} ({exc.detail}); "
                            "DLGF row kept, detail fields unchecked"
                        )
                igio_record: Optional[Dict[str, Any]] = None
                if row.get("parcel_id"):
                    try:
                        igio_rows = igio_search_by_parcel(
                            str(row["parcel_id"])
                        )
                        igio_record = igio_rows[0] if igio_rows else None
                        if not igio_rows:
                            failures.append(
                                f"{label}: igio_parcel_not_found "
                                f"({row['parcel_id']} absent from "
                                "IGIO 2025 harvest; DLGF record kept)"
                            )
                    except ParcelSourceError as exc:
                        failures.append(
                            f"{label}: {exc.cause} ({exc.detail}); "
                            "DLGF record kept"
                        )
                record = merge_parcel_records(igio_record, row)
                if not record.get("street"):
                    failures.append(
                        f"{label}: parcel_without_situs_address "
                        f"({record.get('parcel_id') or 'no parcel id'} "
                        "kept as lead)"
                    )
                    self._extracted_data.append({
                        "individual": ind, "record": None,
                        "leads": [record],
                        "lead_reason": "parcel_without_situs_address",
                    })
                    continue
                mark_subject(ind)
                loc = parcel_record_to_location(record)
                record_url = str(
                    record.get("detail_url") or ""
                ) or igio_query_url(str(record.get("parcel_id") or ""))
                attach_record_url(
                    loc, record_url,
                    enricher="location_to_indiana_parcel",
                    source=SOURCE_IGIO,
                )
                self._extracted_data.append({
                    "individual": ind, "location": loc,
                    "record": record, "leads": [],
                    "lead_reason": "", "record_url": record_url,
                })
                enriched.append(loc)

        if failures:
            self._job_outcome = {
                "status": "incomplete",
                "reason": "indiana parcel incomplete: " + "; ".join(failures),
                "sources_checked": [SOURCE_DLGF, SOURCE_IGIO],
                "sources_unchecked": [],
                "suggested_prerequisites": [],
            }
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write seed OWNS, co-owners, evidence, and leads.

        The seed parcel Location goes through address
        reconciliation (partial completion / duplicate reuse)
        exactly like the Beacon owner search; co-owners are
        related people with enrichment blocked.
        """
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            ind = extraction["individual"]
            seed_key = person_key(
                ind.full_name or "", getattr(ind, "age", None)
            )
            if not tracker.node_seen(seed_key):
                tracker.mark_node(seed_key)
                self.create_node(stamp(ind, source=SOURCE))

            record = extraction.get("record")
            if record is None:
                leads = extraction.get("leads") or []
                doc = stamp(Document(
                    title=(
                        f"Indiana parcel leads for "
                        f"{ind.full_name or ind.last_name} "
                        f"({extraction.get('lead_reason')})"
                    ),
                    doc_type="parcel_leads",
                    needs_review=True,
                    lead_reason=extraction.get("lead_reason", ""),
                    candidates_json=json.dumps(leads, default=str),
                ), source=SOURCE)
                doc_key = (
                    f"doc:parcel-leads:{seed_key}:"
                    f"{extraction.get('lead_reason')}"
                )
                if not tracker.node_seen(doc_key):
                    tracker.mark_node(doc_key)
                    self.create_node(doc)
                if tracker.should_create_relationship(
                    seed_key, doc_key, "HAS_RECORD"
                ):
                    self.create_relationship(
                        ind, doc, "HAS_RECORD",
                        properties=provenance(SOURCE),
                    )
                continue

            loc = extraction["location"]
            parcel_props = {
                field: getattr(loc, field, "")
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
                )
            }
            edge_props = {
                **provenance(SOURCE),
                "reported_date": record.get("reported_date", ""),
                "last_reported": record.get("reported_date", ""),
                "source_reported_at": record.get("reported_date", ""),
                "assessed_year": record.get("assessed_year", ""),
                "evidence_sha256": evidence_sha256(record),
            }
            _outcome, canonical = write_address_reconciled(
                self, ind,
                {
                    "street": record.get("street", ""),
                    "city": record.get("city", ""),
                    "state": record.get("state", ""),
                    "zip": record.get("zip", ""),
                },
                "OWNS", SOURCE, tracker,
                edge_props=edge_props,
                extra_node_props=parcel_props,
                src_key=seed_key,
            )
            parcel_key = (
                f"parcel:{record.get('parcel_id') or loc.address}"
            )
            tracker.mark_node(parcel_key)
            # Owner-occupied: DLGF mailing street == situs street.
            mailing = str(record.get("mailing_address") or "")
            street = str(record.get("street") or "")
            if mailing and street and street.lower() in mailing.lower():
                if tracker.should_create_relationship(
                    seed_key, parcel_key, "LIVES_AT"
                ):
                    self.create_relationship(
                        ind, canonical, "LIVES_AT",
                        properties=edge_props,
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
                record_json=json.dumps(
                    record, sort_keys=True, default=str
                ),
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
            for person in parse_beacon_owner(owner_name.replace(",", " ")):
                if owner_matches_seed(ind, person):
                    continue  # seed OWNS already written above
                full = person["full"]
                if not full:
                    continue
                co_owner = Individual(
                    first_name=person["first"],
                    middle_name=person["middle"],
                    last_name=person["last"],
                    full_name=full,
                    owner_name_raw=owner_name,
                )
                mark_related(co_owner, ROLE_RELATED_PERSON)
                owner_key = person_key(full, None)
                if not tracker.node_seen(owner_key):
                    tracker.mark_node(owner_key)
                    self.create_node(stamp(co_owner, source=SOURCE))
                if tracker.should_create_relationship(
                    owner_key, parcel_key, "OWNS"
                ):
                    self.create_relationship(
                        co_owner, canonical, "OWNS",
                        properties=edge_props,
                    )
                mailing = str(record.get("mailing_address") or "")
                street = str(record.get("street") or "")
                if mailing and street and street.lower() in mailing.lower():
                    if tracker.should_create_relationship(
                        owner_key, parcel_key, "LIVES_AT"
                    ):
                        self.create_relationship(
                            co_owner, canonical, "LIVES_AT",
                            properties=edge_props,
                        )
        return results


# Re-exported for tests/callers that build a Location the
# Beacon way from a parcel dict; keeps one parcel->Location
# mapping surface.
__all__ = [
    "IndividualToIndianaParcelEnricher",
    "owner_row_matches_seed",
    "seed_county_code",
    "parcel_to_location",
]
