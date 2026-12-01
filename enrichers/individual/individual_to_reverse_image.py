"""Flowsint enricher: reverse image search (T40).

Input: an Individual (primary subject or family member) with
photo candidates in the graph. Launches Google Lens / Yandex /
TinEye searches for up to N candidate photos (image provenance
only — no face-recognition services) and stores launcher URLs
plus parsed match pages as Website evidence and a Document.

Calls the Kali-local OSINT host API (/trigger-reverse-image).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Individual, Website

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    host_api_post,
    mark_subject,
    provenance,
    stamp,
)
from flowsint_enrichers.osint_policy import assert_enrichment_allowed
from flowsint_enrichers.report_builder import (
    collect_photo_candidates,
    find_anchor,
    normalize_graph,
)

API_PATH = "/trigger-reverse-image"
SOURCE = "reverse-image"


@flowsint_enricher
class IndividualToReverseImageEnricher(Enricher):
    """[Reverse Image] Lens/Yandex/TinEye provenance for subject photos."""

    InputType = Individual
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
                "name": "max_images",
                "type": "number",
                "description": "Max candidate photos to search",
                "required": False,
                "default": 3,
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "individual_to_reverse_image"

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

    def _photo_urls_for(self, individual: Individual) -> List[str]:
        """Candidate photo URLs from the subject's graph neighborhood."""
        urls: List[str] = []
        for prop in ("photo_url", "avatar_url"):
            value = getattr(individual, prop, None)
            if value and str(value).startswith("http"):
                urls.append(str(value))
        if not self._graph_service:
            return urls
        try:
            nodes, edges = normalize_graph(self._graph_service.get_sketch_graph())
        except Exception as exc:  # noqa: BLE001
            Logger.error(self.sketch_id, {"message": f"[Reverse Image] graph read failed: {exc}"})
            return urls
        anchor = find_anchor(
            nodes, individual.full_name or "",
            birth_date=individual.birth_date, age=individual.age,
        )
        if anchor:
            for cand in collect_photo_candidates(anchor["id"], nodes, edges):
                url = cand.get("url") or ""
                if url.startswith("http") and url not in urls:
                    urls.append(url)
        return urls

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Reverse-search each subject's candidate photos."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        max_images = 3
        if self.params:
            try:
                max_images = max(1, int(self.params.get("max_images") or 3))
            except (TypeError, ValueError):
                max_images = 3
        for individual in data:
            urls = self._photo_urls_for(individual)[:max_images]
            if not urls:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Reverse Image] No photo candidates for {individual.full_name}"},
                )
                continue
            mark_subject(individual)
            searches: List[Dict[str, Any]] = []
            for url in urls:
                status, result = host_api_post(
                    API_PATH, {"image_url": url}, timeout=600
                )
                if status != 200:
                    Logger.error(
                        self.sketch_id,
                        {"message": f"[Reverse Image] failed for {url}: {result.get('error', status)}"},
                    )
                    continue
                searches.append(result)
            sites: List[Website] = []
            for result in searches:
                for engine, info in (result.get("engines") or {}).items():
                    for hit in info.get("results") or []:
                        hit_url = str(hit.get("url") or "")
                        if not hit_url:
                            continue
                        site = Website(url=hit_url)
                        for key, val in (
                            ("title", hit.get("title")),
                            ("engine", engine),
                            ("image_url", result.get("image_url")),
                        ):
                            if val:
                                try:
                                    setattr(site, key, val)
                                except Exception:
                                    pass
                        sites.append(site)
            self._extracted_data.append({
                "individual": individual, "sites": sites, "searches": searches,
            })
            enriched.extend(sites)
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create match Website nodes + the launcher Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            individual = extraction["individual"]
            self.create_node(stamp(individual, source=SOURCE))
            src_key = f"person:{(individual.full_name or '').lower()}:"
            for site in extraction["sites"]:
                site_key = f"website:{site.url}"
                if not tracker.node_seen(site_key):
                    tracker.mark_node(site_key)
                    self.create_node(stamp(site, source=SOURCE))
                if tracker.should_create_relationship(src_key, site_key, "FOUND_ON"):
                    props = provenance(SOURCE)
                    props["engine"] = getattr(site, "engine", "") or ""
                    self.create_relationship(
                        individual, site, "FOUND_ON", properties=props
                    )
            doc = Document(
                title=f"Reverse image search: {individual.full_name}",
                description=json.dumps({
                    "searches": [
                        {
                            "image_url": s.get("image_url"),
                            "launchers": s.get("launchers"),
                            "engines": {
                                name: {
                                    "matches": info.get("matches"),
                                    "error": info.get("error"),
                                    "results": len(info.get("results") or []),
                                }
                                for name, info in (s.get("engines") or {}).items()
                            },
                        }
                        for s in extraction["searches"]
                    ],
                    "note": "Lens/Yandex/TinEye only; no face-recognition services.",
                }, indent=1, default=str)[:8000],
                doc_type="Image Provenance",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="reverse-image",
            )
            self.create_node(stamp(doc, source=SOURCE))
            self.create_relationship(
                individual, doc, "HAS_RECORD", properties=provenance(SOURCE)
            )
        return results
