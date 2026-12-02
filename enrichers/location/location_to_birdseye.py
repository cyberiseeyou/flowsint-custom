"""Flowsint enricher: Bing Bird's Eye imagery for a Location (T164).

Input: a Location node. Output: one Image node with Bing's
angled 3D aerial view of the property (the Bird's Eye
successor — Bing retired legacy style=b), linked with
HAS_IMAGE. A different angle and vintage than Google's
overhead satellite: oblique views show facades, rooflines,
and vehicles that top-down imagery hides.

Capture runs host-side through Mat's real Chrome (CDP) via
``/trigger-maps-imagery`` with ``kinds=["birdseye"]``
(maps_imagery.py). Bing publishes no imagery capture date in
its UI, so the node records the view heading and attribution
and labels the date basis honestly instead of guessing a
vintage. Where Bing has no 3D data (rural gaps are real) the
job closes INCOMPLETE with that reason.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Location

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

API_PATH = "/trigger-maps-imagery"
SOURCE = "bing_maps"
KIND = "birdseye"


@flowsint_enricher
class LocationToBirdseyeEnricher(Enricher):
    """[Bird's Eye] Bing angled aerial view of an address."""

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
                    "Re-capture even when Bird's Eye imagery "
                    "already exists (\"true\"/\"false\")."
                ),
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "location_to_birdseye"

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
                {"message": "[Bird's Eye] The input type did not match."},
            )
        return cleaned

    def _build_image(
        self, loc: Location, location_uuid: str, entry: Dict[str, Any]
    ) -> Image:
        """Build the Bird's Eye Image node from a host capture."""
        label = loc.nodeLabel or loc.address or "address"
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
            description=f"Bird's Eye view of {label}",
        )
        image.nodeImage = url
        image.imagery_kind = KIND
        image.latitude = loc.latitude
        image.longitude = loc.longitude
        image.zoom = entry.get("zoom")
        image.imagery_date_basis = (
            entry.get("imagery_date_basis") or "not_published_by_bing"
        )
        if entry.get("heading") is not None:
            image.heading = entry["heading"]
        if entry.get("attribution"):
            image.attribution = entry["attribution"]
        return stamp(image, source=SOURCE)

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Capture Bird's Eye imagery for each Location."""
        force = truthy(self.params.get("force"))
        nodes, edges, uuid_by_id = graph_context(self)
        enriched: List[OutputType] = []
        self._extracted_data = []
        failures: List[str] = []

        for loc in data:
            label = loc.nodeLabel or loc.address or "location"
            graph_node = find_location_node(nodes, loc)
            kinds, _dates = existing_imagery(graph_node, nodes, edges)
            if KIND in kinds and not force:
                Logger.info(
                    self.sketch_id,
                    {"message": (
                        f"[Bird's Eye] {label} already has Bird's Eye "
                        "imagery; skipping"
                    )},
                )
                continue
            geocode_error = ensure_coordinates(self, loc)
            if geocode_error:
                failures.append(f"{label}: {geocode_error}")
                continue
            location_uuid = location_storage_uuid(graph_node, uuid_by_id, loc)
            Logger.info(
                self.sketch_id,
                {"message": f"[Bird's Eye] Capturing Bing 3D view for {label}..."},
            )
            status, outcome = host_api_post(API_PATH, {
                "lat": loc.latitude,
                "lon": loc.longitude,
                "address": label,
                "sketch_id": self.sketch_id,
                "location_uuid": location_uuid,
                "kinds": [KIND],
            }, timeout=600)
            if status != 200:
                failures.append(
                    f"{label}: host request failed ({status}): "
                    f"{outcome.get('error', '')}"
                )
                continue
            images = [
                e for e in (outcome.get("images") or [])
                if e.get("kind") == KIND and e.get("filename")
            ]
            if not images:
                reason = "; ".join(
                    str(f.get("error") or "")
                    for f in (outcome.get("failures") or [])
                    if f.get("kind") == KIND
                ) or outcome.get("error") or "no Bird's Eye capture returned"
                failures.append(f"{label}: {reason}")
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Bird's Eye] {label}: {reason}"},
                )
                continue
            built = [self._build_image(loc, location_uuid, images[0])]
            stamp(loc, source=SOURCE)
            self._extracted_data.append({"location": loc, "images": built})
            enriched.extend(built)
            Logger.info(
                self.sketch_id,
                {"message": f"[Bird's Eye] {label}: captured angled aerial"},
            )

        if failures:
            self._job_outcome = {
                "status": "incomplete",
                "reason": "birdseye incomplete: " + "; ".join(failures),
                "sources_checked": ["bing_maps"],
                "sources_unchecked": [],
                "suggested_prerequisites": [],
            }
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write the Image node + HAS_IMAGE edge; refresh Location."""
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
        return results
