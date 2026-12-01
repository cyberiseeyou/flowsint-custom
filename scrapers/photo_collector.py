"""Photo collector (T148): download, hash, dedupe subject photos.

Downloads candidate photo URLs (plain HTTP with a browser UA first,
Mat's real Chrome via CDP as fallback for bot-walled hosts),
computes a perceptual dHash per image, extracts dimensions and
EXIF summary, groups near-duplicates (Hamming distance <= 5), and
saves unique photos under photos/{person-slug}/ next to this
module. Invalid or unreachable candidates are dropped and logged;
the run never fails on one bad URL.
"""
from __future__ import annotations

import base64
import hashlib
import io
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

PHOTO_ROOT = Path(__file__).resolve().parent / "photos"
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/png,image/jpeg,*/*;q=0.8",
}
DUPLICATE_DISTANCE = 5


def _slug(name: str) -> str:
    """Filesystem-safe slug for a person name."""
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "unknown").lower()).strip("-")
    return slug or "unknown"


def _download_http(url: str, timeout: int = 25) -> Optional[bytes]:
    """Download image bytes over plain HTTP; None on failure."""
    import requests

    try:
        resp = requests.get(url, headers=_HEADERS, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        logger.warning("photo download failed %s: %s", url, exc)
        return None
    if resp.status_code != 200 or not resp.content:
        logger.warning("photo download %s -> HTTP %s", url, resp.status_code)
        return None
    content_type = resp.headers.get("Content-Type", "")
    if content_type and not content_type.startswith("image/"):
        logger.warning("photo download %s -> non-image %s", url, content_type)
        return None
    return resp.content


def _download_cdp(url: str) -> Optional[bytes]:
    """Download image bytes through Mat's real Chrome (base64 fetch)."""
    try:
        from chrome_cdp import ChromeSession
    except ImportError:
        return None
    try:
        with ChromeSession() as browser:
            ctx = browser.contexts[0]
            page = ctx.new_page()
            try:
                page.goto("about:blank", wait_until="domcontentloaded", timeout=30000)
                encoded = page.evaluate(
                    """async (u) => {
                        const r = await fetch(u, {credentials: 'include'});
                        if (!r.ok) return null;
                        const buf = await r.arrayBuffer();
                        let binary = '';
                        const bytes = new Uint8Array(buf);
                        for (let i = 0; i < bytes.length; i += 8192) {
                            binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192));
                        }
                        return btoa(binary);
                    }""",
                    url,
                )
                if not encoded:
                    return None
                return base64.b64decode(encoded)
            finally:
                page.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("photo CDP download failed %s: %s", url, exc)
        return None


def _dhash(image: Any, hash_size: int = 8) -> str:
    """Compute a difference perceptual hash (hex) for a PIL image."""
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


def _hamming(a: str, b: str) -> int:
    """Hamming distance between two hex hashes."""
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except ValueError:
        return 999


def _exif_summary(image: Any) -> Dict[str, Any]:
    """Extract a small EXIF summary (camera, time, GPS presence)."""
    summary: Dict[str, Any] = {}
    try:
        exif = image.getexif()
    except Exception:  # noqa: BLE001
        return summary
    if not exif:
        return summary
    tags = {271: "make", 272: "model", 306: "datetime", 36867: "datetime_original"}
    for tag_id, key in tags.items():
        value = exif.get(tag_id)
        if value:
            summary[key] = str(value)[:80]
    try:
        gps = exif.get_ifd(0x8825)
        if gps:
            summary["has_gps"] = True
    except Exception:  # noqa: BLE001
        pass
    return summary


def collect_photos(
    person_name: str,
    candidates: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Download and dedupe photo candidates for one person.

    Args:
        person_name: Subject name (used for the storage folder).
        candidates: Dicts with url + source (from the graph).

    Returns:
        Dict with photos (kept, with file paths + hashes),
        duplicates (grouped under their keeper), and failures.
    """
    from PIL import Image

    result: Dict[str, Any] = {"photos": [], "duplicates": [], "failures": []}
    folder = PHOTO_ROOT / _slug(person_name)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        result["failures"].append({"url": None, "error": f"storage: {exc}"})
        return result

    kept: List[Dict[str, Any]] = []
    for cand in candidates or []:
        url = str(cand.get("url") or "").strip()
        if not url:
            continue
        data = _download_http(url) or _download_cdp(url)
        if not data:
            result["failures"].append({"url": url, "error": "download failed"})
            continue
        try:
            image = Image.open(io.BytesIO(data))
            image.load()
        except Exception as exc:  # noqa: BLE001 - not a valid image
            result["failures"].append({"url": url, "error": f"invalid image: {exc}"})
            continue
        phash = _dhash(image)
        fmt = (image.format or "JPEG").lower()
        ext = {"jpeg": "jpg", "png": "png", "webp": "webp", "gif": "gif"}.get(fmt, "img")
        entry = {
            "url": url,
            "source": cand.get("source"),
            "node": cand.get("node"),
            "phash": phash,
            "sha256": hashlib.sha256(data).hexdigest()[:16],
            "width": image.width,
            "height": image.height,
            "bytes": len(data),
            "format": fmt,
            "exif": _exif_summary(image),
        }
        duplicate_of = None
        for other in kept:
            if _hamming(phash, other["phash"]) <= DUPLICATE_DISTANCE:
                duplicate_of = other
                break
        if duplicate_of is not None:
            entry["duplicate_of"] = duplicate_of["phash"]
            result["duplicates"].append(entry)
            continue
        filename = f"{phash}.{ext}"
        try:
            (folder / filename).write_bytes(data)
            entry["file"] = str(folder / filename)
        except OSError as exc:
            result["failures"].append({"url": url, "error": f"save: {exc}"})
            continue
        kept.append(entry)
        result["photos"].append(entry)

    result["photos"].sort(key=lambda p: p["width"] * p["height"], reverse=True)
    return result
