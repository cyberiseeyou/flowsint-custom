"""Flowsint enricher: XposedOrNot breach search (T89).

Input: an Email node. Output: a Document with the breach list
(names, dates, domains, record counts) for the address. A
rate-limit or transport error is logged as an error and writes
nothing — never a false "no breaches".

Calls the Kali-local OSINT host API (/trigger-xposedornot).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Email

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    attach_record_url,
    host_api_post,
    provenance,
    stamp,
)

API_PATH = "/trigger-xposedornot"
SOURCE = "xposedornot"


@flowsint_enricher
class EmailToXposedOrNotEnricher(Enricher):
    """[XposedOrNot] Breach exposure for an email address."""

    InputType = Email
    OutputType = Document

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
        return "email_to_xposedornot"

    @classmethod
    def category(cls) -> str:
        return "Email"

    @classmethod
    def key(cls) -> str:
        return "email"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep email inputs with an address."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, Email) and item.email:
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("email"):
                cleaned.append(Email(**item))
            elif isinstance(item, str) and "@" in item:
                cleaned.append(Email(email=item.strip()))
        return cleaned

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Look up breach exposure for each email."""
        docs: List[OutputType] = []
        self._extracted_data = []
        for email in data:
            value = (email.email or "").strip()
            status, result = host_api_post(
                API_PATH, {"email": value}, timeout=300
            )
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[XposedOrNot] failed for {value}: {result.get('error', status)}"},
                )
                continue
            if result.get("error"):
                Logger.error(
                    self.sketch_id,
                    {"message": f"[XposedOrNot] {value}: {result['error']} (not a clean result)"},
                )
                continue
            doc = Document(
                title=f"XposedOrNot breaches: {value}",
                description=json.dumps({
                    "breach_count": result.get("count"),
                    "breach_names": result.get("breach_names"),
                    "details": result.get("details"),
                }, indent=1, default=str)[:8000],
                doc_type="Breach Report",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="xposedornot",
                source_url="https://xposedornot.com/",
            )
            try:
                doc.breach_count = result.get("count")
            except Exception:
                pass
            self._extracted_data.append({"email": email, "doc": doc})
            docs.append(doc)
            Logger.info(
                self.sketch_id,
                {"message": f"[XposedOrNot] {value}: {result.get('count')} breach(es)"},
            )
        return docs

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Link breach Documents to their Email nodes."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            email = extraction["email"]
            doc = extraction["doc"]
            attach_record_url(
                email, f"https://xposedornot.com/email/{email.email}",
                enricher="email_to_xposedornot", source=SOURCE,
            )
            self.create_node(stamp(email, source=SOURCE))
            doc_key = f"document:{doc.title}"
            if not tracker.node_seen(doc_key):
                tracker.mark_node(doc_key)
                self.create_node(stamp(doc, source=SOURCE))
            if tracker.should_create_relationship(
                f"email:{email.email}", doc_key, "HAS_BREACH_REPORT"
            ):
                self.create_relationship(
                    email, doc, "HAS_BREACH_REPORT", properties=provenance(SOURCE)
                )
        return results
