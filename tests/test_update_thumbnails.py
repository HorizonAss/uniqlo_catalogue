"""Tests for tools/update_thumbnails helpers (no network, no real database)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.update_thumbnails import (  # noqa: E402
    bundled_keys,
    bundled_path,
    missing_bundled,
)


class FakeConn:
    def __init__(self, rows):
        self._rows = rows

    def execute(self, *_args, **_kwargs):
        return iter(self._rows)


class FakeStore:
    def __init__(self, rows):
        self.conn = FakeConn(rows)


ROWS = [
    {"region_code": "UK", "product_url_key": "E111111-000", "cn_product_code": "",
     "main_image_url": "https://img/1.jpg", "listed_variant_count": 3},
    {"region_code": "UK", "product_url_key": "E222222-000", "cn_product_code": "",
     "main_image_url": "https://img/2.jpg", "listed_variant_count": 0},
    {"region_code": "CN", "product_url_key": "", "cn_product_code": "u0000000012345",
     "main_image_url": "https://cn/1.jpg", "listed_variant_count": 5},
    {"region_code": "US", "product_url_key": "E333333-000", "cn_product_code": "",
     "main_image_url": "https://img/3.jpg", "listed_variant_count": 2},
]


def test_bundled_keys_include_cn_and_delisted_only():
    keys = bundled_keys(FakeStore(ROWS))
    assert keys == {"UK|E222222-000", "CN|u0000000012345"}


def test_bundled_path_shape():
    assert bundled_path(Path("web"), "UK|E222222-000") == Path("web/thumbs/UK/E222222-000.jpg")
    assert bundled_path(Path("web"), "CN|u0000000012345") == Path("web/thumbs/CN/u0000000012345.jpg")


def test_missing_bundled_counts_missing_or_empty_files(tmp_path):
    store = FakeStore(ROWS)
    (tmp_path / "thumbs" / "UK").mkdir(parents=True)
    (tmp_path / "thumbs" / "UK" / "E222222-000.jpg").write_bytes(b"x")
    (tmp_path / "thumbs" / "CN").mkdir(parents=True)
    (tmp_path / "thumbs" / "CN" / "u0000000012345.jpg").write_bytes(b"")
    missing = missing_bundled(store, tmp_path)
    assert missing == ["CN|u0000000012345"]
