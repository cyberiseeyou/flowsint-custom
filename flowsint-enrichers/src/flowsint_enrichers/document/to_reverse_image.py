"""Flowsint enricher: reverse image search for a photo Document (T40).

Input: a Document whose source_url is a public image URL (e.g. a
collected photo). Launches Google Lens / Yandex / TinEye
searches and stores match pages as Website evidence plus a
launcher Document. Image provenance only — no face-recognition
services.

Calls the Kali-local OSINT host API (/trigger-reverse-image).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Website

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    host_api_post,
    provenance,
    stamp,
)

API_PATH = "/trigger-reverse-image"
SOURCE = "reverse-image"


@flowsint_enricher
class DocumentToReverseImageEnricher(Enricher):
    """[Reverse Image] Lens/Yandex/TinEye provenance for an image URL."""

    InputType = Document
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
                "name": "image_url",
                "type": "string",
                "description": "Image URL override (blank = Document source_url)",
                "required": False,
                "default": "",
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "document_to_reverse_image"

    @classmethod
    def category(cls) -> str:
        return "Document"

    @classmethod
    def key(cls) -> str:
        return "title"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep documents carrying an image URL."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        override = ""
        if self.params:
            override = str(self.params.get("image_url") or "").strip()
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, Document):
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("title"):
                cleaned.append(Document(**item))
            elif isinstance(item, str) and item.strip().startswith("http"):
                cleaned.append(Document(title="Image", source_url=item.strip()))
        if override:
            for doc in cleaned:
                try:
                    doc.source_url = override
                except Exception:
                    pass
        return cleaned

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Reverse-search each document's image URL."""
        enriched: List[OutputType] = []
        self._extracted_data = []
        for document in data:
            url = (document.source_url or "").strip()
            if not url.startswith("http"):
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Reverse Image] Document {document.title!r} has no image URL"},
                )
                continue
            status, result = host_api_post(
                API_PATH, {"image_url": url}, timeout=600
            )
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Reverse Image] failed for {url}: {result.get('error', status)}"},
                )
                continue
            sites: List[Website] = []
            for engine, info in (result.get("engines") or {}).items():
                for hit in info.get("results") or []:
                    hit_url = str(hit.get("url") or "")
                    if not hit_url:
                        continue
                    site = Website(url=hit_url)
                    for key, val in (
                        ("title", hit.get("title")),
                        ("engine", engine),
                        ("image_url", url),
                    ):
                        if val:
                            try:
                                setattr(site, key, val)
                            except Exception:
                                pass
                    sites.append(site)
            self._extracted_data.append({
                "document": document, "sites": sites, "result": result,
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
            document = extraction["document"]
            result = extraction["result"]
            self.create_node(stamp(document, source=SOURCE))
            doc_key = f"document:{document.title}:{document.source_url}"
            for site in extraction["sites"]:
                site_key = f"website:{site.url}"
                if not tracker.node_seen(site_key):
                    tracker.mark_node(site_key)
                    self.create_node(stamp(site, source=SOURCE))
                if tracker.should_create_relationship(doc_key, site_key, "FOUND_ON"):
                    props = provenance(SOURCE)
                    props["engine"] = getattr(site, "engine", "") or ""
                    self.create_relationship(
                        document, site, "FOUND_ON", properties=props
                    )
            report = Document(
                title=f"Reverse image search: {document.title}",
                description=json.dumps({
                    "image_url": result.get("image_url"),
                    "launchers": result.get("launchers"),
                    "engines": {
                        name: {
                            "matches": info.get("matches"),
                            "error": info.get("error"),
                            "results": len(info.get("results") or []),
                        }
                        for name, info in (result.get("engines") or {}).items()
                    },
                    "note": "Lens/Yandex/TinEye only; no face-recognition services.",
                }, indent=1, default=str)[:8000],
                doc_type="Image Provenance",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="reverse-image",
            )
            self.create_node(stamp(report, source=SOURCE))
            self.create_relationship(
                document, report, "HAS_RECORD", properties=provenance(SOURCE)
            )
        return results
