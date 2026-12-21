"""Demonstrate the delisting rules on a copy of the delivered database.

Simulation: "run-NEXT" sees every UK product except one, then the real
reconciliation code runs against that state.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.adapters.base import ParsedProduct, VariantPayload  # noqa: E402
from src.builder import build_variant_records  # noqa: E402
from src.config import load_config, markets_from_config  # noqa: E402
from src.storage import Store  # noqa: E402

SOURCE = Path("output/uniqlo_current_all_markets.sqlite")
TARGET = Path("_delist_demo.sqlite")
shutil.copyfile(SOURCE, TARGET)
store = Store(TARGET)

row = store.conn.execute(
    "SELECT product_url_key, COUNT(*) AS n FROM variants "
    "WHERE region_code='UK' AND is_listed=1 GROUP BY product_url_key "
    "ORDER BY n DESC LIMIT 1"
).fetchone()
product_token = row["product_url_key"]
product_pk = f"UK|{product_token}"
print(f"演示商品: {product_pk}（{row['n']} 条变体）\n")


def show(label: str) -> None:
    stats = store.conn.execute(
        "SELECT is_listed, stock_status, COUNT(*) AS n FROM variants "
        "WHERE region_code='UK' AND product_url_key=? GROUP BY 1,2",
        (product_token,),
    ).fetchall()
    summary = store.conn.execute(
        "SELECT variant_count, listed_variant_count, purchasable_variant_count, "
        "out_of_stock_variant_count FROM products WHERE product_key=?", (product_pk,)
    ).fetchone()
    history = store.conn.execute(
        "SELECT change_type, COUNT(*) AS n FROM variant_history "
        "WHERE variant_key LIKE ? GROUP BY 1", (f"{product_pk}|%",)
    ).fetchall()
    print(f"[{label}]")
    for item in stats:
        print(f"   is_listed={item['is_listed']}  stock={item['stock_status']:12s} {item['n']} 条")
    if summary:
        print(f"   商品汇总: variant_count={summary['variant_count']} "
              f"listed_variant_count={summary['listed_variant_count']} "
              f"purchasable={summary['purchasable_variant_count']} "
              f"out_of_stock={summary['out_of_stock_variant_count']}")
    print(f"   variant_history: {[(h['change_type'], h['n']) for h in history]}\n")


show("① 下架前")

# --- 模拟：run-NEXT 看到了除该商品以外的所有商品 -----------------------------
store.conn.execute(
    "UPDATE variants SET last_run_id='run-NEXT' WHERE region_code='UK' AND product_url_key<>?",
    (product_token,),
)
marked = store.reconcile_region("UK", "run-NEXT")
store.refresh_product_summaries("UK")
print(f"reconcile_region -> {marked} 条被标记 not_listed（期望 = {row['n']}）\n")
show("② 下架后（第一次 update）")

# --- 模拟：下一周所有仍在售的商品再次被看到 ---------------------------------
store.conn.execute(
    "UPDATE variants SET last_run_id='run-LATER' WHERE region_code='UK' AND is_listed=1"
)
again = store.reconcile_region("UK", "run-LATER")
print(f"第二次 update -> {again} 条被重复标记（期望 0）\n")
show("③ 再过一周（第二次 update）")

# --- 模拟：商品重新上架（用其中一个已下架的变体） ---------------------------
sample = store.conn.execute(
    "SELECT variant_key, color_display_code, size_display_code, size_label, price_current, "
    "pld_display_code FROM variants "
    "WHERE region_code='UK' AND product_url_key=? AND is_listed=0 LIMIT 1",
    (product_token,),
).fetchone()
market = markets_from_config(load_config("config/markets.yaml"))["UK"]
parsed = ParsedProduct(
    region_code="UK",
    product_url_key=product_token,
    product_name="reappeared demo product",
    department="Women",
    category_path="WOMEN > Outerwear",
    product_url=f"https://www.uniqlo.com/uk/en/products/{product_token}/00",
    source_listing_url="https://www.uniqlo.com/uk/api/commerce/v5/en/products?path=",
    variants=[
        VariantPayload(
            color_display_code=sample["color_display_code"],
            size_display_code=sample["size_display_code"],
            size_label=sample["size_label"] or "S",
            price_current=sample["price_current"] or 59.9,
            pld_display_code=sample["pld_display_code"] or "",
            stock_status="in_stock",
            is_purchasable=True,
            official_sku="demo",
        )
    ],
)
outcomes = [
    store.upsert_variant(record, run_id="run-BACK")
    for record in build_variant_records(parsed, market, captured_at="2099-01-01T00:00:00Z")
]
store.refresh_product_summaries("UK")
back = store.conn.execute(
    'SELECT is_listed, stock_status FROM variants WHERE "variant_key"=?',
    (sample["variant_key"],),
).fetchone()
print(f"重新上架 {sample['variant_key']} -> {outcomes}; "
      f"is_listed={back['is_listed']} stock={back['stock_status']}")
print("   history:",
      [(h["change_type"], h["n"]) for h in store.conn.execute(
          "SELECT change_type, COUNT(*) AS n FROM variant_history WHERE variant_key=? GROUP BY 1",
          (sample["variant_key"],))])
summary = store.conn.execute(
    "SELECT variant_count, listed_variant_count, purchasable_variant_count "
    "FROM products WHERE product_key=?", (product_pk,)
).fetchone()
print(f"   商品汇总: variant_count={summary['variant_count']} "
      f"listed={summary['listed_variant_count']} "
      f"purchasable={summary['purchasable_variant_count']}")

other = store.conn.execute(
    "SELECT COUNT(*) AS c FROM variants WHERE region_code='UK' "
    "AND product_url_key<>? AND is_listed=0", (product_token,)
).fetchone()["c"]
print(f"\n其他商品被误标记数量: {other}（期望 0）")
total_history = store.conn.execute(
    "SELECT COUNT(*) AS c FROM variant_history WHERE change_type='delisted'"
).fetchone()["c"]
print(f"delisted 历史总条数: {total_history}（期望 = 演示商品的 {row['n']}）")

store.close()
TARGET.unlink(missing_ok=True)
print("\n（演示库已删除，真实交付库未改动）")

