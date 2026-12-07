"""Flowsint enricher: phone metadata with PhoneInfoga.

Input: a Phone node. Output: the same Phone node enriched with the country
and formatted number from PhoneInfoga's local scanner (libphonenumber,
no API key). The googlesearch scanner is disabled — it only emits search
links, not data.

Calls the Kali-local OSINT host API
(http://host.docker.internal:8000/trigger-phoneinfoga).
"""

from typing import Any, Dict, List, Optional, Set, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Phone

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    host_api_post,
    provenance,
    stamp,
)

API_PATH = "/trigger-phoneinfoga"
SOURCE = "phoneinfoga"


@flowsint_enricher
class PhoneToPhoneinfogaEnricher(Enricher):
    """[PhoneInfoga] Takes a phone number and enriches it with country/format."""

    InputType = Phone
    OutputType = Phone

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
        return "phone_to_phoneinfoga"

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
                {"message": "[PHONEINFOGA] The input type did not match."},
            )
        return cleaned

    def __run_on_host(self, phone: Phone) -> Optional[Dict[str, Any]]:
        """Call the host API PhoneInfoga endpoint."""
        number = (phone.number or "").strip()
        if not number:
            return None
        Logger.info(
            self.sketch_id,
            {"message": f"[PhoneInfoga] Scanning phone {number}..."},
        )
        status, data = host_api_post(
            API_PATH, {"phone": number}, timeout=300
        )
        if status == 200:
            if data.get("error"):
                Logger.error(
                    self.sketch_id,
                    {"message": f"[PhoneInfoga] API returned error: {data['error']}"},
                )
                return None
            return data
        Logger.error(
            self.sketch_id,
            {"message": f"[PhoneInfoga] API request failed with status {status}: {data.get('error', '')}"},
        )
        return None

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Scan phone numbers with PhoneInfoga."""
        enriched: List[OutputType] = []
        self._extracted_data = []

        for phone in data:
            number = (phone.number or "").strip()
            if not number:
                continue
            outcome = self.__run_on_host(phone)
            if not outcome:
                continue
            country = outcome.get("country")
            if not country:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[PhoneInfoga] No country found for {number}"},
                )
                continue
            enriched_phone = Phone(
                number=outcome.get("e164") or number,
                country=country,
            )
            self._extracted_data.append(
                {
                    "phone": phone,
                    "enriched": enriched_phone,
                }
            )
            enriched.append(stamp(enriched_phone, source=SOURCE))

        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create the enriched Phone node (country set), linked to the input."""
        if not self._graph_service:
            return results

        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            phone = extraction["phone"]
            enriched = extraction["enriched"]
            key = f"phone:{enriched.number}"
            if tracker.node_seen(key):
                continue
            tracker.mark_node(key)
            self.create_node(stamp(phone, source=SOURCE))
            self.create_node(stamp(enriched, source=SOURCE))
            self.create_relationship(enriched, phone, "SAME_AS", properties=provenance(SOURCE))

        return results
