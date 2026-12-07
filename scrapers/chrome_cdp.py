"""Shared Chrome lifecycle for bot-avoidance scrapers.

Every scraper that has to avoid bot detection (Beacon, TruePeopleSearch,
FamilyTreeNow) uses Mat's real Chrome browser, not a bare HTTP client
and not a standalone automation profile. The pattern:

  1. Try to connect to Mat's RUNNING Chrome via CDP (Chrome DevTools
     Protocol) on port 9222. His Chrome is the browser Cloudflare /
     DataDome trust — it holds his cookies, extensions, and fingerprint.
  2. If Chrome is not running, LAUNCH it with his main profile
     (~/.config/chrome-main) + --remote-debugging-port=9222, wait for
     the DevTools server, and use that instance.
  3. When the work is done, CLOSE the Chrome instance ONLY if this
     code launched it. Never close Mat's own browser.

Usage:
    from chrome_cdp import ChromeSession

    with ChromeSession() as browser:
        ctx = browser.contexts[0]
        page = ctx.new_page()
        page.goto(url)
        ...

If Chrome is already running, the session connects to it and leaves it
open. If it is not running, the session launches a headful Chrome under
Xvfb, uses it, and closes it on exit.

Why this exists (2026-11-26): Beacon's Cloudflare clearance is issued
only to a trusted real browser and is invalidated when used from a
different browser/IP. Copying Mat's profile does not work (Chrome's
cookies are encrypted with a keyring key; a copied profile shows 0
cookies). Injecting HAR cookies works briefly, then Cloudflare
invalidates them. Connecting to Mat's live Chrome via CDP is the only
reliable path. Chrome 152 refuses remote debugging on the default
profile, so Mat's profile lives at ~/.config/chrome-main (non-default)
with --remote-debugging-port=9222 in the desktop launcher.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Optional

CHROME_MAIN_PROFILE = Path(
    os.environ.get("CHROME_MAIN_PROFILE", str(Path.home() / ".config" / "chrome-main"))
).expanduser()
CDP_PORT = int(os.environ.get("CHROME_CDP_PORT", "9222"))
CDP_URL = f"http://127.0.0.1:{CDP_PORT}"
CHROME_BIN = os.environ.get("CHROME_BIN") or next(
    (path for name in ("google-chrome", "google-chrome-stable", "chromium")
     if (path := shutil.which(name))),
    "google-chrome",
)


def _cdp_available(timeout: float = 3.0) -> bool:
    """Check whether a DevTools server is listening on CDP_PORT."""
    try:
        with socket.create_connection(("127.0.0.1", CDP_PORT), timeout=timeout):
            return True
    except OSError:
        return False


def _wait_for_cdp(timeout: float = 60.0) -> bool:
    """Wait until the DevTools server answers /json/version."""
    import urllib.request

    deadline = time.time() + timeout
    while time.time() < deadline:
        if _cdp_available(timeout=2.0):
            try:
                with urllib.request.urlopen(
                    f"{CDP_URL}/json/version", timeout=5
                ) as resp:
                    if resp.status == 200:
                        return True
            except Exception:
                pass
        time.sleep(2)
    return False


class ChromeSession:
    """Context manager for Mat's Chrome via CDP.

    Connects to the running Chrome if available; otherwise launches a
    headful Chrome with the given profile and closes it on exit.

    Args:
        profile_dir: Chrome profile to use when launching. Defaults to
            Mat's main profile (chrome-main).
        port: DevTools port. Defaults to 9222.
        launch_timeout: seconds to wait for a launched Chrome's CDP
            server. Defaults to 60.
    """

    def __init__(
        self,
        profile_dir: Path | str = CHROME_MAIN_PROFILE,
        port: int = CDP_PORT,
        launch_timeout: float = 60.0,
    ):
        self.profile_dir = Path(profile_dir)
        self.port = port
        self.launch_timeout = launch_timeout
        self._playwright = None
        self._browser = None
        self._owned = False
        self._proc: Optional[subprocess.Popen] = None

    def __enter__(self):
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        # 1. Try Mat's running Chrome.
        if _cdp_available():
            try:
                self._browser = self._playwright.chromium.connect_over_cdp(
                    f"http://127.0.0.1:{self.port}", timeout=60000
                )
                self._owned = False
                return self._browser
            except Exception:
                pass
        # 2. Chrome is not running — launch it with Mat's profile.
        cmd = [
            "xvfb-run", "-a",
            CHROME_BIN,
            f"--user-data-dir={self.profile_dir}",
            f"--remote-debugging-port={self.port}",
            "--no-first-run",
            "--no-default-browser-check",
            "about:blank",
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if not _wait_for_cdp(timeout=self.launch_timeout):
            self._proc.terminate()
            raise RuntimeError(
                f"Launched Chrome did not expose CDP on port {self.port} "
                f"within {self.launch_timeout}s"
            )
        self._browser = self._playwright.chromium.connect_over_cdp(
            f"http://127.0.0.1:{self.port}", timeout=60000
        )
        self._owned = True
        return self._browser

    def __exit__(self, exc_type, exc, tb):
        # Never close Chrome itself — only the tab(s) the scraper opened
        # are closed (each fetch closes its own page). If this session
        # launched Chrome, it stays running so the next run (and Mat)
        # can reuse it; if it connected to Mat's running Chrome, that
        # browser is left exactly as it was.
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
        return False

    @property
    def owned(self) -> bool:
        """True if this session launched the Chrome instance."""
        return self._owned
