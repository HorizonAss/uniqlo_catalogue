"""Static check: every DOM id/class used by app.js must exist in index.html."""
import re
from pathlib import Path

root = Path(__file__).resolve().parent.parent
html = (root / "src/web_assets/index.html").read_text(encoding="utf-8")
js = (root / "src/web_assets/app.js").read_text(encoding="utf-8")

html_ids = set(re.findall(r'id="([^"]+)"', html))
js_ids = set(re.findall(r"\$\('([^']+)'\)", js))
missing = sorted(js_ids - html_ids)
print("ids in html:", len(html_ids), "ids used by js:", len(js_ids))
print("missing ids:", missing or "none")

# querySelector targets used by app.js
selectors = set(re.findall(r"querySelector[All]*\('([^']+)'\)", js))
class_targets = sorted({s.split()[0] for s in selectors if s.startswith(".")})
# built dynamically by app.js (cards and the record panel have no static markup)
DYNAMIC = {
    ".pcard", ".pcard__rail", ".pcard__media", ".pcard__img", ".pcard__body",
    ".pcard__logo", ".pcard__title", ".pcard__title-btn", ".pcard__id",
    ".pcard__meta", ".pcard__action", ".pcard__action-state", ".pcard__detail",
    ".record", ".record__facts",
    ".record__variant", ".record__fields", ".vtabs__pill", ".vtabs__dot",
}
missing_classes = [
    c for c in class_targets
    if c not in DYNAMIC and c[1:] not in html
]
print("class targets:", class_targets)
print("missing classes:", missing_classes or "none")

required = [
    "download-workbook", "global-status", "completeness", "overview-cards",
    "market-table-body", "stock-distribution", "department-distribution",
    "taxonomy-region", "taxonomy-tree", "filter-market", "filter-department",
    "filter-stock", "filter-category", "filter-price-min", "filter-price-max",
    "filter-sort", "filter-reset", "results-summary", "entries",
    "page-size", "page-first", "page-prev", "page-next", "page-last",
    "page-indicator", "page-jump", "category-note",
    "empty-state", "footer-generated", "global-retry",
    "sidebar", "sidebar-toggle", "sidebar-close", "sidebar-backdrop", "portable-note",
    "search-form", "search-go", "filter-q", "sidebar-toggle",
    "market-radios", "color-checks", "filter-apply",
]
print("required ids missing:", [r for r in required if r not in html_ids] or "none")

# 卡片由 app.js 动态生成，这里只确认关键结构类名仍存在
for cls in ("pcard", "pcard__rail", "pcard__media", "pcard__title-btn",
            "pcard__action", "pcard__detail", "vtabs__pill", "record__field"):
    if cls not in js:
        print("MISSING card class in app.js:", cls)
print("card classes ok")
