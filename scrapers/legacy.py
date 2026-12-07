"""Legacy.com obituary aggregator (T145).

Searches Legacy.com's obituary index and extracts obituary text
for the T144 parser. Legacy pages are Next.js server-rendered, so
plain HTTP with a browser user-agent works; Mat's real Chrome via
CDP is the fallback when a fetch is blocked or empty.

Search results carry name, death date, location, and a text
snippet; detail pages (/person/{slug}-{id}) carry the obituary
body. Newspaper-sourced obituaries are sometimes truncated with
"Read the full obituary on our trusted partner sites" — the
snippet still often names survivors, so truncated text is kept
and flagged, never padded.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

logger = logging.getLogger(__name__)

BASE = "https://www.legacy.com"
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml",
}
_TRUNCATION_MARKERS = (
    "read the full obituary on our trusted partner sites",
    "read the full obituary on",
)


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def _fetch_http(url: str) -> Optional[str]:
    """Fetch a page over plain HTTP with a browser user-agent."""
    import requests

    try:
        resp = requests.get(url, headers=_HEADERS, timeout=30)
    except Exception as exc:  # noqa: BLE001
        logger.warning("legacy http fetch failed %s: %s", url, exc)
        return None
    if resp.status_code != 200 or len(resp.text) < 500:
        logger.warning("legacy http %s -> HTTP %s", url, resp.status_code)
        return None
    return resp.text


def _fetch_cdp(url: str, wait_ms: int = 5000) -> Optional[str]:
    """Fetch a Legacy page via Mat's real Chrome; tab closed after."""
    try:
        from chrome_cdp import ChromeSession
    except ImportError as exc:
        logger.warning("chrome_cdp unavailable: %s", exc)
        return None
    with ChromeSession() as browser:
        ctx = browser.contexts[0]
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(wait_ms)
            return page.content()
        finally:
            page.close()


def fetch_page(url: str) -> Optional[str]:
    """Fetch via HTTP first (SSR), CDP real Chrome as fallback."""
    html = _fetch_http(url)
    if html:
        return html
    try:
        return _fetch_cdp(url)
    except Exception as exc:  # noqa: BLE001
        logger.warning("legacy cdp fetch failed %s: %s", url, exc)
        return None


def _next_data(soup: Any) -> Optional[Dict[str, Any]]:
    """Return the parsed __NEXT_DATA__ JSON, if present."""
    tag = soup.find("script", id="__NEXT_DATA__")
    if tag is None or not tag.string:
        return None
    try:
        data = json.loads(tag.string)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _walk_json(node: Any, depth: int = 0) -> List[Dict[str, Any]]:
    """Collect dicts that look like obituary records from nested JSON."""
    if depth > 8:
        return []
    out: List[Dict[str, Any]] = []
    if isinstance(node, dict):
        keys = {k.lower() for k in node.keys()}
        if ("name" in keys or "fullname" in keys) and (
            "deathdate" in keys or "obituary" in keys or "text" in keys
            or "personid" in keys or "id" in keys
        ):
            out.append(node)
        for value in node.values():
            out.extend(_walk_json(value, depth + 1))
    elif isinstance(node, list):
        for item in node:
            out.extend(_walk_json(item, depth + 1))
    return out


def _record_from_json(rec: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize one obituary JSON record into a candidate dict."""
    name = (
        rec.get("name") or rec.get("fullName") or rec.get("displayName") or ""
    )
    if isinstance(name, dict):
        name = " ".join(
            str(name.get(k) or "") for k in ("first", "middle", "last")
        ).strip()
    death = rec.get("deathDate") or rec.get("dateOfDeath") or ""
    if isinstance(death, dict):
        death = death.get("date") or death.get("display") or ""
    location = rec.get("location") or rec.get("city") or ""
    if isinstance(location, dict):
        location = ", ".join(
            str(location.get(k) or "") for k in ("city", "state")
        ).strip(", ")
    text = rec.get("obituary") or rec.get("text") or rec.get("snippet") or ""
    if isinstance(text, dict):
        text = text.get("text") or text.get("body") or ""
    person_id = rec.get("personId") or rec.get("id") or ""
    slug = rec.get("slug") or ""
    url = rec.get("url") or ""
    if not url and person_id:
        url = f"{BASE}/person/{slug}-{person_id}" if slug else f"{BASE}/person/{person_id}"
    # Live Legacy JSON sometimes carries a combined headline in the
    # name field ("Abraham Lincoln 1963 - 2023 Abraham Lincoln, 60,
    # of Uniontown, Pa, passed away..."). Split the person name back
    # out and treat the remainder as snippet text.
    raw_name = re.sub(r"\s+", " ", str(name)).strip()
    snippet = re.sub(r"\s+", " ", str(text)).strip()
    if len(raw_name) > 60 or re.search(r"\d{4}\s*-\s*\d{4}", raw_name):
        m = re.match(r"([A-Z][\w'.-]+(?:\s+[A-Z][\w'.-]+){1,3})", raw_name)
        if m:
            if len(snippet) < len(raw_name):
                snippet = raw_name
            raw_name = m.group(1)
    # Death year: explicit death date first, then a "YYYY - YYYY"
    # lifespan range, then a "passed away ... YYYY" mention.
    death_year: Optional[int] = None
    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", str(death))
    if year_m:
        death_year = int(year_m.group(1))
    if death_year is None:
        range_m = re.search(r"\b\d{4}\s*-\s*(19\d{2}|20\d{2})\b", snippet)
        if range_m:
            death_year = int(range_m.group(1))
    if death_year is None:
        passed_m = re.search(r"passed away[^.]*?\b(19\d{2}|20\d{2})\b", snippet, re.I)
        if passed_m:
            death_year = int(passed_m.group(1))
    city = ""
    state = ""
    loc_text = str(location).strip()
    if loc_text:
        bits = [b.strip() for b in loc_text.split(",")]
        city = bits[0]
        state = bits[1] if len(bits) > 1 else ""
    else:
        of_m = re.search(r"\bof\s+([A-Z][\w'. -]+?),\s*([A-Z][a-z]{1,3})\b", snippet)
        if of_m:
            city, state = of_m.group(1).strip(), of_m.group(2).strip()
            loc_text = f"{city}, {state}"
    birth_year = _birth_year_from_text(snippet)
    return {
        "name": raw_name,
        "death_date": str(death).strip() or (str(death_year) if death_year else ""),
        "death_year": death_year,
        "birth_year": birth_year,
        "location": loc_text,
        "city": city,
        "state": state,
        "snippet": snippet[:2000],
        "url": url,
    }


def _birth_year_from_text(text: str) -> Optional[int]:
    """Extract a birth year from obituary text, when stated.

    Accepts "born on September 1, 1954", "born in 1954", and a
    leading lifespan range "1954 - 2026". Returns None when the
    text states no birth year (never inferred from age alone).
    """
    born_m = re.search(
        r"\bborn\b[^.]*?\b(19\d{2}|20\d{2})\b", text or "", re.I)
    if born_m:
        return int(born_m.group(1))
    range_m = re.search(r"\b(19\d{2}|20\d{2})\s*-\s*(?:19\d{2}|20\d{2})\b", text or "")
    if range_m:
        return int(range_m.group(1))
    return None


def _name_from_slug(href: str) -> str:
    """Derive a display name from a /person/{slug}-{id} href.

    Live Legacy cards wrap the whole headline in the anchor, so the
    link text is unusable as a name; the slug carries the person's
    name ("abraham-lincoln-53259968" -> "Abraham Lincoln").
    """
    m = re.search(r"/person/([^/?#]+)", href or "")
    if not m:
        return ""
    slug = re.sub(r"-\d+$", "", m.group(1))
    tokens = [t for t in slug.split("-") if t]
    cleaned = []
    for token in tokens:
        token = token.strip("()")
        if not token:
            continue
        cleaned.append(token.upper() if len(token) == 1 else token.capitalize())
    return " ".join(cleaned)


def _extract_year_location(
    snippet: str, death: str = ""
) -> tuple:
    """Extract (death_year, city, state) from obituary snippet text."""
    death_year: Optional[int] = None
    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", str(death))
    if year_m:
        death_year = int(year_m.group(1))
    if death_year is None:
        range_m = re.search(r"\b\d{4}\s*-\s*(19\d{2}|20\d{2})\b", snippet)
        if range_m:
            death_year = int(range_m.group(1))
    if death_year is None:
        passed_m = re.search(r"passed away[^.]*?\b(19\d{2}|20\d{2})\b", snippet, re.I)
        if passed_m:
            death_year = int(passed_m.group(1))
    city = ""
    state = ""
    of_m = re.search(r"\bof\s+([A-Z][\w'. -]+?),\s*([A-Z][a-z]{1,3})\b", snippet)
    if of_m:
        city, state = of_m.group(1).strip(), of_m.group(2).strip()
    return death_year, city, state


def parse_search_html(html: str) -> List[Dict[str, Any]]:
    """Parse a Legacy search results page into obituary candidates."""
    soup = _soup(html)
    candidates: List[Dict[str, Any]] = []
    seen: set = set()
    data = _next_data(soup)
    if data:
        for rec in _walk_json(data):
            cand = _record_from_json(rec)
            key = cand["url"] or cand["name"].lower()
            if cand["name"] and key not in seen:
                seen.add(key)
                candidates.append(cand)
    if candidates:
        return candidates
    # Anchor-card fallback: /person/... links with card context.
    for link in soup.find_all("a", href=re.compile(r"/person/")):
        href = link.get("href") or ""
        if href in seen:
            continue
        seen.add(href)
        card = link
        for _ in range(4):
            if card.parent is None:
                break
            card = card.parent
            if len(card.get_text(" ", strip=True)) > 80:
                break
        text = card.get_text(" ", strip=True)
        # The anchor wraps the whole card headline on live pages;
        # the /person/ slug carries the actual name.
        name = _name_from_slug(href)
        if not name:
            name = link.get_text(" ", strip=True)
            if len(name.split()) < 2 or len(name) > 60:
                nm = re.search(r"([A-Z][\w'.-]+(?:\s+[A-Z][\w'.-]+){1,3})", text)
                name = nm.group(1) if nm else name
        snippet = re.sub(r"\s+", " ", text)[:2000]
        death_year, city, state = _extract_year_location(snippet)
        candidates.append({
            "name": name.strip(),
            "death_date": str(death_year) if death_year else "",
            "death_year": death_year,
            "birth_year": _birth_year_from_text(snippet),
            "location": f"{city}, {state}".strip(", ") if city else "",
            "city": city,
            "state": state,
            "snippet": snippet,
            "url": href if href.startswith("http") else BASE + href,
        })
    return candidates


_MONTHS = {
    "january": "01", "february": "02", "march": "03", "april": "04",
    "may": "05", "june": "06", "july": "07", "august": "08",
    "september": "09", "october": "10", "november": "11",
    "december": "12",
}


def _iso_from_long_date(text: str) -> str:
    """Convert "September 1, 1954" / "May 9, 2026" to ISO date."""
    m = re.search(
        r"\b(January|February|March|April|May|June|July|August|"
        r"September|October|November|December)\s+(\d{1,2}),\s*(\d{4})\b",
        text or "",
    )
    if not m:
        return ""
    return f"{m.group(3)}-{_MONTHS[m.group(1).lower()]}-{int(m.group(2)):02d}"


def parse_detail_html(html: str) -> Dict[str, Any]:
    """Parse a Legacy /person/... detail page for obituary text."""
    soup = _soup(html)
    out: Dict[str, Any] = {
        "name": "", "death_date": "", "birth_date": "", "age": None,
        "location": "", "obituary_text": "", "truncated": False,
        "funeral_home": "", "partner_url": "",
    }
    data = _next_data(soup)
    if data:
        for rec in _walk_json(data):
            cand = _record_from_json(rec)
            if cand["name"] and len(cand["snippet"]) > len(out["obituary_text"]):
                out["name"] = cand["name"]
                out["death_date"] = cand["death_date"]
                out["location"] = cand["location"]
                out["obituary_text"] = cand["snippet"]
    if not out["obituary_text"]:
        # Article/body fallback: longest text block mentioning survivors.
        best = ""
        for el in soup.find_all(["article", "main", "section", "div"]):
            text = el.get_text(" ", strip=True)
            if "survived by" in text.lower() and len(text) > len(best):
                best = text
        out["obituary_text"] = re.sub(r"\s+", " ", best).strip()[:8000]
    if not out["obituary_text"]:
        # Person-page body: the obituary paragraph sits in the
        # main content even when no survivor list is rendered.
        main = soup.find("main") or soup.body
        if main is not None:
            text = re.sub(r"\s+", " ", main.get_text(" ", strip=True))
            passed = re.search(r"([A-Z][^.]*\bpassed away\b[^.]*\.(?:\s*[^.]*\.){0,4})", text)
            if passed:
                out["obituary_text"] = passed.group(1).strip()[:8000]
    h1 = soup.find("h1")
    h1_text = h1.get_text(" ", strip=True) if h1 else ""
    if h1_text:
        # "James Labaume Obituary, Age 71 - May 9, 2026 - Brazil, Indiana"
        name_m = re.match(r"(.+?)\s+Obituary\b", h1_text)
        if name_m and not out["name"]:
            out["name"] = name_m.group(1).strip()
        elif not out["name"] and len(h1_text) <= 60:
            out["name"] = h1_text.strip()
        age_m = re.search(r"\bAge\s+(\d{1,3})\b", h1_text)
        if age_m:
            out["age"] = int(age_m.group(1))
        if not out["death_date"]:
            out["death_date"] = _iso_from_long_date(h1_text)
        loc_m = re.search(r"-\s*([^,]+,\s*[A-Z][a-z]+)\s*$", h1_text)
        if loc_m and not out["location"]:
            out["location"] = loc_m.group(1).strip()
    born_m = re.search(
        r"\bborn\b[^.]*?((?:January|February|March|April|May|June|July|"
        r"August|September|October|November|December)\s+\d{1,2},\s*\d{4})",
        out["obituary_text"],
    )
    if born_m:
        out["birth_date"] = _iso_from_long_date(born_m.group(1))
    if not out["death_date"]:
        out["death_date"] = _iso_from_long_date(out["obituary_text"])
    lowered = out["obituary_text"].lower()
    out["truncated"] = any(m in lowered for m in _TRUNCATION_MARKERS)
    fh = re.search(r"([A-Z][\w&'. -]+(?:Funeral Home|Mortuary|Cremation))", out["obituary_text"])
    if fh:
        out["funeral_home"] = fh.group(1).strip()
    # Partner full-obituary link (funeral home site) when the
    # Legacy page truncates the text.
    for link in soup.find_all("a", href=re.compile(r"^https?://")):
        href = link.get("href") or ""
        if "legacy.com" in href:
            continue
        link_text = link.get_text(" ", strip=True).lower()
        if "obituar" in link_text or "funeral" in link_text or "samaritan" in href:
            out["partner_url"] = href
            if not out["funeral_home"] and "funeral" in link_text:
                out["funeral_home"] = link.get_text(" ", strip=True)
            break
    return out


def score_candidate(
    cand: Dict[str, Any],
    first: str,
    last: str,
    city: Optional[str] = None,
    state: Optional[str] = None,
    death_year: Optional[int] = None,
    birth_year: Optional[int] = None,
    parts: Optional[Dict[str, Any]] = None,
) -> float:
    """Score a Legacy candidate 0..1 against known facts.

    Name agreement is token-based, so candidate "James Arthur
    Labaume" matches subject "James A Labaume" (middle initial
    expands). Corroboration comes from a stated birth year,
    death year, or known city/state in the snippet. A stated
    birth-year conflict caps the score below threshold.
    """
    import person_verification as pv

    parts = parts or pv.normalize_name_parts(first, last)
    match = pv.name_match(cand.get("name") or "", parts)
    score = match["score"]
    corroborated = bool(match["middle_match"])
    cand_birth = cand.get("birth_year")
    if birth_year and cand_birth:
        if cand_birth == birth_year:
            score += 0.2
            corroborated = True
        else:
            cand["name_agrees"] = match["agrees"]
            cand["corroborated"] = False
            return round(min(score, 0.4), 3)
    location = str(cand.get("location") or "").lower()
    snippet = str(cand.get("snippet") or "").lower()
    if city and city.lower() in (location + " " + snippet):
        score += 0.15
        corroborated = True
    if state and re.search(rf"\b{re.escape(state.lower())}\b", location + " " + snippet):
        score += 0.05
    if death_year and str(death_year) in str(cand.get("death_date") or ""):
        score += 0.15
        corroborated = True
    cand["name_agrees"] = match["agrees"]
    cand["corroborated"] = corroborated
    return max(0.0, min(1.0, round(score, 3)))


def search_obituaries(
    first: str,
    last: str,
    city: Optional[str] = None,
    state: Optional[str] = None,
    death_year: Optional[int] = None,
    max_pages: int = 2,
    birth_year: Optional[int] = None,
    full_name: Optional[str] = None,
    aliases: Optional[List[str]] = None,
    direct_url: Optional[str] = None,
    subject_facts: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Search Legacy for a person's obituary; fetch the best detail.

    Queries run fullest name variant first ("James Arthur
    Labaume"), then first + surname with place, then first +
    surname alone, stopping once a choosable candidate appears.
    A candidate is chosen only with token name agreement, a
    score of at least 0.55, and one corroborator beyond the
    name (middle name, birth/death year, or known city).

    Surname variants (Track J): when ``subject_facts`` carries
    alternate surnames, every surname form gets its own query
    pass — obituaries are usually filed under the married name
    — candidates pool across forms (deduped by URL, annotated
    with ``searched_surname`` / ``variant_source``), scoring
    agrees via any known surname, and the best pooled candidate
    is chosen.

    Returns:
        Dict with candidates (scored, each carrying record_url),
        chosen (candidate + detail obituary text), record_url,
        search_url, search_urls, searched_names,
        direct_fetch/direct_url when a stored obituary URL was
        fetched, name_parts, error. Never raises.
    """
    import person_verification as pv

    parts = pv.normalize_name_parts(first, last, full_name, aliases)
    first_n, last_n = parts["first"], parts["last"]
    forms = pv.search_name_forms(first_n, last_n, subject_facts)
    result: Dict[str, Any] = {
        "candidates": [], "chosen": None, "search_url": "",
        "search_urls": [], "name_parts": parts, "error": None,
        "searched_names": [
            {
                "surname": form["surname"],
                "full_name": form["full_name"],
                "source": form["source"],
            }
            for form in forms
        ],
        "record_url": None,
        "direct_fetch": bool(direct_url), "direct_url": direct_url,
    }
    if not (first_n and last_n):
        result["error"] = "first and last name required"
        return result
    # Scoring parts agree via any known surname (variant-aware).
    score_parts = parts
    if subject_facts:
        facts = pv.SubjectFacts.from_dict(subject_facts)
        facts.first = facts.first or first_n
        facts.last = facts.last or last_n
        score_parts = pv.name_parts_of(facts)

    def _choosable(cand: Dict[str, Any]) -> bool:
        return bool(
            cand["score"] >= 0.55
            and cand.get("name_agrees")
            and cand.get("corroborated")
        )

    if direct_url:
        return _direct_fetch_obituary(
            direct_url, first_n, last_n, city, state,
            death_year, birth_year, score_parts, result, _choosable,
        )

    def _form_queries(form: Dict[str, Any]) -> List[str]:
        form_parts = pv.normalize_name_parts(
            form["first"], form["last"], form["full_name"], aliases
        )
        queries: List[str] = []
        for variant in form_parts["variants"]:
            queries.append(variant)
        placed = " ".join(
            p for p in (form["first"], form["surname"], city or "", state or "") if p)
        if placed not in queries:
            queries.append(placed)
        plain = f"{form['first']} {form['surname']}"
        if plain not in queries:
            queries.append(plain)
        return queries

    by_key: Dict[str, Dict[str, Any]] = {}
    fetched_any = False

    def _ranked() -> List[Dict[str, Any]]:
        return sorted(by_key.values(), key=lambda c: c["score"], reverse=True)

    for form in forms:
        form_cands: List[Dict[str, Any]] = []
        for query in _form_queries(form):
            base_url = (
                f"{BASE}/obituaries/search?query={quote(query)}"
                "&countryUrl=united-states-of-america&dateRange=All&page=1"
            )
            result["search_urls"].append(base_url)
            if not result["search_url"]:
                result["search_url"] = base_url
            for page_no in range(1, max(1, max_pages) + 1):
                page_url = base_url.replace("page=1", f"page={page_no}")
                html = fetch_page(page_url)
                if not html:
                    break
                fetched_any = True
                page_candidates = parse_search_html(html)
                if not page_candidates:
                    break
                for cand in page_candidates:
                    cand["record_url"] = cand.get("url")
                    cand["searched_surname"] = form["surname"]
                    cand["variant_source"] = form["source"]
                    cand["score"] = score_candidate(
                        cand, first_n, last_n, city, state, death_year,
                        birth_year=birth_year, parts=score_parts)
                    form_cands.append(cand)
                    key = cand.get("url") or cand.get("name", "").lower()
                    existing = by_key.get(key)
                    if existing is None:
                        by_key[key] = cand
                    elif cand["score"] > existing["score"]:
                        also = list(existing.get("also_found_via") or [])
                        prev = existing.get("searched_surname")
                        if prev and prev != cand["searched_surname"]:
                            also.append(prev)
                        cand["also_found_via"] = also
                        by_key[key] = cand
                    elif cand["searched_surname"] != existing.get("searched_surname"):
                        also = existing.setdefault("also_found_via", [])
                        if cand["searched_surname"] not in also:
                            also.append(cand["searched_surname"])
                # Stop this form's paging/queries once THIS form
                # yields a choosable candidate; other surname
                # forms still run so the pooled choice sees
                # every surname.
                if any(_choosable(c) for c in form_cands):
                    break
            if any(_choosable(c) for c in form_cands):
                break
    if not fetched_any and not by_key:
        # No surname form's search page could be fetched: the
        # source went unchecked, never a silent no-match.
        result["error"] = "search page fetch failed"

    candidates = _ranked()
    result["candidates"] = candidates
    if not candidates or not _choosable(candidates[0]):
        return result
    chosen = dict(candidates[0])
    detail_url = chosen.get("url") or ""
    if detail_url:
        detail_html = fetch_page(detail_url)
        if detail_html:
            detail = parse_detail_html(detail_html)
            # Follow the funeral-home partner page when Legacy
            # truncates the obituary: the full text (with the
            # survivor list) lives there.
            if detail.get("truncated") and detail.get("partner_url"):
                partner_html = fetch_page(detail["partner_url"])
                if partner_html:
                    partner = parse_detail_html(partner_html)
                    if len(partner.get("obituary_text") or "") > len(detail.get("obituary_text") or ""):
                        detail["obituary_text"] = partner["obituary_text"]
                        detail["truncated"] = False
                        detail["partner_text_used"] = True
            chosen["detail"] = detail
    result["chosen"] = chosen
    result["record_url"] = chosen.get("url")
    return result


def _direct_fetch_obituary(
    direct_url: str,
    first: str,
    last: str,
    city: Optional[str],
    state: Optional[str],
    death_year: Optional[int],
    birth_year: Optional[int],
    parts: Dict[str, Any],
    result: Dict[str, Any],
    choosable: Any,
) -> Dict[str, Any]:
    """Fetch a stored Legacy obituary URL directly; score, never search.

    The fetched obituary faces the same choosability rule as a
    searched candidate. One that no longer clears it returns
    unchosen with a ``direct_verdict`` so the caller flags the
    URL suspect.
    """
    result["search_url"] = direct_url
    result["search_urls"] = [direct_url]
    html = fetch_page(direct_url)
    if not html:
        result["error"] = "direct obituary fetch failed"
        return result
    detail = parse_detail_html(html)
    if detail.get("truncated") and detail.get("partner_url"):
        partner_html = fetch_page(detail["partner_url"])
        if partner_html:
            partner = parse_detail_html(partner_html)
            if len(partner.get("obituary_text") or "") > len(detail.get("obituary_text") or ""):
                detail["obituary_text"] = partner["obituary_text"]
                detail["truncated"] = False
                detail["partner_text_used"] = True
    cand: Dict[str, Any] = {
        "name": detail.get("name") or "",
        "url": direct_url,
        "record_url": direct_url,
        "searched_surname": last,
        "variant_source": "primary",
        "location": detail.get("location") or "",
        "snippet": (detail.get("obituary_text") or "")[:400],
        "death_date": detail.get("death_date") or "",
        "birth_year": _birth_year_from_text(detail.get("obituary_text") or ""),
    }
    cand["score"] = score_candidate(
        cand, first, last, city, state, death_year,
        birth_year=birth_year, parts=parts,
    )
    result["candidates"] = [cand]
    verified = bool(choosable(cand))
    result["direct_verdict"] = {
        "verified": verified,
        "score": cand["score"],
        "name_agrees": bool(cand.get("name_agrees")),
        "corroborated": bool(cand.get("corroborated")),
        "reasons": (
            ["obituary name agrees and corroborates"]
            if verified
            else [
                "direct-fetched obituary does not clear name "
                "agreement + corroboration"
            ]
        ),
    }
    if verified:
        chosen = dict(cand)
        chosen["detail"] = detail
        result["chosen"] = chosen
        result["record_url"] = direct_url
    return result
