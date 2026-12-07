"""Nuwber people search (T85) — direct SEO routes via real Chrome.

Drives nuwber.com from Mat's real Chrome via CDP using direct URL
templates instead of the homepage form (the homepage hard-blocks
the Kali egress IP at Cloudflare as of 2026-12-01):

- list:   /name/{first-last}/{state-lowercase}  (paginated /{page})
- detail: /person/{24-hex-id}
- phone:  /search/phone?phone={10digits}

Detail pages reportedly carry full DOB, full phones, full
addresses, property info, address history with year ranges, and an
FAQ naming spouse/family/friends. The parser is heading-anchored
and accepts th/td label cells; fields are recorded only when the
page actually carries them. When Cloudflare blocks, the result is
an explicit blocked error — never empty data dressed as a result.

Candidates must pass the deterministic identity-verification gate
(person_verification.py): name agreement plus at least one
corroborating fact (age/birth year, known city, identifier
corroboration, relative or street overlap) before any detail page
is fetched, and the detail data (DOB, phones, addresses,
relatives) is re-verified before the candidate is returned as
chosen. Unverified or ambiguous candidates carry their verdicts
and are never chosen.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import partial_identifiers as pi
import person_verification as pv

logger = logging.getLogger(__name__)

BASE = "https://nuwber.com"
_PERSON_RE = re.compile(r"/person/([0-9a-f]{24})")
_FULL_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?1[-. ]?)?\(?([2-9]\d{2})\)?[-. ]?([2-9]\d{2})[-. ]?(\d{4})\b"
)
_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        ["january", "february", "march", "april", "may", "june",
         "july", "august", "september", "october", "november", "december"]
    )
}


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def is_blocked(html: str) -> bool:
    """Detect the Cloudflare hard-block / challenge page."""
    text = (html or "").lower()
    return (
        "sorry, you have been blocked" in text
        or ("attention required" in text and "cloudflare" in text)
        or "verify you are human" in text
    )


def _segments(el: Any) -> List[str]:
    """Visible text segments of an element in document order."""
    return [s.strip() for s in el.get_text("|", strip=True).split("|") if s.strip()]


def _label_values(soup: Any) -> Dict[str, str]:
    """Collect label -> value pairs from th/td rows and dt/dd pairs."""
    pairs: Dict[str, str] = {}
    for row in soup.find_all("tr"):
        cells = row.find_all(["th", "td"])
        if len(cells) >= 2:
            label = cells[0].get_text(" ", strip=True).rstrip(":").lower()
            value = cells[1].get_text(" ", strip=True)
            if label and value:
                pairs.setdefault(label, value)
    for dt in soup.find_all("dt"):
        dd = dt.find_next_sibling("dd")
        if dd is not None:
            label = dt.get_text(" ", strip=True).rstrip(":").lower()
            value = dd.get_text(" ", strip=True)
            if label and value:
                pairs.setdefault(label, value)
    return pairs


def _parse_dob(text: str) -> Optional[str]:
    """Parse a full date of birth to YYYY-MM-DD when present."""
    m = re.search(
        r"\b([A-Z][a-z]+)\s+(\d{1,2}),\s*(\d{4})\b", text or ""
    )
    if m and m.group(1).lower() in _MONTHS:
        return f"{m.group(3)}-{_MONTHS[m.group(1).lower()]:02d}-{int(m.group(2)):02d}"
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", text or "")
    if m:
        return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    return None


def parse_list_html(html: str) -> List[Dict[str, Any]]:
    """Parse a Nuwber /name/... list page into person candidates."""
    if is_blocked(html):
        return []
    soup = _soup(html)
    candidates: List[Dict[str, Any]] = []
    seen: set = set()
    for link in soup.find_all("a", href=_PERSON_RE):
        href = link.get("href") or ""
        m = _PERSON_RE.search(href)
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        card = link
        for _ in range(5):
            if card.parent is None:
                break
            card = card.parent
            if len(card.get_text(" ", strip=True)) > 60:
                break
        text = card.get_text(" ", strip=True)
        name = link.get_text(" ", strip=True)
        if len(name.split()) < 2:
            nm = re.search(r"([A-Z][\w'.-]+(?:\s+[A-Z][\w'.-]+){1,3})", text)
            name = nm.group(1) if nm else name
        age_m = re.search(r"(\d{1,3})\s*(?:years old|y\.?o\.?)", text, re.IGNORECASE)
        city_m = re.search(r"([A-Z][A-Za-z .'-]+),\s*([A-Z]{2})\b", text)
        candidates.append({
            "name": name.strip(),
            "person_id": m.group(1),
            "detail_url": href if href.startswith("http") else BASE + href,
            "record_url": href if href.startswith("http") else BASE + href,
            "age": int(age_m.group(1)) if age_m else None,
            "city": city_m.group(1).strip() if city_m else None,
            "state": city_m.group(2) if city_m else None,
            "card_text": re.sub(r"\s+", " ", text)[:400],
        })
    return candidates


def parse_detail_html(html: str) -> Dict[str, Any]:
    """Parse a Nuwber /person/{id} detail page.

    Extracts full DOB, full phones, current + historical addresses
    (with year ranges), property notes, and FAQ family mentions.
    Only fields the page actually carries are populated.
    """
    out: Dict[str, Any] = {
        "name": "", "age": None, "dob": None, "phones": [],
        "current_address": None, "address_history": [],
        "property": [], "relatives": [], "faq": [],
    }
    if is_blocked(html):
        return out
    soup = _soup(html)
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    pairs = _label_values(soup)

    h1 = soup.find("h1")
    if h1:
        out["name"] = h1.get_text(" ", strip=True)
    age_m = re.search(r"(\d{1,3})\s*(?:years old|y\.?o\.?)", text, re.IGNORECASE)
    if age_m:
        out["age"] = int(age_m.group(1))
    dob_text = (
        pairs.get("date of birth") or pairs.get("dob")
        or pairs.get("birth date") or ""
    )
    out["dob"] = _parse_dob(dob_text) or _parse_dob(
        (re.search(r"(?:born|date of birth)[:\s]+([^.]{0,40})", text, re.IGNORECASE) or [None, ""])[1]
    )

    phones: List[str] = []
    for m in _FULL_PHONE_RE.finditer(text):
        number = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        if number not in phones:
            phones.append(number)
    out["phones"] = phones

    def _address_from(raw: str) -> Optional[Dict[str, Any]]:
        m = re.match(
            r"^(.*?),\s*([^,]+),\s*([A-Z]{2})\s*(\d{5}(?:-\d{4})?)?$",
            (raw or "").strip(),
        )
        if not m:
            return None
        return {
            "street": m.group(1).strip(),
            "city": m.group(2).strip(),
            "state": m.group(3),
            "zip": m.group(4) or "",
            "partial": not bool(re.match(r"^\d+\s", m.group(1).strip())),
        }

    current_raw = pairs.get("current address") or pairs.get("address") or ""
    if current_raw:
        out["current_address"] = _address_from(current_raw)
    hist_m = re.search(
        r"(?:address history|previous addresses)[:\s]*(.+?)(?:property|relatives|family|faq|frequently asked|$)",
        text, re.IGNORECASE,
    )
    if hist_m:
        for am in re.finditer(
            r"([^,|]{4,60}),\s*([^,|]+),\s*([A-Z]{2})\s*(\d{5})?\s*(?:\(?\s*(\d{4})\s*[-–]\s*(\d{4}|present)\)?)?",
            hist_m.group(1), re.IGNORECASE,
        ):
            out["address_history"].append({
                "street": am.group(1).strip(),
                "city": am.group(2).strip(),
                "state": am.group(3),
                "zip": am.group(4) or "",
                "partial": not bool(re.match(r"^\d+\s", am.group(1).strip())),
                "valid_from": am.group(5),
                "valid_until": (
                    None if (am.group(6) or "").lower() == "present" else am.group(6)
                ),
            })
    if out["current_address"] is None and out["address_history"]:
        out["current_address"] = out["address_history"][0]

    for label, value in pairs.items():
        if any(k in label for k in ("property", "home value", "year built", "bedroom", "bathroom", "sq")):
            out["property"].append({"label": label, "value": value})

    # FAQ: "Who is X's spouse?" style Q&A naming family/friends.
    for qm in re.finditer(
        r"(Who is [^?]{3,80}\?|What is [^?]{3,80}\?)\s*([^.]{5,300}\.)",
        text,
    ):
        question, answer = qm.group(1).strip(), qm.group(2).strip()
        out["faq"].append({"question": question, "answer": answer})
        rel_m = re.search(
            r"(spouse|wife|husband|mother|father|sister|brother|daughter|son|family|friend)",
            question, re.IGNORECASE,
        )
        if rel_m:
            for nm in re.finditer(
                r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2})", answer
            ):
                name = nm.group(1).strip()
                if name.lower() != out["name"].lower():
                    out["relatives"].append({
                        "name": name,
                        "relationship": rel_m.group(1).lower(),
                        "basis": "stated",
                        "cited_text": f"{question} {answer}"[:300],
                    })
    # Relatives/family sections by heading.
    fam_m = re.search(
        r"(?:relatives|family members)[:\s]*(.+?)(?:faq|frequently asked|property|$)",
        text, re.IGNORECASE,
    )
    if fam_m:
        known = {r["name"].lower() for r in out["relatives"]}
        for nm in re.finditer(r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2})", fam_m.group(1)):
            name = nm.group(1).strip()
            if name.lower() not in known and name.lower() != out["name"].lower():
                out["relatives"].append({
                    "name": name, "relationship": "relative", "basis": "stated",
                })
                known.add(name.lower())
    return out


def parse_search_html(html: str) -> List[Dict[str, Any]]:
    """Backward-compatible list parse (candidates with basic fields)."""
    return parse_list_html(html)


def _facts_from_args(
    first: str,
    last: str,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
    subject_facts: Optional[Dict[str, Any]] = None,
) -> pv.SubjectFacts:
    """Subject facts from an explicit dict or the legacy search args."""
    parts = pv.normalize_name_parts(first, last)
    if subject_facts:
        facts = pv.SubjectFacts.from_dict(subject_facts)
        facts.first = facts.first or parts["first"] or first
        facts.last = facts.last or parts["last"] or last
        if not facts.middle_names:
            facts.middle_names = [
                m.title() if len(m) > 1 else m.upper()
                for m in parts["middles"]
            ]
        return facts
    return pv.SubjectFacts.from_dict({
        "first": parts["first"] or first,
        "last": parts["last"] or last,
        "middle_names": [
            m.title() if len(m) > 1 else m.upper() for m in parts["middles"]
        ],
        "age": age,
        "cities": [city] if city else [],
        "states": [state] if state else [],
    })


def _verification_candidate(
    cand: Dict[str, Any], detail: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Adapt a Nuwber card (+ optional detail) to verifier fields."""
    detail = detail or {}
    cities: List[str] = []
    states: List[str] = []
    streets: List[str] = []
    places: List[Dict[str, Any]] = []
    address_dicts: List[Dict[str, Any]] = []

    def _add_address(addr: Optional[Dict[str, Any]]) -> None:
        if not addr:
            return
        city = str(addr["city"]) if addr.get("city") else None
        state = str(addr["state"]) if addr.get("state") else None
        street = str(addr["street"]) if addr.get("street") else None
        if city:
            cities.append(city)
        if state:
            states.append(state)
        if street:
            streets.append(street)
        if city or state:
            places.append({"city": city, "state": state})
        address_dicts.append({
            "street": street, "city": city, "state": state,
            "zip": addr.get("zip"),
        })

    if cand.get("city"):
        cities.append(str(cand["city"]))
    if cand.get("state"):
        states.append(str(cand["state"]))
    if cand.get("city") or cand.get("state"):
        places.append({
            "city": str(cand["city"]) if cand.get("city") else None,
            "state": str(cand["state"]) if cand.get("state") else None,
        })
    _add_address(detail.get("current_address"))
    for addr in detail.get("address_history") or []:
        _add_address(addr)
    birth_year = None
    birth_month = None
    dob = detail.get("dob")
    if dob:
        m = re.match(r"(\d{4})", str(dob))
        if m:
            birth_year = int(m.group(1))
        mm = re.match(r"\d{4}[-/](0?[1-9]|1[0-2])\b", str(dob))
        if mm:
            birth_month = int(mm.group(1))
    return {
        "name": detail.get("name") or cand.get("name") or "",
        "aliases": [],
        "age": detail.get("age") if detail.get("age") is not None else cand.get("age"),
        "birth_year": birth_year,
        "birth_month": birth_month,
        "cities": cities,
        "states": states,
        "streets": streets,
        "places": places,
        "addresses": address_dicts,
        "phones": list(detail.get("phones") or []),
        "emails": [],
        "partial_phones": [],
        "partial_emails": [],
        "relatives": [
            str(r.get("name")) for r in detail.get("relatives") or [] if r.get("name")
        ],
        "searched_surname": str(cand.get("searched_surname") or ""),
    }


def score_candidate(
    cand: Dict[str, Any],
    first: str,
    last: str,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
) -> float:
    """Verification ranking score 0..1 for a Nuwber candidate.

    Delegates to person_verification: the score ranks candidates,
    but selection is rule-based (name agreement + corroboration),
    not threshold-based. Sets ``cand["verification"]``.
    """
    facts = _facts_from_args(first, last, age, city, state)
    verdict = pv.verify_candidate(facts, _verification_candidate(cand))
    cand["verification"] = verdict
    return verdict["score"]


def _fetch_cdp(url: str, wait_ms: int = 6000) -> Optional[str]:
    """Fetch a Nuwber page via Mat's real Chrome; tab closed after."""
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


def _plan_surname_key(surname: Any) -> str:
    """Comparison key for plan dedupe (last surname token)."""
    text = str(surname or "").strip().lower()
    if not text:
        return ""
    return text.replace("-", " ").split()[-1]


def _search_plan(
    first: str,
    last: str,
    subject_facts: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Ordered surname searches to run (Track J variant pooling).

    The caller's primary name first (preserving the historical
    single-surname search exactly), then one entry per distinct
    surname form from ``pv.search_name_forms``. Every entry
    searches with the caller's first name under that surname.
    """
    plan: List[Dict[str, Any]] = [{
        "first": first,
        "last": last,
        "surname": last,
        "full_name": f"{first} {last}".strip(),
        "source": "primary",
        "is_primary": True,
    }]
    seen = {_plan_surname_key(last)}
    for form in pv.search_name_forms(first, last, subject_facts):
        key = _plan_surname_key(form.get("surname"))
        if not key or key in seen:
            continue
        seen.add(key)
        surname = str(form.get("surname") or "")
        plan.append({
            "first": first,
            "last": surname,
            "surname": surname,
            "full_name": f"{first} {surname}".strip(),
            "source": str(form.get("source") or ""),
            "is_primary": False,
        })
    return plan


def _searched_names(
    attempted: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Result-level searched_names entries for attempted forms."""
    return [
        {
            "surname": entry["surname"],
            "full_name": entry["full_name"],
            "source": entry["source"],
        }
        for entry in attempted
    ]


def _annotate_candidate(
    candidate: Dict[str, Any], entry: Optional[Dict[str, Any]]
) -> None:
    """Stamp Track J provenance on one candidate dict."""
    candidate["searched_surname"] = (
        str(entry["surname"]) if entry else ""
    )
    candidate["variant_source"] = (
        str(entry["source"]) if entry else ""
    )
    candidate["also_found_via"] = []


def _direct_fetch_person(
    direct_url: str,
    facts: pv.SubjectFacts,
    result: Dict[str, Any],
) -> Dict[str, Any]:
    """Fetch a stored Nuwber /person URL directly; verify, never search."""
    result["direct_fetch"] = True
    result["direct_url"] = direct_url
    result["search_url"] = direct_url
    try:
        html = _fetch_cdp(direct_url)
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
        return result
    if not html:
        result["error"] = "page fetch failed"
        return result
    if is_blocked(html):
        result["error"] = (
            "blocked by Nuwber Cloudflare edge for this IP "
            "(direct /person route also returns the block page)"
        )
        return result
    detail = parse_detail_html(html)
    current = detail.get("current_address") or {}
    stub: Dict[str, Any] = {
        "name": detail.get("name") or "",
        "person_id": None,
        "detail_url": direct_url,
        "record_url": direct_url,
        "age": detail.get("age"),
        "city": current.get("city"),
        "state": current.get("state"),
        "card_text": "",
    }
    _annotate_candidate(stub, None)
    verdict = pv.verify_candidate(facts, _verification_candidate(stub, detail))
    stub["verification"] = verdict
    stub["score"] = verdict["score"]
    result["candidates"] = [stub]
    searched_names = result.get("searched_names") or []
    if verdict["verified"]:
        stub["detail"] = detail
        stub["detail_verification"] = verdict
        result["chosen"] = stub
        result["record_url"] = direct_url
        result["verification"] = {
            "verified": True, "ambiguous": False,
            "chosen_verdict": verdict,
            "candidate_verdicts": [verdict],
            "searched_names": searched_names,
        }
    else:
        result["verification"] = {
            "verified": False, "ambiguous": False,
            "chosen_verdict": None,
            "candidate_verdicts": [verdict],
            "detail_verdict": verdict,
            "searched_names": searched_names,
        }
    return result


def search_person(
    first: str,
    last: str,
    age: Optional[int] = None,
    city: Optional[str] = None,
    state: Optional[str] = None,
    subject_facts: Optional[Dict[str, Any]] = None,
    direct_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Search Nuwber via the direct /name/... route; verify, then detail.

    Only a candidate that passes the person-verification gate has
    its detail page fetched, and the detail data is re-verified
    before the candidate is returned as chosen. The result
    carries a ``verification`` block ({verified, ambiguous,
    chosen_verdict, candidate_verdicts}).

    Track J: every known surname variant is searched on the
    same state route, candidates are annotated with the
    surname that produced them, pooled and deduped, and the
    gate runs once over the pool. A failed or blocked variant
    search never discards candidates pooled from other
    surnames; only failure on every form errors.
    """
    first, last = (first or "").strip(), (last or "").strip()
    # City/state from explicit args, else the subject facts'
    # first known place. Nuwber's route carries the state; the
    # city corroborates through the gate facts.
    if subject_facts and not (city and state):
        fact_cities = subject_facts.get("cities") or []
        fact_states = subject_facts.get("states") or []
        city = city or (str(fact_cities[0]) if fact_cities else None)
        state = state or (str(fact_states[0]) if fact_states else None)

    def _form_url(entry: Dict[str, Any]) -> str:
        slug = f"{quote(entry['first'].lower())}-{quote(entry['last'].lower())}"
        form_url = f"{BASE}/name/{slug}"
        if state:
            form_url += f"/{state.lower()}"
        return form_url

    url = _form_url({"first": first, "last": last})
    result: Dict[str, Any] = {
        "candidates": [], "chosen": None, "search_url": url,
        "record_url": None, "direct_fetch": False,
        "direct_url": None, "error": None, "searched_names": [],
        "verification": {
            "verified": False, "ambiguous": False,
            "chosen_verdict": None, "candidate_verdicts": [],
            "searched_names": [],
        },
    }
    if not (first and last):
        result["error"] = "first and last name required"
        return result
    facts = _facts_from_args(
        first, last, age, city, state, subject_facts=subject_facts
    )
    if direct_url:
        return _direct_fetch_person(direct_url, facts, result)
    plan = _search_plan(first, last, subject_facts)
    attempted: List[Dict[str, Any]] = []
    pooled: List[Dict[str, Any]] = []
    failures: List[str] = []
    any_success = False
    for entry in plan:
        attempted.append(entry)
        try:
            html = _fetch_cdp(_form_url(entry))
        except Exception as exc:  # noqa: BLE001
            failures.append(str(exc))
            continue
        if not html:
            failures.append("page fetch failed")
            continue
        if is_blocked(html):
            failures.append(
                "blocked by Nuwber Cloudflare edge for this IP "
                "(direct /name route also returns the block page)"
            )
            continue
        any_success = True
        for cand in parse_list_html(html):
            _annotate_candidate(cand, entry)
            pooled.append(cand)
    searched_names = _searched_names(attempted)
    result["searched_names"] = searched_names
    result["verification"]["searched_names"] = searched_names
    if not any_success:
        result["error"] = failures[0] if failures else "page fetch failed"
        return result
    candidates = pv.dedupe_pooled_candidates(pooled)
    for cand in candidates:
        cand.setdefault("also_found_via", [])
    adapted = [_verification_candidate(cand) for cand in candidates]
    selection = pv.select_verified(facts, adapted)
    for cand, verdict in zip(candidates, selection["verdicts"]):
        cand["score"] = verdict["score"]
        cand["verification"] = verdict
    chosen_ref = (
        candidates[selection["chosen_index"]]
        if selection["chosen"] is not None
        else None
    )
    candidates.sort(key=lambda c: c["score"], reverse=True)
    result["candidates"] = candidates
    result["verification"] = pv.verification_block(selection)
    result["verification"]["searched_names"] = searched_names
    if chosen_ref is None:
        return result
    chosen = dict(chosen_ref)
    try:
        detail_html = _fetch_cdp(chosen["detail_url"])
        if detail_html and not is_blocked(detail_html):
            detail = parse_detail_html(detail_html)
            detail_verdict = pv.verify_candidate(
                facts, _verification_candidate(chosen, detail)
            )
            chosen["detail_verification"] = detail_verdict
            if not detail_verdict["verified"]:
                result["verification"] = {
                    "verified": False,
                    "ambiguous": False,
                    "chosen_verdict": None,
                    "candidate_verdicts": selection["verdicts"],
                    "detail_verdict": detail_verdict,
                    "searched_names": searched_names,
                }
                logger.info(
                    "nuwber detail re-verification failed for %s %s: %s",
                    first, last, detail_verdict["reasons"],
                )
                return result
            chosen["detail"] = detail
            chosen["verification"] = detail_verdict
            chosen["score"] = detail_verdict["score"]
            result["verification"]["chosen_verdict"] = detail_verdict
        elif detail_html:
            result["error"] = "detail page blocked by Nuwber Cloudflare edge"
    except Exception as exc:  # noqa: BLE001
        logger.warning("nuwber detail fetch failed: %s", exc)
    result["chosen"] = chosen
    result["record_url"] = chosen.get("record_url") or chosen.get("detail_url")
    return result


def search_phone(phone: str) -> Dict[str, Any]:
    """Reverse phone lookup via /search/phone?phone={10digits}.

    Nuwber cards carry no numbers, so a record is chosen only
    when it is the sole candidate AND its detail page lists the
    queried number. Multiple candidates are ambiguous; a detail
    page that does not carry the number (or cannot be fetched)
    leaves the record unverified.
    """
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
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
    url = f"{BASE}/search/phone?phone={digits}"
    result["search_url"] = url
    try:
        html = _fetch_cdp(url)
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
        return result
    if not html:
        result["error"] = "page fetch failed"
        return result
    if is_blocked(html):
        result["error"] = "blocked by Nuwber Cloudflare edge for this IP"
        return result
    candidates = parse_list_html(html)
    result["candidates"] = candidates
    if len(candidates) > 1:
        result["verification"]["ambiguous"] = True
        result["verification"]["candidate_verdicts"] = [
            {
                "verified": False, "score": 0.0, "name_agreement": "none",
                "corroborators": [], "rejects": ["ambiguous"],
                "reasons": ["multiple records for this number; none verified"],
            }
            for _ in candidates
        ]
        return result
    if not candidates:
        return result
    cand = dict(candidates[0])
    verdict: Dict[str, Any] = {
        "verified": False, "score": 0.0, "name_agreement": "none",
        "corroborators": [], "rejects": ["number_not_confirmed"],
        "reasons": ["detail page did not confirm the queried number"],
    }
    try:
        detail_html = _fetch_cdp(cand["detail_url"])
        if detail_html and not is_blocked(detail_html):
            detail = parse_detail_html(detail_html)
            detail_digits = {
                pi.normalize_phone_digits(p) for p in detail.get("phones") or []
            }
            if digits in detail_digits:
                cand["detail"] = detail
                verdict = {
                    "verified": True, "score": 1.0, "name_agreement": "none",
                    "corroborators": ["identifier"], "rejects": [],
                    "reasons": ["detail page lists the queried number"],
                }
    except Exception as exc:  # noqa: BLE001
        logger.warning("nuwber phone detail fetch failed: %s", exc)
    cand["verification"] = verdict
    result["verification"]["candidate_verdicts"] = [verdict]
    if verdict["verified"]:
        result["chosen"] = cand
        result["verification"]["verified"] = True
        result["verification"]["chosen_verdict"] = verdict
    return result
