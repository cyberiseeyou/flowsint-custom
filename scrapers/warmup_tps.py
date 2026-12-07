"""Warm up the TruePeopleSearch Chrome profile before a lookup.

Launches headful Chrome (under Xvfb) with the warmed profile at
``~/.maltego/tps/_tps_profile`` and loads the TruePeopleSearch homepage,
letting the browser establish a fresh session/cookies. A lookup that runs
right after this reuses the warm session and is far less likely to hit
DataDome's challenge page than a cold start.

Run under xvfb-run with the Maltego venv Python:
    xvfb-run -a .venv-sdk/bin/python warmup_tps.py

Prints WARM (homepage loaded cleanly) or CHALLENGED and exits 0/1.
"""

import os
import sys
from pathlib import Path

from tps import BASE_URL, TruePeopleSearch


def main() -> int:
    """Load the TPS homepage headfully and report whether it is clean."""
    capture_dir = Path(
        os.environ.get("TPS_CAPTURE_DIR", "~/.maltego/tps")
    ).expanduser()
    client = TruePeopleSearch(
        capture_dir=capture_dir,
        headless=False,
        real_chrome=True,
        timeout_ms=60000,
        manual_wait_seconds=60,
        save_html=False,
    )
    client._ensure_display()

    from scrapling.fetchers import StealthyFetcher

    print(f"[*] warming up TPS profile at {client.profile_dir}")
    print(f"[*] loading {BASE_URL} ...")
    try:
        results = StealthyFetcher.fetch(
            BASE_URL,
            page_action=client._page_action("warmup"),
            **client._browser_kwargs(),
        )
    except Exception as exc:  # noqa: BLE001 - report any fetch failure
        print(f"[X] warm-up fetch failed: {exc}")
        return 1

    status = TruePeopleSearch._status(results)
    html = TruePeopleSearch._raw_html(results)
    challenged = TruePeopleSearch._is_final_dom_challenge(results)
    looks_real = (
        "truepeoplesearch" in html.lower() or "find people" in html.lower()
    )
    print(f"[*] HTTP status: {status}")
    print(f"[*] HTML bytes: {len(html)}")
    print(f"[*] challenge detected: {challenged}")
    print(f"[*] looks like the real homepage: {looks_real}")

    if challenged or not looks_real:
        print("[X] CHALLENGED - profile is not warm; do not run a lookup yet")
        return 1

    print("[OK] WARM - profile session established, safe to run a lookup")
    return 0


if __name__ == "__main__":
    sys.exit(main())
