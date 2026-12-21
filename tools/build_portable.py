"""Build the portable (file://) copy + zip from an existing output/web.

Usage:  python tools/build_portable.py [output_dir]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.web_catalog import build_portable_bundle, validate_portable_bundle  # noqa: E402


def main(argv: list[str]) -> int:
    output_dir = Path(argv[1] if len(argv) > 1 else "output")
    web_dir = output_dir / "web"
    workbook = output_dir / "uniqlo_current_all_markets.xlsx"
    if not (web_dir / "index.html").exists():
        print(f"missing {web_dir / 'index.html'} - run the crawler with --build-web first")
        return 2
    if not workbook.exists():
        print(f"warning: {workbook} not found, the download link will be dead")

    target = output_dir / "uniqlo_web_portable"
    archive = output_dir / "uniqlo_web_portable.zip"
    result = build_portable_bundle(web_dir, workbook, target, zip_path=archive)

    validation = validate_portable_bundle(target)
    print("portable directory :", result["directory"])
    print("data files (js)    :", result["converted_files"])
    print("data size          : %.1f MB" % (result["data_bytes"] / (1024 * 1024)))
    print("zip                : %s (%.1f MB)" % (result["zip_path"], result["zip_bytes"] / (1024 * 1024)))
    print("validation         :", "OK" if validation["ok"] else "FAILED")
    for problem in validation["problems"]:
        print("  -", problem)
    print("records            :", validation.get("records"))

    manifest = json.loads((web_dir / "data" / "manifest.json").read_text(encoding="utf-8"))
    print("\n下一步：解压 uniqlo_web_portable.zip，双击 index.html 即可离线浏览。")
    print("数据版本：", manifest.get("generated_at"), "共", manifest.get("total_records"), "条变体")
    return 0 if validation["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
