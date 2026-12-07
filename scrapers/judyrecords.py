"""JudyRecords court-case search (T175).

Drives judyrecords.com from Mat's real Chrome via CDP (the
shared bot-avoidance pattern). JudyRecords indexes 700M+ US
court cases; its name-matching syntax appends commas to the
name — strict ("first last,,,") then lenient ("first last,,"),
with middle-name variants tried first when known, per the
site's own search tips. The search form submits to a
session-backed results page (/getSearchResults/?page=1); only
the first page (10 results) is free, so coverage is reported
honestly ("Page 1 of N of M total results").

Each result item carries a court title ("Indiana Court
Record", "Clark County, Nevada Court Record") and a text
snippet with case type, filed date, case number, and party
information. Case pages (/record/{id}) carry the full
chronological summary for MyCase-sourced Indiana records and
comparable structured text elsewhere: case number, caption,
case type, filed date, court, parties with roles and
addresses, charges, and events/disposition.

Name matches are leads, not facts. A case is preliminarily
corroborated host-side when its state matches a subject state,
its text mentions a subject city or street, or a co-party
matches a known relative name; preliminarily corroborated
cases get their case page fetched (capped) so the enricher can
make the final graphing decision with full party data.
Uncorroborated cases are returned for the review Document.
Indiana detail remains authoritative in MyCase; Judy is the
multi-state discovery layer.

Free-tier reality (verified live 2026-12-02): first results
page free without an account; deeper pages are paid and are
never fetched.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import person_verification as pv

logger = logging.getLogger(__name__)

BASE = "https://www.judyrecords.com"
MAX_CASE_FETCHES = 5

_STATE_NAMES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
    "california": "CA", "colorado": "CO", "connecticut": "CT",
    "delaware": "DE", "district of columbia": "DC", "florida": "FL",
    "georgia": "GA", "hawaii": "HI", "idaho": "ID", "illinois": "IL",
    "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY",
    "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT",
    "nebraska": "NE", "nevada": "NV", "new hampshire": "NH",
    "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH",
    "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA",
    "rhode island": "RI", "south carolina": "SC", "south dakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT",
    "virginia": "VA", "washington": "WA", "west virginia": "WV",
    "wisconsin": "WI", "wyoming": "WY",
}
_ROLE_WORDS = (
    "defendant", "plaintiff", "petitioner", "respondent",
    "applicant", "adverse party", "state plaintiff",
    "plaintiff(s)", "defendant(s)", "appellant", "appellee",
    "claimant", "guardian", "attorney",
)


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def _segments(el: Any) -> List[str]:
    """Visible text segments of an element in document order."""
    text = el.get_text("|", strip=True)
    return [s.strip() for s in text.split("|") if s.strip()]


def _iso_date(raw: str) -> Optional[str]:
    """'01/14/2014' -> '2014-01-14' (ISO), else None."""
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", (raw or "").strip())
    if not m:
        return None
    month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def _state_from_title(title: str) -> str:
    """State abbreviation from a Judy court-record title, else ''."""
    lowered = (title or "").lower()
    for name, abbr in sorted(
        _STATE_NAMES.items(), key=lambda kv: -len(kv[0])
    ):
        if name in lowered:
            return abbr
    m = re.search(r"\b([A-Z]{2})\b", title or "")
    if m and m.group(1) in _STATE_NAMES.values():
        return m.group(1)
    return ""


def _snippet_fields(snippet: str) -> Dict[str, Any]:
    """Extract case fields from a result snippet's running text."""
    text = " ".join((snippet or "").split())
    fields: Dict[str, Any] = {
        "case_type": "",
        "filing_date": None,
        "case_number": "",
        "caption": "",
        "parties": [],
    }
    m = re.search(
        r"case type:?\s*([^.]{3,70}?)(?=\s+date filed|\s+party information"
        r"|\s+information|\s+number:|\.\.\.|$)",
        text, re.IGNORECASE,
    )
    if m:
        candidate = m.group(1).strip(" .")
        # "case type party information..." carries no type value.
        if candidate and "party" not in candidate.lower():
            fields["case_type"] = candidate
    m = re.search(
        r"(?:date filed|file date|filed):?\s*(\d{1,2}/\d{1,2}/\d{4})",
        text, re.IGNORECASE,
    )
    if m:
        fields["filing_date"] = _iso_date(m.group(1))
    m = re.search(
        r"(?:case no\.?|case number|number):?\s*"
        r"([0-9]{2}[A-Z][0-9A-Z-]{5,}|[A-Z][0-9]{5,}|[0-9]{4,}-[0-9A-Z-]+)",
        text, re.IGNORECASE,
    )
    if m:
        fields["case_number"] = m.group(1).strip()
    m = re.search(
        r"((?:state of [a-z ]+?|[a-z][a-z .'`-]{2,60}?)\s+v\.?\s+"
        r"[a-z][a-z .'`-]{2,60}?)(?:\s+case type|\s+date filed|\s+\.\.\.|$)",
        text, re.IGNORECASE,
    )
    if not m:
        m = re.search(
            r"([a-z][a-z .'`-]{2,60}?)\s+vs\.?\s+"
            r"([a-z][a-z .'`-]{2,60}?)(?:\s+case type|\s+date filed|\s+\.\.\.|$)",
            text, re.IGNORECASE,
        )
        if m:
            fields["caption"] = f"{m.group(1).strip()} vs. {m.group(2).strip()}"
            fields["parties"] = [m.group(1).strip(), m.group(2).strip()]
    else:
        fields["caption"] = m.group(1).strip()
        parts = re.split(r"\s+v\.?\s+", fields["caption"], flags=re.IGNORECASE)
        fields["parties"] = [p.strip() for p in parts if p.strip()]
    return fields


def parse_results_html(html: str) -> Dict[str, Any]:
    """Parse a JudyRecords results page (first page only)."""
    soup = _soup(html)
    total = None
    pages = None
    m = re.search(
        r"Page\s+1\s+of\s+([\d,]+)\s+of\s+([\d,]+)\s+total results",
        soup.get_text(" ", strip=True),
    )
    if m:
        pages = int(m.group(1).replace(",", ""))
        total = int(m.group(2).replace(",", ""))
    cases: List[Dict[str, Any]] = []
    for item in soup.select("div.searchResultItem"):
        link = item.find("a", href=re.compile(r"^/record/"))
        if not link:
            continue
        title = link.get_text(" ", strip=True)
        record_id = link["href"].rsplit("/", 1)[-1]
        snippet = " ".join(
            s.get_text(" ", strip=True)
            for s in item.select("div.snippet")
        )
        fields = _snippet_fields(snippet)
        cases.append({
            "record_id": record_id,
            "record_url": BASE + link["href"],
            "detail_url": BASE + link["href"],
            "title": title,
            "court": title.replace(" Court Record", "").strip(),
            "state": _state_from_title(title),
            "case_number": fields["case_number"],
            "case_type": fields["case_type"],
            "filing_date": fields["filing_date"],
            "caption": fields["caption"],
            "parties": [
                {"name": name, "role": "", "address": ""}
                for name in fields["parties"]
            ],
            "charges": [],
            "status": "",
            "snippet": snippet[:1200],
            "detail_fetched": False,
        })
    return {"total_results": total, "pages": pages, "cases": cases}


def _label_pairs(article: Any) -> List[tuple]:
    """(label, value) pairs from th/td table cells in an article.

    Accepts <th> or <td> label cells: a cell whose text ends
    with ':' (or is a known label) pairs with the next cell.
    """
    cells = article.find_all(["th", "td"])
    texts = [c.get_text(" ", strip=True) for c in cells]
    pairs: List[tuple] = []
    for idx, text in enumerate(texts):
        if text.endswith(":") and idx + 1 < len(texts):
            pairs.append((text.rstrip(":").strip(), texts[idx + 1]))
    return pairs


def parse_case_html(html: str) -> Dict[str, Any]:
    """Parse a JudyRecords case page into structured fields."""
    soup = _soup(html)
    article = soup.select_one("article.record") or soup
    detail: Dict[str, Any] = {
        "case_number": "",
        "caption": "",
        "case_type": "",
        "filing_date": None,
        "court": "",
        "parties": [],
        "charges": [],
        "status": "",
        "disposition": "",
        "events": [],
    }
    pairs = dict(_label_pairs(article))
    for label, value in pairs.items():
        lowered = label.lower()
        if lowered in ("case no.", "case no", "case number") and value:
            detail["case_number"] = value
        elif lowered == "case type" and value:
            detail["case_type"] = value
        elif lowered == "date filed" and value:
            detail["filing_date"] = _iso_date(value)
        elif lowered == "location" and value:
            detail["court"] = value

    segments = _segments(article)
    text = " ".join(segments)
    if not detail["case_number"]:
        m = re.search(r"Case No\.?\s*([0-9]{2}[A-Z][0-9A-Z-]+)", text)
        if m:
            detail["case_number"] = m.group(1)
    for seg in segments:
        if re.search(r"\bv\.\s", seg) and len(seg) < 120:
            detail["caption"] = seg
            break
    if not detail["caption"]:
        m = re.search(
            r"((?:State of [A-Za-z ]+?|[A-Z][A-Za-z .'`-]{2,60}?)\s+v\.\s+"
            r"[A-Z][A-Za-z .'`-]{2,60}?)(?:\s+§|\s+Case Type:|$)",
            text,
        )
        if m:
            detail["caption"] = m.group(1).strip()

    # Parties: role header cells followed by a name header cell,
    # then detail cells (description, address) until the next role.
    cells = article.find_all(["th", "td"])
    texts = [c.get_text(" ", strip=True) for c in cells]
    parties: List[Dict[str, Any]] = []
    idx = 0
    while idx < len(texts):
        lowered = texts[idx].lower().rstrip(":")
        if lowered in _ROLE_WORDS and idx + 1 < len(texts):
            role = texts[idx].rstrip(":")
            name = texts[idx + 1]
            if name and name.lower().rstrip(":") not in _ROLE_WORDS:
                details: List[str] = []
                j = idx + 2
                while j < len(texts) and texts[j].lower().rstrip(":") not in _ROLE_WORDS:
                    if texts[j].lower().startswith("charges:"):
                        break
                    if texts[j]:
                        details.append(texts[j])
                    j += 1
                    if j - idx > 8:
                        break
                address = ""
                description = ""
                for d in details:
                    if re.search(r"\b[A-Z]{2}\s+\d{5}\b", d) or re.search(
                        r"\b\d{3,}\s+[A-Z]", d
                    ):
                        address = d
                    elif d and not description:
                        description = d
                parties.append({
                    "name": _display_party_name(name),
                    "role": role,
                    "address": address,
                    "description": description,
                })
                idx = j
                continue
        idx += 1
    detail["parties"] = parties

    # Charges: statute-shaped rows (e.g. 9-25-8-2/IFA: Operating...).
    charges: List[str] = []
    for seg in segments:
        m = re.search(
            r"(\d+(?:-\d+){2,}(?:\.\d+)?(?:/[A-Z]{2,4})?:\s*[A-Za-z][^|]{3,80})",
            seg,
        )
        if m:
            charge = m.group(1).strip()
            if charge not in charges:
                charges.append(charge)
    detail["charges"] = charges

    # Events/disposition: dated segments after the events header.
    events: List[Dict[str, str]] = []
    in_events = False
    pending_date = ""
    for seg in segments:
        if "events & orders" in seg.lower():
            in_events = True
            continue
        if not in_events:
            continue
        if _iso_date(seg):
            pending_date = _iso_date(seg) or ""
        elif pending_date and seg:
            events.append({"date": pending_date, "event": seg[:200]})
            pending_date = ""
    detail["events"] = events[:25]
    for pos, event in enumerate(events):
        if "disposition" in event["event"].lower():
            detail["disposition"] = event["event"]
            # "Disposition" alone is a header; the outcome follows.
            if event["event"].strip().lower() == "disposition" and (
                pos + 1 < len(events)
            ):
                detail["disposition"] = (
                    f"Disposition: {events[pos + 1]['event']}"
                )
            break
    if not detail["disposition"]:
        for event in events:
            if any(
                w in event["event"].lower()
                for w in ("dismissed", "judgment", "sentenc", "guilty")
            ):
                detail["disposition"] = event["event"]
                break
    return detail


def _display_party_name(raw: str) -> str:
    """'TRUMP , DONALD H' -> 'Donald H Trump'; plain names pass through."""
    text = " ".join((raw or "").split())
    if "," in text:
        last, _, rest = text.partition(",")
        rest = rest.strip()
        if rest and last.strip():
            return f"{rest.title()} {last.strip().title()}"
    return text.title() if text.isupper() else text


def _is_interstitial(html: str) -> bool:
    """True when a bot-check page was served instead of results."""
    lowered = (html or "").lower()
    return (
        "just a moment" in lowered
        or "enable javascript and cookies" in lowered
        or "checking your browser" in lowered
    )


def _page_content(page: Any, attempts: int = 5) -> str:
    """Read page HTML, retrying through navigation races."""
    last_exc: Optional[Exception] = None
    for _ in range(attempts):
        try:
            return page.content()
        except Exception as exc:  # noqa: BLE001 - navigation race, retry
            last_exc = exc
            try:
                page.wait_for_load_state("domcontentloaded", timeout=5000)
            except Exception:  # noqa: BLE001
                page.wait_for_timeout(1000)
    raise last_exc  # type: ignore[misc]


def _run_search(page: Any, query: str) -> Optional[str]:
    """Submit one JudyRecords search; return results HTML or None."""
    page.goto(BASE + "/", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(2500)
    page.fill("form.searchForm input[name=search]", query)
    page.click("form.searchForm button[type=submit]")
    waited = 0
    html = ""
    while waited < 60000:
        page.wait_for_timeout(3000)
        waited += 3000
        html = _page_content(page)
        if "getsearchresults" in page.url.lower() or "searchresultitem" in html.lower():
            break
        if "noresults" in html.lower():
            break
    page.wait_for_timeout(1500)
    return _page_content(page)


def _queries(first: str, last: str, middles: List[str]) -> List[str]:
    """Strict-then-lenient Judy name queries, middle variants first."""
    queries: List[str] = []
    middle = next((m for m in middles if len(m) > 1), "")
    if middle:
        queries.append(f"{first} {middle} {last},,,")
    queries.append(f"{first} {last},,,")
    if middle:
        queries.append(f"{first} {middle} {last},,")
    queries.append(f"{first} {last},,")
    seen: List[str] = []
    for q in queries:
        if q not in seen:
            seen.append(q)
    return seen


def _preliminary_corroboration(
    case: Dict[str, Any],
    subject_states: List[str],
    subject_cities: List[str],
    subject_streets: List[str],
    relative_names: List[str],
) -> bool:
    """Cheap corroboration check deciding case-page fetches."""
    states = {s.upper() for s in subject_states if s}
    if case.get("state") and case["state"] in states:
        return True
    haystack = f"{case.get('snippet') or ''} {case.get('caption') or ''}".lower()
    for city in subject_cities:
        if city and city.lower() in haystack:
            return True
    for street in subject_streets:
        token = re.sub(r"[^a-z0-9 ]", "", (street or "").lower()).strip()
        if token and token in haystack:
            return True
    for party in case.get("parties") or []:
        name = party.get("name") or ""
        if name and relative_names:
            if pv.name_agreement(relative_names, [name]) != "none":
                return True
    return False


def _fetch_case_page(page: Any, url: str) -> Dict[str, Any]:
    """Fetch + parse one JudyRecords case page into a case dict."""
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(4000)
    detail = parse_case_html(_page_content(page))
    case: Dict[str, Any] = {
        "record_url": url,
        "detail_url": url,
        "record_id": None,
        "caption": detail.get("caption") or "",
        "snippet": "",
        "state": detail.get("state") or _state_from_title(
            detail.get("caption") or ""
        ),
        "detail_fetched": True,
        "preliminary_corroborated": True,
    }
    for key in (
        "case_number", "caption", "case_type", "filing_date",
        "court", "parties", "charges", "status", "disposition",
        "state", "city", "county",
    ):
        if detail.get(key):
            case[key] = detail[key]
    case["events"] = detail.get("events") or []
    return case


def search_cases(
    first: str,
    last: str,
    city: Optional[str] = None,
    state: Optional[str] = None,
    subject_facts: Optional[Dict[str, Any]] = None,
    direct_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Search JudyRecords for a person's court cases (first page).

    Tries strict name matching (middle-name variant first when a
    middle name is known), then lenient. Surname variants from
    ``subject_facts`` (Track J) each get their own strict/lenient
    pass; cases pool across forms, dedupe by record URL, and
    carry ``searched_surname`` / ``variant_source`` (a duplicate
    keeps the later form in ``also_found_via``). Preliminarily
    corroborated cases (state/city/street/relative overlap with
    subject facts) get their case page fetched and parsed, up
    to MAX_CASE_FETCHES across the pooled set.

    Returns:
        Dict with cases (each carrying record_url), total_results,
        pages, query_used, queries_used, searched_names,
        totals_by_surname, search_url, direct_fetch/direct_url
        when a stored case URL was fetched, and error. Never
        raises. With ``direct_url`` only that case page is
        fetched (no search); corroboration stays with the
        enricher's gate, exactly as for searched cases.
    """
    parts = pv.normalize_name_parts(first, last)
    first = parts["first"] or (first or "").strip()
    last = parts["last"] or (last or "").strip()
    # Surname-variant forms (Track J): primary first, then one
    # form per known alternate surname. Every form is searched
    # and the cases pooled, so records filed under a married or
    # maiden name are found instead of missed.
    forms = pv.search_name_forms(first, last, subject_facts)
    result: Dict[str, Any] = {
        "cases": [],
        "total_results": None,
        "pages": None,
        "query_used": "",
        "queries_used": [],
        "searched_names": [
            {
                "surname": form["surname"],
                "full_name": form["full_name"],
                "source": form["source"],
            }
            for form in forms
        ],
        "totals_by_surname": {},
        "search_url": BASE + "/",
        "record_url": None,
        "direct_fetch": bool(direct_url),
        "direct_url": direct_url,
        "error": None,
        "name_parts": parts,
    }
    if not (first and last):
        result["error"] = "first and last name required"
        return result
    facts = pv.SubjectFacts.from_dict(subject_facts or {})
    subject_states = list(facts.states or [])
    if state and state not in subject_states:
        subject_states.append(state)
    subject_cities = list(facts.cities or [])
    if city and city not in subject_cities:
        subject_cities.append(city)
    subject_streets = list(getattr(facts, "streets", []) or [])
    relative_names = list(facts.relative_names or [])

    try:
        from chrome_cdp import ChromeSession
    except ImportError as exc:
        result["error"] = f"chrome_cdp unavailable: {exc}"
        return result

    try:
        with ChromeSession() as browser:
            ctx = browser.contexts[0]
            page = ctx.new_page()
            try:
                if direct_url:
                    case = _fetch_case_page(page, direct_url)
                    case["searched_surname"] = last
                    case["variant_source"] = "primary"
                    result["cases"] = [case]
                    result["record_url"] = direct_url
                    result["search_url"] = direct_url
                    result["total_results"] = 1
                    return result
                pooled: List[Dict[str, Any]] = []
                form_totals: List[int] = []
                form_pages: List[int] = []
                for form in forms:
                    form_parts = pv.normalize_name_parts(
                        form["first"], form["last"], form["full_name"]
                    )
                    middles = form_parts["middles"] or parts["middles"]
                    parsed: Dict[str, Any] = {
                        "total_results": None, "pages": None, "cases": [],
                    }
                    for query in _queries(form["first"], form["last"], middles):
                        html = _run_search(page, query)
                        if not html:
                            continue
                        if _is_interstitial(html):
                            # A surname form went unchecked: the
                            # source was not fully searched, so
                            # the run ends in error (incomplete
                            # upstream) with the cases pooled so
                            # far kept for the record — never a
                            # silent partial success.
                            result["error"] = (
                                "JudyRecords bot-check page did not clear "
                                "in the real browser"
                            )
                            result["cases"] = pv.dedupe_pooled_candidates(pooled)
                            return result
                        parsed = parse_results_html(html)
                        result["queries_used"].append(query)
                        if not result["query_used"]:
                            result["query_used"] = query
                            result["search_url"] = page.url
                        if parsed["cases"]:
                            break
                    if parsed["total_results"] is not None:
                        form_totals.append(parsed["total_results"])
                        result["totals_by_surname"][form["surname"]] = (
                            parsed["total_results"]
                        )
                    if parsed["pages"] is not None:
                        form_pages.append(parsed["pages"])
                    for case in parsed["cases"]:
                        case["searched_surname"] = form["surname"]
                        case["variant_source"] = form["source"]
                        pooled.append(case)
                # Site-reported totals summed across surname
                # searches (a case can count under two surnames;
                # totals_by_surname carries the per-form detail).
                result["total_results"] = (
                    sum(form_totals) if form_totals else None
                )
                result["pages"] = max(form_pages) if form_pages else None
                cases = pv.dedupe_pooled_candidates(pooled)
                result["cases"] = cases
                fetches = 0
                for case in cases:
                    case["preliminary_corroborated"] = (
                        _preliminary_corroboration(
                            case, subject_states, subject_cities,
                            subject_streets, relative_names,
                        )
                    )
                    if not case["preliminary_corroborated"]:
                        continue
                    if fetches >= MAX_CASE_FETCHES:
                        continue
                    fetches += 1
                    try:
                        page.goto(
                            case["record_url"],
                            wait_until="domcontentloaded", timeout=60000,
                        )
                        page.wait_for_timeout(4000)
                        detail_html = _page_content(page)
                        detail = parse_case_html(detail_html)
                        for key in (
                            "case_number", "caption", "case_type",
                            "filing_date", "court", "parties",
                            "charges", "status", "disposition",
                        ):
                            if detail.get(key):
                                case[key] = detail[key]
                        case["events"] = detail.get("events") or []
                        case["detail_fetched"] = True
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "judy case fetch failed for %s: %s",
                            case.get("record_id"), exc,
                        )
                result["cases"] = cases
            finally:
                page.close()
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
    return result
