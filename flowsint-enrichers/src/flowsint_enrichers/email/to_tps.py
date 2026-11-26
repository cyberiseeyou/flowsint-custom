"""Flowsint enricher: reverse TPS email lookup.

Input: a Phone node. Output: the Individual the number belongs to, plus
the full TPS fan-out (phones, emails, addresses, relatives/associates).

Calls the Kali-local OSINT host API
(http://host.docker.internal:8000/trigger-tps-email), which wraps tps.py.
"""

import requests
from typing import Any, Dict, List, Optional, Set, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Email, Individual, Location, Phone

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.common import stamp

TPS_API_URL = "http://host.docker.internal:8000/trigger-tps-email"


@flowsint_enricher
class EmailToTpsEnricher(Enricher):
    """[TPS] Takes an email address and finds its owner on TruePeopleSearch."""

    InputType = Email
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
        return "email_to_tps"

    @classmethod
    def category(cls) -> str:
        return "Email"

    @classmethod
    def key(cls) -> str:
        return "email"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, str):
                cleaned.append(Email(email=item.strip()))
            elif isinstance(item, dict) and item.get("email"):
                cleaned.append(Email(**item))
            elif isinstance(item, Email):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[EMAIL_TO_TPS] The input type did not match."},
            )
        return cleaned

    def __run_tps_on_host(self, email: Email) -> Optional[Dict[str, Any]]:
        """Call the host API reverse phone endpoint."""
        address = (email.email or "").strip()
        if not address:
            return None
        Logger.info(
            self.sketch_id,
            {"message": f"[TPS] Reverse email lookup for {address}..."},
        )
        try:
            response = requests.post(
                TPS_API_URL, json={"email": address}, timeout=300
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
        """Enrich phone numbers via reverse TPS lookup."""
        enriched: List[OutputType] = []
        self._extracted_data = []

        for email in data:
            if not (email.email or "").strip():
                continue
            outcome = self.__run_tps_on_host(email)
            if not outcome or not outcome.get("match_found"):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[TPS] No match found for email {email.email}"},
                )
                continue
            person_data = outcome.get("person", {})
            if not person_data:
                continue
            individual = self._person_to_individual(person_data)
            if person_data.get("age"):
                try:
                    individual.age = int(person_data["age"])
                except (TypeError, ValueError):
                    pass
            self._extracted_data.append(
                {
                    "email": email,
                    "individual": individual,
                    "tps_data": person_data,
                }
            )
            enriched.append(stamp(individual))

        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the owner Individual, link it to the input phone, and fan out."""
        if not self._graph_service:
            return results

        processed_emails: Set[str] = set()
        processed_phones: Set[str] = set()
        processed_addresses: Set[str] = set()
        processed_relatives: Set[str] = set()

        for extraction in self._extracted_data:
            email = extraction["email"]
            individual = extraction["individual"]
            tps_data = extraction["tps_data"]

            self.create_node(stamp(individual))
            # Link the owner to the email that was searched.
            self.create_node(stamp(email))
            self.create_relationship(individual, email, "HAS_EMAIL")

            for phone_info in tps_data.get("phones", []):
                num = phone_info.get("number")
                if num and num not in processed_phones:
                    processed_phones.add(num)
                    phone_obj = Phone(number=num)
                    self.create_node(stamp(phone_obj))
                    self.create_relationship(individual, phone_obj, "HAS_PHONE")

            for em in tps_data.get("emails", []):
                if em and em not in processed_emails:
                    processed_emails.add(em)
                    email_obj = Email(email=em)
                    self.create_node(stamp(email_obj))
                    self.create_relationship(individual, email_obj, "HAS_EMAIL")

            curr_addr = tps_data.get("current_address")
            if curr_addr:
                loc = self._convert_tps_address_to_location(curr_addr)
                addr_id = f"{loc.address}_{loc.city}_{loc.zip}"
                if addr_id not in processed_addresses:
                    processed_addresses.add(addr_id)
                    self.create_node(stamp(loc))
                    self.create_relationship(individual, loc, "LIVES_AT")

            for prev_addr in tps_data.get("previous_addresses", []):
                loc = self._convert_tps_address_to_location(prev_addr)
                addr_id = f"{loc.address}_{loc.city}_{loc.zip}"
                if addr_id not in processed_addresses:
                    processed_addresses.add(addr_id)
                    self.create_node(stamp(loc))
                    self.create_relationship(individual, loc, "LIVED_AT")

            for category, rel_type in [
                ("possible_relatives", "RELATED_TO"),
                ("possible_associates", "ASSOCIATED_WITH"),
            ]:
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

        return results
