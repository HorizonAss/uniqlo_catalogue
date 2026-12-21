"""URL parsing / building helpers for both UNIQLO URL families.

Two *completely different* URL schemas are supported:

* global sites (UK / AU / US)::

      https://www.uniqlo.com/{market}/en/products/E487518-000/00?colorDisplayCode=09&sizeDisplayCode=003

* China::

      https://www.uniqlo.cn/product-detail.html?productCode=u0000000067702

All codes are handled as strings so leading zeros survive (``09`` stays ``"09"``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

# E487518-000  /  E483419-000
GLOBAL_PRODUCT_KEY_RE = re.compile(r"^E\d{6}-\d{3}$")
GLOBAL_PATH_RE = re.compile(
    r"^/(?P<market>[a-z]{2})/(?P<lang>[a-z]{2})/products/"
    r"(?P<product_key>[^/]+)/(?P<price_group>[^/]+)/?$"
)
CN_PRODUCT_CODE_RE = re.compile(r"^u\d{13}$")

#: Query parameters that only preselect a colour / size on the detail page.
VARIANT_QUERY_KEYS = ("colorDisplayCode", "sizeDisplayCode")


@dataclass(slots=True)
class ParsedProductUrl:
    """Result of parsing a product detail URL."""

    market: str
    language: str
    product_url_key: str
    price_group: str
    color_display_code: str | None = None
    size_display_code: str | None = None
    extra_query: dict[str, list[str]] = field(default_factory=dict)
    kind: str = "global"

    @property
    def canonical(self) -> str:
        return build_product_url(
            market=self.market,
            language=self.language,
            product_url_key=self.product_url_key,
            price_group=self.price_group,
        )


def parse_product_url(url: str) -> ParsedProductUrl | None:
    """Parse a UNIQLO product URL of either family.

    Returns ``None`` when the URL is not a recognisable product detail URL.
    """
    if not url:
        return None
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    query = parse_qs(parsed.query, keep_blank_values=True)

    # ---- China mainland ----------------------------------------------------
    if host.endswith("uniqlo.cn"):
        codes = query.get("productCode") or []
        if not codes:
            return None
        code = codes[0]
        if not code:
            return None
        color = (query.get("colorDisplayCode") or [None])[0]
        size = (query.get("sizeDisplayCode") or [None])[0]
        return ParsedProductUrl(
            market="cn",
            language="zh-cn",
            product_url_key=code,
            price_group="",
            color_display_code=color,
            size_display_code=size,
            kind="cn",
        )

    # ---- global sites ------------------------------------------------------
    match = GLOBAL_PATH_RE.match(parsed.path)
    if not match:
        return None
    extra = {
        key: values
        for key, values in query.items()
        if key not in VARIANT_QUERY_KEYS
    }
    return ParsedProductUrl(
        market=match.group("market"),
        language=match.group("lang"),
        product_url_key=match.group("product_key"),
        price_group=match.group("price_group"),
        color_display_code=(query.get("colorDisplayCode") or [None])[0],
        size_display_code=(query.get("sizeDisplayCode") or [None])[0],
        extra_query=extra,
        kind="global",
    )


def build_product_url(
    *,
    market: str,
    language: str = "en",
    product_url_key: str,
    price_group: str,
    origin: str = "https://www.uniqlo.com",
) -> str:
    """Build the canonical product page URL for a global market."""
    if not price_group:
        path = f"/{market}/{language}/products/{product_url_key}"
    else:
        path = f"/{market}/{language}/products/{product_url_key}/{price_group}"
    return urlunparse((urlparse(origin).scheme or "https", urlparse(origin).netloc, path, "", "", ""))


def build_variant_url(
    base_product_url: str,
    *,
    color_display_code: str | None,
    size_display_code: str | None,
) -> str:
    """Append the colour/size preselection query to a product URL.

    Only call this for combinations that the official data source actually
    returned (see ``uniqlo_global`` adapter).  The two parameters are exactly
    the ones the official site itself uses.
    """
    params: list[tuple[str, str]] = []
    if color_display_code:
        params.append(("colorDisplayCode", str(color_display_code)))
    if size_display_code:
        params.append(("sizeDisplayCode", str(size_display_code)))
    if not params:
        return base_product_url
    parsed = urlparse(base_product_url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    for key, value in params:
        query[key] = [value]
    flat = [(key, item) for key, values in query.items() for item in values]
    return urlunparse(parsed._replace(query=urlencode(flat)))


def normalize_product_url(url: str) -> str:
    """Normalise a product URL for de-duplication while keeping variant params."""
    parsed = urlparse(url.strip())
    keep = {key: values for key, values in parse_qs(parsed.query).items() if key in VARIANT_QUERY_KEYS}
    flat = [(key, value) for key in sorted(keep) for value in keep[key]]
    path = parsed.path.rstrip("/")
    return urlunparse(
        (
            parsed.scheme.lower() or "https",
            (parsed.netloc or "").lower(),
            path,
            "",
            urlencode(flat),
            "",
        )
    )


def extract_product_links(urls: Iterable[str]) -> list[str]:
    """Keep only product detail URLs from an arbitrary link collection."""
    seen: dict[str, str] = {}
    for url in urls:
        parsed = parse_product_url(url)
        if parsed is None:
            continue
        key = normalize_product_url(url)
        seen.setdefault(key, url)
    return list(seen.values())


def is_global_product_key(value: str) -> bool:
    return bool(GLOBAL_PRODUCT_KEY_RE.match(value or ""))


def is_cn_product_code(value: str) -> bool:
    return bool(CN_PRODUCT_CODE_RE.match(value or ""))
