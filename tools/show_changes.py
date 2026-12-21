"""Show the scheduled-update history and what changed in the latest runs.

Usage:  python tools/show_changes.py [output_dir] [runs] [--history]
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.storage import Store  # noqa: E402


def main(argv: list[str]) -> int:
    args = [item for item in argv[1:] if not item.startswith("--")]
    output_dir = Path(args[0] if args else "output")
    limit = int(args[1]) if len(args) > 1 else 6
    show_history = "--history" in argv

    db_path = output_dir / "uniqlo_current_all_markets.sqlite"
    if not db_path.exists():
        print(f"missing {db_path}")
        return 2

    with Store(db_path) as store:
        print(f"database: {db_path}\n")
        print("最近运行记录")
        print("-" * 100)
        header = f"{'run_id':26s} {'mode':7s} {'finished':21s} {'new':>7s} {'upd':>7s} {'delist':>7s} {'hist':>6s}"
        print(header)
        for run in store.recent_runs(limit):
            print(
                f"{str(run['run_id'])[:26]:26s} {str(run['mode'] or '')[:7]:7s} "
                f"{str(run['finished_at_utc'] or '')[:21]:21s} "
                f"{run['variants_new'] or 0:7d} {run['variants_updated'] or 0:7d} "
                f"{run['variants_delisted'] or 0:7d} {run['history_rows'] or 0:6d}"
            )

        latest = store.recent_runs(1)
        if latest:
            run_id = latest[0]["run_id"]
            summary = store.history_summary(run_id)
            print(f"\n本次（{run_id}）变动分类：{summary or '无变动'}")
            rows = store.conn.execute(
                "SELECT region_code, change_type, COUNT(*) AS n FROM variant_history "
                "WHERE run_id=? GROUP BY 1,2 ORDER BY 1,2",
                (run_id,),
            ).fetchall()
            for row in rows:
                print(f"  {row['region_code']}  {row['change_type']:14s} {row['n']}")

        print("\n当前库存状态分布")
        for row in store.conn.execute(
            "SELECT region_code, stock_status, COUNT(*) AS n FROM variants "
            "GROUP BY 1,2 ORDER BY 1,2"
        ):
            print(f"  {row['region_code']}  {row['stock_status']:14s} {row['n']}")

        if show_history:
            print("\n最新 20 条价格/库存变动")
            for row in store.conn.execute(
                "SELECT variant_key, change_type, previous_price, price_current, "
                "previous_stock_status, stock_status FROM variant_history "
                "ORDER BY id DESC LIMIT 20"
            ):
                print(
                    f"  {row['variant_key']:34s} {row['change_type']:10s} "
                    f"{row['previous_price']} -> {row['price_current']}  "
                    f"{row['previous_stock_status']} -> {row['stock_status']}"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
