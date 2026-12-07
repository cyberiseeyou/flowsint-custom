"""Media routes: serve locally captured case imagery and evidence.

Mounted under /api/media. The imagery enricher stores Google
Maps captures on the Kali host (case data dir, bind-mounted
read-only into the API container at FLOWSINT_MEDIA_ROOT) and
records a signed URL on each Image node; the evidence
enricher does the same for hashed page captures (HTML +
screenshot). Browsers load those URLs through plain <img>
tags, which cannot carry the API's Authorization header, so
access is capability-based: the URL carries an HMAC signature
over the file path, keyed with AUTH_SECRET (the same secret
the Celery worker uses to mint it). A valid signature or a
normal authenticated session both authorize the read;
anything else is rejected.

Paths are strictly shaped — sketch id, node uuid, and an
artifact filename — and resolved under the media root with a
containment check, so traversal outside the case trees is
impossible. Captured HTML is served with a sandbox CSP so
archived scripts stay inert.
"""
import hashlib
import hmac
import os
import re
from pathlib import Path
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse

from flowsint_core.core.models import Profile

from app.api.deps import get_current_user_optional

router = APIRouter()

MEDIA_ROOT = Path(os.environ.get("FLOWSINT_MEDIA_ROOT", "/app/media"))
_FILENAME_RE = re.compile(
    r"^(satellite|map|streetview|birdseye|historic_satellite)"
    r"-[a-f0-9]{12}\.png$"
)
_EVIDENCE_FILENAME_RE = re.compile(
    r"^(page-[a-f0-9]{12}\.html|screenshot-[a-f0-9]{12}\.png)$"
)
_LOCATION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,120}$")


def media_signature(sketch_id: str, location_uuid: str, filename: str) -> str:
    """HMAC signature for one imagery path (mirrors the enricher).

    Args:
        sketch_id: Owning sketch id.
        location_uuid: Location node uuid (or storage key).
        filename: Imagery filename.

    Returns:
        Truncated HMAC-SHA256 hex keyed with AUTH_SECRET.
    """
    secret = os.environ.get("AUTH_SECRET", "")
    message = f"imagery/{sketch_id}/{location_uuid}/{filename}"
    return hmac.new(
        secret.encode(), message.encode(), hashlib.sha256
    ).hexdigest()[:32]


@router.get("/imagery/{sketch_id}/{location_uuid}/{filename}")
def get_imagery(
    sketch_id: UUID,
    location_uuid: str,
    filename: str,
    sig: Optional[str] = Query(None),
    current_user: Optional[Profile] = Depends(get_current_user_optional),
):
    """Serve one captured imagery PNG (signed URL or session)."""
    if not _FILENAME_RE.match(filename) or not _LOCATION_RE.match(
        location_uuid
    ):
        raise HTTPException(status_code=404, detail="not found")
    expected = media_signature(str(sketch_id), location_uuid, filename)
    signed = bool(sig) and hmac.compare_digest(sig.strip(), expected)
    if not signed and current_user is None:
        raise HTTPException(status_code=401, detail="unauthorized")
    root = (MEDIA_ROOT / "imagery").resolve()
    path = (root / str(sketch_id) / location_uuid / filename).resolve()
    if root not in path.parents or not path.is_file():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(
        path,
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=86400"},
    )


def evidence_signature(sketch_id: str, node_uuid: str, filename: str) -> str:
    """HMAC signature for one evidence path (mirrors the enricher).

    Args:
        sketch_id: Owning sketch id.
        node_uuid: Source node uuid (or storage key).
        filename: Evidence filename (page-*.html / screenshot-*.png).

    Returns:
        Truncated HMAC-SHA256 hex keyed with AUTH_SECRET.
    """
    secret = os.environ.get("AUTH_SECRET", "")
    message = f"evidence/{sketch_id}/{node_uuid}/{filename}"
    return hmac.new(
        secret.encode(), message.encode(), hashlib.sha256
    ).hexdigest()[:32]


@router.get("/evidence/{sketch_id}/{node_uuid}/{filename}")
def get_evidence(
    sketch_id: UUID,
    node_uuid: str,
    filename: str,
    sig: Optional[str] = Query(None),
    current_user: Optional[Profile] = Depends(get_current_user_optional),
):
    """Serve one evidence artifact (signed URL or session).

    Captured HTML is served sandboxed (scripts inert) so a
    hostile archived page cannot run in the investigator's
    browser; the bytes on disk are untouched, preserving the
    recorded SHA-256.
    """
    if not _EVIDENCE_FILENAME_RE.match(filename) or not _LOCATION_RE.match(
        node_uuid
    ):
        raise HTTPException(status_code=404, detail="not found")
    expected = evidence_signature(str(sketch_id), node_uuid, filename)
    signed = bool(sig) and hmac.compare_digest(sig.strip(), expected)
    if not signed and current_user is None:
        raise HTTPException(status_code=401, detail="unauthorized")
    root = (MEDIA_ROOT / "evidence").resolve()
    path = (root / str(sketch_id) / node_uuid / filename).resolve()
    if root not in path.parents or not path.is_file():
        raise HTTPException(status_code=404, detail="not found")
    is_html = filename.endswith(".html")
    headers = {"Cache-Control": "private, max-age=86400"}
    if is_html:
        headers["Content-Security-Policy"] = "sandbox"
        headers["X-Content-Type-Options"] = "nosniff"
    return FileResponse(
        path,
        media_type="text/html" if is_html else "image/png",
        headers=headers,
    )
