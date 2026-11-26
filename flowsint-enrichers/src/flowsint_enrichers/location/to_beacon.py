"""Flowsint enricher: Beacon Schneider parcel search by address.

Input: a Location node. Output: the parcel record for that address as an
enriched Location node (parcel_id, legal description, acreage, class,
dwelling details and assessed value as extra properties) plus the owner
Individual nodes.

Calls the Kali-local OSINT host API
(http://host.docker.internal:8000/trigger-beacon-address), which wraps
beacon.py (curl + session cookies from a real browser session).
"""

import requests
from typing import Any, Dict, List, Optional, Set, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Individual, Location

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.common import extract_street_address, stamp
from flowsint_enrichers.individual.to_beacon import (
    parcel_media_documents,
    parse_beacon_owner,
    parcel_to_location,
)

API_URL = "http://host.docker.internal:8000/trigger-beacon-address"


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
                cleaned.append(Location(**item))
            elif isinstance(item, Location):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[Beacon] The input type did not match."},
            )
        return cleaned

    def _address_string(self, loc: Location) -> str:
        """Street address ONLY for the Beacon search.

        Beacon address search must send just the street (e.g. "1911
        Spang Ave"), never the city/state/zip. The city/state are
        verified from the parcel report afterwards.
        """
        return extract_street_address(loc.address or "")

    def __run_on_host(self, address: str) -> Optional[Dict[str, Any]]:
        Logger.info(
            self.sketch_id,
            {"message": f"[Beacon] Searching parcel for {address}..."},
        )
        try:
            response = requests.post(
                API_URL, json={"address": address}, timeout=300
            )
            if response.status_code == 200:
                data = response.json()
                if data.get("status") == "error":
                    Logger.error(
                        self.sketch_id,
                        {"message": f"[Beacon] API returned error: {data.get('error')}"},
                    )
                    return None
                return data
            Logger.error(
                self.sketch_id,
                {"message": f"[Beacon] API request failed with status {response.status_code}"},
            )
            return None
        except Exception as exc:  # noqa: BLE001 - log and continue
            Logger.error(
                self.sketch_id, {"message": f"[Beacon] Exception triggering API: {exc}"}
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
            outcome = self.__run_on_host(address)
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
                {"location": loc, "enriched": enriched_loc, "parcel": parcel}
            )
            enriched.append(stamp(enriched_loc))

        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the parcel node, owner nodes, and OWNS relationships."""
        if not self._graph_service:
            return results

        seen_people: Set[str] = set()

        for extraction in self._extracted_data:
            loc = extraction["location"]
            enriched = extraction["enriched"]
            parcel = extraction["parcel"]

            self.create_node(stamp(loc))
            self.create_node(stamp(enriched))
            self.create_relationship(enriched, loc, "SAME_AS")

            # Photo + sketch Document nodes for review.
            for doc, edge in parcel_media_documents(parcel):
                self.create_node(doc)
                self.create_relationship(enriched, doc, edge)

            owner_name = (parcel.get("owner") or {}).get("name", "")
            for person in parse_beacon_owner(owner_name):
                full = person["full"]
                if not full or full in seen_people:
                    continue
                seen_people.add(full)
                owner_ind = Individual(
                    first_name=person["first"],
                    middle_name=person["middle"],
                    last_name=person["last"],
                    full_name=full,
                )
                self.create_node(stamp(owner_ind))
                self.create_relationship(owner_ind, enriched, "OWNS")
                mailing = (parcel.get("owner") or {}).get("mailing_address", "")
                addr = parcel.get("address") or {}
                if mailing and addr.get("street") and addr["street"].lower() in mailing.lower():
                    self.create_relationship(owner_ind, enriched, "LIVES_AT")

        return results
