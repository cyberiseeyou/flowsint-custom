#!/usr/bin/env python3
"""Download and extract MyCase case documents — Kali-local, no bridge.

The public MyCase portal returns each event's documents in the case
summary (``Events[].EventDocuments[]``) with a ``DownUrl``. The
portal marks them ``CanDown=false`` for public users, but hitting the
``DownUrl`` directly returns the PDF anyway (verified 2026-11-25 on
case 84D05-2101-SC-000260: HTTP 200, application/pdf, 131 KB, no
session cookies needed — a plain httpx GET with document-fetch
headers is enough). This module does what the Manjaro bridge tool
used to do, in-process on Kali: download each document and extract
its text with pdfplumber.

Public API:
    extract_case_documents(summary) -> list[dict]
        Each record: filename, name, event_date, page_count,
        extracted_text, status ("ok" / "failed" / "skipped"),
        detail (failure reason, if any). Documents with no
        extractable text are kept with status "failed", never
        silently dropped — the caller decides what to do with them.
"""

from __future__ import annotations

import io
import logging
from typing import Any

_log = logging.getLogger(__name__)

MYCASE_BASE_URL = "https://public.courts.in.gov/mycase"

# Headers for fetching a document (binary) — a navigation fetch, not
# the XHR markers the JSON endpoints use. Copied from the bridge
# tool's _DOC_HEADERS; verified working against the portal.
_DOC_HEADERS = {
    "accept": "application/pdf,application/octet-stream,*/*",
    "sec-fetch-dest": "document",
    "sec-fetch-mode": "navigate",
    "sec-fetch-site": "same-origin",
    "sec-fetch-user": "?1",
    "user-agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36"
    ),
    "referer": "https://public.courts.in.gov/mycase/",
}

# A document is only worth the LLM's time if it has real text.
_MIN_TEXT_CHARS = 20


def _looks_like_pdf(content: bytes) -> bool:
    """True when the first kilobyte carries a PDF magic header."""
    return b"%PDF-" in content[:1024]


def extract_case_documents(
    summary: dict[str, Any],
    *,
    timeout: float = 60.0,
    request_delay: float = 1.0,
) -> list[dict[str, Any]]:
    """Download every EventDocuments[] attachment and extract text.

    Args:
        summary: The raw case-summary JSON from the MyCaseIndiana
            library (``case["summary"]``), carrying ``Events``.
        timeout: Per-download HTTP timeout in seconds.
        request_delay: Seconds to pause between downloads, so the
            portal is not hammered when a case has many documents.

    Returns:
        One record per event document. Records carry ``filename``,
        ``name``, ``event_date``, ``page_count``, ``extracted_text``
        (empty when extraction failed), ``status`` and ``detail``.
    """
    import time

    import httpx

    try:
        import pdfplumber
    except ImportError:
        _log.warning("pdfplumber not installed — document extraction disabled.")
        return []

    doc_jobs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for event in summary.get("Events") or []:
        for doc in event.get("EventDocuments") or []:
            doc_jobs.append((event, doc))

    records: list[dict[str, Any]] = []
    for i, (event, doc) in enumerate(doc_jobs):
        down_url = doc.get("DownUrl")
        filename = doc.get("Filename") or doc.get("Name") or "document"
        name = doc.get("Name") or filename
        base_record: dict[str, Any] = {
            "case_number": summary.get("CaseNumber", ""),
            "document_name": name,
            "filename": str(filename),
            "event_date": event.get("EventDate"),
            "event_key": event.get("EventKey"),
            "document_id": doc.get("DocumentID"),
            "page_count": doc.get("PageCount"),
            "status": "failed",
            "detail": None,
            "extracted_text": "",
        }
        if not down_url:
            base_record.update(
                status="skipped", detail="missing DownUrl"
            )
            _log.warning("Document missing DownUrl, skipping: %r", name)
            records.append(base_record)
            continue
        full_url = (
            down_url
            if down_url.startswith("http")
            else f"{MYCASE_BASE_URL}{down_url}"
        )
        try:
            with httpx.Client(
                headers=_DOC_HEADERS, timeout=timeout, follow_redirects=True
            ) as client:
                resp = client.get(full_url)
                resp.raise_for_status()
        except httpx.RequestError as exc:
            base_record["detail"] = str(exc)
            _log.error("Failed to download document %r: %s", name, exc)
            records.append(base_record)
            if i < len(doc_jobs) - 1:
                time.sleep(request_delay)
            continue
        content = resp.content
        if not _looks_like_pdf(content):
            preview = content[:2000].decode("utf-8", errors="replace")
            base_record.update(
                detail=(
                    "non-PDF response "
                    f"(Content-Type={resp.headers.get('Content-Type')!r})"
                ),
                extracted_text=preview,
            )
            _log.error(
                "Document %r did not return a PDF (Content-Type=%r).",
                name,
                resp.headers.get("Content-Type"),
            )
            records.append(base_record)
            if i < len(doc_jobs) - 1:
                time.sleep(request_delay)
            continue
        try:
            with pdfplumber.open(io.BytesIO(content)) as pdf:
                text = "\n".join(
                    page.extract_text() or "" for page in pdf.pages
                ).strip()
                base_record["page_count"] = len(pdf.pages)
                base_record["extracted_text"] = text
                if len(text) < _MIN_TEXT_CHARS:
                    base_record.update(
                        status="failed",
                        detail=f"only {len(text)} chars extracted",
                    )
                else:
                    base_record.update(
                        status="ok",
                        detail=f"extracted {len(pdf.pages)} pages",
                    )
                _log.info(
                    "Extracted text from %r (%d pages, %d chars)",
                    name,
                    len(pdf.pages),
                    len(text),
                )
        except Exception as exc:  # noqa: BLE001
            base_record["detail"] = f"pdfplumber failed: {exc}"
            _log.error("Failed to extract text from %r: %s", name, exc)
        records.append(base_record)
        if i < len(doc_jobs) - 1:
            time.sleep(request_delay)
    return records
