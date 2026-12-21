"""Adapter interface shared by the global-site and China adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator

from ..models import CategoryNode, DiscoveredProduct, Market


@dataclass(slots=True)
class VariantPayload:
    """One colour/size variant exactly as returned by the data source."""

    color_display_code: str | None = None
    color_name: str = ""
    color_code: str = ""
    size_display_code: str | None = None
    size_label: str = ""
    size_code: str = ""
    size_type: str = ""
    #: only set when the product exposes several PLDs (length/design variants)
    pld_display_code: str = ""
    official_sku: str = ""
    official_communication_code: str = ""
    official_l2_id: str = ""
    price_current: float | None = None
    price_original: float | None = None
    price_sale: float | None = None
    lowest_price_30d: float | None = None
    price_text: str = ""
    stock_status: str = "unknown"
    stock_quantity: int | None = None
    is_purchasable: bool | None = None
    availability_note: str = ""
    sales_type: str = ""
    source_fields: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class ParsedProduct:
    """Fully parsed product ready to be normalised into rows."""

    region_code: str
    product_url_key: str = ""
    cn_product_code: str = ""
    product_name: str = ""
    department: str = ""
    category_path: str = ""
    #: every category page the product was seen on (a product can be listed under
    #: several categories); ``category_path`` keeps the most specific one
    category_paths: list[str] = field(default_factory=list)
    gender_name: str = ""
    class_name: str = ""
    category_name: str = ""
    subcategory_name: str = ""
    product_url: str = ""
    canonical_url: str = ""
    main_image_url: str = ""
    display_product_ids: list[str] = field(default_factory=list)
    primary_display_product_id: str = ""
    material: str = ""
    description: str = ""
    image_urls: list[str] = field(default_factory=list)
    price_group: str = ""
    size_gender: str = ""
    color_names: dict[str, str] = field(default_factory=dict)
    color_codes: dict[str, str] = field(default_factory=dict)
    size_names: dict[str, str] = field(default_factory=dict)
    size_codes: dict[str, str] = field(default_factory=dict)
    source_listing_url: str = ""
    source_method: str = "api_json"
    source_field_map: dict[str, Any] = field(default_factory=dict)
    variants: list[VariantPayload] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    parse_status: str = "ok"
    #: True when the market actively refused automated access (403/429/451).
    blocked: bool = False


@dataclass(slots=True)
class CatalogItem:
    """A product discovered in a catalogue listing."""

    product_url_key: str
    product_url: str
    source_listing_url: str
    category_path: str = ""
    category_paths: list[str] = field(default_factory=list)
    department: str = ""
    category_depth: int = 0
    payload: dict[str, Any] = field(default_factory=dict)
    cn_product_code: str = ""


@dataclass(slots=True)
class MarketplaceReport:
    """Per-market crawl outcome used for crawl_report.json."""

    region_code: str
    adapter: str
    status: str = "pending"
    robots_status: str = ""
    robots_note: str = ""
    categories_discovered: int = 0
    listing_pages: int = 0
    products_discovered: int = 0
    products_parsed: int = 0
    products_partial: int = 0
    products_failed: int = 0
    variants_written: int = 0
    #: total variants stored for the region after this run (not just this run's writes)
    variants_in_db: int = 0
    #: change tracking for the scheduled updater
    variants_new: int = 0
    variants_updated: int = 0
    variants_unchanged: int = 0
    variants_delisted: int = 0
    reconciled: bool = False
    #: False when paging was truncated or a listing page failed, i.e. the
    #: catalogue was not fully enumerated. Delisting is only judged on a complete walk.
    discovery_complete: bool = True
    price_coverage: float = 0.0
    stock_coverage: float = 0.0
    started_at_utc: str = ""
    finished_at_utc: str = ""
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    unverified_fields: list[str] = field(default_factory=list)


class BaseAdapter:
    """Common adapter contract."""

    def __init__(self, market: Market, fetcher, logger, config: dict[str, Any]) -> None:
        self.market = market
        self.fetcher = fetcher
        self.logger = logger
        self.config = config
        self.report = MarketplaceReport(region_code=market.code, adapter=market.adapter)

    # -- discovery ----------------------------------------------------------
    def check_robots(self) -> tuple[bool, str]:
        raise NotImplementedError

    def discover_categories(self, *, max_depth: int = 3) -> list[CategoryNode]:
        raise NotImplementedError

    def iter_catalog(
        self,
        nodes: Iterable[CategoryNode],
        *,
        max_products: int | None = None,
        max_category_pages: int | None = None,
        resume: bool = False,
    ) -> Iterator[CatalogItem]:
        raise NotImplementedError

    # -- detail -------------------------------------------------------------
    def parse_product(self, item: CatalogItem) -> ParsedProduct:
        raise NotImplementedError

    def fetch_variants(self, parsed: ParsedProduct) -> ParsedProduct:
        """Enrich a parsed product with the official variant matrix."""
        return parsed
