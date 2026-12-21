"""Static web catalogue generator (manifest driven, no product data in HTML).

Layout produced under ``output/web``::

    index.html                  small page skeleton only
    assets/styles.css           independent stylesheet
    assets/app.js              search / filter / lazy partition loading
    data/manifest.json         data entry point (paths + counts + sha256)
    data/summary.json          overview aggregates + completeness warnings
    data/taxonomy.json         category tree built from the crawl
    data/search-index/XX.json  light per-market search index
    data/records/XX/*.json     full variant records, partitioned
    downloads/*.xlsx           copy of the delivered workbook

Every number is derived from the same SQLite store that feeds the Excel
workbook, and the build fails loudly when the partition totals disagree.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .models import (
    VARIANT_COLUMNS,
    Market,
    utc_now_iso,
)

WEB_SCHEMA_VERSION = 1
ASSET_DIR = Path(__file__).parent / "web_assets"
PORTABLE_README = "README_便携版.txt"

#: Split a partition when it grows past either limit (README 5.6 rule 6).
MAX_PARTITION_RECORDS = 4000
MAX_PARTITION_BYTES = 5 * 1024 * 1024
#: Some hosts (e.g. Cloudflare Pages) cap a single file at 25 MiB, so a market's
#: search index is sharded below that and the client concatenates the parts.
MAX_INDEX_BYTES = 20 * 1024 * 1024

SEARCH_INDEX_FIELDS = (
    "variant_key",
    "region_code",
    "product_name",
    "product_url_key",
    "cn_product_code",
    "cn_variant_code",
    "official_sku",
    "official_l2_id",
    "color_name",
    "color_display_code",
    "size_label",
    "size_display_code",
    "category_path",
    # every category page the product appeared on ("a | b | c"); the catalogue
    # filter searches this too, so a product stays findable by any of its
    # category names even when the primary path is a different one
    "category_paths",
    "department",
    "price_current",
    "currency_code",
    "stock_status",
    "is_purchasable",
    "captured_at_utc",
    "product_url",
    "variant_url",
    "partition",
)


def _slug(value: str) -> str:
    text = (value or "unknown").strip().lower()
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", text)
    return text.strip("-") or "unknown"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_web_catalogue(
    store,
    *,
    output_dir: Path,
    workbook_path: Path,
    region_order: Sequence[str],
    run_id: str,
    config_version: str,
    program_version: str,
    markets: Mapping[str, Market],
    market_reports: Mapping[str, Any],
    skip_workbook: bool = False,
    thumbnails: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    """Generate the whole ``output/web`` tree and return the manifest."""
    output_dir = Path(output_dir)
    web_dir = output_dir / "web"
    data_dir = web_dir / "data"
    records_root = data_dir / "records"
    index_root = data_dir / "search-index"

    for stale in (data_dir,):
        if stale.exists():
            shutil.rmtree(stale)
    records_root.mkdir(parents=True, exist_ok=True)
    index_root.mkdir(parents=True, exist_ok=True)

    rows = [dict(row) for row in store.iter_variants()]
    generated_at = utc_now_iso()

    # ---- partitions -------------------------------------------------------
    partitions_meta: list[dict[str, Any]] = []
    search_entries: dict[str, list[dict[str, Any]]] = defaultdict(list)
    partition_by_key: dict[str, str] = {}

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[(row.get("region_code") or "NA", row.get("department") or "unknown")].append(row)

    record_sum = 0
    for (region, department), group in sorted(grouped.items()):
        chunks = _chunk(group)
        for index in range(len(chunks)):
            chunk = chunks[index]
            if index == 0 and len(chunks) == 1:
                filename = f"{_slug(department)}.json"
            else:
                filename = f"{_slug(department)}-{index + 1}.json"
            rel = f"records/{region}/{filename}"
            target = data_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            payload = [_record_for_partition(row) for row in chunk]
            target.write_text(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
            )
            for row in chunk:
                partition_by_key[row["variant_key"]] = rel
            partitions_meta.append(
                {
                    "path": rel,
                    "region_code": region,
                    "department": department,
                    "record_count": len(chunk),
                    "bytes": target.stat().st_size,
                    "sha256": _sha256(target),
                }
            )
            record_sum += len(chunk)

    # ---- search index -----------------------------------------------------
    for row in rows:
        entry = _search_entry(row, partition_by_key.get(row["variant_key"], ""))
        search_entries[row.get("region_code") or "NA"].append(entry)

    index_meta: list[dict[str, Any]] = []
    for region, entries in search_entries.items():
        target_dir_path = data_dir / "search-index"
        target_dir_path.mkdir(parents=True, exist_ok=True)
        shards = _shard_entries(entries, MAX_INDEX_BYTES)
        parts: list[str] = []
        total_bytes = 0
        for index, shard in enumerate(shards):
            name = f"{region}.json" if index == 0 else f"{region}-{index + 1}.json"
            rel = f"search-index/{name}"
            target = data_dir / rel
            target.write_text(
                json.dumps(shard, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
            )
            parts.append(rel)
            total_bytes += target.stat().st_size
        first = data_dir / parts[0]
        index_meta.append(
            {
                "path": parts[0],
                # the UI loads every part and concatenates them
                "parts": parts,
                "region_code": region,
                "record_count": len(entries),
                "bytes": total_bytes,
                "sha256": _sha256(first),
            }
        )
    # keep index files for markets with no records so the UI can explain why
    for region in region_order:
        if not any(meta["region_code"] == region for meta in index_meta):
            rel = f"search-index/{region}.json"
            target = data_dir / rel
            target.write_text("[]", encoding="utf-8")
            index_meta.append(
                {
                    "path": rel,
                    "parts": [rel],
                    "region_code": region,
                    "record_count": 0,
                    "bytes": target.stat().st_size,
                    "sha256": _sha256(target),
                }
            )

    # ---- summary + taxonomy ----------------------------------------------
    summary = _build_summary(store, rows, markets, market_reports, generated_at)
    taxonomy = _build_taxonomy(store, rows, region_order, markets)
    (data_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    (data_dir / "taxonomy.json").write_text(
        json.dumps(taxonomy, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    thumb_map = {key: dict(value) for key, value in (thumbnails or {}).items()}
    (data_dir / "thumbnails.json").write_text(
        json.dumps(thumb_map, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )

    db_variants = store.count_variants()
    if record_sum != db_variants:
        raise RuntimeError(
            f"partition record total {record_sum} does not match database variant count {db_variants}"
        )
    if sum(meta["record_count"] for meta in index_meta) != db_variants:
        raise RuntimeError("search index record total does not match database variant count")

    # ---- assets + workbook download --------------------------------------
    assets_dir = web_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    for asset in ("styles.css", "app.js", "uniqlo-mono.svg", "category-tree.svg"):
        shutil.copyfile(ASSET_DIR / asset, assets_dir / asset)
    # 资源加版本号：部署后浏览器不会继续用旧的 app.js / styles.css
    html = (ASSET_DIR / "index.html").read_text(encoding="utf-8")
    cache_tag = re.sub(r"[^0-9A-Za-z]", "", generated_at) or "1"
    html = html.replace("./assets/styles.css", f"./assets/styles.css?v={cache_tag}")
    html = html.replace("./assets/app.js", f"./assets/app.js?v={cache_tag}")
    (web_dir / "index.html").write_text(html, encoding="utf-8")

    downloads = web_dir / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    workbook_copy: Path | None = None
    if skip_workbook:
        # Some hosts cap a single file at 25 MiB; the workbook can be hosted
        # elsewhere and the UI simply hides the download button.
        pass
    elif Path(workbook_path).exists():
        workbook_copy = downloads / Path(workbook_path).name
        shutil.copyfile(workbook_path, workbook_copy)

    # ---- manifest ---------------------------------------------------------
    manifest = {
        "schema_version": WEB_SCHEMA_VERSION,
        "generated_at": generated_at,
        "run_id": run_id,
        "program_version": program_version,
        "config_version": config_version,
        "data_base_url": "./data/",
        "asset_base_url": "./assets/",
        "path_bases": {
            "data": "./data/",
            "downloads": "./",
            "note": "partition/search_index paths are relative to data_base_url; "
                    "downloads paths are relative to the page",
        },
        "downloads": {
            "workbook": f"downloads/{workbook_copy.name}" if workbook_copy else "",
            "bytes": workbook_copy.stat().st_size if workbook_copy else 0,
            "sha256": _sha256(workbook_copy) if workbook_copy else "",
        },
        "markets": [
            {
                "code": region,
                "name": markets[region].name if region in markets else region,
                "currency_code": markets[region].currency_code if region in markets else "",
                "site_origin": markets[region].site_origin if region in markets else "",
                "status": getattr(market_reports.get(region), "status", "unknown"),
                "variant_count": sum(
                    1 for row in rows if (row.get("region_code") or "") == region
                ),
                "search_index_path": f"search-index/{region}.json",
            }
            for region in region_order
        ],
        "total_records": db_variants,
        "partition_record_sum": record_sum,
        "search_index": index_meta,
        "partitions": partitions_meta,
        "search_entry_schema": list(SEARCH_INDEX_FIELDS),
        "thumbnails": {
            "path": "thumbnails.json",
            "count": len(thumb_map),
            "local_count": sum(1 for item in thumb_map.values() if item.get("local")),
            "note": "keyed by '<region>|<product token>'; 'local' means the image is bundled "
                    "with the site (delisted products), otherwise 'url' is loaded lazily",
        },
        "notes": [
            "Records are loaded on demand: manifest -> summary/taxonomy -> market index "
            "-> partition files.",
            "Every path is relative to this manifest and works when deployed in a subdirectory.",
        ],
    }
    (data_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return manifest


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _shard_entries(entries: Sequence[dict[str, Any]], max_bytes: int) -> list[list[dict[str, Any]]]:
    """Split a search index so no single file exceeds ``max_bytes``."""
    shards: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    size = 0
    for entry in entries:
        approx = len(json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
        if current and size + approx > max_bytes:
            shards.append(current)
            current = []
            size = 0
        current.append(entry)
        size += approx
    if current:
        shards.append(current)
    return shards or [[]]


def _chunk(rows: Sequence[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Split rows so each partition stays under the configured limits."""
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    size = 0
    for row in rows:
        approx = len(json.dumps(_record_for_partition(row), ensure_ascii=False))
        if current and (size + approx > MAX_PARTITION_BYTES or len(current) >= MAX_PARTITION_RECORDS):
            chunks.append(current)
            current = []
            size = 0
        current.append(row)
        size += approx
    if current:
        chunks.append(current)
    return chunks


def _record_for_partition(row: Mapping[str, Any]) -> dict[str, Any]:
    record = {column: row.get(column) for column in VARIANT_COLUMNS}
    for flag in ("is_listed", "is_purchasable"):
        record[flag] = _as_bool(record.get(flag))
    return record


def _as_bool(value: Any) -> bool | None:
    """SQLite stores booleans as 0/1; the web payload should carry real booleans."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    try:
        return bool(int(value))
    except (TypeError, ValueError):
        return None


def _search_entry(row: Mapping[str, Any], partition: str) -> dict[str, Any]:
    return {
        "variant_key": row.get("variant_key"),
        "region_code": row.get("region_code"),
        "product_name": row.get("product_name"),
        "product_url_key": row.get("product_url_key"),
        "cn_product_code": row.get("cn_product_code"),
        "cn_variant_code": row.get("cn_variant_code"),
        "official_sku": row.get("official_sku"),
        "official_l2_id": row.get("official_l2_id"),
        "color_name": row.get("color_name"),
        "color_display_code": row.get("color_display_code"),
        "size_label": row.get("size_label"),
        "size_display_code": row.get("size_display_code"),
        "category_path": row.get("category_path"),
        "category_paths": row.get("category_paths"),
        "department": row.get("department"),
        "price_current": row.get("price_current"),
        "currency_code": row.get("currency_code"),
        "stock_status": row.get("stock_status"),
        "is_purchasable": _as_bool(row.get("is_purchasable")),
        "captured_at_utc": row.get("captured_at_utc"),
        "product_url": row.get("product_url"),
        "variant_url": row.get("variant_url"),
        "partition": partition,
    }


def build_portable_bundle(
    web_dir: Path,
    workbook_path: Path,
    target_dir: Path,
    *,
    zip_path: Path | None = None,
) -> dict[str, Any]:
    """Build a ``file://``-friendly copy of the site plus a zip archive.

    Browsers refuse ``fetch()`` from ``file://`` pages, but they happily load
    classic ``<script src>`` files.  So every ``data/**.json`` is rewritten to a
    same-named ``.js`` file that registers itself in ``window.__UQ_DATA`` and
    ``app.js`` switches to dynamic ``<script>`` loading (``portable`` mode).
    """
    web_dir = Path(web_dir)
    target_dir = Path(target_dir)
    if target_dir.exists():
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    assets_dir = target_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    for asset in ("styles.css", "app.js", "uniqlo-mono.svg", "category-tree.svg"):
        shutil.copyfile(web_dir / "assets" / asset, assets_dir / asset)

    downloads_src = web_dir / "downloads"
    if downloads_src.exists():
        shutil.copytree(downloads_src, target_dir / "downloads", dirs_exist_ok=True)

    # 已下架商品的缩略图随包发布；仍在售的走官网地址（浏览器懒加载）
    thumbs_src = web_dir / "thumbs"
    if thumbs_src.exists():
        shutil.copytree(thumbs_src, target_dir / "thumbs", dirs_exist_ok=True)

    # index.html: same skeleton, plus a tiny portable switch (no data inline)
    html = (web_dir / "index.html").read_text(encoding="utf-8")
    flag = '<script>window.UNIQLO_WEB_CONFIG = { portable: true };</script>\n  '
    # 注意：资源带 ?v= 缓存参数，marker 不能包含收尾引号
    marker = '<script src="./assets/app.js'
    if marker in html:
        html = html.replace(marker, flag + marker, 1)
    (target_dir / "index.html").write_text(html, encoding="utf-8")

    # data/**.json -> data/**.js (window.__UQ_DATA registry)
    data_src = web_dir / "data"
    data_dst = target_dir / "data"
    converted = 0
    total_bytes = 0
    for source in sorted(data_src.rglob("*.json")):
        relative = source.relative_to(data_src).as_posix()
        destination = (data_dst / relative).with_suffix(".js")
        destination.parent.mkdir(parents=True, exist_ok=True)
        text = source.read_text(encoding="utf-8")
        # U+2028 / U+2029 are legal JSON but historically break JS literals
        text = text.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
        destination.write_text(
            'window.__UQ_DATA=window.__UQ_DATA||{};window.__UQ_DATA['
            + json.dumps(relative, ensure_ascii=False)
            + "]="
            + text
            + ";\n",
            encoding="utf-8",
        )
        converted += 1
        total_bytes += destination.stat().st_size

    (target_dir / PORTABLE_README).write_text(
        _portable_readme(target_dir.name), encoding="utf-8"
    )

    result: dict[str, Any] = {
        "directory": str(target_dir),
        "converted_files": converted,
        "data_bytes": total_bytes,
        "zip_path": "",
        "zip_bytes": 0,
    }
    if zip_path is not None:
        result.update(_zip_directory(target_dir, Path(zip_path)))
    return result


def _portable_readme(folder_name: str) -> str:
    return f"""UNIQLO 四地区商品目录 —— 便携版（离线）
=========================================

怎么用
------
1. 解压整个 {folder_name} 文件夹（不要只挑 index.html）。
2. 双击 index.html，用 Chrome / Edge / Firefox 打开即可。
   无需 Python、无需本地服务器、无需联网。

为什么双击也能用
----------------
普通版用 fetch() 读取 data/*.json，浏览器在 file:// 下会以安全策略拦截；
便携版把同样的数据改写成 data/*.js（写入 window.__UQ_DATA 注册表），
再用 <script> 按需加载，因此不受同源限制。页面结构与交互与联网版一致。

目录内容
--------
index.html            页面骨架（不含商品数据）
assets/styles.css     样式
assets/app.js         检索 / 筛选 / 按需加载逻辑
data/**.js            全部数据（manifest / summary / taxonomy / 索引 / 分区）
downloads/*.xlsx      与网页同源的 Excel 工作簿

注意
----
* 首次打开某个市场或展开某条记录的“完整记录”时会加载对应 data/*.js，
  文件较大时有一次短暂等待，属于正常现象。
* 如果浏览器提示“无法访问此文件”，请确认解压完整、且 data 目录与 index.html 同级。
* 商品价格保留各市场本地币种（GBP / AUD / USD / CNY），不做跨币种比较。
* 数据来自各市场官网公开页面，采集时间见页面顶部。
"""


def _zip_directory(source_dir: Path, zip_path: Path) -> dict[str, Any]:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    arc_root = source_dir.name
    with zipfile.ZipFile(
        zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as archive:
        for path in sorted(source_dir.rglob("*")):
            if path.is_file():
                archive.write(path, f"{arc_root}/{path.relative_to(source_dir).as_posix()}")
    return {
        "zip_path": str(zip_path),
        "zip_bytes": zip_path.stat().st_size,
    }


def validate_portable_bundle(target_dir: Path) -> dict[str, Any]:
    """Verify the portable copy is self-sufficient for ``file://`` use."""
    target_dir = Path(target_dir)
    problems: list[str] = []
    if not (target_dir / "index.html").exists():
        return {"ok": False, "problems": ["index.html missing"], "data_files": 0}
    html = (target_dir / "index.html").read_text(encoding="utf-8")
    if "portable: true" not in html and "portable:true" not in html:
        problems.append("index.html does not switch on portable mode")
    if "assets/app.js" not in html:
        problems.append("index.html does not reference assets/app.js")

    for required in ("assets/styles.css", "assets/app.js", PORTABLE_README):
        if not (target_dir / required).exists():
            problems.append(f"missing {required}")

    manifest_js = target_dir / "data" / "manifest.js"
    if not manifest_js.exists():
        problems.append("data/manifest.js missing")
        return {"ok": False, "problems": problems, "data_files": 0}
    body = manifest_js.read_text(encoding="utf-8")
    if 'window.__UQ_DATA' not in body or '"manifest.json"' not in body:
        problems.append("data/manifest.js does not register itself in window.__UQ_DATA")
    records_declared = None
    try:
        payload = json.loads(body[body.index("]=") + 2:].rstrip().rstrip(";"))
        records_declared = payload.get("total_records")
        if payload.get("schema_version") != WEB_SCHEMA_VERSION:
            problems.append("manifest.js has an unexpected schema_version")
        for part in payload.get("partitions", []):
            relative = str(part.get("path") or "").replace(".json", ".js")
            target = target_dir / "data" / relative
            if not target.exists():
                problems.append(f"missing portable partition: {relative}")
            elif target.stat().st_size == 0:
                problems.append(f"empty portable partition: {relative}")
        for index in payload.get("search_index", []):
            relative = str(index.get("path") or "").replace(".json", ".js")
            if not (target_dir / "data" / relative).exists():
                problems.append(f"missing portable index: {relative}")
    except (ValueError, json.JSONDecodeError) as error:
        problems.append(f"manifest.js is not parseable: {error}")

    # no leftover JSON in the portable data dir (it would not load over file://)
    leftovers = list((target_dir / "data").rglob("*.json")) if (target_dir / "data").exists() else []
    for leftover in leftovers:
        problems.append(f"portable data dir still contains JSON: {leftover.name}")

    data_files = len(list((target_dir / "data").rglob("*.js"))) if (target_dir / "data").exists() else 0
    return {
        "ok": not problems,
        "problems": problems,
        "data_files": data_files,
        "records": records_declared,
    }


def validate_web_catalogue(web_dir: Path) -> dict[str, Any]:
    """Re-read the generated tree and verify every declared path resolves.

    Used by the CLI after generation and by the test-suite; a partition that is
    declared but missing must be reported instead of looking like "no products".
    """
    web_dir = Path(web_dir)
    problems: list[str] = []
    manifest_path = web_dir / "data" / "manifest.json"
    if not manifest_path.exists():
        return {"ok": False, "problems": ["data/manifest.json missing"], "record_sum": 0}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    for required in ("index.html", "assets/styles.css", "assets/app.js",
                     "data/summary.json", "data/taxonomy.json", "data/thumbnails.json"):
        if not (web_dir / required).exists():
            problems.append(f"missing {required}")

    thumbs_rel = (manifest.get("thumbnails") or {}).get("path") or "thumbnails.json"
    thumb_file = web_dir / "data" / thumbs_rel
    if thumb_file.exists():
        try:
            thumb_map = json.loads(thumb_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            problems.append(f"thumbnails file is not valid JSON: {thumbs_rel}")
            thumb_map = {}
        for key, info in list(thumb_map.items())[:100000]:
            local = (info or {}).get("local")
            if local and not (web_dir / local).exists():
                problems.append(f"missing bundled thumbnail for {key}: {local}")
                if len(problems) > 40:
                    break

    record_sum = 0
    for part in manifest.get("partitions", []):
        rel = part.get("path") or ""
        if not rel or rel.startswith("/") or "://" in rel:
            problems.append(f"partition path must be relative: {rel!r}")
            continue
        target = web_dir / "data" / rel
        if not target.exists():
            problems.append(f"missing partition file: {rel}")
            continue
        try:
            records = json.loads(target.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            problems.append(f"partition is not valid JSON: {rel}")
            continue
        if len(records) != part.get("record_count"):
            problems.append(
                f"partition {rel} declares {part.get('record_count')} records but contains {len(records)}"
            )
        record_sum += len(records)

    for index in manifest.get("search_index", []):
        parts = index.get("parts") or [index.get("path") or ""]
        for rel in parts:
            if not (web_dir / "data" / rel).exists():
                problems.append(f"missing search index: {rel}")

    if manifest.get("partition_record_sum") != record_sum:
        problems.append(
            f"manifest partition_record_sum={manifest.get('partition_record_sum')} "
            f"but files contain {record_sum}"
        )
    if manifest.get("total_records") != record_sum:
        problems.append(
            f"manifest total_records={manifest.get('total_records')} but partitions contain {record_sum}"
        )
    return {"ok": not problems, "problems": problems, "record_sum": record_sum}


def _build_summary(
    store,
    rows: Sequence[Mapping[str, Any]],
    markets: Mapping[str, Market],
    market_reports: Mapping[str, Any],
    generated_at: str,
) -> dict[str, Any]:
    by_region: dict[str, int] = defaultdict(int)
    by_department: dict[str, int] = defaultdict(int)
    by_stock: dict[str, int] = defaultdict(int)
    by_parse: dict[str, int] = defaultdict(int)
    priced = 0
    for row in rows:
        by_region[row.get("region_code") or "NA"] += 1
        by_department[row.get("department") or "unknown"] += 1
        by_stock[row.get("stock_status") or "unknown"] += 1
        by_parse[row.get("parse_status") or "unknown"] += 1
        if row.get("price_current") is not None:
            priced += 1
    total = len(rows)
    product_count = store.count_products()

    # Fallback source for the product counters: when artefacts are rebuilt
    # without a crawl (--web-only) the per-market report has no counts, so read
    # them back from the products table instead of showing zeros in the overview.
    products_in_db = {
        row["region_code"]: int(row["n"])
        for row in store.conn.execute(
            "SELECT region_code, COUNT(*) AS n FROM products GROUP BY region_code"
        )
    }
    products_ok_in_db = {
        row["region_code"]: int(row["n"])
        for row in store.conn.execute(
            "SELECT region_code, COUNT(*) AS n FROM products "
            "WHERE parse_status='ok' GROUP BY region_code"
        )
    }

    market_blocks = []
    completeness_warnings: list[str] = []
    for region, market in markets.items():
        report = market_reports.get(region)
        status = getattr(report, "status", "not_run")
        discovered = getattr(report, "products_discovered", 0) or products_in_db.get(region, 0)
        parsed = getattr(report, "products_parsed", 0) or products_ok_in_db.get(region, 0)
        failed = getattr(report, "products_failed", 0)
        market_blocks.append(
            {
                "code": region,
                "name": market.name,
                "currency_code": market.currency_code,
                "site_origin": market.site_origin,
                "status": status,
                "variants": by_region.get(region, 0),
                "products_discovered": discovered,
                "products_ok": parsed,
                "products_failed": failed,
                "price_coverage": getattr(report, "price_coverage", 0.0),
                "stock_coverage": getattr(report, "stock_coverage", 0.0),
                "robots_note": getattr(report, "robots_note", ""),
                "notes": getattr(report, "notes", [])[:6],
            }
        )
        if status in ("blocked_by_policy", "failed", "empty"):
            completeness_warnings.append(
                f"{region}: collection status is '{status}' - the catalogue is not fully covered"
            )
        elif failed:
            completeness_warnings.append(
                f"{region}: {failed} products could not be parsed"
            )

    return {
        "schema_version": WEB_SCHEMA_VERSION,
        "generated_at": generated_at,
        "totals": {
            "variants": total,
            "products": product_count,
            "price_coverage": round(priced / total, 4) if total else 0.0,
        },
        "by_region": dict(by_region),
        "by_department": dict(sorted(by_department.items(), key=lambda item: -item[1])),
        "by_stock_status": dict(by_stock),
        "by_parse_status": dict(by_parse),
        "markets": market_blocks,
        "completeness_warnings": completeness_warnings,
        "definitions": {
            "is_listed": "product appears in the current public catalogue listing",
            "stock_status": "variant level availability reported by the official data source",
            "variant_key": "project-internal key (not an official SKU)",
            "price_scope": "prices stay in the local currency; currencies are never mixed",
        },
    }


def _build_taxonomy(
    store,
    rows: Sequence[Mapping[str, Any]],
    region_order: Sequence[str],
    markets: Mapping[str, Market],
) -> dict[str, Any]:
    """Build the category tree from discovered nodes, with per-node record counts."""
    counts_by_path: dict[str, int] = defaultdict(int)
    for row in rows:
        key = (row.get("region_code") or "") + "|" + (row.get("category_path") or "")
        counts_by_path[key] += 1

    regions: list[dict[str, Any]] = []
    for region in region_order:
        market = markets.get(region)
        nodes = [
            dict(row)
            for row in store.conn.execute(
                "SELECT * FROM categories WHERE region_code=? ORDER BY level, node_key",
                (region,),
            )
        ]
        tree = _nest(nodes, region, counts_by_path)
        if not tree:
            # fall back to the department split observed in the records themselves
            departments: dict[str, int] = defaultdict(int)
            for row in rows:
                if (row.get("region_code") or "") != region:
                    continue
                departments[row.get("department") or "unknown"] += 1
            tree = [
                {
                    "id": _slug(name),
                    "name": name,
                    "level": 1,
                    "record_count": count,
                    "children": [],
                }
                for name, count in sorted(departments.items(), key=lambda item: -item[1])
            ]
        regions.append(
            {
                "code": region,
                "name": market.name if market else region,
                "currency_code": market.currency_code if market else "",
                "nodes": tree,
            }
        )
    return {
        "schema_version": WEB_SCHEMA_VERSION,
        "source": "catalogue API aggregations tree (genders/classes/categories/subcategories)",
        "count_semantics": "record_count is the number of products the catalogue reports for the "
                           "node (not variants); own_record_count is the node's own listing count, "
                           "child_sum is the sum of its children (children overlap, so child_sum "
                           "can exceed the true unique count), count_source says which one was used. "
                           "Department counts come from a department-level catalogue query, so "
                           "summing them can exceed the market total (unisex items are listed "
                           "under both 女装 and 男装).",
        "regions": regions,
    }


def _nest(
    nodes: Sequence[Mapping[str, Any]],
    region: str,
    counts_by_path: Mapping[str, int],
) -> list[dict[str, Any]]:
    if not nodes:
        return []
    by_parent: dict[str | None, list[Mapping[str, Any]]] = defaultdict(list)
    for node in nodes:
        by_parent[node.get("parent_id")].append(node)

    def children_of(parent_id: str | None, depth: int = 0) -> list[dict[str, Any]]:
        out = []
        for node in sorted(by_parent.get(parent_id, []), key=lambda item: item.get("name") or ""):
            own = int(node.get("product_count") or 0)
            name = node.get("name") or ""
            children = children_of(str(node.get("node_id")), depth + 1) if depth < 4 else []
            child_sum = sum(child.get("record_count") or 0 for child in children)
            # A department node has no listing of its own, so its count comes from
            # the catalogue query for the department; only when that is missing do
            # we fall back to the sum of children (which may over-count).
            count = own if own > 0 else child_sum
            source = "catalogue" if own > 0 else ("rollup_children" if child_sum else "none")
            out.append(
                {
                    "id": str(node.get("node_id") or ""),
                    "name": name,
                    "level": int(node.get("level") or depth + 1),
                    "listing_url": node.get("listing_url") or "",
                    "record_count": count,
                    "own_record_count": own,
                    "child_sum": child_sum,
                    "count_source": source,
                    "children": children,
                }
            )
        return out

    roots = children_of(None)
    if roots:
        return roots
    # parents are stored as path ids, so rebuild from path prefixes
    return [
        {
            "id": str(node.get("node_id") or ""),
            "name": node.get("name") or "",
            "level": int(node.get("level") or 1),
            "listing_url": node.get("listing_url") or "",
            "record_count": int(node.get("product_count") or 0),
            "children": [],
        }
        for node in sorted(nodes, key=lambda item: (item.get("level") or 0, item.get("name") or ""))[:400]
    ]

