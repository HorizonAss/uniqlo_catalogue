"""Scheduled-update semantics: run bookkeeping, change history, delist reconciliation."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.adapters.base import ParsedProduct, VariantPayload
from src.builder import build_product_record, build_variant_records
from src.main import reconcile_eligible
from src.storage import Store
from tests.conftest import make_market


def _records(market, *, price=59.9, stock="in_stock", sizes=("003", "004", "005"),
             captured="2026-01-01T00:00:00Z"):
    parsed = ParsedProduct(
        region_code=market.code,
        product_url_key="E487518-000",
        product_name="Padded Utility Short Jacket",
        department="Women",
        category_path="WOMEN > Outerwear",
        product_url="https://www.uniqlo.com/uk/en/products/E487518-000/00",
        source_listing_url="https://www.uniqlo.com/uk/api/commerce/v5/en/products?path=",
        variants=[
            VariantPayload(
                color_display_code="09",
                color_name="BLACK",
                size_display_code=size,
                size_label=size,
                price_current=price,
                stock_status=stock,
                is_purchasable=stock == "in_stock",
                official_sku=f"l2-{size}",
            )
            for size in sizes
        ],
    )
    return build_variant_records(parsed, market, captured_at=captured)


@pytest.fixture
def store(tmp_path: Path):
    with Store(tmp_path / "db.sqlite") as handle:
        yield handle


def test_second_run_writes_no_history_when_nothing_changed(store):
    market = make_market()
    first = _records(market)
    for record in first:
        assert store.upsert_variant(record, run_id="run-1") == "inserted"
    assert store.history_rows("run-1") == 0  # inserts are not "changes"

    second = _records(market, captured="2026-01-08T00:00:00Z")
    outcomes = [store.upsert_variant(record, run_id="run-2") for record in second]
    assert outcomes == ["unchanged"] * 3
    assert store.history_rows("run-2") == 0


def test_price_drop_is_recorded_once_per_variant(store):
    market = make_market()
    for record in _records(market):
        store.upsert_variant(record, run_id="run-1")
    for record in _records(market, price=39.9, captured="2026-01-08T00:00:00Z"):
        assert store.upsert_variant(record, run_id="run-2") == "updated"

    assert store.history_rows("run-2") == 3
    assert store.history_summary("run-2") == {"price": 3}
    row = store.conn.execute(
        "SELECT * FROM variant_history WHERE run_id='run-2' ORDER BY id LIMIT 1"
    ).fetchone()
    assert row["previous_price"] == 59.9
    assert row["price_current"] == 39.9
    assert row["change_type"] == "price"


def test_stock_change_is_recorded(store):
    market = make_market()
    for record in _records(market):
        store.upsert_variant(record, run_id="run-1")
    for record in _records(market, stock="out_of_stock", captured="2026-01-08T00:00:00Z"):
        store.upsert_variant(record, run_id="run-2")
    assert store.history_summary("run-2") == {"stock": 3}


def test_reconcile_marks_only_unseen_listed_variants(store):
    market = make_market()
    for record in _records(market):
        store.upsert_variant(record, run_id="run-1")

    # run 2 only sees two of the three sizes
    for record in _records(market, sizes=("003", "004"), captured="2026-01-08T00:00:00Z"):
        store.upsert_variant(record, run_id="run-2")

    delisted = store.reconcile_region("UK", "run-2")
    assert delisted == 1

    row = store.conn.execute(
        'SELECT * FROM variants WHERE "variant_key"=?', ("UK|E487518-000|09|005",)
    ).fetchone()
    assert row["is_listed"] == 0
    assert row["stock_status"] == "not_listed"
    assert row["is_purchasable"] == 0
    assert "run-2" in row["availability_note"]

    # a second reconcile must not touch rows that are already not_listed
    assert store.reconcile_region("UK", "run-2") == 0
    assert store.history_summary("run-2") == {"delisted": 1}

    # the row is kept, not deleted
    assert store.count_variants() == 3


def test_reappearing_variant_is_marked_relisted(store):
    market = make_market()
    for record in _records(market):
        store.upsert_variant(record, run_id="run-1")
    for record in _records(market, sizes=("003", "004"), captured="2026-01-08T00:00:00Z"):
        store.upsert_variant(record, run_id="run-2")
    store.reconcile_region("UK", "run-2")

    for record in _records(market, captured="2026-01-15T00:00:00Z"):
        store.upsert_variant(record, run_id="run-3")
    assert store.history_summary("run-3") == {"relisted": 1}

    row = store.conn.execute(
        'SELECT is_listed FROM variants WHERE "variant_key"=?', ("UK|E487518-000|09|005",)
    ).fetchone()
    assert row["is_listed"] == 1


def test_reconcile_does_not_touch_other_markets(store):
    uk = make_market()
    au = make_market(code="AU", name="Australia", currency_code="AUD", locale="en-AU",
                     market_path="au", home_url="https://www.uniqlo.com/au/en/",
                     templates={"product_url": "https://www.uniqlo.com/au/en/products/{product_url_key}/{price_group}",
                                "variant_url": ""})
    for record in _records(uk):
        store.upsert_variant(record, run_id="run-1")
    for record in _records(au):
        store.upsert_variant(record, run_id="run-1")

    assert store.reconcile_region("UK", "run-2") == 3
    au_listed = store.conn.execute(
        "SELECT COUNT(*) AS c FROM variants WHERE region_code='AU' AND is_listed=1"
    ).fetchone()["c"]
    assert au_listed == 3


def test_run_bookkeeping_round_trip(store):
    store.start_run("run-1", mode="update", markets="UK,AU", started_at="2026-01-05T00:00:00Z")
    store.finish_run(
        "run-1",
        finished_at="2026-01-05T01:00:00Z",
        variants_total=3,
        variants_new=1,
        variants_updated=1,
        variants_delisted=1,
        history_rows=2,
        products_total=1,
        notes="ok",
    )
    runs = store.recent_runs(5)
    assert len(runs) == 1
    assert runs[0]["run_id"] == "run-1"
    assert runs[0]["mode"] == "update"
    assert runs[0]["variants_delisted"] == 1
    assert runs[0]["history_rows"] == 2

# --------------------------------------------------------------- eligibility
def _report(**overrides):
    from src.adapters.base import MarketplaceReport

    base = dict(
        region_code="UK",
        adapter="uniqlo_global",
        status="ok",
        products_discovered=1389,
        products_parsed=1389,
        products_partial=0,
        products_failed=0,
        discovery_complete=True,
    )
    base.update(overrides)
    return MarketplaceReport(**base)


def test_complete_crawl_is_eligible():
    ok, reason = reconcile_eligible(_report(), None)
    assert ok is True
    assert "complete" in reason


def test_truncated_paging_is_not_eligible():
    ok, reason = reconcile_eligible(_report(discovery_complete=False), None)
    assert ok is False
    assert "truncated" in reason


def test_capped_detail_stage_is_not_eligible():
    ok, reason = reconcile_eligible(_report(products_parsed=500), 500)
    assert ok is False
    assert "--max-products" in reason


def test_parse_failures_block_delisting():
    ok, reason = reconcile_eligible(_report(products_failed=7, products_parsed=1382), None)
    assert ok is False
    assert "failed" in reason


def test_failed_market_is_not_eligible():
    ok, _ = reconcile_eligible(_report(status="failed"), None)
    assert ok is False


# --------------------------------------------------------- product summaries
def test_product_summary_follows_delisting(store):
    market = make_market()
    for record in _records(market):
        store.upsert_variant(record, run_id="run-1")
    store.upsert_product(
        build_product_record(
            _records(market), region_code="UK", product_key="UK|E487518-000"
        )
    )
    store.refresh_product_summaries("UK")
    before = store.conn.execute(
        "SELECT variant_count, listed_variant_count, purchasable_variant_count "
        "FROM products WHERE product_key='UK|E487518-000'"
    ).fetchone()
    assert before["variant_count"] == 3
    assert before["listed_variant_count"] == 3
    assert before["purchasable_variant_count"] == 3

    # run 2 only sees two sizes -> one variant delisted
    for record in _records(market, sizes=("003", "004"), captured="2026-01-08T00:00:00Z"):
        store.upsert_variant(record, run_id="run-2")
    assert store.reconcile_region("UK", "run-2") == 1
    store.refresh_product_summaries("UK")

    after = store.conn.execute(
        "SELECT variant_count, listed_variant_count, purchasable_variant_count, "
        "parse_status FROM products WHERE product_key='UK|E487518-000'"
    ).fetchone()
    assert after["variant_count"] == 3          # rows are kept
    assert after["listed_variant_count"] == 2   # only two are still listed
    assert after["purchasable_variant_count"] == 2


def test_already_delisted_rows_are_not_remarked(store):
    market = make_market()
    for record in _records(market):
        store.upsert_variant(record, run_id="run-1")
    # run 2 sees nothing at all for this product
    assert store.reconcile_region("UK", "run-2") == 3
    assert store.reconcile_region("UK", "run-3") == 0   # next week: nothing to do
    assert store.reconcile_region("UK", "run-4") == 0
    rows = store.conn.execute(
        "SELECT COUNT(*) AS c FROM variant_history WHERE change_type='delisted'"
    ).fetchone()["c"]
    assert rows == 3   # exactly one history row per variant, ever
    note = store.conn.execute(
        "SELECT availability_note FROM variants LIMIT 1"
    ).fetchone()["availability_note"]
    assert "run-2" in note    # records when it disappeared, not the latest run


def test_product_key_shape_guard(store):
    from src.main import check_product_key_shape

    market = make_market()
    for record in _records(market):
        store.upsert_variant(record, run_id="run-1")
    store.upsert_product(
        build_product_record(_records(market), region_code="UK",
                             product_key="UK|E487518-000")
    )
    assert check_product_key_shape(store) == []

    # a variant key accidentally used as a product key must be caught
    store.upsert_product(
        build_product_record(_records(market), region_code="UK",
                             product_key="UK|UK|E487518-000|09|003")
    )
    problems = check_product_key_shape(store)
    assert problems, "malformed product_key 必须被一致性检查拦下"
    assert "UK|UK|E487518-000|09|003" in " ".join(problems)
