"""Image entity type: a collected photograph or picture.

First-class image nodes replace the old pattern of burying photo
inventories inside "Photo Collection" Documents. Each unique photo
(perceptual-hash deduped by the host photo collector) becomes one
Image node linked to its subject with HAS_IMAGE, carrying the
remote URL, the local stored copy, dimensions, EXIF summary, and
duplicate provenance.

Node identity note: graph writes MERGE on (nodeType, nodeLabel) per
sketch, so ``compute_label`` folds the perceptual hash into the
label. The same photo re-collected later maps to the same node,
while distinct photos of one person stay distinct nodes.
"""
from __future__ import annotations

import re
from typing import Optional
from urllib.parse import urlparse

from pydantic import Field, model_validator

try:
    from .flowsint_base import FlowsintType
except ImportError:  # pragma: no cover - alternate upstream layout
    from .base import FlowsintType  # type: ignore[no-redef]

try:
    from .registry import flowsint_type
except ImportError:  # pragma: no cover - registration fallback
    def flowsint_type(cls):  # type: ignore[no-redef]
        """Identity fallback when the registry module is absent.

        The type remains usable through ``TYPE_TO_MODEL`` once the
        package ``__init__`` imports it; auto-discovery registration
        is skipped rather than failing the import.
        """
        return cls


_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tiff", ".svg")
_URL_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)


def _url_tail(url: str) -> str:
    """Return the final path segment of a URL, or "" when absent.

    Args:
        url: Image URL to inspect.

    Returns:
        The last non-empty path segment (usually the filename).
    """
    try:
        path = urlparse(url or "").path or ""
    except ValueError:
        return ""
    segments = [seg for seg in path.split("/") if seg]
    return segments[-1] if segments else ""


@flowsint_type
class Image(FlowsintType):
    """A collected image (photograph, avatar, memorial photo)."""

    url: str = Field(
        ...,
        description="Canonical image URL",
        title="URL",
        json_schema_extra={"primary": True},
    )
    source_url: Optional[str] = Field(
        None, description="URL the image was retrieved from", title="Source URL"
    )
    local_path: Optional[str] = Field(
        None, description="Path of the stored local copy", title="Local Path"
    )
    phash: Optional[str] = Field(
        None, description="Perceptual hash (dHash hex)", title="Perceptual Hash"
    )
    width: Optional[int] = Field(None, description="Width in pixels", title="Width")
    height: Optional[int] = Field(
        None, description="Height in pixels", title="Height"
    )
    format: Optional[str] = Field(
        None, description="Image format (jpeg, png, ...)", title="Format"
    )
    file_size: Optional[int] = Field(
        None, description="File size in bytes", title="File Size"
    )
    exif: Optional[str] = Field(
        None, description="EXIF summary as a JSON string", title="EXIF"
    )
    source: Optional[str] = Field(
        None,
        description="Where the image came from (gravatar, github, memorial, social, ...)",
        title="Source",
    )
    duplicate_count: Optional[int] = Field(
        None,
        description="How many duplicate URLs collapsed into this image",
        title="Duplicate Count",
    )
    duplicate_urls: Optional[str] = Field(
        None,
        description="Duplicate source URLs as a JSON string list",
        title="Duplicate URLs",
    )
    description: Optional[str] = Field(
        None, description="Human-readable description", title="Description"
    )

    @model_validator(mode="after")
    def compute_label(self) -> "Image":
        """Derive a stable, unique nodeLabel.

        The label prefers the description, falls back to the URL
        filename, and appends a short perceptual-hash suffix when a
        hash is known so distinct photos never share a label (graph
        writes MERGE on nodeLabel).
        """
        base = (self.description or "").strip() or _url_tail(self.url) or "Image"
        if self.phash:
            suffix = f"[{self.phash[:8]}]"
            if not base.endswith(suffix):
                base = f"{base} {suffix}"
        self.nodeLabel = base
        return self

    @classmethod
    def from_string(cls, line: str) -> "Image":
        """Build an Image from a raw URL string.

        Args:
            line: Image URL text.

        Returns:
            Image instance with ``url`` and ``source_url`` set.
        """
        url = (line or "").strip()
        return cls(url=url, source_url=url or None)

    @classmethod
    def detect(cls, line: str) -> bool:
        """Detect an image URL from a single line of text.

        Matches http(s) URLs whose path ends in a known image
        extension, and Gravatar avatar URLs (extensionless).

        Args:
            line: Candidate text.

        Returns:
            True when the line looks like an image URL.
        """
        text = (line or "").strip()
        if not _URL_RE.match(text):
            return False
        lowered = text.lower()
        if "gravatar.com/avatar/" in lowered:
            return True
        path = urlparse(text).path.lower()
        return path.endswith(_IMAGE_EXTENSIONS)
