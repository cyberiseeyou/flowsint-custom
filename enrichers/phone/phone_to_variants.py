"""Flowsint enricher: phone format-variant search (T11).

Input: a Phone node. Generates every punctuation variant of the
number and searches each quoted variant, because people-search
indexes and web pages store numbers in inconsistent formats. Each
distinct hit becomes a Website evidence node (title + snippet +
which variant matched), linked to the phone with FOUND_ON.

Calls the Kali-local OSINT host API (/trigger-phone-variants),
which searches from Mat's real Chrome via CDP.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Phone, Website

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    host_api_post,
    provenance,
    stamp,
)

API_PATH = "/trigger-phone-variants"
SOURCE = "phone-variants"


@flowsint_enricher
class PhoneToVariantsEnricher(Enricher):
    """[Phone Variants] Search every punctuation format of a number."""

    InputType = Phone
    OutputType = Website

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
                "name": "max_variants",
                "type": "number",
                "description": "How many format variants to search (default 5)",
                "required": False,
                "default": 5,
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "phone_to_variants"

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
        """Search format variants for each phone through the host API."""
        websites: List[OutputType] = []
        self._extracted_data = []
        max_variants = 5
        if self.params:
            try:
                max_variants = int(self.params.get("max_variants") or 5)
            except (TypeError, ValueError):
                max_variants = 5
        for phone in data:
            status, result = host_api_post(
                API_PATH,
                {"phone": phone.number, "max_variants": max_variants},
                timeout=300,
            )
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Phone Variants] failed for {phone.number}: {result.get('error', status)}"},
                )
                continue
            if result.get("error"):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Phone Variants] {phone.number}: {result['error']}"},
                )
            hits = result.get("results") or []
            self._extracted_data.append({"phone": phone, "result": result})
            for hit in hits:
                site = Website(url=hit["url"])
                try:
                    site.title = hit.get("title") or ""
                except Exception:
                    pass
                websites.append(site)
        return websites

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write Website evidence nodes linked to their phone."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            phone = extraction["phone"]
            result = extraction["result"]
            self.create_node(stamp(phone, source=SOURCE))
            phone_key = f"phone:{phone.number}"
            for hit in result.get("results") or []:
                site = Website(url=hit["url"])
                for key, value in (
                    ("title", hit.get("title")),
                    ("snippet", hit.get("snippet")),
                    ("matched_variant", hit.get("variant")),
                ):
                    if value:
                        try:
                            setattr(site, key, value)
                        except Exception:
                            pass
                site_key = f"website:{hit['url']}"
                if not tracker.node_seen(site_key):
                    tracker.mark_node(site_key)
                    self.create_node(stamp(site, source=SOURCE))
                if tracker.should_create_relationship(phone_key, site_key, "FOUND_ON"):
                    props = provenance(SOURCE)
                    props["matched_variant"] = hit.get("variant") or ""
                    props["snippet"] = (hit.get("snippet") or "")[:300]
                    self.create_relationship(phone, site, "FOUND_ON", properties=props)
            doc = Document(
                title=f"Phone variant search: {phone.number}",
                description=json.dumps({
                    "variants_searched": result.get("variants_searched"),
                    "hits": len(result.get("results") or []),
                    "normalized": result.get("normalized"),
                }, indent=1, default=str)[:8000],
                doc_type="Phone Variant Search",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="phone-variants",
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                phone, doc, "HAS_SEARCH_REPORT", properties=provenance(SOURCE)
            )
        return results
