"""Flowsint enricher: structured dossier builder (T146).

Input: an Individual (primary subject or family member). Reads the
sketch graph, builds a deterministic Markdown dossier (identity,
contact, addresses, family, associates, accounts, court cases,
documents, open questions — every fact with source provenance),
and saves it as an Analysis in the investigation's analysis
area (Mat, 2026-12-11: "Dossier should be saved in the
analysis area"). The subject node records the analysis id.
No model writes the dossier; the FLM summary enricher remains
the narrative tool.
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
                {
                    "individual": individual,
                    "dossier": dossier,
                    "anchor_id": anchor.get("id"),
                }
            )
            enriched.append(individual)
        return enriched


    def _save_analysis(
        self, subject: str, markdown: str, dossier: Dict[str, Any]
    ) -> Optional[str]:
        """Persist the dossier as an Analysis; return its id.

        Resolves the sketch's investigation and owner, then
        creates the analysis with Tiptap content converted
        from the dossier Markdown. Returns None on any
        failure so the caller can fall back to a Document.
        """
        try:
            from uuid import UUID

            from flowsint_core.core.services import (
                create_analysis_service,
            )
            from flowsint_core.core.services.markdown_tiptap import (
                markdown_to_tiptap,
            )
            from flowsint_core.core.models import Sketch
            from flowsint_core.core.postgre_db import SessionLocal

            db = SessionLocal()
            try:
                sketch = (
                    db.query(Sketch)
                    .filter(Sketch.id == UUID(str(self.sketch_id)))
                    .first()
                )
                if sketch is None or sketch.investigation_id is None:
                    return None
                owner_id = sketch.owner_id
                if owner_id is None:
                    return None
                stamp_text = datetime.now(timezone.utc).strftime(
                    "%Y-%m-%d %H:%M"
                )
                counts = dossier.get("counts") or {}
                analysis = create_analysis_service(db).create(
                    title=f"Dossier: {subject} — {stamp_text}",
                    description=(
                        "Deterministic dossier built from sketch "
                        f"graph data for {subject} "
                        f"({counts}); every fact carries its source."
                    ),
                    content=markdown_to_tiptap(markdown),
                    investigation_id=sketch.investigation_id,
                    owner_id=owner_id,
                )
                return str(analysis.id)
            finally:
                db.close()
        except Exception as exc:  # noqa: BLE001
            Logger.error(
                self.sketch_id,
                {"message": f"[Dossier] analysis save failed: {exc}"},
            )
            return None

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Store the dossier as a Document linked to the subject."""
        if not self._graph_service:
            return results
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            dossier = extraction["dossier"]
            subject = dossier.get("subject") or individual.full_name
            markdown = dossier["markdown"][:60000]
            analysis_id = self._save_analysis(subject, markdown, dossier)
            if analysis_id:
                # Link from the subject node to its dossier
                # analysis; the dossier itself lives in the
                # analysis area. Update the existing subject
                # node in place — recreating the Individual
                # can fork a duplicate when its composed
                # full_name differs from the stored label.
                linked = False
                anchor_id = extraction.get("anchor_id")
                if anchor_id:
                    try:
                        self._graph_service.update_node(
                            str(anchor_id),
                            {
                                "nodeProperties": {
                                    "dossier_analysis_id": analysis_id,
                                    "dossier_generated_at": datetime.now(
                                        timezone.utc
                                    ).isoformat(),
                                }
                            },
                        )
                        linked = True
                    except Exception:  # noqa: BLE001
                        linked = False
                if not linked:
                    try:
                        individual.dossier_analysis_id = analysis_id
                        individual.dossier_generated_at = datetime.now(
                            timezone.utc
                        ).isoformat()
                    except Exception:  # noqa: BLE001
                        pass
                    self.create_node(stamp(individual, source=SOURCE))
            else:
                # Fallback: never lose a built dossier — store
                # it as a viewable Document node.
                self.create_node(stamp(individual, source=SOURCE))
                doc = Document(
                    title=f"Dossier: {subject}",
                    description=markdown[:30000],
                    content=markdown,
                    content_format="markdown",
                    doc_type="Dossier",
                    created_date=datetime.now(timezone.utc).isoformat(),
                    author="dossier-builder",
                )
                self.create_node(stamp(doc, source=SOURCE))
                self.create_relationship(
                    individual, doc, "HAS_DOSSIER",
                    properties=provenance(SOURCE),
                )
            Logger.info(
                self.sketch_id,
                {"message": f"[Dossier] Built for {subject}: {dossier.get('counts')}"},
            )
        return results
