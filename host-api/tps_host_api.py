"""OSINT host API for the Flowsint enrichers (Kali-local).

Exposes the bridge-style POST contracts the Flowsint enrichers call, but
runs entirely on the Kali box (no Manjaro bridge). The enricher containers
reach this service at ``http://host.docker.internal:8000``.

Endpoints:
    GET  /health                  -> {"status": "ok"}
    POST /trigger-tps             -> person lookup (TPS, via tps.py)
    POST /trigger-tps-phone       -> reverse phone lookup (TPS, via tps.py)
    POST /trigger-tps-email       -> reverse email lookup (TPS, via tps.py)
    POST /trigger-tps-address     -> reverse address lookup (TPS, via tps.py)
    POST /trigger-mycase          -> Indiana MyCase search (MyCaseIndiana lib)
    POST /trigger-imll            -> Indiana marriage licenses (mlpl.py)
    POST /trigger-sherlock        -> username search (Sherlock, ~400 sites)
    POST /trigger-holehe          -> email registration check (Holehe, ~120 sites)
    POST /trigger-maigret         -> username search (Maigret, 3000+ sites)
    POST /trigger-tookie          -> username search (Tookie-OSINT, ~400 sites)
    POST /trigger-phoneinfoga     -> phone metadata (PhoneInfoga local scanner)
    POST /trigger-blackbird       -> username/email search (Blackbird, 600+ sites)
    POST /trigger-ftn             -> person search (FamilyTreeNow, structured)
    POST /trigger-findagrave      -> Find a Grave memorial + family (findagrave.py)
    POST /trigger-phone-validate  -> phone validation (phone_tools.py)
    POST /trigger-cnam            -> CNAM caller-ID name (cnam_tools.py)
    POST /trigger-oldphonebook    -> historic landline holders (oldphonebook.py)
    POST /trigger-phone-variants  -> phone format-variant search (phone_tools.py)
    POST /trigger-obituary-parse  -> obituary survivor parsing (obituary_parser.py)
    POST /trigger-behindtheemail  -> reverse email profile (behindtheemail.py)
    POST /trigger-zehef           -> email profile aggregation (zehef.py)
    POST /trigger-whatsmyname     -> username search (whatsmyname.py)
    POST /trigger-thatsthem       -> people search (thatsthem.py)
    POST /trigger-fastpeoplesearch -> people search (fastpeoplesearch.py)
    POST /trigger-registries      -> gift registries (registries.py)
    POST /trigger-judyrecords     -> court cases (judyrecords.py)
    POST /trigger-photo-collect   -> photo download/hash/dedupe (photo_collector.py)
    POST /trigger-maps-imagery    -> Maps satellite/map/Street View capture (maps_imagery.py)
    POST /trigger-historic-imagery -> Esri Wayback historic satellite (maps_imagery.py)
    POST /trigger-yandex-reverse  -> Yandex reverse image search (yandex_reverse.py)
    POST /trigger-evidence-capture -> hashed page evidence capture (evidence_capture.py)
    POST /trigger-anywho          -> people search (anywho.py)
    POST /trigger-idcrawl         -> people/username search (idcrawl.py)
    POST /trigger-nuwber          -> people search (nuwber.py)
    POST /trigger-deepfind        -> username presence sweep (deepfind.py)
    POST /trigger-social-profile  -> TikTok/Instagram/X profile (social_profiles.py)
    POST /trigger-bluesky         -> Bluesky profile (social_profiles.py)
    POST /trigger-legacy          -> obituary search + parse (legacy.py)
    POST /trigger-github-emails   -> GitHub published emails (github_emails.py)
    POST /trigger-email-permutations -> email permutations (email_permutations.py)
    POST /trigger-xposedornot     -> breach search (xposedornot.py)
    POST /trigger-hibp            -> HIBP unifiedsearch (hibp.py)
    POST /trigger-socialscan      -> availability checks (socialscan.py)
    POST /trigger-dorks           -> search-engine dorks (dork_runner.py)
    POST /trigger-records-directory -> records routes (records_directory.py)
    POST /trigger-reverse-image   -> Lens/Yandex/TinEye (reverse_image.py)
    POST /trigger-exif            -> file metadata (exif_tools.py)
    POST /trigger-beacon-name     -> Beacon parcel search by owner name
    POST /trigger-beacon-address  -> Beacon parcel search by property address
    POST /trigger-merge           -> entity resolution: merge duplicate
                                     Individual nodes in a sketch
                                     (deterministic scoring + FLM review;
                                     never deletes nodes)

Request/response shapes match what the Flowsint enrichers read:
  * /trigger-tps returns {"match_found", "match_status", "person",
    "candidates", "verification", "detail_url", "error"} where
    ``person`` is the TPS person dict, populated only for a
    verified selection (person-verification gate: name agreement
    + corroboration; otherwise match_status is
    "selection_required" and "verification" carries the verdicts).
    The phone/email endpoints return {"match_found",
    "match_status", "person", "detail_url", "error"}. The address
    endpoint returns {"match_found", "match_status",
    "residents": [...], "property": {...}, "error"} instead.
  * /trigger-mycase returns {"processed": [{"case_number", "status", ...}]}
  * /trigger-imll returns {"records": [{"license_number", "license_id",
    "marriage_date", "issuing_county", "applicant_1", "applicant_2", ...}]}
  * /trigger-sherlock / /trigger-maigret / /trigger-tookie return
    {"found": [{"site", "url", ...}], "count": int, "error": str|None}
  * /trigger-holehe returns {"registered": [{"site"}], "count": int,
    "error": str|None}
  * /trigger-phoneinfoga returns {"phone", "country", "e164", "local",
    "international", "error": str|None}
  * /trigger-blackbird returns {"found": [{"site", "url", "category",
    "metadata"}], "count": int, "error": str|None}
  * /trigger-ftn returns {"status", "search_url", "candidates": [...],
    "selected": {...}, "person": {...structured profile...},
    "verification": {...}, "error": str|None}; status
    "no_verified_match" means candidates existed but none passed
    the person-verification gate.
  * People-search endpoints (/trigger-anywho, /trigger-thatsthem,
    /trigger-idcrawl, /trigger-nuwber) accept an optional
    "subject_facts" dict (known names/aliases, birth year, age,
    cities/states/streets, phones/emails/partials, relative
    names) and return a "verification" block; "chosen" is set
    only for a verified, unambiguous candidate.
  * /trigger-beacon-name and /trigger-beacon-address return {"status",
    "parcels": [...], "parcel": {...full parcel report...}, "error": str|None}
    where "parcel" carries parcel_id, address, legal_description, acreage,
    class, taxing_district, owner {name, mailing_address}, dwelling {...},
    transfers [...], valuation {years, land, improvements, total}.

Runs under ``xvfb-run`` (headful Chrome for TPS, same as the Maltego
service) and binds 0.0.0.0 so Docker containers can reach it via
host.docker.internal. Intended for Mat's private tailnet/LAN only;
every POST requires TPS_HOST_API_TOKEN; GET /health is public.
"""

import json
import logging
import os
import re
import subprocess
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from contextlib import contextmanager, nullcontext
from threading import BoundedSemaphore, Lock as _ThreadLock
import hmac
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from tps import TruePeopleSearch

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("osint_host_api")

HOST = os.environ.get("TPS_HOST_API_HOST", "0.0.0.0")
PORT = int(os.environ.get("TPS_HOST_API_PORT", "8000"))
HOST_API_TOKEN = os.environ.get("TPS_HOST_API_TOKEN", "").strip()
MAX_REQUEST_BYTES = int(os.environ.get("TPS_HOST_API_MAX_REQUEST_BYTES", "1048576"))
# Bound concurrent requests and serialize browser-backed work that shares a
# persistent Chrome profile/CDP endpoint.
_REQUEST_SLOTS = BoundedSemaphore(int(os.environ.get("TPS_HOST_API_MAX_CONCURRENT", "4")))
_BROWSER_LOCK = BoundedSemaphore(1)
_BROWSER_ENDPOINTS = {
    "/trigger-tps", "/trigger-tps-phone", "/trigger-tps-email",
    "/trigger-tps-address", "/trigger-ftn", "/trigger-beacon-name",
    "/trigger-beacon-address", "/trigger-mycase", "/trigger-mycase-case",
    "/trigger-mycase-docs", "/trigger-imll", "/trigger-blackbird",
    "/trigger-findagrave", "/trigger-phone-variants",
    "/trigger-behindtheemail", "/trigger-thatsthem", "/trigger-photo-collect",
    "/trigger-anywho", "/trigger-idcrawl", "/trigger-nuwber",
    "/trigger-deepfind", "/trigger-social-profile", "/trigger-legacy",
    "/trigger-hibp", "/trigger-dorks", "/trigger-reverse-image",
    "/trigger-maps-imagery", "/trigger-yandex-reverse",
    "/trigger-evidence-capture", "/trigger-fastpeoplesearch",
    "/trigger-registries", "/trigger-judyrecords",
}

# Source-network restriction: only loopback, Docker bridge networks, and
# the tailnet (CGNAT range) may reach the API by default, even though the
# socket binds 0.0.0.0 so Docker containers can connect via the host
# gateway. Override with TPS_HOST_API_ALLOW (comma-separated CIDRs).
import ipaddress as _ipaddress

_ALLOW_NETWORKS = []
for _cidr in os.environ.get(
    "TPS_HOST_API_ALLOW", "127.0.0.0/8,172.16.0.0/12,100.64.0.0/10"
).split(","):
    _cidr = _cidr.strip()
    if _cidr:
        try:
            _ALLOW_NETWORKS.append(_ipaddress.ip_network(_cidr, strict=False))
        except ValueError:
            logger.warning("ignoring invalid TPS_HOST_API_ALLOW entry: %s", _cidr)


def _source_allowed(address: str) -> bool:
    """Return True when the client address is inside an allowed network."""
    try:
        ip = _ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in network for network in _ALLOW_NETWORKS)


# Per-source token-bucket rate limit. Browser work is already serialized;
# this bounds request floods from any single client.
_RATE_PER_MINUTE = max(1, int(os.environ.get("TPS_HOST_API_RATE_PER_MINUTE", "120")))
_RATE_BURST = max(1, int(os.environ.get("TPS_HOST_API_RATE_BURST", "30")))
_RATE_LOCK = _ThreadLock()
_RATE_BUCKETS: Dict[str, Any] = {}


def _rate_limited(address: str) -> bool:
    """Consume one token for ``address``; True when the bucket is empty."""
    now = time.monotonic()
    refill_per_second = _RATE_PER_MINUTE / 60.0
    with _RATE_LOCK:
        tokens, updated = _RATE_BUCKETS.get(address, (float(_RATE_BURST), now))
        tokens = min(float(_RATE_BURST), tokens + (now - updated) * refill_per_second)
        if tokens < 1.0:
            _RATE_BUCKETS[address] = (tokens, now)
            return True
        _RATE_BUCKETS[address] = (tokens - 1.0, now)
        return False


@contextmanager
def _browser_slot():
    """Serialize browser-backed jobs with a bounded wait.

    Raises TimeoutError when the queue does not drain in time so the
    handler can answer 503 instead of hanging the request forever.
    """
    if not _BROWSER_LOCK.acquire(timeout=240):
        raise TimeoutError("browser-backed job queue is busy")
    try:
        yield
    finally:
        _BROWSER_LOCK.release()


def _build_client() -> TruePeopleSearch:
    """Build the TPS client from env config (mirrors the Maltego service)."""
    capture_dir = Path(
        os.environ.get("TPS_CAPTURE_DIR", "~/.maltego/tps")
    ).expanduser()
    headless = os.environ.get("TPS_HEADLESS", "1") != "0"
    real_chrome = os.environ.get("TPS_REAL_CHROME", "1") != "0"
    save_html = os.environ.get("TPS_SAVE_HTML", "0") == "1"
    timeout_ms = int(os.environ.get("TPS_TIMEOUT_MS", "60000"))
    manual_wait = int(os.environ.get("TPS_MANUAL_WAIT", "120"))

    return TruePeopleSearch(
        capture_dir=capture_dir,
        headless=headless,
        real_chrome=real_chrome,
        timeout_ms=timeout_ms,
        manual_wait_seconds=manual_wait,
        save_html=save_html,
    )


def _run_lookup(
    first: str,
    last: str,
    city: str,
    state: str,
    age: Optional[int],
    subject_facts: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Run a TPS person lookup and return the bridge-shaped result dict.

    Auto-selection is gated by person verification: the result
    carries the ``verification`` audit block, and ``person`` is
    populated only for a verified selection.
    """
    name = f"{first} {last}".strip()
    location = ", ".join(p for p in (city.strip(), state.strip()) if p) or None

    client = _build_client()
    outcome = client.lookup(
        subject_name=name,
        citystatezip=location,
        query_age=age,
        auto_select_best=True,
        interactive=False,
        prompt_for_missing=False,
        display_candidates=False,
        list_only=False,
        subject_facts=subject_facts,
    )

    candidates = []
    for cand in outcome.candidates or []:
        candidates.append({
            "name": cand.name,
            "age": cand.age,
            "current_city": cand.current_city,
            "current_state": cand.current_state,
            "prior_locations": list(cand.prior_locations or []),
            "relatives_preview": list(cand.relatives_preview or []),
            "detail_url": cand.detail_url,
        })
    return {
        "match_found": bool(outcome.match_found),
        "match_status": outcome.match_status,
        "person": outcome.person or {},
        "candidates": candidates,
        "verification": outcome.verification,
        "detail_url": outcome.detail_url,
        "error": outcome.error,
    }


def _run_phone_lookup(phone: str) -> Dict[str, Any]:
    """Run a TPS reverse phone lookup (owner + all associated holders)."""
    client = _build_client()
    outcome = client.phone_lookup(phone, auto_select_best=True, list_only=False)
    person = getattr(outcome, "person", {}) or {}
    candidates = []
    for cand in getattr(outcome, "candidates", []) or []:
        candidates.append({
            "name": getattr(cand, "name", ""),
            "age": getattr(cand, "age", None),
            "current_city": getattr(cand, "current_city", None),
            "current_state": getattr(cand, "current_state", None),
            "prior_locations": list(getattr(cand, "prior_locations", []) or []),
            "relatives_preview": list(getattr(cand, "relatives_preview", []) or []),
            "detail_url": getattr(cand, "detail_url", ""),
        })
    return {
        "match_found": bool(getattr(outcome, "match_found", False)),
        "match_status": getattr(outcome, "match_status", "error"),
        "person": person,
        "candidates": candidates,
        "detail_url": getattr(outcome, "detail_url", None),
        "error": getattr(outcome, "error", None),
    }


def _run_email_lookup(email: str) -> Dict[str, Any]:
    """Run a TPS reverse email lookup."""
    client = _build_client()
    outcome = client.email_lookup(email, auto_select_best=True, list_only=False)
    person = getattr(outcome, "person", {}) or {}
    return {
        "match_found": bool(getattr(outcome, "match_found", False)),
        "match_status": getattr(outcome, "match_status", "error"),
        "person": person,
        "detail_url": getattr(outcome, "detail_url", None),
        "error": getattr(outcome, "error", None),
    }


def _run_address_lookup(address: str, citystatezip: Optional[str]) -> Dict[str, Any]:
    """Run a TPS reverse address lookup."""
    client = _build_client()
    outcome = client.address_lookup(address, citystatezip=citystatezip)
    residents = getattr(outcome, "residents", []) or []
    return {
        "match_found": bool(getattr(outcome, "ok", False)) and bool(residents),
        "match_status": "selected" if residents else "no_match",
        "residents": residents,
        "property": getattr(outcome, "property", {}) or {},
        "address_url": getattr(outcome, "address_url", None),
        "error": getattr(outcome, "error", None),
    }


def _format_charge(charge: Dict[str, Any]) -> str:
    """Format one MyCase charge the way the Maltego transform does."""
    desc = charge.get("OffenseDescription") or ""
    statute = charge.get("OffenseStatute") or ""
    degree = charge.get("OffenseDegree") or ""
    off_date = charge.get("OffenseDate") or ""
    arrest = charge.get("ArrestDate") or ""
    parts = []
    if desc:
        parts.append(desc)
    if statute:
        parts.append(f"({statute})")
    if degree:
        parts.append(f"[{degree}]")
    if off_date:
        parts.append(f"offense {off_date}")
    if arrest:
        parts.append(f"arrest {arrest}")
    orig_desc = charge.get("OrigOffenseDescription") or ""
    if orig_desc:
        parts.append(f"originally: {orig_desc}")
    return " ".join(parts)


def _run_mycase(first: str, last: str) -> Dict[str, Any]:
    """Search Indiana MyCase by party name via the MyCaseIndiana library.

    Returns {"processed": [...]} where each case carries the FULL record:
    case_number, status, court, filing_date, case_type, subtype,
    county_code, cross_refs, parties (names), charges (formatted strings),
    docket_events (count), docket_text (full docket), documents (metadata),
    detail_url. This matches what the Maltego MyCase transform extracts.
    """
    from mycase_indiana import (
        MyCaseClient,
        MyCaseSearchQuery,
        case_summary_to_text,
    )

    client = MyCaseClient()
    query = MyCaseSearchQuery(first=first, last=last, mode="ByParty")
    summaries = client.search_case_summaries(query)

    processed: List[Dict[str, Any]] = []
    for item in summaries or []:
        summary = item.get("summary") or {}
        row = item.get("search_row") or {}
        case_number = (
            row.get("CaseNumber")
            or summary.get("CaseNumber")
            or summary.get("case_number")
            or ""
        )
        if not case_number:
            continue
        events = summary.get("Events") or []
        if not isinstance(events, list):
            events = []
        parties = summary.get("Parties") or []
        if not isinstance(parties, list):
            parties = []
        charges = summary.get("Charges") or []
        if not isinstance(charges, list):
            charges = []
        docs: List[Dict[str, Any]] = []
        for ev in events:
            for doc in (ev.get("EventDocuments") or []):
                docs.append(
                    {
                        "name": doc.get("Name") or doc.get("DocumentName") or "",
                        "event_date": ev.get("EventDate") or "",
                        "document_id": doc.get("DocumentID") or doc.get("ID") or "",
                    }
                )
        cross_refs = summary.get("CrossRefs") or []
        if not isinstance(cross_refs, list):
            cross_refs = []
        docket_text = case_summary_to_text(
            summary, case_token=item.get("case_token")
        )
        processed.append(
            {
                "case_number": case_number,
                "status": row.get("CaseStatus") or summary.get("CaseStatus") or "",
                "status_date": summary.get("CaseStatusDate") or "",
                "court": row.get("Court") or summary.get("Court") or "",
                "filing_date": row.get("FileDate") or summary.get("FileDate") or "",
                "case_type": row.get("CaseType") or summary.get("CaseType") or "",
                "subtype": summary.get("CaseSubType") or "",
                "county_code": summary.get("CountyCode") or "",
                "cross_refs": cross_refs,
                "parties": [
                    p.get("Name") or "" for p in parties if p.get("Name")
                ],
                "party_details": [
                    {
                        "name": p.get("Name") or "",
                        "role": p.get("ExtConnCodeDesc") or "",
                        "warrants": p.get("ActiveWarrants") or 0,
                    }
                    for p in parties
                    if p.get("Name")
                ],
                "charges": [_format_charge(ch) for ch in charges],
                "docket_events": len(events),
                "docket_text": docket_text,
                "documents": docs,
                "detail_url": item.get("detail_url") or "",
            }
        )
    return {"processed": processed}


def _run_imll(first: str, last: str) -> Dict[str, Any]:
    """Search Indiana marriage licenses via mlpl.py.

    Returns {"records": [...]} matching the shape the Flowsint
    individual_to_imll enricher reads.
    """
    import mlpl

    records = mlpl.search_licenses(last, first, max_results=20)
    out: List[Dict[str, Any]] = []
    for rec in records or []:
        out.append(
            {
                "license_number": getattr(rec, "license_number", "") or "",
                "license_id": getattr(rec, "license_id", "") or "",
                "marriage_date": getattr(rec, "marriage_date", "") or "",
                "issuing_county": getattr(rec, "county", "") or "",
                "applicant_1": getattr(rec, "applicant1", "") or "",
                "applicant_2": getattr(rec, "applicant2", "") or "",
                "officiant": getattr(rec, "officiant", "") or "",
                # The other applicant (the subject's spouse), identified by
                # mlpl.record_spouse which understands the "LAST, FIRST"
                # name format. The enricher uses this instead of a naive
                # string comparison that misfires on that format.
                "spouse": mlpl.record_spouse(rec, last, first) or "",
                "book": getattr(rec, "book", "") or "",
                "page": getattr(rec, "page", "") or "",
                "detail_url": getattr(rec, "detail_url", "") or "",
            }
        )
    return {"records": out}


def _run_mycase_case(case_number: str) -> Dict[str, Any]:
    """Fetch the full MyCase summary + docket text for one case number.

    Returns {"case_number", "docket_text", "documents": [...]} where
    ``documents`` is metadata (name, event_date, document_id) for each
    event document. Used by the CourtCase LLM docket-summary enricher.
    """
    from mycase_indiana import (
        MyCaseClient,
        MyCaseSearchQuery,
        case_summary_to_text,
    )

    client = MyCaseClient()
    query = MyCaseSearchQuery(case_num=case_number, mode="ByCase")
    summaries = client.search_case_summaries(query)
    if not summaries:
        return {"case_number": case_number, "docket_text": "", "documents": [], "error": "case not found"}
    item = summaries[0]
    token = item.get("case_token") or ""
    summary = client.case_summary(token) if token else (item.get("summary") or {})
    docket_text = case_summary_to_text(summary, case_token=token)
    docs: List[Dict[str, Any]] = []
    events = summary.get("events") or summary.get("docket_events") or []
    for ev in events if isinstance(events, list) else []:
        for doc in (ev.get("documents") or ev.get("event_documents") or []):
            docs.append(
                {
                    "name": doc.get("name") or doc.get("document_name") or "",
                    "event_date": ev.get("event_date") or ev.get("date") or "",
                    "document_id": doc.get("document_id") or doc.get("id") or "",
                }
            )
    return {"case_number": case_number, "docket_text": docket_text, "documents": docs}


def _run_mycase_docs(case_number: str) -> Dict[str, Any]:
    """Download + extract text from a case's event documents (Kali-local).

    Returns {"case_number", "documents": [{filename, name, event_date,
    page_count, extracted_text, status}]}. Used by the CourtCase LLM
    document-summary enricher.
    """
    from mycase_indiana import MyCaseClient, MyCaseSearchQuery
    import mycase_docs

    client = MyCaseClient()
    query = MyCaseSearchQuery(case_num=case_number, mode="ByCase")
    summaries = client.search_case_summaries(query)
    if not summaries:
        return {"case_number": case_number, "documents": [], "error": "case not found"}
    item = summaries[0]
    token = item.get("case_token") or ""
    summary = client.case_summary(token) if token else (item.get("summary") or {})
    docs = mycase_docs.extract_case_documents(summary)
    return {"case_number": case_number, "documents": docs}


def _site_from_url(url: str) -> str:
    """Derive a human-readable site name from a profile URL."""
    try:
        host = urlparse(url).netloc.lower()
    except Exception:
        return url
    host = host[4:] if host.startswith("www.") else host
    return host


def _run_sherlock(username: str) -> Dict[str, Any]:
    """Search a username with Sherlock (~400 sites).

    Sherlock's --csv + --output writes one found profile URL per line.
    Returns {"found": [{"site", "url"}], "count", "error"}.
    """
    with tempfile.TemporaryDirectory(prefix="sherlock_") as tmp:
        out_path = str(Path(tmp) / "out")
        try:
            proc = subprocess.run(
                ["sherlock", "--csv", "--timeout", "10",
                 "--output", out_path, username],
                capture_output=True, text=True, timeout=180, cwd=tmp,
            )
        except subprocess.TimeoutExpired:
            return {"found": [], "count": 0, "error": "sherlock timed out"}
        except FileNotFoundError:
            return {"found": [], "count": 0, "error": "sherlock not installed"}
        found: List[Dict[str, str]] = []
        try:
            text = Path(out_path).read_text(errors="replace")
        except FileNotFoundError:
            text = ""
        for line in text.splitlines():
            url = line.strip()
            if url.startswith("http"):
                found.append({"site": _site_from_url(url), "url": url})
        if proc.returncode != 0 and not found:
            err = (proc.stderr or proc.stdout or "").strip()[-300:]
            return {"found": [], "count": 0, "error": err or "sherlock failed"}
        return {"found": found, "count": len(found), "error": None}


def _run_holehe(email: str) -> Dict[str, Any]:
    """Check an email with Holehe (~120 sites).

    Parses the "[+] site.com" lines from holehe's stdout. Returns
    {"registered": [{"site"}], "count", "error"}.
    """
    venv_py = str(Path(__file__).resolve().parent / ".venv-sdk" / "bin" / "holehe")
    try:
        proc = subprocess.run(
            [venv_py, "--only-used", "--no-color", email],
            capture_output=True, text=True, timeout=120,
        )
    except subprocess.TimeoutExpired:
        return {"registered": [], "count": 0, "error": "holehe timed out"}
    except FileNotFoundError:
        return {"registered": [], "count": 0, "error": "holehe not installed"}
    registered: List[Dict[str, str]] = []
    for line in (proc.stdout or "").splitlines():
        m = re.match(r"\[\+\]\s+(\S+)", line.strip())
        if m and "." in m.group(1):
            # Only domain-like names; the summary prints "[+] Email used"
            # style lines that are not sites.
            registered.append({"site": m.group(1)})
    if proc.returncode != 0 and not registered:
        err = (proc.stderr or proc.stdout or "").strip()[-300:]
        return {"registered": [], "count": 0, "error": err or "holehe failed"}
    return {"registered": registered, "count": len(registered), "error": None}


def _run_maigret(username: str) -> Dict[str, Any]:
    """Search a username with Maigret (3000+ sites).

    Maigret writes reports/report_<username>_simple.json in the working
    directory. Returns {"found": [{"site", "url", "ids"}], "count", "error"}.
    Only "Claimed" accounts are returned.
    """
    venv_py = str(Path(__file__).resolve().parent / ".venv-sdk" / "bin" / "maigret")
    with tempfile.TemporaryDirectory(prefix="maigret_") as tmp:
        try:
            proc = subprocess.run(
                [venv_py, "--json", "simple", "--no-autoupdate",
                 "--timeout", "10", username],
                capture_output=True, text=True, timeout=300, cwd=tmp,
            )
        except subprocess.TimeoutExpired:
            return {"found": [], "count": 0, "error": "maigret timed out"}
        except FileNotFoundError:
            return {"found": [], "count": 0, "error": "maigret not installed"}
        report = Path(tmp) / "reports" / f"report_{username}_simple.json"
        found: List[Dict[str, Any]] = []
        try:
            data = json.loads(report.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            data = {}
        for site_name, entry in (data or {}).items():
            status = (entry or {}).get("status") or {}
            if status.get("status") != "Claimed":
                continue
            ids = status.get("ids") or {}
            if not isinstance(ids, dict):
                ids = {}
            found.append({
                "site": site_name,
                "url": (entry or {}).get("url_user") or status.get("url") or "",
                "ids": {k: str(v) for k, v in ids.items() if v not in (None, "")},
            })
        if proc.returncode != 0 and not found:
            err = (proc.stderr or proc.stdout or "").strip()[-300:]
            return {"found": [], "count": 0, "error": err or "maigret failed"}
        return {"found": found, "count": len(found), "error": None}


def _run_tookie(username: str) -> Dict[str, Any]:
    """Search a username with Tookie-OSINT (~400 sites).

    Runs brib.py with -o json; it writes <username>.json in the working
    directory. Returns {"found": [{"site", "url"}], "count", "error"}.
    Only entries with found=true are returned.
    """
    project_dir = Path(__file__).resolve().parent
    venv_py = os.environ.get(
        "BLACKBIRD_PYTHON", str(project_dir / ".venv-sdk" / "bin" / "python")
    )
    brib_py = str(project_dir / "tookie-osint" / "brib.py")
    with tempfile.TemporaryDirectory(prefix="tookie_") as tmp:
        try:
            proc = subprocess.run(
                [venv_py, brib_py, "-u", username, "-o", "json", "-t", "10"],
                capture_output=True, text=True, timeout=180, cwd=tmp,
            )
        except subprocess.TimeoutExpired:
            return {"found": [], "count": 0, "error": "tookie timed out"}
        except FileNotFoundError:
            return {"found": [], "count": 0, "error": "tookie not installed"}
        out_file = Path(tmp) / f"{username}.json"
        found: List[Dict[str, str]] = []
        try:
            data = json.loads(out_file.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            data = []
        for item in data or []:
            if isinstance(item, dict) and item.get("found"):
                url = str(item.get("url") or "")
                if url.startswith("http"):
                    found.append({"site": _site_from_url(url), "url": url})
        if proc.returncode != 0 and not found:
            err = (proc.stderr or proc.stdout or "").strip()[-300:]
            return {"found": [], "count": 0, "error": err or "tookie failed"}
        return {"found": found, "count": len(found), "error": None}


def _run_phoneinfoga(phone: str) -> Dict[str, Any]:
    """Scan a phone number with PhoneInfoga (local scanner only).

    The googlesearch scanner only emits search links (not useful data), so
    only the "local" scanner section is parsed: country, E164, formatted
    local/international numbers. The number is normalized to E.164 with a
    +1 prefix when it looks like a bare 10-digit US number, otherwise
    libphonenumber misreads it (e.g. 812... as Japan, country code 81).
    Returns {"phone", "country", "e164", "local", "international", "error"}.
    """
    project_dir = Path(__file__).resolve().parent
    binary = str(project_dir / "tools" / "phoneinfoga")
    digits = re.sub(r"[^\d+]", "", phone)
    if re.fullmatch(r"\d{10}", digits):
        digits = "+1" + digits
    elif not digits.startswith("+"):
        digits = "+" + digits
    try:
        proc = subprocess.run(
            [binary, "scan", "-n", digits, "-D", "googlesearch"],
            capture_output=True, text=True, timeout=120,
        )
    except subprocess.TimeoutExpired:
        return {"phone": phone, "country": None, "e164": None,
                "local": None, "international": None,
                "error": "phoneinfoga timed out"}
    except FileNotFoundError:
        return {"phone": phone, "country": None, "e164": None,
                "local": None, "international": None,
                "error": "phoneinfoga not installed"}
    out = proc.stdout or ""
    result: Dict[str, Any] = {
        "phone": phone, "country": None, "e164": None,
        "local": None, "international": None, "error": None,
    }
    in_local = False
    for line in out.splitlines():
        if line.startswith("Results for local"):
            in_local = True
            continue
        if line.startswith("Results for"):
            in_local = False
        if not in_local:
            continue
        m = re.match(r"\s*(Country|E164|Local|International|Raw local):\s*(.+)", line)
        if not m:
            continue
        key, value = m.group(1).lower(), m.group(2).strip()
        if key == "country":
            result["country"] = value
        elif key == "e164":
            result["e164"] = value
        elif key == "local":
            result["local"] = value
        elif key == "international":
            result["international"] = value
    if proc.returncode != 0 and not result["country"]:
        err = (proc.stderr or proc.stdout or "").strip()[-300:]
        result["error"] = err or "phoneinfoga failed"
    return result


def _run_blackbird(target: str, mode: str) -> Dict[str, Any]:
    """Search a username or email with Blackbird (600+ sites).

    ``mode`` is "username" or "email". Blackbird writes a JSON report to
    results/<target>_<date>_blackbird/<target>_<date>_blackbird.json in the
    working directory. Returns {"found": [{"site", "url", "category",
    "metadata"}], "count", "error"}. Only status == "FOUND" entries.
    """
    import glob

    project_dir = Path(__file__).resolve().parent
    venv_py = os.environ.get(
        "BLACKBIRD_PYTHON", str(project_dir / ".venv-sdk" / "bin" / "python")
    )
    blackbird_dir = Path(os.environ.get(
        "BLACKBIRD_DIR", str(Path.home() / "Projects" / "OSINT" / "Tools" / "blackbird")
    )).expanduser()
    blackbird_py = str(blackbird_dir / "blackbird.py")
    flag = "-u" if mode == "username" else "-e"
    # Blackbird reads its site list from data/wmn-data.json relative to the
    # working directory, so it must run from its own directory. Results land
    # in results/<target>_<date>_blackbird/ under that directory.
    started_at = time.time()
    try:
        proc = subprocess.run(
            [venv_py, blackbird_py, flag, target,
             "--json", "--no-update"],
            capture_output=True, text=True, timeout=300, cwd=str(blackbird_dir),
        )
    except subprocess.TimeoutExpired:
        return {"found": [], "count": 0, "error": "blackbird timed out"}
    except FileNotFoundError:
        return {"found": [], "count": 0, "error": "blackbird not installed"}
    # Blackbird writes results/<target>_<MM_DD_YYYY>_blackbird/*.json
    # under the blackbird directory; take the newest one.
    candidates = sorted(
        (
            path for path in glob.glob(str(blackbird_dir / "results" / "*" / "*.json"))
            if Path(path).stat().st_mtime >= started_at - 1
        ),
        key=lambda path: Path(path).stat().st_mtime,
    )
    found: List[Dict[str, Any]] = []
    if candidates:
        try:
            data = json.loads(Path(candidates[-1]).read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            data = []
        for item in data or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("status") or "").upper() != "FOUND":
                continue
            url = str(item.get("url") or "")
            if not url.startswith("http"):
                continue
            found.append({
                "site": str(item.get("name") or _site_from_url(url)),
                "url": url,
                "category": str(item.get("category") or ""),
                "metadata": item.get("metadata"),
            })
    if proc.returncode != 0 and not found:
        err = (proc.stderr or proc.stdout or "").strip()[-300:]
        return {"found": [], "count": 0, "error": err or "blackbird failed"}
    return {"found": found, "count": len(found), "error": None}


FLOWSINT_API_BASE = os.environ.get(
    "FLOWSINT_API_BASE", "http://127.0.0.1:5001/api"
)
FLOWSINT_ENV = Path(os.environ.get(
    "FLOWSINT_ENV", str(Path.home() / "Github" / "flowsint" / ".env")
))


_TOKEN_CACHE: Dict[str, Any] = {"token": "", "expires_at": 0.0}
_TOKEN_LOCK = _ThreadLock()


def _run_findagrave(body: Dict[str, Any]) -> Dict[str, Any]:
    """Find a Grave memorial search + obituary parse of the biography."""
    from findagrave import FindAGrave
    import obituary_parser

    first = str(body.get("first") or "").strip()
    last = str(body.get("last") or "").strip()
    if not (first and last):
        return {"candidates": [], "chosen": None, "obituary": {}, "error": "first and last required"}
    result = FindAGrave().search(
        first, last,
        birth_year=body.get("birth_year"),
        death_year=body.get("death_year"),
        location=body.get("location"),
        full_name=str(body.get("full_name") or "") or None,
        aliases=[str(a) for a in body.get("aliases") or [] if a],
    )
    obituary: Dict[str, Any] = {}
    chosen = result.get("chosen")
    if chosen and (chosen.get("bio_text") or ""):
        parsed = obituary_parser.parse_obituary(
            chosen["bio_text"], deceased_hint=chosen.get("name")
        )
        obituary = parsed
        poi_name = f"{first} {last}"
        obituary["poi_relationships"] = obituary_parser.relate_to_poi(parsed, poi_name)
    result["obituary"] = obituary
    return result


def _run_obituary_parse(body: Dict[str, Any]) -> Dict[str, Any]:
    """Parse obituary text into deceased + family structure."""
    import obituary_parser

    text = str(body.get("text") or "")
    if len(text.strip()) < 40:
        return {"parsed": {}, "poi_relationships": None, "error": "text too short"}
    parsed = obituary_parser.parse_obituary(
        text, deceased_hint=body.get("deceased_hint")
    )
    poi_relationships = None
    poi_name = str(body.get("poi_name") or "").strip()
    if poi_name:
        poi_relationships = obituary_parser.relate_to_poi(parsed, poi_name)
    return {"parsed": parsed, "poi_relationships": poi_relationships, "error": None}


def _run_phone_validate(body: Dict[str, Any]) -> Dict[str, Any]:
    """T90 phone validation (libphonenumber + ThisNumber)."""
    import phone_tools

    phone = str(body.get("phone") or "").strip()
    if not phone:
        return {"normalized": {}, "thisnumber": None, "error": "phone required"}
    return phone_tools.validate_phone(phone)


def _run_cnam(body: Dict[str, Any]) -> Dict[str, Any]:
    """T159 CNAM lookup (FreeCNAM dip + VeriRoute second opinion).

    The VeriRoute leg is browser-backed and serialized under the
    browser lock; the FreeCNAM dip is plain HTTP and runs first
    so the lock is only taken when a second opinion is needed.
    """
    import cnam_tools

    phone = str(body.get("phone") or "").strip()
    if not phone:
        return {"cnam_name": None, "cnam_kind": "empty", "errors": ["phone required"]}
    outcome = cnam_tools.lookup_cnam(phone, use_veriroute=False)
    if outcome.get("cnam_kind") != cnam_tools.KIND_NAME and len(
        cnam_tools.digits10(phone)
    ) == 10:
        try:
            with _browser_slot():
                vr = cnam_tools.veriroute_cnam(cnam_tools.digits10(phone))
        except TimeoutError:
            vr = {"cnam": None, "carrier": None, "line_type": None,
                  "error": "browser queue busy; veriroute skipped"}
        outcome["sources_checked"].append("veriroute")
        outcome["source_results"]["veriroute"] = vr
        if vr.get("carrier"):
            outcome["carrier"] = vr["carrier"]
        if vr.get("line_type"):
            outcome["line_type"] = vr["line_type"]
        if vr.get("error"):
            outcome["errors"].append(vr["error"])
        vr_classified = cnam_tools.classify_cnam(vr.get("cnam"))
        if vr_classified["kind"] == cnam_tools.KIND_NAME:
            outcome.update(
                cnam_name=vr_classified["name"],
                cnam_kind=cnam_tools.KIND_NAME,
                cnam_source="veriroute",
            )
        elif vr_classified["kind"] == cnam_tools.KIND_CITY_STATE and not outcome.get("cnam_city"):
            outcome.update(
                cnam_kind=cnam_tools.KIND_CITY_STATE,
                cnam_city=vr_classified["city"],
                cnam_state=vr_classified["state"],
                cnam_source="veriroute",
            )
    return outcome


def _run_oldphonebook(body: Dict[str, Any]) -> Dict[str, Any]:
    """T161 historic landline holders (Wayback + LOC + archive.org)."""
    import oldphonebook

    phone = str(body.get("phone") or "").strip()
    if not phone:
        return {"listings": [], "sources_checked": [], "errors": ["phone required"]}
    return oldphonebook.lookup_oldphonebook(
        phone,
        city_hint=str(body.get("city") or "").strip(),
        state_hint=str(body.get("state") or "").strip(),
    )


def _run_phone_variants(body: Dict[str, Any]) -> Dict[str, Any]:
    """T11 phone format-variant search."""
    import phone_tools

    phone = str(body.get("phone") or "").strip()
    if not phone:
        return {"normalized": {}, "variants_searched": [], "results": [], "error": "phone required"}
    try:
        max_variants = int(body.get("max_variants") or 5)
    except (TypeError, ValueError):
        max_variants = 5
    return phone_tools.variant_search(phone, max_variants=max_variants)


def _run_behindtheemail(body: Dict[str, Any]) -> Dict[str, Any]:
    """T87 Behind the Email reverse-email lookup."""
    import behindtheemail

    email = str(body.get("email") or "").strip()
    if not email:
        return {"error": "email required", "services": [], "has_accounts": []}
    return behindtheemail.search_email(email)


def _run_zehef(body: Dict[str, Any]) -> Dict[str, Any]:
    """T88 Zehef email profile aggregation."""
    import zehef

    email = str(body.get("email") or "").strip()
    if not email:
        return {"email": "", "gravatar": None, "github": [],
                "breaches": {"breach_names": [], "details": [], "count": 0},
                "pastes": [], "errors": {"input": "email required"}}
    return zehef.lookup_email(email)


def _run_whatsmyname(body: Dict[str, Any]) -> Dict[str, Any]:
    """T01 WhatsMyName username search."""
    import whatsmyname

    username = str(body.get("username") or "").strip()
    if not username:
        return {"username": "", "found": [], "checked": 0, "error": "username required"}
    try:
        max_sites = int(body.get("max_sites") or 0)
    except (TypeError, ValueError):
        max_sites = 0
    categories = body.get("categories")
    if categories is not None and not isinstance(categories, list):
        categories = None
    return whatsmyname.search_username(
        username, max_sites=max_sites, categories=categories
    )


def _known_identifiers(body: Dict[str, Any]) -> Dict[str, Any]:
    """Known full/partial identifiers for partial-verify scoring.

    Enrichers pass the subject's known full phones/emails and stored
    partials so masked candidate data can partially verify a match.
    """
    def _str_list(key: str) -> List[str]:
        value = body.get(key)
        if isinstance(value, list):
            return [str(v) for v in value if v]
        return []

    def _dict_list(key: str) -> List[Dict[str, Any]]:
        value = body.get(key)
        if isinstance(value, list):
            return [v for v in value if isinstance(v, dict)]
        return []

    return {
        "known_phones": _str_list("known_phones"),
        "known_emails": _str_list("known_emails"),
        "known_partial_phones": _dict_list("known_partial_phones"),
        "known_partial_emails": _dict_list("known_partial_emails"),
    }


def _subject_facts(body: Dict[str, Any]) -> Dict[str, Any]:
    """Subject facts for the person-verification gate.

    Uses the enricher-supplied ``subject_facts`` dict when
    present; otherwise builds facts from the legacy
    first/last/age/city/state/birth_year fields plus known
    identifiers, so older payloads still verify against what
    they carry.
    """
    facts = body.get("subject_facts")
    if isinstance(facts, dict) and facts:
        return facts

    def _int_or_none(value: Any) -> Optional[int]:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    known = _known_identifiers(body)
    return {
        "first": str(body.get("first") or ""),
        "last": str(body.get("last") or ""),
        "age": _int_or_none(body.get("age")),
        "birth_year": _int_or_none(body.get("birth_year")),
        "cities": [str(body["city"])] if body.get("city") else [],
        "states": [str(body["state"])] if body.get("state") else [],
        "phones": known["known_phones"],
        "emails": known["known_emails"],
        "partial_phones": known["known_partial_phones"],
        "partial_emails": known["known_partial_emails"],
    }


def _run_thatsthem(body: Dict[str, Any]) -> Dict[str, Any]:
    """T83 That's Them people search."""
    import thatsthem

    first = str(body.get("first") or "").strip()
    last = str(body.get("last") or "").strip()
    if not (first and last):
        return {"candidates": [], "chosen": None, "error": "first and last required"}
    birth_year = body.get("birth_year")
    age = body.get("age")
    return thatsthem.search_person(
        first,
        last,
        birth_year=int(birth_year) if birth_year else None,
        age=int(age) if age is not None else None,
        city=str(body.get("city") or "") or None,
        state=str(body.get("state") or "") or None,
        subject_facts=_subject_facts(body),
        **_known_identifiers(body),
    )


def _run_fastpeoplesearch(body: Dict[str, Any]) -> Dict[str, Any]:
    """T152 Fast People Search corroboration sweep."""
    import fastpeoplesearch

    first = str(body.get("first") or "").strip()
    last = str(body.get("last") or "").strip()
    if not (first and last):
        return {"candidates": [], "chosen": None, "error": "first and last required"}
    birth_year = body.get("birth_year")
    age = body.get("age")
    return fastpeoplesearch.search_person(
        first,
        last,
        birth_year=int(birth_year) if birth_year else None,
        age=int(age) if age is not None else None,
        city=str(body.get("city") or "") or None,
        state=str(body.get("state") or "") or None,
        subject_facts=_subject_facts(body),
        **_known_identifiers(body),
    )


def _run_registries(body: Dict[str, Any]) -> Dict[str, Any]:
    """T155 The Knot + The Bump gift-registry search."""
    import registries

    first = str(body.get("first") or "").strip()
    last = str(body.get("last") or "").strip()
    if not (first and last):
        return {"registries": [], "error": "first and last required"}
    return registries.search_registries(
        first,
        last,
        city=str(body.get("city") or "") or None,
        state=str(body.get("state") or "") or None,
        subject_facts=_subject_facts(body),
    )


def _run_judyrecords(body: Dict[str, Any]) -> Dict[str, Any]:
    """T175 JudyRecords court-case search (free first page)."""
    import judyrecords

    first = str(body.get("first") or "").strip()
    last = str(body.get("last") or "").strip()
    if not (first and last):
        return {"cases": [], "error": "first and last required"}
    return judyrecords.search_cases(
        first,
        last,
        city=str(body.get("city") or "") or None,
        state=str(body.get("state") or "") or None,
        subject_facts=_subject_facts(body),
    )


def _run_photo_collect(body: Dict[str, Any]) -> Dict[str, Any]:
    """T148 photo download/hash/dedupe."""
    import photo_collector

    person_name = str(body.get("person_name") or "unknown").strip()
    candidates = body.get("candidates") or []
    if not isinstance(candidates, list):
        return {"photos": [], "duplicates": [], "failures": [{"url": None, "error": "candidates must be a list"}]}
    return photo_collector.collect_photos(person_name, candidates)


def _run_maps_imagery(body: Dict[str, Any]) -> Dict[str, Any]:
    """Google Maps satellite/map/Street View capture for one address.

    Optional ``kinds`` narrows the capture set (subset of
    satellite/map/streetview/birdseye; birdseye = Bing 3D).
    """
    import maps_imagery

    try:
        lat = float(body.get("lat"))
        lon = float(body.get("lon"))
    except (TypeError, ValueError):
        return {"status": "error", "images": [], "failures": [],
                "error": "lat and lon are required numbers"}
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return {"status": "error", "images": [], "failures": [],
                "error": "lat/lon out of range"}
    kinds_raw = body.get("kinds")
    kinds = (
        [str(k) for k in kinds_raw]
        if isinstance(kinds_raw, list) and kinds_raw else None
    )
    return maps_imagery.capture_imagery(
        lat,
        lon,
        address=str(body.get("address") or ""),
        sketch_id=str(body.get("sketch_id") or ""),
        location_uuid=str(body.get("location_uuid") or ""),
        kinds=kinds,
    )


def _run_historic_imagery(body: Dict[str, Any]) -> Dict[str, Any]:
    """Esri Wayback historic satellite vintages for one address."""
    import maps_imagery

    try:
        lat = float(body.get("lat"))
        lon = float(body.get("lon"))
    except (TypeError, ValueError):
        return {"status": "error", "images": [], "failures": [],
                "error": "lat and lon are required numbers"}
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return {"status": "error", "images": [], "failures": [],
                "error": "lat/lon out of range"}
    try:
        max_captures = int(body.get("max_captures") or 4)
    except (TypeError, ValueError):
        max_captures = 4
    return maps_imagery.capture_historic(
        lat,
        lon,
        address=str(body.get("address") or ""),
        sketch_id=str(body.get("sketch_id") or ""),
        location_uuid=str(body.get("location_uuid") or ""),
        max_captures=max(1, min(max_captures, 4)),
    )


def _run_yandex_reverse(body: Dict[str, Any]) -> Dict[str, Any]:
    """T168 Yandex reverse image search (URL or local upload)."""
    import yandex_reverse

    return yandex_reverse.search_yandex(
        image_url=str(body.get("image_url") or "") or None,
        image_path=str(body.get("image_path") or "") or None,
    )


def _run_evidence_capture(body: Dict[str, Any]) -> Dict[str, Any]:
    """T182 hashed evidence capture of one page."""
    import evidence_capture

    url = str(body.get("url") or "").strip()
    if not url:
        return {"status": "error", "error": "url is required"}
    return evidence_capture.capture_evidence(
        url,
        sketch_id=str(body.get("sketch_id") or ""),
        node_uuid=str(body.get("node_uuid") or ""),
    )


def _person_search_args(body: Dict[str, Any]) -> Dict[str, Any]:
    """Shared first/last/age/city/state extraction for people searches."""
    age = body.get("age")
    return {
        "first": str(body.get("first") or "").strip(),
        "last": str(body.get("last") or "").strip(),
        "age": int(age) if age is not None else None,
        "city": str(body.get("city") or "") or None,
        "state": str(body.get("state") or "") or None,
    }


def _run_anywho(body: Dict[str, Any]) -> Dict[str, Any]:
    """T82 AnyWho people search."""
    import anywho

    args = _person_search_args(body)
    if not (args["first"] and args["last"]):
        return {"candidates": [], "chosen": None, "error": "first and last required"}
    return anywho.search_person(
        **args, **_known_identifiers(body), subject_facts=_subject_facts(body)
    )


def _run_idcrawl(body: Dict[str, Any]) -> Dict[str, Any]:
    """T84 IDCrawl people search."""
    import idcrawl

    args = _person_search_args(body)
    if not (args["first"] and args["last"]):
        return {"background_records": [], "chosen": None, "error": "first and last required"}
    return idcrawl.search_person(**args, subject_facts=_subject_facts(body))


def _run_nuwber(body: Dict[str, Any]) -> Dict[str, Any]:
    """T85 Nuwber people search (direct /name route)."""
    import nuwber

    args = _person_search_args(body)
    if not (args["first"] and args["last"]):
        return {"candidates": [], "chosen": None, "error": "first and last required"}
    return nuwber.search_person(**args, subject_facts=_subject_facts(body))


def _run_deepfind(body: Dict[str, Any]) -> Dict[str, Any]:
    """T86 DeepFind username search."""
    import deepfind

    username = str(body.get("username") or "").strip()
    if not username:
        return {"username": "", "found": [], "error": "username required"}
    return deepfind.search_username(username)


def _run_social_profile(body: Dict[str, Any]) -> Dict[str, Any]:
    """T96/T97/T98 public social profile (TikTok/Instagram/X)."""
    import social_profiles

    platform = str(body.get("platform") or "").strip().lower()
    handle = str(body.get("handle") or "").strip()
    if not handle:
        return {"found": False, "error": "handle required"}
    fetchers = {
        "tiktok": social_profiles.tiktok_profile,
        "instagram": social_profiles.instagram_profile,
        "x": social_profiles.x_profile,
    }
    fetcher = fetchers.get(platform)
    if fetcher is None:
        return {"found": False, "error": f"unknown platform: {platform}"}
    return fetcher(handle)


def _run_bluesky(body: Dict[str, Any]) -> Dict[str, Any]:
    """T102 Bluesky profile via ATProto public API (+ search fallback)."""
    import social_profiles

    handle = str(body.get("handle") or "").strip()
    if not handle:
        return {"found": False, "error": "handle required", "candidates": []}
    result = social_profiles.bluesky_profile(handle)
    if not result.get("found"):
        search = social_profiles.bluesky_search(handle)
        result["candidates"] = search.get("actors") or []
    else:
        result["candidates"] = []
    return result


def _run_legacy(body: Dict[str, Any]) -> Dict[str, Any]:
    """T145 Legacy obituary search + T144 parse of the best match."""
    import legacy
    import obituary_parser

    args = _person_search_args(body)
    if not (args["first"] and args["last"]):
        return {"candidates": [], "chosen": None, "obituary": {}, "error": "first and last required"}
    death_year = body.get("death_year")
    birth_year = body.get("birth_year")
    result = legacy.search_obituaries(
        args["first"], args["last"],
        city=args["city"], state=args["state"],
        death_year=int(death_year) if death_year else None,
        birth_year=int(birth_year) if birth_year else None,
        full_name=str(body.get("full_name") or "") or None,
        aliases=[str(a) for a in body.get("aliases") or [] if a],
    )
    obituary: Dict[str, Any] = {}
    poi_relationships = None
    chosen = result.get("chosen")
    if chosen:
        detail = chosen.get("detail") or {}
        text = detail.get("obituary_text") or chosen.get("snippet") or ""
        if len(text.strip()) >= 40:
            obituary = obituary_parser.parse_obituary(
                text, deceased_hint=detail.get("name") or chosen.get("name")
            )
            poi_name = str(body.get("poi_name") or "").strip()
            if poi_name:
                poi_relationships = obituary_parser.relate_to_poi(obituary, poi_name)
    result["obituary"] = obituary
    result["poi_relationships"] = poi_relationships
    return result


def _run_github_emails(body: Dict[str, Any]) -> Dict[str, Any]:
    """T93 GitHub published-email finder."""
    import github_emails

    username = str(body.get("username") or "").strip()
    if not username:
        return {"username": "", "profile": None, "emails": [], "noreply_emails": [], "errors": {"input": "username required"}}
    return github_emails.find_emails(username)


def _run_email_permutations(body: Dict[str, Any]) -> Dict[str, Any]:
    """T10 email permutation generation + batch check."""
    import email_permutations

    first = str(body.get("first") or "").strip()
    last = str(body.get("last") or "").strip()
    if not (first and last):
        return {"generated": 0, "checked": 0, "validated": [], "unvalidated": [], "error": "first and last required"}
    domains = body.get("domains")
    if domains is not None and not isinstance(domains, list):
        domains = None
    birth_year = body.get("birth_year")
    return email_permutations.check_permutations(
        first, last,
        middle=str(body.get("middle") or ""),
        domains=domains,
        birth_year=int(birth_year) if birth_year else None,
        use_breach_check=bool(body.get("use_breach_check")),
    )


def _run_xposedornot(body: Dict[str, Any]) -> Dict[str, Any]:
    """T89 XposedOrNot breach search."""
    import xposedornot

    email = str(body.get("email") or "").strip()
    if not email:
        return {"email": "", "breach_names": [], "details": [], "count": 0, "error": "email required"}
    return xposedornot.lookup_email(email)


def _run_hibp(body: Dict[str, Any]) -> Dict[str, Any]:
    """T06 HIBP unifiedsearch lookup (fail-loud)."""
    import hibp

    email = str(body.get("email") or "").strip()
    if not email:
        return {"email": "", "breaches": [], "pastes": [], "count": 0, "error": "email required"}
    return hibp.lookup_email(email)


def _run_socialscan(body: Dict[str, Any]) -> Dict[str, Any]:
    """T02 SocialScan availability/registration checks."""
    import socialscan

    username = str(body.get("username") or "").strip()
    email = str(body.get("email") or "").strip()
    if email:
        return socialscan.check_email(email)
    if username:
        return socialscan.check_username(username)
    return {"error": "username or email required"}


def _run_dorks(body: Dict[str, Any]) -> Dict[str, Any]:
    """T30 search-engine dork runner."""
    import dork_runner

    targets = body.get("targets") or []
    if not isinstance(targets, list) or not targets:
        return {"results": [], "errors": {}, "queries_run": 0, "error": "targets required"}
    engines = body.get("engines")
    if engines is not None and not isinstance(engines, list):
        engines = None
    try:
        max_dorks = int(body.get("max_dorks_per_target") or 3)
    except (TypeError, ValueError):
        max_dorks = 3
    return dork_runner.run_dorks(targets, engines=engines, max_dorks_per_target=max_dorks)


def _run_records_directory(body: Dict[str, Any]) -> Dict[str, Any]:
    """T124 public records directory router."""
    import records_directory

    return records_directory.build_markdown(
        jurisdiction=str(body.get("jurisdiction") or "") or None,
        record_type=str(body.get("record_type") or "") or None,
        subject=str(body.get("subject") or ""),
    )


def _run_reverse_image(body: Dict[str, Any]) -> Dict[str, Any]:
    """T40 reverse image search launcher (Lens/Yandex/TinEye)."""
    import reverse_image

    image_url = str(body.get("image_url") or "").strip()
    if not image_url:
        return {"image_url": "", "launchers": {}, "engines": {}, "error": "image_url required"}
    return reverse_image.search_image(
        image_url, parse_results=bool(body.get("parse_results", True))
    )


def _run_exif(body: Dict[str, Any]) -> Dict[str, Any]:
    """T63/T70 ExifTool metadata + thumbnail/serial pivot."""
    import exif_tools

    file_path = str(body.get("file_path") or "").strip() or None
    url = str(body.get("url") or "").strip() or None
    if not file_path and not url:
        return {"error": "file_path or url required", "raw": {}}
    return exif_tools.extract_metadata(file_path=file_path, url=url)


def _jwt_expiry(token: str) -> float:
    """Return the exp claim of a JWT without verifying it (0 if unreadable)."""
    import base64

    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        return float(claims.get("exp") or 0)
    except Exception:
        return 0.0


def _login_token() -> str:
    """Obtain a Flowsint token through the supported login endpoint.

    Uses FLOWSINT_SERVICE_SUBJECT + FLOWSINT_SERVICE_PASSWORD against
    POST /auth/token and caches the result until shortly before expiry.
    Returns an empty string when no password is configured or login fails.
    """
    subject = os.environ.get("FLOWSINT_SERVICE_SUBJECT", "").strip()
    password = os.environ.get("FLOWSINT_SERVICE_PASSWORD", "")
    if not subject or not password:
        return ""
    with _TOKEN_LOCK:
        cached = _TOKEN_CACHE["token"]
        if cached and _TOKEN_CACHE["expires_at"] - time.time() > 60:
            return cached
    try:
        import urllib.parse
        import urllib.request

        body = urllib.parse.urlencode(
            {"username": subject, "password": password}
        ).encode()
        request = urllib.request.Request(
            f"{FLOWSINT_API_BASE}/auth/token",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
        token = str(payload.get("access_token") or "")
        if not token:
            logger.warning("Flowsint login returned no access_token")
            return ""
        with _TOKEN_LOCK:
            _TOKEN_CACHE["token"] = token
            _TOKEN_CACHE["expires_at"] = _jwt_expiry(token) or (time.time() + 600)
        return token
    except Exception as exc:
        logger.warning("Flowsint service login failed: %s", exc)
        return ""


def _flowsint_token() -> str:
    """Return a Flowsint API token for the dedicated service account.

    Prefers the supported login flow (FLOWSINT_SERVICE_PASSWORD); falls
    back to a short-lived JWT minted from AUTH_SECRET only when login is
    unavailable, so a Flowsint auth outage cannot silently widen access
    beyond the same dedicated subject.
    """
    token = _login_token()
    if token:
        return token
    return _minted_token()


def _minted_token() -> str:
    """Mint a short-lived Flowsint API JWT for the service account.

    Reads AUTH_SECRET from the configured Flowsint .env and uses the
    FLOWSINT_SERVICE_SUBJECT environment variable as the token subject.
    Fallback only; see _flowsint_token.
    """
    service_subject = os.environ.get("FLOWSINT_SERVICE_SUBJECT", "").strip()
    if not service_subject:
        raise RuntimeError("FLOWSINT_SERVICE_SUBJECT must identify a dedicated service account")
    return _minted_token_for(service_subject)


def _minted_token_for(subject: str) -> str:
    """Mint a short-lived Flowsint API JWT for one subject (email).

    Used to retry graph reads as the requesting investigator when
    the service account has no access to an investigation (403):
    the requester owns the investigation, so their token reads
    the graph the service token cannot.
    """
    import base64
    import hashlib
    import hmac

    secret = ""
    try:
        for line in FLOWSINT_ENV.read_text().splitlines():
            if line.startswith("AUTH_SECRET="):
                secret = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    except OSError:
        pass
    if not secret:
        raise RuntimeError("AUTH_SECRET not found in Flowsint .env")

    def _b64(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    issued_at = int(time.time())
    payload = _b64(json.dumps({
        "sub": subject,
        "iat": issued_at,
        "exp": issued_at + 300,
    }).encode())
    sig = _b64(hmac.new(
        secret.encode(), f"{header}.{payload}".encode(), hashlib.sha256
    ).digest())
    return f"{header}.{payload}.{sig}"


class _Handler(BaseHTTPRequestHandler):
    """HTTP handler for /health and the /trigger-* endpoints."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        logger.info("%s - %s", self.address_string(), fmt % args)

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        # Fail closed: an empty server token must never silently disable auth.
        if not HOST_API_TOKEN:
            return False
        supplied = self.headers.get("Authorization", "")
        scheme, _, token = supplied.partition(" ")
        return (
            scheme.lower() == "bearer"
            and bool(token)
            and hmac.compare_digest(token.strip(), HOST_API_TOKEN)
        )

    def _read_body(self) -> Dict[str, Any]:
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise ValueError("Content-Type must be application/json")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if length < 0:
            raise ValueError("invalid Content-Length")
        if length > MAX_REQUEST_BYTES:
            raise OverflowError("request body too large")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError("JSON request body must be an object")
        return payload

    def do_GET(self) -> None:
        if not _source_allowed(self.client_address[0]):
            self._send_json(403, {"error": "source network not allowed"})
            return
        if self.path in ("/health", "/"):
            self._send_json(200, {"status": "ok"})
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:
        if not _source_allowed(self.client_address[0]):
            self._send_json(403, {"error": "source network not allowed"})
            return
        if _rate_limited(self.client_address[0]):
            self._send_json(429, {"error": "rate limit exceeded"})
            return
        if not HOST_API_TOKEN:
            logger.error("TPS_HOST_API_TOKEN is unset; rejecting host API requests")
            self._send_json(503, {"error": "host API authentication is not configured"})
            return
        if not self._authorized():
            self._send_json(401, {"error": "unauthorized"})
            return
        try:
            body = self._read_body()
        except OverflowError as exc:
            self._send_json(413, {"error": str(exc)})
            return
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
            return

        path = self.path.split("?", 1)[0]
        # Queue rather than reject: Celery may run enrichers in parallel,
        # and a queued request is cheaper than a failed enrichment. The
        # timeout keeps a wedged job from stalling the queue forever.
        if not _REQUEST_SLOTS.acquire(timeout=240):
            self._send_json(503, {"error": "host API is busy; retry later"})
            return
        try:
            browser_context = (
                _browser_slot() if path in _BROWSER_ENDPOINTS else nullcontext()
            )
            with browser_context:
                if path == "/trigger-tps":
                    result = self._handle_tps_person(body)
                elif path == "/trigger-tps-phone":
                    result = self._handle_tps_phone(body)
                elif path == "/trigger-tps-email":
                    result = self._handle_tps_email(body)
                elif path == "/trigger-tps-address":
                    result = self._handle_tps_address(body)
                elif path == "/trigger-mycase":
                    result = self._handle_mycase(body)
                elif path == "/trigger-mycase-case":
                    result = self._handle_mycase_case(body)
                elif path == "/trigger-mycase-docs":
                    result = self._handle_mycase_docs(body)
                elif path == "/trigger-imll":
                    result = self._handle_imll(body)
                elif path == "/trigger-sherlock":
                    result = self._handle_sherlock(body)
                elif path == "/trigger-holehe":
                    result = self._handle_holehe(body)
                elif path == "/trigger-maigret":
                    result = self._handle_maigret(body)
                elif path == "/trigger-tookie":
                    result = self._handle_tookie(body)
                elif path == "/trigger-phoneinfoga":
                    result = self._handle_phoneinfoga(body)
                elif path == "/trigger-blackbird":
                    result = self._handle_blackbird(body)
                elif path == "/trigger-ftn":
                    result = self._handle_ftn(body)
                elif path == "/trigger-findagrave":
                    result = self._handle_findagrave(body)
                elif path == "/trigger-phone-validate":
                    result = self._handle_phone_validate(body)
                elif path == "/trigger-cnam":
                    result = self._handle_cnam(body)
                elif path == "/trigger-oldphonebook":
                    result = self._handle_oldphonebook(body)
                elif path == "/trigger-phone-variants":
                    result = self._handle_phone_variants(body)
                elif path == "/trigger-behindtheemail":
                    result = self._handle_behindtheemail(body)
                elif path == "/trigger-zehef":
                    result = self._handle_zehef(body)
                elif path == "/trigger-whatsmyname":
                    result = self._handle_whatsmyname(body)
                elif path == "/trigger-thatsthem":
                    result = self._handle_thatsthem(body)
                elif path == "/trigger-fastpeoplesearch":
                    result = self._handle_fastpeoplesearch(body)
                elif path == "/trigger-registries":
                    result = self._handle_registries(body)
                elif path == "/trigger-judyrecords":
                    result = self._handle_judyrecords(body)
                elif path == "/trigger-photo-collect":
                    result = self._handle_photo_collect(body)
                elif path == "/trigger-maps-imagery":
                    result = self._handle_maps_imagery(body)
                elif path == "/trigger-historic-imagery":
                    result = self._handle_historic_imagery(body)
                elif path == "/trigger-yandex-reverse":
                    result = self._handle_yandex_reverse(body)
                elif path == "/trigger-evidence-capture":
                    result = self._handle_evidence_capture(body)
                elif path == "/trigger-obituary-parse":
                    result = self._handle_obituary_parse(body)
                elif path == "/trigger-anywho":
                    result = self._handle_anywho(body)
                elif path == "/trigger-idcrawl":
                    result = self._handle_idcrawl(body)
                elif path == "/trigger-nuwber":
                    result = self._handle_nuwber(body)
                elif path == "/trigger-deepfind":
                    result = self._handle_deepfind(body)
                elif path == "/trigger-social-profile":
                    result = self._handle_social_profile(body)
                elif path == "/trigger-bluesky":
                    result = self._handle_bluesky(body)
                elif path == "/trigger-legacy":
                    result = self._handle_legacy(body)
                elif path == "/trigger-github-emails":
                    result = self._handle_github_emails(body)
                elif path == "/trigger-email-permutations":
                    result = self._handle_email_permutations(body)
                elif path == "/trigger-xposedornot":
                    result = self._handle_xposedornot(body)
                elif path == "/trigger-hibp":
                    result = self._handle_hibp(body)
                elif path == "/trigger-socialscan":
                    result = self._handle_socialscan(body)
                elif path == "/trigger-dorks":
                    result = self._handle_dorks(body)
                elif path == "/trigger-records-directory":
                    result = self._handle_records_directory(body)
                elif path == "/trigger-reverse-image":
                    result = self._handle_reverse_image(body)
                elif path == "/trigger-exif":
                    result = self._handle_exif(body)
                elif path == "/trigger-beacon-name":
                    result = self._handle_beacon_name(body)
                elif path == "/trigger-beacon-address":
                    result = self._handle_beacon_address(body)
                elif path == "/trigger-merge":
                    result = self._handle_merge(body)
                elif path == "/execute-merge-candidate":
                    result = self._handle_execute_merge_candidate(body)
                else:
                    self._send_json(404, {"error": "not found"})
                    return
        except TimeoutError:
            self._send_json(
                503, {"error": "browser-backed job queue is busy; retry later"}
            )
            return
        except Exception as exc:  # noqa: BLE001 - surface any failure as JSON
            logger.exception("lookup failed on %s", path)
            self._send_json(500, {"error": "internal host API error"})
            return
        finally:
            _REQUEST_SLOTS.release()
        self._send_json(200, result)

    def _handle_tps_person(self, body: Dict[str, Any]) -> Dict[str, Any]:
        first = str(body.get("first") or "").strip()
        last = str(body.get("last") or "").strip()
        if not first or not last:
            return {"error": "first and last are required", "match_found": False}
        age_raw = body.get("age")
        age: Optional[int] = None
        if age_raw is not None:
            try:
                age = int(age_raw)
            except (TypeError, ValueError):
                age = None
        logger.info(
            "TPS lookup: %s %s, city=%r state=%r age=%r",
            first, last, body.get("city") or "", body.get("state") or "", age,
        )
        return _run_lookup(
            first, last,
            str(body.get("city") or ""), str(body.get("state") or ""), age,
            subject_facts=_subject_facts(body),
        )

    def _handle_tps_phone(self, body: Dict[str, Any]) -> Dict[str, Any]:
        phone = str(body.get("phone") or "").strip()
        if not phone:
            return {"error": "phone is required", "match_found": False}
        logger.info("TPS phone lookup: %s", phone)
        return _run_phone_lookup(phone)

    def _handle_tps_email(self, body: Dict[str, Any]) -> Dict[str, Any]:
        email = str(body.get("email") or "").strip()
        if not email:
            return {"error": "email is required", "match_found": False}
        logger.info("TPS email lookup: %s", email)
        return _run_email_lookup(email)

    def _handle_tps_address(self, body: Dict[str, Any]) -> Dict[str, Any]:
        address = str(body.get("address") or body.get("streetaddress") or "").strip()
        if not address:
            return {"error": "address is required", "match_found": False}
        citystatezip = body.get("citystatezip") or None
        logger.info("TPS address lookup: %s (%s)", address, citystatezip)
        return _run_address_lookup(address, citystatezip)

    def _handle_mycase(self, body: Dict[str, Any]) -> Dict[str, Any]:
        first = str(body.get("first") or "").strip()
        last = str(body.get("last") or "").strip()
        if not first or not last:
            return {"error": "first and last are required", "processed": []}
        logger.info("MyCase lookup: %s %s", first, last)
        return _run_mycase(first, last)

    def _handle_mycase_case(self, body: Dict[str, Any]) -> Dict[str, Any]:
        case_number = str(body.get("case_number") or "").strip()
        if not case_number:
            return {"error": "case_number is required", "docket_text": ""}
        logger.info("MyCase case fetch: %s", case_number)
        return _run_mycase_case(case_number)

    def _handle_mycase_docs(self, body: Dict[str, Any]) -> Dict[str, Any]:
        case_number = str(body.get("case_number") or "").strip()
        if not case_number:
            return {"error": "case_number is required", "documents": []}
        logger.info("MyCase docs fetch: %s", case_number)
        return _run_mycase_docs(case_number)

    def _handle_imll(self, body: Dict[str, Any]) -> Dict[str, Any]:
        first = str(body.get("first") or "").strip()
        last = str(body.get("last") or "").strip()
        if not first or not last:
            return {"error": "first and last are required", "records": []}
        logger.info("IMLL lookup: %s %s", first, last)
        return _run_imll(first, last)

    def _handle_sherlock(self, body: Dict[str, Any]) -> Dict[str, Any]:
        username = str(body.get("username") or "").strip()
        if not username:
            return {"error": "username is required", "found": [], "count": 0}
        logger.info("Sherlock lookup: %s", username)
        return _run_sherlock(username)

    def _handle_holehe(self, body: Dict[str, Any]) -> Dict[str, Any]:
        email = str(body.get("email") or "").strip()
        if not email:
            return {"error": "email is required", "registered": [], "count": 0}
        logger.info("Holehe lookup: %s", email)
        return _run_holehe(email)

    def _handle_maigret(self, body: Dict[str, Any]) -> Dict[str, Any]:
        username = str(body.get("username") or "").strip()
        if not username:
            return {"error": "username is required", "found": [], "count": 0}
        logger.info("Maigret lookup: %s", username)
        return _run_maigret(username)

    def _handle_tookie(self, body: Dict[str, Any]) -> Dict[str, Any]:
        username = str(body.get("username") or "").strip()
        if not username:
            return {"error": "username is required", "found": [], "count": 0}
        logger.info("Tookie lookup: %s", username)
        return _run_tookie(username)

    def _handle_phoneinfoga(self, body: Dict[str, Any]) -> Dict[str, Any]:
        phone = str(body.get("phone") or "").strip()
        if not phone:
            return {"error": "phone is required", "country": None}
        logger.info("PhoneInfoga lookup: %s", phone)
        return _run_phoneinfoga(phone)

    def _handle_blackbird(self, body: Dict[str, Any]) -> Dict[str, Any]:
        mode = str(body.get("mode") or "").strip().lower()
        if mode == "email":
            target = str(body.get("email") or "").strip()
            if not target:
                return {"error": "email is required", "found": [], "count": 0}
        else:
            mode = "username"
            target = str(body.get("username") or "").strip()
            if not target:
                return {"error": "username is required", "found": [], "count": 0}
        logger.info("Blackbird lookup (%s): %s", mode, target)
        return _run_blackbird(target, mode)

    def _handle_findagrave(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_findagrave(body)

    def _handle_phone_validate(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_phone_validate(body)

    def _handle_cnam(self, body: Dict[str, Any]) -> Dict[str, Any]:
        phone = str(body.get("phone") or "").strip()
        logger.info("CNAM lookup: %s", phone)
        return _run_cnam(body)

    def _handle_oldphonebook(self, body: Dict[str, Any]) -> Dict[str, Any]:
        phone = str(body.get("phone") or "").strip()
        logger.info("OldPhoneBook lookup: %s", phone)
        return _run_oldphonebook(body)

    def _handle_phone_variants(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_phone_variants(body)

    def _handle_behindtheemail(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_behindtheemail(body)

    def _handle_zehef(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_zehef(body)

    def _handle_whatsmyname(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_whatsmyname(body)

    def _handle_thatsthem(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_thatsthem(body)

    def _handle_fastpeoplesearch(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_fastpeoplesearch(body)

    def _handle_registries(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_registries(body)

    def _handle_judyrecords(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_judyrecords(body)

    def _handle_photo_collect(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_photo_collect(body)

    def _handle_maps_imagery(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_maps_imagery(body)

    def _handle_historic_imagery(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_historic_imagery(body)

    def _handle_yandex_reverse(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_yandex_reverse(body)

    def _handle_evidence_capture(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_evidence_capture(body)

    def _handle_obituary_parse(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_obituary_parse(body)

    def _handle_anywho(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_anywho(body)

    def _handle_idcrawl(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_idcrawl(body)

    def _handle_nuwber(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_nuwber(body)

    def _handle_deepfind(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_deepfind(body)

    def _handle_social_profile(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_social_profile(body)

    def _handle_bluesky(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_bluesky(body)

    def _handle_legacy(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_legacy(body)

    def _handle_github_emails(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_github_emails(body)

    def _handle_email_permutations(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_email_permutations(body)

    def _handle_xposedornot(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_xposedornot(body)

    def _handle_hibp(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_hibp(body)

    def _handle_socialscan(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_socialscan(body)

    def _handle_dorks(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_dorks(body)

    def _handle_records_directory(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_records_directory(body)

    def _handle_reverse_image(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_reverse_image(body)

    def _handle_exif(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return _run_exif(body)

    def _handle_beacon_name(self, body: Dict[str, Any]) -> Dict[str, Any]:
        name = str(body.get("name") or "").strip()
        if not name:
            return {"status": "error", "error": "name is required"}
        logger.info("Beacon name lookup: %s", name)
        try:
            import beacon
        except ImportError as exc:
            return {"status": "error", "error": f"beacon module unavailable: {exc}"}
        try:
            return beacon.search_by_name(name)
        except Exception as exc:  # noqa: BLE001 - return the failure, never crash
            logger.exception("Beacon name lookup failed")
            return {"status": "error", "error": str(exc)}

    def _handle_beacon_address(self, body: Dict[str, Any]) -> Dict[str, Any]:
        address = str(body.get("address") or "").strip()
        if not address:
            return {"status": "error", "error": "address is required"}
        logger.info("Beacon address lookup: %s", address)
        try:
            import beacon
        except ImportError as exc:
            return {"status": "error", "error": f"beacon module unavailable: {exc}"}
        try:
            return beacon.search_by_address(address)
        except Exception as exc:  # noqa: BLE001 - return the failure, never crash
            logger.exception("Beacon address lookup failed")
            return {"status": "error", "error": str(exc)}

    def _handle_merge(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """Resolve duplicate Individual nodes in a sketch.

        POST {"sketch_id": str, "node_id": str|None, "use_llm": bool,
        "propose_only": bool}.
        node_id anchors the resolution on one Individual; omit it (or
        pass null) to resolve all Individual pairs in the sketch.
        propose_only forces review-first behavior: every match
        becomes a merge candidate and no merge executes.
        Runs the deterministic scorer, sends MEDIUM pairs to the local
        LLM, merges STRONG matches, flags ambiguous ones for review,
        and records distinct pairs so they are not re-reviewed.
        Duplicates are never deleted — they are annotated merged_into
        and linked with a MERGED_INTO edge.
        """
        sketch_id = str(body.get("sketch_id") or "").strip()
        if not sketch_id:
            return {"status": "error", "error": "sketch_id is required"}
        node_id = body.get("node_id")
        if node_id is not None:
            node_id = str(node_id).strip() or None
        use_llm = body.get("use_llm", True)
        if not isinstance(use_llm, bool):
            use_llm = str(use_llm).lower() not in ("false", "0", "no")
        propose_only = body.get("propose_only", False)
        if not isinstance(propose_only, bool):
            propose_only = str(propose_only).lower() in ("true", "1", "yes")
        logger.info("Merge resolution: sketch=%s node=%s llm=%s propose_only=%s",
                    sketch_id, node_id, use_llm, propose_only)
        try:
            import entity_resolution
        except ImportError as exc:
            return {"status": "error", "error": f"entity_resolution unavailable: {exc}"}
        try:
            token = _flowsint_token()
        except Exception as exc:  # noqa: BLE001 - surface as error
            return {"status": "error", "error": f"failed to mint Flowsint token: {exc}"}
        try:
            result = entity_resolution.resolve_sketch(
                sketch_id, node_id, FLOWSINT_API_BASE, token,
                use_llm=use_llm, propose_only=propose_only,
            )
            # The service account may lack access to this
            # investigation (403). Retry once as the requesting
            # investigator, who owns it.
            requester_email = str(body.get("requester_email") or "").strip()
            if (
                result.get("error_code") == "investigation_access_denied"
                and requester_email
            ):
                logger.info(
                    "Merge graph fetch denied for service account; "
                    "retrying as requester %s", requester_email,
                )
                result = entity_resolution.resolve_sketch(
                    sketch_id, node_id, FLOWSINT_API_BASE,
                    _minted_token_for(requester_email),
                    use_llm=use_llm, propose_only=propose_only,
                )
                result["retried_as_requester"] = True
            return result
        except Exception as exc:  # noqa: BLE001 - return the failure, never crash
            logger.exception("Merge resolution failed")
            return {"status": "error", "error": str(exc)}

    def _handle_execute_merge_candidate(
        self, body: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Execute one investigator-approved merge candidate.

        POST {"candidate_id", "sketch_id", "node_a_uuid", "node_b_uuid"}.
        The Flowsint API calls this after an investigator approves the
        candidate; execution merges the pair and reconciles the graph,
        returning success / partial_failure / failed with warnings.
        """
        sketch_id = str(body.get("sketch_id") or "").strip()
        node_a_uuid = str(body.get("node_a_uuid") or "").strip()
        node_b_uuid = str(body.get("node_b_uuid") or "").strip()
        if not sketch_id or not node_a_uuid or not node_b_uuid:
            return {"status": "failed",
                    "warnings": ["sketch_id, node_a_uuid, node_b_uuid required"]}
        try:
            import entity_resolution
        except ImportError as exc:
            return {"status": "failed",
                    "warnings": [f"entity_resolution unavailable: {exc}"]}
        try:
            token = _flowsint_token()
        except Exception as exc:  # noqa: BLE001
            return {"status": "failed",
                    "warnings": [f"Flowsint token unavailable: {exc}"]}
        try:
            return entity_resolution.execute_merge_candidate(
                sketch_id, node_a_uuid, node_b_uuid, FLOWSINT_API_BASE, token
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Merge candidate execution failed")
            return {"status": "failed", "warnings": [str(exc)]}

    def _handle_ftn(self, body: Dict[str, Any]) -> Dict[str, Any]:
        first = str(body.get("first") or "").strip()
        middle = str(body.get("middle") or "").strip()
        last = str(body.get("last") or "").strip()
        citystatezip = str(body.get("citystatezip") or "").strip()
        age = body.get("age")
        if not first or not last:
            return {"status": "error", "error": "first and last are required"}
        if isinstance(age, str):
            try:
                age = int(age)
            except ValueError:
                age = None
        logger.info("FamilyTreeNow lookup: %s %s %s (%s)", first, middle, last, citystatezip)
        try:
            import ftn
        except ImportError as exc:
            return {"status": "error", "error": f"ftn module unavailable: {exc}"}
        try:
            return ftn.search_person(
                first, middle, last, citystatezip, age=age,
                subject_facts=_subject_facts(body),
            )
        except Exception as exc:  # noqa: BLE001 - return the failure, never crash
            logger.exception("FTN lookup failed")
            return {"status": "error", "error": str(exc)}


def main() -> None:
    """Serve the OSINT host API until stopped."""
    server = ThreadingHTTPServer((HOST, PORT), _Handler)
    logger.info("OSINT host API listening on %s:%d", HOST, PORT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
