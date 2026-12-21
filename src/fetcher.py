"""HTTP access layer: caching, pacing, retries and robots compliance.

Design rules (README section 7):

* never bypass access control - a ``403``/``429`` is reported, not retried
  with a different identity;
* bounded retries with exponential backoff for transient failures only;
* on-disk cache of *public* responses only, no cookies or tokens are persisted;
* every response is capped in size.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from .utils.rate_limit import HostRateLimiter
from .utils.robots import RobotsRules, parse_robots

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

#: Status codes that mean "this market is refusing us" - stop, do not bypass.
BLOCKING_STATUSES = frozenset({401, 403, 429, 451})

#: Status codes worth a bounded retry.
RETRYABLE_STATUSES = frozenset({408, 425, 500, 502, 503, 504})


@dataclass(slots=True)
class FetchResult:
    url: str
    status: int | None
    text: str = ""
    content_type: str = ""
    from_cache: bool = False
    retries: int = 0
    elapsed_seconds: float = 0.0
    error: str = ""
    blocked: bool = False

    @property
    def ok(self) -> bool:
        return self.status is not None and 200 <= self.status < 300 and not self.error

    def json(self) -> Any:
        if not self.text:
            return None
        try:
            return json.loads(self.text)
        except json.JSONDecodeError:
            return None


@dataclass(slots=True)
class FetchSettings:
    timeout_seconds: float = 30.0
    max_retries: int = 3
    backoff_base_seconds: float = 1.5
    backoff_max_seconds: float = 20.0
    min_interval_seconds: float = 0.35
    max_response_bytes: int = 12_000_000
    #: Hard wall-clock ceiling for one request.  Akamai sometimes "tarpits" a
    #: connection (trickling a byte at a time), which never trips a socket read
    #: timeout, so the response is forcibly closed after this many seconds.
    max_request_seconds: float = 45.0
    user_agent: str = DEFAULT_UA
    cache_enabled: bool = True
    cache_dir: Path = field(default_factory=lambda: Path("cache"))
    cache_ttl_seconds: int = 86_400
    respect_robots: bool = True
    refresh_cache: bool = False


class Fetcher:
    """Polite HTTP client with a per-host rate limiter and a disk cache."""

    def __init__(self, settings: FetchSettings, logger=None) -> None:
        self.settings = settings
        self.logger = logger
        self.session = requests.Session()
        self.limiter = HostRateLimiter(settings.min_interval_seconds)
        self._robots: dict[str, RobotsRules] = {}
        #: Origins whose robots.txt policy the operator explicitly overrode.
        self._robots_waived: set[str] = set()
        self.request_count = 0
        self.cache_hits = 0
        if settings.cache_enabled:
            settings.cache_dir.mkdir(parents=True, exist_ok=True)

    # -- robots -------------------------------------------------------------
    def load_robots(self, url: str) -> RobotsRules:
        origin = _origin(url)
        if origin in self._robots:
            return self._robots[origin]
        robots_url = f"{origin}/robots.txt"
        result = self._raw_get(robots_url, use_robots=False)
        if result.status == 200 and result.text:
            rules = parse_robots(result.text, host=origin, status=result.status)
        else:
            rules = RobotsRules(host=origin, fetched=False, status=result.status,
                                error=result.error or f"HTTP {result.status}")
        self._robots[origin] = rules
        if self.logger:
            self.logger.info(
                "robots %s -> status=%s groups=%d sitemaps=%d",
                robots_url,
                result.status,
                len(rules.groups),
                len(rules.sitemaps),
            )
        return rules

    def allows(self, url: str) -> bool:
        if not self.settings.respect_robots:
            return True
        if _origin(url) in self._robots_waived:
            return True
        rules = self.load_robots(url)
        return rules.allows(url, self.settings.user_agent)

    def waive_robots(self, *urls: str) -> list[str]:
        """Explicitly override the robots.txt policy for the given origins.

        Used only when a market config sets ``respect_robots: false`` (currently
        CN). Every waived origin is logged by the caller and recorded in the
        crawl report, so the override is never silent.
        """
        waived = []
        for url in urls:
            if not url:
                continue
            origin = _origin(url)
            if origin in self._robots_waived:
                continue
            self._robots_waived.add(origin)
            waived.append(origin)
            if self.logger:
                self.logger.warning(
                    "robots.txt policy OVERRIDDEN for %s (operator request in markets.yaml)", origin
                )
        return waived

    def waived_origins(self) -> list[str]:
        return sorted(self._robots_waived)

    # -- public API ---------------------------------------------------------
    def get(
        self,
        url: str,
        *,
        purpose: str = "",
        headers: dict[str, str] | None = None,
        cache_ok: bool = True,
        check_robots: bool = True,
    ) -> FetchResult:
        if check_robots and not self.allows(url):
            return FetchResult(
                url=url,
                status=None,
                error=f"robots.txt disallows {url}",
                blocked=True,
            )

        if self.settings.cache_enabled and cache_ok:
            cached = self._cache_read(url)
            if cached is not None:
                self.cache_hits += 1
                return cached

        result = self._raw_get(url, headers=headers)
        if result.ok and self.settings.cache_enabled and cache_ok:
            self._cache_write(url, result)
        return result

    def get_json(
        self,
        url: str,
        *,
        purpose: str = "",
        headers: dict[str, str] | None = None,
        cache_ok: bool = True,
    ) -> tuple[Any, FetchResult]:
        result = self.get(url, purpose=purpose, headers=headers, cache_ok=cache_ok)
        return result.json(), result

    def post_json(
        self,
        url: str,
        body: Any,
        *,
        purpose: str = "",
        headers: dict[str, str] | None = None,
        cache_ok: bool = True,
    ) -> tuple[Any, FetchResult]:
        """POST a JSON body and return ``(payload, result)``.

        The cache key includes a hash of the body so that different search pages
        of the same endpoint do not collide.
        """
        if not self.allows(url):
            return None, FetchResult(
                url=url, status=None, error=f"robots.txt disallows {url}", blocked=True
            )
        body_text = json.dumps(body, ensure_ascii=False, sort_keys=True)
        if self.settings.cache_enabled and cache_ok:
            cached = self._cache_read(url, body_text)
            if cached is not None:
                self.cache_hits += 1
                return cached.json(), cached

        merged = {
            "User-Agent": self.settings.user_agent,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Content-Type": "application/json",
            "Accept-Encoding": "gzip, deflate",
        }
        if headers:
            merged.update(headers)

        result = self._request("POST", url, merged, body_text)
        if result.ok and self.settings.cache_enabled and cache_ok:
            self._cache_write(url, result, body_text)
        return result.json(), result

    # -- internals ----------------------------------------------------------
    def _raw_get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        use_robots: bool = True,
    ) -> FetchResult:
        merged = {
            "User-Agent": self.settings.user_agent,
            "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
            "Accept-Language": "en-GB,en-US;q=0.9,en;q=0.8,zh-CN;q=0.7",
            "Accept-Encoding": "gzip, deflate",
        }
        if headers:
            merged.update(headers)
        return self._request("GET", url, merged, None)

    def _request(
        self,
        method: str,
        url: str,
        merged: dict[str, str],
        body_text: str | None,
    ) -> FetchResult:
        attempts = max(0, int(self.settings.max_retries))
        last_error = ""
        started = time.monotonic()

        for attempt in range(attempts + 1):
            self.limiter.acquire(url)
            guard: threading.Timer | None = None
            try:
                response = self.session.request(
                    method,
                    url,
                    headers=merged,
                    data=body_text.encode("utf-8") if body_text is not None else None,
                    timeout=(min(15.0, self.settings.timeout_seconds), self.settings.timeout_seconds),
                    stream=True,
                    allow_redirects=True,
                )
                status = response.status_code
                content_type = response.headers.get("Content-Type", "")
                guard = threading.Timer(self.settings.max_request_seconds, _abort, args=(response,))
                guard.daemon = True
                guard.start()
                body, too_large = self._read_capped(response)
            except requests.RequestException as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                status = None
                body = b""
                content_type = ""
                too_large = False
            finally:
                if guard is not None:
                    guard.cancel()

            self.request_count += 1

            if status is not None and status in BLOCKING_STATUSES:
                penalty = min(self.settings.backoff_max_seconds, 30)
                self.limiter.penalise(url, penalty)
                return FetchResult(
                    url=url,
                    status=status,
                    text=body.decode("utf-8", "replace")[:400],
                    content_type=content_type,
                    retries=attempt,
                    elapsed_seconds=round(time.monotonic() - started, 2),
                    error=f"HTTP {status} (market is refusing automated access)",
                    blocked=True,
                )

            if too_large:
                return FetchResult(
                    url=url,
                    status=status,
                    content_type=content_type,
                    retries=attempt,
                    elapsed_seconds=round(time.monotonic() - started, 2),
                    error=f"response larger than {self.settings.max_response_bytes} bytes",
                )

            if status is not None and 200 <= status < 300:
                return FetchResult(
                    url=url,
                    status=status,
                    text=body.decode(_charset(content_type), "replace"),
                    content_type=content_type,
                    retries=attempt,
                    elapsed_seconds=round(time.monotonic() - started, 2),
                )

            retryable = status in RETRYABLE_STATUSES or status is None
            if not retryable or attempt >= attempts:
                return FetchResult(
                    url=url,
                    status=status,
                    text=body.decode("utf-8", "replace")[:400],
                    content_type=content_type,
                    retries=attempt,
                    elapsed_seconds=round(time.monotonic() - started, 2),
                    error=last_error or f"HTTP {status}",
                )

            delay = min(
                self.settings.backoff_max_seconds,
                self.settings.backoff_base_seconds * (2 ** attempt),
            )
            if self.logger:
                self.logger.debug(
                    "retry %d/%d in %.1fs after HTTP %s for %s",
                    attempt + 1,
                    attempts,
                    delay,
                    status,
                    url,
                )
            self.limiter.penalise(url, delay)

        return FetchResult(
            url=url,
            status=None,
            retries=attempts,
            elapsed_seconds=round(time.monotonic() - started, 2),
            error=last_error or "exhausted retries",
        )

    def _read_capped(self, response: requests.Response) -> tuple[bytes, bool]:
        chunks: list[bytes] = []
        total = 0
        limit = self.settings.max_response_bytes
        for chunk in response.iter_content(chunk_size=65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > limit:
                response.close()
                return b"", True
            chunks.append(chunk)
        response.close()
        return b"".join(chunks), False

    # -- cache --------------------------------------------------------------
    def _cache_path(self, url: str, body_text: str | None = None) -> Path:
        key = url if body_text is None else f"{url}\n{body_text}"
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self.settings.cache_dir / digest[:2] / f"{digest}.json"

    def _cache_read(self, url: str, body_text: str | None = None) -> FetchResult | None:
        if self.settings.refresh_cache:
            return None
        path = self._cache_path(url, body_text)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if payload.get("url") != url:
            return None
        fetched_at = payload.get("fetched_at", 0)
        if time.time() - float(fetched_at) > self.settings.cache_ttl_seconds:
            return None
        return FetchResult(
            url=url,
            status=int(payload.get("status") or 200),
            text=payload.get("body", ""),
            content_type=payload.get("content_type", ""),
            from_cache=True,
        )

    def _cache_write(self, url: str, result: FetchResult, body_text: str | None = None) -> None:
        path = self._cache_path(url, body_text)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "url": url,
            "status": result.status,
            "content_type": result.content_type,
            "fetched_at": time.time(),
            "fetched_at_utc": datetime.now(timezone.utc)
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z"),
            "body": result.text,
        }
        try:
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:  # pragma: no cover - disk issues
            if self.logger:
                self.logger.warning("cache write failed for %s: %s", url, exc)

    def close(self) -> None:
        self.session.close()


def _origin(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}"


def _abort(response) -> None:
    """Force-close a response whose transfer exceeded the wall-clock ceiling."""
    try:
        response.close()
    except Exception:  # noqa: BLE001 - best effort only
        pass


def _charset(content_type: str) -> str:
    lower = (content_type or "").lower()
    if "charset=" in lower:
        return lower.split("charset=", 1)[1].split(";")[0].strip() or "utf-8"
    return "utf-8"
