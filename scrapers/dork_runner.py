"""Search-engine dork runner (T30).

Runs templated search queries ("dorks") for a target — name,
email, phone, username, address, or domain — across DuckDuckGo,
Bing, Google, and Yandex from Mat's real Chrome via CDP, and
returns result pages (URL, title, snippet) as evidence. Each
engine is isolated: a captcha, consent wall, or parse failure on
one engine is logged in ``errors`` and never fails the run.
Results are evidence leads, not verified facts.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote, unquote

logger = logging.getLogger(__name__)

_ENGINES = ("duckduckgo", "bing", "google", "yandex")


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def build_dorks(kind: str, target: str) -> List[str]:
    """Build templated dork queries for one target.

    Args:
        kind: One of name, email, phone, username, address, domain.
        target: The target value (name, address string, etc.).

    Returns:
        Query strings, most-specific first.
    """
    target = (target or "").strip()
    if not target:
        return []
    quoted = f'"{target}"'
    if kind == "name":
        return [
            quoted,
            f"{quoted} obituary",
            f"{quoted} arrest OR charged OR court",
            f"{quoted} site:facebook.com OR site:instagram.com OR site:linkedin.com",
            f"{quoted} \"Terre Haute\" OR Indiana",
        ]
    if kind == "email":
        return [
            quoted,
            f"{quoted} -site:haveibeenpwned.com",
            f"intext:{quoted}",
        ]
    if kind == "phone":
        digits = re.sub(r"\D", "", target)
        variants = [quoted]
        if len(digits) == 10:
            variants.append(f'"{digits[:3]}-{digits[3:6]}-{digits[6:]}"')
            variants.append(f'"({digits[:3]}) {digits[3:6]}-{digits[6:]}"')
        return variants
    if kind == "username":
        return [
            quoted,
            f"{quoted} profile",
            f"inurl:{target}",
        ]
    if kind == "address":
        return [
            quoted,
            f"{quoted} property OR parcel OR owner",
        ]
    if kind == "domain":
        return [
            f"site:{target}",
            f"site:{target} inurl:login OR inurl:admin",
            f'"{target}" contact OR email',
        ]
    return [quoted]


def parse_bing_results(html: str, limit: int = 10) -> List[Dict[str, Any]]:
    """Parse Bing SERP HTML (li.b_algo cards)."""
    soup = _soup(html)
    out: List[Dict[str, Any]] = []
    for item in soup.select("li.b_algo"):
        link = item.find("a", href=True)
        if link is None:
            continue
        title = link.get_text(" ", strip=True)
        url = link.get("href") or ""
        snippet_el = item.find("p")
        snippet = snippet_el.get_text(" ", strip=True) if snippet_el else ""
        if url.startswith("http"):
            out.append({"url": url, "title": title, "snippet": snippet[:300]})
        if len(out) >= limit:
            break
    return out


def parse_google_results(html: str, limit: int = 10) -> List[Dict[str, Any]]:
    """Parse Google SERP HTML (h3-titled result anchors)."""
    soup = _soup(html)
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for h3 in soup.find_all("h3"):
        link = h3.find_parent("a", href=True)
        if link is None:
            continue
        url = link.get("href") or ""
        if not url.startswith("http") or "google." in url or url in seen:
            continue
        seen.add(url)
        card = link
        for _ in range(4):
            if card.parent is None:
                break
            card = card.parent
            if len(card.get_text(" ", strip=True)) > 120:
                break
        snippet = card.get_text(" ", strip=True)
        title = h3.get_text(" ", strip=True)
        snippet = snippet.replace(title, "", 1).strip()[:300]
        out.append({"url": url, "title": title, "snippet": snippet})
        if len(out) >= limit:
            break
    return out


def parse_yandex_results(html: str, limit: int = 10) -> List[Dict[str, Any]]:
    """Parse Yandex SERP HTML (serp-item cards)."""
    soup = _soup(html)
    out: List[Dict[str, Any]] = []
    for item in soup.select("li.serp-item, div.serp-item"):
        link = item.find("a", href=True)
        if link is None:
            continue
        url = link.get("href") or ""
        if "yandex." in url:
            # Yandex wraps targets in /clck/ redirects with a url param.
            m = re.search(r"[?&]url=([^&]+)", url)
            url = unquote(m.group(1)) if m else url
        if not url.startswith("http"):
            continue
        title = link.get_text(" ", strip=True)
        text = item.get_text(" ", strip=True)
        snippet = text.replace(title, "", 1).strip()[:300]
        out.append({"url": url, "title": title, "snippet": snippet})
        if len(out) >= limit:
            break
    return out


def _engine_url(engine: str, query: str) -> str:
    """Search URL for one engine + query."""
    q = quote(query)
    return {
        "duckduckgo": f"https://html.duckduckgo.com/html/?q={q}",
        "bing": f"https://www.bing.com/search?q={q}",
        "google": f"https://www.google.com/search?q={q}&num=10",
        "yandex": f"https://yandex.com/search/?text={q}",
    }[engine]


def _blocked(html: str, engine: str) -> Optional[str]:
    """Return a block reason when the SERP is a challenge/consent page."""
    text = (html or "").lower()
    if "unusual traffic" in text or "are you a robot" in text:
        return f"{engine} captcha/unusual-traffic wall"
    if "before you continue to google" in text:
        return "google consent wall"
    if "showcaptcha" in text or "confirm that you are not a robot" in text:
        return f"{engine} captcha wall"
    return None


def _fetch_cdp(url: str, wait_ms: int = 5000) -> Optional[str]:
    """Fetch a SERP via Mat's real Chrome; tab closed after."""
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


def _run_engine(engine: str, query: str, limit: int) -> List[Dict[str, Any]]:
    """Run one query on one engine; raises on block/parse failure."""
    url = _engine_url(engine, query)
    if engine == "duckduckgo":
        try:
            from phone_tools import fetch_stealth, parse_ddg_results

            html = fetch_stealth(url, "https://html.duckduckgo.com")
            if html:
                return parse_ddg_results(html, limit=limit)
        except ImportError:
            pass
    html = _fetch_cdp(url)
    if not html:
        raise RuntimeError(f"{engine} fetch failed")
    reason = _blocked(html, engine)
    if reason:
        raise RuntimeError(reason)
    parser = {
        "bing": parse_bing_results,
        "google": parse_google_results,
        "yandex": parse_yandex_results,
    }.get(engine)
    if parser is None:
        from phone_tools import parse_ddg_results

        return parse_ddg_results(html, limit=limit)
    return parser(html, limit=limit)


def run_dorks(
    targets: List[Dict[str, str]],
    engines: Optional[List[str]] = None,
    max_dorks_per_target: int = 3,
    results_per_query: int = 8,
) -> Dict[str, Any]:
    """Run dorks for each target across the requested engines.

    Args:
        targets: Dicts with ``kind`` and ``target``.
        engines: Engine names (default: all four).
        max_dorks_per_target: Cap on templated queries per target.
        results_per_query: Cap on results kept per query/engine.

    Returns:
        Dict with results (each tagged engine/query/target) and
        per-engine errors. Never raises.
    """
    engines = [e for e in (engines or _ENGINES) if e in _ENGINES]
    result: Dict[str, Any] = {"results": [], "errors": {}, "queries_run": 0}
    for entry in targets or []:
        kind = str(entry.get("kind") or "name")
        target = str(entry.get("target") or "").strip()
        if not target:
            continue
        for query in build_dorks(kind, target)[:max_dorks_per_target]:
            for engine in engines:
                result["queries_run"] += 1
                try:
                    hits = _run_engine(engine, query, results_per_query)
                except Exception as exc:  # noqa: BLE001 - per-engine isolation
                    logger.warning("dork %s/%s failed: %s", engine, query, exc)
                    result["errors"].setdefault(engine, str(exc))
                    continue
                for hit in hits:
                    hit = dict(hit)
                    hit.update({
                        "engine": engine, "query": query,
                        "target_kind": kind, "target": target,
                    })
                    result["results"].append(hit)
    return result
