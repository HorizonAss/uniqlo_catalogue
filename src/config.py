"""Configuration loading (``config/markets.yaml``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .models import Market

DEFAULT_CONFIG_PATH = Path("config") / "markets.yaml"


class ConfigError(RuntimeError):
    pass


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """Load and minimally validate the YAML configuration."""
    config_path = Path(path) if path else DEFAULT_CONFIG_PATH
    if not config_path.exists():
        raise ConfigError(f"configuration file not found: {config_path}")
    with config_path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if "markets" not in data or not isinstance(data["markets"], dict):
        raise ConfigError("configuration must contain a 'markets' mapping")
    data.setdefault("defaults", {})
    data.setdefault("config_version", "0")
    return data


def build_market(code: str, raw: dict[str, Any]) -> Market:
    api = raw.get("api") or {}
    templates = raw.get("templates") or {}
    return Market(
        code=str(raw.get("code") or code).upper(),
        name=str(raw.get("name") or code),
        adapter=str(raw.get("adapter") or "uniqlo_global"),
        site_origin=str(raw.get("site_origin") or ""),
        home_url=str(raw.get("home_url") or ""),
        market_path=str(raw.get("market_path") or ""),
        language=str(raw.get("language") or "en"),
        locale=str(raw.get("locale") or ""),
        currency_code=str(raw.get("currency_code") or ""),
        currency_symbol=str(raw.get("currency_symbol") or ""),
        robots_url=str(raw.get("robots_url") or ""),
        api_base=str(api.get("base") or ""),
        client_id=str(api.get("client_id") or ""),
        client_version=str(api.get("client_version") or ""),
        product_url_template=str(templates.get("product_url") or ""),
        variant_url_template=str(templates.get("variant_url") or ""),
        category_seeds=[str(item) for item in (raw.get("category_seeds") or [])],
        sitemaps=[str(item) for item in (raw.get("sitemaps") or [])],
        sample_products=[str(item) for item in (raw.get("sample_products") or [])],
        timezone_note=str(raw.get("timezone_note") or ""),
        respect_robots=bool(raw.get("respect_robots", True)),
        raw=raw,
    )


def markets_from_config(config: dict[str, Any]) -> dict[str, Market]:
    return {
        code.upper(): build_market(code, raw)
        for code, raw in (config.get("markets") or {}).items()
    }


def resolve_http_settings(config: dict[str, Any], overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    merged = dict((config.get("defaults") or {}).get("http") or {})
    if overrides:
        merged.update({key: value for key, value in overrides.items() if value is not None})
    return merged
