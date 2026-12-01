"""Flowsint enricher: ExifTool metadata + thumbnail/serial pivot (T63/T70).

Input: a Document whose source_url points at an image/document
file (or a file_path param). Extracts EXIF/document metadata —
camera make/model/serial, timestamps, GPS, author, software —
stores a metadata Document, creates a Location node when GPS
coordinates are present, and records the embedded-thumbnail
perceptual hash plus camera-serial search queries as pivots.

Calls the Kali-local OSINT host API (/trigger-exif).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Location

from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.osint_common import (
    RelationshipTracker,
    host_api_post,
    provenance,
    stamp,
)

API_PATH = "/trigger-exif"
SOURCE = "exiftool"


@flowsint_enricher
class DocumentToExifEnricher(Enricher):
    """[ExifTool] Metadata, GPS, thumbnail hash, serial pivots for a file."""

    InputType = Document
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
                "name": "file_path",
                "type": "string",
                "description": "Host file path override (blank = Document source_url)",
                "required": False,
                "default": "",
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "document_to_exif"

    @classmethod
    def category(cls) -> str:
        return "Document"

    @classmethod
    def key(cls) -> str:
        return "title"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep documents with a source URL or file path."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, Document):
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("title"):
                cleaned.append(Document(**item))
            elif isinstance(item, str) and item.strip():
                value = item.strip()
                if value.startswith("http"):
                    cleaned.append(Document(title="File", source_url=value))
                else:
                    cleaned.append(Document(title="File", description=value))
        return cleaned

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Extract metadata for each document's file."""
        docs: List[OutputType] = []
        self._extracted_data = []
        file_path = ""
        if self.params:
            file_path = str(self.params.get("file_path") or "").strip()
        for document in data:
            payload: Dict[str, Any] = {}
            if file_path:
                payload["file_path"] = file_path
            elif (document.source_url or "").startswith("http"):
                payload["url"] = document.source_url
            elif document.description and "/" in str(document.description)[:200]:
                payload["file_path"] = str(document.description).strip().split()[0]
            if not payload:
                Logger.info(
                    self.sketch_id,
                    {"message": f"[ExifTool] Document {document.title!r} has no file reference"},
                )
                continue
            status, result = host_api_post(API_PATH, payload, timeout=300)
            if status != 200:
                Logger.error(
                    self.sketch_id,
                    {"message": f"[ExifTool] failed for {document.title}: {result.get('error', status)}"},
                )
                continue
            if result.get("error") and not result.get("raw"):
                Logger.error(
                    self.sketch_id,
                    {"message": f"[ExifTool] {document.title}: {result['error']}"},
                )
                continue
            doc = Document(
                title=f"EXIF metadata: {document.title}",
                description=json.dumps({
                    "engine": result.get("engine"),
                    "make": result.get("make"),
                    "model": result.get("model"),
                    "serial": result.get("serial"),
                    "lens": result.get("lens"),
                    "datetime_original": result.get("datetime_original"),
                    "gps": result.get("gps"),
                    "author": result.get("author"),
                    "software": result.get("software"),
                    "dimensions": [result.get("width"), result.get("height")],
                    "thumbnail": result.get("thumbnail"),
                    "serial_queries": result.get("serial_queries"),
                    "raw_tags": result.get("raw"),
                }, indent=1, default=str)[:12000],
                doc_type="File Metadata",
                created_date=datetime.now(timezone.utc).isoformat(),
                author="exiftool",
                source_url=document.source_url,
            )
            for key in ("make", "model", "serial", "datetime_original",
                        "author", "software"):
                if result.get(key):
                    try:
                        setattr(doc, key, result[key])
                    except Exception:
                        pass
            thumb = result.get("thumbnail") or {}
            if thumb.get("phash"):
                try:
                    doc.thumbnail_phash = thumb["phash"]
                except Exception:
                    pass
            self._extracted_data.append({
                "document": document, "doc": doc, "result": result,
            })
            docs.append(doc)
        return docs

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Link metadata Documents and any GPS Location."""
        if not self._graph_service:
            return results
        tracker = RelationshipTracker()
        for extraction in self._extracted_data:
            document = extraction["document"]
            doc = extraction["doc"]
            result = extraction["result"]
            self.create_node(stamp(document, source=SOURCE))
            doc_key = f"document:{doc.title}"
            if not tracker.node_seen(doc_key):
                tracker.mark_node(doc_key)
                self.create_node(stamp(doc, source=SOURCE))
            if tracker.should_create_relationship(
                f"document:{document.title}", doc_key, "HAS_METADATA"
            ):
                self.create_relationship(
                    document, doc, "HAS_METADATA", properties=provenance(SOURCE)
                )
            gps = result.get("gps") or {}
            if gps.get("latitude") is not None and gps.get("longitude") is not None:
                loc = Location(
                    address=f"GPS {gps['latitude']:.5f}, {gps['longitude']:.5f}",
                    city="", state="", zip="", country="",
                )
                try:
                    loc.latitude = gps["latitude"]
                    loc.longitude = gps["longitude"]
                    loc.gps_source = "exif"
                except Exception:
                    pass
                loc_key = f"gps:{gps['latitude']:.5f},{gps['longitude']:.5f}"
                if not tracker.node_seen(loc_key):
                    tracker.mark_node(loc_key)
                    self.create_node(stamp(loc, source=SOURCE))
                if tracker.should_create_relationship(doc_key, loc_key, "TAKEN_AT"):
                    self.create_relationship(
                        doc, loc, "TAKEN_AT", properties=provenance(SOURCE)
                    )
        return results
