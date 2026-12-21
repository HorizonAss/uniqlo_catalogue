"""Pre-flight check before deploying ``output/web`` to a static host.

Usage:  python tools/check_deploy.py [output_dir] [--max-file-mb 25]

Checks, without reading every partition (fast):
  * index.html / assets / manifest exist and parse
  * every search-index shard and every partition declared in the manifest exists
  * file count and per-file size against the host limits
  * total payload size
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

CLOUDFLARE_MAX_FILE_MB = 25.0     # Pages: 25 MiB per file
CLOUDFLARE_MAX_FILES = 20_000
GITHUB_PAGES_MAX_FILE_MB = 100.0  # Pages: 100 MB per file
GITHUB_PAGES_MAX_SITE_MB = 1000.0

HOSTS = {
    "cloudflare": (CLOUDFLARE_MAX_FILE_MB, CLOUDFLARE_MAX_FILES, None),
    "github": (GITHUB_PAGES_MAX_FILE_MB, 100_000, GITHUB_PAGES_MAX_SITE_MB),
}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("output_dir", nargs="?", default="output")
    parser.add_argument("--host", default="cloudflare", choices=sorted(HOSTS))
    parser.add_argument("--max-file-mb", type=float, default=None)
    args = parser.parse_args(argv[1:])

    web = Path(args.output_dir) / "web"
    manifest_path = web / "data" / "manifest.json"
    if not manifest_path.exists():
        print(f"FAIL: {manifest_path} not found - run the crawler with --build-web first")
        return 2

    max_file_mb, max_files, max_site_mb = HOSTS[args.host]
    if args.max_file_mb is not None:
        max_file_mb = args.max_file_mb

    problems: list[str] = []
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    for required in ("index.html", "assets/app.js", "assets/styles.css",
                     "data/summary.json", "data/taxonomy.json"):
        if not (web / required).exists():
            problems.append(f"missing {required}")

    for index in manifest.get("search_index", []):
        for part in index.get("parts") or [index.get("path")]:
            if part and not (web / "data" / part).exists():
                problems.append(f"missing search index part {part}")
    for part in manifest.get("partitions", []):
        if not (web / "data" / part["path"]).exists():
            problems.append(f"missing partition {part['path']}")

    files = [path for path in web.rglob("*") if path.is_file()]
    total = sum(path.stat().st_size for path in files)
    biggest = max(files, key=lambda path: path.stat().st_size)
    biggest_mb = biggest.stat().st_size / (1024 * 1024)
    total_mb = total / (1024 * 1024)

    if biggest_mb > max_file_mb:
        problems.append(
            f"{biggest.relative_to(web)} is {biggest_mb:.1f} MB > {max_file_mb:.0f} MB per-file limit "
            f"of {args.host}"
        )
    if len(files) > max_files:
        problems.append(f"{len(files)} files > {max_files} file limit of {args.host}")
    if max_site_mb and total_mb > max_site_mb:
        problems.append(f"site is {total_mb:.0f} MB > {max_site_mb:.0f} MB limit of {args.host}")

    print(f"target host     : {args.host} (max {max_file_mb:.0f} MB/file, {max_files:,} files)")
    print(f"files           : {len(files):,}")
    print(f"total size      : {total_mb:.1f} MB")
    print(f"largest file    : {biggest.relative_to(web)} ({biggest_mb:.1f} MB)")
    print(f"data version    : {manifest.get('generated_at')}")
    print(f"records         : {manifest.get('total_records'):,}")
    print(f"markets         : {', '.join(m['code'] for m in manifest.get('markets', []))}")

    if problems:
        print("\nFAIL")
        for problem in problems:
            print("  -", problem)
        return 1
    print("\nOK: ready to deploy")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
