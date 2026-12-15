"""Flowsint enricher: hashed evidence capture of a Website (T182).

Input: a Website node. Output: a Document evidence bundle —
self-contained HTML snapshot + full-page screenshot, both
SHA-256 hashed at capture time — linked to the Website with
HAS_RECORD (the house subject→Document convention). This is
Mat's court-defensible capture: the recorded hashes prove
the archived bytes are the bytes captured, and any later
mismatch is detectable.

Capture runs host-side via ``/trigger-evidence-capture``
(evidence_capture.py, real Chrome CDP; same-origin assets
inlined SingleFile-style, cross-origin assets left absolute
and counted). Artifacts stay on the Kali host under the case
evidence dir and are served through the signed
``/api/media/evidence/...`` route (HMAC over the path, same
pattern as imagery; HTML served sandboxed).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from typing import Any, Dict, List, Optional, Union

from flowsint_core.core.enricher_base import Enricher
from flowsint_core.core.logger import Logger
from flowsint_types import Document, Website

from flowsint_enrichers.osint_common import (
    attach_record_url,
    host_api_post,
    provenance,
    stamp,
)
from flowsint_enrichers.registry import flowsint_enricher
from flowsint_enrichers.report_builder import normalize_graph

API_PATH = "/trigger-evidence-capture"
SOURCE = "evidence_capture"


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


def evidence_signature(sketch_id: str, node_uuid: str, filename: str) -> str:
    """HMAC signature for one evidence media URL (mirrors the API).

    Raises:
        RuntimeError: When AUTH_SECRET is unset or empty
            (fail closed; see :func:`_require_auth_secret`).
    """
    secret = _require_auth_secret()
    message = f"evidence/{sketch_id}/{node_uuid}/{filename}"
    return hmac.new(
        secret.encode(), message.encode(), hashlib.sha256
    ).hexdigest()[:32]


def evidence_url(sketch_id: str, node_uuid: str, filename: str) -> str:
    """Signed, browser-loadable URL for one evidence artifact."""
    base = os.environ.get(
        "FLOWSINT_PUBLIC_API_URL", "http://localhost:5001"
    ).rstrip("/")
    sig = evidence_signature(sketch_id, node_uuid, filename)
    return (
        f"{base}/api/media/evidence/{sketch_id}/{node_uuid}/"
        f"{filename}?sig={sig}"
    )


@flowsint_enricher
class WebsiteToEvidenceEnricher(Enricher):
    """[Evidence] Hashed HTML + screenshot capture of a web page."""

    InputType = Website
    OutputType = Document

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
                "name": "url",
                "type": "string",
                "description": "URL override (blank = Website node URL)",
                "required": False,
                "default": "",
            }
        ]

    @classmethod
    def name(cls) -> str:
        return "website_to_evidence"

    @classmethod
    def category(cls) -> str:
        return "Website"

    @classmethod
    def key(cls) -> str:
        return "url"

    def preprocess(
        self, data: Union[List[str], List[dict], List[InputType]]
    ) -> List[InputType]:
        """Keep websites carrying an http(s) URL."""
        if not isinstance(data, list):
            raise ValueError(f"Expected list input, got {type(data).__name__}")
        cleaned: List[InputType] = []
        for item in data:
            if isinstance(item, Website):
                cleaned.append(item)
            elif isinstance(item, dict) and item.get("url"):
                cleaned.append(Website(**item))
            elif isinstance(item, str) and item.strip().startswith("http"):
                cleaned.append(Website(url=item.strip()))
        if not cleaned:
            Logger.error(
                self.sketch_id,
                {"message": "[Evidence] The input type did not match."},
            )
        return cleaned

    def _node_uuid(self, site: Website) -> str:
        """Graph uuid of the Website node (storage path segment)."""
        if not self._graph_service:
            return ""
        try:
            graph = self._graph_service.get_sketch_graph()
            nodes, _edges = normalize_graph(graph)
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
            target = str(site.url).rstrip("/").lower()
            for node in nodes:
                if "website" not in node["type"]:
                    continue
                node_url = str(
                    node["props"].get("url") or ""
                ).rstrip("/").lower()
                if node_url == target:
                    return str(
                        uuid_by_id.get(str(node["id"]), "")
                        or node["props"].get("uuid")
                        or ""
                    )
        except Exception as exc:  # noqa: BLE001
            Logger.error(
                self.sketch_id,
                {"message": f"[Evidence] graph read failed: {exc}"},
            )
        return ""

    def _build_document(
        self, site: Website, node_uuid: str, result: Dict[str, Any]
    ) -> Document:
        """Build the evidence Document from a host capture result."""
        title = str(result.get("title") or "").strip()
        doc = Document(
            title=f"Evidence capture: {title or site.url}",
            description=json.dumps({
                "url": result.get("url"),
                "final_url": result.get("final_url"),
                "redirect_chain": result.get("redirect_chain"),
                "http_status": result.get("http_status"),
                "title": title,
                "captured_at": result.get("captured_at"),
                "sha256_html": result.get("sha256_html"),
                "sha256_screenshot": result.get("sha256_screenshot"),
                "html_bytes": result.get("html_bytes"),
                "screenshot_bytes": result.get("screenshot_bytes"),
                "inline_stats": result.get("inline_stats"),
                "capture_method": result.get("capture_method"),
                "note": (
                    "Hashes cover the exact stored bytes; recompute "
                    "SHA-256 over the artifacts to verify integrity."
                ),
            }, indent=1, default=str)[:8000],
            doc_type="evidence_capture",
            file_size=result.get("html_bytes"),
            created_date=result.get("captured_at"),
            author="evidence-capture",
            hash_sha256=result.get("sha256_html"),
            source_url=result.get("final_url") or str(site.url),
            location=result.get("html_file"),
        )
        doc.sha256_html = result.get("sha256_html")
        doc.sha256_screenshot = result.get("sha256_screenshot")
        doc.captured_at = result.get("captured_at")
        doc.final_url = result.get("final_url")
        doc.http_status = result.get("http_status")
        doc.html_bytes = result.get("html_bytes")
        doc.screenshot_bytes = result.get("screenshot_bytes")
        doc.screenshot_path = result.get("screenshot_file")
        stats = result.get("inline_stats") or {}
        doc.assets_inlined = stats.get("inlined")
        doc.assets_cross_origin = stats.get("skipped_cross_origin")
        if node_uuid and result.get("html_filename"):
            doc.html_media_url = evidence_url(
                self.sketch_id, node_uuid, result["html_filename"]
            )
        if node_uuid and result.get("screenshot_filename"):
            doc.screenshot_media_url = evidence_url(
                self.sketch_id, node_uuid, result["screenshot_filename"]
            )
            doc.nodeImage = doc.screenshot_media_url
        return stamp(doc, source=SOURCE)

    async def scan(self, data: List[InputType]) -> List[OutputType]:
        """Capture each Website as a hashed evidence bundle.

        Raises:
            RuntimeError: When AUTH_SECRET is unset -- checked
                before any host capture so a misconfigured
                Celery env fails fast instead of capturing
                evidence it cannot sign URLs for.
        """
        _require_auth_secret()
        override = str(self.params.get("url") or "").strip()
        enriched: List[OutputType] = []
        self._extracted_data = []
        failures: List[str] = []
        for site in data:
            url = override or str(site.url)
            if not url.startswith(("http://", "https://")):
                failures.append(f"{url}: not an http(s) URL")
                continue
            node_uuid = self._node_uuid(site)
            if not node_uuid:
                # Fresh input with no graph node yet: stable
                # label-derived storage key.
                node_uuid = "label-" + "".join(
                    ch if ch.isalnum() else "-" for ch in url.lower()
                ).strip("-")[:80]
            Logger.info(
                self.sketch_id,
                {"message": f"[Evidence] Capturing {url}..."},
            )
            status, result = host_api_post(API_PATH, {
                "url": url,
                "sketch_id": self.sketch_id,
                "node_uuid": node_uuid,
            }, timeout=600)
            if status != 200 or result.get("status") != "success":
                reason = result.get("error") or f"host status {status}"
                failures.append(f"{url}: {reason}")
                Logger.error(
                    self.sketch_id,
                    {"message": f"[Evidence] {url}: {reason}"},
                )
                continue
            doc = self._build_document(site, node_uuid, result)
            if result.get("title") and not site.title:
                site.title = result["title"]
            status_code = result.get("http_status")
            if isinstance(status_code, int):
                site.active = 200 <= status_code < 400
            stamp(site, source=SOURCE)
            self._extracted_data.append({"website": site, "document": doc})
            enriched.append(doc)
            Logger.info(
                self.sketch_id,
                {"message": (
                    f"[Evidence] {url}: html {result.get('html_bytes')} "
                    f"bytes sha256 {str(result.get('sha256_html'))[:12]}…, "
                    f"screenshot {result.get('screenshot_bytes')} bytes"
                )},
            )
        if failures:
            self._job_outcome = {
                "status": "incomplete",
                "reason": "evidence capture incomplete: " + "; ".join(failures),
                "sources_checked": ["evidence_capture"],
                "sources_unchecked": [],
                "suggested_prerequisites": [],
            }
        return enriched

    def postprocess(
        self, results: List[OutputType], original_input: List[InputType]
    ) -> List[OutputType]:
        """Write the evidence Document + HAS_RECORD edge."""
        if not self._graph_service:
            return results
        for extraction in self._extracted_data:
            site = extraction["website"]
            attach_record_url(
                site,
                getattr(extraction["document"], "final_url", None)
                or getattr(site, "url", None),
                enricher="website_to_evidence", source=SOURCE,
            )
            self.create_node(site)
            self.create_node(extraction["document"])
            self.create_relationship(
                site, extraction["document"], "HAS_RECORD",
                properties=provenance(SOURCE),
            )
        return results
