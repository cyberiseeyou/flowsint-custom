"""Flowsint enricher: structured dossier builder (T146).

Input: an Individual (primary subject or family member). Reads the
sketch graph, builds a deterministic Markdown dossier (identity,
contact, addresses, family, associates, accounts, court cases,
documents, open questions — every fact with source provenance),
and stores it as a Document linked HAS_DOSSIER. No model writes
the dossier; the FLM summary enricher remains the narrative tool.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import provenance, stamp
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.report_builder import build_dossier, find_anchor, normalize_graph

SOURCE = "dossier-builder"


@flowsint_enricher
class IndividualToDossierEnricher(Enricher):
    """[Dossier] Build a structured, sourced dossier from the graph."""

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
        return "individual_to_dossier"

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
        """Build the dossier from the current sketch graph."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        if not self._graph_service:
            return list(data)
        try:
            nodes, edges = normalize_graph(self._graph_service.get_sketch_graph())
        except Exception as exc:  # noqa: BLE001
            Logger.error(self.sketch_id, {"message": f"[Dossier] graph read failed: {exc}"})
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
                    {"message": f"[Dossier] {individual.full_name} not found in graph yet"},
                )
                enriched.append(individual)
                continue
            dossier = build_dossier(anchor["id"], nodes, edges)
            if dossier.get("error"):
                Logger.error(self.sketch_id, {"message": f"[Dossier] {dossier['error']}"})
                enriched.append(individual)
                continue
            self._extracted_data.append(
                {"individual": individual, "dossier": dossier}
            )
            enriched.append(individual)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Store the dossier as a Document linked to the subject."""
        if not self._graph_service:
            return results
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            dossier = extraction["dossier"]
            self.create_node(stamp(individual, source=SOURCE))
            doc = Document(
                title=f"Dossier: {dossier.get('subject') or individual.full_name}",
                description=dossier["markdown"][:30000],
                doc_type="Dossier",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="dossier-builder",
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_DOSSIER", properties=provenance(SOURCE)
            )
            Logger.info(
                self.sketch_id,
                {"message": f"[Dossier] Built for {dossier.get('subject')}: {dossier.get('counts')}"},
            )
        return results
