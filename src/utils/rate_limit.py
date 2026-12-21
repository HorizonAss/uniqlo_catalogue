"""Per-host request pacing shared by all workers of a market.

The limiter only spaces the *start* of requests; it does not hold a lock while a
request is in flight, so several workers can overlap network latency while the
aggregate request rate still respects ``min_interval_seconds``.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from urllib.parse import urlparse


class HostRateLimiter:
    """Space request starts per host so the gap never drops below ``min_interval``."""

    def __init__(self, min_interval_seconds: float = 0.35) -> None:
        self.min_interval = max(0.0, float(min_interval_seconds))
        self._next_allowed: dict[str, float] = defaultdict(float)
        self._guard = threading.Lock()

    def acquire(self, url: str) -> float:
        """Block until the host may be called again; returns the waited seconds."""
        host = urlparse(url).netloc.lower()
        while True:
            with self._guard:
                now = time.monotonic()
                ready_at = self._next_allowed[host]
                if ready_at <= now:
                    self._next_allowed[host] = now + self.min_interval
                    return 0.0
                wait = ready_at - now
            time.sleep(min(wait, 5.0))

    @contextmanager
    def slot(self, url: str):
        """Backwards compatible context manager around :meth:`acquire`."""
        self.acquire(url)
        yield

    def penalise(self, url: str, seconds: float) -> None:
        """Push the next allowed slot for ``host`` into the future."""
        host = urlparse(url).netloc.lower()
        with self._guard:
            self._next_allowed[host] = max(
                self._next_allowed[host], time.monotonic() + max(0.0, seconds)
            )
