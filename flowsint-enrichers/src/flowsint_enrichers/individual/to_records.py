"""Flowsint enricher: public records directory router (T124).

Input: an Individual (primary subject or family member). Builds
a Document of official-source routes for the subject's
jurisdiction — court portals, business registries, property/
assessor systems, licensing boards, vital records — with access
and cost notes. Jurisdiction comes from the subject's graph
locations (default Indiana + federal + generic state routes).
Meta-tool: it routes to sources; it does not fetch records.

Calls the Kali-local OSINT host API (/trigger-records-directory).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    host_api_post,
    mark_subject,
    provenance,
    stamp,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.report_builder import find_anchor, normalize_graph

API_PATH = "/trigger-records-directory"
SOURCE = "records-directory"


@flowsint_enricher
class IndividualToRecordsEnricher(Enricher):
    """[Records] Official-source routes for the subject's jurisdiction."""

    InputType = Individual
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
        return [
            {
                "name": "jurisdiction",
                "type": "string",
                "description": "State code override (e.g. IN); blank = from graph",
                "required": False,
                "default": "",
            },
            {
                "name": "record_type",
                "type": "string",
                "description": "Limit to one record type (court, business, property, marriage, vital, licensing, offender, sex_offender, ucc, tax, bankruptcy)",
                "required": False,
                "default": "",
            },
        ]

    @classmethod
    def name(cls) -> str:
        return "individual_to_records"

    @classmethod
    def category(cls) -> str:
        return "Individual"

    @classmethod
    def key(cls) -> str:
        return "full_name"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep only authorized subjects/family members with a name."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            try:
                assert_enrichment_allowed(item)
            except ValueError as exc:
                Logger.error(self.sketch_id, {"message": str(exc)})
                continue
            if isinstance(item, Individual):
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("full_name"):
                cleaned.append(Individual(**item))
            elif isinstance(item, str) and len(item.strip().split()) >= 2:
                cleaned.append(Individual.from_string(item.strip()))
        return cleaned

    def _jurisdiction_for(self, individual: Individual) -> Optional[str]:
        """State code from the subject's graph locations, if any."""
        residence = individual.place_of_residence or ""
        if "," in residence:
            state = residence.split(",")[-1].strip()[:2].upper()
            if len(state) == 2 and state.isalpha():
                return state
        if not self._graph_service:
            return None
        try:
            nodes, edges = normalize_graph(self._graph_service.get_sketch_graph())
        except Exception:  # noqa: BLE001
            return None
        anchor = find_anchor(
            nodes, individual.full_name or "",
            birth_date=individual.birth_date, age=individual.age,
        )
        if not anchor:
            return None
        by_id = {n["id"]: n for n in nodes}
        for edge in edges:
            if edge["source"] != anchor["id"]:
                continue
            other = by_id.get(edge["target"])
            if other and "location" in other["type"]:
                state = str(other["props"].get("state") or "").strip().upper()
                if len(state) == 2:
                    return state
        return None

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Build records-route Documents for each individual."""
        docs: List[OutputType] = []
        self._extracted_data = []
        jurisdiction_override = ""
        record_type = ""
        if self.params:
            jurisdiction_override = str(self.params.get("jurisdiction") or "").strip().upper()
            record_type = str(self.params.get("record_type") or "").strip().lower()
        for individual in data:
            jurisdiction = jurisdiction_override or self._jurisdiction_for(individual)
            payload = {
                "jurisdiction": jurisdiction,
                "record_type": record_type or None,
                "subject": individual.full_name or "",
            }
            status, result = host_api_post(API_PATH, payload, timeout=120)
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Records] failed for {individual.full_name}: {result.get('error', status)}"},
                )
                continue
            mark_subject(individual)
            doc = Document(
                title=f"Public records routes: {individual.full_name} ({result.get('jurisdiction')})",
                description=str(result.get("markdown") or "")[:30000],
                doc_type="Records Directory",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="records-directory",
            )
            self._extracted_data.append({"individual": individual, "doc": doc})
            docs.append(doc)
        return docs

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Link records-route Documents to their subjects."""
        if not self._graph_service:
            return results
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            doc = extraction["doc"]
            self.create_node(stamp(individual, source=SOURCE))
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_RECORD", properties=provenance(SOURCE)
            )
        return results
