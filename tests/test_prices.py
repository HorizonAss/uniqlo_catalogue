"""Price handling: numeric parsing, discount maths, promo vs base, missing values."""

from __future__ import annotations

import copy

import pytest

from src import normalizer as nm
from src.adapters.base import CatalogItem
from src.adapters.uniqlo_global import UniqloGlobalAdapter
from src.discovery import build_adapter
from tests.conftest import StubFetcher, load_fixture, make_market


def test_coerce_decimal_accepts_numbers_and_plain_numeric_strings():
    assert nm.coerce_decimal(59.9) == 59.9
    assert nm.coerce_decimal("59.90") == 59.9
    assert nm.coerce_decimal("1,299.00") == 1299.0
    assert nm.coerce_decimal(0) == 0.0


def test_coerce_decimal_rejects_currency_symbols_and_promo_copy():
    for value in ["£59.90", "was £79.90", "$", "free", "", None, True, float("nan")]:
        assert nm.coerce_decimal(value) is None, value


def test_missing_price_is_none_and_never_zero():
    assert nm.coerce_decimal(None) is None
    assert nm.format_price_text(None, "GBP") == ""


def test_format_price_text_keeps_currency_and_two_decimals():
    assert nm.format_price_text(59.9, "GBP") == "GBP 59.90"
    assert nm.format_price_text(1299, "JPY") == "JPY 1299.00"


@pytest.mark.parametrize(
    "current,original,expected",
    [
        (59.9, 79.9, 25.03),
        (59.9, 59.9, 0.0),
        (None, 59.9, None),
        (59.9, None, None),
        (80.0, 59.9, None),  # current above original is inconsistent -> no claim
        (59.9, 0, None),
    ],
)
def test_discount_percent(current, original, expected):
    assert nm.discount_percent(current, original) == expected


def _adapter(payload):
    market = make_market()
    fetcher = StubFetcher({"l2s": payload})
    config = {"http": {"page_size": 100}, "low_stock_quantity": 5}
    return UniqloGlobalAdapter(market, fetcher, None, config)


def _catalog_item():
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


def test_promo_price_becomes_current_and_base_becomes_original():
    payload = copy.deepcopy(load_fixture("uk_product_l2s.json"))
    first_id = payload["result"]["l2s"][0]["l2Id"]
    payload["result"]["prices"][first_id]["promo"] = {
        "currency": {"code": "GBP", "symbol": "£"},
        "value": 39.9,
    }
    adapter = _adapter(payload)
    parsed = adapter.parse_product(_catalog_item())
    parsed = adapter.fetch_variants(parsed)
    variant = parsed.variants[0]
    assert variant.price_current == 39.9
    assert variant.price_sale == 39.9
    assert variant.price_original == 59.9
    assert variant.price_text == "GBP 39.90"


def test_base_price_is_current_when_no_promo_exists():
    adapter = _adapter(load_fixture("uk_product_l2s.json"))
    parsed = adapter.fetch_variants(adapter.parse_product(_catalog_item()))
    variant = parsed.variants[0]
    assert variant.price_sale is None
    assert variant.price_current == variant.price_original == 59.9
    # lowest_price_30d must stay empty: it is not the current price
    assert variant.lowest_price_30d is None


def test_variant_count_equals_source_l2_count_not_a_cartesian_product():
    payload = load_fixture("uk_product_l2s.json")
    source_count = len(payload["result"]["l2s"])
    adapter = _adapter(payload)
    parsed = adapter.fetch_variants(adapter.parse_product(_catalog_item()))
    assert len(parsed.variants) == source_count
    # the source product lists more colours x sizes than the l2 matrix contains
    assert source_count < 3 * 7
