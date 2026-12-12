"""Flowsint enricher: Beacon Schneider parcel search by owner name.

Input: an Individual node. Output: the parcel(s) they own as Location
nodes (with parcel_id, legal description, acreage, class, dwelling
details and assessed value as extra properties) plus the co-owner
Individual nodes.

Calls the host API bridge (/trigger-beacon-name), which wraps beacon.py.

Investigation-role rules: the seed Individual is the primary subject.
Co-owners are related people with enrichment blocked — co-ownership is
relationship evidence, not a reason to enrich them.
"""

import re
from typing import Any, Dict, List, Optional, Tuple, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual, Location

from flowsint_enrichers.osint_common import (
    ROLE_RELATED_PERSON,
    RelationshipTracker,
    alternate_surnames_for,
    attach_record_url,
    direct_url_for,
    formal_first_name,
    host_api_post,
    mark_related,
    mark_subject,
    names_match,
    note_direct_fetch,
    person_key,
    provenance,
    record_url_from_result,
    reject_suspect_url,
    stamp,
    variant_name_forms_for,
    write_address_reconciled,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.registry import flowsint_enricher

SOURCE = "beacon_schneider"
SUFFIXES = {"Jr", "Sr", "II", "III", "IV", "V"}


def parse_beacon_owner(owner_name: str) -> List[Dict[str, str]]:
    """Split a Beacon owner string into person name parts.

    Beacon renders owners as "LAST FIRST MIDDLE SUFFIX" and joins
    co-owners with " & ": "Conder Malcolm L Jr & Rhonda L". The second
    owner inherits the first owner's last name.
    """
    if not owner_name:
        return []
    parts = [p.strip() for p in owner_name.split("&")]
    people: List[Dict[str, str]] = []
    last_name = ""
    for part in parts:
        tokens = part.split()
        if not tokens:
            continue
        if len(people) == 0:
            # First owner carries the last name.
            last_name = tokens[0]
            first = tokens[1] if len(tokens) > 1 else ""
            rest = tokens[2:]
        else:
            first = tokens[0]
            rest = tokens[1:]
        suffix = ""
        if rest and rest[-1] in SUFFIXES:
            suffix = rest[-1]
            rest = rest[:-1]
        middle = " ".join(rest)
        full = f"{first} {middle} {last_name}".strip()
        if suffix:
            full = f"{full} {suffix}"
        people.append({
            "first": first,
            "middle": middle,
            "last": last_name,
            "suffix": suffix,
            "full": re.sub(r"\s+", " ", full).strip(),
        })
    return people


def parcel_to_location(parcel: Dict[str, Any]) -> Optional[Location]:
    """Build a Location node for a Beacon parcel (with extra properties)."""
    addr = parcel.get("address") or {}
    street = addr.get("street", "")
    city = addr.get("city", "")
    zip_code = addr.get("zip", "")
    if not street:
        return None
    dwelling = parcel.get("dwelling") or {}
    valuation = parcel.get("valuation") or {}
    total = valuation.get("total") or {}
    latest_year = max(total.keys()) if total else ""
    media = parcel.get("media") or {}
    media_files = parcel.get("media_files") or {}
    return Location(
        address=street,
        city=city,
        state=addr.get("state", ""),
        country="US",
        zip=zip_code,
        parcel_id=parcel.get("parcel_id", ""),
        tax_id=parcel.get("tax_id", ""),
        legal_description=parcel.get("legal_description", ""),
        acreage=parcel.get("legal_acres", ""),
        property_class=parcel.get("class", ""),
        taxing_district=parcel.get("taxing_district", ""),
        year_built=dwelling.get("year_built", ""),
        bed_rooms=dwelling.get("bed_rooms", ""),
        full_baths=dwelling.get("full_baths", ""),
        finished_area=dwelling.get("finished_area", ""),
        assessed_value=total.get(latest_year, "") if latest_year else "",
        assessed_year=latest_year,
        beacon_url=parcel.get("report_url", ""),
        photo_urls=media.get("photos", []),
        sketch_url=media.get("sketch", ""),
        photo_files=media_files.get("photos", []),
        sketch_file=media_files.get("sketch", ""),
    )


def parcel_media_documents(parcel: Dict[str, Any]) -> List[Tuple[Document, str]]:
    """Build a Document node for each parcel photo and for the sketch.

    Each photo/sketch gets its own node (linked to the Location with
    HAS_PHOTO / HAS_SKETCH) so the investigator can review the images
    in the graph. The Document carries the local file path, the source
    URL, and the parcel ID. Returns [(Document, edge_type), ...].
    """
    docs: List[Tuple[Document, str]] = []
    media = parcel.get("media") or {}
    media_files = parcel.get("media_files") or {}
    parcel_id = parcel.get("parcel_id", "")
    addr = parcel.get("address") or {}
    street = addr.get("street", "") or parcel_id
    photos = media_files.get("photos") or []
    photo_urls = media.get("photos") or []
    for i, path in enumerate(photos):
        url = photo_urls[i] if i < len(photo_urls) else ""
        docs.append((
            stamp(Document(
                title=f"{street} — photo {i + 1}",
                doc_type="photo",
                file_path=str(path),
                source_url=url,
                parcel_id=parcel_id,
            ), source=SOURCE),
            "HAS_PHOTO",
        ))
    sketch_path = media_files.get("sketch") or ""
    if sketch_path:
        docs.append((
            stamp(Document(
                title=f"{street} — building sketch",
                doc_type="sketch",
                file_path=str(sketch_path),
                source_url=media.get("sketch", ""),
                parcel_id=parcel_id,
            ), source=SOURCE),
            "HAS_SKETCH",
        ))
    return docs


def owner_matches_seed(seed: Individual, found: Dict[str, str]) -> bool:
    """True if a parsed Beacon owner is the seed Individual.

    Matches on last name + first name, where the found first name may
    be the formal version of the seed's nickname (Jim -> James).
    Track J: the found surname may be any of the seed's surname
    variants (a parcel titled under a married/maiden name is
    still the seed's parcel).
    """
    seed_first = (seed.first_name or "").strip()
    seed_last = (seed.last_name or "").strip()
    if not seed_first and seed.full_name:
        parts = seed.full_name.strip().split()
        if len(parts) >= 2:
            from flowsint_types.name_normalization import (
                parse_person_name as _parse_seed,
            )

            _seed = _parse_seed(full_name=" ".join(parts))
            seed_first = _seed["first_name"] or parts[0]
            seed_last = _seed["last_name"] or parts[-1]
    found_first = (found.get("first") or "").strip()
    found_last = (found.get("last") or "").strip()
    if not seed_last or not found_last:
        return False
    seed_surnames = {seed_last.lower()} | {
        s.lower() for s in alternate_surnames_for(seed)
    }
    if found_last.lower() not in seed_surnames:
        return False
    if not seed_first or not found_first:
        return True
    if seed_first.lower() == found_first.lower():
        return True
    # Found first name is the formal version of the seed's nickname.
    return formal_first_name(seed_first) == found_first


@flowsint_enricher
class IndividualToBeaconEnricher(Enricher):
    """[Beacon] Takes a person and finds parcels they own."""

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
        return []

    @classmethod
    def name(cls) -> str:
        return "individual_to_beacon"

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
                {"message": "[Beacon] The input type did not match."},
            )
        return cleaned

    def _full_name(self, ind: Individual) -> str:
        """Best full name for the search (first + middle + last, or full_name)."""
        parts = [ind.first_name, ind.middle_name, ind.last_name]
        name = " ".join(p for p in parts if p).strip()
        if name:
            return name
        return (ind.full_name or "").strip()

    def __run_on_host(
        self, name: str, direct_url: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        Logger.info(
            self.sketch_id,
            {"message": f"[Beacon] Searching parcels owned by {name}..."},
        )
        payload: Dict[str, Any] = {"name": name}
        if direct_url:
            payload["direct_url"] = direct_url
        status, data = host_api_post(
            "/trigger-beacon-name", payload, timeout=300
        )
        if status == 200:
            note_direct_fetch(self, data, source=SOURCE)
            if data.get("status") == "error":
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Beacon] API returned error: {data.get('error')}"},
                )
                return None
            return data
        Logger.error(
            self.sketch_id,
            {"message": f"[Beacon] API request failed with status {status}: {data.get('error', '')}"},
        )
        return None

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Search parcels by owner name."""
        enriched: List[OutputType] = []
        self._extracted_data = []

        for ind in data:
            name = self._full_name(ind)
            if not name:
                continue
            stored_url = direct_url_for(
                ind, enricher="individual_to_beacon", source=SOURCE
            )
            # Track J: parcels may be titled under a maiden/
            # married surname — search every name form, pool
            # parcels deduped by parcel id.
            search_names = [name] + [
                form for form in variant_name_forms_for(ind)
                if form.lower() != name.lower()
            ]
            if stored_url:
                search_names = [name]
            seen_parcels: set = set()
            for search_name in search_names:
                outcome = self.__run_on_host(
                    search_name, direct_url=stored_url
                )
                if outcome and outcome.get("direct_fetch") and outcome.get("status") != "success":
                    self._job_outcome = reject_suspect_url(
                        self, ind,
                        str(outcome.get("direct_url") or stored_url or ""),
                        SOURCE, "Beacon", None,
                    )
                    break
                if not outcome or outcome.get("status") != "success":
                    Logger.info(
                        self.sketch_id,
                        {"message": f"[Beacon] No parcels found for {search_name}"},
                    )
                    continue
                parcel = outcome.get("parcel", {})
                if not parcel:
                    continue
                parcel_key = str(
                    parcel.get("parcel_id")
                    or parcel.get("report_url")
                    or ""
                )
                if parcel_key and parcel_key in seen_parcels:
                    continue
                if parcel_key:
                    seen_parcels.add(parcel_key)
                searched_surname = (
                    search_name.split()[-1] if search_name.split() else ""
                )
                parcel["searched_surname"] = searched_surname
                loc = parcel_to_location(parcel)
                if not loc:
                    continue
                mark_subject(ind)
                record_url = record_url_from_result(outcome) or parcel.get("report_url")
                attach_record_url(
                    loc, record_url,
                    enricher="location_to_beacon", source=SOURCE,
                )
                attach_record_url(
                    ind, record_url,
                    enricher="individual_to_beacon", source=SOURCE,
                )
                self._extracted_data.append(
                    {"individual": ind, "location": loc, "parcel": parcel,
                     "record_url": record_url}
                )
                enriched.append(stamp(loc, source=SOURCE))

        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the parcel node, owner nodes, media nodes, and relationships.

        Nodes dedupe by key; relationships dedupe by (source, target,
        type) — a co-owner on two parcels keeps both OWNS edges.
        Co-owners are related people (enrichment blocked).
        """
        if not self._graph_service:
            return results

        tracker = RelationshipTracker()
        prov = provenance(SOURCE)
        for extraction in self._extracted_data:
            ind = extraction["individual"]
            loc = extraction["location"]
            parcel = extraction["parcel"]

            owner_name = (parcel.get("owner") or {}).get("name", "")
            owners = parse_beacon_owner(owner_name)

            # Name-variant update FIRST: if a parsed owner IS the seed
            # Individual (possibly under a formal name — Jim vs James),
            # update the seed node to the formal name and keep the seed
            # name as an alias, so no duplicate node is created.
            for person in owners:
                if owner_matches_seed(ind, person):
                    seed_name = (ind.full_name or "").strip()
                    full = person["full"]
                    if seed_name and not names_match(full, seed_name):
                        if ind.aliases is None:
                            ind.aliases = []
                        if seed_name not in ind.aliases:
                            ind.aliases.append(seed_name)
                        ind.full_name = full
                        ind.first_name = person["first"]
                        ind.middle_name = person["middle"]
                        ind.last_name = person["last"]
                    break

            loc_key = f"parcel:{parcel.get('parcel_id') or loc.address}"
            seed_key = person_key(ind.full_name or "", getattr(ind, "age", None))
            if not tracker.node_seen(seed_key):
                tracker.mark_node(seed_key)
                self.create_node(stamp(ind, source=SOURCE))
            # Track I4: resolve the parcel Location against the
            # seed person's known addresses before writing — a
            # county-record full address completes a stored
            # partial and reuses an equivalent full instead of
            # duplicating it. Parcel props ride along onto the
            # canonical node; the seed OWNS edge is written by
            # the helper. Co-owner/media edges below attach to
            # the returned canonical Location.
            parcel_addr = parcel.get("address") or {}
            parcel_props = {
                field: getattr(loc, field, "")
                for field in (
                    "parcel_id", "tax_id", "legal_description",
                    "acreage", "property_class", "taxing_district",
                    "year_built", "bed_rooms", "full_baths",
                    "finished_area", "assessed_value",
                    "assessed_year", "beacon_url", "photo_urls",
                    "sketch_url", "photo_files", "sketch_file",
                )
            }
            _outcome, loc = write_address_reconciled(
                self, ind,
                {
                    "street": parcel_addr.get("street", ""),
                    "city": parcel_addr.get("city", ""),
                    "state": parcel_addr.get("state", ""),
                    "zip": parcel_addr.get("zip", ""),
                },
                "OWNS", SOURCE, tracker,
                extra_node_props=parcel_props,
                src_key=seed_key,
            )
            tracker.mark_node(loc_key)

            # Photo + sketch Document nodes for review.
            for doc, edge in parcel_media_documents(parcel):
                doc_key = f"doc:{getattr(doc, 'file_path', '')}"
                if not tracker.node_seen(doc_key):
                    tracker.mark_node(doc_key)
                    self.create_node(doc)
                if tracker.should_create_relationship(loc_key, doc_key, edge):
                    self.create_relationship(loc, doc, edge, properties=prov)

            for person in owners:
                full = person["full"]
                if not full:
                    continue
                if owner_matches_seed(ind, person):
                    owner_ind = ind
                    owner_key = seed_key
                else:
                    owner_ind = Individual(
                        first_name=person["first"],
                        middle_name=person["middle"],
                        last_name=person["last"],
                        full_name=full,
                    )
                    mark_related(owner_ind, ROLE_RELATED_PERSON)
                    attach_record_url(
                        owner_ind, extraction.get("record_url"),
                        source=SOURCE, own_record=False,
                    )
                    owner_key = person_key(full, None)
                    if not tracker.node_seen(owner_key):
                        tracker.mark_node(owner_key)
                        self.create_node(stamp(owner_ind, source=SOURCE))
                # The seed owner's OWNS edge was written by
                # write_address_reconciled above.
                if owner_ind is not ind and tracker.should_create_relationship(
                    owner_key, loc_key, "OWNS"
                ):
                    self.create_relationship(
                        owner_ind, loc, "OWNS", properties=prov
                    )
                # If the owner's mailing address is the parcel, they live there.
                mailing = (parcel.get("owner") or {}).get("mailing_address", "")
                addr = parcel.get("address") or {}
                if mailing and addr.get("street") and addr["street"].lower() in mailing.lower():
                    if tracker.should_create_relationship(
                        owner_key, loc_key, "LIVES_AT"
                    ):
                        self.create_relationship(
                            owner_ind, loc, "LIVES_AT", properties=prov
                        )

        return results
