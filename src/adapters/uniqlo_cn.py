"""Dedicated adapter for uniqlo.cn (China mainland).

URL schema is its own (``/product-detail.html?productCode=…``); the data comes
from three verified public endpoints, all reachable without login:

* ``GET  https://www.uniqlo.cn/data/products/spu/zh_CN/{productCode}.json``
      product summary + ``rows[]`` = the real colour x size variant matrix
      (``colorNo``/``style``/``size``/``sizeNo``/``omsSkuCode``/``skuId``/``varyPrice``)
* ``GET  https://www.uniqlo.cn/data/products/prodInfo/zh_CN/{productCode}.json``
      list price, stock flags, ``inactive``/``approval`` lifecycle state
* ``POST https://d.uniqlo.cn/p/stock/stock/query/zh_CN``
      body ``{"distribution":"EXPRESS","productCode":…,"type":"DETAIL"}``
      -> ``resp[0].bplSitSkuStocks`` = per-SKU online quantity
* ``POST https://d.uniqlo.cn/p/hmall-sc-service/search/searchWithCategoryCodeAndConditions/zh_CN``
      catalogue pagination for a category (page/pageSize, productSum)
* ``GET  https://www.uniqlo.cn/data/shop_classification_PC.json``
      official category tree

Compliance note — read before running
-------------------------------------
``https://www.uniqlo.cn/robots.txt`` publishes ``User-Agent: * / Disallow: /``
for every crawler that is not an explicitly whitelisted search-engine bot.  This
adapter therefore refuses to crawl unless the market config sets
``respect_robots: false``.  That flag is an explicit, documented operator
override (it is logged, reported in ``crawl_report.json`` and printed at run
time); it does not bypass any authentication, CAPTCHA or account boundary.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Iterator

from .. import normalizer as nm
from ..models import CategoryNode
from .base import BaseAdapter, CatalogItem, ParsedProduct, VariantPayload

CN_LOCALE = "zh_CN"
CN_CLASSIFICATION_URL = "https://www.uniqlo.cn/data/shop_classification_PC.json"
CN_SPU_URL = "https://www.uniqlo.cn/data/products/spu/{locale}/{code}.json"
CN_PRODINFO_URL = "https://www.uniqlo.cn/data/products/prodInfo/{locale}/{code}.json"
CN_IMAGES_URL = "https://www.uniqlo.cn/data/products/{locale}/{code}.json"
CN_STOCK_URL = "https://d.uniqlo.cn/p/stock/stock/query/{locale}"
CN_SEARCH_URL = (
    "https://d.uniqlo.cn/p/hmall-sc-service/search/"
    "searchWithCategoryCodeAndConditions/{locale}"
)
CN_CATEGORY_CODE_RE = re.compile(r"/c/([A-Za-z0-9_\-]+)\.html")
#: The search endpoint caps pageSize at 25 regardless of what is requested.
CN_PAGE_SIZE = 25
#: Per-SKU stock maps inside ``stock/query`` in decreasing precedence.
STOCK_MAP_PRECEDENCE = (
    "expressSkuStocks",
    "skuStocks",
    "realBplStock",
    "bplStocks",
    "bplSitSkuStocks",
)

DEPARTMENT_MAP = {
    "男装": "Men",
    "女装": "Women",
    "童装": "Kids",
    "婴幼儿": "Baby",
    "婴儿": "Baby",
    "男女同款": "Unisex",
    "配件": "Accessories",
}


class UniqloCnAdapter(BaseAdapter):
    """China mainland implementation with an explicit robots policy override."""

    # -- helpers ------------------------------------------------------------
    def _headers(self, content_type: str | None = None) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": self.market.home_url,
            "Origin": self.market.site_origin,
        }
        if content_type:
            headers["Content-Type"] = content_type
        return headers

    def _get_json(self, url: str, purpose: str):
        return self.fetcher.get_json(url, purpose=purpose, headers=self._headers())

    def _post_json(self, url: str, body: dict[str, Any], purpose: str):
        return self.fetcher.post_json(
            url, body, purpose=purpose, headers=self._headers("application/json")
        )

    # -- robots -------------------------------------------------------------
    def check_robots(self) -> tuple[bool, str]:
        if not self.market.respect_robots:
            # Fetch the policy anyway so the report can quote what was overridden.
            rules = self.fetcher.load_robots(self.market.robots_url or self.market.home_url)
            observed = (
                f"robots.txt fetched={rules.fetched} status={rules.status}"
                if rules.fetched
                else f"robots.txt unreachable ({rules.error})"
            )
            self.report.robots_status = "override_active"
            self.report.robots_note = (
                f"OVERRIDE: {observed}; www.uniqlo.cn declares 'User-Agent: * / Disallow: /' "
                "for generic crawlers and collection was forced ON by the operator via "
                "config/markets.yaml (respect_robots: false). The data was obtained against the "
                "site's stated crawling policy; review the site's terms before redistributing. "
                "No login, CAPTCHA or account boundary was bypassed."
            )
            if self.logger:
                self.logger.warning("%s: %s", self.market.code, self.report.robots_note)
            return True, self.report.robots_note

        rules = self.fetcher.load_robots(self.market.robots_url or self.market.home_url)
        self.report.robots_status = f"fetched={rules.fetched} status={rules.status}"
        if not rules.fetched:
            self.report.robots_note = (
                f"robots.txt unreachable ({rules.error}); China collection skipped because the "
                "access policy could not be confirmed"
            )
            return False, self.report.robots_note
        if not rules.allows(self.market.home_url, "uniqlo-crawler"):
            self.report.robots_note = (
                "robots.txt declares 'User-Agent: * / Disallow: /'; set "
                "respect_robots: false for CN to override explicitly"
            )
            return False, self.report.robots_note
        self.report.robots_note = "robots.txt permits crawling"
        return True, self.report.robots_note

    # -- discovery ----------------------------------------------------------
    def discover_categories(self, *, max_depth: int = 2) -> list[CategoryNode]:
        payload, result = self._get_json(CN_CLASSIFICATION_URL, purpose="CN classification tree")
        if payload is None:
            self.report.errors.append(
                f"CN classification unavailable: {result.error or result.status}"
            )
            return []
        groups = payload.get("data") or []
        nodes: list[CategoryNode] = []
        for group in groups:
            title = nm.clean_text(group.get("title"))
            if not title:
                continue
            group_id = str(group.get("pk") or title)
            nodes.append(
                CategoryNode(
                    region_code=self.market.code,
                    level=1,
                    node_id=group_id,
                    name=title,
                    parent_id=None,
                    path_ids=(group_id,),
                    path_names=(title,),
                    listing_url=str(group.get("link") or ""),
                )
            )
            if max_depth < 2:
                continue
            for child in group.get("list") or []:
                link = str(child.get("link") or "")
                match = CN_CATEGORY_CODE_RE.search(link)
                if not match:
                    continue
                code = match.group(1)
                child_title = nm.clean_text(child.get("title")) or code
                nodes.append(
                    CategoryNode(
                        region_code=self.market.code,
                        level=2,
                        node_id=code,
                        name=child_title,
                        parent_id=group_id,
                        path_ids=(group_id, code),
                        path_names=(title, child_title),
                        listing_url=(
                            f"https://www.uniqlo.cn{link}" if link.startswith("/") else link
                        ),
                    )
                )
        self.report.categories_discovered = len(nodes)
        self.report.notes.append(
            f"CN taxonomy: {len(groups)} departments, "
            f"{sum(1 for node in nodes if node.level == 2)} categories from "
            "data/shop_classification_PC.json"
        )
        return nodes

    def _search_page(self, category_code: str, page: int):
        """Return ``(cards, product_sum, breadcrumb)`` for one catalogue page."""
        body = {
            "url": f"/c/{category_code}.html",
            "pageInfo": {"page": page, "pageSize": CN_PAGE_SIZE, "withSideBar": "N"},
            "belongTo": "pc",
            "rank": "overall",
            "priceRange": {"low": 0, "high": 0},
            "color": [],
            "size": [],
            "season": [],
            "material": [],
            "sex": [],
            "categoryFilter": {},
            "identity": [],
            "insiteDescription": "",
            "exist": [],
            "categoryCode": category_code,
            "searchFlag": False,
            "description": "",
        }
        payload, result = self._post_json(
            CN_SEARCH_URL.format(locale=CN_LOCALE), body, purpose="CN category search"
        )
        if payload is None:
            return None, 0, [], result
        cards: list[dict[str, Any]] = []
        total = 0
        breadcrumb: list[dict[str, Any]] = []
        for block in payload.get("resp") or []:
            if isinstance(block, list) and block and isinstance(block[0], dict):
                if block[0].get("productCode"):
                    cards = block
                elif block[0].get("categoryLevel") is not None and block[0].get("categoryCode"):
                    breadcrumb = block
            elif isinstance(block, dict) and "productSum" in block:
                total = int(block.get("productSum") or 0)
        return cards, total, breadcrumb, result

    def iter_catalog(
        self,
        nodes: Iterable[CategoryNode],
        *,
        max_products: int | None = None,
        max_category_pages: int | None = None,
        resume: bool = False,
    ) -> Iterator[CatalogItem]:
        """Walk every category page, then yield products round-robin.

        Discovery is always complete: ``--max-products`` only limits how many
        products are handed to the (expensive) detail stage, and the selection
        interleaves categories so a cap does not silently drop whole departments.
        """
        by_code: dict[str, CatalogItem] = {}
        per_node: dict[str, list[CatalogItem]] = {}
        node_order: list[str] = []
        # Some level-2 categories are linked under a special pseudo parent
        # (e.g. "UNIQLOTOP"), so a node's breadcrumb level-1 code is not always
        # its department. Collect votes per parent and pick by name afterwards.
        dept_votes: dict[str, dict[str, int]] = {}
        dept_names: dict[str, str] = {}
        dept_nodes: dict[str, CategoryNode] = {}

        for node in nodes:
            if node.level == 1:
                dept_nodes[node.node_id] = node

        for node in [item for item in nodes if item.level >= 2]:
            category_code = node.node_id
            node_key = node.node_key
            page = 1
            while True:
                if max_category_pages is not None and page > max_category_pages:
                    self.report.notes.append(
                        f"CN category {node.name} truncated at {page - 1} pages "
                        "(--max-category-pages)"
                    )
                    self.report.discovery_complete = False
                    break
                cards, total, breadcrumb, result = self._search_page(category_code, page)
                if cards is None:
                    self.report.errors.append(
                        f"CN category search failed for {category_code}: "
                        f"{result.error or result.status}"
                    )
                    self.report.discovery_complete = False
                    break
                self.report.listing_pages += 1
                # the breadcrumb carries the level-1 category code (e.g. 1111WOMEN)
                for entry in breadcrumb:
                    if entry.get("categoryLevel") != 1 or not entry.get("categoryCode"):
                        continue
                    code = str(entry["categoryCode"])
                    dept_names[code] = str(entry.get("categoryName") or "")
                    if node.parent_id:
                        votes = dept_votes.setdefault(str(node.parent_id), {})
                        votes[code] = votes.get(code, 0) + 1
                    break
                for card in cards:
                    code = str(card.get("productCode") or "")
                    if not code:
                        continue
                    item = by_code.get(code)
                    if item is None:
                        item = CatalogItem(
                            product_url_key="",
                            cn_product_code=code,
                            product_url=self.market.product_url(cn_product_code=code),
                            source_listing_url=node.listing_url,
                            category_path=node.category_path,
                            category_paths=[node.category_path] if node.category_path else [],
                            department=_department(
                                str(card.get("gender4zhCN") or card.get("sex4zhCN") or ""),
                                node.path_names[0] if node.path_names else "",
                            ),
                            category_depth=node.level,
                            payload=card,
                        )
                        by_code[code] = item
                        if node_key not in per_node:
                            per_node[node_key] = []
                            node_order.append(node_key)
                        per_node[node_key].append(item)
                    else:
                        # the same product appears on several category pages
                        if node.category_path and node.category_path not in item.category_paths:
                            item.category_paths.append(node.category_path)
                        if node.level > item.category_depth:
                            item.category_path = node.category_path
                            item.category_depth = node.level
                            item.source_listing_url = node.listing_url
                node.product_count = total or node.product_count
                if len(cards) < CN_PAGE_SIZE:
                    break
                if total and page * CN_PAGE_SIZE >= total:
                    break
                page += 1

        self.report.products_discovered = len(by_code)

        # department (level 1) counts: query the department code directly.
        # Summing the level-2 counts would over-count, because one product is
        # listed under several categories (e.g. 外套 + AIRism).
        resolved = 0
        for dept_id, node in dept_nodes.items():
            votes = dept_votes.get(dept_id) or {}
            if not votes:
                continue
            chosen = ""
            for code, _count in sorted(votes.items(), key=lambda item: -item[1]):
                name = dept_names.get(code, "")
                if node.name and (node.name in name or name.startswith(node.name)):
                    chosen = code
                    break
            if not chosen:
                self.report.notes.append(
                    f"department count skipped for {node.name}: no level-1 code matched its name"
                )
                continue
            _cards, total, _crumb, result = self._search_page(chosen, 1)
            if total:
                self.report.listing_pages += 1
                node.product_count = total
                resolved += 1
            else:
                self.report.notes.append(
                    f"department count unavailable for {node.name} "
                    f"({chosen}): {result.error or result.status}"
                )
        if resolved:
            self.report.notes.append(
                f"CN department counts resolved from {resolved} department-level catalogue "
                "queries (not summed from level-2 categories)"
            )

        limit = max_products if max_products is not None else len(by_code)
        if limit < len(by_code):
            self.report.notes.append(
                f"CN detail stage limited to {limit} of {len(by_code)} discovered products "
                "(--max-products); selection is interleaved across categories"
            )
        yield from _round_robin(per_node, node_order, limit)

    # -- product ------------------------------------------------------------
    def parse_product(self, item: CatalogItem) -> ParsedProduct:
        code = item.cn_product_code
        card = item.payload or {}
        name = nm.clean_text(
            card.get("name4zhCN") or card.get("name") or card.get("productName")
        )
        main_pic = str(card.get("mainPic") or "")
        image_url = f"https://www.uniqlo.cn{main_pic}" if main_pic.startswith("/") else main_pic
        parsed = ParsedProduct(
            region_code=self.market.code,
            cn_product_code=code,
            product_name=name,
            department=item.department
            or _department(str(card.get("gender4zhCN") or card.get("sex4zhCN") or ""), ""),
            category_path=item.category_path,
            category_paths=item.category_paths,
            product_url=self.market.product_url(cn_product_code=code),
            canonical_url=self.market.product_url(cn_product_code=code),
            main_image_url=image_url,
            display_product_ids=[code],
            primary_display_product_id=code,
            source_listing_url=item.source_listing_url,
            source_method="api_json",
            source_field_map={
                "catalog": CN_SEARCH_URL.format(locale=CN_LOCALE),
                "detail": CN_SPU_URL.format(locale=CN_LOCALE, code="{cn_product_code}"),
                "stock": CN_STOCK_URL.format(locale=CN_LOCALE),
                "product_name": "spu.summary.name / search card name4zhCN",
                "variants": "spu.rows[] (colorNo, style, size, sizeNo, omsSkuCode, varyPrice)",
                "stock_status": "stock.query resp[0].bplSitSkuStocks[productId]",
                "official_sku": "spu.rows[].omsSkuCode",
                "official_l2_id": "spu.rows[].skuId",
                "price_current": "spu.rows[].varyPrice",
                "price_original": "spu.summary.originPrice",
            },
        )
        price = nm.coerce_decimal(card.get("minPrice") or card.get("originPrice"))
        if price is not None:
            parsed.source_field_map["card_price"] = f"CNY {price}"
        return parsed

    def fetch_variants(self, parsed: ParsedProduct) -> ParsedProduct:
        code = parsed.cn_product_code
        spu, result = self._get_json(
            CN_SPU_URL.format(locale=CN_LOCALE, code=code), purpose="CN product spu"
        )
        if spu is None:
            parsed.notes.append(f"spu unavailable: {result.error or result.status}")
            parsed.parse_status = "partial"
            parsed.blocked = bool(getattr(result, "blocked", False))
            return parsed

        summary = spu.get("summary") or {}
        rows = spu.get("rows") or []
        parsed.product_name = nm.clean_text(summary.get("name")) or parsed.product_name
        parsed.department = _department(str(summary.get("sex") or ""), parsed.department)
        parsed.material = nm.clean_text(summary.get("material"), max_length=2000)
        parsed.description = nm.clean_text(
            (spu.get("desc") or {}).get("instruction") or "", max_length=4000
        )
        origin_price = nm.coerce_decimal(summary.get("originPrice"))
        if not rows:
            parsed.notes.append("spu contained no variant rows")
            parsed.parse_status = "partial"
            return parsed

        stocks, stock_note, stock_map = self._fetch_stock(code)
        if stock_note:
            parsed.notes.append(stock_note)
        if stock_map:
            parsed.source_field_map["stock_maps"] = stock_map

        seen_combos: set[tuple[str, str]] = set()
        for row in rows:
            color_no = str(row.get("colorNo") or "")
            size_no = str(row.get("sizeNo") or "")
            product_id = str(row.get("productId") or "")
            display_color = _color_display_code(color_no, row)
            display_size = _size_display_code(size_no)
            combo = (display_color, display_size)
            if combo in seen_combos:
                # would collapse two source rows into one variant key
                parsed.notes.append(
                    f"duplicate colour/size combination skipped: {display_color}/{display_size}"
                )
                continue
            seen_combos.add(combo)
            quantity = stocks.get(product_id)
            status, note = nm.normalise_stock_status(
                None,
                quantity=quantity,
                sales=str(row.get("enabledFlag") or "Y").upper() != "N",
                low_stock_threshold=int(self.config.get("low_stock_quantity", 5)),
            )
            if quantity is None:
                status = "unknown"
                note = "per-SKU quantity not returned for this variant"
            price = nm.coerce_decimal(row.get("varyPrice"))
            parsed.variants.append(
                VariantPayload(
                    color_display_code=display_color,
                    color_name=nm.clean_text(row.get("style")),
                    color_code=color_no,
                    size_display_code=display_size,
                    size_label=nm.clean_text(row.get("sizeText") or row.get("size")),
                    size_code=size_no,
                    size_type=_cn_size_type(str(row.get("sizeText") or row.get("size"))),
                    official_sku=str(row.get("omsSkuCode") or ""),
                    official_communication_code=product_id,
                    official_l2_id=str(row.get("skuId") or ""),
                    price_current=price,
                    price_original=origin_price,
                    price_sale=(
                        price if origin_price is not None and price is not None
                        and price < origin_price else None
                    ),
                    price_text=nm.format_price_text(price, self.market.currency_code),
                    stock_status=status,
                    stock_quantity=quantity,
                    is_purchasable=(
                        status in ("in_stock", "low_stock") if quantity is not None else None
                    ),
                    availability_note=note,
                    source_fields={
                        "variant": "spu.rows[]",
                        "stock": "stock/query bplSitSkuStocks",
                        "price": "spu.rows[].varyPrice",
                    },
                )
            )

        if not parsed.variants:
            parsed.parse_status = "failed"
        return parsed

    def _fetch_stock(self, code: str) -> tuple[dict[str, int], str, str]:
        """Return ``({productId: quantity}, note, source_map)`` from the stock service.

        The response carries several per-SKU maps; the express map matches the
        ``distribution`` we request and covers every variant, so it wins, then the
        aggregate maps fill any gap.
        """
        body = {"distribution": "EXPRESS", "productCode": code, "type": "DETAIL"}
        payload, result = self._post_json(
            CN_STOCK_URL.format(locale=CN_LOCALE), body, purpose="CN per-SKU stock"
        )
        if payload is None:
            return {}, f"stock query unavailable: {result.error or result.status}", ""
        quantities: dict[str, int] = {}
        used: list[str] = []
        for block in payload.get("resp") or []:
            if not isinstance(block, dict):
                continue
            for map_name in STOCK_MAP_PRECEDENCE:
                values = block.get(map_name)
                if not isinstance(values, dict):
                    continue
                added = False
                for key, value in values.items():
                    if str(key) in quantities:
                        continue
                    try:
                        quantities[str(key)] = int(value)
                        added = True
                    except (TypeError, ValueError):
                        continue
                if added:
                    used.append(map_name)
        if not quantities:
            return {}, "stock query returned no per-SKU quantities", ""
        return quantities, "", "+".join(dict.fromkeys(used))


def _round_robin(
    per_node: dict[str, list[CatalogItem]], node_order: list[str], limit: int
) -> Iterator[CatalogItem]:
    """Yield products category by category, one per category per round."""
    seen: set[str] = set()
    emitted = 0
    cursor = {key: 0 for key in node_order}
    while emitted < limit:
        progressed = False
        for key in node_order:
            items = per_node.get(key) or []
            index = cursor[key]
            while index < len(items) and items[index].cn_product_code in seen:
                index += 1
            cursor[key] = index
            if index >= len(items):
                continue
            item = items[index]
            cursor[key] = index + 1
            if item.cn_product_code in seen:
                continue
            seen.add(item.cn_product_code)
            progressed = True
            emitted += 1
            yield item
            if emitted >= limit:
                return
        if not progressed:
            return


def _department(sex_text: str, fallback: str) -> str:
    text = (sex_text or "").replace(" ", "")
    for token in text.replace("／", "/").split("/"):
        mapped = DEPARTMENT_MAP.get(token.strip())
        if mapped:
            return mapped
    for token, mapped in DEPARTMENT_MAP.items():
        if token in text:
            return mapped
    return fallback


def _color_display_code(color_no: str, row: dict[str, Any]) -> str:
    """``COL09`` -> ``09``.

    The colour number inside ``styleText`` (``484610/09黑色``) belongs to the
    *style*, and one CN product can group several styles (``484610`` / ``487318``)
    whose colour numbers overlap.  Using it would make two different colours
    collapse into one variant key, so the colour's own code is used instead -
    it is unique within the product.
    """
    if color_no.upper().startswith("COL"):
        return color_no[3:]
    return color_no


def _size_display_code(size_no: str) -> str:
    """``SMA002`` -> ``002``; ``KAG110`` -> ``110``."""
    if re.match(r"^[A-Z]{3}\d", size_no):
        return size_no[3:]
    return size_no


def _cn_size_type(label: str) -> str:
    text = (label or "").strip()
    lowered = text.lower().replace("cm", "").strip()
    if re.fullmatch(r"\d{2,3}", lowered):
        return "kids_cm" if len(lowered) == 3 else "numeric"
    if re.search(r"(岁|个月|月)", text):
        return "kids_age"
    if re.search(r"\d+\s*/\s*\d+", text):
        return "kids_age"
    return "adult" if text else ""
