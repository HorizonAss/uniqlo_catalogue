"""China adapter: policy switch, category discovery, variants and per-SKU stock."""

from __future__ import annotations

import pytest

from src.adapters.base import CatalogItem
from src.adapters.uniqlo_cn import (
    UniqloCnAdapter,
    _cn_size_type,
    _color_display_code,
    _department,
    _size_display_code,
)
from src.builder import build_variant_records
from src.discovery import build_adapter
from src.models import CategoryNode
from tests.conftest import StubFetcher, load_fixture, make_market

CN_KWARGS = dict(
    code="CN",
    name="China Mainland",
    adapter="uniqlo_cn",
    site_origin="https://www.uniqlo.cn",
    home_url="https://www.uniqlo.cn/",
    market_path="",
    language="zh",
    locale="zh-CN",
    currency_code="CNY",
    currency_symbol="¥",
    api={"base": "https://d.uniqlo.cn/p"},
    templates={
        "product_url": "https://www.uniqlo.cn/product-detail.html?productCode={cn_product_code}",
        "variant_url": "",
    },
)


def _adapter(respect_robots: bool, routes: dict | None = None, robots: str | None = None):
    market = make_market(**CN_KWARGS, respect_robots=respect_robots)
    routes = routes or {}
    fetcher = StubFetcher(routes, robots=robots)
    return UniqloCnAdapter(market, fetcher, None, {"low_stock_quantity": 5}), market, fetcher


# ------------------------------------------------------------------ policy
def test_policy_is_honoured_by_default():
    adapter, _, _ = _adapter(
        respect_robots=True, robots=load_fixture("uniqlo_cn_robots.txt")
    )
    allowed, note = adapter.check_robots()
    assert allowed is False
    assert "Disallow" in note


def test_policy_can_be_overridden_explicitly_and_is_reported():
    adapter, _, _ = _adapter(
        respect_robots=False, robots=load_fixture("uniqlo_cn_robots.txt")
    )
    allowed, note = adapter.check_robots()
    assert allowed is True
    assert note.startswith("OVERRIDE:")
    assert "Disallow" in note
    assert "does not bypass" in note or "No login" in note
    assert adapter.report.robots_status == "override_active"


# -------------------------------------------------------------- discovery
def test_category_tree_uses_official_classification():
    adapter, _, _ = _adapter(
        respect_robots=False, routes={"shop_classification_PC": load_fixture("cn_classification.json")}
    )
    nodes = adapter.discover_categories()
    assert nodes[0].level == 1
    assert nodes[0].name
    categories = [node for node in nodes if node.level == 2]
    assert categories, "expected level-2 categories from the classification tree"
    for node in categories:
        assert node.listing_url.startswith("https://www.uniqlo.cn/c/")
        assert " > " in node.category_path


def test_catalog_pagination_reads_product_cards():
    page = load_fixture("cn_search_page.json")
    adapter, _, fetcher = _adapter(respect_robots=False, routes={"searchWithCategory": page})
    node = CategoryNode(
        region_code="CN",
        level=2,
        node_id="2wouter",
        name="外套",
        parent_id="1",
        path_ids=("1", "2wouter"),
        path_names=("女装", "外套"),
        listing_url="https://www.uniqlo.cn/c/2wouter.html",
    )
    items = list(adapter.iter_catalog([node], max_products=5, max_category_pages=1))
    assert items
    codes = [item.cn_product_code for item in items]
    assert all(code.startswith("u") for code in codes)
    assert items[0].product_url.startswith("https://www.uniqlo.cn/product-detail.html?productCode=")
    assert items[0].category_path == "女装 > 外套"
    assert items[0].department in ("Women", "Men", "Kids", "Baby", "Unisex")
    assert fetcher.posted, "the search endpoint must be called with a JSON body"


# ----------------------------------------------------------------- detail
def _item(code="u0000000067702"):
    return CatalogItem(
        product_url_key="",
        cn_product_code=code,
        product_url=f"https://www.uniqlo.cn/product-detail.html?productCode={code}",
        source_listing_url="https://www.uniqlo.cn/c/2wouter.html",
        category_path="女装 > 外套",
        department="Women",
        category_depth=2,
        payload={"productCode": code, "name4zhCN": "测试商品", "mainPic": "/x.jpg"},
    )


def test_variants_come_from_spu_rows_with_per_sku_stock():
    adapter, _, _ = _adapter(
        respect_robots=False,
        routes={
            "/data/products/spu/": load_fixture("cn_spu.json"),
            "/stock/stock/query/": load_fixture("cn_stock.json"),
        },
    )
    parsed = adapter.fetch_variants(adapter.parse_product(_item()))
    assert len(parsed.variants) == 3
    first = parsed.variants[0]
    # colour code keeps the UNIQLO display form (COL09 -> 09)
    assert first.color_display_code == "09"
    assert first.size_display_code.startswith("00")
    assert first.official_sku, "omsSkuCode must be captured as the official SKU"
    assert first.price_current is not None
    statuses = [variant.stock_status for variant in parsed.variants]
    # expressSkuStocks has priority over the partial bplSitSkuStocks map
    assert statuses == ["out_of_stock", "low_stock", "in_stock"]
    assert [variant.stock_quantity for variant in parsed.variants] == [0, 3, 7]
    assert parsed.source_field_map.get("stock_maps", "").startswith("expressSkuStocks")


def test_records_use_cn_variant_key_and_no_invented_variant_url():
    adapter, market, _ = _adapter(
        respect_robots=False,
        routes={
            "/data/products/spu/": load_fixture("cn_spu.json"),
            "/stock/stock/query/": load_fixture("cn_stock.json"),
        },
    )
    parsed = adapter.fetch_variants(adapter.parse_product(_item()))
    records = build_variant_records(parsed, market, captured_at="2026-01-01T00:00:00Z")
    assert records
    key = records[0].get("variant_key")
    assert key.startswith("CN|u0000000067702|")
    assert records[0].get("cn_product_code") == "u0000000067702"
    assert records[0].get("product_url_key") in (None, "")
    assert records[0].get("variant_url") in (None, "")
    assert records[0].get("currency_code") == "CNY"
    # the variant level identifier is mirrored into a dedicated, searchable column
    assert records[0].get("cn_variant_code") == records[0].get("official_l2_id")
    assert records[0].get("cn_variant_code")
    # the style level productCode stays intact in the URL
    assert "productCode=u0000000067702" in records[0].get("product_url")


def test_missing_spu_is_recorded_not_faked():
    adapter, _, _ = _adapter(respect_robots=False, routes={})
    parsed = adapter.fetch_variants(adapter.parse_product(_item()))
    assert parsed.variants == []
    assert parsed.parse_status == "partial"
    assert any("spu unavailable" in note for note in parsed.notes)


# ------------------------------------------------------------------ helpers
@pytest.mark.parametrize(
    "color_no,style_text,expected",
    [
        ("COL09", "484610/09黑色", "09"),
        ("COL32", "", "32"),
        # multi-style products: the style prefix must not leak into the colour code
        ("COL99", "487318/09黑色", "99"),
        ("XX", "", "XX"),
    ],
)
def test_color_display_code(color_no, style_text, expected):
    assert _color_display_code(color_no, {"styleText": style_text}) == expected


def test_two_colours_of_different_styles_do_not_collide():
    """One CN product can group styles 484610/487318 whose colour numbers overlap."""
    import copy

    spu = copy.deepcopy(load_fixture("cn_spu.json"))
    first = spu["rows"][0]
    twin = copy.deepcopy(first)
    twin["colorNo"] = "COL99"
    twin["style"] = "黑色"
    twin["styleText"] = "487318/09黑色"
    twin["productId"] = "u0000000067702999"
    twin["omsSkuCode"] = "48731809002000"
    twin["skuId"] = 999999
    spu["rows"] = [first, twin]
    stock = load_fixture("cn_stock.json")
    stock["resp"][0]["expressSkuStocks"] = {first["productId"]: 5, twin["productId"]: 0}

    adapter, market, _ = _adapter(
        respect_robots=False,
        routes={"/data/products/spu/": spu, "/stock/stock/query/": stock},
    )
    parsed = adapter.fetch_variants(adapter.parse_product(_item()))
    records = build_variant_records(parsed, market, captured_at="2026-01-01T00:00:00Z")
    keys = {record.get("variant_key") for record in records}
    assert len(keys) == len(records) == 2, keys


@pytest.mark.parametrize(
    "size_no,expected",
    [("SMA002", "002"), ("KAG110", "110"), ("002", "002")],
)
def test_size_display_code(size_no, expected):
    assert _size_display_code(size_no) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("男装/男女同款", "Men"),
        ("女装", "Women"),
        ("童装", "Kids"),
        ("婴幼儿", "Baby"),
        ("", "Unknown"),
    ],
)
def test_department_mapping(text, expected):
    assert _department(text, "Unknown") == expected


@pytest.mark.parametrize(
    "label,expected",
    [
        ("XS", "adult"),
        ("110", "kids_cm"),
        ("110cm", "kids_cm"),
        ("130/60", "kids_age"),
    ],
)
def test_cn_size_type(label, expected):
    assert _cn_size_type(label) == expected


def test_build_adapter_wires_cn():
    market = make_market(**CN_KWARGS, respect_robots=False)
    adapter = build_adapter(market, StubFetcher(), {"low_stock_quantity": 5})
    assert isinstance(adapter, UniqloCnAdapter)

# ------------------------------------------------- CN department (L1) counts
def _cn_search_payload(cards, product_sum, level1_code, level1_name, l2_code, l2_name):
    return {
        "msgCode": None,
        "msg": None,
        "resp": [
            [{"item": ["女装"], "name": "适用性别"}],
            cards,
            {"productSum": product_sum, "pageSize": 25},
            [
                {"categoryLevel": 1, "categoryCode": level1_code, "categoryName": level1_name},
                {"categoryLevel": 2, "categoryCode": l2_code, "categoryName": l2_name},
            ],
            [],
        ],
        "success": True,
        "total": len(cards),
    }


def _card(code):
    return {"productCode": code, "name4zhCN": f"商品{code}", "mainPic": "/x.jpg",
            "gender4zhCN": "女装", "originPrice": 99.0}


def _classification(groups):
    return {"data": groups}


def test_department_count_ignores_pseudo_parent():
    """Some level-2 categories hang under UNIQLOTOP; that must not win the vote."""
    classification = _classification(
        [
            {
                "title": "女装",
                "pk": 1,
                "link": "/newL2_women.html",
                "list": [
                    {"title": "外套", "pk": 11, "link": "/c/2wouter.html", "type": "D"},
                    {"title": "全部商品", "pk": 12, "link": "/c/3bqjdzx.html", "type": "D"},
                ],
            }
        ]
    )
    body_routes = {
        "2wouter": _cn_search_payload([_card("u1"), _card("u2")], 2, "1111WOMEN", "女装全商品",
                                      "2wouter", "外套"),
        "3bqjdzx": _cn_search_payload([_card("u3")], 1, "UNIQLOTOP", "全部商品",
                                      "3bqjdzx", "全部商品"),
        # the department query must be the only source of the L1 count
        "1111WOMEN": _cn_search_payload([], 995, "1111WOMEN", "女装全商品", "1111WOMEN", "女装"),
        "UNIQLOTOP": _cn_search_payload([], 1327, "UNIQLOTOP", "全部商品", "UNIQLOTOP", "全部"),
    }
    market = make_market(**CN_KWARGS, respect_robots=False)
    fetcher = StubFetcher(
        {"shop_classification_PC": classification}, body_routes=body_routes
    )
    adapter = UniqloCnAdapter(market, fetcher, None, {"low_stock_quantity": 5})

    nodes = adapter.discover_categories()
    list(adapter.iter_catalog(nodes, max_products=1))

    departments = [node for node in nodes if node.level == 1]
    assert len(departments) == 1
    assert departments[0].product_count == 995, "部门数量必须来自部门级查询，而不是 UNIQLOTOP"
    codes_queried = [body.get("categoryCode") for _url, body in fetcher.posted if body]
    assert "1111WOMEN" in codes_queried
    assert "UNIQLOTOP" not in codes_queried


def test_taxonomy_uses_rollup_when_own_count_missing(tmp_path):
    """Old databases have department counts of 0 - the tree must not show 0."""
    from src.adapters.base import ParsedProduct, VariantPayload
    from src.builder import build_variant_records
    from src.storage import Store
    from src.web_catalog import _build_taxonomy

    store = Store(tmp_path / "rollup.sqlite")
    market = make_market()
    seeded = ParsedProduct(
        region_code="UK",
        product_url_key="E400001-000",
        product_name="Test",
        department="Women",
        category_path="WOMEN > Outerwear",
        product_url="https://www.uniqlo.com/uk/en/products/E400001-000/00",
        source_listing_url="https://www.uniqlo.com/uk/api/commerce/v5/en/products?path=",
        variants=[
            VariantPayload(color_display_code="09", size_display_code="003", size_label="S",
                           price_current=59.9, stock_status="in_stock", is_purchasable=True)
        ],
    )
    for record in build_variant_records(seeded, market, captured_at="2026-01-01T00:00:00Z"):
        store.upsert_variant(record, run_id="r")
    store.save_categories(
        "UK",
        [
            {"node_key": "g", "level": 1, "node_id": "g", "parent_id": None,
             "name": "WOMEN", "category_path": "WOMEN", "listing_url": "", "product_count": 0},
            {"node_key": "g|c", "level": 2, "node_id": "c", "parent_id": "g",
             "name": "Outerwear", "category_path": "WOMEN > Outerwear",
             "listing_url": "", "product_count": 42},
        ],
    )
    rows = [dict(row) for row in store.iter_variants()]
    tax = _build_taxonomy(store, rows, ["UK"], {"UK": make_market()})
    store.close()
    department = tax["regions"][0]["nodes"][0]
    assert department["record_count"] == 42
    assert department["own_record_count"] == 0
    assert department["child_sum"] == 42
    assert department["count_source"] == "rollup_children"
    assert department["children"][0]["count_source"] == "catalogue"


