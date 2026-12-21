"""Category discovery, pagination and product-URL de-duplication.

The heavy lifting lives in the market adapters; this module owns the orchestration
that is shared by every market: adapter factory, robots gate, category walk,
product de-duplication and the crawl-log records for the discovery phase.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Iterator

from .adapters.base import BaseAdapter, CatalogItem
from .adapters.uniqlo_cn import UniqloCnAdapter
from .adapters.uniqlo_global import UniqloGlobalAdapter
from .models import CategoryNode, LogEntry, Market, utc_now_iso
from .utils.logging_config import get_logger

ADAPTERS = {
    "uniqlo_global": UniqloGlobalAdapter,
    "uniqlo_cn": UniqloCnAdapter,
}


def build_adapter(market: Market, fetcher, config: dict[str, Any]) -> BaseAdapter:
    adapter_cls = ADAPTERS.get(market.adapter)
    if adapter_cls is None:
        raise ValueError(f"unsupported adapter {market.adapter!r} for market {market.code}")
    return adapter_cls(market, fetcher, get_logger(f"adapter.{market.code}"), config)


@dataclass(slots=True)
class DiscoveryOutcome:
    market: Market
    allowed: bool
    robots_note: str
    categories: list[CategoryNode] = field(default_factory=list)
    products: list[CatalogItem] = field(default_factory=list)
    log_entries: list[LogEntry] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class CatalogDiscovery:
    """Runs the discovery phase for a single market."""

    def __init__(
        self,
        adapter: BaseAdapter,
        *,
        run_id: str,
        program_version: str,
        config_version: str,
        max_category_pages: int | None = None,
        max_products: int | None = None,
        resume: bool = False,
        category_depth: int = 2,
    ) -> None:
        self.adapter = adapter
        self.market = adapter.market
        self.run_id = run_id
        self.program_version = program_version
        self.config_version = config_version
        self.max_category_pages = max_category_pages
        self.max_products = max_products
        self.resume = resume
        self.category_depth = category_depth
        self.logger = get_logger(f"discovery.{self.market.code}")

    def run(self) -> DiscoveryOutcome:
        started = utc_now_iso()
        clock = time.monotonic()
        allowed, robots_note = self.adapter.check_robots()
        outcome = DiscoveryOutcome(
            market=self.market,
            allowed=allowed,
            robots_note=robots_note,
        )

        if not allowed:
            outcome.log_entries.append(
                self._log(
                    task_type="robots_check",
                    target_url=self.market.robots_url or self.market.home_url,
                    endpoint_purpose="access policy",
                    started=started,
                    clock=clock,
                    http_status=200,
                    recon_status="blocked_by_policy",
                    coverage_note=robots_note,
                )
            )
            self.logger.warning("%s: %s", self.market.code, robots_note)
            return outcome

        # ---- categories ---------------------------------------------------
        cat_started = utc_now_iso()
        cat_clock = time.monotonic()
        outcome.categories = self.adapter.discover_categories(max_depth=self.category_depth)
        outcome.log_entries.append(
            self._log(
                task_type="category_discovery",
                target_url=self.market.api_base or self.market.home_url,
                endpoint_purpose="catalogue taxonomy",
                started=cat_started,
                clock=cat_clock,
                category_pages=len(outcome.categories),
                recon_status="verified" if outcome.categories else "unverified",
                coverage_note=(
                    f"{len(outcome.categories)} taxonomy nodes discovered from the "
                    "catalogue API aggregations tree"
                    if outcome.categories
                    else "no taxonomy nodes discovered"
                ),
            )
        )

        # ---- products -----------------------------------------------------
        list_started = utc_now_iso()
        list_clock = time.monotonic()
        products: dict[str, CatalogItem] = {}
        for item in self.adapter.iter_catalog(
            outcome.categories,
            max_products=self.max_products,
            max_category_pages=self.max_category_pages,
            resume=self.resume,
        ):
            key = item.product_url_key or item.cn_product_code
            if key and key not in products:
                products[key] = item
        outcome.products = list(products.values())
        outcome.log_entries.append(
            self._log(
                task_type="catalogue_listing",
                target_url=f"{self.market.api_base}/products" if self.market.api_base else self.market.home_url,
                endpoint_purpose="catalogue pagination",
                started=list_started,
                clock=list_clock,
                category_pages=self.adapter.report.listing_pages,
                products_discovered=(
                    self.adapter.report.products_discovered or len(outcome.products)
                ),
                recon_status="verified" if outcome.products else "unverified",
                coverage_note=(
                    f"{self.adapter.report.products_discovered or len(outcome.products)} unique "
                    f"products discovered across {self.adapter.report.listing_pages} listing pages; "
                    f"{len(outcome.products)} scheduled for detail parsing"
                ),
            )
        )
        outcome.notes.extend(self.adapter.report.notes)
        outcome.errors.extend(self.adapter.report.errors)
        return outcome

    # -- helpers ------------------------------------------------------------
    def _log(
        self,
        *,
        task_type: str,
        target_url: str,
        endpoint_purpose: str,
        started: str,
        clock: float,
        http_status: int | None = None,
        category_pages: int = 0,
        products_discovered: int = 0,
        products_ok: int = 0,
        products_partial: int = 0,
        products_failed: int = 0,
        variants_written: int = 0,
        retry_count: int = 0,
        failure_type: str = "",
        error_message: str = "",
        recon_status: str = "",
        coverage_note: str = "",
    ) -> LogEntry:
        return LogEntry.build(
            run_id=self.run_id,
            region_code=self.market.code,
            task_type=task_type,
            target_url=target_url,
            endpoint_purpose=endpoint_purpose,
            http_status=http_status,
            started_at_utc=started,
            finished_at_utc=utc_now_iso(),
            duration_seconds=round(time.monotonic() - clock, 2),
            category_pages=category_pages,
            products_discovered=products_discovered,
            products_ok=products_ok,
            products_partial=products_partial,
            products_failed=products_failed,
            variants_written=variants_written,
            retry_count=retry_count,
            failure_type=failure_type,
            error_message=error_message[:500],
            recon_status=recon_status,
            data_coverage_note=coverage_note[:500],
            program_version=self.program_version,
            config_version=self.config_version,
        )


def iter_unique(items: Iterator[CatalogItem]) -> Iterator[CatalogItem]:
    """Yield items de-duplicated by product key, preserving discovery order."""
    seen: set[str] = set()
    for item in items:
        key = item.product_url_key or item.cn_product_code
        if not key or key in seen:
            continue
        seen.add(key)
        yield item
