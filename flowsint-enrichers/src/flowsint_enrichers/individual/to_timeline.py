"""Flowsint enricher: subject timeline builder (T147).

Input: an Individual (primary subject or family member). Reads the
sketch graph and builds a dated event timeline — birth/death,
address validity, marriages, court filings, account joins,
documents, and grouped data-collection activity — stored as a
Document linked HAS_TIMELINE. Dates keep their source precision;
undated facts are listed separately, never assigned invented
dates.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import provenance, stamp
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.report_builder import build_timeline, find_anchor, normalize_graph

SOURCE = "timeline-builder"


@flowsint_enricher
class IndividualToTimelineEnricher(Enricher):
    """[Timeline] Build a dated subject timeline from the graph."""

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
        return "individual_to_timeline"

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

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Build the timeline from the current sketch graph."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        if not self._graph_service:
            return list(data)
        try:
            nodes, edges = normalize_graph(self._graph_service.get_sketch_graph())
        except Exception as exc:  # noqa: BLE001
            Logger.error(self.sketch_id, {"message": f"[Timeline] graph read failed: {exc}"})
            return list(data)
        for individual in data:
            anchor = find_anchor(
                nodes,
                individual.full_name or "",
                birth_date=individual.birth_date,
                age=individual.age,
            )
            if not anchor:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Timeline] {individual.full_name} not found in graph yet"},
                )
                enriched.append(individual)
                continue
            timeline = build_timeline(anchor["id"], nodes, edges)
            if timeline.get("error"):
                Logger.error(self.sketch_id, {"message": f"[Timeline] {timeline['error']}"})
                enriched.append(individual)
                continue
            self._extracted_data.append(
                {"individual": individual, "timeline": timeline}
            )
            enriched.append(individual)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Store the timeline as a Document linked to the subject."""
        if not self._graph_service:
            return results
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            timeline = extraction["timeline"]
            self.create_node(stamp(individual, source=SOURCE))
            body = timeline["markdown"]
            body += "\n\n---\nEvents JSON:\n" + json.dumps(
                timeline["events"], indent=1, default=str
            )
            doc = Document(
                title=f"Timeline: {timeline.get('subject') or individual.full_name}",
                description=body[:30000],
                doc_type="Timeline",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="timeline-builder",
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_TIMELINE", properties=provenance(SOURCE)
            )
            Logger.info(
                self.sketch_id,
                {"message": f"[Timeline] Built for {timeline.get('subject')}: {len(timeline['events'])} events, {len(timeline['undated'])} undated"},
            )
        return results
