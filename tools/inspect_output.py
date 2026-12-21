"""Inspect a generated output directory (workbook + web data contract).

Usage:  python tools/inspect_output.py output
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from openpyxl import load_workbook


def main(argv: list[str]) -> int:
    out = Path(argv[1] if len(argv) > 1 else "output")
    xlsx = out / "uniqlo_current_all_markets.xlsx"
    if not xlsx.exists():
        print(f"missing workbook: {xlsx}")
        return 2

    workbook = load_workbook(xlsx, read_only=True)
    print("sheets:", workbook.sheetnames)
    for name in workbook.sheetnames:
        sheet = workbook[name]
        rows = list(sheet.iter_rows(values_only=True))
        print(f"  {name}: {max(0, len(rows) - 1)} data rows x {len(rows[0]) if rows else 0} columns")
        if rows:
            print(f"    header: {', '.join(str(cell) for cell in rows[0][:10])} ...")
            for row in rows[1:2]:
                preview = ", ".join("" if cell is None else str(cell)[:24] for cell in row[:10])
                print(f"    first:  {preview}")
    workbook.close()

    web = out / "web"
    manifest_path = web / "data" / "manifest.json"
    if not manifest_path.exists():
        print(f"\nweb catalogue not built ({manifest_path} missing)")
        return 0

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    summary = json.loads((web / "data" / "summary.json").read_text(encoding="utf-8"))
    print("\nweb catalogue")
    print(f"  generated_at        {manifest['generated_at']}")
    print(f"  total_records       {manifest['total_records']}")
    print(f"  partition_sum       {manifest['partition_record_sum']}")
    print(f"  partitions          {len(manifest['partitions'])}")
    print(f"  search indexes      {len(manifest['search_index'])}")
    print(f"  markets             " + ", ".join(
        f"{item['code']}={item['variant_count']}({item['status']})" for item in manifest["markets"]
    ))
    print(f"  totals              {summary['totals']}")
    for warning in summary.get("completeness_warnings", []):
        print(f"  WARNING             {warning}")

    total = 0
    biggest = 0
    for part in manifest["partitions"]:
        path = web / "data" / part["path"]
        records = json.loads(path.read_text(encoding="utf-8"))
        total += len(records)
        biggest = max(biggest, path.stat().st_size)
        if len(records) != part["record_count"]:
            print(f"  MISMATCH {part['path']}: {len(records)} != {part['record_count']}")
    print(f"  re-read partitions  {total} records (largest partition {biggest / 1024:.0f} KiB)")
    print(f"  index.html           {(web / 'index.html').stat().st_size} bytes")

    report_path = out / "crawl_report.json"
    if report_path.exists():
        report = json.loads(report_path.read_text(encoding="utf-8"))
        print("\nconsistency:", json.dumps(report["consistency"], ensure_ascii=False))
        print("failures:", report["failures"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
