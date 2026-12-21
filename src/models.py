"""Data models for the four-market catalogue.

The canonical field list in :data:`VARIANT_COLUMNS` is the single contract shared
by the SQLite store, the Excel workbook and the web data files.  Adding or
reordering columns here updates all three outputs at once.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

# --- controlled vocabularies -------------------------------------------------

STOCK_STATUSES = (
    "in_stock",
    "out_of_stock",
    "low_stock",
    "preorder",
    "not_listed",
    "unknown",
)

PARSE_STATUSES = ("ok", "partial", "failed", "needs_review")

SOURCE_METHODS = ("api_json", "embedded_json", "html", "playwright_dom")


def utc_now_iso() -> str:
    """Current UTC timestamp in ISO-8601 with a ``Z`` suffix (seconds precision)."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# --- market configuration ----------------------------------------------------


@dataclass(slots=True)
class Market:
    """One sales market (UK / AU / US / CN)."""

    code: str
    name: str
    adapter: str
    site_origin: str
    home_url: str
    market_path: str
    language: str
    locale: str
    currency_code: str
    currency_symbol: str = ""
    robots_url: str = ""
    api_base: str = ""
    client_id: str = ""
    client_version: str = ""
    product_url_template: str = ""
    variant_url_template: str = ""
    category_seeds: list[str] = field(default_factory=list)
    sitemaps: list[str] = field(default_factory=list)
    sample_products: list[str] = field(default_factory=list)
    timezone_note: str = ""
    #: When False the operator has explicitly overridden this market's robots.txt
    #: policy. The override is logged and reported; it never bypasses auth.
    respect_robots: bool = True
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def is_global(self) -> bool:
        return self.adapter == "uniqlo_global"

    def product_url(
        self,
        product_url_key: str = "",
        price_group: str = "",
        cn_product_code: str = "",
    ) -> str:
        if not self.product_url_template:
            return self.home_url
        return self.product_url_template.format(
            product_url_key=product_url_key,
            price_group=price_group,
            cn_product_code=cn_product_code,
        )

    def variant_url(self, product_url_key: str, price_group: str, color: str, size: str) -> str:
        if not self.variant_url_template:
            return ""
        return self.variant_url_template.format(
            product_url_key=product_url_key,
            price_group=price_group,
            color_display_code=color,
            size_display_code=size,
        )


# --- canonical variant record ------------------------------------------------

#: Excel / SQLite / web column order for the ``变体明细`` sheet.
VARIANT_COLUMNS: tuple[str, ...] = (
    "variant_key",
    "region_code",
    "region_name",
    "site_origin",
    "locale",
    "currency_code",
    "category_path",
    "category_paths",
    "department",
    "product_name",
    "product_url_key",
    "primary_display_product_id",
    "display_product_ids",
    "cn_product_code",
    "official_sku",
    "color_name",
    "color_display_code",
    "size_label",
    "size_display_code",
    "price_current",
    "price_original",
    "price_sale",
    "lowest_price_30d",
    "price_text",
    "discount_percent",
    "is_listed",
    "stock_status",
    "is_purchasable",
    "availability_note",
    "product_url",
    "variant_url",
    "source_listing_url",
    "canonical_url",
    "main_image_url",
    "captured_at_utc",
    "source_method",
    "source_field_map",
    "parse_status",
    "missing_fields",
    # --- documented extension fields (do not disturb the block above) --------
    "official_communication_code",
    "official_l2_id",
    "size_type",
    "gender_name",
    "class_name",
    "category_name",
    "subcategory_name",
    "stock_quantity",
    "material",
    "product_description",
    "image_urls",
    "product_first_seen_utc",
    "cn_variant_code",
    "last_run_id",
    "pld_display_code",
)

#: Columns written to Excel as text cells (leading zeros must survive).
TEXT_COLUMNS: frozenset[str] = frozenset(
    {
        "variant_key",
        "region_code",
        "region_name",
        "site_origin",
        "locale",
        "currency_code",
        "category_path",
        "category_paths",
        "department",
        "product_url_key",
        "primary_display_product_id",
        "display_product_ids",
        "cn_product_code",
        "official_sku",
        "official_communication_code",
        "official_l2_id",
        "color_name",
        "color_display_code",
        "size_label",
        "size_display_code",
        "price_text",
        "availability_note",
        "product_url",
        "variant_url",
        "source_listing_url",
        "canonical_url",
        "main_image_url",
        "captured_at_utc",
        "source_method",
        "source_field_map",
        "parse_status",
        "missing_fields",
        "size_type",
        "gender_name",
        "class_name",
        "category_name",
        "subcategory_name",
        "material",
        "product_description",
        "image_urls",
        "product_first_seen_utc",
        "cn_variant_code",
        "last_run_id",
        "pld_display_code",
        "stock_status",
    }
)

#: Columns exported as numeric cells.
NUMERIC_COLUMNS: frozenset[str] = frozenset(
    {
        "price_current",
        "price_original",
        "price_sale",
        "lowest_price_30d",
        "discount_percent",
        "stock_quantity",
    }
)

PRICE_COLUMNS = ("price_current", "price_original", "price_sale", "lowest_price_30d")


@dataclass(slots=True)
class VariantRecord:
    """A single market x product x colour x size row."""

    values: dict[str, Any]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VariantRecord":
        return cls({key: data.get(key) for key in VARIANT_COLUMNS})

    def as_row(self) -> tuple:
        return tuple(self.values.get(key) for key in VARIANT_COLUMNS)

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def set(self, key: str, value: Any) -> None:
        if key not in VARIANT_COLUMNS:
            raise KeyError(f"unknown variant column: {key}")
        self.values[key] = value


# --- product summary ---------------------------------------------------------

PRODUCT_COLUMNS: tuple[str, ...] = (
    "region_code",
    "region_name",
    "currency_code",
    "department",
    "category_path",
    "category_paths",
    "product_name",
    "product_url_key",
    "primary_display_product_id",
    "display_product_ids",
    "cn_product_code",
    "product_url",
    "source_listing_url",
    "main_image_url",
    "color_count",
    "size_count",
    "variant_count",
    "listed_variant_count",
    "price_min_current",
    "price_max_current",
    "purchasable_variant_count",
    "out_of_stock_variant_count",
    "unknown_stock_variant_count",
    "low_stock_variant_count",
    "first_seen_utc",
    "last_captured_utc",
    "parse_status",
    "product_key",
)

PRODUCT_TEXT_COLUMNS: frozenset[str] = frozenset(
    {
        "region_code",
        "region_name",
        "currency_code",
        "department",
        "category_path",
        "category_paths",
        "product_name",
        "product_url_key",
        "primary_display_product_id",
        "display_product_ids",
        "cn_product_code",
        "product_url",
        "source_listing_url",
        "main_image_url",
        "first_seen_utc",
        "last_captured_utc",
        "parse_status",
        "product_key",
    }
)

PRODUCT_NUMERIC_COLUMNS: frozenset[str] = frozenset(
    {
        "color_count",
        "size_count",
        "variant_count",
        "listed_variant_count",
        "price_min_current",
        "price_max_current",
        "purchasable_variant_count",
        "out_of_stock_variant_count",
        "unknown_stock_variant_count",
        "low_stock_variant_count",
    }
)


@dataclass(slots=True)
class ProductRecord:
    values: dict[str, Any]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProductRecord":
        return cls({key: data.get(key) for key in PRODUCT_COLUMNS})

    def as_row(self) -> tuple:
        return tuple(self.values.get(key) for key in PRODUCT_COLUMNS)


# --- crawl log ---------------------------------------------------------------

LOG_COLUMNS: tuple[str, ...] = (
    "run_id",
    "region_code",
    "task_type",
    "target_url",
    "endpoint_purpose",
    "http_status",
    "started_at_utc",
    "finished_at_utc",
    "duration_seconds",
    "category_pages",
    "products_discovered",
    "products_ok",
    "products_partial",
    "products_failed",
    "variants_written",
    "retry_count",
    "failure_type",
    "error_message",
    "recon_status",
    "data_coverage_note",
    "program_version",
    "config_version",
)

LOG_TEXT_COLUMNS: frozenset[str] = frozenset(
    {
        "run_id",
        "region_code",
        "task_type",
        "target_url",
        "endpoint_purpose",
        "started_at_utc",
        "finished_at_utc",
        "failure_type",
        "error_message",
        "recon_status",
        "data_coverage_note",
        "program_version",
        "config_version",
    }
)

LOG_NUMERIC_COLUMNS: frozenset[str] = frozenset(
    {
        "http_status",
        "duration_seconds",
        "category_pages",
        "products_discovered",
        "products_ok",
        "products_partial",
        "products_failed",
        "variants_written",
        "retry_count",
    }
)


@dataclass(slots=True)
class LogEntry:
    values: dict[str, Any]

    @classmethod
    def build(cls, **kwargs: Any) -> "LogEntry":
        payload = {key: kwargs.get(key) for key in LOG_COLUMNS}
        return cls(payload)

    def as_row(self) -> tuple:
        return tuple(self.values.get(key) for key in LOG_COLUMNS)


@dataclass(slots=True)
class DiscoveredProduct:
    """A product URL found while walking a category listing."""

    region_code: str
    product_url_key: str
    product_url: str
    source_listing_url: str
    category_path: str = ""
    department: str = ""
    category_depth: int = 0
    cn_product_code: str = ""

    @property
    def dedupe_key(self) -> str:
        return f"{self.region_code}|{self.product_url_key or self.cn_product_code}"


@dataclass(slots=True)
class CategoryNode:
    """A node of the discovered taxonomy tree."""

    region_code: str
    level: int
    node_id: str
    name: str
    parent_id: str | None = None
    path_ids: tuple[str, ...] = ()
    path_names: tuple[str, ...] = ()
    listing_url: str = ""
    product_count: int = 0

    @property
    def node_key(self) -> str:
        return "|".join(self.path_ids)

    @property
    def category_path(self) -> str:
        return " > ".join(name for name in self.path_names if name)


def columns_for(columns: Iterable[str]) -> tuple[str, ...]:
    return tuple(columns)
