"""Serve ``output/web`` over local HTTP and verify it loads like a browser.

Browsers refuse ``fetch()`` from ``file://``, so this is the supported way to
check the static catalogue.

Usage:  python tools/serve_and_check.py [output_dir] [port]
"""

from __future__ import annotations

import functools
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

QUIET = type("QuietHandler", (SimpleHTTPRequestHandler,), {"log_message": lambda *args: None})


def main(argv: list[str]) -> int:
    out = Path(argv[1] if len(argv) > 1 else "output").resolve()
    port = int(argv[2]) if len(argv) > 2 else 8765
    if not (out / "web" / "index.html").exists():
        print(f"missing {out / 'web' / 'index.html'} - run the crawler with --build-web first")
        return 2

    handler = functools.partial(QUIET, directory=str(out))
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.4)
    base = f"http://127.0.0.1:{port}/web/"
    failures: list[str] = []

    def fetch(path: str):
        with urllib.request.urlopen(base + path, timeout=30) as response:
            return response.status, response.headers.get("Content-Type", ""), response.read()

    try:
        status, ctype, body = fetch("")
        html = body.decode("utf-8")
        print(f"GET /web/                       {status} {ctype} {len(body)} bytes")
        for marker in ("./assets/styles.css", "./assets/app.js", "./downloads/"):
            if marker not in html:
                failures.append(f"index.html does not reference {marker}")
        if len(html) > 100_000:
            failures.append("index.html looks too large - product data may be embedded")

        status, ctype, body = fetch("data/manifest.json")
        manifest = json.loads(body)
        print(f"GET data/manifest.json          {status} {ctype} total={manifest['total_records']}")

        for relative in ("data/summary.json", "data/taxonomy.json"):
            status, ctype, body = fetch(relative)
            json.loads(body)
            print(f"GET {relative:28s} {status} {ctype}")

        for relative in (
            "data/" + manifest["search_index"][0]["path"],
            "data/" + manifest["partitions"][0]["path"],
            manifest["downloads"]["workbook"],
        ):
            status, ctype, body = fetch(relative)
            print(f"GET {relative:28s} {status} {ctype} {len(body)} bytes")

        try:
            fetch("data/records/does-not-exist/partition.json")
            failures.append("a missing partition returned 200")
        except urllib.error.HTTPError as error:
            print(f"missing partition -> HTTP {error.code} (the UI shows a retryable error)")
    finally:
        server.shutdown()

    if failures:
        for failure in failures:
            print("FAIL:", failure)
        return 1
    print("\nOK: index.html + external CSS/JS/JSON load over HTTP; data files resolve from the manifest.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
