"""The bundled-thumbnail downloader must send browser-like headers.

Without them the CN image host answers 567 for every GET (seen 2026-12-21).
"""

from __future__ import annotations

from pathlib import Path

import src.thumbnails as thumbs


class FakeResponse:
    status_code = 200

    def iter_content(self, size):
        yield b"\xff\xd8\xff\xe0fake-jpeg"

    def close(self):
        pass


class FakeSession:
    calls: list[tuple[str, dict]] = []

    def get(self, url, **kwargs):
        FakeSession.calls.append((url, kwargs.get("headers") or {}))
        return FakeResponse()

    def mount(self, *_args, **_kwargs):
        pass


class FakeConn:
    def execute(self, sql):
        if "region_code = 'CN'" in sql:
            return iter([{"region_code": "CN", "product_url_key": "", "cn_product_code": "u0000000012345"}])
        return iter([])


class FakeStore:
    conn = FakeConn()


def test_download_sends_browser_headers(monkeypatch, tmp_path: Path):
    FakeSession.calls = []
    monkeypatch.setattr(thumbs.requests, "Session", FakeSession)
    mapping = {"CN|u0000000012345": {"url": "https://www.uniqlo.cn/hmall/test/u0000000012345/main/other4/1000/5.jpg"}}
    out = thumbs.download_missing_thumbnails(FakeStore(), mapping, tmp_path, workers=1)
    assert FakeSession.calls, "no request was made"
    url, headers = FakeSession.calls[0]
    assert headers.get("Referer") == "https://www.uniqlo.cn/"
    assert "Mozilla" in headers.get("User-Agent", "")
    assert "image/" in headers.get("Accept", "")
    assert out["CN|u0000000012345"].get("local") == "thumbs/CN/u0000000012345.jpg"
    assert (tmp_path / "thumbs/CN/u0000000012345.jpg").exists()
