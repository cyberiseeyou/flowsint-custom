import json
import requests
from typing import Any, Dict, List, Optional, Set, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Email, Individual, Location, Phone

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.common import stamp

TPS_API_URL = "http://host.docker.internal:8000/trigger-tps"

@flowsint_enricher
class IndividualToTpsEnricher(Enricher):
    """[TPS] Takes an individual and searches TruePeopleSearch to enrich phones, emails, and addresses."""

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
        return [
            {
                "name": "location",
                "type": "string",
                "description": "Location (City, State) to refine the TruePeopleSearch. E.g., 'Indianapolis, IN'.",
                "required": False,
            },
        ]

    @classmethod
    def name(cls) -> str:
        return "individual_to_tps"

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
                parts = item.strip().split()
                if len(parts) >= 2:
                    firstname = parts[0]
                    lastname = " ".join(parts[1:])
                    cleaned.append(
                        Individual(
                            first_name=firstname, last_name=lastname, full_name=item
                        )
                    )
            elif isinstance(item, dict) and item.get("first_name") and item.get("last_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, Individual):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[INDIVIDUAL_TO_TPS] The input type did not match."},
            )
        return cleaned

    def __run_tps_on_host(self, individual: Individual, location: Optional[str] = None, age: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Run the TPS script by calling the host machine's API server.

        The subject's age is passed through so the lookup can score and
        select the right same-name candidate (TPS gives +500 for an exact
        age match and excludes non-matching ages when one is supplied).
        """
        city = ""
        state = ""
        if location:
            parts = [p.strip() for p in location.split(",")]
            if len(parts) >= 2:
                city = parts[0]
                state = parts[1]

        payload = {
            "first": individual.first_name or "",
            "last": individual.last_name or "",
            "city": city,
            "state": state,
            "age": age,
        }
        
        # If full_name has missing parts, parse them
        if not payload["first"] or not payload["last"]:
            if individual.full_name:
                parts = individual.full_name.split(maxsplit=1)
                payload["first"] = parts[0]
                if len(parts) > 1:
                    payload["last"] = parts[1]
                    
        Logger.info(
            self.sketch_id,
            {"message": f"[TPS] Triggering TPS API for {payload['first']} {payload['last']}..."}
        )
        
        try:
            # TPS lookups run headful Chrome and can take over 2 minutes.
            response = requests.post(TPS_API_URL, json=payload, timeout=300)
            if response.status_code == 200:
                data = response.json()
                if data.get("error"):
                    Logger.error(self.sketch_id, {"message": f"[TPS] API returned error: {data['error']}"})
                    return None
                return data
            else:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[TPS] API request failed with status {response.status_code}: {response.text}"}
                )
                return None
        except Exception as e:
            Logger.error(
                self.sketch_id,
                {"message": f"[TPS] Exception triggering TPS API: {e}"}
            )
            return None

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Enrich individuals using TruePeopleSearch."""
        enriched_individuals: List[OutputType] = []
        self._extracted_data = []

        for individual in data:
            if not individual.full_name and not (individual.first_name and individual.last_name):
                continue
                
            # First check if the user provided the parameter explicitly
            location_param = self.params.get("location") if self.params else None
            
            # If not, try to pull it from the entity
            if not location_param:
                if individual.place_of_residence:
                    location_param = individual.place_of_residence
                elif individual.current_address and getattr(individual.current_address, "city", None) and getattr(individual.current_address, "state", None):
                    location_param = f"{individual.current_address.city}, {individual.current_address.state}"
                
            outcome = self.__run_tps_on_host(
                individual, location_param, age=getattr(individual, "age", None)
            )
            
            if not outcome or not outcome.get("match_found"):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[TPS] No match found for {individual.full_name}"}
                )
                enriched_individuals.append(individual)
                continue
                
            person_data = outcome.get("person", {})
            if not person_data:
                enriched_individuals.append(individual)
                continue

            # Update the individual object with new information.
            # Birth date: TPS gives month + year only ("January 1956");
            # store as "YYYY-MM" and set age (from TPS, else computed).
            from flowsint_enrichers.common import (
                age_from_yyyy_mm,
                born_to_yyyy_mm,
                names_match,
            )

            born = person_data.get("born")
            yyyy_mm = born_to_yyyy_mm(born) if born else None
            if yyyy_mm:
                individual.birth_date = yyyy_mm
            age_val = person_data.get("age")
            if age_val:
                try:
                    individual.age = int(age_val)
                except (TypeError, ValueError):
                    pass
            elif yyyy_mm:
                computed = age_from_yyyy_mm(yyyy_mm)
                if computed is not None:
                    individual.age = computed

            # Name-variant update: if TPS found a different (formal) name
            # than the seed (e.g. seed "Jim Behnke", found "James Behnke"),
            # update the seed node to the formal name and keep the seed
            # name as an alias instead of creating a duplicate node.
            found_name = (
                person_data.get("canonical_name")
                or person_data.get("name")
                or ""
            )
            seed_name = (individual.full_name or "").strip()
            if found_name and seed_name and not names_match(found_name, seed_name):
                if individual.aliases is None:
                    individual.aliases = []
                if seed_name not in individual.aliases:
                    individual.aliases.append(seed_name)
                individual.full_name = found_name
                # Also refresh the name parts from the formal name.
                parts = found_name.split()
                if len(parts) >= 2:
                    individual.first_name = parts[0]
                    individual.last_name = parts[-1]
                    individual.middle_name = " ".join(parts[1:-1])
            if person_data.get("aliases"):
                if individual.aliases is None:
                    individual.aliases = []
                individual.aliases.extend([a for a in person_data["aliases"] if a not in individual.aliases])

            # Store the TPS person data for graph postprocessing
            self._extracted_data.append({
                "individual": individual,
                "tps_data": person_data
            })
            
            enriched_individuals.append(individual)

        return enriched_individuals

    def _convert_tps_address_to_location(self, addr: dict) -> Location:
        return Location(
            address=addr.get("street", ""),
            city=addr.get("city", ""),
            state=addr.get("state", ""),
            zip=addr.get("zip", ""),
            country="US"
        )

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create Neo4j nodes and relationships from the TPS extracted data."""
        if not self._graph_service:
            return results

        processed_emails: Set[str] = set()
        processed_phones: Set[str] = set()
        processed_addresses: Set[str] = set()
        processed_relatives: Set[str] = set()

        for extraction in self._extracted_data:
            individual = extraction["individual"]
            tps_data = extraction["tps_data"]
            
            self.create_node(stamp(individual))

            # Process Phones
            for phone_info in tps_data.get("phones", []):
                num = phone_info.get("number")
                if num and num not in processed_phones:
                    processed_phones.add(num)
                    phone_obj = Phone(number=num)
                    self.create_node(stamp(phone_obj))
                    self.create_relationship(individual, phone_obj, "HAS_PHONE")
                    
                    if not individual.phone_numbers:
                        individual.phone_numbers = []
                    individual.phone_numbers.append(phone_obj)

            # Process Emails
            for em in tps_data.get("emails", []):
                if em and em not in processed_emails:
                    processed_emails.add(em)
                    email_obj = Email(email=em)
                    self.create_node(stamp(email_obj))
                    self.create_relationship(individual, email_obj, "HAS_EMAIL")
                    
                    if not individual.email_addresses:
                        individual.email_addresses = []
                    individual.email_addresses.append(email_obj)

            # Process Current Address
            curr_addr = tps_data.get("current_address")
            if curr_addr:
                loc = self._convert_tps_address_to_location(curr_addr)
                addr_id = f"{loc.address}_{loc.city}_{loc.zip}"
                if addr_id not in processed_addresses:
                    processed_addresses.add(addr_id)
                    self.create_node(stamp(loc))
                    self.create_relationship(individual, loc, "LIVES_AT")
                    individual.current_address = loc

            # Process Previous Addresses
            for prev_addr in tps_data.get("previous_addresses", []):
                loc = self._convert_tps_address_to_location(prev_addr)
                addr_id = f"{loc.address}_{loc.city}_{loc.zip}"
                if addr_id not in processed_addresses:
                    processed_addresses.add(addr_id)
                    self.create_node(stamp(loc))
                    self.create_relationship(individual, loc, "LIVED_AT")
                    
                    if not individual.previous_addresses:
                        individual.previous_addresses = []
                    individual.previous_addresses.append(loc)

            # Relatives & Associates
            for category, rel_type in [("possible_relatives", "RELATED_TO"), ("possible_associates", "ASSOCIATED_WITH")]:
                for person_dict in tps_data.get(category, []):
                    rel_name = person_dict.get("name")
                    rel_age = person_dict.get("age")
                    if rel_name and rel_name not in processed_relatives:
                        processed_relatives.add(rel_name)
                        rel_individual = Individual.from_string(rel_name)
                        if rel_age:
                            rel_individual.age = rel_age
                        self.create_node(stamp(rel_individual))
                        self.create_relationship(individual, rel_individual, rel_type)

            self.log_graph_message(
                f"Processed TPS data for individual {individual.full_name}"
            )

        return results
