"""Show the local web build version, optionally compare it with a deployed site.

    python tools/web_version.py                       # local only
    python tools/web_version.py --url https://x.dev/  # compare with the live site
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path


def read_manifest_data_dir(web: Path) -> dict:
    return json.loads((web / "data" / "manifest.json").read_text(encoding="utf-8"))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("output_dir", nargs="?", default="output")
    parser.add_argument("--url", default="", help="deployed site root, e.g. https://x.pages.dev/")
    args = parser.parse_args(argv[1:])

    web = Path(args.output_dir) / "web"
    if not (web / "data" / "manifest.json").exists():
        print(f"missing {web / 'data' / 'manifest.json'}")
        return 2

    local = read_manifest_data_dir(web)
    files = [path for path in web.rglob("*") if path.is_file()]
    print("local")
    print(f"  generated_at : {local.get('generated_at')}")
    print(f"  run_id       : {local.get('run_id')}")
    print(f"  records      : {local.get('total_records'):,}")
    print(f"  files/size   : {len(files)} / {sum(p.stat().st_size for p in files) / 1048576:.1f} MB")

    if not args.url:
        return 0

    url = args.url.rstrip("/") + "/data/manifest.json"
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            live = json.loads(response.read().decode("utf-8"))
    except Exception as error:  # noqa: BLE001
        print(f"\nremote\n  FAILED to fetch {url}: {type(error).__name__}: {error}")
        return 2

    print("\nremote")
    print(f"  generated_at : {live.get('generated_at')}")
    print(f"  run_id       : {live.get('run_id')}")
    print(f"  records      : {live.get('total_records'):,}")

    same = live.get("generated_at") == local.get("generated_at")
    print(f"\n{'IN SYNC' if same else 'OUT OF SYNC'} - "
          f"{'线上就是当前版本' if same else '线上还是旧版本，需要重新部署'}")
    return 0 if same else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
