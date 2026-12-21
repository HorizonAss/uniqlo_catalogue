"""Open the portable bundle over file:// in a real browser and verify it works."""
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

OUTPUT = Path(sys.argv[1] if len(sys.argv) > 1 else "output").resolve()
PAGE = OUTPUT / "uniqlo_web_portable" / "index.html"
url = PAGE.as_uri()
print("opening:", url)

console_errors: list[str] = []
failed_requests: list[str] = []

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    page.on("console", lambda msg: console_errors.append(f"{msg.type}: {msg.text}")
            if msg.type in ("error",) else None)
    page.on("requestfailed", lambda req: failed_requests.append(req.url))
    page.goto(url, wait_until="load", timeout=120000)

    page.wait_for_function(
        "document.querySelector('#footer-generated') && "
        "document.querySelector('#footer-generated').textContent !== '—'",
        timeout=60000,
    )
    print("title        :", page.title())
    print("protocol     :", page.evaluate("location.protocol"))
    print("generated    :", page.inner_text("#footer-generated"))
    print("download     :", page.get_attribute("#download-workbook", "href"))

    page.wait_for_function(
        "document.querySelectorAll('#entries .pcard').length > 0", timeout=120000
    )
    print("summary line :", page.inner_text("#results-summary"))
    print("cards shown  :", page.locator("#entries .pcard").count())

    # switch to the CN market: this loads data/search-index/CN.js on demand
    page.click("#market-radios input[value='CN']")
    page.wait_for_timeout(2500)
    print("CN summary   :", page.inner_text("#results-summary"))

    # search a CN variant id: 商品名走检索框，代码走「代码」检索字段
    page.fill("#filter-q", "644513")
    page.wait_for_timeout(1200)
    print("search 644513:", page.inner_text("#results-summary"))
    cards = page.locator("#entries .pcard")
    print("search hits  :", cards.count())
    if cards.count():
        print("first hit    :", cards.first.locator(".pcard__title-btn").inner_text())
        print("id cell      :", cards.first.locator(".pcard__id").inner_text())

        # 展开完整记录需要懒加载记录分区脚本
        before = len([u for u in failed_requests])
        cards.first.locator(".pcard__action").click()
        page.wait_for_function(
            "document.querySelector('#entries .pcard .record__field') !== null",
            timeout=120000,
        )
        detail = cards.first.locator(".pcard__detail")
        fields = cards.first.locator(".record__field").count()
        variants = cards.first.locator(".vtabs__pill").count()
        print("record fields:", fields, "variants:", variants)
        print("detail sample:", detail.inner_text()[:90].replace("\n", " | "))
        print("new failures :", len(failed_requests) - before)

    # workbook link exists next to the page
    href = page.get_attribute("#download-workbook", "href")
    target = (PAGE.parent / href).resolve()
    print("workbook     :", href, "->", "存在" if target.exists() else "缺失")

    page.screenshot(path=str(OUTPUT / "portable_preview.png"), full_page=False)
    browser.close()

print("\nconsole errors :", len(console_errors))
for line in console_errors[:10]:
    print("  ", line[:200])

# 商品缩略图本来就从官网按需加载：源站删图属于正常情况（页面会回退到主图或隐藏），
# 所以只把"非图片"的失败算作真正的问题
image_exts = (".jpg", ".jpeg", ".png", ".webp")
image_failures = [u for u in failed_requests if u.lower().endswith(image_exts)]
other_failures = [u for u in failed_requests if u not in image_failures]
print("failed requests:", len(failed_requests),
      f"(图片 {len(image_failures)} / 其它 {len(other_failures)})")
for line in failed_requests[:10]:
    print("  ", line[:200])
print("\nRESULT:", "PASS" if not console_errors and not other_failures else "CHECK")
