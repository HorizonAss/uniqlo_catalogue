"""SQLite normalised store + JSONL audit trail + resume bookkeeping.

The database is the single source of truth: the Excel workbook and every web
data file are generated from it (README section 5.6 "data consistency").
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from .models import (
    LOG_COLUMNS,
    PRODUCT_COLUMNS,
    VARIANT_COLUMNS,
    LogEntry,
    ProductRecord,
    VariantRecord,
)

SCHEMA_VERSION = 1


def _sql_type(column: str) -> str:
    if column in {"price_current", "price_original", "price_sale", "lowest_price_30d",
                  "discount_percent", "stock_quantity"}:
        return "REAL"
    if column in {"is_listed", "is_purchasable", "color_count", "size_count", "variant_count",
                  "listed_variant_count",
                  "price_min_current", "price_max_current", "purchasable_variant_count",
                  "out_of_stock_variant_count", "unknown_stock_variant_count",
                  "low_stock_variant_count", "http_status", "duration_seconds",
                  "category_pages", "products_discovered", "products_ok", "products_partial",
                  "products_failed", "variants_written", "retry_count"}:
        return "INTEGER"
    return "TEXT"


def _differs(left: Any, right: Any) -> bool:
    """Compare a stored value with an incoming one, treating None/'' as equal."""
    if left is None and right in (None, ""):
        return False
    if right is None and left in (None, ""):
        return False
    if isinstance(left, (int, float)) or isinstance(right, (int, float)):
        try:
            return float(left) != float(right)
        except (TypeError, ValueError):
            return True
    return str(left) != str(right)


class Store:
    """Thin wrapper around a SQLite database holding normalised records."""

    def __init__(self, path: Path, *, audit_dir: Path | None = None) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.audit_dir = Path(audit_dir) if audit_dir else self.path.parent / "audit"
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        self._create_schema()

    # -- schema -------------------------------------------------------------
    def _create_schema(self) -> None:
        variant_cols = ",\n  ".join(f'"{name}" {_sql_type(name)}' for name in VARIANT_COLUMNS[1:])
        product_cols = ",\n  ".join(
            f'"{name}" {_sql_type(name)}' for name in PRODUCT_COLUMNS if name != "product_key"
        )
        self.conn.executescript(
            f"""
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT
            );

            CREATE TABLE IF NOT EXISTS variants (
              "variant_key" TEXT PRIMARY KEY,
              {variant_cols}
            );

            CREATE TABLE IF NOT EXISTS products (
              "product_key" TEXT PRIMARY KEY,
              {product_cols}
            );

            CREATE TABLE IF NOT EXISTS crawl_log (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              run_id TEXT,
              region_code TEXT,
              task_type TEXT,
              target_url TEXT,
              endpoint_purpose TEXT,
              http_status INTEGER,
              started_at_utc TEXT,
              finished_at_utc TEXT,
              duration_seconds REAL,
              category_pages INTEGER,
              products_discovered INTEGER,
              products_ok INTEGER,
              products_partial INTEGER,
              products_failed INTEGER,
              variants_written INTEGER,
              retry_count INTEGER,
              failure_type TEXT,
              error_message TEXT,
              recon_status TEXT,
              data_coverage_note TEXT,
              program_version TEXT,
              config_version TEXT
            );

            CREATE TABLE IF NOT EXISTS tasks (
              region_code TEXT,
              task_key TEXT,
              status TEXT,
              detail TEXT,
              finished_at_utc TEXT,
              PRIMARY KEY (region_code, task_key)
            );

            CREATE TABLE IF NOT EXISTS conflicts (
              variant_key TEXT,
              existing_captured_at TEXT,
              incoming_captured_at TEXT,
              reason TEXT,
              logged_at_utc TEXT
            );

            CREATE TABLE IF NOT EXISTS categories (
              region_code TEXT,
              node_key TEXT,
              level INTEGER,
              node_id TEXT,
              parent_id TEXT,
              name TEXT,
              path_names TEXT,
              listing_url TEXT,
              product_count INTEGER,
              PRIMARY KEY (region_code, node_key)
            );

            -- one row per scheduled/manual run, used by the weekly updater
            CREATE TABLE IF NOT EXISTS runs (
              run_id TEXT PRIMARY KEY,
              started_at_utc TEXT,
              finished_at_utc TEXT,
              mode TEXT,
              markets TEXT,
              variants_total INTEGER,
              variants_new INTEGER,
              variants_updated INTEGER,
              variants_delisted INTEGER,
              history_rows INTEGER,
              products_total INTEGER,
              notes TEXT
            );

            -- appended only when price / stock / listing state actually changes
            CREATE TABLE IF NOT EXISTS variant_history (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              run_id TEXT,
              variant_key TEXT,
              region_code TEXT,
              captured_at_utc TEXT,
              change_type TEXT,
              price_current REAL,
              previous_price REAL,
              stock_status TEXT,
              previous_stock_status TEXT,
              is_purchasable INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_history_key
              ON variant_history(variant_key, id);
            CREATE INDEX IF NOT EXISTS idx_history_run
              ON variant_history(run_id);
            """
        )
        self.set_meta("schema_version", str(SCHEMA_VERSION))
        self._ensure_columns()

    def _ensure_columns(self) -> None:
        """Add columns introduced after an existing database was created."""
        for table, columns in (("variants", VARIANT_COLUMNS), ("products", PRODUCT_COLUMNS)):
            existing = {
                row["name"]
                for row in self.conn.execute(f"PRAGMA table_info({table})").fetchall()
            }
            for name in columns:
                if name in existing:
                    continue
                self.conn.execute(f'ALTER TABLE {table} ADD COLUMN "{name}" {_sql_type(name)}')

    # -- meta ---------------------------------------------------------------
    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    # -- writes -------------------------------------------------------------
    def upsert_variant(self, record: VariantRecord, run_id: str | None = None) -> str:
        """Insert or update one variant.

        Returns ``inserted`` / ``updated`` / ``unchanged`` / ``conflict``.
        When a price or stock change is detected a row is appended to
        ``variant_history`` so the weekly updater can report what moved.
        """
        key = record.get("variant_key")
        if not key:
            raise ValueError("variant record without variant_key")
        if run_id:
            record.values["last_run_id"] = run_id

        existing = self.conn.execute(
            'SELECT "captured_at_utc", "price_current", "stock_status", "is_listed", '
            '"is_purchasable" FROM variants WHERE "variant_key"=?',
            (key,),
        ).fetchone()
        columns = list(VARIANT_COLUMNS)
        placeholders = ", ".join("?" for _ in columns)
        quoted = ", ".join(f'"{name}"' for name in columns)
        assignments = ", ".join(f'"{name}"=excluded."{name}"' for name in columns[1:])
        values = record.as_row()
        outcome = "inserted"
        change_type = ""

        if existing:
            prev_captured = existing["captured_at_utc"] or ""
            incoming = record.get("captured_at_utc") or ""
            if prev_captured and incoming and incoming < prev_captured:
                # Older data must never overwrite newer data silently.
                self.conn.execute(
                    "INSERT INTO conflicts(variant_key, existing_captured_at, "
                    "incoming_captured_at, reason, logged_at_utc) VALUES(?,?,?,?,?)",
                    (key, prev_captured, incoming, "older capture rejected", incoming),
                )
                return "conflict"
            price_changed = _differs(existing["price_current"], record.get("price_current"))
            stock_changed = _differs(existing["stock_status"], record.get("stock_status"))
            relisted = not bool(existing["is_listed"])
            if relisted:
                change_type = "relisted"
            elif price_changed and stock_changed:
                change_type = "price+stock"
            elif price_changed:
                change_type = "price"
            elif stock_changed:
                change_type = "stock"
            outcome = "updated" if change_type else "unchanged"

        self.conn.execute(
            f"INSERT INTO variants({quoted}) VALUES({placeholders}) "
            f"ON CONFLICT(variant_key) DO UPDATE SET {assignments}",
            values,
        )
        if change_type and run_id:
            self.conn.execute(
                "INSERT INTO variant_history(run_id, variant_key, region_code, captured_at_utc, "
                "change_type, price_current, previous_price, stock_status, "
                "previous_stock_status, is_purchasable) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    key,
                    record.get("region_code"),
                    record.get("captured_at_utc"),
                    change_type,
                    record.get("price_current"),
                    existing["price_current"] if existing else None,
                    record.get("stock_status"),
                    existing["stock_status"] if existing else None,
                    1 if record.get("is_purchasable") is True else 0,
                ),
            )
        self._audit("variants", record.values)
        return outcome

    def upsert_product(self, record: ProductRecord) -> None:
        key = record.values.get("product_key")
        if not key:
            raise ValueError("product record without product_key")
        columns = list(PRODUCT_COLUMNS)
        placeholders = ", ".join("?" for _ in columns)
        assignments = ", ".join(f'"{name}"=excluded."{name}"' for name in columns[1:])
        self.conn.execute(
            f"INSERT INTO products({', '.join(columns)}) VALUES({placeholders}) "
            f"ON CONFLICT(product_key) DO UPDATE SET {assignments}",
            record.as_row(),
        )

    def add_log(self, entry: LogEntry) -> None:
        columns = list(LOG_COLUMNS)
        placeholders = ", ".join("?" for _ in columns)
        self.conn.execute(
            f"INSERT INTO crawl_log({', '.join(columns)}) VALUES({placeholders})",
            entry.as_row(),
        )

    def save_categories(self, region_code: str, rows: Iterable[dict[str, Any]]) -> None:
        payload = [
            (
                region_code,
                row["node_key"],
                row["level"],
                row["node_id"],
                row.get("parent_id"),
                row["name"],
                row.get("category_path", ""),
                row.get("listing_url", ""),
                row.get("product_count", 0),
            )
            for row in rows
        ]
        if not payload:
            return
        self.conn.executemany(
            "INSERT INTO categories(region_code, node_key, level, node_id, parent_id, name, "
            "path_names, listing_url, product_count) VALUES(?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(region_code, node_key) DO UPDATE SET "
            "product_count=excluded.product_count, listing_url=excluded.listing_url",
            payload,
        )

    def mark_task(self, region_code: str, task_key: str, status: str, detail: str = "") -> None:
        self.conn.execute(
            "INSERT INTO tasks(region_code, task_key, status, detail, finished_at_utc) "
            "VALUES(?,?,?,?,datetime('now')) "
            "ON CONFLICT(region_code, task_key) DO UPDATE SET status=excluded.status, "
            "detail=excluded.detail, finished_at_utc=excluded.finished_at_utc",
            (region_code, task_key, status, detail),
        )

    # -- run bookkeeping (weekly updater) ------------------------------------
    def start_run(self, run_id: str, *, mode: str, markets: str, started_at: str) -> None:
        self.conn.execute(
            "INSERT INTO runs(run_id, started_at_utc, mode, markets) VALUES(?,?,?,?) "
            "ON CONFLICT(run_id) DO UPDATE SET mode=excluded.mode, markets=excluded.markets",
            (run_id, started_at, mode, markets),
        )

    def finish_run(
        self,
        run_id: str,
        *,
        finished_at: str,
        variants_total: int,
        variants_new: int,
        variants_updated: int,
        variants_delisted: int,
        history_rows: int,
        products_total: int,
        notes: str = "",
    ) -> None:
        self.conn.execute(
            "UPDATE runs SET finished_at_utc=?, variants_total=?, variants_new=?, "
            "variants_updated=?, variants_delisted=?, history_rows=?, products_total=?, "
            "notes=? WHERE run_id=?",
            (
                finished_at,
                variants_total,
                variants_new,
                variants_updated,
                variants_delisted,
                history_rows,
                products_total,
                notes[:2000],
                run_id,
            ),
        )

    def refresh_product_summaries(self, region_code: str) -> int:
        """Recompute the product summary rows from the variant table.

        Called at the end of every market run so ``商品汇总`` never shows stale
        "purchasable" numbers for products that were just delisted.
        """
        rows = self.conn.execute(
            'SELECT COALESCE(NULLIF("product_url_key",""), "cn_product_code") AS token, '
            '"is_listed", "price_current", "color_display_code", "size_display_code", '
            '"is_purchasable", "stock_status", "captured_at_utc", "parse_status", '
            '"product_first_seen_utc" '
            "FROM variants WHERE region_code=?",
            (region_code,),
        ).fetchall()
        if not rows:
            return 0

        agg: dict[str, dict[str, Any]] = {}
        for row in rows:
            token = (row["token"] or "").strip()
            if not token:
                continue
            bucket = agg.setdefault(
                token,
                {
                    "variant_count": 0,
                    "listed": 0,
                    "colors": set(),
                    "sizes": set(),
                    "prices": [],
                    "purchasable": 0,
                    "out_of_stock": 0,
                    "unknown": 0,
                    "low_stock": 0,
                    "last_captured": "",
                    "first_seen": "",
                    "parse_worst": "ok",
                },
            )
            bucket["variant_count"] += 1
            first = row["product_first_seen_utc"] or ""
            if first and (not bucket["first_seen"] or first < bucket["first_seen"]):
                bucket["first_seen"] = first
            if not row["is_listed"]:
                continue
            bucket["listed"] += 1
            if row["color_display_code"]:
                bucket["colors"].add(row["color_display_code"])
            if row["size_display_code"]:
                bucket["sizes"].add(row["size_display_code"])
            if row["price_current"] is not None:
                bucket["prices"].append(row["price_current"])
            if row["is_purchasable"]:
                bucket["purchasable"] += 1
            status = row["stock_status"]
            if status == "out_of_stock":
                bucket["out_of_stock"] += 1
            elif status == "unknown":
                bucket["unknown"] += 1
            elif status == "low_stock":
                bucket["low_stock"] += 1
            captured = row["captured_at_utc"] or ""
            if captured > bucket["last_captured"]:
                bucket["last_captured"] = captured
            rank = {"ok": 0, "partial": 1, "needs_review": 2, "failed": 3}
            if rank.get(row["parse_status"], 0) > rank.get(bucket["parse_worst"], 0):
                bucket["parse_worst"] = row["parse_status"]

        payload = []
        for token, bucket in agg.items():
            prices = bucket["prices"]
            payload.append(
                (
                    len(bucket["colors"]),
                    len(bucket["sizes"]),
                    bucket["variant_count"],
                    bucket["listed"],
                    min(prices) if prices else None,
                    max(prices) if prices else None,
                    bucket["purchasable"],
                    bucket["out_of_stock"],
                    bucket["unknown"],
                    bucket["low_stock"],
                    bucket["first_seen"] or None,
                    bucket["last_captured"] or None,
                    bucket["parse_worst"],
                    f"{region_code}|{token}",
                )
            )
        self.conn.executemany(
            "UPDATE products SET color_count=?, size_count=?, variant_count=?, "
            "listed_variant_count=?, price_min_current=?, price_max_current=?, "
            "purchasable_variant_count=?, out_of_stock_variant_count=?, "
            "unknown_stock_variant_count=?, low_stock_variant_count=?, "
            "first_seen_utc=?, last_captured_utc=?, parse_status=? "
            "WHERE product_key=?",
            payload,
        )
        return len(payload)

    def reconcile_region(self, region_code: str, run_id: str) -> int:
        """Mark variants that the current run did **not** see as ``not_listed``.

        Only call this for a market whose catalogue was fully enumerated and
        fully parsed - otherwise a partial crawl would look like a mass
        delisting. Rows are never deleted: history and traceability stay intact.
        """
        stale = self.conn.execute(
            'SELECT "variant_key", "price_current", "stock_status" FROM variants '
            'WHERE region_code=? AND is_listed=1 '
            'AND ("last_run_id" IS NULL OR "last_run_id"<>?)',
            (region_code, run_id),
        ).fetchall()
        if not stale:
            return 0
        note = f"not present in catalogue run {run_id}"
        self.conn.executemany(
            'UPDATE variants SET is_listed=0, stock_status=?, is_purchasable=0, '
            'availability_note=? WHERE variant_key=?',
            [("not_listed", note, row["variant_key"]) for row in stale],
        )
        self.conn.executemany(
            "INSERT INTO variant_history(run_id, variant_key, region_code, captured_at_utc, "
            "change_type, price_current, previous_price, stock_status, previous_stock_status, "
            "is_purchasable) VALUES(?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    run_id,
                    row["variant_key"],
                    region_code,
                    datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
                    "delisted",
                    None,
                    row["price_current"],
                    "not_listed",
                    row["stock_status"],
                    0,
                )
                for row in stale
            ],
        )
        return len(stale)

    def history_rows(self, run_id: str) -> int:
        return int(
            self.conn.execute(
                "SELECT COUNT(*) AS c FROM variant_history WHERE run_id=?", (run_id,)
            ).fetchone()["c"]
        )

    def history_summary(self, run_id: str) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT change_type, COUNT(*) AS c FROM variant_history WHERE run_id=? "
            "GROUP BY change_type",
            (run_id,),
        ).fetchall()
        return {row["change_type"]: int(row["c"]) for row in rows}

    def recent_runs(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM runs ORDER BY started_at_utc DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(row) for row in rows]

    def is_task_done(self, region_code: str, task_key: str) -> bool:
        row = self.conn.execute(
            "SELECT status FROM tasks WHERE region_code=? AND task_key=?",
            (region_code, task_key),
        ).fetchone()
        return bool(row) and row["status"] == "ok"

    def clear_tasks(self, region_code: str | None = None) -> None:
        if region_code:
            self.conn.execute("DELETE FROM tasks WHERE region_code=?", (region_code,))
        else:
            self.conn.execute("DELETE FROM tasks")

    def _audit(self, kind: str, payload: dict[str, Any]) -> None:
        """Append the record to a JSONL audit file (one file per kind)."""
        path = self.audit_dir / f"{kind}.jsonl"
        try:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
        except OSError:  # pragma: no cover - audit must never break the crawl
            pass

    # -- reads --------------------------------------------------------------
    def count_variants(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) AS c FROM variants").fetchone()["c"])

    def count_products(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) AS c FROM products").fetchone()["c"])

    def iter_variants(self, order_by: Sequence[str] | None = None) -> Iterator[sqlite3.Row]:
        order = order_by or (
            "region_code",
            "product_name",
            "color_display_code",
            "size_display_code",
        )
        clause = ", ".join(f'"{name}"' for name in order)
        cursor = self.conn.execute(f"SELECT * FROM variants ORDER BY {clause}")
        yield from cursor

    def iter_products(self, order_by: Sequence[str] | None = None) -> Iterator[sqlite3.Row]:
        order = order_by or ("region_code", "product_name")
        clause = ", ".join(f'"{name}"' for name in order)
        cursor = self.conn.execute(f"SELECT * FROM products ORDER BY {clause}")
        yield from cursor

    def iter_logs(self) -> Iterator[sqlite3.Row]:
        cursor = self.conn.execute(
            "SELECT * FROM crawl_log ORDER BY region_code, task_type, started_at_utc"
        )
        yield from cursor

    def iter_categories(self) -> Iterator[sqlite3.Row]:
        cursor = self.conn.execute(
            "SELECT * FROM categories ORDER BY region_code, level, node_key"
        )
        yield from cursor

    def variant_counts_by_region(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT region_code, COUNT(*) AS c FROM variants GROUP BY region_code"
        ).fetchall()
        return {row["region_code"]: int(row["c"]) for row in rows}

    def known_product_keys(self, region_code: str) -> set[str]:
        rows = self.conn.execute(
            "SELECT product_key FROM products WHERE region_code=?", (region_code,)
        ).fetchall()
        return {row["product_key"] for row in rows}

    def archive_run(self, run_id: str, snapshot_dir: Path) -> None:
        """Copy the normalised tables to a dated JSON snapshot (history support)."""
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        target = snapshot_dir / f"variants_{run_id}.jsonl"
        with target.open("w", encoding="utf-8") as handle:
            for row in self.iter_variants():
                handle.write(json.dumps(dict(row), ensure_ascii=False, default=str) + "\n")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()
