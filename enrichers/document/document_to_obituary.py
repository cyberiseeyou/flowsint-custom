"""Flowsint enricher: obituary text -> family structure (T144).

Input: a Document node whose description holds obituary or memorial
biography text (e.g. a pasted obituary, a Legacy/Find a Grave record
saved as a document). Parses survivors, predeceased relatives,
survivor locations, married-name maiden inference, and grandchild
parentage, then fans the family out into the graph: the deceased and
every relative become unrestricted family members with stated or
inferred RELATED_TO edges (inferred edges flagged for review).

Optional param poi_name: when the POI appears in the obituary (as a
survivor or the deceased), POI-relative labels (sibling, child,
nephew/niece) are computed and written as additional edges.

Calls the Kali-local OSINT host API (/trigger-obituary-parse).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    fan_out_obituary,
    host_api_post,
    provenance,
    stamp,
)

API_PATH = "/trigger-obituary-parse"
SOURCE = "obituary"


@flowsint_enricher
class DocumentToObituaryEnricher(Enricher):
    """[Obituary] Parse survivors and family structure from obituary text."""

    InputType = Document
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
                "name": "poi_name",
                "type": "string",
                "description": "POI full name for POI-relative labels (sibling/child/nephew)",
                "required": False,
                "default": "",
            },
            {
                "name": "deceased_hint",
                "type": "string",
                "description": "Deceased name when the text does not state it clearly",
                "required": False,
                "default": "",
            },
        ]

    @classmethod
    def name(cls) -> str:
        return "document_to_obituary"

    @classmethod
    def category(cls) -> str:
        return "Document"

    @classmethod
    def key(cls) -> str:
        return "title"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep documents carrying obituary text."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, Document):
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("title"):
                cleaned.append(Document(**item))
            elif isinstance(item, str) and len(item) > 80:
                cleaned.append(Document(title="Obituary text", description=item))
        return cleaned

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Parse each obituary document through the host API."""
        people: List[OutputType] = []
        self._extracted_data = []
        poi_name = ""
        deceased_hint = ""
        if self.params:
            poi_name = str(self.params.get("poi_name") or "")
            deceased_hint = str(self.params.get("deceased_hint") or "")
        for document in data:
            text = (document.description or "").strip()
            if len(text) < 40:
                Logger.info(
                    self.sketch_id,
                    {"message": "[Obituary] Document text too short to parse"},
                )
                continue
            status, result = host_api_post(
                API_PATH,
                {
                    "text": text,
                    "deceased_hint": deceased_hint or None,
                    "poi_name": poi_name or None,
                },
                timeout=300,
            )
            if status != 200 or result.get("error"):
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Obituary] Host parse failed: {result.get('error', status)}"},
                )
                continue
            parsed = result.get("parsed") or {}
            self._extracted_data.append({
                "document": document,
                "parsed": parsed,
                "poi_relationships": result.get("poi_relationships"),
                "poi_name": poi_name,
            })
            deceased = (parsed.get("deceased") or {}).get("name")
            if deceased:
                people.append(Individual.from_string(deceased))
        return people

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Fan the parsed family structure into the graph."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            document = extraction["document"]
            parsed = extraction["parsed"]
            poi = None
            if extraction.get("poi_name"):
                poi = Individual.from_string(extraction["poi_name"])
            outcome = fan_out_obituary(
                self, parsed, SOURCE, tracker,
                poi=poi,
                poi_relationships=extraction.get("poi_relationships"),
            )
            deceased = outcome.get("deceased")
            self.create_node(stamp(document, source=SOURCE))
            if deceased is not None:
                self.create_relationship(
                    document, deceased, "DOCUMENTS", properties=provenance(SOURCE)
                )
        return results
