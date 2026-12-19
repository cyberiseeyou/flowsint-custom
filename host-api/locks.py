"""Per-resource locking for the Flowsint host API.

The previous host API serialized *every* browser-ish endpoint behind
one global semaphore, including Blackbird (a pure CLI tool that never
touches Chrome), so a long Blackbird run blocked all people-search
work and vice versa. Locks here are per contended resource:

* ``chrome_cdp`` -- the single shared Chrome profile/CDP endpoint.
  Only endpoints that drive Mat's real Chrome take it.
* ``blackbird`` -- Blackbird must run in its own directory and
  writes reports into a shared ``results/`` tree, so concurrent
  Blackbird runs would race on report discovery. It gets its own
  lock and no longer blocks Chrome work.
* Stateless CLI tools (Sherlock, Holehe, Maigret, Tookie,
  PhoneInfoga) and plain-HTTP scrapers run in per-request temporary
  directories and take no resource lock.

A global request-slot semaphore still bounds total concurrency.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Dict, Iterator, Optional


class LockBusyError(TimeoutError):
    """Raised when a resource lock cannot be acquired in time."""


# Endpoint -> contended resource. Absent endpoints are stateless and
# run unlocked (still bounded by the global request slots).
ENDPOINT_LOCKS: Dict[str, str] = {
    # Chrome/CDP-backed people search and capture endpoints.
    "/trigger-tps": "chrome_cdp",
    "/trigger-tps-phone": "chrome_cdp",
    "/trigger-tps-email": "chrome_cdp",
    "/trigger-tps-address": "chrome_cdp",
    "/trigger-ftn": "chrome_cdp",
    "/trigger-beacon-name": "chrome_cdp",
    "/trigger-beacon-address": "chrome_cdp",
    "/trigger-mycase": "chrome_cdp",
    "/trigger-mycase-case": "chrome_cdp",
    "/trigger-mycase-docs": "chrome_cdp",
    "/trigger-imll": "chrome_cdp",
    "/trigger-indiana-voter": "chrome_cdp",
    "/trigger-findagrave": "chrome_cdp",
    "/trigger-phone-variants": "chrome_cdp",
    "/trigger-behindtheemail": "chrome_cdp",
    "/trigger-thatsthem": "chrome_cdp",
    "/trigger-photo-collect": "chrome_cdp",
    "/trigger-anywho": "chrome_cdp",
    "/trigger-idcrawl": "chrome_cdp",
    "/trigger-nuwber": "chrome_cdp",
    "/trigger-deepfind": "chrome_cdp",
    "/trigger-social-profile": "chrome_cdp",
    "/trigger-legacy": "chrome_cdp",
    "/trigger-hibp": "chrome_cdp",
    "/trigger-dorks": "chrome_cdp",
    "/trigger-reverse-image": "chrome_cdp",
    "/trigger-maps-imagery": "chrome_cdp",
    "/trigger-yandex-reverse": "chrome_cdp",
    "/trigger-evidence-capture": "chrome_cdp",
    "/trigger-fastpeoplesearch": "chrome_cdp",
    "/trigger-registries": "chrome_cdp",
    "/trigger-judyrecords": "chrome_cdp",
    # CLI tool with a shared working/results directory: own lock,
    # deliberately NOT the Chrome lock.
    "/trigger-blackbird": "blackbird",
}

# Endpoints whose handler acquires the Chrome lock itself for only
# part of the work (CNAM: plain-HTTP dip first, browser second
# opinion only when needed), so dispatch must not pre-lock them.
SELF_LOCKING_ENDPOINTS = frozenset({"/trigger-cnam"})


def lock_for_endpoint(path: str) -> Optional[str]:
    """Return the contended resource for an endpoint, if any.

    Args:
        path: Request path such as ``"/trigger-tps"``.

    Returns:
        ``"chrome_cdp"``, ``"blackbird"``, or None for stateless
        endpoints that need no resource lock.
    """
    return ENDPOINT_LOCKS.get(path)


class ResourceLocks:
    """Bounded per-resource semaphores with timed acquisition.

    Attributes:
        chrome_cdp: Serializes access to the shared Chrome/CDP.
        blackbird: Serializes Blackbird runs (shared results tree).
        request_slots: Bounds total concurrent requests.
    """

    def __init__(self, max_concurrent: int = 4) -> None:
        """Create the lock set.

        Args:
            max_concurrent: Maximum simultaneous requests overall.
        """
        self.chrome_cdp = threading.BoundedSemaphore(1)
        self.blackbird = threading.BoundedSemaphore(1)
        self.request_slots = threading.BoundedSemaphore(
            max(1, int(max_concurrent))
        )
        self._by_name = {
            "chrome_cdp": self.chrome_cdp,
            "blackbird": self.blackbird,
        }

    @contextmanager
    def acquire(
        self, resource: Optional[str], timeout: float = 240.0
    ) -> Iterator[None]:
        """Hold ``resource`` for the block, or no-op when None.

        Args:
            resource: Resource name from :func:`lock_for_endpoint`,
                or None for stateless work.
            timeout: Seconds to wait for the lock before failing.

        Yields:
            None, with the lock held.

        Raises:
            LockBusyError: When the wait times out, so the handler
                can answer 503 instead of hanging forever.
            KeyError: On an unknown resource name (programming error).
        """
        if resource is None:
            yield
            return
        semaphore = self._by_name[resource]
        if not semaphore.acquire(timeout=timeout):
            raise LockBusyError(f"{resource} job queue is busy")
        try:
            yield
        finally:
            semaphore.release()

    @contextmanager
    def chrome_slot(self, timeout: float = 240.0) -> Iterator[None]:
        """Hold the Chrome/CDP lock for the block.

        Args:
            timeout: Seconds to wait before raising LockBusyError.

        Yields:
            None, with the Chrome lock held.
        """
        with self.acquire("chrome_cdp", timeout=timeout):
            yield

    @contextmanager
    def blackbird_slot(self, timeout: float = 240.0) -> Iterator[None]:
        """Hold the Blackbird lock for the block.

        Args:
            timeout: Seconds to wait before raising LockBusyError.

        Yields:
            None, with the Blackbird lock held.
        """
        with self.acquire("blackbird", timeout=timeout):
            yield

    @contextmanager
    def request_slot(self, timeout: float = 240.0) -> Iterator[None]:
        """Hold one global request slot for the block.

        Args:
            timeout: Seconds to wait before raising LockBusyError.

        Yields:
            None, with a request slot held.
        """
        if not self.request_slots.acquire(timeout=timeout):
            raise LockBusyError("host API is busy; retry later")
        try:
            yield
        finally:
            self.request_slots.release()


class RateLimiter:
    """Per-source token-bucket rate limiter.

    Attributes:
        per_minute: Sustained refill rate per source address.
        burst: Bucket capacity per source address.
    """

    def __init__(self, per_minute: int = 120, burst: int = 30) -> None:
        """Create the limiter.

        Args:
            per_minute: Sustained requests per minute per source.
            burst: Maximum burst size per source.
        """
        self.per_minute = max(1, int(per_minute))
        self.burst = max(1, int(burst))
        self._lock = threading.Lock()
        self._buckets: Dict[str, tuple] = {}

    def limited(self, address: str) -> bool:
        """Consume one token for ``address``.

        Args:
            address: Client IP address string.

        Returns:
            True when the bucket is empty (request must be rejected).
        """
        now = time.monotonic()
        refill = self.per_minute / 60.0
        with self._lock:
            tokens, updated = self._buckets.get(
                address, (float(self.burst), now)
            )
            tokens = min(float(self.burst), tokens + (now - updated) * refill)
            if tokens < 1.0:
                self._buckets[address] = (tokens, now)
                return True
            self._buckets[address] = (tokens - 1.0, now)
            return False

    def retry_after_seconds(self, address: str) -> float:
        """Seconds until ``address`` regains one token.

        Lets the 429 response carry an honest ``Retry-After`` so
        batch callers (resolve-all over dozens of anchors) can
        pace themselves instead of guessing a backoff.

        Args:
            address: Client IP address string.

        Returns:
            Wait time in seconds; 0.0 when a token is available now.
        """
        now = time.monotonic()
        refill = self.per_minute / 60.0
        with self._lock:
            tokens, updated = self._buckets.get(
                address, (float(self.burst), now)
            )
            tokens = min(float(self.burst), tokens + (now - updated) * refill)
        if tokens >= 1.0:
            return 0.0
        return (1.0 - tokens) / refill
