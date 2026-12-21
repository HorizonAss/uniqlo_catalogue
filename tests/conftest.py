"""Shared test helpers: fixture loading and a network-free fetcher stub."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import pytest

from src.config import build_market
from src.fetcher import FetchResult
from src.utils.robots import parse_robots

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> Any:
    path = FIXTURES / name
    text = path.read_text(encoding="utf-8")
    if name.endswith(".json"):
        return json.loads(text)
    return text


def market_config(**overrides) -> dict:
    base = {
        "code": "UK",
        "name": "United Kingdom",
        "adapter": "uniqlo_global",
        "site_origin": "https://www.uniqlo.com",
        "home_url": "https://www.uniqlo.com/uk/en/",
        "market_path": "uk",
        "language": "en",
        "locale": "en-GB",
        "currency_code": "GBP",
        "currency_symbol": "£",
        "api": {
            "base": "https://www.uniqlo.com/uk/api/commerce/v5/en",
            "client_id": "uq.gb.web-spa",
            "client_version": "3.2841.3",
        },
        "templates": {
            "product_url": "https://www.uniqlo.com/uk/en/products/{product_url_key}/{price_group}",
            "variant_url": (
                "https://www.uniqlo.com/uk/en/products/{product_url_key}/{price_group}"
                "?colorDisplayCode={color_display_code}&sizeDisplayCode={size_display_code}"
            ),
        },
        "category_seeds": [],
        "sitemaps": [],
        "sample_products": [],
    }
    base.update(overrides)
    return base


def make_market(**overrides):
    code = str(overrides.pop("code", "UK"))
    config = market_config(**overrides)
    config["code"] = code
    return build_market(code, config)


class StubFetcher:
    """Minimal Fetcher stand-in: canned JSON keyed by URL substring."""

    def __init__(self, routes: dict[str, Any] | None = None, robots: str | None = None,
                 body_routes: dict[str, Any] | None = None) -> None:
        self.routes = routes or {}
        self.body_routes = body_routes or {}
        self.robots_text = robots
        self.calls: list[str] = []
        self.posted: list[tuple[str, Any]] = []
        self.robots_calls: list[str] = []

    def _match(self, url: str) -> Any:
        for needle, payload in self.routes.items():
            if needle in url:
                return payload
        return None

    def get(self, url: str, *, purpose: str = "", headers=None, cache_ok: bool = True,
            check_robots: bool = True) -> FetchResult:
        self.calls.append(url)
        payload = self._match(url)
        if payload is None:
            return FetchResult(url=url, status=404, error="HTTP 404")
        if isinstance(payload, str):
            return FetchResult(url=url, status=200, text=payload, content_type="text/html")
        return FetchResult(
            url=url, status=200, text=json.dumps(payload), content_type="application/json"
        )

    def get_json(self, url: str, *, purpose: str = "", headers=None, cache_ok: bool = True):
        result = self.get(url, purpose=purpose, headers=headers, cache_ok=cache_ok)
        return (result.json() if result.ok else None), result

    def post_json(self, url: str, body=None, *, purpose: str = "", headers=None,
                  cache_ok: bool = True):
        self.calls.append(url)
        self.posted.append((url, body))
        if isinstance(body, dict):
            code = str(body.get("categoryCode") or "")
            if code in self.body_routes:
                return self.body_routes[code], FetchResult(
                    url=url, status=200, text="{}", content_type="application/json"
                )
        payload = self._match(url)
        if payload is None:
            return None, FetchResult(url=url, status=404, error="HTTP 404")
        return payload, FetchResult(
            url=url, status=200, text=json.dumps(payload), content_type="application/json"
        )

    def waive_robots(self, *urls):
        return []

    def load_robots(self, url: str):
        self.robots_calls.append(url)
        if self.robots_text is None:
            return parse_robots("", host=url, status=None)
        return parse_robots(self.robots_text, host=url, status=200)


@pytest.fixture
def uk_l2s():
    return load_fixture("uk_product_l2s.json")


@pytest.fixture
def uk_catalog_page():
    return load_fixture("uk_catalog_page.json")


@pytest.fixture
def globals_config() -> dict:
    return {"http": {"page_size": 100, "concurrency": 1}, "low_stock_quantity": 5}
