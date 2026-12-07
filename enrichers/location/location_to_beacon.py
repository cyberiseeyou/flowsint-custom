"""Flowsint enricher: Beacon Schneider parcel search by address.

Input: a Location node. Output: the parcel record for that address as an
enriched Location node (parcel_id, legal description, acreage, class,
dwelling details and assessed value as extra properties) plus the owner
Individual nodes.

Calls the host API bridge (/trigger-beacon-address), which wraps
beacon.py.

Investigation-role rules: owners discovered from a parcel record are
related people (enrichment blocked), not investigation subjects.
"""

import json
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Individual, Location

from flowsint_enrichers.individual.individual_to_beacon import (
    parcel_media_documents,
    parcel_to_location,
    parse_beacon_owner,
)
from flowsint_enrichers import partial_identifiers as _pi
from flowsint_enrichers.osint_common import (
    ROLE_RELATED_PERSON,
    RelationshipTracker,
    attach_record_url,
    direct_url_for,
    extract_street_address,
    host_api_post,
    mark_related,
    now_iso,
    person_key,
    provenance,
    set_node_prop,
    mark_url_suspect,
    note_direct_fetch,
    person_key,
    provenance,
    record_url_from_result,
    stamp,
)
from flowsint_enrichers.registry import flowsint_enricher

SOURCE = "beacon_schneider"


@flowsint_enricher
class LocationToBeaconEnricher(Enricher):
    """[Beacon] Takes an address and finds the parcel record for it."""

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
        return []

    @classmethod
    def name(cls) -> str:
        return "location_to_beacon"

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
                cleaned.append(Location.from_string(item.strip()))
            elif isinstance(item, dict) and item.get("address"):
                cleaned.append(Location(
                    **{"city": "", "state": "", "zip": "", "country": "US", **item}
                ))
            elif isinstance(item, Location):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[Beacon] The input type did not match."},
            )
        return cleaned

    def _find_location_element_id(self, loc: Location) -> Optional[str]:
        """Element id of the input Location in the graph, if found.

        Matches on address/city/zip props (node labels are a
        serialization detail). Used for in-place completion of
        a partial input Location by the parcel's full address.
        """
        graph_service = getattr(self, "_graph_service", None)
        if graph_service is None or not hasattr(graph_service, "update_node"):
            return None
        try:
            from flowsint_enrichers.report_builder import normalize_graph

            nodes, _edges = normalize_graph(graph_service.get_sketch_graph())
            want = (
                str(getattr(loc, "address", "") or "").strip().lower(),
                str(getattr(loc, "city", "") or "").strip().lower(),
                str(getattr(loc, "zip", "") or "").strip(),
            )
            for node in nodes:
                if "location" not in node["type"]:
                    continue
                props = node["props"]
                have = (
                    str(props.get("address") or props.get("street") or "").strip().lower(),
                    str(props.get("city") or "").strip().lower(),
                    str(props.get("zip") or "").strip(),
                )
                if have == want:
                    return node["id"] or None
        except Exception as exc:  # noqa: BLE001
            Logger.info(
                self.sketch_id,
                {"message": f"[Beacon] Location element lookup failed: {exc}"},
            )
        return None

    def _address_string(self, loc: Location) -> str:
        """Street address ONLY for the Beacon search.

        Beacon address search must send just the street (e.g. "1911
        Spang Ave"), never the city/state/zip. The city/state are
        verified from the parcel report afterwards.
        """
        return extract_street_address(loc.address or "")

    def __run_on_host(
        self, address: str, direct_url: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        Logger.info(
            self.sketch_id,
            {"message": f"[Beacon] Searching parcel for {address}..."},
        )
        payload: Dict[str, Any] = {"address": address}
        if direct_url:
            payload["direct_url"] = direct_url
        status, data = host_api_post(
            "/trigger-beacon-address", payload, timeout=300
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
        """Search parcels by address."""
        enriched: List[OutputType] = []
        self._extracted_data = []

        for loc in data:
            address = self._address_string(loc)
            if not address:
                continue
            stored_url = direct_url_for(
                loc, enricher="location_to_beacon", source=SOURCE
            ) or getattr(loc, "beacon_url", None)
            outcome = self.__run_on_host(address, direct_url=stored_url)
            if outcome and outcome.get("direct_fetch") and outcome.get("status") != "success":
                # The stored parcel report no longer corroborates
                # this address: flag the URL suspect.
                reason = (
                    f"Beacon direct fetch of {stored_url} failed "
                    f"verification for {address}; stored URL "
                    "flagged suspect"
                )
                mark_url_suspect(loc, stored_url, reason)
                try:
                    self.create_node(stamp(loc, source=SOURCE))
                except Exception:
                    pass
                self._job_outcome = {
                    "status": "incomplete",
                    "reason": reason,
                    "sources_checked": ["Beacon"],
                    "sources_unchecked": [],
                    "suggested_prerequisites": [],
                    "direct_fetch": True,
                    "direct_url": stored_url,
                    "source_url_suspect": True,
                }
                continue
            if not outcome or outcome.get("status") != "success":
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Beacon] No parcel found for {address}"},
                )
                continue
            parcel = outcome.get("parcel", {})
            if not parcel:
                continue
            enriched_loc = parcel_to_location(parcel)
            if not enriched_loc:
                continue
            record_url = record_url_from_result(outcome) or parcel.get("report_url")
            attach_record_url(
                enriched_loc, record_url,
                enricher="location_to_beacon", source=SOURCE,
            )
            attach_record_url(
                loc, record_url,
                enricher="location_to_beacon", source=SOURCE,
            )
            # City/state verification: compare the parcel's city/state
            # (from the report) with the seed Location's city/state.
            # On a match, confirm; on a mismatch, keep the parcel's
            # values and flag it for review (never silently overwrite).
            # NOTE: the Flowsint Location type has no `state` field, so
            # use getattr — a seed Location usually carries only city.
            parcel_addr = parcel.get("address") or {}
            parcel_city = (parcel_addr.get("city") or "").strip()
            parcel_state = (parcel_addr.get("state") or "").strip()
            seed_city = (loc.city or "").strip()
            seed_state = (getattr(loc, "state", None) or "").strip()
            if seed_city and parcel_city:
                verified = parcel_city.lower() == seed_city.lower()
                if seed_state and parcel_state:
                    verified = verified and parcel_state.upper() == seed_state.upper()
                enriched_loc.city_state_verified = verified
                if not verified:
                    enriched_loc.city_state_mismatch = {
                        "expected_city": seed_city,
                        "expected_state": seed_state,
                        "parcel_city": parcel_city,
                        "parcel_state": parcel_state,
                    }
                    Logger.info(
                        self.sketch_id,
                        {"message": f"[Beacon] City/state mismatch for {address}: "
                                    f"expected {seed_city}, {seed_state} but parcel "
                                    f"is {parcel_city}, {parcel_state}"},
                    )
            else:
                enriched_loc.city_state_verified = True
            # Also carry the scraper's own verification flag if present.
            if parcel.get("city_state_verified") is False:
                enriched_loc.city_state_verified = False
                enriched_loc.city_state_mismatch = parcel.get("city_state_mismatch", {})
            self._extracted_data.append(
                {"location": loc, "enriched": enriched_loc, "parcel": parcel,
                 "record_url": record_url}
            )
            enriched.append(stamp(enriched_loc, source=SOURCE))

        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the parcel node, owner nodes, and OWNS relationships.

        Nodes dedupe by key; relationships dedupe by (source, target,
        type) — an owner of two parcels keeps both OWNS edges. Owners
        are related people (enrichment blocked).
        """
        if not self._graph_service:
            return results

        tracker = RelationshipTracker()
        prov = provenance(SOURCE)
        for extraction in self._extracted_data:
            loc = extraction["location"]
            enriched = extraction["enriched"]
            parcel = extraction["parcel"]

            loc_key = f"address:{loc.address}_{loc.city}_{loc.zip}".lower()
            parcel_key = f"parcel:{parcel.get('parcel_id') or enriched.address}"

            # Track I4: the parcel Location and the input
            # Location are one address when they are equivalent
            # fulls, or when the input is a partial the parcel
            # full completes. Fold/complete instead of writing
            # a second node + SAME_AS; the core reconciliation
            # pass remains the backstop when the input node
            # cannot be resolved in the graph.
            canonical = enriched
            same_node = False
            try:
                parcel_addr = parcel.get("address") or {}
                in_components = _pi.address_components_from_props({
                    "address": getattr(loc, "address", "") or "",
                    "city": getattr(loc, "city", "") or "",
                    "state": getattr(loc, "state", "") or "",
                    "zip": getattr(loc, "zip", "") or "",
                    "address_partial": getattr(loc, "address_partial", False),
                })
                parcel_components = _pi.parse_address_components({
                    "street": parcel_addr.get("street", ""),
                    "city": parcel_addr.get("city", ""),
                    "state": parcel_addr.get("state", ""),
                    "zip": parcel_addr.get("zip", ""),
                })
                parcel_fields = (
                    "parcel_id", "tax_id", "legal_description",
                    "acreage", "property_class", "taxing_district",
                    "year_built", "bed_rooms", "full_baths",
                    "finished_area", "assessed_value",
                    "assessed_year", "beacon_url", "photo_urls",
                    "sketch_url", "photo_files", "sketch_file",
                    "city_state_verified", "city_state_mismatch",
                )
                if in_components and parcel_components and parcel_components.get("complete"):
                    if in_components.get("complete") and _pi.addresses_equivalent(
                        in_components, parcel_components
                    ):
                        for field in parcel_fields:
                            set_node_prop(loc, field, getattr(enriched, field, ""))
                        canonical = loc
                        same_node = True
                    elif not in_components.get("complete") and (
                        _pi.address_partial_check(in_components, parcel_components)["verdict"]
                        == "consistent"
                    ):
                        element_id = self._find_location_element_id(loc)
                        if element_id:
                            record = _pi.complete_address_partial(
                                in_components, parcel_components, SOURCE
                            )
                            full_props = {
                                "address": parcel_addr.get("street", ""),
                                "city": parcel_addr.get("city", ""),
                                "state": parcel_addr.get("state", ""),
                                "zip": parcel_addr.get("zip", ""),
                                "country": "US",
                                "address_partial": False,
                                "partial_address": "",
                                "source": SOURCE,
                                "collected_at": now_iso(),
                            }
                            if record:
                                record["completed_at"] = now_iso()
                                full_props["completed_partials"] = json.dumps(
                                    [record], default=str
                                )
                            updates: Dict[str, Any] = {"nodeProperties": full_props}
                            label = getattr(enriched, "nodeLabel", None)
                            if label:
                                updates["nodeLabel"] = str(label)
                            self._graph_service.update_node(
                                element_id=element_id, updates=updates
                            )
                            canonical = enriched
                            same_node = True
            except Exception as exc:  # noqa: BLE001 - fall back to SAME_AS pair
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Beacon] I4 canonical resolution fell back: {exc}"},
                )
                canonical = enriched
                same_node = False

            if not tracker.node_seen(loc_key):
                tracker.mark_node(loc_key)
                self.create_node(stamp(loc, source=SOURCE))
            if not tracker.node_seen(parcel_key):
                tracker.mark_node(parcel_key)
                self.create_node(stamp(canonical, source=SOURCE))
            if not same_node and tracker.should_create_relationship(parcel_key, loc_key, "SAME_AS"):
                self.create_relationship(
                    enriched, loc, "SAME_AS", properties=prov
                )

            # Photo + sketch Document nodes for review.
            for doc, edge in parcel_media_documents(parcel):
                doc_key = f"doc:{getattr(doc, 'file_path', '')}"
                if not tracker.node_seen(doc_key):
                    tracker.mark_node(doc_key)
                    self.create_node(doc)
                if tracker.should_create_relationship(parcel_key, doc_key, edge):
                    self.create_relationship(canonical, doc, edge, properties=prov)

            owner_name = (parcel.get("owner") or {}).get("name", "")
            for person in parse_beacon_owner(owner_name):
                full = person["full"]
                if not full:
                    continue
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
                if tracker.should_create_relationship(owner_key, parcel_key, "OWNS"):
                    self.create_relationship(
                        owner_ind, canonical, "OWNS", properties=prov
                    )
                mailing = (parcel.get("owner") or {}).get("mailing_address", "")
                addr = parcel.get("address") or {}
                if mailing and addr.get("street") and addr["street"].lower() in mailing.lower():
                    if tracker.should_create_relationship(
                        owner_key, parcel_key, "LIVES_AT"
                    ):
                        self.create_relationship(
                            owner_ind, canonical, "LIVES_AT", properties=prov
                        )

        return results
