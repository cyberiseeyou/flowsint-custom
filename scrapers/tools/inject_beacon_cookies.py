"""Inject anti-bot cookies into the Beacon Chrome profile.

Reads cookies from a JSON file (path in argv[1]), launches a headful
persistent Playwright Chromium context on the Beacon profile, adds the
cookies, navigates to the Beacon homepage, and reports whether it loads
(real content) or is still challenged. Cookies persist into the profile's
cookie store, so later StealthyFetcher lookups (host API / enrichers)
send them — the same flow as inject_tps_cookies.py.

The cookies JSON may be either:
  * a Playwright cookie array: [{"name": ..., "value": ..., "domain": ..., "path": ...}]
  * a simple name->value dict: {"cf_clearance": "...", "ASP.NET_SessionId": "..."}
    (the format refresh_beacon_cookies_from_har.py writes)

Usage (under xvfb-run, with the Maltego venv Python):
    xvfb-run -a .venv-sdk/bin/python inject_beacon_cookies.py /path/to/cookies.json

Delete the file after use; the cookies live in the profile from then on.

Prints LOADED (homepage is real) or BLOCKED and exits 0/1.
"""

import json
import os
import sys
from pathlib import Path

PROFILE_DIR = Path(
    os.environ.get(
        "BEACON_PROFILE_DIR",
        str(Path.home() / ".maltego" / "beacon" / "_beacon_profile"),
    )
)
HOMEPAGE = "https://beacon.schneidercorp.com/"
DOMAIN = "beacon.schneidercorp.com"


def _normalize(raw) -> list:
    """Accept a Playwright cookie array or a name->cookie-dict map.

    The expires field is preserved: without it Playwright treats the
    cookie as a session cookie and Chrome never writes it to the
    profile's SQLite store, so later browser launches lose it.
    """
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        cookies = []
        for name, c in raw.items():
            if isinstance(c, str):
                # Plain name->value map (no expiry info).
                if not c:
                    continue
                cookies.append({
                    "name": name,
                    "value": c,
                    "domain": DOMAIN,
                    "path": "/",
                })
            elif isinstance(c, dict) and c.get("value"):
                cookie = {
                    "name": c.get("name", name),
                    "value": str(c["value"]),
                    "domain": c.get("domain") or DOMAIN,
                    "path": c.get("path") or "/",
                }
                if c.get("expires"):
                    cookie["expires"] = float(c["expires"])
                if c.get("httpOnly") is not None:
                    cookie["httpOnly"] = bool(c["httpOnly"])
                if c.get("secure") is not None:
                    cookie["secure"] = bool(c["secure"])
                cookies.append(cookie)
        return cookies
    return []


def main() -> int:
    """Inject cookies and test whether the Beacon homepage loads."""
    if len(sys.argv) < 2:
        print("usage: inject_beacon_cookies.py <cookies.json>", file=sys.stderr)
        return 2
    raw = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    cookies = _normalize(raw)
    if not cookies:
        print("[!] No usable cookies in the file.", file=sys.stderr)
        return 2
    print(f"[*] injecting {len(cookies)} cookies into {PROFILE_DIR}")

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=False,
            executable_path="/usr/bin/google-chrome",
            args=["--no-sandbox", "--start-maximized"],
        )
        ctx.add_cookies(cookies)
        page = ctx.new_page()
        try:
            page.goto(HOMEPAGE, timeout=60000, wait_until="domcontentloaded")
            page.wait_for_timeout(10000)
            html = page.content()
            title = page.title()
        finally:
            ctx.close()

    print(f"[*] title: {title!r} | HTML bytes: {len(html)}")
    # The challenge page has title "Just a moment..." and is ~6KB.
    # The real page has title "Beacon", is 100KB+, and mentions Vigo County.
    # Note: "challenges.cloudflare.com" appears as a script URL on the REAL
    # page too, so it must NOT be used as a block signal.
    if title == "Just a moment..." or len(html) < 20000:
        print("[X] BLOCKED - Beacon still serving the Cloudflare challenge page")
        return 1
    if "Vigo County" in html or title == "Beacon":
        print("[OK] LOADED - homepage is real, cookies accepted")
        return 0
    print("[X] BLOCKED - homepage did not load as real content")
    return 1


if __name__ == "__main__":
    sys.exit(main())
