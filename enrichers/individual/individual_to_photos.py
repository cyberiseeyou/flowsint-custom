"""Flowsint enricher: photo collector (T148).

Input: an Individual (primary subject or family member). Gathers
photo candidates from the graph (memorial photos, Gravatar/GitHub
avatars, profile photos on linked accounts, Gravatar URLs derived
from linked emails), sends them to the host photo collector
(/trigger-photo-collect) which downloads, perceptually hashes,
dedupes, and stores them on the Kali box, then writes the best
photo onto the subject and a Photo Collection Document with the
full inventory (hashes, dimensions, EXIF, duplicate groups).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import host_api_post, provenance, stamp
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.report_builder import (
    collect_photo_candidates,
    find_anchor,
    normalize_graph,
)

API_PATH = "/trigger-photo-collect"
SOURCE = "photo-collector"


@flowsint_enricher
class IndividualToPhotosEnricher(Enricher):
    """[Photos] Collect, hash, and dedupe photos of the subject."""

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
        return "individual_to_photos"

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
        """Collect graph photo candidates and run the host collector."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        nodes: List[Dict[str, Any]] = []
        edges: List[Dict[str, Any]] = []
        if self._graph_service:
            try:
                nodes, edges = normalize_graph(
                    self._graph_service.get_sketch_graph()
                )
            except Exception as exc:  # noqa: BLE001
                Logger.error(self.sketch_id, {"message": f"[Photos] graph read failed: {exc}"})
        for individual in data:
            candidates: List[Dict[str, Any]] = []
            anchor = find_anchor(
                nodes,
                individual.full_name or "",
                birth_date=individual.birth_date,
                age=individual.age,
            )
            if anchor:
                candidates = collect_photo_candidates(anchor["id"], nodes, edges)
            own_photo = getattr(individual, "photo_url", None)
            if own_photo and all(c["url"] != own_photo for c in candidates):
                candidates.append(
                    {"url": own_photo, "source": "subject", "node": individual.full_name}
                )
            if not candidates:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Photos] No photo candidates in graph for {individual.full_name} (run Find a Grave / Zehef / Behind the Email first)"},
                )
                enriched.append(individual)
                continue
            status, result = host_api_post(
                API_PATH,
                {"person_name": individual.full_name, "candidates": candidates},
                timeout=300,
            )
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Photos] collector failed for {individual.full_name}: {result.get('error', status)}"},
                )
                enriched.append(individual)
                continue
            photos = result.get("photos") or []
            if photos:
                best = photos[0]
                try:
                    individual.photo_url = best["url"]
                    individual.photo_urls = json.dumps([p["url"] for p in photos])
                    individual.photo_count = len(photos)
                except Exception:
                    pass
            self._extracted_data.append(
                {"individual": individual, "result": result, "candidates": candidates}
            )
            enriched.append(individual)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write the subject photo fields + Photo Collection Document."""
        if not self._graph_service:
            return results
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            result = extraction["result"]
            self.create_node(stamp(individual, source=SOURCE))
            doc = Document(
                title=f"Photo collection: {individual.full_name}",
                description=json.dumps({
                    "candidates": len(extraction.get("candidates") or []),
                    "photos": result.get("photos"),
                    "duplicates": result.get("duplicates"),
                    "failures": result.get("failures"),
                }, indent=1, default=str)[:8000],
                doc_type="Photo Collection",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="photo-collector",
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_PHOTOS", properties=provenance(SOURCE)
            )
            Logger.info(
                self.sketch_id,
                {"message": f"[Photos] {individual.full_name}: {len(result.get('photos') or [])} unique, {len(result.get('duplicates') or [])} duplicates, {len(result.get('failures') or [])} failed"},
            )
        return results
