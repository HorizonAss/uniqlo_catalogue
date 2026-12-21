"""Verify the web UI now shows CN department counts (not 0)."""
import functools
import json
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

OUTPUT = Path(sys.argv[1] if len(sys.argv) > 1 else "output").resolve()
PORT = 8791
Handler = functools.partial(type("Q", (SimpleHTTPRequestHandler,), {"log_message": lambda *a: None}),
                            directory=str(OUTPUT))
server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
time.sleep(0.4)

taxonomy = json.loads((OUTPUT / "web" / "data" / "taxonomy.json").read_text(encoding="utf-8"))
expected = {
    region["code"]: [(node["name"], node["record_count"]) for node in region["nodes"]]
    for region in taxonomy["regions"]
}

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)[:200]))
    page.goto(f"http://127.0.0.1:{PORT}/web/", wait_until="domcontentloaded")
    page.wait_for_function("document.querySelectorAll('#taxonomy-tree li').length > 0",
                           timeout=60000)

    for code, nodes in expected.items():
        page.click(f"#market-radios input[value='{code}']")
        page.wait_for_timeout(400)
        rows = page.eval_on_selector_all(
            "#taxonomy-tree > ul > li > .tree__row",
            "els => els.map(e => e.innerText.replace(/\\s+/g, ' ').trim())",
        )
        print(f"{code}: {rows}")
        for name, count in nodes:
            found = [row for row in rows if f" {name} " in f" {row} "]
            if not found:
                raise SystemExit(f"FAIL: {code}/{name} not rendered")
            # the UI formats counts with thousands separators
            if str(count) not in found[0].replace(",", ""):
                raise SystemExit(f"FAIL: {code}/{name} expected {count}, row={found[0]}")
    browser.close()

server.shutdown()
print("\nerrors:", errors or "none")
print("RESULT: PASS - 每个市场的 L1 数量都按 taxonomy.json 渲染（CN 不再是 0）")
