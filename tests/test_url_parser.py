"""URL parsing: both URL families, leading zeros, path suffixes, de-duplication."""

from __future__ import annotations

import pytest

from src.utils.urls import (
    build_variant_url,
    extract_product_links,
    is_cn_product_code,
    is_global_product_key,
    normalize_product_url,
    parse_product_url,
)


def test_global_url_codes_stay_strings():
    parsed = parse_product_url(
        "https://www.uniqlo.com/uk/en/products/E487518-000/00"
        "?colorDisplayCode=09&sizeDisplayCode=003"
    )
    assert parsed is not None
    assert parsed.kind == "global"
    assert parsed.product_url_key == "E487518-000"
    assert parsed.price_group == "00"
    assert parsed.color_display_code == "09"
    assert parsed.size_display_code == "003"
    # leading zeros must survive as text
    assert isinstance(parsed.color_display_code, str)
    assert parsed.color_display_code != "9"
    assert parsed.canonical == "https://www.uniqlo.com/uk/en/products/E487518-000/00"


def test_global_url_without_variant_parameters():
    parsed = parse_product_url("https://www.uniqlo.com/us/en/products/E486172-000/00")
    assert parsed is not None
    assert parsed.color_display_code is None
    assert parsed.size_display_code is None
    assert parsed.market == "us"


def test_path_suffix_is_not_assumed_to_be_00():
    parsed = parse_product_url("https://www.uniqlo.com/uk/en/products/E487518-000/01")
    assert parsed is not None
    assert parsed.price_group == "01"


def test_au_kids_size_code_is_preserved():
    parsed = parse_product_url(
        "https://www.uniqlo.com/au/en/products/E483419-000/00"
        "?colorDisplayCode=55&sizeDisplayCode=130"
    )
    assert parsed is not None
    assert parsed.size_display_code == "130"
    assert parsed.color_display_code == "55"


def test_china_product_url_uses_its_own_schema():
    parsed = parse_product_url(
        "https://www.uniqlo.cn/product-detail.html?productCode=u0000000067702"
    )
    assert parsed is not None
    assert parsed.kind == "cn"
    assert parsed.product_url_key == "u0000000067702"
    assert parsed.price_group == ""


def test_non_product_urls_are_rejected():
    for url in [
        "https://www.uniqlo.com/uk/en/women/outerwear",
        "https://www.uniqlo.com/uk/en/",
        "https://www.uniqlo.cn/c/12345",
        "",
        "not a url",
    ]:
        assert parse_product_url(url) is None, url


def test_variant_url_keeps_existing_parameters_and_leading_zeros():
    built = build_variant_url(
        "https://www.uniqlo.com/uk/en/products/E487518-000/00",
        color_display_code="09",
        size_display_code="003",
    )
    assert built.endswith("?colorDisplayCode=09&sizeDisplayCode=003")
    parsed = parse_product_url(built)
    assert parsed.color_display_code == "09"
    assert parsed.size_display_code == "003"


def test_variant_url_without_codes_returns_plain_product_url():
    base = "https://www.uniqlo.com/uk/en/products/E487518-000/00"
    assert build_variant_url(base, color_display_code=None, size_display_code=None) == base


def test_normalisation_dedupes_only_variant_parameters():
    a = normalize_product_url("https://www.uniqlo.com/uk/en/products/E487518-000/00/")
    b = normalize_product_url("https://www.uniqlo.com/uk/en/products/E487518-000/00")
    assert a == b

    c = normalize_product_url(
        "https://www.uniqlo.com/uk/en/products/E487518-000/00?colorDisplayCode=09&sizeDisplayCode=003"
    )
    d = normalize_product_url(
        "https://www.uniqlo.com/uk/en/products/E487518-000/00?sizeDisplayCode=003&colorDisplayCode=09"
    )
    assert c == d
    assert c != a

    # unrelated tracking parameters are dropped for de-duplication
    e = normalize_product_url(
        "https://www.uniqlo.com/uk/en/products/E487518-000/00?utm_source=x&colorDisplayCode=09"
    )
    f = normalize_product_url(
        "https://www.uniqlo.com/uk/en/products/E487518-000/00?colorDisplayCode=09"
    )
    assert e == f


def test_extract_product_links_dedupes_and_keeps_only_products():
    urls = [
        "https://www.uniqlo.com/uk/en/products/E487518-000/00",
        "https://www.uniqlo.com/uk/en/products/E487518-000/00/",
        "https://www.uniqlo.com/uk/en/products/E488520-000/00?colorDisplayCode=55",
        "https://www.uniqlo.com/uk/en/women",
    ]
    result = extract_product_links(urls)
    assert len(result) == 2


@pytest.mark.parametrize(
    "value,expected",
    [
        ("E487518-000", True),
        ("e487518-000", False),
        ("E487518-00", False),
        ("", False),
    ],
)
def test_global_product_key_pattern(value, expected):
    assert is_global_product_key(value) is expected


@pytest.mark.parametrize(
    "value,expected",
    [
        ("u0000000067702", True),
        ("U0000000067702", False),
        ("u123", False),
    ],
)
def test_cn_product_code_pattern(value, expected):
    assert is_cn_product_code(value) is expected
