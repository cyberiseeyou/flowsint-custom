"""Flowsint enricher: reverse TPS phone lookup.

Input: a Phone node. Output: the Individual the number belongs to, plus
the full TPS fan-out (phones, emails, addresses, relatives/associates).

Calls the host API bridge (/trigger-tps-phone), which wraps tps.py.

Investigation-role rules: a reverse lookup discovers a person; it does
not make them an investigation subject. The discovered owner is marked
related_person with enrichment blocked. If they are the subject, entity
resolution unifies them with the subject node (subject role wins in
merges), or the investigator promotes them explicitly.
"""

from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Individual, Phone

from flowsint_enrichers.osint_common import (
    ROLE_RELATED_PERSON,
    RelationshipTracker,
    fan_out_tps_person,
    host_api_post,
    mark_related,
    person_key,
    provenance,
    stamp,
    tps_person_to_individual,
)
from flowsint_enrichers.registry import flowsint_enricher

SOURCE = "truepeoplesearch"


@flowsint_enricher
class PhoneToTpsEnricher(Enricher):
    """[TPS] Takes a phone number and finds its owner on TruePeopleSearch."""

    InputType = Phone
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
        return "phone_to_tps"

    @classmethod
    def category(cls) -> str:
        return "Phone"

    @classmethod
    def key(cls) -> str:
        return "number"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, str):
                cleaned.append(Phone(number=item.strip()))
            elif isinstance(item, dict) and item.get("number"):
                cleaned.append(Phone(**item))
            elif isinstance(item, Phone):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[PHONE_TO_TPS] The input type did not match."},
            )
        return cleaned

    def __run_tps_on_host(self, phone: Phone) -> Optional[Dict[str, Any]]:
        """Call the host API reverse phone endpoint."""
        number = (phone.number or "").strip()
        if not number:
            return None
        Logger.info(
            self.sketch_id,
            {"message": f"[TPS] Reverse phone lookup for {number}..."},
        )
        status, data = host_api_post(
            "/trigger-tps-phone", {"phone": number}, timeout=300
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
        """Enrich phone numbers via reverse TPS lookup."""
        enriched: List[OutputType] = []
        self._extracted_data = []

        for phone in data:
            if not (phone.number or "").strip():
                continue
            outcome = self.__run_tps_on_host(phone)
            if not outcome or not outcome.get("match_found"):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[TPS] No match found for phone {phone.number}"},
                )
                continue
            person_data = outcome.get("person", {})
            if not person_data:
                continue
            individual = tps_person_to_individual(person_data)
            # Reverse-lookup discovery: related person, not a subject.
            mark_related(individual, ROLE_RELATED_PERSON)
            self._extracted_data.append(
                {"phone": phone, "individual": individual, "tps_data": person_data}
            )
            enriched.append(stamp(individual, source=SOURCE))

        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the owner Individual, link it to the input phone, and fan out."""
        if not self._graph_service:
            return results

        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            phone = extraction["phone"]
            individual = extraction["individual"]
            tps_data = extraction["tps_data"]

            self.create_node(stamp(individual, source=SOURCE))
            self.create_node(stamp(phone, source=SOURCE))
            src_key = person_key(
                individual.full_name or "", getattr(individual, "age", None)
            )
            if tracker.should_create_relationship(
                src_key, f"phone:{phone.number}", "HAS_PHONE"
            ):
                self.create_relationship(
                    individual, phone, "HAS_PHONE", properties=provenance(SOURCE)
                )
            fan_out_tps_person(self, individual, tps_data, tracker, source=SOURCE)

        return results
