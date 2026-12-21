"""Market normalisation: departments, size types, stock status, record building."""

from __future__ import annotations

import pytest

from src import normalizer as nm
from src.adapters.base import ParsedProduct, VariantPayload
from src.builder import build_product_record, build_variant_records
from src.discovery import build_adapter
from src.models import VARIANT_COLUMNS
from tests.conftest import StubFetcher, load_fixture, make_market


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Women", "Women"),
        ("MEN", "Men"),
        ("Kids", "Kids"),
        ("Baby", "Baby"),
        ("Unisex", "Unisex"),
        ("", "Unknown"),
    ],
)
def test_department_from_gender(raw, expected):
    assert nm.department_from_gender(raw) == expected


@pytest.mark.parametrize(
    "label,gender,expected",
    [
        ("Age7-8(130)", "KIDS", "kids_age"),
        ("Age11-12(150)", "", "kids_age"),
        ("130", "KIDS", "kids"),
        ("S", "WOMEN", "women"),
        ("M", "MEN", "men"),
        ("12-18m", "", "baby_months"),
        ("90", "", "numeric"),
    ],
)
def test_size_type_never_converts_kids_sizes_to_adult_sizes(label, gender, expected):
    assert nm.size_type_from_label(label, gender) == expected


@pytest.mark.parametrize(
    "code,quantity,sales,sales_type,expected",
    [
        ("IN_STOCK", 12, True, "NORMAL", "in_stock"),
        ("IN_STOCK", 2, True, "NORMAL", "low_stock"),
        ("OUT_OF_STOCK", 0, True, "NORMAL", "out_of_stock"),
        ("STOCK_OUT", 0, True, "NORMAL", "out_of_stock"),
        ("UNSEEN_CODE", 0, True, "NORMAL", "out_of_stock"),
        ("UNSEEN_CODE", 4, True, "NORMAL", "low_stock"),
        (None, None, None, None, "unknown"),
        ("SOMETHING_NEW", None, True, "NORMAL", "unknown"),
        (None, None, False, "NORMAL", "not_listed"),
        (None, None, True, "PREORDER", "preorder"),
    ],
)
def test_stock_status_mapping(code, quantity, sales, sales_type, expected):
    status, note = nm.normalise_stock_status(
        code, quantity=quantity, sales=sales, sales_type=sales_type, low_stock_threshold=5
    )
    assert status == expected
    assert status in ("in_stock", "out_of_stock", "low_stock", "preorder", "not_listed", "unknown")
    if expected == "unknown" and code is None:
        assert note


def test_unknown_stock_is_never_presented_as_available():
    _, note = nm.normalise_stock_status(None)
    assert "did not expose availability" in note


def _global_adapter(payload, market_kwargs=None):
    market = make_market(**(market_kwargs or {}))
    fetcher = StubFetcher({"l2s": payload})
    config = {"http": {"page_size": 100}, "low_stock_quantity": 5}
    return build_adapter(market, fetcher, config), market


def test_records_keep_leading_zeros_and_use_project_key():
    adapter, market = _global_adapter(load_fixture("uk_product_l2s.json"))
    parsed = adapter.parse_product(
        _catalog_item_from_fixture()
    )
    parsed = adapter.fetch_variants(parsed)
    records = build_variant_records(parsed, market, captured_at="2026-01-01T00:00:00Z")
    assert records
    first = records[0]
    assert first.get("color_display_code") == "09"
    assert first.get("size_display_code") == "001"
    assert len(first.get("size_display_code")) == 3  # leading zero preserved
    assert first.get("variant_key") == "UK|E487518-000|09|001"
    assert first.get("official_sku") == first.get("official_l2_id")
    assert first.get("is_listed") is True
    # every record has the canonical column set
    assert set(first.values) == set(VARIANT_COLUMNS)


def test_out_of_stock_variant_is_marked_and_not_purchasable():
    adapter, market = _global_adapter(load_fixture("uk_product_l2s.json"))
    parsed = adapter.fetch_variants(adapter.parse_product(_catalog_item_from_fixture()))
    records = build_variant_records(parsed, market, captured_at="2026-01-01T00:00:00Z")
    statuses = {record.get("stock_status") for record in records}
    assert "out_of_stock" in statuses
    for record in records:
        if record.get("stock_status") == "out_of_stock":
            assert record.get("is_purchasable") is False


def test_multi_pld_product_keeps_every_variant_distinct():
    """Trousers expose one l2 per length (PLD) for the same colour+size."""
    import copy

    payload = copy.deepcopy(load_fixture("uk_product_l2s.json"))
    base = payload["result"]["l2s"][0]
    long_entry = copy.deepcopy(base)
    long_entry["l2Id"] = "09990001"
    long_entry["communicationCode"] = "487518-09-001-020"
    long_entry["pld"] = {"code": "PTB020", "displayCode": "020"}
    payload["result"]["l2s"] = [
        {**base, "pld": {"code": "PTB010", "displayCode": "010"}},
        long_entry,
    ]
    payload["result"]["stocks"] = {
        base["l2Id"]: {"statusCode": "IN_STOCK", "quantity": 11},
        "09990001": {"statusCode": "OUT_OF_STOCK", "quantity": 0},
    }
    payload["result"]["prices"] = {
        base["l2Id"]: payload["result"]["prices"][base["l2Id"]],
        "09990001": payload["result"]["prices"][base["l2Id"]],
    }

    adapter, market = _global_adapter(payload)
    parsed = adapter.fetch_variants(adapter.parse_product(_catalog_item_from_fixture()))
    records = build_variant_records(parsed, market, captured_at="2026-01-01T00:00:00Z")

    assert len(records) == 2
    keys = {record.get("variant_key") for record in records}
    assert len(keys) == 2, "同一颜色+尺码的多裤长变体必须使用不同的 variant_key"
    assert all(key.count("|") == 4 for key in keys), keys
    assert {record.get("pld_display_code") for record in records} == {"010", "020"}
    # the two variants keep their own stock state
    assert {record.get("stock_status") for record in records} == {"in_stock", "out_of_stock"}


def test_single_pld_product_keeps_four_part_key():
    adapter, market = _global_adapter(load_fixture("uk_product_l2s.json"))
    parsed = adapter.fetch_variants(adapter.parse_product(_catalog_item_from_fixture()))
    records = build_variant_records(parsed, market, captured_at="2026-01-01T00:00:00Z")
    assert records
    assert all(record.get("variant_key").count("|") == 3 for record in records)
    assert all(record.get("pld_display_code") in ("", None) for record in records)

    variants = [
        VariantPayload(color_display_code="09", size_display_code="003", price_current=59.9,
                       stock_status="in_stock", is_purchasable=True, official_sku="1"),
        VariantPayload(color_display_code="09", size_display_code="004", price_current=None,
                       stock_status="unknown", is_purchasable=None, official_sku="2"),
        VariantPayload(color_display_code="32", size_display_code="003", price_current=69.9,
                       stock_status="out_of_stock", is_purchasable=False, official_sku="3"),
    ]
    parsed = ParsedProduct(
        region_code="UK",
        product_url_key="E487518-000",
        product_name="Test Product",
        department="Women",
        category_path="WOMEN > Outerwear > Jackets",
        product_url="https://www.uniqlo.com/uk/en/products/E487518-000/00",
        source_listing_url="https://www.uniqlo.com/uk/api/commerce/v5/en/products?path=",
        variants=variants,
    )
    market = make_market()
    records = build_variant_records(parsed, market, captured_at="2026-01-01T00:00:00Z")
    product = build_product_record(records, region_code="UK", product_key="UK|E487518-000")
    assert product.values["variant_count"] == 3
    assert product.values["color_count"] == 2
    assert product.values["size_count"] == 2
    assert product.values["price_min_current"] == 59.9
    assert product.values["price_max_current"] == 69.9
    assert product.values["purchasable_variant_count"] == 1
    assert product.values["out_of_stock_variant_count"] == 1
    assert product.values["unknown_stock_variant_count"] == 1


def test_product_without_colour_or_size_is_still_kept():
    parsed = ParsedProduct(
        region_code="UK",
        product_url_key="E400000-000",
        product_name="Accessory",
        department="Accessories",
        category_path="Accessories",
        product_url="https://www.uniqlo.com/uk/en/products/E400000-000/00",
        source_listing_url="https://www.uniqlo.com/uk/api/commerce/v5/en/products?path=",
        variants=[VariantPayload(stock_status="unknown")],
    )
    records = build_variant_records(parsed, make_market())
    assert len(records) == 1
    assert records[0].get("variant_key") == "UK|E400000-000|NA|NA"
    assert records[0].get("color_display_code") in (None, "")


def _catalog_item_from_fixture():
    from src.adapters.base import CatalogItem

    page = load_fixture("uk_catalog_page.json")
    item = page["result"]["items"][0]
    return CatalogItem(
        product_url_key=item["productId"],
        product_url="https://www.uniqlo.com/uk/en/products/%s/00" % item["productId"],
        source_listing_url="https://www.uniqlo.com/uk/api/commerce/v5/en/products?path=",
        category_path="WOMEN > Outerwear > Jackets & Parkas",
        department="Women",
        category_depth=3,
        payload=item,
    )

# ------------------------------------------------- multi-category membership
def test_variant_records_keep_every_category_path():
    """A product listed on several category pages keeps all of them."""
    parsed = ParsedProduct(
        region_code="UK",
        product_url_key="E487518-000",
        product_name="Multi Category Product",
        department="Women",
        category_path="WOMEN > Outerwear > Jackets",
        category_paths=[
            "WOMEN > Outerwear > Jackets",
            "WOMEN > AIRism",
            "WOMEN > Special Collab",
        ],
        product_url="https://www.uniqlo.com/uk/en/products/E487518-000/00",
        source_listing_url="https://www.uniqlo.com/uk/api/commerce/v5/en/products?path=",
        variants=[
            VariantPayload(color_display_code="09", size_display_code="003", price_current=59.9,
                           stock_status="in_stock", is_purchasable=True)
        ],
    )
    records = build_variant_records(parsed, make_market(), captured_at="2026-01-01T00:00:00Z")
    assert records[0].values["category_path"] == "WOMEN > Outerwear > Jackets"
    joined = records[0].values["category_paths"]
    assert joined == "WOMEN > Outerwear > Jackets | WOMEN > AIRism | WOMEN > Special Collab"
    # duplicate paths are folded (the primary path is always included first)
    parsed.category_path = "WOMEN > AIRism"
    parsed.category_paths = ["WOMEN > AIRism", "WOMEN > AIRism"]
    again = build_variant_records(parsed, make_market(), captured_at="2026-01-01T00:00:00Z")
    assert again[0].values["category_paths"] == "WOMEN > AIRism"


def test_search_index_exposes_all_category_paths():
    from src.web_catalog import SEARCH_INDEX_FIELDS, _search_entry

    assert "category_paths" in SEARCH_INDEX_FIELDS
    entry = _search_entry(
        {"variant_key": "UK|E1-000|09|003",
         "category_path": "WOMEN > Outerwear > Jackets",
         "category_paths": "WOMEN > Outerwear > Jackets | WOMEN > AIRism"},
        "UK/women-1.json",
    )
    assert "AIRism" in entry["category_paths"]


def test_cn_thumbnail_picks_highest_other_index():
    from src.thumbnails import parse_cn_image, pick_cn_thumbnail, probe_cn_thumbnail

    urls = [
        "https://www.uniqlo.cn/hmall/test/u1/main/other1/1000/2.jpg",
        "https://www.uniqlo.cn/hmall/test/u1/main/other6/1000/7.jpg",
        "https://www.uniqlo.cn/hmall/test/u1/main/other3/1000/4.jpg",
        "https://www.uniqlo.cn/hmall/test/u1/main/first/561/1.jpg",
    ]
    assert pick_cn_thumbnail(urls).endswith("other6/1000/7.jpg")
    assert parse_cn_image(urls[1]) == (6, 7)
    assert parse_cn_image(urls[3]) is None
    # 同 m 下取 n 更大的一张
    assert pick_cn_thumbnail([urls[1], "https://www.uniqlo.cn/x/main/other6/1000/9.jpg"]).endswith(
        "other6/1000/9.jpg"
    )
    assert pick_cn_thumbnail([]) == ""

    class FakeSession:
        def __init__(self, ok_indexes):
            self.ok_indexes = ok_indexes
            self.calls = []

        def head(self, url, **kwargs):
            self.calls.append(url)
            index = int(url.split("/other")[1].split("/")[0])
            class R:
                status_code = 200 if index in self.ok_indexes else 404
            return R()

    session = FakeSession({1, 2, 3})
    url = probe_cn_thumbnail(session, "u9")
    assert url.endswith("other3/1000/4.jpg")
    assert len(session.calls) == 4, "命中到第一张不存在就停，避免无谓请求"
