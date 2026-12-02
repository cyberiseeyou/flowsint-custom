"""Tests for Wave 3.5 imagery/evidence tools (T164/T166/T168/T182).

Covers the pure logic: Bing Bird's Eye URL + availability
detection, Wayback release parsing/vintage selection/tile
compositing, Yandex CBIR parsing + search-mode resolution,
evidence HTML inlining caps + SHA-256 verification, and the
media-route filename/signature contract for the new kinds.
Browser capture itself is live-verified on Kali.

Run: python -m pytest tests/test_wave35_imagery.py -q
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import sys
import types
import unittest
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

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
    "maps_imagery_w35", ROOT / "scrapers" / "maps_imagery.py"
)
yandex_reverse = _load_module(
    "yandex_reverse", ROOT / "scrapers" / "yandex_reverse.py"
)
evidence_capture = _load_module(
    "evidence_capture", ROOT / "scrapers" / "evidence_capture.py"
)


def _png_bytes(width: int, height: int, noisy: bool = True) -> bytes:
    """Build a PNG (uniform or noisy) for validation tests."""
    from PIL import Image

    if noisy:
        image = Image.new("RGB", (width, height))
        image.putdata([
            ((x * 37 + y * 17) % 256, (x * 11 + y * 53) % 256,
             (x * 71 + y * 7) % 256)
            for y in range(height) for x in range(width)
        ])
    else:
        image = Image.new("RGB", (width, height), (200, 200, 200))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class BirdseyeTests(unittest.TestCase):
    def test_url_builder(self) -> None:
        url = maps_imagery.bing_birdseye_url(39.528077, -87.132004)
        self.assertIn("cp=39.528077~-87.132004", url)
        self.assertIn("style=3d", url)
        self.assertIn("lvl=19", url)

    def test_available_when_3d_selected(self) -> None:
        # Live shape (2026-12-02): style=3d survives, slot selected.
        url = (
            "https://www.bing.com/maps?cp=39.528077%7E-87.132004"
            "&lvl=19&style=3d&sd=0&eh=173.66"
        )
        html = '<div class="slot 3d selected">3D</div>'
        self.assertTrue(maps_imagery.birdseye_available(url, html))

    def test_unavailable_when_style_rewritten(self) -> None:
        # Legacy style=b probe: Bing rewrote to road view.
        url = "https://www.bing.com/maps?cp=39.528077%7E-87.132004&lvl=19&style=r"
        html = '<div class="slot road selected">Road</div>'
        self.assertFalse(maps_imagery.birdseye_available(url, html))

    def test_unavailable_when_slot_not_selected(self) -> None:
        url = "https://www.bing.com/maps?cp=1~2&lvl=19&style=3d"
        html = '<div class="slot hybrid selected">Satellite</div>'
        self.assertFalse(maps_imagery.birdseye_available(url, html))


_WAYBACK_FIXTURE: Dict[str, Any] = {
    "10": {
        "itemTitle": "World Imagery (Wayback 2014-02-20)",
        "itemURL": "https://wayback.example/tile/10/{level}/{row}/{col}",
    },
    "555": {
        "itemTitle": "World Imagery (Wayback 2019-08-07)",
        "itemURL": "https://wayback.example/tile/555/{level}/{row}/{col}",
    },
    "900": {
        "itemTitle": "World Imagery (Wayback 2021-06-30)",
        "itemURL": "https://wayback.example/tile/900/{level}/{row}/{col}",
    },
    "3692": {
        "itemTitle": "World Imagery (Wayback 2026-11-18)",
        "itemURL": "https://wayback.example/tile/3692/{level}/{row}/{col}",
    },
    "junk": {"itemTitle": "No date here", "itemURL": ""},
}


class WaybackTests(unittest.TestCase):
    def test_parse_releases(self) -> None:
        releases = maps_imagery.parse_wayback_releases(_WAYBACK_FIXTURE)
        self.assertEqual(
            [r["release_date"] for r in releases],
            ["2014-02-20", "2019-08-07", "2021-06-30", "2026-11-18"],
        )
        self.assertIn("{z}/{y}/{x}", releases[0]["template"])

    def test_vintage_selection_small_set(self) -> None:
        releases = maps_imagery.parse_wayback_releases(_WAYBACK_FIXTURE)
        selected = maps_imagery.select_wayback_vintages(releases)
        self.assertEqual(len(selected), 4)  # all fit under the cap

    def test_vintage_selection_oldest_five_year_newest(self) -> None:
        config = {}
        for i, year in enumerate(range(2014, 2027)):
            config[str(100 + i)] = {
                "itemTitle": f"World Imagery (Wayback {year}-06-15)",
                "itemURL": f"https://wayback.example/tile/{100+i}/{{level}}/{{row}}/{{col}}",
            }
        releases = maps_imagery.parse_wayback_releases(config)
        selected = maps_imagery.select_wayback_vintages(releases)
        dates = [r["release_date"] for r in selected]
        self.assertLessEqual(len(dates), 4)
        self.assertEqual(dates[0], "2014-06-15")   # oldest
        self.assertEqual(dates[-1], "2026-06-15")  # newest
        self.assertIn("2021-06-15", dates)         # ~5 years before newest

    def test_filter_new_vintages(self) -> None:
        releases = maps_imagery.parse_wayback_releases(_WAYBACK_FIXTURE)
        fresh = maps_imagery.filter_new_vintages(
            releases, ["2014-02-20", "2026-11-18"]
        )
        self.assertEqual(
            [r["release_date"] for r in fresh],
            ["2019-08-07", "2021-06-30"],
        )

    def test_wayback_composite_stitches_mocked_tiles(self) -> None:
        import requests

        tile_png = _png_bytes(256, 256)
        seen_urls = []

        class _Resp:
            status_code = 200
            content = tile_png

        def fake_get(url: str, headers: Any = None, timeout: int = 0) -> Any:
            seen_urls.append(url)
            return _Resp()

        original_get = requests.get
        requests.get = fake_get  # type: ignore[assignment]
        try:
            data = maps_imagery._composite_template(
                39.5281, -87.1320,
                "https://wayback.example/tile/10/{z}/{y}/{x}",
                zoom=19,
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
        self.assertTrue(all("/tile/10/19/" in u for u in seen_urls))


_YANDEX_FIXTURE = """
<html><body>
<div class="CbirSection">In other sizes 4500×3000 1920×1280 640×501</div>
<div class="CbirTags"><a>bengal tiger</a><span>panthera tigris</span></div>
<div class="CbirSitesList">
  <div class="CbirSites-Item">
    <span>1200×662</span>
    <a class="Link CbirSites-ItemDomain CbirSite"
       href="https://example.com/tiger-page?utm_medium=organic&utm_source=yasmartcamera">example.com</a>
    <div>Tiger facts and photos</div>
  </div>
  <div class="CbirSites-Item">
    <span>800×600</span>
    <a class="Link CbirSites-ItemDomain CbirSite"
       href="https://news.example.org/story/1">news.example.org</a>
    <div>Zoo tiger story</div>
  </div>
</div>
<a class="Link Thumb Thumb_hover_fade"
   href="https://yandex.com/images/search?url=https%3A%2F%2Favatars.mds.yandex.net%2Fget-images-cbir%2F1%2Fabc&cbir_id=1%2Fabc">
  <img src="https://avatars.mds.yandex.net/get-images-cbir/1/abc" alt="Similar 1024×768">
</a>
</body></html>
"""


class YandexParserTests(unittest.TestCase):
    def test_parse_sites_similar_sizes_tags(self) -> None:
        parsed = yandex_reverse.parse_yandex_cbir(_YANDEX_FIXTURE)
        self.assertFalse(parsed["captcha"])
        self.assertFalse(parsed["no_results"])
        self.assertEqual(len(parsed["sites"]), 2)
        first = parsed["sites"][0]
        self.assertEqual(first["url"], "https://example.com/tiger-page")
        self.assertEqual(first["domain"], "example.com")
        self.assertEqual(first["size"], "1200×662")
        self.assertIn("Tiger", first["title"])
        self.assertEqual(len(parsed["similar"]), 1)
        self.assertEqual(parsed["similar"][0]["size"], "1024×768")
        self.assertIn("4500×3000", parsed["sizes"])
        self.assertIn("bengal tiger", parsed["tags"])

    def test_captcha_detected(self) -> None:
        parsed = yandex_reverse.parse_yandex_cbir(
            "<html>showcaptcha confirm you are not a robot</html>"
        )
        self.assertTrue(parsed["captcha"])
        self.assertEqual(parsed["sites"], [])

    def test_no_results_detected(self) -> None:
        parsed = yandex_reverse.parse_yandex_cbir(
            "<html><body>No matching results.</body></html>"
        )
        self.assertTrue(parsed["no_results"])

    def test_tracking_params_stripped(self) -> None:
        self.assertEqual(
            yandex_reverse._clean_url(
                "https://a.example/p?utm_source=x&id=3#frag"
            ),
            "https://a.example/p?id=3",
        )


class YandexModeTests(unittest.TestCase):
    def test_local_file_wins(self) -> None:
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".png") as handle:
            handle.write(b"\x89PNG")
            handle.flush()
            mode = yandex_reverse.resolve_search_mode(
                "http://localhost:5001/api/media/imagery/x/y/z.png?sig=1",
                handle.name,
            )
        self.assertEqual(mode["mode"], "upload")

    def test_public_url_mode(self) -> None:
        mode = yandex_reverse.resolve_search_mode(
            "https://upload.wikimedia.org/tiger.jpg", None
        )
        self.assertEqual(mode["mode"], "url")

    def test_localhost_url_without_file_is_none(self) -> None:
        mode = yandex_reverse.resolve_search_mode(
            "http://localhost:5001/api/media/imagery/x/y/z.png?sig=1", None
        )
        self.assertEqual(mode["mode"], "none")

    def test_missing_file_falls_back_to_public_url(self) -> None:
        mode = yandex_reverse.resolve_search_mode(
            "https://example.com/a.jpg", "/nonexistent/a.jpg"
        )
        self.assertEqual(mode["mode"], "url")


class EvidenceInlineTests(unittest.TestCase):
    def _fetch_factory(self, assets: Dict[str, Tuple[bytes, str]]):
        def fetch(url: str) -> Tuple[Optional[bytes], str]:
            return assets.get(url, (None, ""))

        return fetch

    def test_same_origin_assets_inlined_cross_origin_kept(self) -> None:
        html = (
            "<html><head>"
            '<link rel="stylesheet" href="/style.css">'
            '<script src="https://cdn.other.example/lib.js"></script>'
            "</head><body>"
            '<img src="/photo.png"><a href="/about">About</a>'
            "</body></html>"
        )
        assets = {
            "https://site.example/style.css": (b"body{color:red}", "text/css"),
            "https://site.example/photo.png": (_png_bytes(10, 10), "image/png"),
        }
        out, stats = evidence_capture.inline_html(
            html, "https://site.example/page", self._fetch_factory(assets)
        )
        self.assertIn("body{color:red}", out)
        self.assertIn("data:image/png;base64,", out)
        self.assertIn("https://cdn.other.example/lib.js", out)
        self.assertIn('href="https://site.example/about"', out)
        self.assertEqual(stats["inlined"], 2)
        self.assertEqual(stats["skipped_cross_origin"], 1)

    def test_caps_enforced(self) -> None:
        html = (
            "<html><head>"
            '<link rel="stylesheet" href="/a.css">'
            '<link rel="stylesheet" href="/b.css">'
            "</head><body></body></html>"
        )
        assets = {
            "https://site.example/a.css": (b"x" * 500, "text/css"),
            "https://site.example/b.css": (b"y" * 500, "text/css"),
        }
        out, stats = evidence_capture.inline_html(
            html, "https://site.example/page",
            self._fetch_factory(assets),
            max_total_bytes=600, max_asset_bytes=400,
        )
        # Both assets exceed the per-asset cap: nothing inlined.
        self.assertEqual(stats["inlined"], 0)
        self.assertEqual(stats["skipped_oversize"], 2)
        self.assertIn('href="https://site.example/a.css"', out)

    def test_failed_fetch_keeps_absolute_url(self) -> None:
        html = '<html><head><link rel="stylesheet" href="/missing.css"></head></html>'
        out, stats = evidence_capture.inline_html(
            html, "https://site.example/page", self._fetch_factory({})
        )
        self.assertEqual(stats["failed"], 1)
        self.assertIn("https://site.example/missing.css", out)


class EvidenceHashTests(unittest.TestCase):
    def test_hash_verification_round_trip(self) -> None:
        data = b"<html>evidence</html>"
        digest = evidence_capture.sha256_hex(data)
        self.assertEqual(digest, hashlib.sha256(data).hexdigest())
        self.assertTrue(evidence_capture.verify_hash(data, digest))
        # Tampered bytes must fail verification.
        self.assertFalse(
            evidence_capture.verify_hash(data + b" ", digest)
        )
        self.assertFalse(evidence_capture.verify_hash(data, ""))

    def test_same_origin_rules(self) -> None:
        self.assertTrue(evidence_capture._same_origin(
            "https://site.example/a.css", "https://site.example/page"
        ))
        self.assertFalse(evidence_capture._same_origin(
            "https://cdn.site.example/a.css", "https://site.example/page"
        ))
        self.assertFalse(evidence_capture._same_origin(
            "http://site.example/a.css", "https://site.example/page"
        ))


class MediaContractWave35Tests(unittest.TestCase):
    """The API media route must accept the new artifact kinds."""

    def _load_media_route(self) -> types.ModuleType:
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
        for name in ("flowsint_core", "flowsint_core.core", "app", "app.api"):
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
            "media_route_w35",
            ROOT / "docker" / "patches" / "collections" / "flowsint-api"
            / "app" / "api" / "routes" / "media.py",
        )

    def test_new_imagery_kinds_accepted(self) -> None:
        media = self._load_media_route()
        for filename in (
            "birdseye-abcdef012345.png",
            "historic_satellite-0123456789ab.png",
            "satellite-abcdef012345.png",
        ):
            self.assertRegex(filename, media._FILENAME_RE)
        for bad in ("birdseye.png", "historic-abcdef012345.png",
                    "../birdseye-abcdef012345.png"):
            self.assertNotRegex(bad, media._FILENAME_RE)

    def test_evidence_filenames(self) -> None:
        media = self._load_media_route()
        for filename in (
            "page-abcdef012345.html", "screenshot-0123456789ab.png",
        ):
            self.assertRegex(filename, media._EVIDENCE_FILENAME_RE)
        for bad in ("page.html", "page-abcdef012345.png",
                    "metadata.json", "../page-abcdef012345.html"):
            self.assertNotRegex(bad, media._EVIDENCE_FILENAME_RE)

    def test_evidence_signature_parity(self) -> None:
        import hmac
        import os

        os.environ["AUTH_SECRET"] = "parity-secret"
        media = self._load_media_route()
        expected = hmac.new(
            b"parity-secret",
            b"evidence/sk-9/node-7/page-0123456789ab.html",
            hashlib.sha256,
        ).hexdigest()[:32]
        self.assertEqual(
            media.evidence_signature("sk-9", "node-7", "page-0123456789ab.html"),
            expected,
        )


if __name__ == "__main__":
    unittest.main()
