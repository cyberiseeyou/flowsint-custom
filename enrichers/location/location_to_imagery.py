"""Flowsint enricher: Google Maps imagery for a Location.

Input: a Location node. Output: up to three Image nodes —
satellite overhead, map overhead, and Street View facing the
property — linked to the Location with HAS_IMAGE.

Captures run host-side through Mat's real Chrome (CDP) via
``/trigger-maps-imagery`` (maps_imagery.py on the Kali box);
this enricher geocodes inline first when the Location has no
coordinates yet, so imagery never blocks on a separate
geocode run. Street View records the imagery capture date and
pano distance when coverage exists; no coverage is an honest
note, not a failure — the job closes INCOMPLETE only when a
location ends with zero images.

Image files stay on the Kali host under the case data dir;
nodes carry a signed media URL (HMAC over the file path with
AUTH_SECRET, served by the API's /api/media route) so the
details panel preview and graph icons render the captures.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from typing import Any, Dict, List, Optional, Set, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Location

try:
    from flowsint_types import Image
except ImportError:  # package __init__ not yet wired for Image
    from flowsint_types.image import Image

from flowsint_enrichers.geocoding import geocode_address
from flowsint_enrichers.location.location_to_geocode import (
    LocationToGeocodeEnricher,
)
from flowsint_enrichers.osint_common import host_api_post, provenance, stamp
from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.report_builder import normalize_graph

API_PATH = "/trigger-maps-imagery"
SOURCE = "google_maps"
ALL_KINDS = ("satellite", "map", "streetview")
_KIND_DESCRIPTIONS = {
    "satellite": "Satellite view of {label}",
    "map": "Map view of {label}",
    "streetview": "Street View of {label}",
}


def _require_auth_secret() -> str:
    """Return AUTH_SECRET or fail closed.

    An empty secret would make every signed media URL forgeable
    by anyone who knows the path shape, so signing refuses
    instead of HMAC-ing with a known-empty key. Mirrors
    ``_require_auth_secret`` in the API media route, which
    likewise refuses to verify with an empty secret.

    Returns:
        The configured AUTH_SECRET.

    Raises:
        RuntimeError: When AUTH_SECRET is unset or empty. The
            enricher job then fails/incompletes loudly instead
            of minting forgeable URLs.
    """
    secret = os.environ.get("AUTH_SECRET", "")
    if not secret:
        raise RuntimeError(
            "AUTH_SECRET is not set; refusing to sign media URLs "
            "with an empty secret"
        )
    return secret


def media_signature(sketch_id: str, location_uuid: str, filename: str) -> str:
    """HMAC signature for one imagery media URL.

    Args:
        sketch_id: Owning sketch id.
        location_uuid: Location node uuid.
        filename: Imagery filename (e.g. "satellite-ab12cd34ef56.png").

    Returns:
        Truncated HMAC-SHA256 hex over the media path, keyed
        with AUTH_SECRET (shared by the API and Celery env).

    Raises:
        RuntimeError: When AUTH_SECRET is unset or empty
            (fail closed; see :func:`_require_auth_secret`).
    """
    secret = _require_auth_secret()
    message = f"imagery/{sketch_id}/{location_uuid}/{filename}"
    return hmac.new(
        secret.encode(), message.encode(), hashlib.sha256
    ).hexdigest()[:32]


def media_url(sketch_id: str, location_uuid: str, filename: str) -> str:
    """Signed, browser-loadable URL for one imagery file."""
    base = os.environ.get(
        "FLOWSINT_PUBLIC_API_URL", "http://localhost:5001"
    ).rstrip("/")
    sig = media_signature(sketch_id, location_uuid, filename)
    return (
        f"{base}/api/media/imagery/{sketch_id}/{location_uuid}/"
        f"{filename}?sig={sig}"
    )


def _truthy(value: Any) -> bool:
    """Parse a params-schema string flag ("true"/"1"/"yes")."""
    return str(value or "").strip().lower() in {"true", "1", "yes"}


@flowsint_enricher
class LocationToImageryEnricher(Enricher):
    """[Imagery] Satellite, map, and Street View images of an address."""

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
                    "Re-capture even when imagery already exists "
                    "(\"true\"/\"false\")."
                ),
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "location_to_imagery"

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
                {"message": "[Imagery] The input type did not match."},
            )
        return cleaned

    # -- graph context ----------------------------------------------------

    def _graph_context(self) -> Any:
        """Normalized (nodes, edges, uuid_by_id) for the sketch.

        normalize_graph drops node uuids (they live on the
        GraphNode, not in its properties), so the element-id →
        uuid map is built from the raw graph alongside.
        """
        if not self._graph_service:
            return [], [], {}
        try:
            graph = self._graph_service.get_sketch_graph()
            nodes, edges = normalize_graph(graph)
            uuid_by_id: Dict[str, str] = {}
            raw_nodes = (
                graph.get("nodes") if isinstance(graph, dict)
                else getattr(graph, "nodes", [])
            )
            for raw in raw_nodes or []:
                if isinstance(raw, dict):
                    element_id = raw.get("id") or raw.get("element_id")
                    uuid = raw.get("uuid")
                else:
                    element_id = getattr(raw, "id", None)
                    uuid = getattr(raw, "uuid", None)
                if element_id and uuid:
                    uuid_by_id[str(element_id)] = str(uuid)
            return nodes, edges, uuid_by_id
        except Exception as exc:  # noqa: BLE001
            Logger.error(
                self.sketch_id,
                {"message": f"[Imagery] graph read failed: {exc}"},
            )
            return [], [], {}

    @staticmethod
    def _find_location_node(
        nodes: List[Dict[str, Any]], loc: Location
    ) -> Optional[Dict[str, Any]]:
        """Match an input Location to its graph node (uuid + kinds)."""
        label = (loc.nodeLabel or "").strip().lower()
        address = (loc.address or "").strip().lower()
        city = (loc.city or "").strip().lower()
        for node in nodes:
            if "location" not in node["type"]:
                continue
            props = node["props"]
            node_label = str(props.get("nodeLabel") or "").strip().lower()
            if label and node_label == label:
                return node
            if (
                str(props.get("address") or "").strip().lower() == address
                and str(props.get("city") or "").strip().lower() == city
            ):
                return node
        return None

    @staticmethod
    def _existing_kinds(
        node: Optional[Dict[str, Any]],
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
    ) -> Set[str]:
        """Imagery kinds already captured for one Location node."""
        if node is None:
            return set()
        by_id = {n["id"]: n for n in nodes}
        kinds: Set[str] = set()
        for edge in edges:
            if edge["label"] != "HAS_IMAGE":
                continue
            if edge["source"] != node["id"]:
                continue
            image = by_id.get(edge["target"]) or {}
            kind = str((image.get("props") or {}).get("imagery_kind") or "")
            if kind:
                kinds.add(kind)
        return kinds

    # -- capture ------------------------------------------------------------

    def _ensure_coordinates(self, loc: Location) -> Optional[str]:
        """Geocode inline when coordinates are missing.

        Returns:
            None when coordinates are available afterwards, else
            the geocode failure reason.
        """
        if loc.latitude is not None and loc.longitude is not None:
            return None
        result, reason = geocode_address(
            loc.address,
            city=loc.city,
            state=getattr(loc, "state", ""),
            zip_code=loc.zip,
            country=loc.country,
        )
        if result is None:
            return reason or "geocoding failed"
        LocationToGeocodeEnricher.apply_geocode(loc, result)
        Logger.info(
            self.sketch_id,
            {"message": (
                f"[Imagery] Geocoded {loc.nodeLabel} -> "
                f"({result['latitude']:.6f}, {result['longitude']:.6f}) "
                f"via {result['source']}"
            )},
        )
        return None

    def _run_on_host(
        self, loc: Location, location_uuid: str
    ) -> Optional[Dict[str, Any]]:
        """Call the host imagery endpoint for one Location."""
        Logger.info(
            self.sketch_id,
            {"message": f"[Imagery] Capturing Maps imagery for {loc.nodeLabel}..."},
        )
        status, data = host_api_post(API_PATH, {
            "lat": loc.latitude,
            "lon": loc.longitude,
            "address": loc.nodeLabel or loc.address,
            "sketch_id": self.sketch_id,
            "location_uuid": location_uuid,
        }, timeout=600)
        if status == 200:
            if data.get("status") == "error" and not data.get("images"):
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Imagery] Host error: {data.get('error')}"},
                )
                return None
            return data
        Logger.error(
            self.sketch_id,
            {"message": f"[Imagery] Host request failed ({status}): {data.get('error', '')}"},
        )
        return None

    def _build_image(
        self, loc: Location, location_uuid: str, entry: Dict[str, Any]
    ) -> Image:
        """Build one Image node from a host capture entry."""
        kind = str(entry.get("kind") or "")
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
            source=entry.get("source") or SOURCE,
            description=_KIND_DESCRIPTIONS.get(kind, "{label}").format(
                label=label
            ),
        )
        image.nodeImage = url
        image.imagery_kind = kind
        image.latitude = loc.latitude
        image.longitude = loc.longitude
        image.zoom = entry.get("zoom")
        if entry.get("capture_date"):
            image.capture_date = entry["capture_date"]
        if entry.get("pano_id"):
            image.pano_id = entry["pano_id"]
        if entry.get("heading") is not None:
            image.heading = entry["heading"]
        if entry.get("pano_distance_m") is not None:
            image.pano_distance_m = entry["pano_distance_m"]
        if entry.get("fallback_reason"):
            image.fallback_reason = entry["fallback_reason"]
        return stamp(image, source=entry.get("source") or SOURCE)

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Capture imagery for each Location (auto-geocoding first).

        Raises:
            RuntimeError: When AUTH_SECRET is unset -- checked
                before any host capture so a misconfigured
                Celery env fails fast instead of capturing
                imagery it cannot sign URLs for.
        """
        _require_auth_secret()
        force = _truthy(self.params.get("force"))
        nodes, edges, uuid_by_id = self._graph_context()
        enriched: List[OutputType] = []
        self._extracted_data = []
        failures: List[str] = []

        for loc in data:
            label = loc.nodeLabel or loc.address or "location"
            graph_node = self._find_location_node(nodes, loc)
            location_uuid = str(
                uuid_by_id.get(str((graph_node or {}).get("id") or ""), "")
                or (graph_node or {}).get("props", {}).get("uuid")
                or getattr(loc, "uuid", "")
                or ""
            )
            existing = self._existing_kinds(graph_node, nodes, edges)
            if set(ALL_KINDS) <= existing and not force:
                Logger.info(
                    self.sketch_id,
                    {"message": (
                        f"[Imagery] {label} already has satellite, map, "
                        "and Street View imagery; skipping"
                    )},
                )
                continue
            geocode_error = self._ensure_coordinates(loc)
            if geocode_error:
                failures.append(f"{label}: {geocode_error}")
                Logger.info(
                    self.sketch_id,
                    {"message": f"[Imagery] Cannot capture {label}: {geocode_error}"},
                )
                continue
            if not location_uuid:
                # No graph node yet (fresh input): derive a stable
                # storage key from the label so files still land
                # in a per-location folder.
                location_uuid = (
                    "label-" + "".join(
                        ch if ch.isalnum() else "-"
                        for ch in label.lower()
                    ).strip("-")[:80]
                )
            outcome = self._run_on_host(loc, location_uuid)
            if outcome is None:
                failures.append(f"{label}: host imagery capture failed")
                continue
            images = outcome.get("images") or []
            for failure in outcome.get("failures") or []:
                Logger.info(
                    self.sketch_id,
                    {"message": (
                        f"[Imagery] {label} {failure.get('kind')}: "
                        f"{failure.get('error')}"
                    )},
                )
            if not images:
                failures.append(f"{label}: no imagery captured")
                continue
            loc.streetview_available = bool(
                outcome.get("streetview_available")
            )
            built = [
                self._build_image(loc, location_uuid, entry)
                for entry in images
                if entry.get("filename")
            ]
            if not built:
                failures.append(f"{label}: host returned no usable images")
                continue
            # Property thumbnail on the Location itself: satellite
            # preferred, then Street View, then map.
            by_kind = {img.imagery_kind: img for img in built}
            thumb = (
                by_kind.get("satellite") or by_kind.get("streetview")
                or by_kind.get("map")
            )
            if thumb is not None:
                loc.nodeImage = thumb.url
            stamp(loc, source=SOURCE)
            self._extracted_data.append({"location": loc, "images": built})
            enriched.extend(built)
            kinds = ", ".join(sorted(by_kind))
            Logger.info(
                self.sketch_id,
                {"message": f"[Imagery] {label}: captured {kinds}"},
            )

        if failures:
            self._job_outcome = {
                "status": "incomplete",
                "reason": "imagery incomplete: " + "; ".join(failures),
                "sources_checked": ["google_maps"],
                "sources_unchecked": [],
                "suggested_prerequisites": [],
            }
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write Image nodes + HAS_IMAGE edges; refresh the Location."""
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
