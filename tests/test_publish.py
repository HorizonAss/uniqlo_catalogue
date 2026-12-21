"""Tests for the two-branch publish helper (no network needed)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.publish import (  # noqa: E402
    _should_skip,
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
