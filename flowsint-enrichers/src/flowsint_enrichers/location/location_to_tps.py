"""Flowsint enricher: reverse TPS address lookup.

Input: a Location node. Output: one Individual per resident TPS
reports at the address, each linked LIVES_AT to the location.

Calls the host API bridge (/trigger-tps-address), which wraps tps.py.

Investigation-role rules: residents discovered at an address are
related people (enrichment blocked), not investigation subjects.
"""

from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Individual, Location

from flowsint_enrichers.osint_common import (
    ROLE_RELATED_PERSON,
    RelationshipTracker,
    attach_record_url,
    host_api_post,
    mark_related,
    person_key,
    provenance,
    stamp,
)
from flowsint_enrichers.registry import flowsint_enricher

SOURCE = "truepeoplesearch"


@flowsint_enricher
class LocationToTpsEnricher(Enricher):
    """[TPS] Takes an address and finds its residents on TruePeopleSearch."""

    InputType = Location
    OutputType = Individual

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
        return "location_to_tps"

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
                    address=item.strip(), city="", state="", zip="", country="US"
                ))
            elif isinstance(item, dict) and item.get("address"):
                cleaned.append(Location(
                    **{"city": "", "state": "", "zip": "", "country": "US", **item}
                ))
            elif isinstance(item, Location):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[LOCATION_TO_TPS] The input type did not match."},
            )
        return cleaned

    def __run_tps_on_host(self, location: Location) -> Optional[Dict[str, Any]]:
        """Call the host API reverse address endpoint."""
        address = (location.address or "").strip()
        if not address:
            return None
        citystatezip = ", ".join(
            p
            for p in (
                (location.city or "").strip(),
                (getattr(location, "state", None) or "").strip(),
            )
            if p
        ) or None
        Logger.info(
            self.sketch_id,
            {"message": f"[TPS] Reverse address lookup for {address}..."},
        )
        status, data = host_api_post(
            "/trigger-tps-address",
            {"address": address, "citystatezip": citystatezip},
            timeout=300,
        )
        if status == 200:
            if data.get("error"):
                Logger.error(
                    self.sketch_id,
                    {"message": f"[TPS] API returned error: {data['error']}"},
                )
                return None
            return data
        Logger.error(
            self.sketch_id,
            {"message": f"[TPS] API request failed with status {status}: {data.get('error', '')}"},
        )
        return None

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Enrich addresses via reverse TPS lookup (one Individual per resident)."""
        enriched: List[OutputType] = []
        self._extracted_data = []

        for location in data:
            if not (location.address or "").strip():
                continue
            outcome = self.__run_tps_on_host(location)
            if not outcome or not outcome.get("residents"):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[TPS] No residents found for {location.address}"},
                )
                continue
            for resident in outcome.get("residents", []):
                name = resident.get("name") or ""
                if not name:
                    continue
                individual = Individual.from_string(name)
                if resident.get("age"):
                    try:
                        individual.age = int(resident["age"])
                    except (TypeError, ValueError):
                        pass
                # Address residents are related people, not subjects.
                mark_related(individual, ROLE_RELATED_PERSON)
                if resident.get("detail_url"):
                    # The resident's own TPS profile: a later TPS
                    # run on them direct-fetches it (and the
                    # person gate still decides).
                    attach_record_url(
                        individual, resident["detail_url"],
                        enricher="individual_to_tps", source=SOURCE,
                    )
                self._extracted_data.append(
                    {
                        "location": location,
                        "individual": individual,
                        "detail_url": resident.get("detail_url"),
                    }
                )
                enriched.append(stamp(individual, source=SOURCE))

        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create one Individual per resident and link each to the address.

        Node dedupe is separate from relationship dedupe: a resident
        reported at two addresses keeps both LIVES_AT edges.
        """
        if not self._graph_service:
            return results

        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            location = extraction["location"]
            individual = extraction["individual"]
            pkey = person_key(
                individual.full_name or "", getattr(individual, "age", None)
            )
            loc_key = (
                f"address:{location.address}_{location.city}_{location.zip}"
            ).lower()
            if not tracker.node_seen(pkey):
                tracker.mark_node(pkey)
                self.create_node(stamp(individual, source=SOURCE))
            if not tracker.node_seen(loc_key):
                tracker.mark_node(loc_key)
                self.create_node(stamp(location, source=SOURCE))
            if tracker.should_create_relationship(pkey, loc_key, "LIVES_AT"):
                self.create_relationship(
                    individual,
                    location,
                    "LIVES_AT",
                    properties=provenance(SOURCE),
                )

        return results
