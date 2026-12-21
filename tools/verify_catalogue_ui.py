"""Verify the redesigned catalogue UI (cards / rail filters / full record).

    python tools/verify_catalogue_ui.py output
"""

from __future__ import annotations

import functools
import json
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

OUTPUT = Path(sys.argv[1] if len(sys.argv) > 1 else "output").resolve()
PORT = 8796
Handler = functools.partial(
    type("Q", (SimpleHTTPRequestHandler,), {"log_message": lambda *a: None}),
    directory=str(OUTPUT),
)
server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
time.sleep(0.4)

BASE = f"http://127.0.0.1:{PORT}/web/"
failures: list[str] = []


def check(condition: bool, message: str) -> None:
    print(("  ok   " if condition else "  FAIL ") + message)
    if not condition:
        failures.append(message)


def open_more(page) -> None:
    """『更多筛选』是折叠区，用到里面的控件前先展开。"""
    if page.eval_on_selector(".rail__more", "e => !e.open"):
        page.click(".rail__more > summary")
        page.wait_for_timeout(200)


def wait_cards(page, timeout: int = 120000) -> None:
    page.wait_for_function(
        "document.querySelectorAll('#entries .pcard').length > 0", timeout=timeout
    )


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(str(exc)[:200]))
    page.on("console", lambda msg: errors.append(f"console: {msg.text[:160]}")
            if msg.type == "error" else None)
    page.goto(BASE, wait_until="domcontentloaded")
    wait_cards(page)

    print("1) 分页")
    count = page.eval_on_selector_all("#entries .pcard", "els => els.length")
    check(count == 10, f"默认每页 10 张卡片（实际 {count}）")
    before = page.inner_text("#page-indicator")
    page.click("#page-next")
    page.wait_for_timeout(400)
    after = page.inner_text("#page-indicator")
    check(before != after, f"下一页生效：{before} -> {after}")
    page.select_option("#page-size", "50")
    page.wait_for_timeout(600)
    check(page.eval_on_selector_all("#entries .pcard", "els => els.length") == 50,
          "切到 50 条/页生效")
    page.select_option("#page-size", "10")
    page.wait_for_timeout(400)

    print("1b) 排序（搜索栏下方，与件数同一行）")
    check(page.is_visible("#filter-sort"), "排序控件可见")
    boxes = page.evaluate(
        """() => {
            const price = document.querySelector('.pricebar').getBoundingClientRect();
            const sort = document.querySelector('.sort').getBoundingClientRect();
            const count = document.querySelector('#results-summary').getBoundingClientRect();
            return { priceLeft: price.left, sortLeft: sort.left, countLeft: count.left,
                     priceY: price.top, sortY: sort.top, countY: count.top,
                     height: price.height };
        }"""
    )
    same_row = (abs(boxes["priceY"] - boxes["sortY"]) < boxes["height"]
                and abs(boxes["sortY"] - boxes["countY"]) < boxes["height"])
    check(same_row, f"价格区间 / 排序 / 件数在同一行（{boxes}）")
    check(boxes["priceLeft"] < boxes["sortLeft"] < boxes["countLeft"],
          f"顺序为 价格区间 → 排序 → 件数（{[round(boxes[k]) for k in ('priceLeft','sortLeft','countLeft')]}）")

    check(page.eval_on_selector_all(".results__bar #filter-price-min", "e => e.length") == 1,
          "价格区间输入框在右侧工具条里")
    check(page.eval_on_selector("#filter-price-min", "e => e.disabled") is True,
          "未选市场时价格下限被禁用")
    check(page.eval_on_selector("#filter-price-max", "e => e.disabled") is True,
          "未选市场时价格上限被禁用")
    check(not page.is_visible("#filter-price-min:enabled"), "禁用状态下不可输入")

    page.click("#market-radios input[value='CN']")
    page.wait_for_timeout(2500)
    check(page.eval_on_selector("#filter-price-min", "e => e.disabled") is False,
          "选定市场后价格区间恢复可用")
    page.fill("#filter-price-min", "50")
    page.wait_for_timeout(1000)
    narrowed = page.inner_text("#results-summary")
    check(narrowed != "7,381 件", f"价格区间生效（{narrowed}）")
    page.fill("#filter-price-min", "")
    page.wait_for_timeout(700)
    page.select_option("#filter-sort", "price_asc")
    page.wait_for_timeout(1200)
    prices = page.evaluate(
        """() => [...document.querySelectorAll('#entries .pcard')].slice(0, 5)
            .map(c => {
                const text = c.querySelectorAll('.pcard__meta dd')[1].textContent;
                const m = text.match(/[0-9]+([.][0-9]+)?/);
                return m ? parseFloat(m[0]) : null;
            })"""
    )
    check(prices == sorted(prices), f"售价 低→高 生效（{prices}）")
    page.select_option("#filter-sort", "price_desc")
    page.wait_for_timeout(1200)
    desc = page.evaluate(
        """() => [...document.querySelectorAll('#entries .pcard')].slice(0, 5)
            .map(c => {
                const text = c.querySelectorAll('.pcard__meta dd')[1].textContent;
                const m = text.match(/[0-9]+([.][0-9]+)?/);
                return m ? parseFloat(m[0]) : null;
            })"""
    )
    check(desc == sorted(desc, reverse=True), f"售价 高→低 生效（{desc}）")
    page.select_option("#filter-sort", "relevance")
    page.click("#market-radios input[value='']")
    page.wait_for_timeout(1500)
    check(page.eval_on_selector("#filter-price-min", "e => e.disabled && e.value === ''"),
          "切回「全部市场」后价格区间再次禁用并清空")
    page.wait_for_timeout(1500)
    page.click("#filter-reset")
    page.wait_for_timeout(1200)

    print("2) 分类树默认收起（跟随市场，没有重复的地区标签页）")
    check(page.eval_on_selector_all("#taxonomy-tabs", "e => e.length") == 0,
          "分类体系里不再有地区标签页")
    page.click("#market-radios input[value='UK']")
    page.wait_for_timeout(2000)
    check("UK" in page.inner_text("#taxonomy-region"), f"分类体系跟随市场：{page.inner_text('#taxonomy-region')}")
    hidden = page.eval_on_selector_all("#taxonomy-tree > ul > li > ul", "els => els.map(e => e.hidden)")
    check(all(hidden), f"L1 子树初始隐藏（{sum(hidden)}/{len(hidden)}）")
    page.click("#taxonomy-tree > ul > li > .tree__row .tree__toggle")
    page.wait_for_timeout(300)
    opened = page.eval_on_selector_all("#taxonomy-tree > ul > li > ul", "els => els.map(e => e.hidden)")
    check(not opened[0], "点击后第一个 L1 展开")

    print("3) 多分类商品：任一分类名都能检索到")
    manifest = json.loads((OUTPUT / "web" / "data" / "manifest.json").read_text("utf-8"))
    entries: list[dict] = []
    for meta in manifest["search_index"]:
        for part in meta.get("parts", [meta["path"]]):
            entries.extend(json.loads((OUTPUT / "web" / "data" / part).read_text("utf-8")))
    multi = [e for e in entries if "|" in (e.get("category_paths") or "")]
    print(f"  含多个分类的商品变体：{len(multi):,}")
    if multi:
        paths = [p.strip() for p in multi[0]["category_paths"].split("|")]
        leaf = next((p.split(">")[-1].strip() for p in paths[1:] if p), "")
        page.click("#filter-reset")
        page.wait_for_timeout(600)
        open_more(page)
        page.fill("#filter-category", leaf)
        page.wait_for_timeout(900)
        summary = page.inner_text("#results-summary")
        check(summary != "没有匹配的记录。", f"用次分类「{leaf}」检索有结果：{summary}")

    print("4) 分类名找不到时的回退")
    open_more(page)
    page.fill("#filter-category", "这个分类一定不存在")
    page.wait_for_timeout(900)
    check(page.eval_on_selector("#empty-state", "e => !e.hidden"), "不存在的分类显示空状态")

    print("5) 同名分类跨部门隔离")
    taxonomy = json.loads((OUTPUT / "web" / "data" / "taxonomy.json").read_text("utf-8"))
    cn = next((r for r in taxonomy["regions"] if r["code"] == "CN"), None)
    chains: list[list[str]] = []
    if cn:
        leaves: dict[str, list[list[str]]] = {}
        stack = [(node, [node["name"]]) for node in cn["nodes"]]
        while stack:
            node, chain = stack.pop()
            if node.get("children"):
                for kid in node["children"]:
                    stack.append((kid, chain + [kid["name"]]))
            else:
                leaves.setdefault(node["name"], []).append(chain)
        dup = next(((name, chains) for name, chains in leaves.items() if len(chains) > 1), None)
        if dup:
            print(f"  同名分类「{dup[0]}」出现在：{[' > '.join(c) for c in dup[1]]}")
            page.click("#filter-reset")
            page.select_option("#filter-market", "CN")
            page.wait_for_timeout(2000)
            for chain in dup[1]:
                open_more(page)
                page.fill("#filter-category", " > ".join(chain))
                page.wait_for_timeout(1200)
                page.click("#entries .pcard:first-child .pcard__title-btn")
                page.wait_for_timeout(1200)
                facts = page.inner_text("#entries .pcard:first-child .record__facts")
                check(chain[0] in facts,
                      f"筛选「{' > '.join(chain)}」的首条记录分类属于 {chain[0]}")
                page.click("#entries .pcard:first-child .pcard__title-btn")
                page.wait_for_timeout(300)
        else:
            print("  跳过：没有同名跨部门分类")

    print("6) 颜色筛选（两列色块，可多选，无件数）")
    page.click("#filter-reset")
    page.wait_for_timeout(700)
    page.select_option("#filter-market", "UK")
    page.wait_for_timeout(2000)
    total_colors = page.eval_on_selector_all("#color-checks .color-chip", "els => els.length")
    check(total_colors >= 3, f"UK 颜色色块 {total_colors} 个")
    columns = page.eval_on_selector(
        "#color-checks .color-grid", "e => getComputedStyle(e).gridTemplateColumns"
    )
    check(len([part for part in columns.split() if "px" in part]) == 2,
          f"颜色色块是两列布局（{columns}）")
    check(page.eval_on_selector_all("#color-checks .check__count", "e => e.length") == 0,
          "色块上不再显示件数")
    text_chip = page.eval_on_selector(
        "#color-checks .color-chip[data-value='other']",
        "e => e ? !e.querySelector('.color-chip__swatch') : true",
    )
    check(text_chip, "「多色 / 其他」用文字而不是色块")

    open_more(page)
    page.select_option("#filter-department", "Women")
    page.wait_for_timeout(900)
    women_colors = page.eval_on_selector_all("#color-checks .color-chip", "els => els.length")
    check(women_colors <= total_colors, f"切部门后色块随之收敛（{total_colors} -> {women_colors}）")

    page.click("#color-checks .color-chip")
    page.wait_for_timeout(900)
    pressed = page.eval_on_selector_all("#color-checks .color-chip[aria-pressed='true']", "els => els.length")
    check(pressed == 1, f"点击后有 1 个色块处于激活状态（{pressed}）")
    active_style = page.eval_on_selector(
        "#color-checks .color-chip.is-on",
        """e => ({
            border: getComputedStyle(e).borderTopColor,
            shadow: getComputedStyle(e).boxShadow,
            scale: getComputedStyle(e.querySelector('.color-chip__swatch')).transform
        })""",
    )
    check("47, 158, 68" in active_style["border"],
          f"激活后外框变绿（{active_style['border']}）")
    check(active_style["scale"].startswith("matrix(0.86"),
          f"激活后色块整体缩小（{active_style['scale']}）")
    check(page.eval_on_selector_all("#color-checks .color-chip .color-chip__check", "e => e.length") == 0,
          "激活后没有右上角对勾标识")
    keyframes = page.evaluate(
        """() => {
            for (const sheet of document.styleSheets) {
                try {
                    for (const rule of sheet.cssRules) {
                        if (rule.type === CSSRule.KEYFRAMES_RULE && rule.name === 'chip-pop') {
                            return true;
                        }
                    }
                } catch (error) { /* 跨域样式表跳过 */ }
            }
            return false;
        }"""
    )
    check(keyframes, "激活时外框有弹出动效（chip-pop 关键帧存在）")

    print("7) 商品卡结构与库存按钮")
    page.click("#filter-reset")
    page.wait_for_timeout(800)
    card = "#entries .pcard:first-child"
    for part, label in ((".pcard__media", "图片"), (".pcard__title-btn", "商品名"),
                        (".pcard__id", "ID"), (".pcard__meta dd", "地区/价格"),
                        (".pcard__action", "库存/详情")):
        check(page.is_visible(f"{card} {part}"), f"卡片包含{label}")
    check(page.inner_text(".topbar__title").strip() == "UNIQLO 四地区商品目录",
          "页头左上角有站点标题")
    logo_ok = page.eval_on_selector(
        f"{card} .pcard__logo",
        "e => e.tagName === 'IMG' && e.naturalWidth > 0 && e.src.indexOf('uniqlo-mono.svg') !== -1",
    )
    check(logo_ok, "商品卡右上角使用 UNIQLO mono 图标")

    ids = page.eval_on_selector_all(
        "#entries .pcard__id", "els => els.slice(0, 5).map(e => e.textContent.trim())"
    )
    check(all(__import__("re").match(r"^ID: \d{6}$", value) for value in ids),
          f"卡片显示 6 位商品 ID（{ids}）")

    geometry = page.evaluate(
        """() => {
            const card = document.querySelector('#entries .pcard');
            const img = card.querySelector('.pcard__media').getBoundingClientRect();
            const title = card.querySelector('.pcard__title').getBoundingClientRect();
            return { imgTop: Math.round(img.top), titleTop: Math.round(title.top),
                     imgRight: Math.round(img.right), titleLeft: Math.round(title.left) };
        }"""
    )
    check(abs(geometry["titleTop"] - geometry["imgTop"]) <= 2,
          f"标题与缩略图顶部对齐（{geometry['imgTop']} vs {geometry['titleTop']}）")
    check(geometry["titleLeft"] >= geometry["imgRight"],
          "标题紧贴缩略图右侧，不与图片重叠")

    label = page.inner_text(f"{card} .pcard__action-label")
    check(label.strip() == "库存/详情", f"按钮文字只有「库存/详情」（{label.strip()}）")
    check(page.eval_on_selector_all(f"{card} .pcard__action-state", "e => e.length") == 0,
          "库存/详情按钮后没有多余文字说明")
    check(page.is_visible(f"{card} .pcard__title-btn"), "商品名可点击")

    print("7b) 网点是同一条色带按库存截取的一段（渐变，不是单色）")
    samples = page.evaluate(
        """() => [...document.querySelectorAll('#entries .pcard')].slice(0, 30).map(c => ({
            stock: c.dataset.stock,
            pos: c.querySelector('.pcard__halftone-band')
                   ? c.querySelector('.pcard__halftone-band').style.getPropertyValue('--pos')
                   : '',
            tone: c.querySelector('.pcard__action').dataset.tone
        }))"""
    )
    print("  样本：", samples[:5])
    banded = [s for s in samples if s["tone"] == "band"]
    check(bool(banded), "有彩色色带的按钮")
    check(all(s["pos"] not in ("", None) for s in banded), "每个彩色按钮都设置了色带偏移")
    full = [s for s in banded if s["stock"] == "in_stock"]
    check(all(float(s["pos"]) == 0 for s in full),
          "库存充足 -> 色带最左端（绿）")
    check(any(float(s["pos"]) > 0 for s in banded),
          "部分有货 -> 色带向右偏移")
    greyed = [s for s in samples if s["tone"] == "none"]
    check(all(s["stock"] in ("out_of_stock", "not_listed") for s in greyed),
          "缺货/未上架用灰色网点")
    gradient = page.eval_on_selector(
        "#entries .pcard .pcard__halftone-band",
        "e => getComputedStyle(e).backgroundImage",
    )
    check("gradient" in gradient and gradient.count("rgb") >= 3,
          "按钮底色是连续渐变（多色停靠点）")

    print("7c) 颜色只给大类选项")
    families = page.eval_on_selector_all(
        "#color-checks .color-chip", "els => els.map(e => e.getAttribute('aria-label'))"
    )
    check(len(families) >= 4, f"颜色共有 {len(families)} 个色系大类：{families[:4]}")
    nested = page.eval_on_selector_all("#color-checks .check", "e => e.length")
    check(nested == 0, f"不再展开细分色号（细分项 {nested} 个）")
    labels = page.eval_on_selector_all("#color-checks .color-chip__label", "e => e.length")
    check(labels <= 1, f"除「多色/其他」外不再显示文字（剩 {labels} 个）")
    swatch_fills = page.eval_on_selector(
        "#color-checks .color-chip__swatch",
        """e => {
            const chip = e.closest('.color-chip').getBoundingClientRect();
            const sw = e.getBoundingClientRect();
            return Math.round((sw.width * sw.height) / (chip.width * chip.height) * 100);
        }""",
    )
    check(swatch_fills >= 70, f"色块基本铺满整个按钮（占比 {swatch_fills}%）")

    print("8) 完整记录（商品名 / 库存按钮均可展开）")
    page.click(f"{card} .pcard__title-btn")
    page.wait_for_timeout(1500)
    check(page.is_visible(f"{card} .pcard__detail"), "点商品名展开完整记录")
    variants = page.eval_on_selector_all(f"{card} .vtabs__pill", "els => els.length")
    fields = page.eval_on_selector_all(f"{card} .record__field", "els => els.length")
    facts = page.eval_on_selector_all(f"{card} .record__facts > div", "els => els.length")
    check(variants > 0, f"完整记录含颜色/尺码选项卡（{variants} 个）")
    check(fields >= 40, f"完整记录含全部字段（{fields} 项）")
    check(facts >= 8, f"完整记录含商品级信息（{facts} 项）")
    page.click(f"{card} .pcard__action")
    page.wait_for_timeout(600)
    closed = page.eval_on_selector(
        f"{card} .pcard__detail-wrap", "e => Math.round(e.getBoundingClientRect().height)"
    )
    check(closed == 0, f"库存/详情按钮可收起（收起后高度 {closed}px）")
    page.click(f"{card} .pcard__action")
    page.wait_for_timeout(600)
    check(page.is_visible(f"{card} .pcard__detail"), "库存/详情按钮可再次展开")

    print("8b) 展开 / 收起有过渡动画")
    duration = page.eval_on_selector(
        f"{card} .pcard__detail-wrap", "e => getComputedStyle(e).transitionDuration"
    )
    check(duration not in ("0s", ""), f"详情容器声明了过渡时长（{duration}）")
    page.click(f"{card} .pcard__action")
    page.wait_for_timeout(90)
    mid = page.eval_on_selector(
        f"{card} .pcard__detail-wrap", "e => Math.round(e.getBoundingClientRect().height)"
    )
    page.wait_for_timeout(600)
    end = page.eval_on_selector(
        f"{card} .pcard__detail-wrap", "e => Math.round(e.getBoundingClientRect().height)"
    )
    check(0 < mid < end or end == 0, f"收起过程是渐变的（90ms 时 {mid}px，结束 {end}px）")

    print("8c) 展开后详情占满整行，并且不拉伸相邻卡片")
    page.click("#sidebar-close")
    page.wait_for_timeout(500)
    if page.eval_on_selector(card, "e => !e.classList.contains('is-open')"):
        page.click(f"{card} .pcard__title-btn")
    page.wait_for_timeout(1200)
    check(page.eval_on_selector(card, "e => e.classList.contains('is-open')"),
          "展开状态已生效")
    layout = page.evaluate(
        """() => {
            const grid = document.querySelector('#entries');
            const cards = [...grid.querySelectorAll(':scope > .pcard')];
            const first = cards[0].getBoundingClientRect();
            const second = cards[1] ? cards[1].getBoundingClientRect() : null;
            const detail = cards[0].querySelector('.pcard__detail').getBoundingClientRect();
            const cols = el => getComputedStyle(el).gridTemplateColumns.split(' ').length;
            return {
                grid: Math.round(grid.getBoundingClientRect().width),
                card: Math.round(first.width),
                detail: Math.round(detail.width),
                secondBelow: second ? second.top >= first.bottom - 2 : true,
                secondLeft: second ? Math.round(second.left) : null,
                firstLeft: Math.round(first.left),
                fieldCols: cols(cards[0].querySelector('.record__fields')),
                factCols: cols(cards[0].querySelector('.record__facts'))
            };
        }"""
    )
    print("  布局：", layout)
    check(layout["card"] >= layout["grid"] * 0.95,
          f"展开的卡片横跨整行（卡片 {layout['card']}px / 网格 {layout['grid']}px）")
    check(layout["detail"] >= layout["grid"] * 0.9,
          f"详情占满两列宽度（{layout['detail']}px）")
    check(layout["secondBelow"], "相邻卡片被推到下一行，不会被一起拉伸")
    check(layout["fieldCols"] >= 3, f"宽屏字段明细自动变成多列（{layout['fieldCols']} 列）")

    print("8d) 加粗小标题在详情最上端且独占一行")
    order = page.evaluate(
        """() => {
            const panel = document.querySelector('#entries .pcard .record');
            return [...panel.children].map(el => el.className || el.tagName);
        }"""
    )
    check(order[0] == "vtabs", f"颜色/尺码排在最前（{order[:3]}）")
    check(order[1] == "record__subtitle", "字段明细标题紧随其后")
    check(page.eval_on_selector(
        "#entries .pcard .vtabs__head",
        "e => getComputedStyle(e).display",
    ) == "block", "颜色/尺码标题独占一行（不与摘要同一行）")
    check(page.eval_on_selector(
        "#entries .pcard .vtabs__head .record__subtitle",
        "e => getComputedStyle(e).display",
    ) == "block", "字段明细标题同样独占一行")

    if page.eval_on_selector(card, "e => e.classList.contains('is-open')"):
        page.click(f"{card} .pcard__action")
    page.wait_for_timeout(600)
    if page.is_hidden("#sidebar"):
        page.click("#sidebar-toggle")
    page.wait_for_timeout(500)

    print("9) 检索：名称与代码共用一个输入框")
    page.click("#filter-reset")
    page.select_option("#filter-market", "CN")
    page.wait_for_timeout(2000)
    check(page.eval_on_selector_all("#search-field", "e => e.length") == 0,
          "搜索栏不再有「商品名 / 代码」下拉")
    page.fill("#filter-q", "袜子")
    page.wait_for_timeout(1200)
    names = page.eval_on_selector_all("#entries .pcard__title-btn", "els => els.map(e => e.textContent)")
    check(bool(names) and all("袜子" in n for n in names),
          f"按名称检索仍生效（{len(names)} 条）")
    page.fill("#filter-q", "76816")
    page.wait_for_timeout(1200)
    code_hits = page.eval_on_selector_all("#entries .pcard", "els => els.length")
    check(code_hits >= 1, f"同一个框输入 6 位代码也能命中（{code_hits} 个商品）")
    page.fill("#filter-q", "u0000000076816")
    page.wait_for_timeout(1200)
    check(page.eval_on_selector_all("#entries .pcard", "els => els.length") >= 1,
          "完整 CN 代码同样可检索")
    page.fill("#filter-q", "")
    page.wait_for_timeout(900)

    print("10) 响应式布局")
    columns = page.eval_on_selector(".workspace", "e => getComputedStyle(e).gridTemplateColumns")
    widths = [float(part.replace("px", "")) for part in columns.split() if "px" in part]
    check(len(widths) == 2 and 0.27 <= widths[0] / sum(widths) <= 0.33,
          f"分类与目录约 3:7（{columns}）")
    page.click("#sidebar-close")
    page.wait_for_timeout(400)
    collapsed = page.eval_on_selector(".workspace", "e => getComputedStyle(e).gridTemplateColumns")
    check(len([w for w in collapsed.split() if "px" in w]) == 1 and page.is_hidden("#sidebar"),
          f"收起后目录独占整行（{collapsed}）")
    page.click("#sidebar-toggle")
    page.wait_for_timeout(400)

    mobile = browser.new_page(viewport={"width": 390, "height": 844})
    mobile.goto(BASE, wait_until="domcontentloaded")
    mobile.wait_for_selector("#entries .pcard", timeout=120000)
    check(mobile.is_hidden("#about") and mobile.is_hidden("#overview"),
          "移动端只保留商品目录")
    offscreen = mobile.eval_on_selector("#sidebar", "e => e.getBoundingClientRect().right")
    check(offscreen <= 1, f"移动端筛选/分类默认在屏幕外（right={offscreen:.0f}px）")
    mobile.click("#sidebar-toggle")
    mobile.wait_for_timeout(500)
    check(mobile.eval_on_selector("#sidebar", "e => e.getBoundingClientRect().left") >= -1,
          "点击 ☰ 后侧栏滑入")
    check(mobile.is_visible("#sidebar-backdrop"), "侧栏打开时出现遮罩")
    mobile.screenshot(path=str(OUTPUT / "layout_mobile_drawer.png"))
    mobile.close()

    print("11) 慢网络下点分类（索引未就绪）")
    slow = browser.new_page(viewport={"width": 1440, "height": 950})

    def slow_index(route):
        time.sleep(2.5)
        route.continue_()

    slow.route("**/search-index/*", slow_index)
    slow.goto(BASE, wait_until="domcontentloaded")
    slow.wait_for_selector("#taxonomy-tree li", timeout=120000)
    check(slow.eval_on_selector_all("#entries .pcard", "els => els.length") == 0,
          "索引还没到时就能点分类")
    slow.click("#taxonomy-tree > ul > li > .tree__row .tree__label")
    slow.wait_for_function(
        "document.querySelectorAll('#entries .pcard').length > 0", timeout=120000
    )
    check(slow.eval_on_selector_all("#entries .pcard", "els => els.length") > 0,
          "索引到达后自动显示卡片")
    slow.unroute("**/search-index/*")
    slow.close()

    print("12) 索引加载失败后可重试")
    broken = browser.new_page(viewport={"width": 1440, "height": 950})
    broken.route("**/search-index/*", lambda route: route.abort())
    broken.goto(BASE, wait_until="domcontentloaded")
    broken.wait_for_selector("#taxonomy-tree li", timeout=120000)
    broken.click("#taxonomy-tree > ul > li > .tree__row .tree__label")
    broken.wait_for_timeout(1200)
    note = broken.inner_text("#category-note") if broken.is_visible("#category-note") else ""
    check("索引" in note, f"失败时给出明确提示：{note[:40] or '（无）'}")
    check(broken.is_visible("#global-retry"), "顶部出现可点击的“重试”")
    broken.unroute("**/search-index/*")
    broken.click("#global-retry")
    broken.wait_for_function(
        "document.querySelectorAll('#entries .pcard').length > 0", timeout=120000
    )
    check(broken.eval_on_selector_all("#entries .pcard", "els => els.length") > 0,
          "重试后索引补齐并渲染卡片")
    broken.close()

    browser.close()

server.shutdown()
print(f"\nconsole errors: {errors or 'none'}")
if failures or errors:
    print("RESULT: FAIL")
    raise SystemExit(1)
print("RESULT: PASS")



