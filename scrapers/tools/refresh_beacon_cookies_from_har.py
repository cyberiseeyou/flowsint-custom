"""Extract Beacon Schneider session cookies from a HAR file and inject them
into the Chrome profile.

Mat's browser (real Chrome, residential IP) passes Cloudflare reliably.
When the Beacon enrichers go 403, Mat exports a HAR from
beacon.schneidercorp.com and this script:

  1. Pulls cf_clearance, ASP.NET_SessionId, _zitok, _ga from any
     beacon.schneidercorp.com request in the HAR.
  2. Writes them to a transient 0600 JSON file.
  3. Runs inject_beacon_cookies.py to put them in the Chrome profile.
  4. Verifies with a browser-based search (beacon.search) — the same
     path the enrichers use.
  5. Deletes the transient file. The cookies live in the profile after.

Usage:
  python3 refresh_beacon_cookies_from_har.py <path-to-har-file>

The HAR file is read once and never stored; only the cookies are kept
(in the profile, not in a file).
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = "https://beacon.schneidercorp.com"
WANTED = ("cf_clearance", "ASP.NET_SessionId", "_zitok", "_ga")
HERE = Path(__file__).resolve().parent


def cookies_from_har(har_path: Path) -> dict:
    """Pull Beacon cookies from any request in the HAR.

    Returns a name -> full cookie dict (value, domain, path, expires as a
    Unix timestamp, httpOnly, secure). The expires field matters: without
    it Playwright treats the cookie as a session cookie and Chrome never
    writes it to the profile's SQLite store, so later browser launches
    lose it.
    """
    from datetime import datetime, timezone

    har = json.loads(har_path.read_text())
    cookies = {}
    for entry in har.get("log", {}).get("entries", []):
        req = entry.get("request", {})
        url = req.get("url", "")
        if "beacon.schneidercorp.com" not in url:
            continue
        for c in req.get("cookies", []):
            name = c.get("name")
            if name in WANTED and c.get("value") and name not in cookies:
                expires = c.get("expires")
                expires_ts = None
                if expires:
                    try:
                        dt = datetime.fromisoformat(expires.replace("Z", "+00:00"))
                        expires_ts = dt.timestamp()
                    except ValueError:
                        expires_ts = None
                cookies[name] = {
                    "name": name,
                    "value": c["value"],
                    "domain": c.get("domain") or "beacon.schneidercorp.com",
                    "path": c.get("path") or "/",
                    "expires": expires_ts,
                    "httpOnly": bool(c.get("httpOnly")),
                    "secure": bool(c.get("secure")),
                }
        if "cf_clearance" in cookies and "ASP.NET_SessionId" in cookies:
            return cookies
    return cookies


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: refresh_beacon_cookies_from_har.py <path-to-har-file>")
        return 2
    har_path = Path(sys.argv[1])
    if not har_path.exists():
        print(f"[!] HAR file not found: {har_path}")
        return 2
    cookies = cookies_from_har(har_path)
    if "cf_clearance" not in cookies:
        print("[!] No cf_clearance cookie found in the HAR. "
              "Make sure the HAR includes a request to beacon.schneidercorp.com "
              "made after the page loaded (not just the initial challenge).")
        return 1
    print(f"[*] Found cookies: {sorted(cookies.keys())}")

    # Write a transient cookie file, inject into the profile, delete it.
    tmp = tempfile.NamedTemporaryFile(
        mode="w", suffix=".json", delete=False, dir="/tmp"
    )
    tmp_path = Path(tmp.name)
    try:
        tmp.write(json.dumps(cookies, indent=2))
        tmp.close()
        tmp_path.chmod(0o600)
        inject = subprocess.run(
            [
                "xvfb-run", "-a",
                str(HERE / ".venv-sdk" / "bin" / "python"),
                str(HERE / "inject_beacon_cookies.py"),
                str(tmp_path),
            ],
            capture_output=True, text=True, timeout=180,
            cwd=str(HERE),
        )
        print(inject.stdout)
        if inject.stderr:
            print(inject.stderr, file=sys.stderr)
        if inject.returncode != 0:
            print("[!] Injection failed — the cookies were not accepted.")
            return 1
    finally:
        tmp_path.unlink(missing_ok=True)

    # Verify with a real browser-based search (the enricher path).
    verify = subprocess.run(
        [
            "xvfb-run", "-a",
            str(HERE / ".venv-sdk" / "bin" / "python"),
            "-c",
            "import beacon; r = beacon.search('Malcolm Conder Jr'); "
            "print('verify:', r.get('status')); "
            "print('parcels:', len(r.get('parcels', [])))",
        ],
        capture_output=True, text=True, timeout=300,
        cwd=str(HERE),
    )
    print(verify.stdout)
    if verify.stderr:
        print(verify.stderr, file=sys.stderr)
    if "verify: success" in verify.stdout:
        print("[*] Cookies injected and verified — Beacon enrichers are live.")
        return 0
    print("[!] Verification failed — the search did not succeed.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
