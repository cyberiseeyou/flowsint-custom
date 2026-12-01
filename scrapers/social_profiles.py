"""Public social profile enrichers (T96 TikTok, T97 Instagram,
T98 X, T102 Bluesky).

TikTok/Instagram/X profiles are read from Mat's real Chrome via
CDP (public pages, his browser session — the shared stealth
pattern; no anonymous-viewer services). Bluesky uses the ATProto
public API (no auth). Every parser returns actual profile data
(name, bio, counts, posts) or an explicit not-found/blocked
error — never fabricated fields.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}


def _soup(html: str):
    """Parse HTML with BeautifulSoup (html.parser)."""
    from bs4 import BeautifulSoup

    return BeautifulSoup(html or "", "html.parser")


def parse_count(value: Any) -> Optional[int]:
    """Parse '2.3M' / '107.8K' / '5,034' style counts to ints."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().replace(",", "")
    m = re.match(r"^([\d.]+)\s*([KMB])?$", text, re.IGNORECASE)
    if not m:
        return None
    num = float(m.group(1))
    mult = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(
        (m.group(2) or "").upper(), 1
    )
    return int(num * mult)


def _fetch_cdp(url: str, wait_ms: int = 6000) -> Optional[str]:
    """Fetch a page via Mat's real Chrome; tab closed after."""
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


# ---------------------------------------------------------------- TikTok

def parse_tiktok_html(html: str) -> Dict[str, Any]:
    """Parse a TikTok profile page's embedded rehydration JSON."""
    out: Dict[str, Any] = {"found": False, "error": None}
    m = re.search(
        r'id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',
        html or "", re.S,
    )
    if not m:
        out["error"] = "profile data not present (blocked or not found)"
        return out
    try:
        data = json.loads(m.group(1))
    except ValueError:
        out["error"] = "profile JSON unparseable"
        return out
    detail = (data.get("__DEFAULT_SCOPE__") or {}).get("webapp.user-detail") or {}
    user_info = detail.get("userInfo") or {}
    user = user_info.get("user") or {}
    if not user.get("uniqueId"):
        out["error"] = "account not found"
        return out
    stats = user_info.get("stats") or {}
    out.update({
        "found": True,
        "platform": "TikTok",
        "handle": user.get("uniqueId"),
        "display_name": user.get("nickname"),
        "bio": user.get("signature"),
        "bio_link": (user.get("bioLink") or {}).get("link"),
        "verified": user.get("verified"),
        "avatar_url": user.get("avatarLarger") or user.get("avatarMedium"),
        "followers": stats.get("followerCount"),
        "following": stats.get("followingCount"),
        "likes": stats.get("heartCount") or stats.get("heart"),
        "video_count": stats.get("videoCount"),
        "url": f"https://www.tiktok.com/@{user.get('uniqueId')}",
    })
    # Video links from the rendered grid.
    soup = _soup(html)
    videos: List[Dict[str, Any]] = []
    seen = set()
    for a in soup.find_all("a", href=re.compile(r"/video/\d+")):
        href = a.get("href") or ""
        if href in seen:
            continue
        seen.add(href)
        img = a.find("img")
        videos.append({
            "url": href,
            "thumbnail": (img.get("src") if img else None),
            "alt": (img.get("alt") if img else None),
        })
    out["videos"] = videos[:20]
    return out


def tiktok_profile(handle: str) -> Dict[str, Any]:
    """Fetch a TikTok public profile by handle."""
    handle = (handle or "").strip().lstrip("@")
    if not handle:
        return {"found": False, "error": "handle required"}
    try:
        html = _fetch_cdp(f"https://www.tiktok.com/@{handle}")
    except Exception as exc:  # noqa: BLE001
        return {"found": False, "error": str(exc)}
    if not html:
        return {"found": False, "error": "page fetch failed"}
    return parse_tiktok_html(html)


# -------------------------------------------------------------- Instagram

def parse_instagram_html(html: str) -> Dict[str, Any]:
    """Parse an Instagram profile page (meta + header DOM)."""
    soup = _soup(html)
    out: Dict[str, Any] = {"found": False, "error": None}
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    if "Profile isn't available" in text or "Page Not Found" in text:
        out["error"] = "account not found"
        return out

    def meta(prop: str) -> str:
        tag = soup.find("meta", attrs={"property": prop})
        return (tag.get("content") or "") if tag else ""

    title = meta("og:title")
    description = meta("og:description")
    tm = re.match(r"^(.+?)\s+\(@([\w.]+)\)", title)
    if not tm:
        out["error"] = "profile header not present (login wall?)"
        return out
    out["found"] = True
    out["platform"] = "Instagram"
    out["display_name"] = tm.group(1).strip()
    out["handle"] = tm.group(2)
    out["url"] = meta("og:url") or f"https://www.instagram.com/{out['handle']}/"
    out["avatar_url"] = meta("og:image") or None
    cm = re.search(
        r"([\d.,]+[KMB]?)\s+Followers,\s*([\d.,]+[KMB]?)\s+Following,\s*([\d,]+)\s+Posts",
        description,
    )
    if cm:
        out["followers"] = parse_count(cm.group(1))
        out["following"] = parse_count(cm.group(2))
        out["post_count"] = parse_count(cm.group(3))
    # Bio: header text between handle and "Show more posts"/footer.
    header = soup.find("header")
    if header is not None:
        segments = [s.strip() for s in header.get_text("|", strip=True).split("|") if s.strip()]
        bio_bits = []
        for seg in segments:
            if seg in (out["handle"], "Log In", "Sign Up"):
                continue
            if re.match(r"^[\d.,]+[KMB]?\s+(followers|following|posts)$", seg, re.IGNORECASE):
                continue
            bio_bits.append(seg)
        out["bio"] = " ".join(bio_bits)[:500]
    # Post links visible in the grid (logged-in or partial logged-out).
    posts: List[Dict[str, Any]] = []
    seen = set()
    for a in soup.find_all("a", href=re.compile(r"/(p|reel)/[\w-]+")):
        href = a.get("href") or ""
        if href in seen:
            continue
        seen.add(href)
        img = a.find("img")
        posts.append({
            "url": f"https://www.instagram.com{href}" if href.startswith("/") else href,
            "thumbnail": (img.get("src") if img else None),
            "alt": (img.get("alt") if img else None),
        })
    out["posts"] = posts[:20]
    return out


def instagram_profile(handle: str) -> Dict[str, Any]:
    """Fetch an Instagram public profile by handle."""
    handle = (handle or "").strip().lstrip("@")
    if not handle:
        return {"found": False, "error": "handle required"}
    try:
        html = _fetch_cdp(f"https://www.instagram.com/{handle}/")
    except Exception as exc:  # noqa: BLE001
        return {"found": False, "error": str(exc)}
    if not html:
        return {"found": False, "error": "page fetch failed"}
    return parse_instagram_html(html)


# --------------------------------------------------------------------- X

def parse_x_html(html: str) -> Dict[str, Any]:
    """Parse an X profile page (header stats + article posts)."""
    soup = _soup(html)
    out: Dict[str, Any] = {"found": False, "error": None}
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    if "This account doesn't exist" in text:
        out["error"] = "account not found"
        return out
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    tm = re.match(r"^(.+?)\s+\(@(\w+)\)", title)
    if not tm:
        out["error"] = "profile header not present"
        return out
    out["found"] = True
    out["platform"] = "X (Twitter)"
    out["display_name"] = tm.group(1).strip()
    out["handle"] = tm.group(2)
    out["url"] = f"https://x.com/{out['handle']}"

    fm = re.search(r"([\d.,]+[KMB]?)\s+Following", text)
    if fm:
        out["following"] = parse_count(fm.group(1))
    fm = re.search(r"([\d.,]+[KMB]?)\s+Followers", text)
    if fm:
        out["followers"] = parse_count(fm.group(1))
    jm = re.search(r"Joined\s+([A-Z][a-z]+ \d{4})", text)
    if jm:
        out["joined"] = jm.group(1)
    bm = re.search(r"Born\s+([A-Z][a-z]+ \d{1,2}, \d{4})", text)
    if bm:
        out["born"] = bm.group(1)
    # Bio: text between handle mention and Born/Joined/Following.
    bio_m = re.search(
        rf"@{re.escape(out['handle'])}\s+(.+?)\s+(?:Born|Joined|[\d.,]+[KMB]?\s+Following)",
        text,
    )
    if bio_m:
        out["bio"] = bio_m.group(1).strip()[:500]

    posts: List[Dict[str, Any]] = []
    for article in soup.find_all("article"):
        segments = [s.strip() for s in article.get_text("|", strip=True).split("|") if s.strip()]
        link = article.find("a", href=re.compile(r"/status/\d+"))
        time_el = article.find("time")
        # Post text: segments after the timestamp segment, before metrics.
        body_bits: List[str] = []
        started = False
        for seg in segments:
            if re.match(r"^\d+[smhd]$|^[A-Z][a-z]{2} \d{1,2}$", seg):
                started = True
                continue
            if started:
                if re.match(r"^[\d.,]+[KMB]?$", seg) or seg in ("views", "·"):
                    continue
                body_bits.append(seg)
        post_text = " ".join(body_bits).strip()
        if not post_text and not link:
            continue
        posts.append({
            "text": post_text[:600],
            "url": (f"https://x.com{link.get('href')}" if link and link.get("href", "").startswith("/") else (link.get("href") if link else None)),
            "datetime": (time_el.get("datetime") if time_el else None),
        })
    out["posts"] = posts[:15]
    return out


def x_profile(handle: str) -> Dict[str, Any]:
    """Fetch an X public profile by handle."""
    handle = (handle or "").strip().lstrip("@")
    if not handle:
        return {"found": False, "error": "handle required"}
    try:
        html = _fetch_cdp(f"https://x.com/{handle}", wait_ms=7000)
    except Exception as exc:  # noqa: BLE001
        return {"found": False, "error": str(exc)}
    if not html:
        return {"found": False, "error": "page fetch failed"}
    return parse_x_html(html)


# ---------------------------------------------------------------- Bluesky

_BSKY = "https://public.api.bsky.app/xrpc"


def _bsky_get(path: str) -> Optional[Dict[str, Any]]:
    """GET an ATProto public API endpoint; None on failure."""
    import requests

    try:
        resp = requests.get(f"{_BSKY}/{path}", headers=_HEADERS, timeout=25)
    except Exception as exc:  # noqa: BLE001
        logger.warning("bluesky fetch failed %s: %s", path, exc)
        return None
    if resp.status_code != 200:
        logger.warning("bluesky %s -> HTTP %s", path, resp.status_code)
        return None
    try:
        return resp.json()
    except ValueError:
        return None


def bluesky_profile(handle: str) -> Dict[str, Any]:
    """Fetch a Bluesky profile + recent posts via the public API."""
    handle = (handle or "").strip().lstrip("@")
    out: Dict[str, Any] = {"found": False, "error": None}
    if not handle:
        out["error"] = "handle required"
        return out
    profile = _bsky_get(f"app.bsky.actor.getProfile?actor={handle}")
    if not profile:
        out["error"] = "profile not found"
        return out
    out.update({
        "found": True,
        "platform": "Bluesky",
        "handle": profile.get("handle"),
        "did": profile.get("did"),
        "display_name": profile.get("displayName"),
        "bio": profile.get("description"),
        "avatar_url": profile.get("avatar"),
        "banner_url": profile.get("banner"),
        "followers": profile.get("followersCount"),
        "following": profile.get("followsCount"),
        "post_count": profile.get("postsCount"),
        "created_at": profile.get("createdAt"),
        "url": f"https://bsky.app/profile/{profile.get('handle')}",
    })
    feed = _bsky_get(
        f"app.bsky.feed.getAuthorFeed?actor={handle}&limit=10"
    )
    posts: List[Dict[str, Any]] = []
    for item in (feed or {}).get("feed") or []:
        post = item.get("post") or {}
        record = post.get("record") or {}
        uri = post.get("uri") or ""
        rkey = uri.rsplit("/", 1)[-1] if uri else ""
        posts.append({
            "text": (record.get("text") or "")[:600],
            "created_at": record.get("createdAt"),
            "url": f"https://bsky.app/profile/{profile.get('handle')}/post/{rkey}" if rkey else None,
            "likes": post.get("likeCount"),
            "reposts": post.get("repostCount"),
            "replies": post.get("replyCount"),
        })
    out["posts"] = posts
    return out


def bluesky_search(query: str, limit: int = 10) -> Dict[str, Any]:
    """Search Bluesky actors by name/handle fragment."""
    query = (query or "").strip()
    if not query:
        return {"actors": [], "error": "query required"}
    data = _bsky_get(f"app.bsky.actor.searchActors?q={query}&limit={limit}")
    if not data:
        return {"actors": [], "error": "search failed"}
    return {
        "actors": [
            {
                "handle": a.get("handle"),
                "did": a.get("did"),
                "display_name": a.get("displayName"),
                "bio": (a.get("description") or "")[:300],
                "avatar_url": a.get("avatar"),
                "url": f"https://bsky.app/profile/{a.get('handle')}",
            }
            for a in data.get("actors") or []
        ],
        "error": None,
    }
