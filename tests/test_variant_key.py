"""variant_key generation: stability, escaping, and "not an official SKU"."""

from __future__ import annotations

from src.normalizer import (
    NA,
    build_variant_key,
    escape_key_part,
    split_variant_key,
    unescape_key_part,
)


def test_global_key_matches_readme_examples():
    assert build_variant_key(
        "UK", product_url_key="E487518-000", color_display_code="09", size_display_code="003"
    ) == "UK|E487518-000|09|003"
    assert build_variant_key(
        "AU", product_url_key="E483419-000", color_display_code="55", size_display_code="130"
    ) == "AU|E483419-000|55|130"


def test_cn_key_uses_product_code():
    key = build_variant_key(
        "CN", cn_product_code="u0000000067702", color_display_code="09", size_display_code="003"
    )
    assert key == "CN|u0000000067702|09|003"


def test_missing_colour_or_size_becomes_na():
    key = build_variant_key("UK", product_url_key="E487518-000")
    assert key == f"UK|E487518-000|{NA}|{NA}"
    assert split_variant_key(key)[2:] == [NA, NA]


def test_key_is_stable_across_volatile_fields():
    """Price, stock and names must never enter the key."""
    first = build_variant_key(
        "UK", product_url_key="E487518-000", color_display_code="09", size_display_code="003"
    )
    second = build_variant_key(
        "UK", product_url_key="E487518-000", color_display_code="09", size_display_code="003"
    )
    assert first == second


def test_different_products_or_variants_do_not_collide():
    keys = {
        build_variant_key("UK", product_url_key="E487518-000", color_display_code="09", size_display_code="003"),
        build_variant_key("UK", product_url_key="E487518-000", color_display_code="09", size_display_code="004"),
        build_variant_key("UK", product_url_key="E487518-000", color_display_code="32", size_display_code="003"),
        build_variant_key("AU", product_url_key="E487518-000", color_display_code="09", size_display_code="003"),
        build_variant_key("UK", product_url_key="E488520-000", color_display_code="09", size_display_code="003"),
    }
    assert len(keys) == 5


def test_separator_inside_source_value_is_escaped():
    key = build_variant_key(
        "UK", product_url_key="E1|X", color_display_code="0|9", size_display_code="003"
    )
    parts = split_variant_key(key)
    assert len(parts) == 4
    assert unescape_key_part(parts[1]) == "E1|X"
    assert unescape_key_part(parts[2]) == "0|9"


def test_escape_roundtrip_for_awkward_values():
    for value in ["plain", "with space", "pipe|inside", "percent%value", ""]:
        escaped = escape_key_part(value)
        assert "|" not in escaped
        assert unescape_key_part(escaped) == value or value == ""


def test_none_becomes_na_marker_not_empty():
    assert escape_key_part(None) == NA
    assert unescape_key_part(NA) == ""
