"""Adapter for the international UNIQLO sites (UK / AU / US).

All three markets share one commerce API family:

    GET {api_base}/products?path={taxonomy ids}&limit={n}&offset={m}
        -> catalogue page: pagination.total, pagination.offset,
           items[] (productId, name, colors, sizes, prices, images, ...),
           aggregations.tree (taxonomy children of the requested node)

    GET {api_base}/products/{productId}/price-groups/{priceGroup}/l2s
        ?withPrices=true&withStocks=true
        -> result.l2s[]   the *real* colour x size combinations
           result.stocks{l2Id} -> statusCode / quantity
           result.prices{l2Id} -> base / promo

The ``path`` parameter takes comma separated taxonomy ids, observed and
verified during reconnaissance (``path=37267,37271`` -> 84 products).

The client identifier header ``x-fr-clientid`` is a public, non-secret value
published in the site's own client bundle; no login, cookie or token is used.
See docs/site_notes.md for the exact evidence.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Iterator
from urllib.parse import quote

from .. import normalizer as nm
from ..models import CategoryNode, Market, utc_now_iso
from ..utils.urls import build_variant_url
from .base import BaseAdapter, CatalogItem, ParsedProduct, VariantPayload

#: Listing API page size accepted by the endpoint.
MAX_PAGE_SIZE = 100


class UniqloGlobalAdapter(BaseAdapter):
    """UK / AU / US implementation (configuration driven)."""

    # -- low level ----------------------------------------------------------
    def _api_headers(self) -> dict[str, str]:
        market: Market = self.market
        headers = {
            "Accept": "application/json",
            "Referer": market.home_url,
            "Origin": market.site_origin,
        }
        if market.client_id:
            headers["x-fr-clientid"] = market.client_id
        if market.client_version:
            headers["x-fr-client-version"] = market.client_version
        return headers

    def _api_url(self, suffix: str) -> str:
        return f"{self.market.api_base.rstrip('/')}/{suffix.lstrip('/')}"

    def _listing_url(self, path_ids: Iterable[str], limit: int, offset: int) -> str:
        path = ",".join(part for part in path_ids if part)
        return (
            f"{self.market.api_base.rstrip('/')}/products"
            f"?path={quote(path, safe=',')}&limit={limit}&offset={offset}&httpFailure=true"
        )

    def _get_json(self, url: str, purpose: str) -> tuple[dict[str, Any] | None, Any]:
        payload, result = self.fetcher.get_json(url, purpose=purpose, headers=self._api_headers())
        if not result.ok:
            self.logger.warning("%s failed for %s: %s", purpose, url, result.error or result.status)
            return None, result
        if not isinstance(payload, dict) or payload.get("status") != "ok":
            self.logger.warning("%s returned non-ok payload for %s", purpose, url)
            return None, result
        return payload, result

    # -- robots -------------------------------------------------------------
    def check_robots(self) -> tuple[bool, str]:
        rules = self.fetcher.load_robots(self.market.api_base)
        api_allowed = rules.allows(self.market.api_base + "/products?path=&limit=1", "uniqlo-crawler")
        page_allowed = rules.allows(self.market.home_url, "uniqlo-crawler")
        self.report.robots_status = (
            f"fetched={rules.fetched} status={rules.status} sitemaps={len(rules.sitemaps)}"
        )
        if not rules.fetched:
            self.report.robots_note = (
                f"robots.txt unreachable ({rules.error}); crawling continued with conservative pacing"
            )
            return True, self.report.robots_note
        if not api_allowed:
            self.report.robots_note = "robots.txt disallows the catalogue API path"
            return False, self.report.robots_note
        self.report.robots_note = (
            "robots.txt permits the catalogue API and product paths"
            + ("" if page_allowed else "; HTML category pages are disallowed but are not used")
        )
        return True, self.report.robots_note

    # -- discovery ----------------------------------------------------------
    def _tree_children(self, payload: dict[str, Any], key: str) -> list[dict[str, Any]]:
        try:
            children = payload["result"]["aggregations"]["tree"][key]
        except (KeyError, TypeError):
            return []
        return [child for child in children if child.get("id") is not None]

    def _node_url(self, path_ids: tuple[str, ...]) -> str:
        return self._listing_url(path_ids, 1, 0)

    def discover_categories(self, *, max_depth: int = 3) -> list[CategoryNode]:
        """Walk the taxonomy tree reported by the catalogue API itself."""
        nodes: list[CategoryNode] = []
        level_keys = {1: "genders", 2: "classes", 3: "categories", 4: "subcategories"}
        names_by_id: dict[str, str] = {}

        payload, result = self._get_json(self._listing_url((), 1, 0), purpose="catalogue root")
        if payload is None:
            self.report.errors.append(f"catalogue root listing failed: {result.error or result.status}")
            self.report.notes.append("taxonomy discovery failed; falling back to seed categories")
            return nodes

        total = int(payload["result"]["pagination"]["total"])
        self.report.notes.append(f"catalogue root reports {total} listed products")

        frontier: list[tuple[dict[str, Any], tuple[str, ...], tuple[str, ...]]] = []
        for gender in self._tree_children(payload, "genders"):
            frontier.append((gender, (str(gender["id"]),), (str(gender.get("name", "")),)))
            names_by_id[str(gender["id"])] = str(gender.get("name", ""))

        level = 1
        while frontier and level <= max_depth:
            next_frontier: list[tuple[dict[str, Any], tuple[str, ...], tuple[str, ...]]] = []
            child_key = level_keys.get(level + 1)
            for child, path_ids, path_names in frontier:
                node = CategoryNode(
                    region_code=self.market.code,
                    level=level,
                    node_id=path_ids[-1],
                    name=path_names[-1],
                    parent_id=path_ids[-2] if len(path_ids) > 1 else None,
                    path_ids=path_ids,
                    path_names=path_names,
                    listing_url=self._node_url(path_ids),
                )
                if level > 0:
                    nodes.append(node)
                if not child_key or level >= max_depth:
                    continue
                child_payload, child_result = self._get_json(
                    self._listing_url(path_ids, 1, 0), purpose=f"taxonomy level {level + 1}"
                )
                if child_payload is None:
                    self.report.errors.append(
                        f"taxonomy children unavailable for {','.join(path_ids)}: "
                        f"{child_result.error or child_result.status}"
                    )
                    continue
                node.product_count = int(child_payload["result"]["pagination"]["total"])
                for grandchild in self._tree_children(child_payload, child_key):
                    next_frontier.append(
                        (
                            grandchild,
                            path_ids + (str(grandchild["id"]),),
                            path_names + (str(grandchild.get("name", "")),),
                        )
                    )
                nodes.append(node)
            frontier = next_frontier
            level += 1

        # Attach official PLP URLs where the site's own L3 sitemap confirms them.
        plp_index = self._plp_url_index()
        if plp_index:
            for node in nodes:
                matched = self._match_plp(node, plp_index)
                if matched:
                    node.listing_url = matched

        self.report.categories_discovered = len(nodes)
        self.logger.info(
            "%s taxonomy: %d category nodes (%d requests)",
            self.market.code,
            len(nodes),
            len(nodes) + 1,
        )
        return nodes

    def _plp_url_index(self) -> dict[str, str]:
        """Map ``gender/class/category`` slug paths to official PLP URLs."""
        urls = [url for url in self.market.sitemaps if "_l3_hreflang" in url]
        index: dict[str, str] = {}
        for sitemap in urls:
            result = self.fetcher.get(sitemap, purpose="l3 sitemap")
            if not result.ok or "loc" not in result.text:
                continue
            for loc in re.findall(r"<loc>(.*?)</loc>", result.text):
                parts = loc.split("/")
                try:
                    start = parts.index(self.market.market_path)
                except ValueError:
                    continue
                tail = parts[start + 2:] if len(parts) > start + 2 else []
                slug_path = "/".join(tail).strip("/")
                if slug_path:
                    index.setdefault(slug_path, loc)
        return index

    def _match_plp(self, node: CategoryNode, index: dict[str, str]) -> str:
        if not index:
            return ""
        candidates = []
        for names in (node.path_names[1:], node.path_names):
            slug = "/".join(_slugify(name) for name in names if name)
            if slug:
                candidates.append(slug)
        for slug in candidates:
            if slug in index:
                return index[slug]
        # fall back to a suffix match (longest wins)
        best_slug = ""
        for slug_path in index:
            for want in candidates:
                if slug_path == want or slug_path.endswith("/" + want):
                    if len(slug_path) > len(best_slug):
                        best_slug = slug_path
        return index.get(best_slug, "")

    # -- catalogue ----------------------------------------------------------
    def iter_catalog(
        self,
        nodes: Iterable[CategoryNode],
        *,
        max_products: int | None = None,
        max_category_pages: int | None = None,
        resume: bool = False,
    ) -> Iterator[CatalogItem]:
        """Enumerate catalogue pages and yield de-duplicated products.

        The root listing is always walked so that a product is never dropped just
        because no taxonomy node referenced it; category walks then supply the
        most specific ``category_path``.
        """
        page_size = int(self.config.get("http", {}).get("page_size", MAX_PAGE_SIZE))
        page_size = max(1, min(page_size, MAX_PAGE_SIZE))

        by_depth: dict[str, CatalogItem] = {}
        order: list[str] = []

        def absorb(payload: dict[str, Any], node: CategoryNode | None) -> None:
            for raw in payload["result"]["items"]:
                key = str(raw.get("productId") or "")
                if not key:
                    continue
                price_group = str(raw.get("priceGroup") or "")
                depth = node.level if node else 0
                existing = by_depth.get(key)
                # a product may be listed on several category pages: remember all
                # of them, otherwise filtering by the other category finds nothing
                paths = list(existing.category_paths) if existing else []
                if node is not None and node.category_path and node.category_path not in paths:
                    paths.append(node.category_path)
                if existing is not None and existing.category_depth >= depth:
                    existing.category_paths = paths
                    continue
                item = CatalogItem(
                    product_url_key=key,
                    product_url=self.market.product_url(key, price_group),
                    source_listing_url=node.listing_url if node else self._listing_url((), page_size, 0),
                    category_path=node.category_path if node else (
                        existing.category_path if existing else ""
                    ),
                    category_paths=paths,
                    department=nm.department_from_gender(raw.get("genderName", "")),
                    category_depth=depth,
                    payload=raw,
                )
                if existing is None:
                    order.append(key)
                by_depth[key] = item

        # 1. full catalogue
        offset = 0
        pages = 0
        while True:
            if max_category_pages is not None and pages >= max_category_pages:
                self.report.notes.append(
                    f"root listing truncated at {pages} pages (--max-category-pages)"
                )
                self.report.discovery_complete = False
                break
            payload, result = self._get_json(
                self._listing_url((), page_size, offset), purpose="catalogue listing"
            )
            if payload is None:
                self.report.errors.append(
                    f"root listing page offset={offset} failed: {result.error or result.status}"
                )
                self.report.discovery_complete = False
                break
            pagination = payload["result"]["pagination"]
            absorb(payload, None)
            pages += 1
            total = int(pagination.get("total") or 0)
            offset += int(pagination.get("count") or 0) or page_size
            if offset >= total or not payload["result"]["items"]:
                break
        self.report.listing_pages += pages
        self.logger.info("%s root listing: %d pages, %d products", self.market.code, pages, len(order))

        # 2. category attribution
        for node in nodes:
            if node.level < 2:
                continue
            offset = 0
            pages = 0
            while True:
                if max_category_pages is not None and pages >= max_category_pages:
                    break
                payload, result = self._get_json(
                    self._listing_url(node.path_ids, page_size, offset),
                    purpose=f"category listing L{node.level}",
                )
                if payload is None:
                    self.report.errors.append(
                        f"category {node.category_path} failed: {result.error or result.status}"
                    )
                    self.report.discovery_complete = False
                    break
                pagination = payload["result"]["pagination"]
                absorb(payload, node)
                total = int(pagination.get("total") or 0)
                if total:
                    # keep the taxonomy counts in sync with the live listing
                    node.product_count = total
                pages += 1
                count = int(pagination.get("count") or 0)
                offset += count or page_size
                if offset >= total or not payload["result"]["items"] or count == 0:
                    break
            self.report.listing_pages += pages

        self.report.products_discovered = len(order)
        limit = max_products if max_products is not None else len(order)
        for key in order[:limit]:
            yield by_depth[key]
        if limit < len(order):
            self.report.notes.append(
                f"detail stage limited to {limit} of {len(order)} discovered products"
            )

    # -- product parsing ----------------------------------------------------
    def parse_product(self, item: CatalogItem) -> ParsedProduct:
        raw = item.payload or {}
        product_id = str(raw.get("productId") or item.product_url_key)
        price_group = str(raw.get("priceGroup") or "")
        gender_name = str(raw.get("genderName") or "")
        prices = raw.get("prices") or {}
        base_price = nm.coerce_decimal(((prices.get("base") or {}).get("value")))
        currency = ((prices.get("base") or {}).get("currency") or {}).get("code", "")

        images = raw.get("images") or {}
        main_image = ""
        main_block = images.get("main") or {}
        if isinstance(main_block, dict):
            for colour_code, entry in main_block.items():
                candidate = (entry or {}).get("image") if isinstance(entry, dict) else None
                if candidate:
                    main_image = candidate
                    break
        if not main_image:
            for entry in images.get("sub") or []:
                if isinstance(entry, dict) and entry.get("image"):
                    main_image = entry["image"]
                    break

        display_ids = [product_id]
        color_names = {
            str(colour.get("displayCode")): nm.clean_text(colour.get("name"))
            for colour in (raw.get("colors") or [])
        }
        color_codes = {
            str(colour.get("displayCode")): str(colour.get("code") or "")
            for colour in (raw.get("colors") or [])
        }
        size_names = {
            str(size.get("displayCode")): nm.clean_text(size.get("name"))
            for size in (raw.get("sizes") or [])
        }
        size_codes = {
            str(size.get("displayCode")): str(size.get("code") or "")
            for size in (raw.get("sizes") or [])
        }
        parsed = ParsedProduct(
            region_code=self.market.code,
            product_url_key=product_id,
            product_name=nm.clean_text(raw.get("name")),
            department=nm.department_from_gender(gender_name),
            category_path=item.category_path or nm.department_from_gender(gender_name),
            category_paths=item.category_paths,
            gender_name=gender_name,
            size_gender=str(raw.get("sizeGender") or ""),
            color_names=color_names,
            color_codes=color_codes,
            size_names=size_names,
            size_codes=size_codes,
            product_url=self.market.product_url(product_id, price_group),
            canonical_url=self.market.product_url(product_id, price_group),
            main_image_url=main_image,
            display_product_ids=display_ids,
            primary_display_product_id=product_id,
            price_group=price_group,
            source_listing_url=item.source_listing_url,
            source_method="api_json",
            source_field_map={
                "catalog": self.market.api_base + "/products",
                "detail": self.market.api_base
                + "/products/{productId}/price-groups/{priceGroup}/l2s",
                "name": "items[].name",
                "department": "items[].genderName",
                "category_path": "aggregations.tree path ids used for listing",
                "price_current": "result.prices[l2Id].promo.value ?? result.prices[l2Id].base.value",
                "price_original": "result.prices[l2Id].base.value",
                "stock_status": "result.stocks[l2Id].statusCode",
                "official_sku": "result.l2s[].l2Id",
                "image": "items[].images.main",
            },
        )
        if base_price is not None:
            parsed.source_field_map["catalog_price"] = f"{currency} {base_price}"
        if item.category_depth:
            parsed.source_field_map["category_depth"] = str(item.category_depth)
        return parsed

    def fetch_variants(self, parsed: ParsedProduct) -> ParsedProduct:
        """Populate the official variant matrix from the ``l2s`` endpoint."""
        url = self._api_url(
            f"products/{parsed.product_url_key}/price-groups/{parsed.price_group}/l2s"
            f"?withPrices=true&withStocks=true&httpFailure=true"
        )
        payload, result = self._get_json(url, purpose="variant matrix")
        if payload is None:
            parsed.notes.append(f"variant matrix unavailable: {result.error or result.status}")
            parsed.parse_status = "partial"
            if getattr(result, "blocked", False):
                parsed.blocked = True
            return parsed

        result_block = payload.get("result") or {}
        l2s = result_block.get("l2s") or []
        stocks = result_block.get("stocks") or {}
        prices = result_block.get("prices") or {}
        if not l2s:
            parsed.notes.append("source returned no l2s entries for this product")
            parsed.parse_status = "partial"
            return parsed

        # colour / size display names come from the catalogue item
        color_names = parsed.color_names
        size_names = parsed.size_names
        currency = self.market.currency_code

        # Products such as trousers expose several PLDs (length/design variants):
        # the same colour+size then appears once per PLD with its own l2Id and
        # stock, so the PLD must be part of the variant key to stay unique.
        pld_codes = {
            str((entry.get("pld") or {}).get("displayCode") or "")
            for entry in l2s
        }
        pld_codes.discard("")
        multiple_plds = len(pld_codes) > 1

        for entry in l2s:
            color = entry.get("color") or {}
            size = entry.get("size") or {}
            pld = entry.get("pld") or {}
            l2_id = str(entry.get("l2Id") or "")
            color_code = str(color.get("displayCode") or "")
            size_code = str(size.get("displayCode") or "")
            pld_code = str(pld.get("displayCode") or "")
            price_block = prices.get(l2_id) or {}
            stock_block = stocks.get(l2_id) or {}
            base = nm.coerce_decimal(((price_block.get("base") or {}).get("value")))
            promo = nm.coerce_decimal(((price_block.get("promo") or {}).get("value")))
            stock_status, stock_note = nm.normalise_stock_status(
                stock_block.get("statusCode"),
                quantity=_as_int(stock_block.get("quantity")),
                sales=entry.get("sales"),
                sales_type=entry.get("salesType"),
                low_stock_threshold=int(self.config.get("low_stock_quantity", 5)),
            )
            variant = VariantPayload(
                color_display_code=color_code,
                color_name=color_names.get(color_code, "") or nm.clean_text(color.get("name")),
                color_code=str(color.get("code") or ""),
                size_display_code=size_code,
                size_label=size_names.get(size_code, "") or nm.clean_text(size.get("name")),
                size_code=str(size.get("code") or ""),
                size_type=nm.size_type_from_label(
                    size_names.get(size_code, ""), parsed.size_gender
                ),
                official_sku=l2_id,
                official_communication_code=str(entry.get("communicationCode") or ""),
                official_l2_id=l2_id,
                pld_display_code=pld_code if multiple_plds else "",
                price_current=promo if promo is not None else base,
                price_original=base,
                price_sale=promo,
                availability_note=stock_note,
                stock_status=stock_status,
                stock_quantity=_as_int(stock_block.get("quantity")),
                sales_type=str(entry.get("salesType") or ""),
                source_fields={
                    "price": "result.prices[l2Id]",
                    "stock": "result.stocks[l2Id]",
                    "l2": "result.l2s[]",
                    "pld": "result.l2s[].pld.displayCode" if multiple_plds else "",
                },
            )
            variant.price_text = nm.format_price_text(
                variant.price_current, currency, self.market.currency_symbol
            )
            variant.is_purchasable = _purchasable(stock_status, entry.get("sales"))
            if entry.get("sales") is False:
                variant.availability_note = (
                    variant.availability_note + "; " if variant.availability_note else ""
                ) + "source reports sales=false"
            parsed.variants.append(variant)

        parsed.source_field_map.pop("_colors", None)
        parsed.source_field_map.pop("_sizes", None)
        if not parsed.variants:
            parsed.parse_status = "failed"
        return parsed


def _slugify(name: str) -> str:
    text = (name or "").strip().lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


def _as_int(value: Any) -> int | None:
    try:
        if value is None or isinstance(value, bool):
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _purchasable(stock_status: str, sales: Any) -> bool | None:
    """Only claim purchasability on explicit evidence."""
    if sales is False:
        return False
    if stock_status in ("in_stock", "low_stock"):
        return True
    if stock_status in ("out_of_stock", "not_listed"):
        return False
    return None
