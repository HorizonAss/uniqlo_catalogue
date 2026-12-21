"""Field normalisation: keys, prices, stock status, taxonomy labels.

Everything here is pure and unit-tested; no network access happens in this
module.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Mapping, Sequence

from .models import STOCK_STATUSES

#: Separator used inside ``variant_key``.  A literal ``|`` inside a source value
#: is percent-escaped so the key stays unambiguous.
KEY_SEPARATOR = "|"
NA = "NA"

#: Map the commerce API ``stocks[l2Id].statusCode`` values onto our vocabulary.
#: Observed values are documented in docs/site_notes.md.
STOCK_CODE_MAP: dict[str, str] = {
    "IN_STOCK": "in_stock",
    "INSTOCK": "in_stock",
    "AVAILABLE": "in_stock",
    "OUT_OF_STOCK": "out_of_stock",
    "OUTOFSTOCK": "out_of_stock",
    "STOCK_OUT": "out_of_stock",
    "STOCKOUT": "out_of_stock",
    "SOLD_OUT": "out_of_stock",
    "NO_STOCK": "out_of_stock",
    "NOT_IN_STOCK": "out_of_stock",
    "STOCK_IN": "in_stock",
    "LOW_STOCK": "low_stock",
    "LIMITED_STOCK": "low_stock",
    "FEW_LEFT": "low_stock",
    "PRE_ORDER": "preorder",
    "PREORDER": "preorder",
    "PRE_ORDER_STOCK": "preorder",
    "BACKORDER": "preorder",
    "NOT_SALE": "not_listed",
    "NOT_LISTED": "not_listed",
    "UNKNOWN": "unknown",
}

_SALES_TYPE_PREORDER = {"PREORDER", "PRE_ORDER"}


def escape_key_part(value: Any) -> str:
    """Serialise one ``variant_key`` component.

    ``None`` / empty becomes ``NA``; separators are percent-escaped so that
    ``UK|E487518-000|09|003`` can always be split back deterministically.
    """
    if value is None:
        return NA
    text = str(value).strip()
    if not text:
        return NA
    return (
        text.replace("%", "%25")
        .replace(KEY_SEPARATOR, "%7C")
        .replace(" ", "%20")
    )


def unescape_key_part(value: str) -> str:
    if value == NA:
        return ""
    return (
        value.replace("%20", " ")
        .replace("%7C", KEY_SEPARATOR)
        .replace("%25", "%")
    )


def build_variant_key(
    region_code: str,
    *,
    product_url_key: str = "",
    cn_product_code: str = "",
    color_display_code: str | None = None,
    size_display_code: str | None = None,
    pld_display_code: str | None = None,
) -> str:
    """Build the project-internal, stable variant key.

    Global sites:  ``{region}|{product_url_key}|{color}|{size}``
    China:         ``{region}|{cn_product_code}|{color}|{size}``

    ``pld_display_code`` is appended **only** for products that expose more than
    one PLD (product-length/design variant, e.g. trousers with 3 inseam
    lengths). Those products have several real variants sharing the same colour
    and size, so the PLD is required to keep the key unique.

    This is **not** an official SKU.  See README section 5.2.
    """
    token = product_url_key or cn_product_code
    parts = [
        escape_key_part(region_code),
        escape_key_part(token),
        escape_key_part(color_display_code),
        escape_key_part(size_display_code),
    ]
    if pld_display_code:
        parts.append(escape_key_part(pld_display_code))
    return KEY_SEPARATOR.join(parts)


def split_variant_key(key: str) -> list[str]:
    return key.split(KEY_SEPARATOR)


def normalise_stock_status(
    status_code: str | None,
    *,
    quantity: int | None = None,
    sales: bool | None = None,
    sales_type: str | None = None,
    low_stock_threshold: int = 5,
) -> tuple[str, str]:
    """Return ``(stock_status, note)`` using only explicit source evidence.

    ``unknown`` is returned whenever the source does not state availability.
    A non-zero ``quantity`` with an ``IN_STOCK`` code and a small amount is
    downgraded to ``low_stock`` (threshold configured in markets.yaml).
    """
    notes: list[str] = []
    if sales_type and str(sales_type).upper() in _SALES_TYPE_PREORDER:
        return "preorder", f"salesType={sales_type}"

    if status_code:
        mapped = STOCK_CODE_MAP.get(str(status_code).upper().strip())
        if mapped:
            status = mapped
        else:
            status = "unknown"
            notes.append(f"unmapped stock statusCode={status_code!r}")
            # An unmapped code is still usable when the quantity is explicit.
            if quantity is not None:
                status = "in_stock" if int(quantity) > 0 else "out_of_stock"
                notes.append(f"status derived from quantity={quantity}")
    elif sales is False:
        return "not_listed", "source reports sales=false"
    elif quantity is not None:
        status = "in_stock" if quantity > 0 else "out_of_stock"
    else:
        status = "unknown"

    if status == "in_stock" and quantity is not None:
        if quantity <= 0:
            status = "out_of_stock"
            notes.append("quantity=0")
        elif quantity <= max(0, int(low_stock_threshold)):
            status = "low_stock"
            notes.append(f"quantity={quantity} <= low_stock_threshold={low_stock_threshold}")

    if status == "unknown":
        notes.append("source did not expose availability for this variant")
    return status, "; ".join(notes)


def coerce_decimal(value: Any) -> float | None:
    """Return a float for a price-like value, or ``None``.

    Strings are only accepted when they look like a plain decimal number, so
    text mining of promo copy can never smuggle a price in.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            dec = Decimal(str(value))
        except InvalidOperation:
            return None
        return float(dec) if dec.is_finite() else None
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text or not re.fullmatch(r"-?\d+(\.\d+)?", text):
            return None
        try:
            return float(Decimal(text))
        except InvalidOperation:
            return None
    return None


def discount_percent(current: float | None, original: float | None) -> float | None:
    """Percentage off, only when both prices are known and consistent."""
    if current is None or original is None:
        return None
    if original <= 0 or current < 0 or current > original:
        return None
    return round((original - current) / original * 100, 2)


def format_price_text(amount: float | None, currency_code: str, symbol: str = "") -> str:
    """Render an auditable price string such as ``GBP 59.90``."""
    if amount is None:
        return ""
    return f"{currency_code} {amount:.2f}"


def clean_text(value: Any, *, max_length: int | None = None) -> str:
    """Collapse whitespace and strip control characters from scraped text."""
    if value is None:
        return ""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", str(value))
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;?", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if max_length is not None and len(text) > max_length:
        text = text[: max_length - 1].rstrip() + "…"
    return text


def dedupe_preserving_order(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def join_json(value: Any) -> str:
    """Compact JSON string used for audit columns."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return str(value)


def missing_fields(values: Mapping[str, Any], required: Sequence[str]) -> str:
    """Comma-separated list of required fields that are empty."""
    missing = []
    for key in required:
        value = values.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            missing.append(key)
    return ",".join(missing)


def derive_parse_status(
    values: Mapping[str, Any],
    *,
    required: Sequence[str],
    hard_required: Sequence[str] = ("product_name", "product_url"),
) -> str:
    """Classify a record as ``ok`` / ``partial`` / ``failed`` / ``needs_review``."""
    missing = [key for key in required if _is_blank(values.get(key))]
    if all(_is_blank(values.get(key)) for key in hard_required):
        return "failed"
    if not missing:
        return "ok"
    if len(missing) == len(required):
        return "failed"
    return "partial"


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return False


def normalize_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "y"):
            return True
        if lowered in ("false", "0", "no", "n"):
            return False
    return None


def department_from_gender(gender_name: str) -> str:
    """Map the site's gender label onto the department vocabulary."""
    text = (gender_name or "").strip().lower()
    mapping = {
        "women": "Women",
        "woman": "Women",
        "female": "Women",
        "men": "Men",
        "man": "Men",
        "male": "Men",
        "kids": "Kids",
        "kid": "Kids",
        "boys": "Kids",
        "girls": "Kids",
        "baby": "Baby",
        "infant": "Baby",
        "accessories": "Accessories",
        "unisex": "Unisex",
    }
    return mapping.get(text, clean_text(gender_name) or "Unknown")


def size_type_from_label(size_label: str, size_gender: str = "") -> str:
    """Classify a size label; children's age sizes must not become adult sizes."""
    label = (size_label or "").strip()
    gender = (size_gender or "").strip().upper()
    if re.match(r"(?i)^age\s*\d", label) or re.search(r"\(\d{3}\)$", label):
        return "kids_age"
    if re.match(r"^(0|3|6|9|12|18|24)(\s*-\s*(0|3|6|9|12|18|24))?\s*(m|mo|months?)$", label, re.I):
        return "baby_months"
    if gender in ("KIDS", "BABY"):
        return gender.lower()
    if gender == "WOMEN":
        return "women"
    if gender == "MEN":
        return "men"
    if re.fullmatch(r"\d+(\.\d+)?\s*(cm)?", label, re.I):
        return "numeric"
    return "adult" if label else ""


def ensure_stock_status(value: str) -> str:
    return value if value in STOCK_STATUSES else "unknown"
