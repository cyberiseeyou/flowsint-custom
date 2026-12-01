"""Phone validation + format-variant search (T90 + T11).

T90 (reverse phone validator): local libphonenumber analysis
(validity, line type, region, timezones, original carrier) merged
with ThisNumber's free assignment data (rate center, prefix carrier,
caller-type/spam signals). ThisNumber's owner identity block is an
ad-funnel teaser and is deliberately ignored — only data actually
returned free is used.

T11 (format-variant search): generates every punctuation variant of
a number and searches each quoted variant, because people-search
indexes and web pages store numbers in inconsistent formats. Results
are deduplicated evidence (title/URL/snippet), not bare links.

Fetches follow Mat's stealth pattern: in-page fetch() from a tab in
his real Chrome via CDP (real fingerprint, same-origin), with a
plain-HTTP browser-UA fallback only when CDP is unavailable.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus

THISNUMBER_BASE = "https://www.thisnumber.com"
DDG_HTML = "https://html.duckduckgo.com/html/?q="


def normalize_phone(raw: str) -> Dict[str, Any]:
    """Normalize and analyze a phone number with libphonenumber.

    Args:
        raw: Phone number in any format.

    Returns:
        Dict: input, e164, national, international, valid, possible,
        line_type, region, country_code, timezones, carrier,
        area_code, exchange, subscriber, variants, error.
    """
    result: Dict[str, Any] = {
        "input": raw, "e164": None, "national": None, "international": None,
        "valid": False, "possible": False, "line_type": None, "region": None,
        "country_code": None, "timezones": [], "carrier": None,
        "area_code": None, "exchange": None, "subscriber": None,
        "variants": [], "error": None,
    }
    digits = re.sub(r"\D", "", raw or "")
    if not digits:
        result["error"] = "empty number"
        return result
    try:
        import phonenumbers
        from phonenumbers import carrier as pn_carrier
        from phonenumbers import geocoder, timezone as pn_tz

        parsed = None
        for candidate in (raw, "+" + digits, digits):
            try:
                parsed = phonenumbers.parse(candidate, "US" if not candidate.startswith("+") else None)
                break
            except phonenumbers.NumberParseException:
                continue
        if parsed is None:
            result["error"] = "unparseable number"
            return result
        result["valid"] = phonenumbers.is_valid_number(parsed)
        result["possible"] = phonenumbers.is_possible_number(parsed)
        result["e164"] = phonenumbers.format_number(
            parsed, phonenumbers.PhoneNumberFormat.E164)
        result["national"] = phonenumbers.format_number(
            parsed, phonenumbers.PhoneNumberFormat.NATIONAL)
        result["international"] = phonenumbers.format_number(
            parsed, phonenumbers.PhoneNumberFormat.INTERNATIONAL)
        result["country_code"] = parsed.country_code
        result["region"] = geocoder.description_for_number(parsed, "en") or None
        result["timezones"] = list(pn_tz.time_zones_for_number(parsed))
        result["carrier"] = pn_carrier.name_for_number(parsed, "en") or None
        type_map = {
            phonenumbers.PhoneNumberType.MOBILE: "mobile",
            phonenumbers.PhoneNumberType.FIXED_LINE: "landline",
            phonenumbers.PhoneNumberType.FIXED_LINE_OR_MOBILE: "fixed_or_mobile",
            phonenumbers.PhoneNumberType.VOIP: "voip",
            phonenumbers.PhoneNumberType.TOLL_FREE: "toll_free",
            phonenumbers.PhoneNumberType.PREMIUM_RATE: "premium",
            phonenumbers.PhoneNumberType.PAGER: "pager",
        }
        result["line_type"] = type_map.get(
            phonenumbers.number_type(parsed), "unknown")
        national_digits = re.sub(r"\D", "", result["national"] or "")
        if parsed.country_code == 1 and len(national_digits) == 10:
            result["area_code"] = national_digits[:3]
            result["exchange"] = national_digits[3:6]
            result["subscriber"] = national_digits[6:]
    except ImportError:
        # Fallback NANP parsing when phonenumbers is unavailable.
        if len(digits) == 11 and digits.startswith("1"):
            digits = digits[1:]
        if len(digits) == 10:
            result["valid"] = digits[0] not in "01" and digits[3] not in "01"
            result["possible"] = True
            result["e164"] = "+1" + digits
            result["national"] = f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"
            result["international"] = f"+1 {digits[:3]}-{digits[3:6]}-{digits[6:]}"
            result["country_code"] = 1
            result["area_code"], result["exchange"], result["subscriber"] = (
                digits[:3], digits[3:6], digits[6:])
        else:
            result["error"] = "phonenumbers unavailable and not NANP"
            return result
    result["variants"] = format_variants(result)
    return result


def format_variants(normalized: Dict[str, Any]) -> List[str]:
    """All common punctuation variants of a NANP number."""
    area, exch, sub = (
        normalized.get("area_code"), normalized.get("exchange"),
        normalized.get("subscriber"),
    )
    if not (area and exch and sub):
        e164 = normalized.get("e164")
        return [e164] if e164 else []
    return [
        f"{area}-{exch}-{sub}",
        f"({area}) {exch}-{sub}",
        f"{area}{exch}{sub}",
        f"{area}.{exch}.{sub}",
        f"+1 {area}-{exch}-{sub}",
        f"1-{area}-{exch}-{sub}",
        f"+1{area}{exch}{sub}",
        f"{area} {exch} {sub}",
    ]


def _fetch_cdp(browser: Any, url: str, origin: str) -> Optional[str]:
    """Fetch a URL via in-page fetch() from a tab on the same origin."""
    ctx = browser.contexts[0]
    page = ctx.new_page()
    try:
        page.goto(origin, wait_until="domcontentloaded", timeout=45000)
        text = page.evaluate(
            """async (u) => {
                const r = await fetch(u, {credentials: 'include'});
                return await r.text();
            }""",
            url,
        )
        return text if isinstance(text, str) and len(text) > 200 else None
    except Exception:
        return None
    finally:
        page.close()


def _fetch_http(url: str) -> Optional[str]:
    """Plain-HTTP fallback fetch with a browser user agent."""
    import urllib.request

    req = urllib.request.Request(url, headers={
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml",
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        return None


def fetch_stealth(url: str, origin: str) -> Optional[str]:
    """Fetch via Mat's Chrome CDP, falling back to plain HTTP."""
    try:
        from chrome_cdp import ChromeSession

        with ChromeSession() as browser:
            text = _fetch_cdp(browser, url, origin)
            if text:
                return text
    except Exception:
        pass
    return _fetch_http(url)


def parse_thisnumber(html: str) -> Dict[str, Any]:
    """Parse ThisNumber assignment data (carrier/rate center/spam).

    The owner-name/address block on the page is a teaser funnel and
    is ignored; only fields actually returned are extracted.
    """
    cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html or "", flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", cleaned)
    text = re.sub(r"\s+", " ", text)
    out: Dict[str, Any] = {
        "country": None, "location": None, "rate_center": None,
        "carrier": None, "caller_types": {}, "complaints": None,
    }

    def grab(label: str) -> Optional[str]:
        m = re.search(rf"{label}\s*:?\s*([A-Za-z0-9 .,'&/()-]{{2,70}}?)(?=\s+(?:Country|Location|Rate Center|Carrier|Phone Type|Owner|Continue|Report|FTC|Comments|$))", text)
        return m.group(1).strip() if m else None

    out["country"] = grab("Country")
    out["location"] = grab("Location")
    out["rate_center"] = grab("Rate Center")
    out["carrier"] = grab("Carrier")
    if re.search(r"(?:didn'?t find any|no)\s+(?:FTC\s*)?(?:Do Not Call\s*)?(?:or robocall\s*)?complaints?", text, re.IGNORECASE):
        out["complaints"] = 0
    m = re.search(r"(\d[\d,]*)\s*(?:FTC\s*)?complaints?", text, re.IGNORECASE)
    if m:
        out["complaints"] = int(m.group(1).replace(",", ""))
    return out


def validate_phone(raw: str) -> Dict[str, Any]:
    """Full T90 validation: libphonenumber + ThisNumber assignment data."""
    normalized = normalize_phone(raw)
    result: Dict[str, Any] = {"normalized": normalized, "thisnumber": None, "error": normalized.get("error")}
    if normalized.get("area_code"):
        url = (
            f"{THISNUMBER_BASE}/{normalized['area_code']}-"
            f"{normalized['exchange']}-{normalized['subscriber']}"
        )
        html = fetch_stealth(url, THISNUMBER_BASE + "/")
        if html:
            result["thisnumber"] = parse_thisnumber(html)
            result["thisnumber"]["url"] = url
        else:
            result["error"] = result["error"] or "thisnumber fetch failed"
    return result


def parse_ddg_results(html: str, limit: int = 10) -> List[Dict[str, Any]]:
    """Parse DuckDuckGo HTML results into title/url/snippet dicts."""
    results: List[Dict[str, Any]] = []
    blocks = re.split(r'class="result__a"', html or "")
    for block in blocks[1:]:
        m = re.search(r'href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not m:
            continue
        url = m.group(1)
        uddg = re.search(r"uddg=([^&]+)", url)
        if uddg:
            from urllib.parse import unquote

            url = unquote(uddg.group(1))
        title = re.sub(r"<[^>]+>", " ", m.group(2))
        title = re.sub(r"\s+", " ", title).strip()
        snippet = ""
        sm = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', block, re.S)
        if sm:
            snippet = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", sm.group(1))).strip()
        if url.startswith("http"):
            results.append({"title": title, "url": url, "snippet": snippet[:300]})
        if len(results) >= limit:
            break
    return results


def variant_search(raw: str, max_variants: int = 5) -> Dict[str, Any]:
    """T11: search quoted punctuation variants, dedupe evidence results."""
    normalized = normalize_phone(raw)
    variants = (normalized.get("variants") or [])[:max_variants]
    if not variants:
        return {"normalized": normalized, "variants_searched": [],
                "results": [], "error": normalized.get("error") or "no variants"}
    seen: set = set()
    results: List[Dict[str, Any]] = []
    searched: List[str] = []
    try:
        from chrome_cdp import ChromeSession

        with ChromeSession() as browser:
            for variant in variants:
                query = quote_plus(f'"{variant}"')
                html = _fetch_cdp(browser, DDG_HTML + query, "https://html.duckduckgo.com/")
                if not html:
                    html = _fetch_http(DDG_HTML + query)
                searched.append(variant)
                for hit in parse_ddg_results(html or ""):
                    if hit["url"] in seen:
                        continue
                    seen.add(hit["url"])
                    hit["variant"] = variant
                    results.append(hit)
    except Exception as exc:  # noqa: BLE001 - structured error
        return {"normalized": normalized, "variants_searched": searched,
                "results": results, "error": f"variant search: {exc}"}
    return {"normalized": normalized, "variants_searched": searched,
            "results": results, "error": None}
