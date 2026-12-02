"""Tests for host-side Maps imagery helpers (maps_imagery.py).

Covers the pure logic that decides capture correctness:
heading/distance math, pano URL parsing, capture validation
(blank-frame rejection), tile-composite fallback geometry, and
the media-route signature/filename contract shared with the
imagery enricher. Browser capture itself is live-verified on
Kali, not unit-tested.

Run: python -m pytest tests/test_maps_imagery.py -q
"""
from __future__ import annotations

import importlib.util
import io
import math
import sys
import types
import unittest
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[1]


def _load_module(name: str, path: Path) -> types.ModuleType:
    """Load one module from a file path under a dotted name."""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


maps_imagery = _load_module(
    "maps_imagery", ROOT / "scrapers" / "maps_imagery.py"
)


class BearingTests(unittest.TestCase):
    def test_cardinal_directions(self) -> None:
        # Due north / east / south / west from the equator origin.
        self.assertAlmostEqual(
            maps_imagery.initial_bearing(0.0, 0.0, 1.0, 0.0), 0.0, places=5
        )
        self.assertAlmostEqual(
            maps_imagery.initial_bearing(0.0, 0.0, 0.0, 1.0), 90.0, places=5
        )
        self.assertAlmostEqual(
            maps_imagery.initial_bearing(0.0, 0.0, -1.0, 0.0), 180.0, places=5
        )
        self.assertAlmostEqual(
            maps_imagery.initial_bearing(0.0, 0.0, 0.0, -1.0), 270.0, places=5
        )

    def test_pano_faces_property(self) -> None:
        # Pano on the road south of the house: heading ~north.
        heading = maps_imagery.initial_bearing(
            39.5279, -87.1320, 39.5281, -87.1320
        )
        self.assertAlmostEqual(heading, 0.0, places=3)
        # Pano west of the house: heading ~east.
        heading = maps_imagery.initial_bearing(
            39.5281, -87.1325, 39.5281, -87.1320
        )
        self.assertAlmostEqual(heading, 90.0, places=1)

    def test_haversine_known_distance(self) -> None:
        # One degree of latitude is ~111.19 km.
        distance = maps_imagery.haversine_meters(39.0, -87.0, 40.0, -87.0)
        self.assertAlmostEqual(distance, 111_195, delta=150)
        self.assertEqual(
            maps_imagery.haversine_meters(39.5, -87.1, 39.5, -87.1), 0.0
        )


class PanoUrlParsingTests(unittest.TestCase):
    def test_full_pano_url(self) -> None:
        url = (
            "https://www.google.com/maps/@39.5279000,-87.1320000,3a,75y,"
            "180h,90t/data=!3m7!1e1!3m5!1sAbCdEfGh12345678!2e0!6shttps:"
            "//streetviewpixels-pa.googleapis.com/v1/thumbnail"
        )
        pano_id, coords = maps_imagery._parse_pano_url(url)
        self.assertEqual(pano_id, "AbCdEfGh12345678")
        self.assertEqual(coords, (39.5279, -87.132))

    def test_pano_url_with_altitude_segment(self) -> None:
        # Live URL shape (2026-12-02): the "a" segment is 208a,
        # not the textbook 3a.
        url = (
            "https://www.google.com/maps/@39.5280261,-87.1320033,208a,90y,"
            "90t/data=!3m7!1e1!3m5!1sPV7htGsZ4MpeX1XtvlUycg!2e0!6shttps:"
            "%2F%2Fstreetviewpixels-pa.clients6.google.com%2Fv1%2Fthumbnail"
        )
        pano_id, coords = maps_imagery._parse_pano_url(url)
        self.assertEqual(pano_id, "PV7htGsZ4MpeX1XtvlUycg")
        self.assertEqual(coords, (39.5280261, -87.1320033))

    def test_map_url_has_no_pano(self) -> None:
        pano_id, coords = maps_imagery._parse_pano_url(
            "https://www.google.com/maps/@39.528,-87.132,19z"
        )
        self.assertIsNone(pano_id)
        self.assertIsNone(coords)

    def test_capture_date_regex(self) -> None:
        text = "© 2026 Google  Image capture: May 2024  Terms"
        match = maps_imagery._CAPTURE_DATE_RE.search(text)
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.group(1), "May 2024")


def _png_bytes(width: int, height: int, noisy: bool) -> bytes:
    """Build a PNG (uniform or noisy) for validation tests."""
    from PIL import Image

    if noisy:
        image = Image.new("RGB", (width, height))
        pixels = [
            ((x * 37 + y * 17) % 256, (x * 11 + y * 53) % 256,
             (x * 71 + y * 7) % 256)
            for y in range(height) for x in range(width)
        ]
        image.putdata(pixels)
    else:
        image = Image.new("RGB", (width, height), (200, 200, 200))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class CaptureValidationTests(unittest.TestCase):
    def test_noisy_frame_passes(self) -> None:
        ok, reason = maps_imagery.validate_capture(_png_bytes(800, 600, True))
        self.assertTrue(ok, reason)

    def test_blank_frame_fails(self) -> None:
        # Low-amplitude random noise: big enough to pass the
        # size gate, flat enough to fail the variance gate.
        import random

        from PIL import Image

        rng = random.Random(42)
        image = Image.new("RGB", (800, 600))
        image.putdata([
            (200 + rng.randint(-2, 2), 200, 200)
            for _y in range(600) for _x in range(800)
        ])
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        data = buffer.getvalue()
        self.assertGreater(len(data), maps_imagery.MIN_VALID_BYTES)
        ok, reason = maps_imagery.validate_capture(data)
        self.assertFalse(ok)
        self.assertIn("blank", reason)

    def test_non_png_and_empty_fail(self) -> None:
        self.assertFalse(maps_imagery.validate_capture(b"")[0])
        self.assertFalse(maps_imagery.validate_capture(b"<html>nope</html>")[0])
        self.assertFalse(maps_imagery.validate_capture(b"\x89PNGtiny")[0])


class TileFallbackTests(unittest.TestCase):
    def test_tile_pixel_center(self) -> None:
        x, y = maps_imagery._tile_pixel(0.0, 0.0, 1)
        # Zoom 1: world is 512px; origin sits at the center.
        self.assertAlmostEqual(x, 256.0)
        self.assertAlmostEqual(y, 256.0)

    def test_composite_stitches_mocked_tiles(self) -> None:
        import requests

        tile_png = _png_bytes(256, 256, True)

        class _Resp:
            status_code = 200
            content = tile_png

        original_get = requests.get
        requests.get = lambda url, headers=None, timeout=0: _Resp()  # type: ignore[assignment]
        try:
            data = maps_imagery.composite_tiles(
                39.5281, -87.1320, maps_imagery.KIND_SATELLITE
            )
        finally:
            requests.get = original_get  # type: ignore[assignment]
        self.assertIsNotNone(data)
        assert data is not None
        from PIL import Image

        image = Image.open(io.BytesIO(data))
        self.assertEqual(
            (image.width, image.height),
            (maps_imagery.VIEWPORT_WIDTH, maps_imagery.VIEWPORT_HEIGHT),
        )
        ok, reason = maps_imagery.validate_capture(data)
        self.assertTrue(ok, reason)

    def test_composite_returns_none_when_tiles_fail(self) -> None:
        import requests

        def boom(url: str, headers: Any = None, timeout: int = 0) -> Any:
            raise RuntimeError("network down")

        original_get = requests.get
        requests.get = boom  # type: ignore[assignment]
        try:
            data = maps_imagery.composite_tiles(
                39.5281, -87.1320, maps_imagery.KIND_MAP
            )
        finally:
            requests.get = original_get  # type: ignore[assignment]
        self.assertIsNone(data)


class MediaContractTests(unittest.TestCase):
    """The API media route must accept what the enricher mints."""

    def _load_media_route(self) -> types.ModuleType:
        # Stub the route's imports (fastapi, core models, deps)
        # so the module loads standalone in the test venv.
        fastapi = types.ModuleType("fastapi")

        class _Router:
            def get(self, *_a: Any, **_k: Any) -> Any:
                return lambda fn: fn

        class _HTTPException(Exception):
            def __init__(self, status_code: int = 500, detail: str = "") -> None:
                super().__init__(detail)
                self.status_code = status_code
                self.detail = detail

        fastapi.APIRouter = _Router  # type: ignore[attr-defined]
        fastapi.Depends = lambda fn=None: fn  # type: ignore[attr-defined]
        fastapi.HTTPException = _HTTPException  # type: ignore[attr-defined]
        fastapi.Query = lambda default=None, **_k: default  # type: ignore[attr-defined]
        sys.modules["fastapi"] = fastapi
        responses = types.ModuleType("fastapi.responses")
        responses.FileResponse = object  # type: ignore[attr-defined]
        sys.modules["fastapi.responses"] = responses
        for name in (
            "flowsint_core", "flowsint_core.core", "app", "app.api",
        ):
            pkg = types.ModuleType(name)
            pkg.__path__ = []  # type: ignore[attr-defined]
            sys.modules.setdefault(name, pkg)
        models = types.ModuleType("flowsint_core.core.models")
        models.Profile = object  # type: ignore[attr-defined]
        sys.modules["flowsint_core.core.models"] = models
        deps = types.ModuleType("app.api.deps")
        deps.get_current_user_optional = lambda: None  # type: ignore[attr-defined]
        sys.modules["app.api.deps"] = deps
        return _load_module(
            "media_route",
            ROOT / "docker" / "patches" / "collections" / "flowsint-api"
            / "app" / "api" / "routes" / "media.py",
        )

    def test_filename_contract(self) -> None:
        media = self._load_media_route()
        for filename in (
            "satellite-abcdef012345.png",
            "map-0123456789ab.png",
            "streetview-ffffffffffff.png",
        ):
            self.assertRegex(filename, media._FILENAME_RE)
        for bad in (
            "../secret.png", "satellite.png", "satellite-XYZ.png",
            "satellite-abcdef012345.jpg", "other-abcdef012345.png",
        ):
            self.assertNotRegex(bad, media._FILENAME_RE)

    def test_signature_parity_with_enricher(self) -> None:
        import os

        os.environ["AUTH_SECRET"] = "parity-secret"
        media = self._load_media_route()
        # Enricher-side signature, computed from the same spec.
        import hashlib
        import hmac

        expected = hmac.new(
            b"parity-secret",
            b"imagery/sk-9/loc-7/map-0123456789ab.png",
            hashlib.sha256,
        ).hexdigest()[:32]
        self.assertEqual(
            media.media_signature("sk-9", "loc-7", "map-0123456789ab.png"),
            expected,
        )


if __name__ == "__main__":
    unittest.main()
