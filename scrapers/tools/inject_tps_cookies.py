"""Inject anti-bot cookies into the TPS Chrome profile.

Reads cookies from a JSON file (path in argv[1]), launches a headful
persistent Playwright Chromium context on the warmed profile, adds the
cookies, navigates to the TPS homepage, and reports whether it loads
(real content) or is still blocked. Cookies persist into the profile's
cookie store, so later StealthyFetcher lookups (host API / Maltego)
send them.

Usage (under xvfb-run, with the Maltego venv Python):
    xvfb-run -a .venv-sdk/bin/python inject_tps_cookies.py /path/to/cookies.json

The cookies JSON is an array of Playwright cookie dicts. Delete the file
after use; the cookies live in the profile from then on.

Prints LOADED (homepage is real) or BLOCKED and exits 0/1.
"""

import json
import os
import sys
from pathlib import Path

PROFILE_DIR = Path(
    os.environ.get(
        "TPS_PROFILE_DIR",
        str(Path.home() / ".maltego" / "tps" / "_tps_profile"),
    )
)
HOMEPAGE = "https://www.truepeoplesearch.com/"
BLOCK_TEXT = "Request failed, please go back and try again."


def main() -> int:
    """Inject cookies and test whether the TPS homepage loads."""
    if len(sys.argv) < 2:
        print("usage: inject_tps_cookies.py <cookies.json>", file=sys.stderr)
        return 2
    cookies = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    print(f"[*] injecting {len(cookies)} cookies into {PROFILE_DIR}")

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=False,
            channel="chrome",
            args=["--no-sandbox", "--start-maximized"],
        )
        ctx.add_cookies(cookies)
        page = ctx.new_page()
        try:
            page.goto(HOMEPAGE, timeout=60000, wait_until="domcontentloaded")
            page.wait_for_timeout(8000)
            html = page.content()
        finally:
            ctx.close()

    print(f"[*] HTML bytes: {len(html)}")
    if BLOCK_TEXT in html:
        print("[X] BLOCKED - TPS still serving the block page")
        return 1
    if "truepeoplesearch" in html.lower() or "find people" in html.lower():
        print("[OK] LOADED - homepage is real, cookies accepted")
        return 0
    print("[X] BLOCKED - homepage did not load as real content")
    return 1


if __name__ == "__main__":
    sys.exit(main())
