"""Refresh / complete bundled product thumbnails without re-crawling the catalogue.

    # 补齐缺的缩略图（只读本地数据库 + 图片源），然后重建网页
    python tools/update_thumbnails.py --output-dir output
    python tools/update_thumbnails.py --output-dir output --portable-bundle

它做的事：

1. 只读 ``output/uniqlo_current_all_markets.sqlite`` 的 products 表（**不发任何商品清单请求**）；
2. ``resolve_thumbnails``（CN 用缓存里的探测结果；缓存命中就不会再 HEAD 探测）；
3. ``download_missing_thumbnails``：只下载缺失的「需要打包」缩略图
   （下架商品 + 全部 CN），已经有文件的不重复下载；
4. 重建 ``output/web``（manifest 的 thumbnails 计数、thumbnails.json 与 validation），
   可选重建便携包；
5. 打印补齐了多少、还缺多少（失败通常是图片源 567/429 限流，隔一会儿重跑即可）。

可反复执行；加 ``--rounds 3 --round-wait 60`` 可以在遇到限流后自动停一会儿再试。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import __version__  # noqa: E402
from src.adapters.base import MarketplaceReport  # noqa: E402
from src.config import load_config, markets_from_config  # noqa: E402
from src.main import _finalise_coverage  # noqa: E402
from src.storage import Store  # noqa: E402
from src.thumbnails import (  # noqa: E402
    _safe_name,
    download_missing_thumbnails,
    product_key,
    resolve_thumbnails,
)
from src.utils.logging_config import configure_logging  # noqa: E402

BUNDLE_SQL = (
    "SELECT region_code, product_url_key, cn_product_code, main_image_url, listed_variant_count "
    "FROM products"
)


def bundled_keys(store) -> set[str]:
    """Product keys whose thumbnail must be bundled (delisted products + every CN product)."""
    keys: set[str] = set()
    for row in store.conn.execute(BUNDLE_SQL):
        region = row["region_code"] or ""
        if region == "CN" or (row["listed_variant_count"] or 0) == 0:
            keys.add(product_key(region, row))
    return keys


def bundled_path(web_dir: Path, key: str) -> Path:
    region, _, token = key.partition("|")
    return web_dir / "thumbs" / region / f"{_safe_name(token)}.jpg"


def missing_bundled(store, web_dir: Path) -> list[str]:
    missing = []
    for key in bundled_keys(store):
        path = bundled_path(web_dir, key)
        if not (path.exists() and path.stat().st_size > 0):
            missing.append(key)
    return missing


def rebuild_web(args, store, output_dir: Path, markets, thumbnails, logger):
    from src.web_catalog import (
        build_portable_bundle,
        build_web_catalogue,
        validate_portable_bundle,
        validate_web_catalogue,
    )

    region_order = list(dict.fromkeys(list(markets.keys()) + list(store.variant_counts_by_region())))
    reports = {}
    for code in region_order:
        market = markets[code]
        report = MarketplaceReport(
            region_code=code,
            adapter=market.adapter,
            status="rebuilt_from_db",
            variants_written=0,
        )
        report.notes.append(
            "web rebuilt from the existing database after refreshing thumbnails; no catalogue crawl"
        )
        _finalise_coverage(report, store, market)
        reports[code] = report

    xlsx_path = output_dir / "uniqlo_current_all_markets.xlsx"
    manifest = build_web_catalogue(
        store,
        output_dir=output_dir,
        workbook_path=xlsx_path,
        region_order=region_order,
        run_id=store.get_meta("run_id") or f"thumbs-{__version__}",
        config_version=store.get_meta("config_version") or "0",
        program_version=__version__,
        markets=markets,
        market_reports=reports,
        skip_workbook=not xlsx_path.exists(),
        thumbnails=thumbnails,
    )
    validation = validate_web_catalogue(output_dir / "web")
    if not validation["ok"]:
        for problem in validation["problems"][:10]:
            logger.error("web validation: %s", problem)
    manifest["validation"] = validation
    logger.info(
        "web catalogue rebuilt in %s (%s records; thumbnails %s)",
        output_dir / "web",
        manifest.get("total_records"),
        manifest.get("thumbnails", {}),
    )

    if args.portable_bundle:
        portable = build_portable_bundle(
            output_dir / "web",
            xlsx_path,
            output_dir / "uniqlo_web_portable",
            zip_path=output_dir / "uniqlo_web_portable.zip",
        )
        logger.info(
            "portable bundle: %s (%s data files, zip %.1f MB)",
            portable["directory"],
            portable["converted_files"],
            portable.get("zip_bytes", 0) / (1024 * 1024),
        )
        portable_validation = validate_portable_bundle(output_dir / "uniqlo_web_portable")
        if not portable_validation["ok"]:
            for problem in portable_validation["problems"][:10]:
                logger.error("portable validation: %s", problem)
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="只补齐/更新缩略图（不重新抓商品清单），并重建网页"
    )
    parser.add_argument("--output-dir", default="output")
    parser.add_argument("--config", default="config/markets.yaml")
    parser.add_argument("--workers", type=int, default=4, help="并行下载线程数（默认 4）")
    parser.add_argument("--portable-bundle", action="store_true", help="同时重建便携包 + zip")
    parser.add_argument("--rounds", type=int, default=1,
                        help="整轮重试次数（默认 1；遇到 567/429 限流可设 3）")
    parser.add_argument("--round-wait", type=float, default=60.0,
                        help="两轮之间的等待秒数（默认 60）")
    parser.add_argument("--always-rebuild", action="store_true",
                        help="即使这次没补齐任何缩略图，也重建网页")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    logger = configure_logging(args.log_level, output_dir / "crawl.log")

    db_path = output_dir / "uniqlo_current_all_markets.sqlite"
    if not db_path.exists():
        logger.error("找不到数据库 %s，先跑一次完整采集", db_path)
        return 2

    config = load_config(args.config)
    markets = markets_from_config(config)
    defaults = config.get("defaults") or {}
    cache_dir = Path((defaults.get("cache") or {}).get("dir", "cache"))

    store = Store(db_path, audit_dir=output_dir / "audit")
    try:
        web_dir = output_dir / "web"
        before = missing_bundled(store, web_dir)
        total = len(bundled_keys(store))
        logger.info(
            "thumbnail refresh: %d products in database; bundled targets %d, missing before %d",
            store.count_products(), total, len(before),
        )

        thumbnails = resolve_thumbnails(
            store, cache_dir, logger=logger, workers=max(1, args.workers)
        )

        rounds = max(1, args.rounds)
        for index in range(1, rounds + 1):
            logger.info("thumbnail download round %d/%d", index, rounds)
            thumbnails = download_missing_thumbnails(
                store, thumbnails, web_dir, workers=max(1, args.workers), logger=logger
            )
            remaining = missing_bundled(store, web_dir)
            logger.info("round %d done: %d still missing", index, len(remaining))
            if not remaining or index == rounds:
                break
            logger.info("waiting %.0fs before next round", args.round_wait)
            time.sleep(max(0.0, args.round_wait))

        missing = missing_bundled(store, web_dir)
        downloaded = len(before) - len(missing)
        logger.info(
            "thumbnail refresh finished: filled %d, still missing %d (of %d bundled targets)",
            max(0, downloaded), len(missing), total,
        )

        manifest = {}
        if downloaded > 0 or args.always_rebuild:
            manifest = rebuild_web(args, store, output_dir, markets, thumbnails, logger)
            manifest_thumb = manifest.get("thumbnails", {})
            logger.info(
                "manifest thumbnails: count=%s local_count=%s",
                manifest_thumb.get("count"), manifest_thumb.get("local_count"),
            )
        else:
            logger.warning("这次没有补齐任何缩略图，跳过网页重建（output/web 保持原样）")
    finally:
        store.close()

    if missing:
        logger.warning(
            "仍有 %d 个缩略图未补齐；请求已带浏览器 Referer/UA，仍被拦说明图片源临时限流（567/429）。"
            "稍后再跑一次本命令即可（已下载的文件不会重复下载）；也可以换代理节点/出口 IP 再试",
            len(missing),
        )
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
