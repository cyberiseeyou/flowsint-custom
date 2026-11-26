"""Flowsint enricher: person search on FamilyTreeNow.

Input: an Individual node. Output: the enriched Individual plus the full
FTN fan-out — current + past addresses (Location), phone numbers (Phone),
and relatives/associates (Individual).

Calls the Kali-local OSINT host API
(http://host.docker.internal:8000/trigger-ftn), which wraps ftn.py
(Scrapling StealthyFetcher, headful real Chrome, persistent profile —
the same browser structure as the TPS scraper).
"""

import requests
from typing import Any, Dict, List, Optional, Set, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Individual, Location, Phone

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.common import stamp

API_URL = "http://host.docker.internal:8000/trigger-ftn"


@flowsint_enricher
class IndividualToFtnEnricher(Enricher):
    """[FamilyTreeNow] Takes a person and finds their FTN profile data."""

    InputType = Individual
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
        return "individual_to_ftn"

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
            if isinstance(item, str):
                cleaned.append(Individual.from_string(item.strip()))
            elif isinstance(item, dict) and item.get("full_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, Individual):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[FTN] The input type did not match."},
            )
        return cleaned

    def _name_parts(self, ind: Individual) -> Dict[str, str]:
        """Split the Individual's name into first/middle/last."""
        first = (ind.first_name or "").strip()
        middle = (ind.middle_name or "").strip()
        last = (ind.last_name or "").strip()
        if not first and not last and ind.full_name:
            parts = ind.full_name.strip().split()
            if parts:
                first = parts[0]
                last = parts[-1] if len(parts) > 1 else ""
                if len(parts) > 2:
                    middle = " ".join(parts[1:-1])
        return {"first": first, "middle": middle, "last": last}

    def _citystatezip(self, ind: Individual) -> str:
        """Best-effort city/state for the search (from place_of_residence)."""
        place = (ind.place_of_residence or "").strip()
        return place

    def __run_on_host(self, ind: Individual) -> Optional[Dict[str, Any]]:
        """Call the host API FamilyTreeNow endpoint."""
        parts = self._name_parts(ind)
        if not parts["first"] or not parts["last"]:
            return None
        body: Dict[str, Any] = {
            "first": parts["first"],
            "middle": parts["middle"],
            "last": parts["last"],
            "citystatezip": self._citystatezip(ind),
        }
        if ind.age is not None:
            body["age"] = ind.age
        Logger.info(
            self.sketch_id,
            {"message": f"[FTN] Searching {parts['first']} {parts['last']}..."},
        )
        try:
            response = requests.post(API_URL, json=body, timeout=300)
            if response.status_code == 200:
                data = response.json()
                if data.get("status") == "error":
                    Logger.error(
                        self.sketch_id,
                        {"message": f"[FTN] API returned error: {data.get('error')}"},
                    )
                    return None
                return data
            Logger.error(
                self.sketch_id,
                {"message": f"[FTN] API request failed with status {response.status_code}"},
            )
            return None
        except Exception as exc:  # noqa: BLE001 - log and continue
            Logger.error(
                self.sketch_id, {"message": f"[FTN] Exception triggering API: {exc}"}
            )
            return None

    def _person_to_individual(self, person: Dict[str, Any]) -> Individual:
        """Build an Individual from an FTN person dict."""
        from flowsint_enrichers.common import age_from_yyyy_mm

        name = person.get("name") or ""
        ind = Individual.from_string(name) if name else Individual(full_name=name)
        if person.get("age"):
            try:
                ind.age = int(person["age"])
            except (TypeError, ValueError):
                pass
        # Birth date: FTN gives birth month + year; store as "YYYY-MM".
        born_month = person.get("birth_month")
        born_year = person.get("birth_year")
        if born_year:
            months = {
                "january": "01", "february": "02", "march": "03", "april": "04",
                "may": "05", "june": "06", "july": "07", "august": "08",
                "september": "09", "october": "10", "november": "11", "december": "12",
                "jan": "01", "feb": "02", "mar": "03", "apr": "04",
                "jun": "06", "jul": "07", "aug": "08", "sep": "09",
                "oct": "10", "nov": "11", "dec": "12",
            }
            mm = months.get(str(born_month).lower(), "") if born_month else ""
            ind.birth_date = f"{born_year}-{mm}" if mm else str(born_year)
            if not ind.age and mm:
                computed = age_from_yyyy_mm(ind.birth_date)
                if computed is not None:
                    ind.age = computed
        return ind

    def _addr_to_location(self, addr: Dict[str, Any]) -> Location:
        return Location(
            address=addr.get("street", ""),
            city=addr.get("city", ""),
            state=addr.get("state", ""),
            zip=addr.get("zip", ""),
            country="US",
        )

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Search individuals on FamilyTreeNow."""
        enriched: List[OutputType] = []
        self._extracted_data = []

        for ind in data:
            outcome = self.__run_on_host(ind)
            if not outcome or outcome.get("status") != "success":
                Logger.info(
                    self.sketch_id,
                    {"message": f"[FTN] No match for {ind.full_name or ind.first_name}"},
                )
                continue
            person = outcome.get("person", {})
            if not person:
                continue
            enriched_ind = self._person_to_individual(person)
            # Name-variant update: if FTN found a different (formal) name
            # than the seed (e.g. seed "Jim Behnke", found "James Behnke"),
            # update the seed node to the formal name and keep the seed
            # name as an alias instead of creating a duplicate node.
            from flowsint_enrichers.common import names_match

            found_name = (person.get("name") or "").strip()
            seed_name = (ind.full_name or "").strip()
            if found_name and seed_name and not names_match(found_name, seed_name):
                if ind.aliases is None:
                    ind.aliases = []
                if seed_name not in ind.aliases:
                    ind.aliases.append(seed_name)
                ind.full_name = found_name
                parts = found_name.split()
                if len(parts) >= 2:
                    ind.first_name = parts[0]
                    ind.last_name = parts[-1]
                    ind.middle_name = " ".join(parts[1:-1])
            self._extracted_data.append(
                {"individual": ind, "enriched": enriched_ind, "person": person}
            )
            enriched.append(stamp(enriched_ind))

        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the FTN fan-out: addresses, phones, relatives, associates."""
        if not self._graph_service:
            return results

        seen_addresses: Set[str] = set()
        seen_phones: Set[str] = set()
        seen_people: Set[str] = set()

        for extraction in self._extracted_data:
            ind = extraction["individual"]
            enriched = extraction["enriched"]
            person = extraction["person"]

            self.create_node(stamp(ind))
            self.create_node(stamp(enriched))
            self.create_relationship(enriched, ind, "SAME_AS")

            curr = person.get("current_address") or {}
            if curr.get("street"):
                loc = self._addr_to_location(curr)
                key = f"{loc.address}_{loc.city}_{loc.zip}"
                if key not in seen_addresses:
                    seen_addresses.add(key)
                    self.create_node(stamp(loc))
                    self.create_relationship(enriched, loc, "LIVES_AT")

            for addr in person.get("past_addresses", []):
                if not addr.get("street"):
                    continue
                loc = self._addr_to_location(addr)
                key = f"{loc.address}_{loc.city}_{loc.zip}"
                if key not in seen_addresses:
                    seen_addresses.add(key)
                    self.create_node(stamp(loc))
                    self.create_relationship(enriched, loc, "LIVED_AT")

            for phone_info in person.get("phones", []):
                num = phone_info.get("number")
                if num and num not in seen_phones:
                    seen_phones.add(num)
                    phone_obj = Phone(number=num)
                    self.create_node(stamp(phone_obj))
                    self.create_relationship(enriched, phone_obj, "HAS_PHONE")

            for rel in person.get("relatives", []):
                name = rel.get("name")
                if name and name not in seen_people:
                    seen_people.add(name)
                    rel_ind = self._person_to_individual(rel)
                    self.create_node(stamp(rel_ind))
                    self.create_relationship(enriched, rel_ind, "RELATED_TO")

            for assoc in person.get("associates", []):
                name = assoc.get("name")
                if name and name not in seen_people:
                    seen_people.add(name)
                    assoc_ind = self._person_to_individual(assoc)
                    self.create_node(stamp(assoc_ind))
                    self.create_relationship(enriched, assoc_ind, "ASSOCIATED_WITH")

        return results
