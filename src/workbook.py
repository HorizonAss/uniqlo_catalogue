"""Excel workbook generation (``output/uniqlo_current_all_markets.xlsx``).

Three sheets, all generated from the SQLite store:

* ``变体明细`` - one row per market x product x colour x size variant
* ``商品汇总`` - one row per product style
* ``采集日志`` - one row per crawl task / endpoint batch

Codes, SKUs, URLs and the project variant key are written as *text* cells so
leading zeros and long numbers survive; prices are numeric with a ``0.00``
format and stay empty when unknown (never ``0``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo

from .models import (
    LOG_COLUMNS,
    LOG_NUMERIC_COLUMNS,
    LOG_TEXT_COLUMNS,
    PRODUCT_COLUMNS,
    PRODUCT_NUMERIC_COLUMNS,
    PRODUCT_TEXT_COLUMNS,
    VARIANT_COLUMNS,
    NUMERIC_COLUMNS,
    TEXT_COLUMNS,
)

SHEET_VARIANTS = "变体明细"
SHEET_PRODUCTS = "商品汇总"
SHEET_LOG = "采集日志"

PRICE_FORMAT = "#,##0.00"
PERCENT_FORMAT = "0.0"
INTS_FORMAT = "0"

#: Column widths (characters) keyed by column name; a sane default is applied
#: to everything else.
COLUMN_WIDTHS: dict[str, int] = {
    "variant_key": 30,
    "region_code": 8,
    "region_name": 16,
    "site_origin": 24,
    "locale": 9,
    "currency_code": 8,
    "category_path": 34,
    "department": 11,
    "product_name": 42,
    "product_url_key": 15,
    "primary_display_product_id": 15,
    "display_product_ids": 20,
    "cn_product_code": 18,
    "official_sku": 12,
    "official_communication_code": 22,
    "official_l2_id": 12,
    "color_name": 16,
    "color_display_code": 8,
    "size_label": 14,
    "size_display_code": 8,
    "price_current": 12,
    "price_original": 12,
    "price_sale": 10,
    "lowest_price_30d": 14,
    "price_text": 14,
    "discount_percent": 10,
    "is_listed": 9,
    "stock_status": 12,
    "is_purchasable": 12,
    "availability_note": 34,
    "product_url": 60,
    "variant_url": 70,
    "source_listing_url": 60,
    "canonical_url": 55,
    "main_image_url": 55,
    "captured_at_utc": 21,
    "source_method": 13,
    "source_field_map": 46,
    "parse_status": 12,
    "missing_fields": 30,
    "size_type": 11,
    "gender_name": 11,
    "class_name": 18,
    "category_name": 22,
    "subcategory_name": 18,
    "stock_quantity": 10,
    "material": 40,
    "product_description": 46,
    "image_urls": 40,
    "product_first_seen_utc": 21,
    "product_key": 22,
    "color_count": 9,
    "size_count": 9,
    "variant_count": 10,
    "price_min_current": 14,
    "price_max_current": 14,
    "purchasable_variant_count": 14,
    "out_of_stock_variant_count": 16,
    "unknown_stock_variant_count": 16,
    "low_stock_variant_count": 14,
    "first_seen_utc": 21,
    "last_captured_utc": 21,
    "run_id": 22,
    "task_type": 20,
    "target_url": 60,
    "endpoint_purpose": 22,
    "http_status": 10,
    "started_at_utc": 21,
    "finished_at_utc": 21,
    "duration_seconds": 11,
    "category_pages": 12,
    "products_discovered": 14,
    "products_ok": 12,
    "products_partial": 13,
    "products_failed": 13,
    "variants_written": 14,
    "retry_count": 10,
    "failure_type": 20,
    "error_message": 48,
    "recon_status": 18,
    "data_coverage_note": 60,
    "program_version": 14,
    "config_version": 18,
}

HEADER_FILL = PatternFill("solid", fgColor="1F3864")
HEADER_FONT = Font(color="FFFFFF", bold=True, size=10)

#: Written as real Excel booleans so filtering (TRUE/FALSE) works as expected.
BOOLEAN_COLUMNS: frozenset[str] = frozenset({"is_listed", "is_purchasable"})


def write_workbook(
    store,
    path: Path,
    *,
    region_order: Sequence[str] = ("UK", "AU", "US", "CN"),
) -> dict[str, int]:
    """Write the workbook and return the row counts per sheet."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    workbook = Workbook()
    workbook.remove(workbook.active)

    variant_rows = list(store.iter_variants())
    product_rows = list(store.iter_products())
    log_rows = list(store.iter_logs())

    _write_sheet(
        workbook,
        SHEET_VARIANTS,
        VARIANT_COLUMNS,
        variant_rows,
        text_columns=TEXT_COLUMNS,
        numeric_columns=NUMERIC_COLUMNS,
        price_columns={"price_current", "price_original", "price_sale", "lowest_price_30d"},
        percent_columns={"discount_percent"},
        table_name="tblVariants",
    )
    _write_sheet(
        workbook,
        SHEET_PRODUCTS,
        PRODUCT_COLUMNS,
        product_rows,
        text_columns=PRODUCT_TEXT_COLUMNS,
        numeric_columns=PRODUCT_NUMERIC_COLUMNS,
        price_columns={"price_min_current", "price_max_current"},
        percent_columns=set(),
        table_name="tblProducts",
    )
    _write_sheet(
        workbook,
        SHEET_LOG,
        LOG_COLUMNS,
        log_rows,
        text_columns=LOG_TEXT_COLUMNS,
        numeric_columns=LOG_NUMERIC_COLUMNS,
        price_columns=set(),
        percent_columns=set(),
        table_name="tblCrawlLog",
    )

    workbook.properties.title = "UNIQLO current catalogue - UK / AU / US / CN"
    workbook.properties.subject = "Normalised product, colour, size, price and stock data"
    workbook.properties.creator = "uniqlo-crawler"
    workbook.save(path)
    return {
        "variants": len(variant_rows),
        "products": len(product_rows),
        "log": len(log_rows),
    }


def _write_sheet(
    workbook: Workbook,
    title: str,
    columns: Sequence[str],
    rows: Iterable[Any],
    *,
    text_columns: frozenset[str],
    numeric_columns: frozenset[str],
    price_columns: set[str],
    percent_columns: set[str],
    table_name: str,
) -> None:
    sheet = workbook.create_sheet(title=title)
    rows = list(rows)

    # header
    for index, name in enumerate(columns, start=1):
        cell = sheet.cell(row=1, column=index, value=name)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(vertical="center", wrap_text=False)
        letter = get_column_letter(index)
        sheet.column_dimensions[letter].width = COLUMN_WIDTHS.get(name, 18)

    # body
    for row_index, record in enumerate(rows, start=2):
        for col_index, name in enumerate(columns, start=1):
            value = record[name] if name in record.keys() else None
            cell = sheet.cell(row=row_index, column=col_index)
            if name in BOOLEAN_COLUMNS:
                if value is None or value == "":
                    cell.value = None
                else:
                    cell.value = bool(int(value)) if isinstance(value, (int, float)) and not isinstance(value, bool) else bool(value)
                cell.number_format = "@"
            elif name in text_columns:
                if value is None:
                    cell.value = None
                elif isinstance(value, bool):
                    cell.value = "true" if value else "false"
                else:
                    cell.value = str(value)
                cell.number_format = "@"
            elif name in numeric_columns:
                if value is None or (isinstance(value, str) and not value.strip()):
                    cell.value = None
                else:
                    try:
                        cell.value = float(value)
                    except (TypeError, ValueError):
                        cell.value = value
                    if name in percent_columns:
                        cell.number_format = PERCENT_FORMAT
                    elif name in price_columns:
                        cell.number_format = PRICE_FORMAT
                    else:
                        cell.number_format = INTS_FORMAT if float(cell.value or 0).is_integer() else "0.00"
            else:
                cell.value = value

    last_row = max(1, len(rows) + 1)
    last_col = get_column_letter(len(columns))

    if rows:
        table = Table(displayName=table_name, ref=f"A1:{last_col}{last_row}")
        table.tableStyleInfo = TableStyleInfo(
            name="TableStyleMedium2",
            showFirstColumn=False,
            showLastColumn=False,
            showRowStripes=True,
            showColumnStripes=False,
        )
        sheet.add_table(table)

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{last_col}{last_row}"
    sheet.sheet_view.zoomScale = 90


def workbook_sheet_names() -> tuple[str, str, str]:
    return SHEET_VARIANTS, SHEET_PRODUCTS, SHEET_LOG
