"""Address imagery capture (Google views / Bing Bird's Eye / Wayback).

For one geocoded address, captures property views through
Mat's real Chrome (CDP, via chrome_cdp.ChromeSession — the
standing bot-avoidance pattern; only the opened tab is closed):

- **satellite**: Google Maps satellite layer centered on the
  coordinates at property-level zoom (19).
- **map**: Google Maps roadmap layer, same center/zoom.
- **streetview**: nearest Street View pano, re-aimed to face
  the property (heading computed from pano position to target),
  with the imagery capture date scraped from the Maps footer.
- **birdseye**: Bing Maps 3D oblique aerial (the Bird's Eye
  successor; legacy style=b redirects to road). Bing publishes
  no capture date, recorded honestly as unpublished.

Historic vintages come from Esri World Imagery Wayback tiles
(public, no browser): ``capture_historic`` composites the
property view for a small release set (oldest, ~5 years ago,
newest) with per-vintage release dates.

Screenshots are validated (PNG magic, size, pixel variance) so
a blank tile grid never passes as a capture. When Google
capture fails validation, satellite/map fall back to locally
composited Esri World Imagery / OpenStreetMap tiles; Street
View has no free fallback and reports unavailable instead.

Captures are stored under ``data/imagery/<sketch>/<location>/``
next to this module (override with MAPS_IMAGERY_DIR) for the
investigator's own casework display. Files are named
``<kind>-<phash>.png`` so identical re-captures dedupe and a
changed capture never silently replaces an older node's file.
"""
from __future__ import annotations

import io
import logging
import math
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

IMAGERY_ROOT = Path(
    os.environ.get(
        "MAPS_IMAGERY_DIR",
        str(Path(__file__).resolve().parent / "data" / "imagery"),
    )
).expanduser()

VIEWPORT_WIDTH = 1280
VIEWPORT_HEIGHT = 960
MAP_ZOOM = 19
CAPTURE_DELAY_SECONDS = 1.5
MIN_VALID_BYTES = 30_000
MIN_PIXEL_STDDEV = 8.0

KIND_SATELLITE = "satellite"
KIND_MAP = "map"
KIND_STREETVIEW = "streetview"
KIND_BIRDSEYE = "birdseye"
KIND_HISTORIC = "historic_satellite"

GOOGLE_KINDS = (KIND_SATELLITE, KIND_MAP, KIND_STREETVIEW)
ALL_KINDS = GOOGLE_KINDS + (KIND_BIRDSEYE,)

WAYBACK_CONFIG_URL = (
    "https://s3-us-west-2.amazonaws.com/config.maptiles.arcgis.com/"
    "waybackconfig.json"
)
WAYBACK_MAX_CAPTURES = 4
HISTORIC_ZOOM = 19

# Interactive Maps chrome hidden before screenshots. Google's
# attribution footer stays visible (licensing honesty); only
# controls/panels that occlude the property are removed.
_HIDE_UI_CSS = """
#searchbox, #omnibox, .app-viewcard-strip, .scene-footer,
#zoom, #pegman, .gmnoprint, .widget-scene-card,
#side-panel, .app-vertical-widget-holder,
button[aria-label="Layers"], #minimap, .widget-minimap,
.widget-scene-card, #watermark, .app-imagery-mode-selector {
    display: none !important;
}
"""


def initial_bearing(
    lat1: float, lon1: float, lat2: float, lon2: float
) -> float:
    """Initial great-circle bearing from point 1 to point 2.

    Args:
        lat1: Start latitude (degrees).
        lon1: Start longitude (degrees).
        lat2: End latitude (degrees).
        lon2: End longitude (degrees).

    Returns:
        Bearing in degrees clockwise from north, 0–360.
    """
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_lambda = math.radians(lon2 - lon1)
    y = math.sin(delta_lambda) * math.cos(phi2)
    x = (
        math.cos(phi1) * math.sin(phi2)
        - math.sin(phi1) * math.cos(phi2) * math.cos(delta_lambda)
    )
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def haversine_meters(
    lat1: float, lon1: float, lat2: float, lon2: float
) -> float:
    """Great-circle distance between two points, in meters."""
    radius = 6_371_000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    )
    return 2 * radius * math.asin(math.sqrt(a))


def _dhash(image: Any, hash_size: int = 8) -> str:
    """Difference perceptual hash (hex); matches photo_collector."""
    gray = image.convert("L").resize((hash_size + 1, hash_size))
    pixels = list(gray.getdata())
    bits = []
    for row in range(hash_size):
        base = row * (hash_size + 1)
        for col in range(hash_size):
            bits.append(1 if pixels[base + col] > pixels[base + col + 1] else 0)
    value = 0
    for bit in bits:
        value = (value << 1) | bit
    return f"{value:0{hash_size * hash_size // 4}x}"


def validate_capture(data: bytes) -> Tuple[bool, str]:
    """Check screenshot bytes are a real, non-blank PNG.

    Args:
        data: Raw screenshot bytes.

    Returns:
        (ok, reason). Blank/single-color frames (tiles never
        loaded) fail on pixel variance.
    """
    if not data:
        return False, "empty capture"
    if not data.startswith(b"\x89PNG"):
        return False, "capture is not a PNG"
    if len(data) < MIN_VALID_BYTES:
        return False, f"capture too small ({len(data)} bytes)"
    try:
        from PIL import Image, ImageStat

        image = Image.open(io.BytesIO(data))
        image.load()
        stat = ImageStat.Stat(image.convert("L"))
        stddev = stat.stddev[0] if stat.stddev else 0.0
    except Exception as exc:  # noqa: BLE001
        return False, f"capture undecodable: {exc}"
    if stddev < MIN_PIXEL_STDDEV:
        return False, f"capture looks blank (stddev {stddev:.1f})"
    return True, "ok"


def _image_entry(
    kind: str,
    data: bytes,
    source: str,
    maps_url: str,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build the result entry for one validated capture."""
    from PIL import Image

    image = Image.open(io.BytesIO(data))
    image.load()
    entry: Dict[str, Any] = {
        "kind": kind,
        "source": source,
        "maps_url": maps_url,
        "width": image.width,
        "height": image.height,
        "bytes": len(data),
        "phash": _dhash(image),
        "zoom": MAP_ZOOM,
    }
    if extra:
        entry.update(extra)
    entry["_data"] = data
    return entry


# --- Tile fallback (Esri satellite / OSM map) -------------------------------


def _tile_pixel(lat: float, lon: float, zoom: int) -> Tuple[float, float]:
    """Global pixel coordinates of lat/lon at a tile zoom level."""
    scale = 256 * (2 ** zoom)
    x = (lon + 180.0) / 360.0 * scale
    sin_lat = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + sin_lat) / (1 - sin_lat)) / (4 * math.pi)) * scale
    return x, y


def _composite_template(
    lat: float, lon: float, template: str, zoom: int = MAP_ZOOM
) -> Optional[bytes]:
    """Composite a centered tile mosaic from one XYZ template.

    Fetches the tiles covering a VIEWPORT_WIDTH x VIEWPORT_HEIGHT
    window centered on the coordinates and stitches them into
    one PNG. The template uses ``{z}``/``{x}``/``{y}`` tokens.

    Args:
        lat: Center latitude.
        lon: Center longitude.
        template: Tile URL template with {z}/{x}/{y} tokens.
        zoom: Tile zoom level.

    Returns:
        PNG bytes, or None when tiles could not be fetched.
    """
    import requests
    from PIL import Image

    headers = {"User-Agent": "Flowsint-OSINT/1.0 (local investigator tool)"}

    center_x, center_y = _tile_pixel(lat, lon, zoom)
    left = center_x - VIEWPORT_WIDTH / 2
    top = center_y - VIEWPORT_HEIGHT / 2
    tile_x0 = int(left // 256)
    tile_y0 = int(top // 256)
    tile_x1 = int((left + VIEWPORT_WIDTH) // 256)
    tile_y1 = int((top + VIEWPORT_HEIGHT) // 256)
    max_tile = 2 ** zoom

    canvas = Image.new(
        "RGB",
        ((tile_x1 - tile_x0 + 1) * 256, (tile_y1 - tile_y0 + 1) * 256),
    )
    fetched = 0
    for tile_x in range(tile_x0, tile_x1 + 1):
        for tile_y in range(tile_y0, tile_y1 + 1):
            if not (0 <= tile_y < max_tile):
                continue
            url = template.format(z=zoom, x=tile_x % max_tile, y=tile_y)
            try:
                resp = requests.get(url, headers=headers, timeout=20)
            except Exception as exc:  # noqa: BLE001
                logger.warning("tile fetch failed %s: %s", url, exc)
                continue
            if resp.status_code != 200 or not resp.content:
                logger.warning("tile fetch %s -> HTTP %s", url, resp.status_code)
                continue
            try:
                tile = Image.open(io.BytesIO(resp.content)).convert("RGB")
            except Exception as exc:  # noqa: BLE001
                logger.warning("tile decode failed %s: %s", url, exc)
                continue
            canvas.paste(
                tile, ((tile_x - tile_x0) * 256, (tile_y - tile_y0) * 256)
            )
            fetched += 1
    if fetched == 0:
        return None
    crop_left = int(left - tile_x0 * 256)
    crop_top = int(top - tile_y0 * 256)
    cropped = canvas.crop((
        crop_left, crop_top,
        crop_left + VIEWPORT_WIDTH, crop_top + VIEWPORT_HEIGHT,
    ))
    buffer = io.BytesIO()
    cropped.save(buffer, format="PNG")
    return buffer.getvalue()


def composite_tiles(
    lat: float, lon: float, kind: str, zoom: int = MAP_ZOOM
) -> Optional[bytes]:
    """Composite a centered tile mosaic for satellite/map fallback.

    Satellite uses Esri World Imagery; map uses OSM.

    Args:
        lat: Center latitude.
        lon: Center longitude.
        kind: KIND_SATELLITE or KIND_MAP.
        zoom: Tile zoom level.

    Returns:
        PNG bytes, or None when tiles could not be fetched.
    """
    if kind == KIND_SATELLITE:
        template = (
            "https://server.arcgisonline.com/ArcGIS/rest/services/"
            "World_Imagery/MapServer/tile/{z}/{y}/{x}"
        )
    else:
        template = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
    return _composite_template(lat, lon, template, zoom=zoom)


# --- Google Maps capture via CDP --------------------------------------------


def _dismiss_consent(page: Any) -> None:
    """Best-effort dismissal of a Google consent dialog."""
    for selector in (
        "button:has-text('Reject all')",
        "button:has-text('Accept all')",
        "button[aria-label='Reject all']",
    ):
        try:
            button = page.query_selector(selector)
            if button:
                button.click(timeout=3000)
                page.wait_for_timeout(800)
                return
        except Exception:  # noqa: BLE001 - best effort only
            continue


def _wait_for_map(page: Any, timeout_ms: int = 45000) -> None:
    """Wait until map tiles/canvas are present and settled."""
    page.wait_for_selector("canvas", timeout=timeout_ms)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:  # noqa: BLE001 - Maps keeps sockets open
        pass
    page.wait_for_timeout(2500)


def _screenshot(page: Any) -> bytes:
    """Hide Maps chrome and screenshot the viewport."""
    try:
        page.add_style_tag(content=_HIDE_UI_CSS)
    except Exception:  # noqa: BLE001 - screenshot anyway
        pass
    page.wait_for_timeout(400)
    return page.screenshot(type="png")


def _capture_map_view(
    page: Any, lat: float, lon: float, kind: str
) -> Tuple[Optional[bytes], str, str]:
    """Capture one overhead view (satellite or roadmap).

    Returns:
        (png_bytes or None, maps_url, failure_reason).
    """
    if kind == KIND_SATELLITE:
        url = (
            f"https://www.google.com/maps/@{lat:.7f},{lon:.7f},"
            f"{MAP_ZOOM}z/data=!3m1!1e3"
        )
    else:
        # Explicit roadmap layer: a bare @lat,lon URL inherits
        # whatever basemap the session last used (satellite
        # persists across navigations in the same tab).
        url = (
            f"https://www.google.com/maps/@{lat:.7f},{lon:.7f},"
            f"{MAP_ZOOM}z/data=!3m1!1e1"
        )
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        _dismiss_consent(page)
        _wait_for_map(page)
        data = _screenshot(page)
    except Exception as exc:  # noqa: BLE001
        return None, url, f"google capture failed: {exc}"
    ok, reason = validate_capture(data)
    if ok:
        return data, url, ""
    # One retry with a longer settle — slow tile loads are the
    # usual cause of a blank first frame.
    try:
        page.wait_for_timeout(4000)
        data = _screenshot(page)
    except Exception as exc:  # noqa: BLE001
        return None, url, f"google capture retry failed: {exc}"
    ok, reason = validate_capture(data)
    return (data, url, "") if ok else (None, url, reason)


_PANO_ID_RE = re.compile(r"!1s([A-Za-z0-9_-]{10,})!2e0")
# The pano "a" segment varies (3a, 208a, ...); match any value.
_PANO_COORDS_RE = re.compile(r"/@(-?\d+\.\d+),(-?\d+\.\d+),\d+(?:\.\d+)?a")
_CAPTURE_DATE_RE = re.compile(
    r"Image capture:\s*([A-Z][a-z]+\s+\d{4})"
)
_NO_PANO_TEXT = (
    "no street view", "street view is not available",
    "no imagery available", "couldn't find street view",
)


def _parse_pano_url(url: str) -> Tuple[Optional[str], Optional[Tuple[float, float]]]:
    """Extract (pano_id, (lat, lon)) from a Maps pano URL."""
    pano_match = _PANO_ID_RE.search(url or "")
    coords_match = _PANO_COORDS_RE.search(url or "")
    pano_id = pano_match.group(1) if pano_match else None
    coords = None
    if coords_match:
        coords = (float(coords_match.group(1)), float(coords_match.group(2)))
    return pano_id, coords


def _capture_streetview(
    page: Any, lat: float, lon: float
) -> Tuple[Optional[bytes], str, Dict[str, Any], str]:
    """Capture Street View facing the property.

    Returns:
        (png_bytes or None, maps_url, metadata, failure_reason).
        Metadata carries pano_id, heading, pano coordinates,
        distance to target, and the imagery capture date when
        the Maps footer states one.
    """
    viewpoint_url = (
        "https://www.google.com/maps/@?api=1&map_action=pano"
        f"&viewpoint={lat:.7f},{lon:.7f}"
    )
    meta: Dict[str, Any] = {}
    try:
        page.goto(viewpoint_url, wait_until="domcontentloaded", timeout=60000)
        _dismiss_consent(page)
        # Maps rewrites the URL to the resolved pano after load;
        # poll for it instead of reading once too early.
        pano_id, pano_coords = None, None
        for _ in range(10):
            page.wait_for_timeout(2000)
            pano_id, pano_coords = _parse_pano_url(page.url)
            if pano_id is not None:
                break
        body_text = ""
        try:
            body_text = page.inner_text("body", timeout=5000).lower()
        except Exception:  # noqa: BLE001
            pass
        if pano_id is None or any(t in body_text for t in _NO_PANO_TEXT):
            return None, viewpoint_url, meta, (
                "no Street View coverage at this location"
            )
        meta["pano_id"] = pano_id
        heading = 0.0
        if pano_coords is not None:
            pano_lat, pano_lon = pano_coords
            meta["pano_latitude"] = pano_lat
            meta["pano_longitude"] = pano_lon
            meta["pano_distance_m"] = round(
                haversine_meters(pano_lat, pano_lon, lat, lon), 1
            )
            heading = initial_bearing(pano_lat, pano_lon, lat, lon)
        meta["heading"] = round(heading, 1)
        aimed_url = (
            "https://www.google.com/maps/@?api=1&map_action=pano"
            f"&pano={pano_id}&heading={heading:.1f}&pitch=0&fov=90"
        )
        page.goto(aimed_url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)
        try:
            footer_text = page.inner_text("body", timeout=5000)
        except Exception:  # noqa: BLE001
            footer_text = ""
        date_match = _CAPTURE_DATE_RE.search(footer_text or "")
        if date_match:
            meta["capture_date"] = date_match.group(1)
        data = _screenshot(page)
    except Exception as exc:  # noqa: BLE001
        return None, viewpoint_url, meta, f"streetview capture failed: {exc}"
    ok, reason = validate_capture(data)
    if not ok:
        try:
            page.wait_for_timeout(4000)
            data = _screenshot(page)
            ok, reason = validate_capture(data)
        except Exception as exc:  # noqa: BLE001
            return None, aimed_url, meta, f"streetview retry failed: {exc}"
    if not ok:
        return None, aimed_url, meta, reason
    return data, aimed_url, meta, ""


# --- Bing Bird's Eye (3D oblique) capture via CDP -----------------------------
#
# Bing retired the legacy Bird's Eye style (style=b now redirects
# to road view); its successor is the "3D" style — an oblique,
# rotatable aerial view (style=3d, heading in the eh param).
# Verified live 2026-12-02: style=3d renders the angled view at
# property zoom and marks the 3D style slot selected. Bing does
# not publish an imagery capture date in the UI (attribution
# only), so vintage is recorded as unpublished rather than
# guessed.

_BING_HIDE_UI_CSS = """
#header, .taskbar, #b_context, .bmc-wgt, #sb_form,
.b_searchboxForm, .actionbar, #id_h, .b_ad, .b_promote,
#miniMap, .miniMap, #taskbar, .overlay, #b_content {
    display: none !important;
}
"""

_BING_ATTRIBUTION_RE = re.compile(r"©[^\n]{0,120}")


def bing_birdseye_url(lat: float, lon: float, zoom: int = MAP_ZOOM) -> str:
    """Bing Maps 3D (Bird's Eye successor) URL for one point."""
    return (
        f"https://www.bing.com/maps?cp={lat:.6f}~{lon:.6f}"
        f"&lvl={zoom}&style=3d"
    )


def birdseye_available(page_url: str, page_html: str) -> bool:
    """Whether a loaded Bing page is actually in 3D oblique mode.

    Bing silently falls back to road/aerial where 3D data is
    missing (rural gaps are real), rewriting the style param.
    Availability requires the 3d style to survive in the URL
    *and* the 3D style slot to be the selected one.
    """
    if "style=3d" not in (page_url or ""):
        return False
    html = page_html or ""
    return "slot 3d selected" in html or 'slot 3d selected' in html


def _capture_birdseye(
    page: Any, lat: float, lon: float
) -> Tuple[Optional[bytes], str, Dict[str, Any], str]:
    """Capture Bing's angled 3D aerial view of the property.

    Returns:
        (png_bytes or None, maps_url, metadata, failure_reason).
        Metadata carries the view heading (eh param) and the
        attribution line; Bing publishes no capture date.
    """
    url = bing_birdseye_url(lat, lon)
    meta: Dict[str, Any] = {"imagery_date_basis": "not_published_by_bing"}
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(9000)
        if not birdseye_available(page.url, page.content()):
            # Direct style=3d was rewritten (no 3D data or a
            # picker-first flow): try the style picker once.
            clicked = page.evaluate("""() => {
              const els = [...document.querySelectorAll(".slot")];
              const t = els.find(e => (e.innerText||"").trim() === "3D");
              if (!t) return false;
              t.click(); return true;
            }""")
            if clicked:
                page.wait_for_timeout(10000)
        if not birdseye_available(page.url, page.content()):
            return None, url, meta, (
                "Bird's Eye (3D) imagery not available at this location"
            )
        heading_match = re.search(r"[?&]eh=([\d.]+)", page.url or "")
        if heading_match:
            meta["heading"] = float(heading_match.group(1))
        try:
            body_text = page.inner_text("body", timeout=5000)
        except Exception:  # noqa: BLE001
            body_text = ""
        attribution = _BING_ATTRIBUTION_RE.search(body_text or "")
        if attribution:
            meta["attribution"] = attribution.group(0).strip()
        try:
            page.add_style_tag(content=_BING_HIDE_UI_CSS)
        except Exception:  # noqa: BLE001 - screenshot anyway
            pass
        page.wait_for_timeout(500)
        data = page.screenshot(type="png")
    except Exception as exc:  # noqa: BLE001
        return None, url, meta, f"birdseye capture failed: {exc}"
    ok, reason = validate_capture(data)
    if not ok:
        try:
            page.wait_for_timeout(5000)
            data = page.screenshot(type="png")
            ok, reason = validate_capture(data)
        except Exception as exc:  # noqa: BLE001
            return None, url, meta, f"birdseye retry failed: {exc}"
    if not ok:
        return None, url, meta, reason
    return data, page.url, meta, ""


# --- Esri World Imagery Wayback (historic satellite) --------------------------

_WAYBACK_DATE_RE = re.compile(r"Wayback\s+(\d{4}-\d{2}-\d{2})")


def parse_wayback_releases(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parse the Wayback config into date-sorted releases.

    Args:
        config: Decoded waybackconfig.json (release-number keyed).

    Returns:
        Releases ascending by date, each with release_number,
        release_date (YYYY-MM-DD), and a {z}/{x}/{y} tile
        template. The release date is when Esri published that
        vintage; the underlying tile imagery may be older, so
        consumers must label it as a release date.
    """
    releases: List[Dict[str, Any]] = []
    for number, item in (config or {}).items():
        if not isinstance(item, dict):
            continue
        match = _WAYBACK_DATE_RE.search(str(item.get("itemTitle") or ""))
        template = str(item.get("itemURL") or "")
        if not match or "{level}" not in template:
            continue
        releases.append({
            "release_number": str(number),
            "release_date": match.group(1),
            "template": (
                template.replace("{level}", "{z}")
                .replace("{row}", "{y}")
                .replace("{col}", "{x}")
            ),
        })
    releases.sort(key=lambda r: (r["release_date"], r["release_number"]))
    return releases


def select_wayback_vintages(
    releases: List[Dict[str, Any]],
    max_captures: int = WAYBACK_MAX_CAPTURES,
) -> List[Dict[str, Any]]:
    """Pick a small vintage set: oldest, ~5 years ago, newest.

    With room for a fourth, the midpoint between the ~5-year
    pick and the newest is added. Duplicate dates collapse.

    Args:
        releases: Date-ascending releases from
            parse_wayback_releases.
        max_captures: Hard cap on captures per location.

    Returns:
        Selected releases, ascending by date.
    """
    if not releases:
        return []
    by_date: Dict[str, Dict[str, Any]] = {}
    for release in releases:
        by_date.setdefault(release["release_date"], release)
    ordered = [by_date[d] for d in sorted(by_date)]
    if len(ordered) <= max_captures:
        return ordered

    def _days(date_text: str) -> int:
        year, month, day = (int(p) for p in date_text.split("-"))
        return year * 372 + month * 31 + day

    newest = ordered[-1]
    five_year_target = _days(newest["release_date"]) - 5 * 372
    five_year = min(
        ordered, key=lambda r: abs(_days(r["release_date"]) - five_year_target)
    )
    picks = {ordered[0]["release_date"], five_year["release_date"],
             newest["release_date"]}
    if len(picks) < max_captures:
        mid_target = (_days(five_year["release_date"])
                      + _days(newest["release_date"])) // 2
        mid = min(
            ordered,
            key=lambda r: abs(_days(r["release_date"]) - mid_target),
        )
        picks.add(mid["release_date"])
    return [r for r in ordered if r["release_date"] in picks][:max_captures]


def filter_new_vintages(
    selected: List[Dict[str, Any]], existing_dates: Any
) -> List[Dict[str, Any]]:
    """Drop vintages whose release date is already captured."""
    done = {str(d) for d in (existing_dates or [])}
    return [r for r in selected if r["release_date"] not in done]


def fetch_wayback_releases() -> List[Dict[str, Any]]:
    """Download and parse the live Wayback release list."""
    import requests

    resp = requests.get(
        WAYBACK_CONFIG_URL,
        headers={"User-Agent": "Flowsint-OSINT/1.0 (local investigator tool)"},
        timeout=30,
    )
    resp.raise_for_status()
    return parse_wayback_releases(resp.json())


def capture_historic(
    lat: float,
    lon: float,
    address: str = "",
    sketch_id: str = "",
    location_uuid: str = "",
    max_captures: int = WAYBACK_MAX_CAPTURES,
) -> Dict[str, Any]:
    """Capture historic satellite vintages for one point (Wayback).

    Composites the property view from Esri World Imagery
    Wayback tiles for a small vintage set (oldest, ~5 years
    ago, newest; cap 4). No browser needed — tiles are public.
    Each capture records its Wayback release date (the vintage
    publication date; tile imagery may predate it) and whether
    its perceptual hash matches the previous vintage, which
    flags carried-forward imagery deterministically.

    Returns:
        Dict with status, images (kind=historic_satellite
        entries), failures, and the full release range seen.
    """
    result: Dict[str, Any] = {
        "status": "error",
        "images": [],
        "failures": [],
        "latitude": lat,
        "longitude": lon,
    }
    folder = (
        IMAGERY_ROOT
        / (sketch_id or "unknown-sketch")
        / (location_uuid or "unknown-location")
    )
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        result["error"] = f"storage: {exc}"
        return result
    try:
        releases = fetch_wayback_releases()
    except Exception as exc:  # noqa: BLE001 - report, never raise
        result["error"] = f"wayback config fetch failed: {exc}"
        return result
    if not releases:
        result["error"] = "no wayback releases available"
        return result
    result["releases_available"] = len(releases)
    result["release_range"] = [
        releases[0]["release_date"], releases[-1]["release_date"],
    ]
    selected = select_wayback_vintages(releases, max_captures=max_captures)
    previous_phash: Optional[str] = None
    for release in selected:
        data = _composite_template(
            lat, lon, release["template"], zoom=HISTORIC_ZOOM
        )
        if data is None:
            result["failures"].append({
                "kind": KIND_HISTORIC,
                "release_date": release["release_date"],
                "error": "tile composite failed (no tiles fetched)",
            })
            continue
        ok, reason = validate_capture(data)
        if not ok:
            result["failures"].append({
                "kind": KIND_HISTORIC,
                "release_date": release["release_date"],
                "error": f"capture invalid: {reason}",
            })
            continue
        entry = _image_entry(
            KIND_HISTORIC, data, "esri_wayback",
            release["template"].split("/tile/")[0],
            {
                "capture_date": release["release_date"],
                "imagery_date_basis": "wayback_release_date",
                "wayback_release": release["release_number"],
                "same_imagery_as_previous": (
                    previous_phash is not None
                    and _dhash_phash_of(data) == previous_phash
                ),
            },
        )
        entry["zoom"] = HISTORIC_ZOOM
        previous_phash = entry["phash"]
        payload = entry.pop("_data")
        filename = f"{KIND_HISTORIC}-{entry['phash'][:12]}.png"
        path = folder / filename
        try:
            path.write_bytes(payload)
        except OSError as exc:
            result["failures"].append({
                "kind": KIND_HISTORIC,
                "release_date": release["release_date"],
                "error": f"save: {exc}",
            })
            continue
        entry["filename"] = filename
        entry["file"] = str(path)
        result["images"].append(entry)
        logger.info(
            "wayback imagery %s for %s -> %s (%s bytes)",
            release["release_date"], address or f"{lat},{lon}",
            path, entry["bytes"],
        )
    if result["images"]:
        result["status"] = "success"
    return result


def _dhash_phash_of(data: bytes) -> str:
    """Perceptual hash of PNG bytes (matches _image_entry)."""
    from PIL import Image

    image = Image.open(io.BytesIO(data))
    image.load()
    return _dhash(image)


# --- Entry point --------------------------------------------------------------


def capture_imagery(
    lat: float,
    lon: float,
    address: str = "",
    sketch_id: str = "",
    location_uuid: str = "",
    kinds: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Capture map imagery for a point (Google views + Bird's Eye).

    Args:
        lat: Property latitude.
        lon: Property longitude.
        address: Address text (logging/provenance only).
        sketch_id: Owning sketch (storage path segment).
        location_uuid: Location node uuid (storage path segment).
        kinds: Capture kinds to run (subset of ALL_KINDS);
            None runs the original Google three.

    Returns:
        Dict with ``status`` ("success" when at least one image
        was captured), ``images`` (entries with kind, file,
        filename, source, maps_url, dimensions, phash, and
        Street View metadata), ``failures`` per kind, and
        ``streetview_available``.
    """
    from chrome_cdp import ChromeSession

    wanted = [k for k in (kinds or list(GOOGLE_KINDS)) if k in ALL_KINDS]
    if not wanted:
        wanted = list(GOOGLE_KINDS)

    result: Dict[str, Any] = {
        "status": "error",
        "images": [],
        "failures": [],
        "streetview_available": False,
        "latitude": lat,
        "longitude": lon,
    }
    folder = (
        IMAGERY_ROOT
        / (sketch_id or "unknown-sketch")
        / (location_uuid or "unknown-location")
    )
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        result["error"] = f"storage: {exc}"
        return result

    entries: List[Dict[str, Any]] = []
    try:
        with ChromeSession() as browser:
            ctx = browser.contexts[0]
            page = ctx.new_page()
            try:
                page.set_viewport_size({
                    "width": VIEWPORT_WIDTH, "height": VIEWPORT_HEIGHT,
                })
                for kind in (KIND_SATELLITE, KIND_MAP):
                    if kind not in wanted:
                        continue
                    data, url, reason = _capture_map_view(page, lat, lon, kind)
                    if data is not None:
                        entries.append(_image_entry(
                            kind, data, "google_maps", url,
                        ))
                    else:
                        fallback = composite_tiles(lat, lon, kind)
                        if fallback is not None:
                            ok, fb_reason = validate_capture(fallback)
                            if ok:
                                source = (
                                    "esri_world_imagery"
                                    if kind == KIND_SATELLITE
                                    else "openstreetmap"
                                )
                                entries.append(_image_entry(
                                    kind, fallback, source, url,
                                    {"fallback_reason": reason},
                                ))
                                continue
                            reason = f"{reason}; fallback invalid: {fb_reason}"
                        result["failures"].append(
                            {"kind": kind, "error": reason}
                        )
                    time.sleep(CAPTURE_DELAY_SECONDS)
                # Guard: identical phash means the roadmap capture
                # inherited the satellite layer; replace it with
                # the tile fallback rather than mislabeling it.
                by_kind = {e["kind"]: e for e in entries}
                sat_entry = by_kind.get(KIND_SATELLITE)
                map_entry = by_kind.get(KIND_MAP)
                if (
                    sat_entry is not None and map_entry is not None
                    and sat_entry["phash"] == map_entry["phash"]
                    and map_entry["source"] == "google_maps"
                ):
                    entries.remove(map_entry)
                    fallback = composite_tiles(lat, lon, KIND_MAP)
                    if fallback is not None and validate_capture(fallback)[0]:
                        entries.append(_image_entry(
                            KIND_MAP, fallback, "openstreetmap",
                            map_entry["maps_url"],
                            {"fallback_reason": (
                                "google map capture duplicated the "
                                "satellite layer"
                            )},
                        ))
                    else:
                        result["failures"].append({
                            "kind": KIND_MAP,
                            "error": "map capture duplicated satellite layer; fallback failed",
                        })
                if KIND_STREETVIEW in wanted:
                    data, url, meta, reason = _capture_streetview(page, lat, lon)
                    if data is not None:
                        result["streetview_available"] = True
                        entries.append(_image_entry(
                            KIND_STREETVIEW, data, "google_maps", url, meta,
                        ))
                    else:
                        result["failures"].append(
                            {"kind": KIND_STREETVIEW, "error": reason}
                        )
                if KIND_BIRDSEYE in wanted:
                    time.sleep(CAPTURE_DELAY_SECONDS)
                    data, url, meta, reason = _capture_birdseye(page, lat, lon)
                    if data is not None:
                        entries.append(_image_entry(
                            KIND_BIRDSEYE, data, "bing_maps", url, meta,
                        ))
                    else:
                        result["failures"].append(
                            {"kind": KIND_BIRDSEYE, "error": reason}
                        )
            finally:
                page.close()
    except Exception as exc:  # noqa: BLE001 - report, never raise
        logger.warning("maps imagery session failed: %s", exc)
        result["error"] = f"browser session failed: {exc}"
        # Browser down entirely: tile fallback still serves the
        # two overhead views.
        for kind in (KIND_SATELLITE, KIND_MAP):
            if kind not in wanted:
                continue
            if any(e["kind"] == kind for e in entries):
                continue
            fallback = composite_tiles(lat, lon, kind)
            if fallback is not None and validate_capture(fallback)[0]:
                source = (
                    "esri_world_imagery" if kind == KIND_SATELLITE
                    else "openstreetmap"
                )
                entries.append(_image_entry(kind, fallback, source, ""))
            else:
                result["failures"].append(
                    {"kind": kind, "error": "browser unavailable; fallback failed"}
                )
        if KIND_STREETVIEW in wanted:
            result["failures"].append(
                {"kind": KIND_STREETVIEW, "error": "browser unavailable"}
            )
        if KIND_BIRDSEYE in wanted:
            result["failures"].append(
                {"kind": KIND_BIRDSEYE, "error": "browser unavailable"}
            )

    for entry in entries:
        data = entry.pop("_data")
        filename = f"{entry['kind']}-{entry['phash'][:12]}.png"
        path = folder / filename
        try:
            path.write_bytes(data)
        except OSError as exc:
            result["failures"].append(
                {"kind": entry["kind"], "error": f"save: {exc}"}
            )
            continue
        entry["filename"] = filename
        entry["file"] = str(path)
        result["images"].append(entry)
        logger.info(
            "maps imagery %s for %s -> %s (%s bytes, %s)",
            entry["kind"], address or f"{lat},{lon}", path,
            entry["bytes"], entry["source"],
        )

    if result["images"]:
        result["status"] = "success"
    return result
