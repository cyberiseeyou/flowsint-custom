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
from typing import Any, Dict, List, Optional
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
        for _ in range(4):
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
                    after = rest[date_m.end():].strip(" |")
                    after = re.sub(r"^\(aged \d+\)\s*", "", after).strip()
                    # Cut at the next vital label / UI chrome.
                    after = re.split(
                        r"\b(?:Birth|Death|Cenotaph|Burial|Read More|Show Map)\b",
                        after,
                    )[0].strip(" |")
                    if after:
                        place = after[:120]
                return date_text, place
            container = container.parent
    return None, None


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
        src = img.get("src") or ""
        if "images.findagrave.com/photos/" in src and "photoThumbnails" not in src:
            clean = src.split("?")[0]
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
) -> float:
    """Score a search candidate against the requested identity (0-1)."""
    score = 0.0
    cand_name = (candidate.get("name") or "").lower()
    if last and last.lower() in cand_name:
        score += 0.35
    if first and first.lower() in cand_name:
        score += 0.25
    if birth_year and candidate.get("birth_year") == birth_year:
        score += 0.2
    if death_year and candidate.get("death_year") == death_year:
        score += 0.1
    if location:
        hay = f"{candidate.get('cemetery') or ''} {candidate.get('card_text') or ''}".lower()
        tokens = [t for t in re.split(r"[^a-z]+", location.lower()) if len(t) > 2]
        if tokens and any(t in hay for t in tokens):
            score += 0.1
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
    ) -> Dict[str, Any]:
        """Search memorials and return the best-scoring parsed memorial.

        Returns {candidates, chosen (parsed memorial or None), error}.
        Only the best candidate is parsed in full (selected-only rule);
        the candidate list rides along for investigator review.
        """
        from chrome_cdp import ChromeSession

        params = [
            f"firstname={quote_plus(first or '')}",
            f"lastname={quote_plus(last or '')}",
        ]
        if birth_year:
            params.append(f"birthyear={birth_year}")
        if death_year:
            params.append(f"deathyear={death_year}")
        if location:
            params.append(f"location={quote_plus(location)}")
        search_url = f"{BASE}/memorial/search?" + "&".join(params)
        try:
            with ChromeSession() as browser:
                html = self._fetch(browser, search_url)
                candidates = parse_search_results(html, limit=limit)
                for cand in candidates:
                    cand["score"] = score_candidate(
                        cand, first, last, birth_year, death_year, location)
                candidates.sort(key=lambda c: c["score"], reverse=True)
                chosen = None
                if candidates and candidates[0]["score"] >= 0.5:
                    mhtml = self._fetch(browser, candidates[0]["url"])
                    chosen = parse_memorial(mhtml, candidates[0]["url"])
                    chosen["score"] = candidates[0]["score"]
                return {"candidates": candidates, "chosen": chosen, "error": None}
        except Exception as exc:  # noqa: BLE001 - surface as structured error
            return {"candidates": [], "chosen": None, "error": f"findagrave: {exc}"}
