"""Flowsint enricher: reverse TPS address lookup.

Input: a Phone node. Output: the Individual the number belongs to, plus
the full TPS fan-out (phones, emails, addresses, relatives/associates).

Calls the Kali-local OSINT host API
(http://host.docker.internal:8000/trigger-tps-address), which wraps tps.py.
"""

import requests
from typing import Any, Dict, List, Optional, Set, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Email, Individual, Location, Phone

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.common import stamp

TPS_API_URL = "http://host.docker.internal:8000/trigger-tps-address"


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
                cleaned.append(Location(address=item.strip()))
            elif isinstance(item, dict) and item.get("address"):
                cleaned.append(Location(**item))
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
            p for p in ((location.city or "").strip(), (getattr(location, "state", None) or "").strip()) if p
        ) or None
        Logger.info(
            self.sketch_id,
            {"message": f"[TPS] Reverse address lookup for {address}..."},
        )
        try:
            response = requests.post(
                TPS_API_URL,
                json={"address": address, "citystatezip": citystatezip},
                timeout=300,
            )
            if response.status_code == 200:
                data = response.json()
                if data.get("error"):
                    Logger.error(
                        self.sketch_id,
                        {"message": f"[TPS] API returned error: {data['error']}"},
                    )
                    return None
                return data
            Logger.error(
                self.sketch_id,
                {"message": f"[TPS] API request failed with status {response.status_code}"},
            )
            return None
        except Exception as exc:  # noqa: BLE001 - log and continue
            Logger.error(
                self.sketch_id, {"message": f"[TPS] Exception triggering API: {exc}"}
            )
            return None

    def _person_to_individual(self, person: Dict[str, Any]) -> Individual:
        """Build an Individual from a TPS person dict."""
        from flowsint_enrichers.common import age_from_yyyy_mm, born_to_yyyy_mm

        name = (
            person.get("canonical_name")
            or person.get("name")
            or person.get("full_name")
            or ""
        )
        ind = Individual.from_string(name) if name else Individual(full_name=name)
        # Birth date: TPS gives month + year only ("January 1956");
        # store as "YYYY-MM" and set age (from TPS, else computed).
        born = person.get("born")
        yyyy_mm = born_to_yyyy_mm(born) if born else None
        if yyyy_mm:
            ind.birth_date = yyyy_mm
        if person.get("age"):
            try:
                ind.age = int(person["age"])
            except (TypeError, ValueError):
                pass
        elif yyyy_mm:
            computed = age_from_yyyy_mm(yyyy_mm)
            if computed is not None:
                ind.age = computed
        aliases = person.get("aliases") or []
        if aliases:
            ind.aliases = list(aliases)
        return ind

    def _convert_tps_address_to_location(self, addr: dict) -> Location:
        return Location(
            address=addr.get("street", ""),
            city=addr.get("city", ""),
            state=addr.get("state", ""),
            zip=addr.get("zip", ""),
            country="US",
        )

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
                detail_url = resident.get("detail_url")
                self._extracted_data.append(
                    {
                        "location": location,
                        "individual": individual,
                        "detail_url": detail_url,
                    }
                )
                enriched.append(stamp(individual))

        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create one Individual per resident and link each to the address."""
        if not self._graph_service:
            return results

        seen: Set[str] = set()
        for extraction in self._extracted_data:
            location = extraction["location"]
            individual = extraction["individual"]
            key = (individual.full_name or "") + "|" + str(individual.age or "")
            if key in seen:
                continue
            seen.add(key)
            self.create_node(stamp(individual))
            self.create_node(stamp(location))
            self.create_relationship(individual, location, "LIVES_AT")

        return results
