"""Turn parsed products into canonical variant / product / log records."""

from __future__ import annotations

from typing import Any, Iterable, Sequence

from . import normalizer as nm
from .adapters.base import ParsedProduct, VariantPayload
from .models import (
    PRODUCT_COLUMNS,
    VARIANT_COLUMNS,
    Market,
    ProductRecord,
    VariantRecord,
    utc_now_iso,
)

#: Fields that must be present for a record to be classified ``ok``.
REQUIRED_FIELDS: tuple[str, ...] = (
    "variant_key",
    "product_name",
    "product_url",
    "category_path",
    "color_display_code",
    "size_display_code",
)

#: A record without these is unusable.
HARD_REQUIRED: tuple[str, ...] = ("variant_key", "product_name", "product_url")

PARSE_RANK = {"ok": 0, "partial": 1, "needs_review": 2, "failed": 3}


def build_variant_records(
    parsed: ParsedProduct,
    market: Market,
    *,
    captured_at: str | None = None,
    low_stock_quantity: int = 5,
    first_seen_utc: str | None = None,
) -> list[VariantRecord]:
    """Expand one parsed product into canonical variant records."""
    captured = captured_at or utc_now_iso()
    path_parts = [part.strip() for part in (parsed.category_path or "").split(">") if part.strip()]
    gender_name = parsed.gender_name or (path_parts[0] if path_parts else "")
    class_name = parsed.class_name or (path_parts[1] if len(path_parts) > 1 else "")
    category_name = parsed.category_name or (path_parts[2] if len(path_parts) > 2 else "")
    subcategory_name = parsed.subcategory_name or (path_parts[3] if len(path_parts) > 3 else "")

    variants: Sequence[VariantPayload] = parsed.variants or [
        VariantPayload(
            stock_status="unknown",
            availability_note="source returned no variant details for this product",
        )
    ]
    image_urls = nm.join_json(parsed.image_urls)
    display_ids = nm.join_json(parsed.display_product_ids)
    field_map = nm.join_json(parsed.source_field_map)
    # every category page this product appeared on, most specific path first;
    # the web catalogue searches this column so a product stays findable by any
    # of its category names, not just the deepest one
    all_paths: list[str] = []
    for path in [parsed.category_path] + list(parsed.category_paths or []):
        path = (path or "").strip()
        if path and path not in all_paths:
            all_paths.append(path)
    if parsed.department and parsed.department not in all_paths and not all_paths:
        all_paths.append(parsed.department)
    category_paths = " | ".join(all_paths)
    records: list[VariantRecord] = []

    for variant in variants:
        key = nm.build_variant_key(
            market.code,
            product_url_key=parsed.product_url_key,
            cn_product_code=parsed.cn_product_code,
            color_display_code=variant.color_display_code,
            size_display_code=variant.size_display_code,
            pld_display_code=variant.pld_display_code,
        )
        stock_status = nm.ensure_stock_status(variant.stock_status)
        if stock_status == "unknown" and variant.is_purchasable is True:
            stock_status = "in_stock"
        variant_url = ""
        if parsed.product_url_key and variant.color_display_code and variant.size_display_code:
            variant_url = market.variant_url(
                parsed.product_url_key,
                parsed.price_group,
                variant.color_display_code,
                variant.size_display_code,
            )
        values: dict[str, Any] = {
            "variant_key": key,
            "region_code": market.code,
            "region_name": market.name,
            "site_origin": market.site_origin,
            "locale": market.locale,
            "currency_code": market.currency_code,
            "category_path": parsed.category_path,
            "category_paths": category_paths,
            "department": parsed.department,
            "product_name": parsed.product_name,
            "product_url_key": parsed.product_url_key,
            "primary_display_product_id": parsed.primary_display_product_id,
            "display_product_ids": display_ids,
            "cn_product_code": parsed.cn_product_code,
            "official_sku": variant.official_sku,
            "color_name": variant.color_name,
            "color_display_code": variant.color_display_code,
            "size_label": variant.size_label,
            "size_display_code": variant.size_display_code,
            "price_current": variant.price_current,
            "price_original": variant.price_original,
            "price_sale": variant.price_sale,
            "lowest_price_30d": variant.lowest_price_30d,
            "price_text": variant.price_text,
            "discount_percent": nm.discount_percent(
                variant.price_current, variant.price_original
            ),
            "is_listed": True,
            "stock_status": stock_status,
            "is_purchasable": variant.is_purchasable,
            "availability_note": nm.clean_text(variant.availability_note, max_length=400),
            "product_url": parsed.product_url,
            "variant_url": variant_url,
            "source_listing_url": parsed.source_listing_url,
            "canonical_url": parsed.canonical_url,
            "main_image_url": parsed.main_image_url,
            "captured_at_utc": captured,
            "source_method": parsed.source_method,
            "source_field_map": field_map,
            "parse_status": "",
            "missing_fields": "",
            "official_communication_code": variant.official_communication_code,
            "official_l2_id": variant.official_l2_id,
            "size_type": variant.size_type,
            "gender_name": nm.clean_text(gender_name),
            "class_name": nm.clean_text(class_name),
            "category_name": nm.clean_text(category_name),
            "subcategory_name": nm.clean_text(subcategory_name),
            "stock_quantity": variant.stock_quantity,
            "material": nm.clean_text(parsed.material, max_length=2000),
            "product_description": nm.clean_text(parsed.description, max_length=4000),
            "image_urls": image_urls,
            "product_first_seen_utc": first_seen_utc or captured,
            # CN keeps the style level productCode in `cn_product_code`; the
            # variant level identifier (UNIQLO skuId, i.e. official_l2_id) is
            # mirrored here so CN rows are searchable per variant.
            "cn_variant_code": (
                variant.official_l2_id or variant.official_sku
                if market.code == "CN"
                else ""
            ),
            "pld_display_code": variant.pld_display_code,
        }
        worst = parsed.parse_status
        if parsed.notes:
            values["availability_note"] = nm.clean_text(
                "; ".join(filter(None, [values["availability_note"], *parsed.notes])),
                max_length=400,
            )
        status = nm.derive_parse_status(
            values, required=REQUIRED_FIELDS, hard_required=HARD_REQUIRED
        )
        if PARSE_RANK.get(worst, 0) > PARSE_RANK.get(status, 0):
            status = worst if worst in PARSE_RANK else status
        values["parse_status"] = status
        values["missing_fields"] = nm.missing_fields(
            values, [name for name in REQUIRED_FIELDS if name != "variant_key"]
        )
        records.append(VariantRecord({key: values.get(key) for key in VARIANT_COLUMNS}))
    return records


def build_product_record(
    variants: Iterable[VariantRecord],
    *,
    region_code: str,
    product_key: str,
    first_seen_utc: str | None = None,
) -> ProductRecord:
    """Aggregate variant records of one product into a summary row."""
    rows = list(variants)
    if not rows:
        return ProductRecord({key: None for key in PRODUCT_COLUMNS})
    head = rows[0]
    prices = [row.get("price_current") for row in rows if row.get("price_current") is not None]
    colors = {row.get("color_display_code") for row in rows if row.get("color_display_code")}
    sizes = {row.get("size_display_code") for row in rows if row.get("size_display_code")}
    statuses = [row.get("stock_status") for row in rows]
    captured = [row.get("captured_at_utc") for row in rows if row.get("captured_at_utc")]
    worst = max(
        (row.get("parse_status") or "ok" for row in rows),
        key=lambda status: PARSE_RANK.get(status, 0),
    )
    values: dict[str, Any] = {
        "region_code": region_code,
        "region_name": head.get("region_name"),
        "currency_code": head.get("currency_code"),
        "department": head.get("department"),
        "category_path": head.get("category_path"),
        "category_paths": head.get("category_paths"),
        "product_name": head.get("product_name"),
        "product_url_key": head.get("product_url_key"),
        "primary_display_product_id": head.get("primary_display_product_id"),
        "display_product_ids": head.get("display_product_ids"),
        "cn_product_code": head.get("cn_product_code"),
        "product_url": head.get("product_url"),
        "source_listing_url": head.get("source_listing_url"),
        "main_image_url": head.get("main_image_url"),
        "color_count": len(colors),
        "size_count": len(sizes),
        "variant_count": len(rows),
        "listed_variant_count": sum(1 for row in rows if row.get("is_listed") is True),
        "price_min_current": min(prices) if prices else None,
        "price_max_current": max(prices) if prices else None,
        "purchasable_variant_count": sum(1 for row in rows if row.get("is_purchasable") is True),
        "out_of_stock_variant_count": statuses.count("out_of_stock"),
        "unknown_stock_variant_count": statuses.count("unknown"),
        "low_stock_variant_count": statuses.count("low_stock"),
        "first_seen_utc": first_seen_utc or min(
            [value for value in (row.get("product_first_seen_utc") for row in rows) if value],
            default=None,
        ),
        "last_captured_utc": max(captured) if captured else None,
        "parse_status": worst,
        "product_key": product_key,
    }
    return ProductRecord({key: values.get(key) for key in PRODUCT_COLUMNS})
