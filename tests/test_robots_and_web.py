"""robots.txt handling, the China policy gate and the static web catalogue contract."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.adapters.base import MarketplaceReport, ParsedProduct, VariantPayload
from src.builder import build_variant_records
from src.models import Market
from src.storage import Store
from src.utils.robots import parse_robots
from src.web_catalog import (
    _chunk,
    _slug,
    build_portable_bundle,
    build_web_catalogue,
    validate_portable_bundle,
    validate_web_catalogue,
)
from tests.conftest import StubFetcher, load_fixture, make_market

UNIQ_UA = "uniqlo-crawler"


# --------------------------------------------------------------------- robots
def test_global_robots_allows_product_pages():
    rules = parse_robots(load_fixture("uniqlo_com_robots.txt"), host="https://www.uniqlo.com")
    assert rules.allows(
        "https://www.uniqlo.com/uk/en/products/E487518-000/00", UNIQ_UA
    )
    assert rules.allows(
        "https://www.uniqlo.com/uk/api/commerce/v5/en/products?path=37267&limit=100", UNIQ_UA
    )


def test_china_robots_disallows_everything_for_generic_crawlers():
    rules = parse_robots(load_fixture("uniqlo_cn_robots.txt"), host="https://www.uniqlo.cn")
    assert rules.allows("https://www.uniqlo.cn/", UNIQ_UA) is False
    assert rules.allows("https://www.uniqlo.cn/product-detail.html?productCode=u0000000067702",
                        UNIQ_UA) is False


def test_robots_specific_user_agent_wins():
    text = """
User-Agent: Googlebot
Allow: /

User-Agent: *
Disallow: /
"""
    rules = parse_robots(text, host="https://example.test")
    assert rules.allows("https://example.test/x", "Googlebot/2.1") is True
    assert rules.allows("https://example.test/x", UNIQ_UA) is False


def test_robots_wildcards_and_allow_overrides():
    text = """
User-Agent: *
Disallow: /*/*/cart
Allow: /uk/en/cart
Disallow: /*?sizeCodes=
"""
    rules = parse_robots(text, host="https://www.uniqlo.com")
    assert rules.allows("https://www.uniqlo.com/uk/en/cart", UNIQ_UA) is True
    assert rules.allows("https://www.uniqlo.com/au/en/cart", UNIQ_UA) is False
    assert rules.allows("https://www.uniqlo.com/uk/en/products?sizeCodes=003", UNIQ_UA) is False
    assert rules.allows("https://www.uniqlo.com/uk/en/products/E1-000/00", UNIQ_UA) is True


# ------------------------------------------------------------ web catalogue
def _seed_store(tmp_path: Path) -> Store:
    store = Store(tmp_path / "db.sqlite")
    market = make_market()
    for key, department, color, size, stock in [
        ("E487518-000", "Women", "09", "003", "in_stock"),
        ("E487518-000", "Women", "09", "004", "out_of_stock"),
        ("E400001-000", "Accessories", "00", "999", "unknown"),
    ]:
        parsed = ParsedProduct(
            region_code="UK",
            product_url_key=key,
            product_name=f"Product {key}",
            department=department,
            category_path=f"UK > {department}",
            product_url=f"https://www.uniqlo.com/uk/en/products/{key}/00",
            source_listing_url="https://www.uniqlo.com/uk/api/commerce/v5/en/products?path=",
            variants=[
                VariantPayload(
                    color_display_code=color,
                    color_name="BLACK",
                    size_display_code=size,
                    size_label="S",
                    price_current=59.9 if stock != "unknown" else None,
                    stock_status=stock,
                    is_purchasable=stock == "in_stock",
                    official_sku="12345678",
                )
            ],
        )
        for record in build_variant_records(parsed, market, captured_at="2026-01-01T00:00:00Z"):
            store.upsert_variant(record)
    return store


def test_web_catalogue_is_manifest_driven_and_external(tmp_path):
    store = _seed_store(tmp_path)
    workbook = tmp_path / "uniqlo_current_all_markets.xlsx"
    workbook.write_bytes(b"fake-xlsx")
    markets = {"UK": make_market()}
    reports = {"UK": MarketplaceReport(region_code="UK", adapter="uniqlo_global", status="ok")}

    manifest = build_web_catalogue(
        store,
        output_dir=tmp_path,
        workbook_path=workbook,
        region_order=["UK"],
        run_id="test-run",
        config_version="1",
        program_version="test",
        markets=markets,
        market_reports=reports,
    )
    store.close()
    web = tmp_path / "web"

    assert manifest["total_records"] == 3
    assert manifest["partition_record_sum"] == 3
    assert manifest["schema_version"] == 1
    assert manifest["generated_at"]

    # required separated files
    for relative in (
        "index.html",
        "assets/styles.css",
        "assets/app.js",
        "data/manifest.json",
        "data/summary.json",
        "data/taxonomy.json",
        "data/search-index/UK.json",
        "downloads/uniqlo_current_all_markets.xlsx",
    ):
        assert (web / relative).exists(), relative

    # the HTML shell must not embed record data
    html = (web / "index.html").read_text(encoding="utf-8")
    assert "UK|E487518-000|09|003" not in html
    assert "Product E487518-000" not in html
    assert "./assets/app.js" in html
    assert "./assets/styles.css" in html
    assert html.count("<li") < 20  # only the static template entry

    # app.js must be path-agnostic (paths come from the manifest)
    app_js = (web / "assets" / "app.js").read_text(encoding="utf-8")
    assert "data/manifest.json" in app_js
    assert "records/UK" not in app_js

    # search index entries point at real partition files
    index = json.loads((web / "data" / "search-index" / "UK.json").read_text(encoding="utf-8"))
    assert len(index) == 3
    for entry in index:
        assert entry["partition"].startswith("records/UK/")
        assert (web / "data" / entry["partition"]).exists()
        assert entry["variant_key"].startswith("UK|")
        # identifiers used by the UI search must be present in the light index
        for key in ("cn_product_code", "cn_variant_code", "official_sku", "official_l2_id"):
            assert key in entry
        assert entry["cn_variant_code"] in (None, "")  # UK rows have no CN variant code

    # every partition path is relative so a sub-directory deployment works
    for part in manifest["partitions"]:
        assert not part["path"].startswith("/")
        assert "://" not in part["path"]

    validation = validate_web_catalogue(web)
    assert validation["ok"] is True, validation["problems"]
    assert validation["record_sum"] == 3


def test_missing_partition_is_reported_not_silently_empty(tmp_path):
    store = _seed_store(tmp_path)
    workbook = tmp_path / "wb.xlsx"
    workbook.write_bytes(b"x")
    build_web_catalogue(
        store,
        output_dir=tmp_path,
        workbook_path=workbook,
        region_order=["UK"],
        run_id="r",
        config_version="1",
        program_version="t",
        markets={"UK": make_market()},
        market_reports={"UK": MarketplaceReport(region_code="UK", adapter="uniqlo_global", status="ok")},
    )
    store.close()
    web = tmp_path / "web"
    manifest = json.loads((web / "data" / "manifest.json").read_text(encoding="utf-8"))
    victim = web / "data" / manifest["partitions"][0]["path"]
    victim.unlink()

    validation = validate_web_catalogue(web)
    assert validation["ok"] is False
    assert any("missing partition" in problem for problem in validation["problems"])


def test_partition_path_rejects_absolute_paths(tmp_path):
    web = tmp_path / "web"
    (web / "data").mkdir(parents=True)
    for relative in ("index.html", "assets/styles.css", "assets/app.js",
                     "data/summary.json", "data/taxonomy.json"):
        (web / relative).parent.mkdir(parents=True, exist_ok=True)
        (web / relative).write_text("{}", encoding="utf-8")
    manifest = {
        "schema_version": 1,
        "total_records": 0,
        "partition_record_sum": 0,
        "partitions": [{"path": "/etc/passwd", "record_count": 0}],
        "search_index": [],
    }
    (web / "data" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    validation = validate_web_catalogue(web)
    assert validation["ok"] is False
    assert any("relative" in problem for problem in validation["problems"])


def test_partition_chunking_respects_limits():
    rows = [{"variant_key": f"UK|E{i}-000|09|003", "region_code": "UK"} for i in range(25)]
    chunks = _chunk(rows)
    assert sum(len(chunk) for chunk in chunks) == 25
    assert all(len(chunk) <= 4000 for chunk in chunks)


def test_slug_is_filesystem_safe():
    assert _slug("Women") == "women"
    assert _slug("Women / Men") == "women-men"
    assert _slug("") == "unknown"
    assert "/" not in _slug("a/b")


def test_portable_bundle_loads_without_http(tmp_path):
    store = _seed_store(tmp_path)
    workbook = tmp_path / "wb.xlsx"
    workbook.write_bytes(b"x")
    build_web_catalogue(
        store,
        output_dir=tmp_path,
        workbook_path=workbook,
        region_order=["UK"],
        run_id="r",
        config_version="1",
        program_version="t",
        markets={"UK": make_market()},
        market_reports={"UK": MarketplaceReport(region_code="UK", adapter="uniqlo_global", status="ok")},
    )
    store.close()

    target = tmp_path / "uniqlo_web_portable"
    archive = tmp_path / "uniqlo_web_portable.zip"
    result = build_portable_bundle(
        tmp_path / "web", workbook, target, zip_path=archive
    )

    assert result["converted_files"] >= 4
    assert archive.exists() and result["zip_bytes"] > 0

    html = (target / "index.html").read_text(encoding="utf-8")
    assert "portable: true" in html
    assert "assets/app.js" in html
    assert "UK|E487518-000|09|003" not in html  # still no data inline

    # every data file is a script wrapper, no JSON left to be blocked by file://
    data_files = sorted((target / "data").rglob("*.js"))
    assert data_files
    assert not list((target / "data").rglob("*.json"))
    manifest_js = (target / "data" / "manifest.js").read_text(encoding="utf-8")
    assert manifest_js.startswith("window.__UQ_DATA=window.__UQ_DATA||{};")
    assert '"manifest.json"' in manifest_js
    assert '"total_records"' in manifest_js

    # app.js must contain the portable loader branch
    app_js = (target / "assets" / "app.js").read_text(encoding="utf-8")
    assert "loadScriptData" in app_js
    assert "window.__UQ_DATA" in app_js

    validation = validate_portable_bundle(target)
    assert validation["ok"] is True, validation["problems"]
    assert validation["records"] == 3

    # the archive keeps one top-level folder so unzipping stays tidy
    import zipfile

    with zipfile.ZipFile(archive) as bundle:
        names = bundle.namelist()
    assert all(name.startswith("uniqlo_web_portable/") for name in names)
    assert "uniqlo_web_portable/index.html" in names


def test_portable_validation_flags_missing_data(tmp_path):
    target = tmp_path / "uniqlo_web_portable"
    (target / "assets").mkdir(parents=True)
    (target / "data").mkdir(parents=True)
    (target / "index.html").write_text(
        '<script>window.UNIQLO_WEB_CONFIG = { portable: true };</script>'
        '<script src="./assets/app.js"></script>',
        encoding="utf-8",
    )
    (target / "assets" / "app.js").write_text("", encoding="utf-8")
    (target / "assets" / "styles.css").write_text("", encoding="utf-8")
    validation = validate_portable_bundle(target)
    assert validation["ok"] is False
    assert any("manifest.js" in problem for problem in validation["problems"])


def test_summary_falls_back_to_database_for_product_counts(tmp_path):
    """--web-only rebuilds have no crawl report; the overview must not show 0."""
    from src.builder import build_product_record
    from src.web_catalog import _build_summary

    store = _seed_store(tmp_path)
    records = []
    parsed = ParsedProduct(
        region_code="UK",
        product_url_key="E487518-000",
        product_name="Test",
        department="Women",
        category_path="WOMEN > Outerwear",
        product_url="https://www.uniqlo.com/uk/en/products/E487518-000/00",
        source_listing_url="https://www.uniqlo.com/uk/api/commerce/v5/en/products?path=",
        variants=[
            VariantPayload(color_display_code="09", size_display_code="003", size_label="S",
                           price_current=59.9, stock_status="in_stock", is_purchasable=True)
        ],
    )
    from src.builder import build_variant_records

    records = build_variant_records(parsed, make_market(), captured_at="2026-01-01T00:00:00Z")
    for record in records:
        store.upsert_variant(record, run_id="r")
    store.upsert_product(
        build_product_record(records, region_code="UK", product_key="UK|E487518-000")
    )

    # a report without any crawl counters (what --web-only builds)
    report = MarketplaceReport(region_code="UK", adapter="uniqlo_global", status="rebuilt_from_db")
    summary = _build_summary(
        store, [dict(row) for row in store.iter_variants()], {"UK": make_market()},
        {"UK": report}, "2026-01-01T00:00:00Z",
    )
    store.close()
    block = summary["markets"][0]
    assert block["products_discovered"] == 1, "发现商品不能为 0"
    assert block["products_ok"] == 1

def test_large_search_index_is_sharded(tmp_path):
    from src.web_catalog import _shard_entries

    entries = [{"variant_key": f"UK|E{i:06d}-000|09|003", "product_name": "x" * 50}
               for i in range(2000)]
    shards = _shard_entries(entries, 100_000)
    assert len(shards) > 1
    assert sum(len(shard) for shard in shards) == 2000
    for shard in shards:
        size = len(json.dumps(shard, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        assert size <= 100_000 * 1.05
    # a single shard when everything fits
    assert len(_shard_entries(entries[:5], 10_000_000)) == 1

def test_skip_workbook_hides_the_download(tmp_path):
    """--no-web-workbook: hosts with a 25 MiB per-file cap need the xlsx left out."""
    store = _seed_store(tmp_path)
    workbook = tmp_path / "wb.xlsx"
    workbook.write_bytes(b"x" * 1000)
    manifest = build_web_catalogue(
        store,
        output_dir=tmp_path,
        workbook_path=workbook,
        region_order=["UK"],
        run_id="r",
        config_version="1",
        program_version="t",
        markets={"UK": make_market()},
        market_reports={"UK": MarketplaceReport(region_code="UK", adapter="uniqlo_global", status="ok")},
        skip_workbook=True,
    )
    store.close()
    assert manifest["downloads"]["workbook"] == ""
    assert manifest["downloads"]["bytes"] == 0
    assert not list((tmp_path / "web" / "downloads").glob("*.xlsx"))
    validation = validate_web_catalogue(tmp_path / "web")
    assert validation["ok"] is True, validation["problems"]
