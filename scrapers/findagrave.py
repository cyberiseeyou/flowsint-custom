"""Find a Grave scraper (T20) — memorial search + family extraction.

Runs in Mat's real Chrome via CDP (chrome_cdp.ChromeSession), the
same stealth pattern as TPS/FTN/Beacon: connect to the running
Chrome, open one tab, close only that tab. Parsers are pure
functions over HTML so they are unit-testable against saved pages.

Page structure verified live 2026-12-01:
- Search: /memorial/search?firstname=&lastname=&birthyear=&deathyear=
  result cards link to /memorial/{id}/{slug}.
- Memorial: Birth/Death blocks ("12 Feb 1809", place), cemetery link
  /cemetery/{id}/{slug}, biography in #fullBio, photos on
  images.findagrave.com, and a "Family Members" section grouping
  Parents/Spouse/Children/Siblings as .member-item divs carrying
  data-href="/memorial/{id}/{slug}" plus name and year range.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus

BASE = "https://www.findagrave.com"

FAMILY_GROUPS = {
    "parents": "parent",
    "spouse": "spouse",
    "spouses": "spouse",
    "children": "child",
    "siblings": "sibling",
    "half siblings": "sibling",
}


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser fallback)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html, "html.parser")


def _text(node: Any) -> str:
    """Normalized visible text of a BeautifulSoup node."""
    if node is None:
        return ""
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


def _memorial_id_from_url(url: str) -> Optional[str]:
    """Extract the numeric memorial id from a Find a Grave URL."""
    m = re.search(r"/memorial/(\d+)", url or "")
    return m.group(1) if m else None


def parse_search_results(html: str, limit: int = 25) -> List[Dict[str, Any]]:
    """Parse memorial search result cards (.memorial-item blocks).

    Args:
        html: Search results page HTML.
        limit: Maximum candidates to return.

    Returns:
        Candidate dicts: memorial_id, name, birth_year, death_year,
        cemetery, url, photo_url.
    """
    soup = _soup(html)
    candidates: List[Dict[str, Any]] = []
    seen: set = set()
    cards = soup.select("div.memorial-item")
    if not cards:
        cards = [a.parent for a in soup.select("a[href*='/memorial/']") if a.parent]
    for card in cards:
        link = card.find("a", href=re.compile(r"/memorial/\d+"))
        if link is None:
            continue
        href = link.get("href") or ""
        mid = _memorial_id_from_url(href)
        if not mid or mid in seen or "/photo" in href or "/flower" in href:
            continue
        seen.add(mid)
        name_node = card.select_one("h2.name-grave i") or card.select_one("h2.name-grave")
        name = _text(name_node)
        name = re.sub(r"\s+(V Veteran|Famous Memorial|Veteran|Famous memorial)\s*$", "", name).strip()
        if not name:
            continue
        card_text = _text(card)
        birth_year = death_year = None
        m = re.search(
            r"(\d{1,2}\s+\w{3,9}\s+(\d{4}))\s*[–-]\s*(\d{1,2}\s+\w{3,9}\s+(\d{4}))",
            card_text,
        )
        if m:
            birth_year, death_year = int(m.group(2)), int(m.group(4))
        else:
            m = re.search(r"\b(1[6-9]\d\d|20\d\d)\s*[–-]\s*(1[6-9]\d\d|20\d\d)\b", card_text)
            if m:
                birth_year, death_year = int(m.group(1)), int(m.group(2))
        cemetery = None
        cem = card.find("a", href=re.compile(r"/cemetery/\d+"))
        if cem is not None:
            cemetery = _text(cem)
        img = card.find("img")
        candidates.append({
            "memorial_id": mid,
            "name": name,
            "birth_year": birth_year,
            "death_year": death_year,
            "cemetery": cemetery,
            "url": href if href.startswith("http") else BASE + href,
            "photo_url": (img.get("src") if img is not None else None),
            "card_text": card_text[:300],
        })
        if len(candidates) >= limit:
            break
    return candidates


def _parse_vital(soup: Any, label: str) -> tuple[Optional[str], Optional[str]]:
    """Extract (date_text, place) from a Birth/Death vital block."""
    for node in soup.find_all(string=re.compile(rf"^\s*{label}\s*$")):
        container = node.parent
        remembered: Tuple[Optional[str], Optional[str]] = (None, None)
        for _ in range(6):
            if container is None:
                break
            text = _text(container)
            if label.lower() in text.lower() and len(text) > len(label) + 5:
                label_pos = text.lower().find(label.lower())
                rest = text[label_pos + len(label):].strip() if label_pos >= 0 else text
                date_m = re.search(
                    r"(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
                    r"[a-z]*\s+\d{4}|\d{4})",
                    rest,
                )
                date_text = date_m.group(1) if date_m else None
                place = None
                if date_m:
                    after = rest[date_m.end():].strip(" |,")
                    after = re.sub(r"^\(aged \d+\)\s*,?\s*", "", after).strip()
                    # Cut at the next vital label / UI chrome.
                    after = re.split(
                        r"\b(?:Birth|Death|Cenotaph|Burial|Read More|Show Map)\b",
                        after,
                    )[0].strip(" |,")
                    if after:
                        place = after[:120]
                if place:
                    return date_text, place
                if date_text and remembered[0] is None:
                    remembered = (date_text, None)
            container = container.parent
        if remembered[0]:
            return remembered
    return None, None


def _year_of(date_text: Optional[str]) -> Optional[int]:
    """4-digit year from an ISO-ish date string, if present."""
    m = re.search(r"\b(1[6-9]\d\d|20\d\d)\b", date_text or "")
    return int(m.group(1)) if m else None


def _to_iso_date(date_text: Optional[str]) -> Optional[str]:
    """Convert "12 Feb 1809" / "1809" to ISO date or year string."""
    if not date_text:
        return None
    m = re.search(
        r"(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(\d{4})",
        date_text,
    )
    if m:
        months = {"Jan": "01", "Feb": "02", "Mar": "03", "Apr": "04",
                  "May": "05", "Jun": "06", "Jul": "07", "Aug": "08",
                  "Sep": "09", "Oct": "10", "Nov": "11", "Dec": "12"}
        return f"{m.group(3)}-{months[m.group(2)]}-{int(m.group(1)):02d}"
    m = re.search(r"\b(\d{4})\b", date_text)
    return m.group(1) if m else None


def parse_memorial(html: str, url: str = "") -> Dict[str, Any]:
    """Parse one memorial page into structured family data.

    Args:
        html: Memorial page HTML.
        url: The memorial URL (for id extraction).

    Returns:
        Dict: memorial_id, name, birth_date, birth_place, death_date,
        death_place, cemetery {name, cemetery_id, url}, bio_text,
        inscription, photos, family {parent/spouse/child/sibling:
        [{name, memorial_id, url, birth_year, death_year, photo_url}]},
        url.
    """
    soup = _soup(html)
    title = _text(soup.find("title"))
    name = None
    m = re.match(r"(.+?)\s*\((\d{4})-(\d{4})\)", title)
    if m:
        name = m.group(1).strip()
    if not name:
        name_node = soup.select_one("#bio-name")
        if name_node is not None and _text(name_node):
            name = re.sub(
                r"\s+(V\s+)?(Veteran|Famous memorial|Famous Memorial)\s*$",
                "", _text(name_node),
            ).strip()
    birth_text, birth_place = _parse_vital(soup, "Birth")
    death_text, death_place = _parse_vital(soup, "Death")

    cemetery: Dict[str, Any] = {"name": None, "cemetery_id": None, "url": None}
    cem_link = soup.find("a", href=re.compile(r"/cemetery/\d+"))
    if cem_link is not None:
        href = cem_link.get("href") or ""
        cemetery = {
            "name": _text(cem_link),
            "cemetery_id": (re.search(r"/cemetery/(\d+)", href) or [None, None])[1]
            if re.search(r"/cemetery/(\d+)", href) else None,
            "url": href if href.startswith("http") else BASE + href,
        }

    bio_node = soup.select_one("#fullBio") or soup.select_one("#partBio")
    bio_text = _text(bio_node)
    if not bio_text:
        meta = soup.find("meta", attrs={"name": "description"})
        bio_text = (meta.get("content") or "").strip() if meta else ""

    inscription = None
    for heading in soup.find_all(["h2", "h3", "h4"]):
        if _text(heading).lower() == "inscription":
            sibling = heading.find_next_sibling()
            if sibling is not None:
                inscription = _text(sibling)[:500]
            break

    photos: List[str] = []
    for img in soup.find_all("img"):
        src = img.get("src") or img.get("data-src") or ""
        if "images.findagrave.com/" in src and "/photos" in src:
            if "photoThumbnails" in src:
                continue
            clean = src.split("?")[0]
            # Sized variants (photos250/photos/..., photos100/...)
            # point at the same file as the full-size photos/ path.
            clean = re.sub(r"/photos\d+/photos/", "/photos/", clean)
            clean = re.sub(r"/photos\d+/", "/photos/", clean)
            if clean not in photos:
                photos.append(clean)
    photos = photos[:20]

    family: Dict[str, List[Dict[str, Any]]] = {
        "parent": [], "spouse": [], "child": [], "sibling": [],
    }
    for label_node in soup.select("b.label-relation"):
        group = FAMILY_GROUPS.get(_text(label_node).lower())
        if not group:
            continue
        ul = label_node.find_next_sibling("ul")
        if ul is None:
            ul = label_node.find_next("ul", class_="member-family")
        if ul is None:
            continue
        for item in ul.select("li"):
            link = item.find("a", href=re.compile(r"/memorial/\d+"))
            href = (link.get("href") if link is not None else "") or ""
            mid = _memorial_id_from_url(href)
            name_node = item.select_one("h3[itemprop='name']") or item.select_one("h3")
            member_name = re.sub(r"\s+", " ", _text(name_node)).strip()
            if not member_name:
                continue
            life = _text(item.select_one("p.life"))
            years = re.search(r"\b(1[6-9]\d\d|20\d\d)\s*[–-]\s*(1[6-9]\d\d|20\d\d)\b", life)
            img = item.find("img")
            photo = None
            if img is not None:
                photo = img.get("src") or img.get("data-src")
            family[group].append({
                "name": member_name,
                "memorial_id": mid,
                "url": href if href.startswith("http") else (BASE + href if href else None),
                "birth_year": int(years.group(1)) if years else None,
                "death_year": int(years.group(2)) if years else None,
                "photo_url": photo,
                "relationship": group,
                "basis": "stated",
            })

    return {
        "memorial_id": _memorial_id_from_url(url),
        "name": name,
        "birth_date": _to_iso_date(birth_text),
        "birth_place": birth_place,
        "death_date": _to_iso_date(death_text),
        "death_place": death_place,
        "cemetery": cemetery,
        "bio_text": bio_text,
        "inscription": inscription,
        "photos": photos,
        "family": family,
        "url": url,
    }


def score_candidate(
    candidate: Dict[str, Any],
    first: str,
    last: str,
    birth_year: Optional[int] = None,
    death_year: Optional[int] = None,
    location: Optional[str] = None,
    parts: Optional[Dict[str, Any]] = None,
) -> float:
    """Score a search candidate against the requested identity (0-1).

    Name agreement is token-based (surname + first + middle), so
    "James Arthur Labaume" matches subject "James A Labaume".
    A known birth-year conflict caps the score below the choice
    threshold: a memorial with different birth years is a
    different person, however good the name looks.
    """
    import person_verification as pv

    parts = parts or pv.normalize_name_parts(first, last)
    match = pv.name_match(candidate.get("name") or "", parts)
    score = match["score"]
    corroborated = bool(match["middle_match"])
    cand_birth = candidate.get("birth_year")
    if birth_year and cand_birth:
        if cand_birth == birth_year:
            score += 0.2
            corroborated = True
        else:
            return round(min(score, 0.4), 3)
    if death_year and candidate.get("death_year") == death_year:
        score += 0.1
        corroborated = True
    if location:
        hay = f"{candidate.get('cemetery') or ''} {candidate.get('card_text') or ''}".lower()
        tokens = [t for t in re.split(r"[^a-z]+", location.lower()) if len(t) > 2]
        if tokens and any(t in hay for t in tokens):
            score += 0.1
            corroborated = True
    candidate["name_agrees"] = match["agrees"]
    candidate["corroborated"] = corroborated
    return round(min(score, 1.0), 3)


class FindAGrave:
    """CDP-backed Find a Grave client (Mat's real Chrome)."""

    def _fetch(self, browser: Any, url: str) -> str:
        """Fetch one page in a new tab; close only that tab."""
        ctx = browser.contexts[0]
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                page.wait_for_timeout(3000)
            return page.content()
        finally:
            page.close()

    def search(
        self,
        first: str,
        last: str,
        birth_year: Optional[int] = None,
        death_year: Optional[int] = None,
        location: Optional[str] = None,
        limit: int = 10,
        full_name: Optional[str] = None,
        aliases: Optional[List[str]] = None,
        direct_url: Optional[str] = None,
        subject_facts: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Search memorials and return the best-scoring parsed memorial.

        Returns {candidates, chosen (parsed memorial or None),
        ambiguous, search_urls, searched_names, name_parts,
        error}. Only the best candidate is parsed in full
        (selected-only rule); the candidate list rides along for
        investigator review. A candidate is chosen only with
        token name agreement plus at least one corroborator
        (middle name, birth/death year, or location); two
        corroborated candidates within 0.1 score points are
        ambiguous and neither is chosen.

        The surname is normalized before searching: a stored
        surname carrying a middle initial ("A Labaume") searches
        as the real surname. Attempts run birth-year-filtered
        first, then unfiltered, until a choosable candidate
        appears.

        Surname variants (Track J): when ``subject_facts``
        carries alternate surnames (maiden/married/former
        names), every surname form is searched — a memorial is
        usually filed under the married name — candidates pool
        across forms (deduped by memorial ID, annotated with
        ``searched_surname`` / ``variant_source``), scoring
        agrees via any known surname, and the ambiguity rule
        judges the pooled set.
        """
        from chrome_cdp import ChromeSession
        import person_verification as pv

        parts = pv.normalize_name_parts(first, last, full_name, aliases)
        first_n, last_n = parts["first"], parts["last"]
        if not (first_n and last_n):
            return {
                "candidates": [], "chosen": None, "ambiguous": False,
                "search_urls": [], "searched_names": [],
                "name_parts": parts,
                "error": "findagrave: first and last name required",
            }
        forms = pv.search_name_forms(first_n, last_n, subject_facts)
        searched_names = [
            {
                "surname": form["surname"],
                "full_name": form["full_name"],
                "source": form["source"],
            }
            for form in forms
        ]
        # Scoring parts agree via any known surname, so a
        # candidate found under a variant surname is judged
        # against the subject's full name knowledge.
        score_parts = parts
        if subject_facts:
            facts = pv.SubjectFacts.from_dict(subject_facts)
            facts.first = facts.first or first_n
            facts.last = facts.last or last_n
            score_parts = pv.name_parts_of(facts)

        def _url(form: Dict[str, Any], with_birth: bool, with_death: bool) -> str:
            params = [
                f"firstname={quote_plus(form['first'] or first_n)}",
                f"lastname={quote_plus(form['surname'])}",
            ]
            if with_birth and birth_year:
                params.append(f"birthyear={birth_year}")
            if with_death and death_year:
                params.append(f"deathyear={death_year}")
            if location:
                params.append(f"location={quote_plus(location)}")
            return f"{BASE}/memorial/search?" + "&".join(params)

        search_urls: List[str] = []
        try:
            with ChromeSession() as browser:
                if direct_url:
                    return self._direct_fetch(
                        browser, direct_url, first_n, last_n,
                        birth_year, death_year, location, score_parts,
                        searched_names=searched_names,
                    )
                by_id: Dict[str, Dict[str, Any]] = {}
                for form in forms:
                    attempts = list(dict.fromkeys([
                        _url(form, True, True), _url(form, False, False),
                    ]))
                    form_cands: List[Dict[str, Any]] = []
                    for url in attempts:
                        search_urls.append(url)
                        html = self._fetch(browser, url)
                        for cand in parse_search_results(html, limit=limit):
                            form_cands.append(cand)
                            cand["searched_surname"] = form["surname"]
                            cand["variant_source"] = form["source"]
                            cand["score"] = score_candidate(
                                cand, first_n, last_n, birth_year,
                                death_year, location, parts=score_parts)
                            existing = by_id.get(cand["memorial_id"])
                            if existing is None:
                                by_id[cand["memorial_id"]] = cand
                            elif cand["score"] > existing["score"]:
                                also = list(existing.get("also_found_via") or [])
                                prev = existing.get("searched_surname")
                                if prev and prev != cand["searched_surname"]:
                                    also.append(prev)
                                cand["also_found_via"] = also
                                by_id[cand["memorial_id"]] = cand
                            elif cand["searched_surname"] != existing.get("searched_surname"):
                                also = existing.setdefault("also_found_via", [])
                                if cand["searched_surname"] not in also:
                                    also.append(cand["searched_surname"])
                        # Break this form's attempts once THIS form
                        # yields a choosable candidate; other forms
                        # still run so the pooled set (and its
                        # ambiguity check) sees every surname.
                        if any(
                            c["score"] >= 0.6 and c.get("name_agrees")
                            and c.get("corroborated")
                            for c in form_cands
                        ):
                            break
                candidates = sorted(
                    by_id.values(), key=lambda c: c["score"], reverse=True)
                chosen = None
                ambiguous = False
                if candidates:
                    top = candidates[0]
                    choosable = (
                        top["score"] >= 0.6
                        and top.get("name_agrees")
                        and top.get("corroborated")
                    )
                    if choosable and len(candidates) > 1:
                        second = candidates[1]
                        if (
                            second["score"] >= 0.6
                            and second.get("name_agrees")
                            and second.get("corroborated")
                            and top["score"] - second["score"] < 0.1
                        ):
                            ambiguous = True
                            choosable = False
                    if choosable:
                        mhtml = self._fetch(browser, top["url"])
                        chosen = parse_memorial(mhtml, top["url"])
                        chosen["score"] = top["score"]
                        chosen["searched_surname"] = top.get("searched_surname", "")
                        chosen["variant_source"] = top.get("variant_source", "")
                        if top.get("also_found_via"):
                            chosen["also_found_via"] = list(top["also_found_via"])
                return {
                    "candidates": candidates, "chosen": chosen,
                    "ambiguous": ambiguous, "search_urls": search_urls,
                    "searched_names": searched_names,
                    "name_parts": parts, "error": None,
                    "record_url": (chosen or {}).get("url"),
                    "direct_fetch": False, "direct_url": None,
                }
        except Exception as exc:  # noqa: BLE001 - surface as structured error
            return {
                "candidates": [], "chosen": None, "ambiguous": False,
                "search_urls": search_urls,
                "searched_names": searched_names, "name_parts": parts,
                "error": f"findagrave: {exc}",
                "record_url": None,
                "direct_fetch": bool(direct_url),
                "direct_url": direct_url,
            }

    def _direct_fetch(
        self,
        browser: Any,
        direct_url: str,
        first: str,
        last: str,
        birth_year: Optional[int],
        death_year: Optional[int],
        location: Optional[str],
        parts: Dict[str, Any],
        searched_names: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Fetch a stored memorial URL directly; score, never search.

        The memorial faces the same choosability rule as a
        searched candidate (token name agreement + a
        corroborator, birth-year conflict caps the score). A
        memorial that no longer clears it returns unchosen so
        the caller flags the URL suspect.
        """
        html = self._fetch(browser, direct_url)
        memorial = parse_memorial(html, direct_url)
        candidate = {
            "name": memorial.get("name") or "",
            "memorial_id": memorial.get("memorial_id"),
            "url": direct_url,
            "birth_year": _year_of(memorial.get("birth_date")),
            "death_year": _year_of(memorial.get("death_date")),
            "cemetery": (memorial.get("cemetery") or {}).get("name")
            if isinstance(memorial.get("cemetery"), dict)
            else memorial.get("cemetery"),
            "card_text": memorial.get("bio_text") or "",
        }
        candidate["searched_surname"] = last
        candidate["variant_source"] = "primary"
        candidate["score"] = score_candidate(
            candidate, first, last, birth_year, death_year,
            location, parts=parts,
        )
        choosable = (
            candidate["score"] >= 0.6
            and candidate.get("name_agrees")
            and candidate.get("corroborated")
        )
        chosen = None
        if choosable:
            chosen = memorial
            chosen["score"] = candidate["score"]
            chosen["searched_surname"] = last
            chosen["variant_source"] = "primary"
        return {
            "candidates": [candidate],
            "chosen": chosen,
            "ambiguous": False,
            "search_urls": [direct_url],
            "searched_names": searched_names or [],
            "name_parts": parts,
            "error": None,
            "record_url": direct_url if chosen else None,
            "direct_fetch": True,
            "direct_url": direct_url,
            "direct_verdict": {
                "verified": bool(choosable),
                "score": candidate["score"],
                "name_agrees": bool(candidate.get("name_agrees")),
                "corroborated": bool(candidate.get("corroborated")),
                "reasons": (
                    ["memorial name agrees and corroborates"]
                    if choosable
                    else [
                        "direct-fetched memorial does not clear "
                        "name agreement + corroboration"
                    ]
                ),
            },
        }
