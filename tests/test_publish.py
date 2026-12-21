"""Tests for the two-branch publish helper (no network needed)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.publish import (  # noqa: E402
    _should_skip,
    build_commit_message,
    classify_changes,
    collect_release,
    find_secrets,
    release_stamp,
    render_release_md,
    render_version_log,
)


def make_web(tmp_path: Path) -> Path:
    web = tmp_path / "web"
    (web / "data").mkdir(parents=True)
    (web / "data" / "manifest.json").write_text(
        json.dumps(
            {
                "generated_at": "2026-12-13T09:09:45Z",
                "run_id": "20261213T090614Z-1.0.0",
                "program_version": "1.0.0",
                "config_version": "2026.05.19-1",
                "total_records": 138204,
                "markets": [
                    {"code": "UK", "name": "United Kingdom", "currency_code": "GBP", "variant_count": 32423}
                ],
                "downloads": {"workbook": "downloads/x.xlsx", "bytes": 1000, "sha256": "abc"},
                "search_index": [
                    {"region_code": "UK", "record_count": 32423, "bytes": 100, "sha256": "def"}
                ],
            }
        ),
        encoding="utf-8",
    )
    (web / "data" / "summary.json").write_text(
        json.dumps(
            {
                "generated_at": "2026-12-13T09:09:45Z",
                "totals": {"variants": 138204, "products": 7381, "price_coverage": 0.99},
                "by_region": {"UK": 32423},
                "by_stock_status": {"in_stock": 100000},
            }
        ),
        encoding="utf-8",
    )
    (web / "index.html").write_text("<html></html>", encoding="utf-8")
    return web


def test_release_stamp():
    assert release_stamp("2026-12-13T09:09:45Z") == "20261213-090945"
    assert release_stamp("") != ""


def test_secret_files_are_skipped():
    assert _should_skip("manually update.txt")
    assert _should_skip("etc/aau_token")
    assert _should_skip("config/github_token.txt")
    assert not _should_skip("src/main.py")
    assert not _should_skip("README.md")


def test_find_secrets_detects_token(tmp_path):
    (tmp_path / "ok.txt").write_text("nothing here", encoding="utf-8")
    (tmp_path / "bad.txt").write_text("token=ghp_" + "A" * 30, encoding="utf-8")
    hits = find_secrets(tmp_path)
    assert hits == ["bad.txt"]


def test_collect_release_and_render(tmp_path):
    web = make_web(tmp_path)
    record = collect_release(web, "notes here")
    assert record["run_id"] == "20261213T090614Z-1.0.0"
    assert record["total_records"] == 138204
    assert record["totals"]["products"] == 7381
    assert record["web"]["file_count"] == 3
    assert record["manifest_sha256"] != ""
    assert record["pages"]["branch"] == "gh-pages"

    md = render_release_md(record)
    assert "20261213T090614Z-1.0.0" in md
    assert "7,381" in md

    releases = tmp_path / "releases" / record["run_id"]
    releases.mkdir(parents=True)
    (releases / "release.json").write_text(json.dumps(record), encoding="utf-8")
    log = render_version_log(tmp_path / "releases")
    assert "| 发布 (UTC) |" in log
    assert record["run_id"] in log
    assert "releases/20261213T090614Z-1.0.0/release.md" in log


def test_classify_changes_groups():
    groups = classify_changes([
        "src/web_assets/app.js",
        "src/web_assets/styles.css",
        "src/web_catalog.py",
        "tools/publish.py",
        "tests/test_publish.py",
        "README.md",
        "releases/20261213T090614Z-1.0.0/release.json",
        "src/main.py",
    ])
    assert groups["page"] == [
        "src/web_assets/app.js", "src/web_assets/styles.css", "src/web_catalog.py"
    ]
    assert groups["tools"] == ["tools/publish.py"]
    assert groups["tests"] == ["tests/test_publish.py"]
    assert groups["docs"] == ["README.md"]
    assert groups["record"] == ["releases/20261213T090614Z-1.0.0/release.json"]
    assert groups["other"] == ["src/main.py"]


def test_commit_message_lists_page_changes(tmp_path):
    web = make_web(tmp_path)
    record = collect_release(web, "")
    changes = classify_changes(["src/web_assets/app.js", "tools/publish.py"])
    message = build_commit_message(record, changes)
    subject = message.splitlines()[0]
    assert subject == "release: 20261213T090614Z-1.0.0 (2026-12-13T09:09:45Z) · 页面改动 1 项"
    assert "页面改动 (1):" in message
    assert "  - src/web_assets/app.js" in message
    assert "工具改动 (1):" in message
    # 无页面改动时保持原来的标题
    plain = build_commit_message(record, {})
    assert plain.splitlines()[0] == "release: 20261213T090614Z-1.0.0 (2026-12-13T09:09:45Z)"


def test_commit_message_honours_override(tmp_path):
    web = make_web(tmp_path)
    record = collect_release(web, "note")
    message = build_commit_message(record, classify_changes(["src/web_assets/app.js"]), override="feat(web): 新版卡片")
    assert message.splitlines()[0] == "feat(web): 新版卡片"
    assert "src/web_assets/app.js" in message

def test_detect_proxy_modes():
    from tools.deploy_web import detect_proxy
    assert detect_proxy("none") == ("", "disabled")
    assert detect_proxy("off")[0] == ""
    assert detect_proxy("127.0.0.1:7897")[0] == "http://127.0.0.1:7897"
    assert detect_proxy("http://127.0.0.1:7890")[0] == "http://127.0.0.1:7890"
