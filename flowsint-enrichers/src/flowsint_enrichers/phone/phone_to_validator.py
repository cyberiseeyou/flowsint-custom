"""Flowsint enricher: reverse phone validation (T90).

Input: a Phone node. Validates the number (libphonenumber validity,
line type, region, timezones, original carrier) and merges
ThisNumber assignment data (rate center, prefix carrier, FTC
complaint count). Writes carrier/country onto the Phone node and a
validation Document with the full analysis. Owner identity is not
fabricated: ThisNumber's owner block is a teaser funnel, so owner
resolution stays with the TPS reverse-lookup enricher.

Calls the Kali-local OSINT host API (/trigger-phone-validate).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Phone

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    attach_record_url,
    host_api_post,
    provenance,
    stamp,
)

API_PATH = "/trigger-phone-validate"
SOURCE = "phone-validator"


@flowsint_enricher
class PhoneToValidatorEnricher(Enricher):
    """[Phone Validator] Validity, carrier, line type, rate center, complaints."""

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
        return "phone_to_validator"

    @classmethod
    def category(cls) -> str:
        return "Phone"

    @classmethod
    def key(cls) -> str:
        return "number"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep phone inputs with a number."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, Phone) and item.number:
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("number"):
                cleaned.append(Phone(**item))
            elif isinstance(item, str) and item.strip():
                cleaned.append(Phone(number=item.strip()))
        return cleaned

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Validate each phone through the host API."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        for phone in data:
            status, result = host_api_post(
                API_PATH, {"phone": phone.number}, timeout=300
            )
            if status != 200 or result.get("error") and not result.get("normalized"):
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Phone Validator] failed for {phone.number}: {result.get('error', status)}"},
                )
                enriched.append(phone)
                continue
            normalized = result.get("normalized") or {}
            thisnumber = result.get("thisnumber") or {}
            if normalized.get("e164"):
                phone.number = normalized["e164"]
            carrier = thisnumber.get("carrier") or normalized.get("carrier")
            if carrier:
                phone.carrier = carrier
            if normalized.get("country_code") == 1:
                phone.country = "US"
            for key, value in (
                ("line_type", normalized.get("line_type")),
                ("valid", normalized.get("valid")),
                ("region", normalized.get("region") or thisnumber.get("location")),
                ("rate_center", thisnumber.get("rate_center")),
                ("ftc_complaints", thisnumber.get("complaints")),
                ("timezones", ", ".join(normalized.get("timezones") or []) or None),
            ):
                if value is not None:
                    try:
                        setattr(phone, key, value)
                    except Exception:
                        pass
            self._extracted_data.append({"phone": phone, "result": result})
            enriched.append(phone)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write the phone node plus a validation report Document."""
        if not self._graph_service:
            return results
        for extraction in self._extracted_data:
            phone = extraction["phone"]
            result = extraction["result"]
            attach_record_url(
                phone,
                (result.get("thisnumber") or {}).get("url"),
                enricher="phone_to_validator", source=SOURCE,
            )
            self.create_node(stamp(phone, source=SOURCE))
            doc = Document(
                title=f"Phone validation: {phone.number}",
                description=json.dumps(result, indent=1, default=str)[:8000],
                doc_type="Phone Validation",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="phone-validator",
                source_url=(result.get("thisnumber") or {}).get("url"),
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                phone, doc, "HAS_VALIDATION", properties=provenance(SOURCE)
            )
        return results
