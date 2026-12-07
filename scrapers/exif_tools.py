"""ExifTool file-metadata extraction + thumbnail/serial pivot (T63/T70).

Extracts image/document metadata — camera make/model/serial,
timestamps, GPS coordinates, author, software — using the
``exiftool`` binary when present (it is, on Kali), with a Pillow
EXIF fallback so the tool still returns data without it.

T70 pivot support: extracts the embedded EXIF thumbnail (which
sometimes survives edits that strip the main image), computes a
perceptual hash for matching against collected photos, and
returns camera-serial search queries for dorking other images
from the same device.

Input is a local file path or a public URL (downloaded to a temp
file). Bad inputs are reported in ``error``; the run never raises.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import tempfile
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
    ),
}
_EXIFTOOL_TIMEOUT = 60


def _download(url: str) -> Optional[str]:
    """Download a URL to a temp file; returns the path or None."""
    import requests

    try:
        resp = requests.get(url, headers=_HEADERS, timeout=30)
    except Exception as exc:  # noqa: BLE001
        logger.warning("exif download failed %s: %s", url, exc)
        return None
    if resp.status_code != 200 or not resp.content:
        return None
    suffix = os.path.splitext(url.split("?")[0])[1][:8] or ".bin"
    fd, path = tempfile.mkstemp(prefix="exif_", suffix=suffix)
    with os.fdopen(fd, "wb") as fh:
        fh.write(resp.content)
    return path


def _run_exiftool(path: str) -> Optional[Dict[str, Any]]:
    """Run exiftool -json on a file; returns the first record or None."""
    binary = shutil.which("exiftool")
    if not binary:
        return None
    try:
        proc = subprocess.run(
            [binary, "-json", "-n", "-G", path],
            capture_output=True, text=True, timeout=_EXIFTOOL_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("exiftool failed %s: %s", path, exc)
        return None
    if proc.returncode != 0:
        logger.warning("exiftool rc=%s %s", proc.returncode, proc.stderr[:200])
        return None
    try:
        records = json.loads(proc.stdout)
    except ValueError:
        return None
    return records[0] if records else None


def _pillow_exif(path: str) -> Dict[str, Any]:
    """Pillow EXIF fallback: tag dict + GPS + thumbnail bytes."""
    out: Dict[str, Any] = {"tags": {}, "gps": {}, "thumbnail": None}
    try:
        from PIL import Image
        from PIL.ExifTags import GPSTAGS, TAGS
    except ImportError:
        return out
    try:
        with Image.open(path) as img:
            exif = img.getexif()
            for tag_id, value in exif.items():
                name = TAGS.get(tag_id, str(tag_id))
                out["tags"][name] = str(value)[:200]
            try:
                gps_ifd = exif.get_ifd(0x8825)
            except Exception:  # noqa: BLE001
                gps_ifd = {}
            for tag_id, value in (gps_ifd or {}).items():
                out["gps"][GPSTAGS.get(tag_id, str(tag_id))] = value
            try:
                thumb = img.getexif().get_ifd(0x8769)  # Exif IFD (unused)
            except Exception:  # noqa: BLE001
                thumb = None
            del thumb
            if hasattr(img, "thumbnail") and img.format == "JPEG":
                try:
                    thumb_bytes = img.getexif().get(0x0201)  # JPEGInterchangeFormat
                    thumb_len = img.getexif().get(0x0202)
                    if thumb_bytes and thumb_len:
                        with open(path, "rb") as fh:
                            fh.seek(int(thumb_bytes))
                            out["thumbnail"] = fh.read(int(thumb_len))
                except Exception:  # noqa: BLE001
                    pass
    except Exception as exc:  # noqa: BLE001
        logger.warning("pillow exif failed %s: %s", path, exc)
    return out


def _dhash(image_bytes: bytes) -> Optional[str]:
    """Difference hash (hex) of image bytes, or None."""
    try:
        import io

        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as img:
            gray = img.convert("L").resize((9, 8))
            pixels = list(gray.getdata())
        bits = []
        for row in range(8):
            for col in range(8):
                left = pixels[row * 9 + col]
                right = pixels[row * 9 + col + 1]
                bits.append("1" if left > right else "0")
        return f"{int(''.join(bits), 2):016x}"
    except Exception:  # noqa: BLE001
        return None


def _gps_decimal(gps: Dict[str, Any], raw: Dict[str, Any]) -> Optional[Dict[str, float]]:
    """Convert GPS data (exiftool -n or Pillow) to decimal degrees."""
    lat = raw.get("GPS:GPSLatitude") or raw.get("Composite:GPSLatitude")
    lon = raw.get("GPS:GPSLongitude") or raw.get("Composite:GPSLongitude")
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
        return {"latitude": float(lat), "longitude": float(lon)}

    def _to_degrees(values: Any, ref: Any) -> Optional[float]:
        try:
            d, m, s = (float(v) for v in values)
        except (TypeError, ValueError):
            return None
        deg = d + m / 60.0 + s / 3600.0
        return -deg if str(ref).upper() in ("S", "W") else deg

    lat = _to_degrees(gps.get("GPSLatitude"), gps.get("GPSLatitudeRef"))
    lon = _to_degrees(gps.get("GPSLongitude"), gps.get("GPSLongitudeRef"))
    if lat is not None and lon is not None:
        return {"latitude": lat, "longitude": lon}
    return None


def _first(raw: Dict[str, Any], *keys: str) -> Optional[Any]:
    """First present value among exiftool group-prefixed keys."""
    for key in keys:
        if raw.get(key) not in (None, ""):
            return raw[key]
    return None


def extract_metadata(
    file_path: Optional[str] = None,
    url: Optional[str] = None,
    thumbnail_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Extract metadata + thumbnail/serial pivots from one file.

    Args:
        file_path: Local file to inspect.
        url: Public URL to download and inspect (alternative).
        thumbnail_dir: Directory for the extracted thumbnail file;
            defaults to a temp directory.

    Returns:
        Dict with normalized fields (make, model, serial,
        datetime_original, gps, author, software, dimensions),
        thumbnail info (path, phash), serial search queries, the
        raw tag set (capped), and error. Never raises.
    """
    result: Dict[str, Any] = {
        "source": file_path or url or "",
        "engine": None, "make": None, "model": None, "serial": None,
        "lens": None, "datetime_original": None, "gps": None,
        "author": None, "software": None, "width": None, "height": None,
        "thumbnail": None, "serial_queries": [], "raw": {},
        "error": None,
    }
    path = file_path
    downloaded = False
    if not path and url:
        path = _download(url)
        downloaded = path is not None
        if not path:
            result["error"] = "download failed"
            return result
    if not path or not os.path.isfile(path):
        result["error"] = "file not found"
        return result

    raw = _run_exiftool(path)
    pillow = _pillow_exif(path)
    if raw:
        result["engine"] = "exiftool"
        result["make"] = _first(raw, "EXIF:Make")
        result["model"] = _first(raw, "EXIF:Model")
        result["serial"] = _first(
            raw, "EXIF:SerialNumber", "MakerNotes:SerialNumber",
            "EXIF:CameraSerialNumber",
        )
        result["lens"] = _first(raw, "EXIF:LensModel", "Composite:LensID")
        result["datetime_original"] = _first(
            raw, "EXIF:DateTimeOriginal", "EXIF:CreateDate",
            "QuickTime:CreateDate", "PDF:CreateDate",
        )
        result["author"] = _first(
            raw, "EXIF:Artist", "XMP:Creator", "PDF:Author", "EXIF:XPAuthor",
        )
        result["software"] = _first(raw, "EXIF:Software", "XMP:CreatorTool")
        result["width"] = _first(raw, "EXIF:ExifImageWidth", "File:ImageWidth")
        result["height"] = _first(raw, "EXIF:ExifImageHeight", "File:ImageHeight")
        result["raw"] = {
            k: str(v)[:200] for k, v in list(raw.items())[:120]
        }
    else:
        result["engine"] = "pillow"
        tags = pillow["tags"]
        result["make"] = tags.get("Make")
        result["model"] = tags.get("Model")
        result["datetime_original"] = (
            tags.get("DateTimeOriginal") or tags.get("DateTime")
        )
        result["author"] = tags.get("Artist")
        result["software"] = tags.get("Software")
        result["raw"] = dict(list(tags.items())[:120])
        if not tags:
            result["error"] = "no EXIF metadata found (exiftool unavailable or file carries none)"

    result["gps"] = _gps_decimal(pillow.get("gps") or {}, raw or {})

    thumb_bytes = pillow.get("thumbnail")
    if thumb_bytes:
        out_dir = thumbnail_dir or tempfile.mkdtemp(prefix="exif_thumb_")
        os.makedirs(out_dir, exist_ok=True)
        digest = hashlib.sha256(thumb_bytes).hexdigest()[:16]
        thumb_path = os.path.join(out_dir, f"thumb_{digest}.jpg")
        with open(thumb_path, "wb") as fh:
            fh.write(thumb_bytes)
        result["thumbnail"] = {
            "file": thumb_path,
            "bytes": len(thumb_bytes),
            "phash": _dhash(thumb_bytes),
        }

    if result["serial"]:
        serial = str(result["serial"])
        result["serial_queries"] = [
            f'"{serial}"',
            f'"{serial}" photo OR image OR camera',
            f'site:flickr.com "{serial}"',
        ]
    if downloaded:
        try:
            os.unlink(path)
        except OSError:
            pass
    return result
