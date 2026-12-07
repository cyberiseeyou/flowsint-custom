"""Flowsint enricher: Yandex reverse image search for an Image (T168).

Input: an Image node. Output: Website nodes for pages Yandex
found containing the image, plus a report Document carrying
similar-image matches, detected sizes, and Yandex's content
tags. Bazzell rates Yandex the strongest reverse-image engine,
especially for cropped subjects — the complement to the
Lens/Yandex/TinEye launcher (document_to_reverse_image),
which only builds URLs and shallow-parses.

Search runs host-side via ``/trigger-yandex-reverse``
(yandex_reverse.py, real Chrome CDP). Case captures that
exist only on the Kali host are uploaded as files — Yandex
cannot fetch signed localhost media URLs; public image URLs
are searched by URL. Matches are provenance leads, never
identity claims. A Yandex CAPTCHA wall closes the job
INCOMPLETE with that reason.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Website

try:
    from flowsint_types import Image
except ImportError:  # package __init__ not yet wired for Image
    from flowsint_types.image import Image

from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    host_api_post,
    provenance,
    stamp,
)
from flowsint_enrichers.registry import flowsint_enricher

API_PATH = "/trigger-yandex-reverse"
SOURCE = "yandex_reverse"


@flowsint_enricher
class ImageToYandexEnricher(Enricher):
    """[Yandex Reverse] Source pages + similar matches for an image."""

    InputType = Image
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
                "description": (
                    "Public image URL override (blank = use the "
                    "Image node's local file or URL)"
                ),
                "required": False,
                "default": "",
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "image_to_yandex"

    @classmethod
    def category(cls) -> str:
        return "Image"

    @classmethod
    def key(cls) -> str:
        return "url"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep images carrying a URL or local path."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, Image):
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("url"):
                cleaned.append(Image(**item))
            elif isinstance(item, str) and item.strip().startswith("http"):
                cleaned.append(Image(url=item.strip(), source_url=item.strip()))
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[Yandex Reverse] The input type did not match."},
            )
        return cleaned

    @staticmethod
    def _search_target(image: Image, override: str) -> Dict[str, Any]:
        """Host payload for one image (local file wins over URL)."""
        if override:
            return {"image_url": override, "image_path": ""}
        return {
            "image_url": image.source_url or image.url or "",
            "image_path": image.local_path or "",
        }

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Reverse-search each image on Yandex."""
        override = str(self.params.get("image_url") or "").strip()
        enriched: List[OutputType] = []
        self._extracted_data = []
        failures: List[str] = []
        for image in data:
            label = image.nodeLabel or image.url or "image"
            payload = self._search_target(image, override)
            Logger.info(
                self.sketch_id,
                {"message": f"[Yandex Reverse] Searching {label}..."},
            )
            status, result = host_api_post(API_PATH, payload, timeout=600)
            if status != 200:
                failures.append(
                    f"{label}: host request failed ({status}): "
                    f"{result.get('error', '')}"
                )
                continue
            if result.get("status") == "captcha":
                failures.append(f"{label}: yandex CAPTCHA wall")
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Yandex Reverse] {label}: CAPTCHA wall"},
                )
                continue
            if result.get("status") == "error":
                failures.append(
                    f"{label}: {result.get('error') or 'search failed'}"
                )
                continue
            sites: List[Website] = []
            for hit in result.get("sites") or []:
                hit_url = str(hit.get("url") or "")
                if not hit_url.startswith("http"):
                    continue
                site = Website(url=hit_url)
                for key, val in (
                    ("title", hit.get("title")),
                    ("site_domain", hit.get("domain")),
                    ("match_size", hit.get("size")),
                    ("engine", "yandex"),
                    ("image_url", image.url),
                ):
                    if val:
                        try:
                            setattr(site, key, val)
                        except Exception:  # noqa: BLE001 - prop is optional
                            pass
                sites.append(site)
            self._extracted_data.append({
                "image": image, "sites": sites, "result": result,
            })
            enriched.extend(sites)
            Logger.info(
                self.sketch_id,
                {"message": (
                    f"[Yandex Reverse] {label}: {len(sites)} source "
                    f"page(s), {len(result.get('similar') or [])} "
                    "similar match(es)"
                )},
            )
        if failures:
            self._job_outcome = {
                "status": "incomplete",
                "reason": "yandex reverse incomplete: " + "; ".join(failures),
                "sources_checked": ["yandex_reverse"],
                "sources_unchecked": [],
                "suggested_prerequisites": [],
            }
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Create source Website nodes + the matches report Document."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            image = extraction["image"]
            result = extraction["result"]
            self.create_node(stamp(image, source=SOURCE))
            image_key = f"image:{image.nodeLabel}:{image.url}"
            for site in extraction["sites"]:
                site_key = f"website:{site.url}"
                if not tracker.node_seen(site_key):
                    tracker.mark_node(site_key)
                    self.create_node(stamp(site, source=SOURCE))
                if tracker.should_create_relationship(
                    image_key, site_key, "FOUND_ON"
                ):
                    props = provenance(SOURCE)
                    props["engine"] = "yandex"
                    self.create_relationship(
                        image, site, "FOUND_ON", properties=props
                    )
            report = Document(
                title=f"Yandex reverse image: {image.nodeLabel}",
                description=json.dumps({
                    "image_url": image.url,
                    "local_path": image.local_path,
                    "search_mode": result.get("mode"),
                    "search_url": result.get("search_url"),
                    "status": result.get("status"),
                    "source_pages": [
                        {
                            "url": s.get("url"),
                            "title": s.get("title"),
                            "domain": s.get("domain"),
                            "size": s.get("size"),
                        }
                        for s in (result.get("sites") or [])
                    ],
                    "similar_matches": result.get("similar") or [],
                    "detected_sizes": result.get("sizes") or [],
                    "content_tags": result.get("tags") or [],
                    "note": (
                        "Yandex CBIR leads only — verify each source "
                        "page before treating it as provenance."
                    ),
                }, indent=1, default=str)[:8000],
                doc_type="Yandex Reverse Image",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="yandex-reverse",
            )
            self.create_node(stamp(report, source=SOURCE))
            self.create_relationship(
                image, report, "HAS_RECORD", properties=provenance(SOURCE)
            )
        return results
