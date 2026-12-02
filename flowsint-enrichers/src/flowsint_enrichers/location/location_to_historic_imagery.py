"""Flowsint enricher: historic satellite vintages for a Location (T166).

Input: a Location node. Output: Image nodes composited from
Esri World Imagery Wayback tiles for a small vintage set
(oldest, ~5 years ago, newest; cap 4), plus a summary
Document listing the vintages captured. Property change over
time — new structures, vehicles, land clearing — is exactly
what a single current satellite view cannot show.

Capture runs host-side via ``/trigger-historic-imagery``
(maps_imagery.capture_historic; Wayback tiles are public, no
browser needed). Each Image records its Wayback release date
(the vintage publication date — tile imagery may predate it,
labeled via imagery_date_basis) and whether its perceptual
hash matches the previous vintage, which flags
carried-forward imagery deterministically. The summary
Document carries a change-note slot for the investigator;
the enricher itself makes no change claims.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Location

try:
    from flowsint_types import Image
except ImportError:  # package __init__ not yet wired for Image
    from flowsint_types.image import Image

from flowsint_enrichers.location.imagery_graph import (
    ensure_coordinates,
    existing_imagery,
    find_location_node,
    graph_context,
    location_storage_uuid,
    truthy,
)
from flowsint_enrichers.location.location_to_imagery import media_url
from flowsint_enrichers.osint_common import host_api_post, provenance, stamp
from flowsint_enrichers.registry import flowsint_enricher

API_PATH = "/trigger-historic-imagery"
SOURCE = "esri_wayback"
KIND = "historic_satellite"


@flowsint_enricher
class LocationToHistoricImageryEnricher(Enricher):
    """[Historic Imagery] Wayback satellite vintages of an address."""

    InputType = Location
    OutputType = Image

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
                "name": "force",
                "type": "string",
                "default": "false",
                "description": (
                    "Re-capture vintages already on the graph "
                    "(\"true\"/\"false\")."
                ),
            },
            {
                "name": "max_captures",
                "type": "string",
                "default": "4",
                "description": "Maximum vintages to capture (1-4).",
            },
        ]

    @classmethod
    def name(cls) -> str:
        return "location_to_historic_imagery"

    @classmethod
    def category(cls) -> str:
        return "Location"

    @classmethod
    def key(cls) -> str:
        return "address"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, str):
                cleaned.append(Location(
                    address=item.strip(), city="", state="",
                    zip="", country="US",
                ))
            elif isinstance(item, dict) and item.get("address"):
                cleaned.append(Location(
                    **{"city": "", "state": "", "zip": "", "country": "US",
                       **item}
                ))
            elif isinstance(item, Location):
                cleaned.append(item)
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[Historic Imagery] The input type did not match."},
            )
        return cleaned

    def _build_image(
        self, loc: Location, location_uuid: str, entry: Dict[str, Any]
    ) -> Image:
        """Build one historic-vintage Image node."""
        label = loc.nodeLabel or loc.address or "address"
        date = str(entry.get("capture_date") or "")
        url = media_url(self.sketch_id, location_uuid, entry["filename"])
        image = Image(
            url=url,
            source_url=entry.get("maps_url") or None,
            local_path=entry.get("file"),
            phash=entry.get("phash"),
            width=entry.get("width"),
            height=entry.get("height"),
            format="png",
            file_size=entry.get("bytes"),
            source=SOURCE,
            description=f"Historic satellite ({date}) of {label}",
        )
        image.nodeImage = url
        image.imagery_kind = KIND
        image.latitude = loc.latitude
        image.longitude = loc.longitude
        image.zoom = entry.get("zoom")
        image.capture_date = date
        image.imagery_date_basis = (
            entry.get("imagery_date_basis") or "wayback_release_date"
        )
        if entry.get("wayback_release"):
            image.wayback_release = entry["wayback_release"]
        image.same_imagery_as_previous = bool(
            entry.get("same_imagery_as_previous")
        )
        return stamp(image, source=SOURCE)

    @staticmethod
    def _summary_document(
        loc: Location, images: List[Image], outcome: Dict[str, Any]
    ) -> Document:
        """Deterministic vintage summary (no change claims)."""
        label = loc.nodeLabel or loc.address or "address"
        vintages = [
            {
                "release_date": img.capture_date,
                "wayback_release": getattr(img, "wayback_release", None),
                "phash": img.phash,
                "bytes": img.file_size,
                "same_imagery_as_previous": bool(
                    getattr(img, "same_imagery_as_previous", False)
                ),
            }
            for img in images
        ]
        doc = Document(
            title=f"Historic imagery summary: {label}",
            description=json.dumps({
                "address": label,
                "latitude": loc.latitude,
                "longitude": loc.longitude,
                "releases_available": outcome.get("releases_available"),
                "release_range": outcome.get("release_range"),
                "vintages_captured": vintages,
                "date_basis": (
                    "Wayback release dates (vintage publication); "
                    "tile imagery may predate the release"
                ),
                "change_notes": (
                    "Investigator: compare vintages for structures, "
                    "vehicles, and land-use change. Identical phash "
                    "across vintages means Esri carried the same "
                    "imagery forward, not that nothing changed."
                ),
            }, indent=1, default=str)[:8000],
            doc_type="Historic Imagery Summary",
            created_date=datetime.now(timezone.utc).isoformat(),
            author="esri-wayback",
        )
        return stamp(doc, source=SOURCE)

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Capture Wayback vintages for each Location."""
        force = truthy(self.params.get("force"))
        try:
            max_captures = max(1, min(int(self.params.get("max_captures") or 4), 4))
        except (TypeError, ValueError):
            max_captures = 4
        nodes, edges, uuid_by_id = graph_context(self)
        enriched: List[OutputType] = []
        self._extracted_data = []
        failures: List[str] = []

        for loc in data:
            label = loc.nodeLabel or loc.address or "location"
            graph_node = find_location_node(nodes, loc)
            _kinds, existing_dates = existing_imagery(
                graph_node, nodes, edges
            )
            geocode_error = ensure_coordinates(self, loc)
            if geocode_error:
                failures.append(f"{label}: {geocode_error}")
                continue
            location_uuid = location_storage_uuid(graph_node, uuid_by_id, loc)
            Logger.info(
                self.sketch_id,
                {"message": f"[Historic Imagery] Capturing Wayback vintages for {label}..."},
            )
            status, outcome = host_api_post(API_PATH, {
                "lat": loc.latitude,
                "lon": loc.longitude,
                "address": label,
                "sketch_id": self.sketch_id,
                "location_uuid": location_uuid,
                "max_captures": max_captures,
            }, timeout=600)
            if status != 200:
                failures.append(
                    f"{label}: host request failed ({status}): "
                    f"{outcome.get('error', '')}"
                )
                continue
            entries = [
                e for e in (outcome.get("images") or [])
                if e.get("kind") == KIND and e.get("filename")
            ]
            for failure in outcome.get("failures") or []:
                Logger.info(
                    self.sketch_id,
                    {"message": (
                        f"[Historic Imagery] {label} "
                        f"{failure.get('release_date')}: "
                        f"{failure.get('error')}"
                    )},
                )
            if not force:
                entries = [
                    e for e in entries
                    if str(e.get("capture_date") or "") not in existing_dates
                ]
            if not entries:
                if existing_dates and not force:
                    Logger.info(
                        self.sketch_id,
                        {"message": (
                            f"[Historic Imagery] {label} already has "
                            f"{len(existing_dates)} vintage(s); skipping"
                        )},
                    )
                    continue
                reason = outcome.get("error") or "no vintages captured"
                failures.append(f"{label}: {reason}")
                continue
            built = [
                self._build_image(loc, location_uuid, entry)
                for entry in entries
            ]
            summary = self._summary_document(loc, built, outcome)
            stamp(loc, source=SOURCE)
            self._extracted_data.append({
                "location": loc, "images": built, "summary": summary,
            })
            enriched.extend(built)
            dates = ", ".join(img.capture_date for img in built)
            Logger.info(
                self.sketch_id,
                {"message": f"[Historic Imagery] {label}: vintages {dates}"},
            )

        if failures:
            self._job_outcome = {
                "status": "incomplete",
                "reason": "historic imagery incomplete: " + "; ".join(failures),
                "sources_checked": ["esri_wayback"],
                "sources_unchecked": [],
                "suggested_prerequisites": [],
            }
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write vintage Image nodes, summary Document, and edges."""
        if not self._graph_service:
            return results
        for extraction in self._extracted_data:
            loc = extraction["location"]
            self.create_node(loc)
            for image in extraction["images"]:
                self.create_node(image)
                self.create_relationship(
                    loc, image, "HAS_IMAGE",
                    properties=provenance(SOURCE),
                )
            self.create_node(extraction["summary"])
            self.create_relationship(
                loc, extraction["summary"], "HAS_RECORD",
                properties=provenance(SOURCE),
            )
        return results
