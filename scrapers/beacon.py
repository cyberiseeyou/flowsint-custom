"""Beacon Schneider (beacon.schneidercorp.com) scraper for Flowsint / Maltego.

Two lookups, both via the same global-search API:
  * search by name   -> parcels owned by a person
  * search by address -> the parcel at an address

The search API returns the parcel ID + city/county/state, but redacts the
address and owner name as "[LIMITED ACCESS]". The full record comes from
the parcel report page (the /portal/... link, which redirects to
Application.aspx) — parsed into structured data: parcel/tax IDs, address,
legal description, acreage, class, taxing district, deeded owner (+ mailing
address), site details, dwelling details (year built, beds, baths, area,
grade, condition), improvements, transfer history, assessed values, and
the property photos + building sketch (blueprint).

Browser: Mat's live Chrome via CDP (Chrome DevTools Protocol) when
available, falling back to Scrapling StealthyFetcher with a headful
real Chrome under Xvfb and a persistent profile (the TPS/FTN structure).

Why CDP: Beacon is behind Cloudflare, and Cloudflare only issues a
working cf_clearance to a browser it trusts — Mat's own Chrome, with
his cookies, extensions, and fingerprint. Copying his profile does NOT
work: Chrome's cookies are encrypted with a keyring key, and a copied
profile shows 0 cookies (decryption fails outside his desktop session).
Injected HAR cookies are IP/session-bound and get invalidated within
minutes. Connecting to his RUNNING Chrome via CDP uses his actual
browser session — no copying, no decryption, no profile lock. Chrome
must be launched with --remote-debugging-port=9222 (set in
~/.local/share/applications/google-chrome.desktop, which overrides the
system launcher). The scraper opens a tab in his browser; he will see it.

The property photos + sketch are hosted on Azure Blob Storage
(venturi.blob.core.windows.net) with short-lived SAS tokens, NOT behind
Cloudflare, so those are downloaded with plain curl and saved to
data/beacon/<parcel_id>/ (the SAS URLs expire ~24h after the page loads).
"""

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from lxml import html as lxml_html
from scrapling.fetchers import StealthyFetcher

from name_variants import (
    born_to_yyyy_mm,
    extract_street_address,
    name_variants,
    now_iso,
    split_name,
)

BASE = "https://beacon.schneidercorp.com"
PROFILE_DIR = Path(os.environ.get(
    "BEACON_PROFILE_DIR", str(Path.home() / ".maltego" / "beacon" / "_beacon_profile")
)).expanduser()
MEDIA_DIR = Path(os.environ.get(
    "BEACON_MEDIA_DIR",
    str(Path.home() / "Projects" / "OSINT_TOOLS" / "maltego" / "tps_project" / "data" / "beacon"),
)).expanduser()

_BROWSER_KWARGS = dict(
    headless=False,
    block_webrtc=True,
    hide_canvas=True,
    google_search=True,
    disable_resources=True,
    network_idle=False,
    timeout=60000,
    retries=2,
    retry_delay=5,
    real_chrome=True,
    user_data_dir=str(PROFILE_DIR),
)

# Vigo County, IN (AppID 99, LayerID 962, PageID 611) — the portal link
# from search results already carries these; kept for reference.
DEFAULT_PORTAL = "/portal/99/962/611/{parcel_id}"


def _clean(text: Optional[str]) -> str:
    """Collapse whitespace and strip."""
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def _fetch_cdp(browser: Any, url: str) -> Dict[str, Any]:
    """Fetch a URL through an already-connected CDP browser.

    API URLs (/api/...) are fetched with fetch() inside the page so the
    raw JSON is returned; navigating to a JSON URL wraps it in HTML.
    Report pages are navigated to and waited on until network idle,
    because their tables are populated by AJAX after the initial load.
    """
    ctx = browser.contexts[0]
    page = ctx.new_page()
    try:
        if "/api/" in url:
            # Warm up on the homepage first (establishes the session).
            page.goto(f"{BASE}/", timeout=60000, wait_until="domcontentloaded")
            page.wait_for_timeout(2000)
            result = page.evaluate(
                """async (u) => {
                    const r = await fetch(u, {headers: {'accept': 'application/json'}});
                    const t = await r.text();
                    return {status: r.status, body: t};
                }""",
                url,
            )
            return {"status": result["status"], "html": result["body"], "error": None}
        resp = page.goto(url, timeout=60000, wait_until="domcontentloaded")
        # The report tables are populated by AJAX after the initial
        # load; wait for network idle so the values are present.
        try:
            page.wait_for_load_state("networkidle", timeout=30000)
        except Exception:
            pass
        page.wait_for_timeout(2000)
        html = page.content()
        status = resp.status if resp else 0
        return {"status": status, "html": html, "error": None}
    finally:
        page.close()


def _fetch_stealth(url: str) -> Dict[str, Any]:
    """Fallback fetch via the headful StealthyFetcher profile."""
    try:
        page = StealthyFetcher.fetch(url, follow_redirects=True, **_BROWSER_KWARGS)
    except Exception as exc:  # noqa: BLE001 - return the failure
        return {"status": 0, "html": "", "error": str(exc)}
    html = page.html_content or ""
    return {"status": page.status, "html": html, "error": None}


def _fetch(url: str) -> Dict[str, Any]:
    """Fetch a URL. Uses Mat's Chrome via CDP (launching it if needed,
    closing it afterwards if this code launched it); falls back to the
    headful StealthyFetcher profile. Returns {status, html}."""
    try:
        from chrome_cdp import ChromeSession

        with ChromeSession() as browser:
            return _fetch_cdp(browser, url)
    except Exception:
        pass
    return _fetch_stealth(url)


def _forbidden_error() -> str:
    return (
        "Beacon returned 403 (Cloudflare challenge). Mat's Chrome must be "
        "running with --remote-debugging-port=9222 (restart Chrome from the "
        "desktop launcher) so the scraper can use his live browser session, "
        "or the session cookies in the profile have expired."
    )


def _fetch_any(browser: Any, url: str) -> Dict[str, Any]:
    """Fetch a URL through the CDP browser if given, else StealthyFetcher."""
    if browser is not None:
        try:
            return _fetch_cdp(browser, url)
        except Exception:
            pass
    return _fetch_stealth(url)


def _warm_up(browser: Any) -> None:
    """Warm up on the homepage (establishes session/cookies like a human).

    Same pattern as the FamilyTreeNow scraper: hit the main page first so
    the profile's session is established and Cloudflare sees a normal
    browsing sequence (homepage -> search -> report), not a cold API hit.
    """
    _fetch_any(browser, f"{BASE}/")
    time.sleep(2)


def _search_with(browser: Any, query: str) -> Dict[str, Any]:
    """Run a Beacon global search using an existing browser session.

    Returns {"status", "parcels": [...], "error"}. Each parcel:
    parcel_id, alternate_id, city, county, state, assessed_value, url.
    Address/owner are "[LIMITED ACCESS]" in search results — use
    fetch_report() for the full record.
    """
    url = f"{BASE}/api/v4/globalsearch/basic/{quote(query)}"
    _warm_up(browser)
    resp = _fetch_any(browser, url)
    if resp["error"]:
        return {"status": "error", "error": resp["error"], "parcels": []}
    if resp["status"] == 403 or "Just a moment" in resp["html"][:200]:
        return {"status": "error", "error": _forbidden_error(), "parcels": []}
    if resp["status"] != 200:
        return {"status": "error", "error": f"search HTTP {resp['status']}", "parcels": []}
    try:
        data = json.loads(resp["html"])
    except ValueError:
        return {"status": "error", "error": "search returned non-JSON", "parcels": []}
    fields = [f.get("name") for f in data.get("fields", [])]
    parcels: List[Dict[str, Any]] = []
    for row in data.get("data", []) or []:
        rec = dict(zip(fields, row))
        parcel_id = str(rec.get("ParcelID") or "")
        if not parcel_id:
            continue
        parcels.append({
            "parcel_id": parcel_id,
            "alternate_id": str(rec.get("AlternateID") or ""),
            "city": str(rec.get("City") or ""),
            "county": str(rec.get("Area") or ""),
            "state": str(rec.get("State") or ""),
            "assessed_value": str(rec.get("AssessedValue") or ""),
            "url": str(rec.get("Url") or ""),
        })
    if not parcels:
        return {"status": "no_results", "parcels": []}
    return {"status": "success", "parcels": parcels}


def _parse_label_tables(tree: Any) -> Dict[str, str]:
    """Parse every tabular-data-two-column table into label -> value.

    The value cell may contain a </br> separating street from city
    ("1911 SPANG AVE</br>TERRE HAUTE IN 47805"); the raw HTML is
    pre-processed (</br> -> newline) before parsing so the break survives.
    The label cell may be a <th> or a <td> — the live DOM (via CDP)
    renders labels as <th>, while the raw server HTML uses <td>.
    """
    out: Dict[str, str] = {}
    for table in tree.xpath("//table[contains(@class, 'tabular-data-two-column')]"):
        for tr in table.xpath(".//tr"):
            cells = tr.xpath("./td|./th")
            if len(cells) < 2:
                continue
            label = _clean(cells[0].text_content())
            value_text = cells[1].text_content()
            value = "\n".join(
                re.sub(r"\s+", " ", ln).strip()
                for ln in value_text.splitlines()
            ).strip()
            if label and value:
                out[label] = value
    return out


def _parse_owner(tree: Any) -> Dict[str, Any]:
    """Parse the Owner section (Deeded Owner + mailing address).

    The owner name and address live in spans whose IDs end in
    _lnkOwnerName_lblSearch and _lblOwnerAddress.
    """
    owner: Dict[str, Any] = {"name": "", "mailing_address": ""}
    name_nodes = tree.xpath("//span[contains(@id, '_lnkOwnerName_lblSearch')]")
    if name_nodes:
        owner["name"] = _clean(name_nodes[0].text_content())
    addr_nodes = tree.xpath("//span[contains(@id, '_lblOwnerAddress')]")
    if addr_nodes:
        raw = lxml_html.tostring(addr_nodes[0], encoding="unicode")
        raw = re.sub(r"</?br\s*/?>", " ", raw, flags=re.IGNORECASE)
        owner["mailing_address"] = _clean(lxml_html.fromstring(raw).text_content())
    return owner


def _parse_transfers(tree: Any) -> List[Dict[str, Any]]:
    """Parse the Transfer History table into sale records.

    The table has headers Date/Grantor/Grantee/Document #/Deed-Type/Amount.
    The date appears as a header cell in the last column (an artifact of
    the ASP.NET grid), so it is read from the header row, not the data row.
    """
    transfers: List[Dict[str, Any]] = []
    for table in tree.xpath("//table"):
        hdrs = [
            _clean(c.text_content())
            for c in table.xpath(".//th")
        ]
        if not hdrs or "Grantee" not in hdrs or "Document #" not in hdrs:
            continue
        # The date is the last header cell (after "Amount").
        date = hdrs[-1] if re.match(r"\d{1,2}/\d{1,2}/\d{4}", hdrs[-1]) else ""
        for tr in table.xpath(".//tr"):
            cells = [_clean(c.text_content()) for c in tr.xpath("./td")]
            if len(cells) < 5:
                continue
            # Cells: [grantor, grantee, document, deed type, amount]
            grantor, grantee, doc, deed, amount = cells[0], cells[1], cells[2], cells[3], cells[4]
            if not grantee and not doc:
                continue
            transfers.append({
                "date": date,
                "grantor": grantor,
                "grantee": grantee,
                "document": doc,
                "deed_type": deed,
                "amount": amount,
            })
    return transfers


def _parse_valuation(tree: Any) -> Dict[str, Any]:
    """Parse the Valuation table (assessed values by year).

    The table's first row is the header: "Assessed Year | 2026 | 2025 | ...".
    Each data row's label is a <th> (row header); values are <td> cells.
    """
    val: Dict[str, Any] = {"years": [], "land": {}, "improvements": {}, "total": {}}
    for table in tree.xpath("//table"):
        rows = table.xpath(".//tr")
        if not rows:
            continue
        header = [_clean(c.text_content()) for c in rows[0].xpath("./th|./td")]
        if not header or header[0] != "Assessed Year":
            continue
        years = [h for h in header[1:] if re.match(r"\d{4}", h)]
        if not years:
            continue
        val["years"] = years
        for tr in rows[1:]:
            label_nodes = tr.xpath("./th")
            label = _clean(label_nodes[0].text_content()) if label_nodes else ""
            cells = [_clean(c.text_content()) for c in tr.xpath("./td")]
            if not label or not cells:
                continue
            key = None
            if label == "Land":
                key = "land"
            elif label == "Improvements":
                key = "improvements"
            elif label == "Total Valuation":
                key = "total"
            if key:
                for year, amt in zip(years, cells):
                    val[key][year] = amt.replace("$", "").replace(",", "")
        break
    return val


def _parse_media(tree: Any) -> Dict[str, Any]:
    """Extract the property photos and building sketch (blueprint) URLs.

    Photos and the sketch are hosted on Azure Blob Storage
    (venturi.blob.core.windows.net) with short-lived SAS tokens
    (the URLs in a report expire ~24h after the page is generated).
    The URLs are returned here; download_media() saves local copies.
    """
    media: Dict[str, Any] = {"photos": [], "sketch": ""}
    for img in tree.xpath("//img"):
        src = img.get("src", "")
        alt = (img.get("alt") or "").lower()
        if "venturi.blob.core.windows.net" not in src:
            continue
        if "sketch" in alt or "floor plan" in alt or "blueprint" in alt:
            media["sketch"] = src
        elif "photo" in alt:
            media["photos"].append(src)
    return media


def _download_one(url: str, path: Path) -> bool:
    """Download one image with curl; fix the extension from the file magic.

    The media is on Azure Blob Storage, NOT behind Cloudflare, so plain
    curl works. The sketch is served as PNG but the URL has no extension.
    """
    try:
        resp = subprocess.run(
            ["curl", "-s", "-m", "60", "-o", str(path), url],
            capture_output=True, timeout=90,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    if resp.returncode != 0 or not path.exists() or path.stat().st_size < 1000:
        return False
    magic = path.read_bytes()[:8]
    if magic[:8] == b"\x89PNG\r\n\x1a\n" and path.suffix.lower() != ".png":
        path.rename(path.with_suffix(".png"))
    return True


def download_media(parcel_id: str, media: Dict[str, Any]) -> Dict[str, Any]:
    """Download the parcel photos + sketch to MEDIA_DIR/<parcel_id>/.

    Returns {"photos": [local paths], "sketch": local path}.
    The SAS URLs expire, so the local copies are the durable record.
    """
    safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", parcel_id)
    out_dir = MEDIA_DIR / safe_id
    out_dir.mkdir(parents=True, exist_ok=True)
    saved: Dict[str, Any] = {"photos": [], "sketch": ""}
    for i, url in enumerate(media.get("photos", [])):
        path = out_dir / f"photo_{i}.jpg"
        if _download_one(url, path):
            saved["photos"].append(str(path))
    sketch_url = media.get("sketch", "")
    if sketch_url:
        path = out_dir / "sketch.jpg"
        if _download_one(sketch_url, path):
            png = path.with_suffix(".png")
            saved["sketch"] = str(png if png.exists() else path)
    return saved


def _parse_address(raw: str) -> Dict[str, str]:
    """Parse the Property Address value into fields.

    The value carries a newline where the </br> was: line 1 is the street
    ("1911 SPANG AVE"), line 2 is "TERRE HAUTE IN 47805". Splitting on
    the newline is reliable; a regex over the merged text cannot tell
    where the street ends and the city begins.
    """
    addr = {"street": "", "city": "", "state": "", "zip": ""}
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if len(lines) >= 2:
        addr["street"] = lines[0].title()
        m = re.match(r"(.+?)\s+([A-Z]{2})\s+(\d{5}(?:-\d{4})?)", lines[1])
        if m:
            addr["city"] = m.group(1).strip().title()
            addr["state"] = m.group(2)
            addr["zip"] = m.group(3)
        return addr
    text = _clean(raw.replace("\n", " "))
    m = re.match(
        r"(.+?)\s+([A-Za-z .']+?)\s+([A-Z]{2})\s+(\d{5}(?:-\d{4})?)",
        text,
    )
    if m:
        addr["street"] = m.group(1).strip().title()
        addr["city"] = m.group(2).strip().title()
        addr["state"] = m.group(3)
        addr["zip"] = m.group(4)
    else:
        addr["street"] = text
    return addr


def parse_report_html(html: str) -> Dict[str, Any]:
    """Parse a Beacon parcel report page into structured data.

    Beacon uses </br> (an invalid closing tag for a void element) to
    separate street from city/state/zip, and lxml's parser drops it
    entirely, merging the two lines. The raw HTML is pre-processed first:
    every <br>/<br/>/</br> becomes a newline so the break survives parsing.
    """
    html = re.sub(r"</?br\s*/?>", "\n", html, flags=re.IGNORECASE)
    tree = lxml_html.fromstring(html)
    labels = _parse_label_tables(tree)
    owner = _parse_owner(tree)
    transfers = _parse_transfers(tree)
    valuation = _parse_valuation(tree)
    media = _parse_media(tree)
    address = _parse_address(labels.get("Property Address", ""))
    report: Dict[str, Any] = {
        "parcel_id": labels.get("Parcel ID", ""),
        "tax_id": labels.get("Tax ID", ""),
        "section_plat": labels.get("Section Plat", ""),
        "neighborhood": labels.get("Neighborhood", ""),
        "address": address,
        "legal_description": labels.get("Legal Description", ""),
        "acreage": labels.get("Acreage", ""),
        "legal_acres": labels.get("Legal Acres", ""),
        "legal_sq_ft": labels.get("Legal Sq Ft", ""),
        "class": labels.get("Class", ""),
        "taxing_district": labels.get("Taxing District", ""),
        "taxing_rate": labels.get("Taxing Rate", ""),
        "owner": owner,
        "dwelling": {
            "building_type": labels.get("Building Type", ""),
            "year_built": labels.get("Year Built", ""),
            "effective_year_built": labels.get("Effective Year Built", ""),
            "grade": labels.get("Grade", ""),
            "condition": labels.get("Condition", ""),
            "story_height": labels.get("Story Height", ""),
            "bed_rooms": labels.get("Bed Rooms", ""),
            "finished_rooms": labels.get("Finished Rooms", ""),
            "full_baths": labels.get("Full Baths", ""),
            "half_baths": labels.get("Half Baths", ""),
            "finished_area": labels.get("Finished Area", ""),
            "foundation": labels.get("Foundation", ""),
            "heat_type": labels.get("Heat Type", ""),
            "garage_type": labels.get("Garage Type", ""),
            "garage_sqft": labels.get("Garage Sqft", ""),
        },
        "transfers": transfers,
        "valuation": valuation,
        "media": media,
        "media_files": {"photos": [], "sketch": ""},
        "collected_at": now_iso(),
    }
    return report


def search(query: str) -> Dict[str, Any]:
    """Run a Beacon global search (name or address) and return parcels.

    Opens a Chrome session (connects to Mat's running Chrome, or launches
    one and closes it when done) and runs the search inside it.
    """
    try:
        from chrome_cdp import ChromeSession

        with ChromeSession() as browser:
            return _search_with(browser, query)
    except Exception:
        return _search_with(None, query)


def _fetch_report_with(browser: Any, parcel_id: str, portal_url: str = "") -> Dict[str, Any]:
    """Fetch the full parcel report using an existing browser session."""
    url = BASE + portal_url if portal_url else BASE + DEFAULT_PORTAL.format(parcel_id=parcel_id)
    _warm_up(browser)
    resp = _fetch_any(browser, url)
    if resp["error"]:
        return {"status": "error", "error": resp["error"]}
    if resp["status"] == 403 or "Just a moment" in resp["html"][:200]:
        return {"status": "error", "error": _forbidden_error()}
    if resp["status"] != 200:
        return {"status": "error", "error": f"report HTTP {resp['status']}"}
    report = parse_report_html(resp["html"])
    if not report.get("parcel_id"):
        return {"status": "error", "error": "report page did not contain parcel data"}
    report["status"] = "success"
    report["report_url"] = url
    # Download the photos + sketch now — the SAS URLs expire within ~24h.
    report["media_files"] = download_media(
        report["parcel_id"], report.get("media", {})
    )
    return report


def fetch_report(parcel_id: str, portal_url: str = "") -> Dict[str, Any]:
    """Fetch the full parcel report for a parcel ID.

    Uses the /portal/... link from search results (or the default Vigo
    County portal path). Follows the redirect to Application.aspx.
    Opens a Chrome session (connects to Mat's running Chrome, or launches
    one and closes it when done).
    """
    try:
        from chrome_cdp import ChromeSession

        with ChromeSession() as browser:
            return _fetch_report_with(browser, parcel_id, portal_url)
    except Exception:
        return _fetch_report_with(None, parcel_id, portal_url)


def _search_and_report(browser: Any, query: str, prefer_state: str = "Indiana") -> Dict[str, Any]:
    """Search + fetch the best parcel's report in one browser session.

    Beacon is multi-county: a name search can return parcels from many
    states. Prefer parcels in Vigo County / Terre Haute (Mat's area),
    then Indiana, then others — keeping API order within each tier.
    Try up to 5 parcels in order until one returns a report that
    parses; the first result is not always a parseable Vigo County
    parcel (e.g. James Behnke's first hit is in Jessamine County, KY).
    """
    result = _search_with(browser, query)
    if result["status"] != "success":
        return result
    parcels = result["parcels"]

    def _tier(p: Dict[str, Any]) -> int:
        county = (p.get("county") or "").lower()
        city = (p.get("city") or "").lower()
        state = (p.get("state") or "").lower()
        if "vigo" in county or "terre haute" in city:
            return 0
        if state == prefer_state.lower():
            return 1
        return 2

    parcels = sorted(parcels, key=_tier)
    last_error: Dict[str, Any] = {"status": "report_error", "error": "no parcel report parsed", "parcels": parcels}
    for parcel in parcels[:5]:
        # Pause before opening the report (Cloudflare watches click timing).
        time.sleep(3)
        report = _fetch_report_with(browser, parcel["parcel_id"], parcel.get("url", ""))
        if report.get("status") == "success":
            return {"status": "success", "parcels": parcels, "parcel": report}
        last_error = {"status": "report_error", "error": report.get("error"), "parcels": parcels}
    return last_error


def fetch_report_by_url(direct_url: str) -> Dict[str, Any]:
    """Fetch a parcel report directly from its stored report URL.

    The portal path is recovered from the URL (the report URL
    Beacon redirects through); the parcel ID is recovered from
    the path tail when present.
    """
    from urllib.parse import urlparse

    parsed = urlparse(direct_url or "")
    portal_url = parsed.path or ""
    if parsed.query:
        portal_url = f"{portal_url}?{parsed.query}"
    tail = portal_url.rstrip("/").rsplit("/", 1)[-1]
    parcel_id = tail if re.search(r"\d", tail or "") else ""
    try:
        from chrome_cdp import ChromeSession

        with ChromeSession() as browser:
            return _fetch_report_with(browser, parcel_id, portal_url)
    except Exception:
        return _fetch_report_with(None, parcel_id, portal_url)


def _tokens(text: str) -> set:
    """Lowercase alphanumeric tokens of a name/address string."""
    return {
        t for t in re.split(r"[^a-z0-9]+", (text or "").lower()) if t
    }


def direct_fetch(
    direct_url: str,
    expect_name: str = "",
    expect_street: str = "",
) -> Dict[str, Any]:
    """Direct-fetch a stored Beacon report URL; verify, never search.

    The fetched parcel must still corroborate the lookup: an
    expected owner name needs first+last token agreement with
    the parcel owner, an expected street needs its house
    number + a street token in the parcel address. A
    contradicting parcel returns ``no_match`` with a
    ``direct_verdict`` so the caller flags the URL suspect.
    """
    report = fetch_report_by_url(direct_url)
    result: Dict[str, Any] = {
        "direct_fetch": True,
        "direct_url": direct_url,
        "record_url": report.get("report_url") or direct_url,
        "parcels": [],
    }
    if report.get("status") != "success":
        result.update({
            "status": report.get("status") or "error",
            "error": report.get("error") or "direct report fetch failed",
            "direct_verdict": {
                "verified": False,
                "reasons": ["direct-fetched report could not be read"],
            },
        })
        return result
    reasons: List[str] = []
    verified = True
    if expect_name:
        owner = ((report.get("owner") or {}).get("name") or "")
        want = _tokens(expect_name)
        have = _tokens(owner)
        if len(want) >= 2 and want <= have:
            reasons.append("parcel owner matches expected name")
        else:
            verified = False
            reasons.append(
                f"parcel owner '{owner}' does not match '{expect_name}'"
            )
    if expect_street:
        street = ((report.get("address") or {}).get("street") or "")
        want = _tokens(extract_street_address(expect_street) or expect_street)
        have = _tokens(street)
        numbers = {t for t in want if t.isdigit()}
        if want and numbers <= have and len(want & have) >= 2:
            reasons.append("parcel street matches expected address")
        else:
            verified = False
            reasons.append(
                f"parcel street '{street}' does not match '{expect_street}'"
            )
    result["direct_verdict"] = {"verified": verified, "reasons": reasons}
    if not verified:
        result["status"] = "no_match"
        result["error"] = (
            "Direct-fetched parcel failed verification: "
            + "; ".join(reasons)
        )
        return result
    result["status"] = "success"
    result["parcel"] = report
    return result


def search_by_name(name: str) -> Dict[str, Any]:
    """Search Beacon by owner name; returns the best parcel's full report.

    One Chrome session for the whole lookup (connects to Mat's running
    Chrome, or launches one and closes it when done).

    Nickname fallback: if the first name is a known nickname (e.g. Jim)
    and the search returns no results, retry with the formal name
    (James). The result records which name was actually searched.
    """
    parts = split_name(name)
    queries = name_variants(parts["first"], parts["last"])
    if not queries:
        queries = [name]

    def _try_all(browser: Any) -> Dict[str, Any]:
        last_result: Dict[str, Any] = {"status": "no_results", "parcels": []}
        for q in queries:
            result = _search_and_report(browser, q)
            if result.get("status") == "success":
                result["searched_name"] = q
                result["name_variant_used"] = q != name
                result["requested_name"] = name
                return result
            last_result = result
        last_result["searched_name"] = queries[-1]
        last_result["name_variant_used"] = len(queries) > 1
        last_result["requested_name"] = name
        last_result["name_variants_tried"] = queries
        return last_result

    try:
        from chrome_cdp import ChromeSession

        with ChromeSession() as browser:
            return _try_all(browser)
    except Exception:
        return _try_all(None)


def _parse_expected_city_state(address: str) -> Dict[str, str]:
    """Extract expected city/state from a full address string, if present."""
    out = {"city": "", "state": ""}
    if not address:
        return out
    parts = [p.strip() for p in address.split(",")]
    if len(parts) >= 2:
        out["city"] = parts[1]
    if len(parts) >= 3:
        m = re.match(r"^([A-Z]{2})\b", parts[2])
        if m:
            out["state"] = m.group(1)
    return out


def search_by_address(address: str) -> Dict[str, Any]:
    """Search Beacon by property address; returns the parcel's full report.

    Sends ONLY the street address to Beacon (never city/state/zip).
    After fetching the parcel, the parcel's city/state (from the report)
    is compared with the city/state in the input address when present:
    ``city_state_verified`` is True on a match; on a mismatch the
    parcel's city/state are kept and the mismatch is flagged in
    ``city_state_mismatch`` for review (never silently overwritten).

    One Chrome session for the whole lookup.
    """
    street = extract_street_address(address)
    if not street:
        street = address
    expected = _parse_expected_city_state(address)

    def _run(browser: Any) -> Dict[str, Any]:
        result = _search_and_report(browser, street)
        if result.get("status") != "success":
            result["searched_address"] = street
            result["requested_address"] = address
            return result
        parcel = result.get("parcel", {})
        addr = parcel.get("address") or {}
        parcel_city = (addr.get("city") or "").strip()
        parcel_state = (addr.get("state") or "").strip()
        if expected["city"] and parcel_city:
            verified = parcel_city.lower() == expected["city"].lower()
            if expected["state"] and parcel_state:
                verified = verified and parcel_state.upper() == expected["state"].upper()
            parcel["city_state_verified"] = verified
            if not verified:
                parcel["city_state_mismatch"] = {
                    "expected_city": expected["city"],
                    "expected_state": expected["state"],
                    "parcel_city": parcel_city,
                    "parcel_state": parcel_state,
                }
        else:
            # No expected city/state to check against; the parcel's own
            # city/state are authoritative.
            parcel["city_state_verified"] = True
        result["searched_address"] = street
        result["requested_address"] = address
        return result

    try:
        from chrome_cdp import ChromeSession

        with ChromeSession() as browser:
            return _run(browser)
    except Exception:
        return _run(None)
