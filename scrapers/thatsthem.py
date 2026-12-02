"""That's Them people search (T83).

Drives thatsthem.com from Mat's real Chrome via CDP (the shared
bot-avoidance pattern). The /name/{First}-{Last} page renders one
``div.record`` card per candidate person inline — no detail-page
click needed. Candidates must pass the deterministic identity-
verification gate (person_verification.py): name agreement plus
at least one corroborating fact (birth year/age, known city,
identifier corroboration, relative or street overlap). Only a
verified, unambiguous candidate is returned as chosen; unverified
or ambiguous candidates carry their verdicts and are never
chosen. The reverse phone lookup likewise only chooses a record
actually tied to the queried number.

Free-tier reality (verified live 2026-12-01): birth month/year,
age, aliases, city/state, address street names + city/state/ZIP,
family names, phone area/exchange prefixes, and email
first-letter+domain are visible. Full phone numbers, house
numbers, and full emails are masked server-side (the saved page
carries only prefix text and redaction spans — attribute/script/
meta scan on 2026-12-01 found no encoded full digits). The parser
still scans card attributes (tel: hrefs, data-*, title) for full
NANP numbers and records them when actually present; otherwise it
records prefixes and masked emails as partial data and never
fabricates completions.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import partial_identifiers as pi
import person_verification as pv

logger = logging.getLogger(__name__)

BASE = "https://thatsthem.com"
_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        ["january", "february", "march", "april", "may", "june",
         "july", "august", "september", "october", "november", "december"]
    )
}
_SECTION_LABELS = [
    "phone numbers", "current address", "previous addresses",
    "email addresses", "family", "associates",
]


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def _segments(el: Any) -> List[str]:
    """Visible text segments of an element in document order."""
    text = el.get_text("|", strip=True)
    return [s.strip() for s in text.split("|") if s.strip()]


def _parse_addresses(segments: List[str]) -> List[Dict[str, str]]:
    """Parse 'Street | City, ST ZIP' segment pairs into addresses."""
    out: List[Dict[str, str]] = []
    i = 0
    city_re = re.compile(r"^(.+?),\s*([A-Z]{2})\s*(\d{5})?$")
    while i < len(segments):
        seg = segments[i]
        if "uncover" in seg.lower() or "reveal" in seg.lower():
            i += 1
            continue
        m = city_re.match(seg)
        if m:
            street = segments[i - 1] if i > 0 and not city_re.match(segments[i - 1]) else ""
            out.append({
                "street": street,
                "city": m.group(1).strip(),
                "state": m.group(2),
                "zip": m.group(3) or "",
                "partial": True,
            })
            i += 1
            continue
        i += 1
    # Dedupe identical addresses (current often repeats in previous).
    seen = set()
    deduped = []
    for addr in out:
        key = (addr["street"].lower(), addr["city"].lower(), addr["zip"])
        if key not in seen:
            seen.add(key)
            deduped.append(addr)
    return deduped


_FULL_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?1[-. ]?)?\(?([2-9]\d{2})\)?[-. ]?([2-9]\d{2})[-. ]?(\d{4})\b"
)


def _full_phones_in_card(card: Any) -> List[str]:
    """Return full NANP numbers actually present in card attributes.

    Scans href (tel:), data-*, title, and aria-label attributes for
    complete 10-digit numbers. Masked prefix text never matches, so
    an empty list means the page truly carries no full digits.
    """
    found: List[str] = []
    for el in card.find_all(True):
        for key, value in (el.attrs or {}).items():
            if key in ("class", "style", "id"):
                continue
            text = " ".join(value) if isinstance(value, list) else str(value)
            for m in _FULL_PHONE_RE.finditer(text):
                number = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
                if number not in found:
                    found.append(number)
    return found


def parse_record(card: Any) -> Dict[str, Any]:
    """Parse one That's Them record card into structured fields."""
    segments = _segments(card)
    text = " ".join(segments)
    h2 = card.find("h2")
    name = h2.get_text(" ", strip=True) if h2 else ""

    aliases: List[str] = []
    m = re.search(r"Known as:\s*(.+?)\s+Lives in", text)
    if m:
        aliases = [
            a.strip() for a in m.group(1).split("•") if a.strip()
        ]

    city = state = None
    m = re.search(r"Lives in\s+(.+?),\s*([A-Z]{2})\b", text)
    if m:
        city, state = m.group(1).strip(), m.group(2)

    birth_month = birth_year = age = None
    m = re.search(r"Born\s+([A-Za-z]+)\s+(\d{4})\s*\((\d+)\s+years old\)", text)
    if m:
        birth_month = _MONTHS.get(m.group(1).lower())
        birth_year = int(m.group(2))
        age = int(m.group(3))

    # Split segments into labeled sections.
    sections: Dict[str, List[str]] = {}
    current: Optional[str] = None
    for seg in segments:
        low = seg.lower().rstrip(":")
        if low in _SECTION_LABELS:
            current = low
            sections[current] = []
            continue
        if current:
            sections[current].append(seg)

    phone_prefixes = [
        s for s in sections.get("phone numbers", [])
        if re.match(r"^\d{3}-\d{3}-?$", s)
    ]
    # Masked emails render as two segments: "m" + "@yahoo.com".
    masked_emails: List[str] = []
    email_segs = sections.get("email addresses", [])
    for idx, seg in enumerate(email_segs):
        if seg.startswith("@") and idx > 0 and len(email_segs[idx - 1]) <= 2:
            masked_emails.append(f"{email_segs[idx - 1]}{seg}")
        elif "@" in seg and not seg.startswith("@"):
            masked_emails.append(seg)

    def _names_from(section: List[str]) -> List[str]:
        names: List[str] = []
        for seg in section:
            low = seg.lower()
            if low.startswith("view profile") or low in (
                "demographics", "household", "interests",
            ):
                break
            tokens = seg.split()
            if (
                2 <= len(tokens) <= 4
                and all(t[0].isupper() for t in tokens if t[0].isalpha())
                and not any(ch.isdigit() for ch in seg)
                and len(seg) < 40
            ):
                names.append(seg)
        return names

    family = _names_from(sections.get("family", []))
    associates = _names_from(sections.get("associates", []))

    partial_phones = []
    for prefix in dict.fromkeys(phone_prefixes):
        parsed = pi.parse_partial_phone(prefix)
        if parsed:
            partial_phones.append(parsed)
    partial_emails = []
    for masked in dict.fromkeys(masked_emails):
        parsed = pi.parse_partial_email(masked)
        if parsed:
            partial_emails.append(parsed)

    return {
        "name": name,
        "aliases": aliases,
        "city": city,
        "state": state,
        "birth_month": birth_month,
        "birth_year": birth_year,
        "age": age,
        "phone_prefixes": list(dict.fromkeys(phone_prefixes)),
        "partial_phones": partial_phones,
        "partial_emails": partial_emails,
        "phones_full": _full_phones_in_card(card),
        "current_address": (
            (_parse_addresses(sections.get("current address", [])) or [None])[0]
        ),
        "previous_addresses": _parse_addresses(
            sections.get("previous addresses", [])
        ),
        "masked_emails": list(dict.fromkeys(masked_emails)),
        "family": family,
        "associates": associates,
    }


def parse_search_html(html: str) -> List[Dict[str, Any]]:
    """Parse all candidate records from a That's Them results page."""
    soup = _soup(html)
    cards = soup.select("div.record")
    candidates: List[Dict[str, Any]] = []
    for card in cards:
        try:
            rec = parse_record(card)
        except Exception as exc:  # noqa: BLE001 - drop bad cards, keep run
            logger.warning("thatsthem card parse failed: %s", exc)
            continue
        if rec.get("name"):
            candidates.append(rec)
    return candidates


def _facts_from_args(
    first: str,
    last: str,
    birth_year: Optional[int] = None,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
    known_phones: Optional[List[str]] = None,
    known_emails: Optional[List[str]] = None,
    known_partial_phones: Optional[List[Dict[str, Any]]] = None,
    known_partial_emails: Optional[List[Dict[str, Any]]] = None,
    subject_facts: Optional[Dict[str, Any]] = None,
) -> pv.SubjectFacts:
    """Subject facts from an explicit dict or the legacy search args."""
    parts = pv.normalize_name_parts(first, last)
    first_n = parts["first"] or first
    last_n = parts["last"] or last
    if subject_facts:
        facts = pv.SubjectFacts.from_dict(subject_facts)
        # Repair a stored surname carrying a middle initial
        # ("A Labaume") so verification compares real surnames.
        fact_parts = pv.normalize_name_parts(facts.first, facts.last)
        facts.first = fact_parts["first"] or facts.first or first_n
        facts.last = fact_parts["last"] or facts.last or last_n
        for variant in parts["variants"] + fact_parts["variants"]:
            if variant not in facts.aliases:
                facts.aliases.append(variant)
        return facts
    return pv.SubjectFacts.from_dict({
        "first": first_n,
        "last": last_n,
        "aliases": parts["variants"],
        "birth_year": birth_year,
        "age": age,
        "cities": [city] if city else [],
        "states": [state] if state else [],
        "phones": known_phones or [],
        "emails": known_emails or [],
        "partial_phones": known_partial_phones or [],
        "partial_emails": known_partial_emails or [],
    })


def _verification_candidate(cand: Dict[str, Any]) -> Dict[str, Any]:
    """Adapt a That's Them record card to verifier fields."""
    cities: List[str] = []
    states: List[str] = []
    streets: List[str] = []

    def _add_address(addr: Optional[Dict[str, Any]]) -> None:
        if not addr:
            return
        if addr.get("city"):
            cities.append(str(addr["city"]))
        if addr.get("state"):
            states.append(str(addr["state"]))
        if addr.get("street"):
            streets.append(str(addr["street"]))

    if cand.get("city"):
        cities.append(str(cand["city"]))
    if cand.get("state"):
        states.append(str(cand["state"]))
    _add_address(cand.get("current_address"))
    for addr in cand.get("previous_addresses") or []:
        _add_address(addr)
    relatives = [str(n) for n in cand.get("family") or [] if n]
    relatives += [str(n) for n in cand.get("associates") or [] if n]
    return {
        "name": cand.get("name") or "",
        "aliases": list(cand.get("aliases") or []),
        "age": cand.get("age"),
        "birth_year": cand.get("birth_year"),
        "cities": cities,
        "states": states,
        "streets": streets,
        "phones": list(cand.get("phones_full") or []),
        "emails": [],
        "partial_phones": list(cand.get("partial_phones") or []),
        "partial_emails": list(cand.get("partial_emails") or []),
        "relatives": relatives,
    }


def score_candidate(
    cand: Dict[str, Any],
    first: str,
    last: str,
    birth_year: Optional[int] = None,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
    known_phones: Optional[List[str]] = None,
    known_emails: Optional[List[str]] = None,
    known_partial_phones: Optional[List[Dict[str, Any]]] = None,
    known_partial_emails: Optional[List[Dict[str, Any]]] = None,
) -> float:
    """Verification ranking score 0..1 for a That's Them candidate.

    Delegates to person_verification: the score ranks candidates,
    but selection is rule-based (name agreement + corroboration),
    not threshold-based. Sets ``cand["partial_corroboration"]``
    and ``cand["verification"]`` for downstream reporting.
    """
    facts = _facts_from_args(
        first, last, birth_year, age, city, state,
        known_phones, known_emails,
        known_partial_phones, known_partial_emails,
    )
    verdict = pv.verify_candidate(facts, _verification_candidate(cand))
    cand["verification"] = verdict
    cand["partial_corroboration"] = partial_corroboration(
        cand, known_phones, known_emails,
        known_partial_phones, known_partial_emails,
    )
    return verdict["score"]


def partial_corroboration(
    cand: Dict[str, Any],
    known_phones: Optional[List[str]] = None,
    known_emails: Optional[List[str]] = None,
    known_partial_phones: Optional[List[Dict[str, Any]]] = None,
    known_partial_emails: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Corroboration of a candidate's masks against known identifiers.

    Checks candidate partials against known full values and against
    previously stored partials (mask-vs-mask agreement).
    """
    facts = pv.SubjectFacts.from_dict({
        "phones": known_phones or [],
        "emails": known_emails or [],
        "partial_phones": known_partial_phones or [],
        "partial_emails": known_partial_emails or [],
    })
    return pv.partial_corroboration(
        cand.get("partial_phones") or [],
        cand.get("partial_emails") or [],
        facts,
    )


def _page_content(page: Any, attempts: int = 5) -> str:
    """Read page HTML, retrying through navigation races.

    Playwright raises "Unable to retrieve content because the page
    is navigating" when content() lands mid-navigation (redirects,
    late script navigations). Wait for the page to settle and retry
    instead of failing the fetch.
    """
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


def _fetch_cdp(url: str, wait_selector: str = "div.record") -> Optional[str]:
    """Fetch a That's Them page via Mat's real Chrome; tab closed after."""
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
            try:
                page.wait_for_selector(wait_selector, timeout=20000)
            except Exception:  # noqa: BLE001 - zero-result pages have no cards
                page.wait_for_timeout(3000)
            page.wait_for_timeout(1500)
            return _page_content(page)
        finally:
            page.close()


def search_person(
    first: str,
    last: str,
    birth_year: Optional[int] = None,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
    known_phones: Optional[List[str]] = None,
    known_emails: Optional[List[str]] = None,
    known_partial_phones: Optional[List[Dict[str, Any]]] = None,
    known_partial_emails: Optional[List[Dict[str, Any]]] = None,
    subject_facts: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Search That's Them for a person; return only a verified match.

    Candidates must pass the person-verification gate (name
    agreement + at least one corroborating fact). Known
    full/partial identifiers partially verify candidates: masks
    consistent with them corroborate identity and are reported per
    candidate as ``partial_corroboration``.

    Returns:
        Dict with candidates (each scored + carrying its verdict),
        chosen (the verified candidate, else None), verification
        ({verified, ambiguous, chosen_verdict,
        candidate_verdicts}), search_url, and error. Never raises.
    """
    # Normalize before building the /name/First-Last URL: a
    # stored surname with a leading middle initial ("A Labaume")
    # produces a URL That's Them has no record under.
    parts = pv.normalize_name_parts(first, last)
    first = parts["first"] or (first or "").strip()
    last = parts["last"] or (last or "").strip()
    url = f"{BASE}/name/{quote(first)}-{quote(last)}"
    result: Dict[str, Any] = {
        "candidates": [], "chosen": None, "search_url": url, "error": None,
        "name_parts": parts,
        "verification": {
            "verified": False, "ambiguous": False,
            "chosen_verdict": None, "candidate_verdicts": [],
        },
    }
    if not (first and last):
        result["error"] = "first and last name required"
        return result
    try:
        html = _fetch_cdp(url)
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
        return result
    if not html:
        result["error"] = "page fetch failed"
        return result
    facts = _facts_from_args(
        first, last, birth_year, age, city, state,
        known_phones, known_emails,
        known_partial_phones, known_partial_emails,
        subject_facts=subject_facts,
    )
    candidates = parse_search_html(html)
    adapted = [_verification_candidate(cand) for cand in candidates]
    selection = pv.select_verified(facts, adapted)
    for cand, verdict in zip(candidates, selection["verdicts"]):
        cand["score"] = verdict["score"]
        cand["verification"] = verdict
        cand["partial_corroboration"] = pv.partial_corroboration(
            cand.get("partial_phones") or [],
            cand.get("partial_emails") or [],
            facts,
        )
    chosen = (
        candidates[selection["chosen_index"]]
        if selection["chosen"] is not None
        else None
    )
    candidates.sort(key=lambda c: c["score"], reverse=True)
    result["candidates"] = candidates
    result["chosen"] = chosen
    result["verification"] = pv.verification_block(selection)
    return result


def search_phone(phone: str) -> Dict[str, Any]:
    """Reverse phone lookup on That's Them (records when present).

    The chosen record must actually be tied to the queried number:
    a full number present in the record, or a masked prefix
    consistent with it. Records that merely appear on the results
    page without that tie are returned as candidates, never
    chosen; two tied records are ambiguous and neither is chosen.
    """
    digits = re.sub(r"\D", "", phone or "")
    result: Dict[str, Any] = {
        "candidates": [], "chosen": None, "error": None, "search_url": None,
        "verification": {
            "verified": False, "ambiguous": False,
            "chosen_verdict": None, "candidate_verdicts": [],
        },
    }
    if len(digits) != 10:
        result["error"] = "10-digit US number required"
        return result
    url = f"{BASE}/phone/{digits[:3]}-{digits[3:6]}-{digits[6:]}"
    result["search_url"] = url
    try:
        html = _fetch_cdp(url)
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
        return result
    if not html:
        result["error"] = "page fetch failed"
        return result
    candidates = parse_search_html(html)
    facts = pv.SubjectFacts.from_dict({"phones": [digits]})
    verdicts: List[Dict[str, Any]] = []
    for cand in candidates:
        tied = digits in {
            pi.normalize_phone_digits(p) for p in cand.get("phones_full") or []
        }
        corr = pv.partial_corroboration(
            cand.get("partial_phones") or [], [], facts
        )
        if corr["tier"] in ("weak", "strong"):
            tied = True
        verdict = {
            "verified": bool(tied),
            "score": 1.0 if tied else 0.0,
            "name_agreement": "none",
            "corroborators": ["identifier"] if tied else [],
            "rejects": [] if tied else ["number_not_tied"],
            "reasons": (
                ["record carries the queried number"]
                if tied
                else ["record is not tied to the queried number"]
            ),
        }
        cand["verification"] = verdict
        cand["score"] = verdict["score"]
        verdicts.append(verdict)
    tied_indexes = [i for i, v in enumerate(verdicts) if v["verified"]]
    result["candidates"] = candidates
    result["verification"]["candidate_verdicts"] = verdicts
    if len(tied_indexes) == 1:
        result["chosen"] = candidates[tied_indexes[0]]
        result["verification"]["verified"] = True
        result["verification"]["chosen_verdict"] = verdicts[tied_indexes[0]]
    elif len(tied_indexes) > 1:
        result["verification"]["ambiguous"] = True
    return result
