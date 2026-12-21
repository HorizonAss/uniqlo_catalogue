"""Command line entry point.

    python -m src.main --markets UK,AU,US,CN --output-dir output --build-web

The pipeline mirrors README section 4:

    markets.yaml -> discovery -> product detail -> normalise -> SQLite
                 -> Excel workbook -> web catalogue (manifest driven)
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__
from . import normalizer as nm
from .adapters.base import CatalogItem, MarketplaceReport, ParsedProduct
from .builder import build_product_record, build_variant_records
from .config import ConfigError, load_config, markets_from_config
from .discovery import CatalogDiscovery, build_adapter
from .fetcher import Fetcher, FetchSettings
from .models import LogEntry, Market, utc_now_iso
from .storage import Store
from .utils.logging_config import configure_logging, get_logger
from .utils.urls import parse_product_url

DEFAULT_MARKETS = "UK,AU,US,CN"


@dataclass(slots=True)
class RunResult:
    run_id: str
    started_at_utc: str
    markets: dict[str, MarketplaceReport] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    policy_overrides: list[str] = field(default_factory=list)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="uniqlo-crawler",
        description="Collect the current UNIQLO catalogue for UK/AU/US/CN into "
        "SQLite, Excel and a static web catalogue.",
    )
    parser.add_argument("--markets", default=DEFAULT_MARKETS,
                        help=f"comma separated market codes (default: {DEFAULT_MARKETS})")
    parser.add_argument("--config", default="config/markets.yaml", help="path to markets.yaml")
    parser.add_argument("--output-dir", default="output", help="output directory")
    parser.add_argument("--output", default=None, help="explicit xlsx path")
    parser.add_argument("--build-web", dest="build_web", action="store_true", default=True,
                        help="build the web catalogue (default: on)")
    parser.add_argument("--no-web", dest="build_web", action="store_false",
                        help="skip the web catalogue")
    parser.add_argument("--portable-bundle", action="store_true",
                        help="also build a file:// friendly copy of the site and zip it "
                             "(double-click index.html, no server needed)")
    parser.add_argument("--update", action="store_true",
                        help="incremental update: record run history, log price/stock changes and "
                             "mark variants missing from a *fully crawled* market as not_listed")
    parser.add_argument("--web-only", action="store_true",
                        help="skip crawling: rebuild Excel / web / portable bundle from the "
                             "existing database (useful after a generator fix)")
    parser.add_argument("--max-category-pages", type=int, default=None,
                        help="debug: at most N listing pages per category")
    parser.add_argument("--max-products", type=int, default=None,
                        help="debug: at most N products per market")
    parser.add_argument("--refresh-cache", action="store_true", help="ignore cached responses")
    parser.add_argument("--resume", action="store_true", help="skip products already stored")
    parser.add_argument("--no-browser", action="store_true",
                        help="disable the Playwright fallback (diagnostics only)")
    parser.add_argument("--snapshot", action="store_true", help="also store a dated snapshot")
    parser.add_argument("--log-level", default="INFO", help="logging level")
    parser.add_argument("--min-interval", type=float, default=None,
                        help="override the per-host request interval in seconds")
    parser.add_argument("--page-size", type=int, default=None,
                        help="override the catalogue page size (max 100)")
    parser.add_argument("--category-depth", type=int, default=2,
                        help="taxonomy depth to walk (1-4, default 2: gender > class). "
                             "Depth 3+ multiplies listing requests by the number of classes")
    parser.add_argument("--keep-tasks", action="store_true",
                        help="do not clear previous resume markers")
    parser.add_argument("--no-web-workbook", action="store_true",
                        help="do not copy the xlsx into web/downloads (download button hidden); "
                             "needed when the host caps a single file at 25 MiB")
    parser.add_argument("--skip-thumbnails", action="store_true",
                        help="skip thumbnail probing/downloading (web then shows no images)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    logger = configure_logging(args.log_level, output_dir / "crawl.log")

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        logger.error("%s", exc)
        return 2

    markets = markets_from_config(config)
    selected = [code.strip().upper() for code in args.markets.split(",") if code.strip()]
    unknown = [code for code in selected if code not in markets]
    if unknown:
        logger.error("unknown market codes: %s (available: %s)", unknown, sorted(markets))
        return 2

    defaults = config.get("defaults") or {}
    http_cfg = dict(defaults.get("http") or {})
    if args.min_interval is not None:
        http_cfg["min_interval_seconds"] = args.min_interval
    if args.page_size is not None:
        http_cfg["page_size"] = args.page_size
    cache_cfg = dict(defaults.get("cache") or {})

    run_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{__version__}"
    started_at = utc_now_iso()
    logger.info("run %s starting for markets %s", run_id, ",".join(selected))

    settings = FetchSettings(
        timeout_seconds=float(http_cfg.get("timeout_seconds", 30)),
        max_retries=int(http_cfg.get("max_retries", 3)),
        backoff_base_seconds=float(http_cfg.get("backoff_base_seconds", 1.5)),
        backoff_max_seconds=float(http_cfg.get("backoff_max_seconds", 20)),
        min_interval_seconds=float(http_cfg.get("min_interval_seconds", 0.35)),
        max_response_bytes=int(http_cfg.get("max_response_bytes", 12_000_000)),
        max_request_seconds=float(http_cfg.get("max_request_seconds", 45)),
        cache_enabled=bool(cache_cfg.get("enabled", True)),
        cache_dir=Path(cache_cfg.get("dir", "cache")),
        cache_ttl_seconds=int(cache_cfg.get("ttl_seconds", 86_400)),
        respect_robots=bool(defaults.get("respect_robots", True)),
        refresh_cache=args.refresh_cache,
    )
    fetcher = Fetcher(settings, logger)

    waived: list[str] = []
    for code in selected:
        market = markets[code]
        if not market.respect_robots:
            logger.warning(
                "%s has respect_robots=false in the configuration: its robots.txt policy is "
                "overridden at the operator's request (recorded in crawl_report.json)",
                code,
            )
            waived.extend(
                fetcher.waive_robots(
                    market.home_url, market.site_origin, market.api_base, market.robots_url
                )
            )

    db_path = output_dir / "uniqlo_current_all_markets.sqlite"
    store = Store(db_path, audit_dir=output_dir / "audit")
    if not args.keep_tasks and not args.resume:
        store.clear_tasks()
    store.set_meta("run_id", run_id)
    store.set_meta("config_version", str(config.get("config_version", "0")))
    store.set_meta("program_version", __version__)

    result = RunResult(run_id=run_id, started_at_utc=started_at)
    result.policy_overrides = sorted(set(waived))
    run_mode = "web-only" if args.web_only else ("update" if args.update else "full")
    store.start_run(run_id, mode=run_mode, markets=",".join(selected), started_at=started_at)
    store.set_meta("run_mode", run_mode)
    config_version = str(config.get("config_version", "0"))
    failure_threshold = int(defaults.get("market_failure_threshold", 5))
    low_stock = int(defaults.get("low_stock_quantity", 5))

    try:
        if args.web_only:
            logger.info(
                "web-only mode: rebuilding Excel / web / portable bundle from %s", db_path
            )
            counts = store.variant_counts_by_region()
            for code in selected:
                report = MarketplaceReport(
                    region_code=code,
                    adapter=markets[code].adapter,
                    status="rebuilt_from_db",
                    variants_written=0,
                )
                report.notes.append(
                    "artefacts rebuilt from the existing database; no network crawl was performed"
                )
                result.markets[code] = report
                _finalise_coverage(report, store, markets[code])
            selected = list(selected)
        for code in ([] if args.web_only else selected):
            market = markets[code]
            try:
                report = run_market(
                    market=market,
                    config=config,
                    fetcher=fetcher,
                    store=store,
                    run_id=run_id,
                    config_version=config_version,
                    low_stock=low_stock,
                    max_products=args.max_products,
                    max_category_pages=args.max_category_pages,
                    resume=args.resume,
                    category_depth=args.category_depth,
                    failure_threshold=failure_threshold,
                    update_mode=args.update,
                    logger=logger,
                )
            except Exception as exc:  # noqa: BLE001 - one market must not kill the run
                logger.error("%s failed unexpectedly: %s", code, exc)
                logger.debug("%s", traceback.format_exc())
                report = MarketplaceReport(
                    region_code=code,
                    adapter=market.adapter,
                    status="failed",
                    errors=[f"{type(exc).__name__}: {exc}"],
                )
                result.failures.append(f"{code}: {exc}")
            report.finished_at_utc = utc_now_iso()
            result.markets[code] = report

            store.add_log(
                LogEntry.build(
                    run_id=run_id,
                    region_code=code,
                    task_type="market_summary",
                    target_url=market.home_url,
                    endpoint_purpose="market run",
                    http_status=None,
                    started_at_utc=report.started_at_utc,
                    finished_at_utc=report.finished_at_utc,
                    duration_seconds=_duration(report.started_at_utc, report.finished_at_utc),
                    category_pages=report.listing_pages,
                    products_discovered=report.products_discovered,
                    products_ok=report.products_parsed,
                    products_partial=report.products_partial,
                    products_failed=report.products_failed,
                    variants_written=report.variants_in_db or report.variants_written,
                    retry_count=None,
                    failure_type="", 
                    error_message="; ".join(report.errors[:5])[:500],
                    recon_status=report.status,
                    data_coverage_note="; ".join(report.notes[:5])[:500],
                    program_version=__version__,
                    config_version=config_version,
                )
            )
            logger.info(
                "%s done: status=%s variants=%d products=%d",
                code,
                report.status,
                report.variants_written,
                report.products_discovered,
            )
    finally:
        fetcher.close()

    # ---- artefacts --------------------------------------------------------
    summary: dict[str, Any] = {}
    xlsx_path = Path(args.output) if args.output else output_dir / "uniqlo_current_all_markets.xlsx"
    try:
        from .workbook import write_workbook

        summary["excel"] = write_workbook(store, xlsx_path)
        logger.info("workbook written to %s (%s rows)", xlsx_path, summary["excel"]["variants"])
    except Exception as exc:  # noqa: BLE001
        logger.error("workbook generation failed: %s", exc)
        logger.debug("%s", traceback.format_exc())
        result.failures.append(f"workbook: {exc}")
        summary["excel"] = {"error": str(exc)}

    web_manifest: dict[str, Any] = {}
    if args.build_web:
        # Rebuild the site for every market present in the database, not just the
        # ones selected for this run: a weekly partial run must not hide the others.
        region_order = list(
            dict.fromkeys(
                list(selected)
                + [code for code in store.variant_counts_by_region() if code not in selected]
            )
        )
        try:
            from .web_catalog import build_web_catalogue, validate_portable_bundle, validate_web_catalogue

            thumbnails: dict[str, dict[str, str]] = {}
            if not args.skip_thumbnails:
                try:
                    from .thumbnails import download_missing_thumbnails, resolve_thumbnails

                    thumbnails = resolve_thumbnails(
                        store, settings.cache_dir, logger=logger,
                        limit=args.max_products if args.max_products else None,
                    )
                    thumbnails = download_missing_thumbnails(
                        store, thumbnails, output_dir / "web", logger=logger
                    )
                except Exception as error:  # noqa: BLE001 - thumbnails are best effort
                    logger.warning("thumbnail step skipped: %s", error)
                    thumbnails = {}

            web_manifest = build_web_catalogue(
                store,
                output_dir=output_dir,
                workbook_path=xlsx_path,
                region_order=region_order,
                run_id=run_id,
                config_version=config_version,
                program_version=__version__,
                markets=markets,
                market_reports=result.markets,
                skip_workbook=args.no_web_workbook,
                thumbnails=thumbnails,
            )
            logger.info(
                "web catalogue written to %s (%d variant records)",
                output_dir / "web",
                web_manifest.get("total_records", 0),
            )
            validation = validate_web_catalogue(output_dir / "web")
            if not validation["ok"]:
                for problem in validation["problems"][:10]:
                    logger.error("web validation: %s", problem)
                result.failures.append(
                    "web validation: " + "; ".join(validation["problems"][:5])
                )
            web_manifest["validation"] = validation

            if args.portable_bundle:
                from .web_catalog import build_portable_bundle

                portable = build_portable_bundle(
                    output_dir / "web",
                    xlsx_path,
                    output_dir / "uniqlo_web_portable",
                    zip_path=output_dir / "uniqlo_web_portable.zip",
                )
                web_manifest["portable"] = portable
                logger.info(
                    "portable bundle: %s (%d data files, zip %.1f MB)",
                    portable["directory"],
                    portable["converted_files"],
                    portable.get("zip_bytes", 0) / (1024 * 1024),
                )
                portable_validation = validate_portable_bundle(
                    output_dir / "uniqlo_web_portable"
                )
                if not portable_validation["ok"]:
                    for problem in portable_validation["problems"][:10]:
                        logger.error("portable validation: %s", problem)
                    result.failures.append(
                        "portable validation: "
                        + "; ".join(portable_validation["problems"][:5])
                    )
                web_manifest["portable"]["validation"] = portable_validation
        except Exception as exc:  # noqa: BLE001
            logger.error("web catalogue generation failed: %s", exc)
            logger.debug("%s", traceback.format_exc())
            result.failures.append(f"web: {exc}")
            web_manifest = {"error": str(exc)}

    if args.snapshot:
        store.archive_run(run_id, output_dir / "snapshots")

    result.notes.extend(_consistency_checks(store, summary, web_manifest, result))
    report_payload = _build_report(result, store, summary, web_manifest, config_version)
    report_path = output_dir / "crawl_report.json"
    report_path.write_text(
        json.dumps(report_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    store.finish_run(
        run_id,
        finished_at=utc_now_iso(),
        variants_total=store.count_variants(),
        variants_new=sum(report.variants_new for report in result.markets.values()),
        variants_updated=sum(report.variants_updated for report in result.markets.values()),
        variants_delisted=sum(report.variants_delisted for report in result.markets.values()),
        history_rows=store.history_rows(run_id),
        products_total=store.count_products(),
        notes="; ".join(result.failures)[:500],
    )
    store.set_meta("finished_at_utc", utc_now_iso())
    store.close()

    logger.info("crawl_report.json written to %s", report_path)
    hard_failure = any(report.status == "failed" for report in result.markets.values())
    partial = any(report.status not in ("ok", "rebuilt_from_db") for report in result.markets.values())
    if result.failures or hard_failure:
        return 1
    return 3 if partial else 0


# ---------------------------------------------------------------------------
# per-market pipeline
# ---------------------------------------------------------------------------


def run_market(
    *,
    market: Market,
    config: dict[str, Any],
    fetcher: Fetcher,
    store: Store,
    run_id: str,
    config_version: str,
    low_stock: int,
    max_products: int | None,
    max_category_pages: int | None,
    resume: bool,
    category_depth: int,
    failure_threshold: int,
    update_mode: bool = False,
    logger=None,
) -> MarketplaceReport:
    adapter = build_adapter(market, fetcher, config)
    report = adapter.report
    report.started_at_utc = utc_now_iso()

    outcome = CatalogDiscovery(
        adapter,
        run_id=run_id,
        program_version=__version__,
        config_version=config_version,
        max_category_pages=max_category_pages,
        max_products=max_products,
        resume=resume,
        category_depth=category_depth,
    ).run()
    for entry in outcome.log_entries:
        store.add_log(entry)
    report.robots_status = outcome.robots_note
    report.notes.extend(outcome.notes)
    report.errors.extend(outcome.errors)

    if not outcome.allowed:
        report.status = "blocked_by_policy"
        return report

    if outcome.categories:
        store.save_categories(
            market.code,
            [
                {
                    "node_key": node.node_key,
                    "level": node.level,
                    "node_id": node.node_id,
                    "parent_id": node.parent_id,
                    "name": node.name,
                    "category_path": node.category_path,
                    "listing_url": node.listing_url,
                    "product_count": node.product_count,
                }
                for node in outcome.categories
            ],
        )

    products = outcome.products
    # `products_discovered` is the full catalogue size found during discovery;
    # `products` is what the detail stage is allowed to parse (--max-products).
    report.products_discovered = adapter.report.products_discovered or len(products)
    if len(products) < report.products_discovered:
        report.notes.append(
            f"detail stage limited to {len(products)} of {report.products_discovered} "
            "discovered products (--max-products)"
        )
    if not products:
        report.status = "empty"
        report.notes.append("no products discovered; nothing to parse")
        return report

    already = store.known_product_keys(market.code) if resume else set()
    pending = [item for item in products if (item.product_url_key or item.cn_product_code) not in already]
    if resume and already:
        report.notes.append(f"resume mode skipped {len(products) - len(pending)} already-stored products")

    concurrency = max(1, int((config.get("defaults") or {}).get("http", {}).get("concurrency", 2)))
    consecutive_blocks = 0
    captured_at = utc_now_iso()
    first_seen = _first_seen_map(store, market.code)
    seen_keys: set[str] = set()
    key_collisions = 0

    def work(item: CatalogItem) -> tuple[CatalogItem, ParsedProduct | None, str, float]:
        clock = time.monotonic()
        parsed = adapter.parse_product(item)
        parsed = adapter.fetch_variants(parsed)
        return item, parsed, "", round(time.monotonic() - clock, 2)

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = {pool.submit(work, item): item for item in pending}
        for future in as_completed(futures):
            item = futures[future]
            key = item.product_url_key or item.cn_product_code
            try:
                _item, parsed, _err, elapsed = future.result()
            except Exception as exc:  # noqa: BLE001 - isolate product failures
                report.products_failed += 1
                store.add_log(
                    LogEntry.build(
                        run_id=run_id,
                        region_code=market.code,
                        task_type="product_detail",
                        target_url=item.product_url,
                        endpoint_purpose="product variants",
                        http_status=None,
                        started_at_utc=captured_at,
                        finished_at_utc=utc_now_iso(),
                        duration_seconds=None,
                        products_discovered=1,
                        products_failed=1,
                        failure_type=type(exc).__name__,
                        error_message=str(exc)[:500],
                        recon_status="failed",
                        program_version=__version__,
                        config_version=config_version,
                    )
                )
                continue

            if parsed is None:
                report.products_failed += 1
                continue

            if parsed.blocked:
                consecutive_blocks += 1
            else:
                consecutive_blocks = 0

            records = build_variant_records(
                parsed,
                market,
                captured_at=captured_at,
                low_stock_quantity=low_stock,
                first_seen_utc=first_seen.get(key),
            )
            written = 0
            conflicts = 0
            for record in records:
                variant_key = record.get("variant_key")
                if variant_key in seen_keys:
                    key_collisions += 1
                    store.add_log(
                        LogEntry.build(
                            run_id=run_id,
                            region_code=market.code,
                            task_type="variant_key_collision",
                            target_url=item.product_url,
                            endpoint_purpose="variant key uniqueness",
                            http_status=None,
                            started_at_utc=captured_at,
                            finished_at_utc=utc_now_iso(),
                            products_discovered=1,
                            failure_type="duplicate_variant_key",
                            error_message=f"{variant_key} produced twice in one run",
                            recon_status="needs_review",
                            program_version=__version__,
                            config_version=config_version,
                        )
                    )
                seen_keys.add(variant_key)
                flag = store.upsert_variant(record, run_id=run_id)
                if flag == "conflict":
                    conflicts += 1
                else:
                    written += 1
                    if flag == "inserted":
                        report.variants_new += 1
                    elif flag == "updated":
                        report.variants_updated += 1
                    else:
                        report.variants_unchanged += 1
            product_record = build_product_record(
                records,
                region_code=market.code,
                product_key=f"{market.code}|{key}",
                first_seen_utc=first_seen.get(key),
            )
            store.upsert_product(product_record)
            store.mark_task(market.code, key, "ok")
            report.variants_written += written
            if parsed.parse_status == "ok" and records:
                report.products_parsed += 1
            elif parsed.parse_status == "failed":
                report.products_failed += 1
            else:
                report.products_partial += 1
            store.add_log(
                LogEntry.build(
                    run_id=run_id,
                    region_code=market.code,
                    task_type="product_detail",
                    target_url=item.product_url,
                    endpoint_purpose="product variants",
                    http_status=200,
                    started_at_utc=captured_at,
                    finished_at_utc=utc_now_iso(),
                    duration_seconds=elapsed,
                    products_discovered=1,
                    products_ok=1 if parsed.parse_status == "ok" else 0,
                    products_partial=1 if parsed.parse_status == "partial" else 0,
                    products_failed=1 if parsed.parse_status == "failed" else 0,
                    variants_written=written,
                    failure_type="conflict" if conflicts else "",
                    error_message="; ".join(parsed.notes)[:500],
                    recon_status=parsed.parse_status,
                    data_coverage_note=(
                        f"{len(records)} variants from {parsed.source_method}; "
                        f"conflicts={conflicts}"
                    ),
                    program_version=__version__,
                    config_version=config_version,
                )
            )
            if consecutive_blocks >= failure_threshold:
                report.errors.append(
                    f"market stopped after {consecutive_blocks} consecutive blocked responses"
                )
                report.status = "blocked_midrun"
                break

    _finalise_coverage(report, store, market)

    # ---- delisting reconciliation (only for a complete, uncapped crawl) ----
    if update_mode:
        complete, reason = reconcile_eligible(report, max_products)
        if complete:
            report.variants_delisted = store.reconcile_region(market.code, run_id)
            report.reconciled = True
            if report.variants_delisted:
                report.notes.append(
                    f"{report.variants_delisted} variants were not listed in this run and are now "
                    "marked not_listed (rows kept for history)"
                )
            store.add_log(
                LogEntry.build(
                    run_id=run_id,
                    region_code=market.code,
                    task_type="reconcile",
                    target_url=market.home_url,
                    endpoint_purpose="delisting reconciliation",
                    http_status=None,
                    started_at_utc=report.started_at_utc,
                    finished_at_utc=utc_now_iso(),
                    duration_seconds=_duration(report.started_at_utc, utc_now_iso()),
                    products_discovered=report.products_discovered,
                    products_ok=report.products_parsed,
                    products_failed=report.products_failed,
                    variants_written=report.variants_delisted,
                    recon_status="ok",
                    data_coverage_note=(
                        f"complete catalogue crawl: "
                        f"{report.products_parsed + report.products_partial}/"
                        f"{report.products_discovered} products seen; "
                        f"{report.variants_delisted} variants marked not_listed"
                    ),
                    program_version=__version__,
                    config_version=config_version,
                )
            )
        else:
            report.notes.append(
                f"delisting reconciliation skipped ({reason}): missing products are NOT "
                "treated as delisted"
            )

    # keep 商品汇总 in sync with the (possibly now delisted) variant table
    store.refresh_product_summaries(market.code)

    if report.status in ("pending", ""):
        if report.products_failed and report.products_parsed == 0:
            report.status = "failed"
        elif report.products_failed or report.products_partial:
            report.status = "partial"
        else:
            report.status = "ok"
    return report


def reconcile_eligible(report: MarketplaceReport, max_products: int | None) -> tuple[bool, str]:
    """Decide whether this market may be judged for delistings.

    Missing products may only be interpreted as "no longer listed" when the
    whole catalogue was actually enumerated and every product was parsed.
    """
    if report.status not in ("ok", "partial", "pending", ""):
        return False, f"market status is {report.status}"
    if not report.discovery_complete:
        return False, "catalogue paging was truncated or a listing page failed"
    if max_products is not None:
        return False, "--max-products capped the detail stage"
    if report.products_failed:
        return False, f"{report.products_failed} products failed to parse"
    if report.products_discovered <= 0:
        return False, "no products were discovered"
    seen = report.products_parsed + report.products_partial
    if seen < report.products_discovered:
        return False, f"only {seen}/{report.products_discovered} products were parsed"
    return True, "complete catalogue crawl"


def _finalise_coverage(report: MarketplaceReport, store: Store, market: Market) -> None:
    row = store.conn.execute(
        "SELECT COUNT(*) AS n, "
        "SUM(CASE WHEN price_current IS NOT NULL THEN 1 ELSE 0 END) AS priced, "
        "SUM(CASE WHEN stock_status != 'unknown' THEN 1 ELSE 0 END) AS stocked "
        "FROM variants WHERE region_code=?",
        (market.code,),
    ).fetchone()
    total = int(row["n"] or 0)
    # in-memory total for the region; `report.variants_written` keeps the number
    # of rows this run actually wrote, so the crawl log is not misleading
    report.variants_in_db = total
    if total:
        report.price_coverage = round((row["priced"] or 0) / total, 4)
        report.stock_coverage = round((row["stocked"] or 0) / total, 4)


def _first_seen_map(store: Store, region_code: str) -> dict[str, str]:
    try:
        rows = store.conn.execute(
            "SELECT product_url_key, cn_product_code, first_seen_utc FROM products "
            "WHERE region_code=?",
            (region_code,),
        ).fetchall()
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, str] = {}
    for row in rows:
        key = row["product_url_key"] or row["cn_product_code"]
        if key and row["first_seen_utc"]:
            out[key] = row["first_seen_utc"]
    return out


def _duration(started: str, finished: str) -> float | None:
    try:
        start = datetime.fromisoformat(started.replace("Z", "+00:00"))
        end = datetime.fromisoformat(finished.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return round((end - start).total_seconds(), 2)


# ---------------------------------------------------------------------------
# reporting
# ---------------------------------------------------------------------------


def check_product_key_shape(store: Store) -> list[str]:
    """Guard the ``products.product_key`` contract: ``{region}|{product token}``."""
    rows = store.conn.execute(
        "SELECT product_key FROM products "
        "WHERE product_key NOT LIKE region_code || '|%' "
        "   OR (length(product_key) - length(replace(product_key, '|', ''))) <> 1 "
        "LIMIT 5"
    ).fetchall()
    return [row["product_key"] for row in rows]


def _consistency_checks(
    store: Store,
    summary: dict[str, Any],
    web_manifest: dict[str, Any],
    result: RunResult,
) -> list[str]:
    notes: list[str] = []
    db_variants = store.count_variants()
    db_products = store.count_products()
    excel_variants = (summary.get("excel") or {}).get("variants")
    web_variants = web_manifest.get("total_records")

    notes.append(
        f"variant counts -> db={db_variants} excel={excel_variants} web={web_variants}"
    )

    partition_sum = web_manifest.get("partition_record_sum")
    if partition_sum is not None:
        notes.append(f"web partition record sum={partition_sum}")

    mismatches = []
    for label, value in (
        ("excel_variants", excel_variants),
        ("web_variants", web_variants),
        ("web_partition_sum", partition_sum),
    ):
        if value is None:
            continue
        if int(value) != db_variants:
            mismatches.append(f"{label}={value} != db={db_variants}")
    if mismatches:
        result.failures.append("consistency: " + "; ".join(mismatches))
        notes.append("CONSISTENCY FAILURE: " + "; ".join(mismatches))
    else:
        notes.append("consistency OK: db == excel == web partitions")

    bad_keys = check_product_key_shape(store)
    if bad_keys:
        result.failures.append("consistency: malformed products.product_key " + ", ".join(bad_keys))
        notes.append("CONSISTENCY FAILURE: malformed product_key samples: " + ", ".join(bad_keys))
    else:
        notes.append("product_key shape OK: region|token")
    notes.append(f"products in db={db_products}")
    return notes


def _build_report(
    result: RunResult,
    store: Store,
    summary: dict[str, Any],
    web_manifest: dict[str, Any],
    config_version: str,
) -> dict[str, Any]:
    markets = {}
    for code, report in result.markets.items():
        markets[code] = {
            "status": report.status,
            "adapter": report.adapter,
            "robots": {"status": report.robots_status, "note": report.robots_note},
            "categories_discovered": report.categories_discovered,
            "listing_pages": report.listing_pages,
            "products_discovered": report.products_discovered,
            "products_ok": report.products_parsed,
            "products_partial": report.products_partial,
            "products_failed": report.products_failed,
            "variants": report.variants_in_db or report.variants_written,
            "price_coverage": report.price_coverage,
            "stock_coverage": report.stock_coverage,
            "started_at_utc": report.started_at_utc,
            "finished_at_utc": report.finished_at_utc,
            "unverified_fields": report.unverified_fields,
            "notes": list(dict.fromkeys(report.notes)),
            "errors": list(dict.fromkeys(report.errors))[:25],
        }
    status_counts: dict[str, int] = {}
    for row in store.conn.execute(
        "SELECT stock_status, COUNT(*) AS n FROM variants GROUP BY stock_status"
    ):
        status_counts[row["stock_status"]] = int(row["n"])
    parse_counts: dict[str, int] = {}
    for row in store.conn.execute(
        "SELECT parse_status, COUNT(*) AS n FROM variants GROUP BY parse_status"
    ):
        parse_counts[row["parse_status"]] = int(row["n"])
    conflicts = store.conn.execute("SELECT COUNT(*) AS n FROM conflicts").fetchone()["n"]

    return {
        "run_id": result.run_id,
        "started_at_utc": result.started_at_utc,
        "finished_at_utc": utc_now_iso(),
        "program_version": __version__,
        "config_version": config_version,
        "markets": markets,
        "totals": {
            "variants": store.count_variants(),
            "products": store.count_products(),
            "variants_by_region": store.variant_counts_by_region(),
            "stock_status": status_counts,
            "parse_status": parse_counts,
            "variant_conflicts": int(conflicts or 0),
        },
        "excel": summary.get("excel", {}),
        "web": {
            "total_records": web_manifest.get("total_records"),
            "partition_record_sum": web_manifest.get("partition_record_sum"),
            "partitions": len(web_manifest.get("partitions", []) or []),
            "error": web_manifest.get("error"),
            "portable": web_manifest.get("portable"),
        },
        "consistency": {
            "ok": not any("consistency" in failure for failure in result.failures),
            "notes": [
                note for note in result.notes
                if "variant counts" in note or "consistency" in note or "product_key" in note
            ],
            "failures": [failure for failure in result.failures if "consistency" in failure],
        },
        "changes": {
            "mode": store.get_meta("run_mode") or "full",
            "per_market": {
                code: {
                    "new": report.variants_new,
                    "updated": report.variants_updated,
                    "unchanged": report.variants_unchanged,
                    "delisted": report.variants_delisted,
                    "reconciled": report.reconciled,
                }
                for code, report in result.markets.items()
            },
            "history_rows": store.history_rows(result.run_id),
            "history_by_type": store.history_summary(result.run_id),
            "recent_runs": store.recent_runs(6),
        },
        "failures": result.failures,
        "policy_overrides": {
            "robots_waived_origins": result.policy_overrides,
            "note": (
                "These origins declare a crawling policy that forbids this agent; the operator "
                "explicitly overrode it (respect_robots: false). The data must be reviewed "
                "against the site's terms of use before redistribution."
            )
            if result.policy_overrides
            else "none - every market was crawled within its robots.txt policy",
        },
        "acceptance_notes": _acceptance_notes(result),
    }


def _acceptance_notes(result: RunResult) -> list[str]:
    notes = [
        "UK/AU/US use the public commerce v5 JSON API (catalogue, variant matrix, per-variant stock).",
        "variant_key is a project-internal key, never an official SKU; official_sku is the "
        "UNIQLO l2 identifier only when the API returns it.",
        "Prices keep the local currency; different currencies are never summed together.",
        "stock_status 'unknown' is never reported as available.",
    ]
    cn = result.markets.get("CN")
    if cn and cn.status == "blocked_by_policy":
        notes.append(
            "CN: www.uniqlo.cn/robots.txt declares 'User-Agent: * / Disallow: /', so no "
            "automated collection was performed; the CN adapter is implemented but unverified."
        )
    sampled = [
        code
        for code, report in result.markets.items()
        if any("detail stage limited" in note for note in report.notes)
    ]
    if sampled:
        notes.append(
            "Sampled run: the detail stage was capped for "
            + ", ".join(sorted(sampled))
            + " (--max-products); the full catalogue was still discovered and paginated. "
            "Re-run without --max-products for complete coverage."
        )
    return notes


if __name__ == "__main__":
    sys.exit(main())


