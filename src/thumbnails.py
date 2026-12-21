"""Product thumbnails.

CN image URLs follow a diagonal pattern on the origin:

    https://www.uniqlo.cn/hmall/test/{code}/main/other{m}/1000/{n}.jpg

with ``n == m + 1``.  ``other1`` is the first gallery image (usually a model shot)
and the **highest** ``m`` is normally the plain garment photo, so that is what we
pick: max ``m``, and ``n`` at that ``m``.

Only images for **delisted** products are bundled with the site (they are the ones
that can disappear from the origin); everything else is referenced by URL and
loaded lazily by the browser.

Probing costs ``m_max + 1`` HEAD requests per CN product, so results are cached in
``cache/thumbnails.json`` and reused on later runs.
"""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterable, Mapping

import requests

from . import __version__  # noqa: F401  (kept for log parity)

CN_IMAGE_OTHER = "https://www.uniqlo.cn/hmall/test/{code}/main/other{m}/1000/{n}.jpg"
CN_IMAGE_FIRST = "https://www.uniqlo.cn/hmall/test/{code}/main/first/561/1.jpg"
CN_IMAGE_RE = re.compile(r"/main/other(\d+)/\d+/(\d+)\.jpg$")

MAX_OTHER_INDEX = 12
#: bundled thumbnails are only shown at 96px wide; 220px keeps them sharp on 2x
THUMB_MAX_WIDTH = 220
CACHE_FILE = "thumbnails.json"
REQUEST_TIMEOUT = 15
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


def parse_cn_image(url: str) -> tuple[int, int] | None:
    match = CN_IMAGE_RE.search(url or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def pick_cn_thumbnail(urls: Iterable[str]) -> str:
    """From a set of CN image URLs pick max ``m``, then max ``n`` at that ``m``."""
    best: tuple[int, int] | None = None
    best_url = ""
    for url in urls:
        parsed = parse_cn_image(url)
        if parsed is None:
            continue
        if best is None or parsed > best:
            best = parsed
            best_url = url
    return best_url


def _head_ok(session: requests.Session, url: str) -> bool:
    try:
        response = session.head(
            url, timeout=REQUEST_TIMEOUT, allow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Referer": "https://www.uniqlo.cn/"},
        )
    except requests.RequestException:
        return False
    return response.status_code == 200


def probe_cn_thumbnail(session: requests.Session, code: str, max_m: int = MAX_OTHER_INDEX) -> str:
    """Find the last gallery image ``other{m}/1000/{m+1}.jpg`` for a CN product."""
    best = ""
    for m in range(1, max_m + 1):
        url = CN_IMAGE_OTHER.format(code=code, m=m, n=m + 1)
        if not _head_ok(session, url):
            break
        best = url
    return best


def _load_cache(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _save_cache(path: Path, data: Mapping[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")


def product_key(region: str, record: Any) -> str:
    """Same key the web catalogue uses: ``region|product token``."""
    def field(name: str) -> str:
        try:
            return str(record[name] or "")
        except (KeyError, IndexError, TypeError):
            return str(getattr(record, name, "") or "")

    token = field("product_url_key") or field("cn_product_code")
    return f"{region}|{token}"


def resolve_thumbnails(
    store,
    cache_dir: Path,
    *,
    workers: int = 8,
    logger=None,
    limit: int | None = None,
) -> dict[str, dict[str, str]]:
    """Return ``{product key: {"url": remote}}`` for every product in the database."""
    cache_path = Path(cache_dir) / CACHE_FILE
    cache = _load_cache(cache_path)

    rows = list(
        store.conn.execute(
            "SELECT region_code, product_url_key, cn_product_code, main_image_url, "
            "listed_variant_count FROM products"
        )
    )
    if limit is not None:
        rows = rows[:limit]

    pending: list[tuple[str, str, str, str]] = []
    resolved: dict[str, dict[str, str]] = {}
    for row in rows:
        region = row["region_code"] or ""
        key = product_key(region, row)
        stored = (row["main_image_url"] or "").strip()
        if region == "CN" and row["cn_product_code"]:
            if key in cache:
                url = cache[key]
            else:
                pending.append((key, row["cn_product_code"], stored, key))
                continue
            resolved[key] = {"url": url}
            if stored and stored != url:
                # 官网图可能比缓存记录晚被删除，留一张 main/first 兜底
                resolved[key]["fallback"] = stored
        else:
            url = stored
            cache[key] = url
            resolved[key] = {"url": url}

    if pending:
        lock = threading.Lock()
        if logger:
            logger.info("probing thumbnails for %d CN products", len(pending))
        session = requests.Session()

        def work(item: tuple[str, str, str, str]) -> tuple[str, str, str]:
            key, code, fallback, _ = item
            url = probe_cn_thumbnail(session, code) or fallback
            with lock:
                cache[key] = url
            return key, url, fallback

        done = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for key, url, fallback in pool.map(work, pending):
                resolved[key] = {"url": url}
                if fallback and fallback != url:
                    resolved[key]["fallback"] = fallback
                done += 1
                if logger and done % 200 == 0:
                    logger.info("thumbnail probing: %d/%d", done, len(pending))
        _save_cache(cache_path, cache)
    else:
        _save_cache(cache_path, cache)

    return resolved


def _safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-") or "product"


def _shrink(path: Path, max_width: int = THUMB_MAX_WIDTH) -> None:
    """Downscale a bundled thumbnail so the published site stays small.

    The origin only serves the full-size 1000px asset, and a list thumbnail is
    rendered at 88px, so re-encoding to ~260px cuts the payload by ~95%.
    """
    try:
        from PIL import Image
    except ImportError:  # thumbnails stay at the original size without Pillow
        return
    try:
        with Image.open(path) as image:
            if image.width <= max_width:
                return
            ratio = max_width / float(image.width)
            resized = image.convert("RGB").resize(
                (max_width, max(1, int(image.height * ratio))), Image.LANCZOS
            )
            resized.save(path, "JPEG", quality=82, optimize=True)
    except Exception:  # noqa: BLE001 - a broken candidate must not fail the build
        return


def download_missing_thumbnails(
    store,
    thumbnails: Mapping[str, Mapping[str, str]],
    web_dir: Path,
    *,
    workers: int = 4,
    logger=None,
) -> dict[str, dict[str, str]]:
    """Download thumbnails into ``web/thumbs/`` for the products that need bundling.

    Bundled set:

    * every **delisted** product (its image can vanish from the origin at any time);
    * every **CN** product — ``www.uniqlo.cn`` serves images as
      ``application/octet-stream``, so a cross-origin ``<img>`` is rejected by
      Chrome's ORB (``net::ERR_BLOCKED_BY_ORB``) and hot-linking simply cannot work.

    Other markets keep only the remote URL: ``image.uniqlo.com`` returns a real
    image content type, so the browser loads those lazily.
    """
    delisted = {
        product_key(row["region_code"] or "", row)
        for row in store.conn.execute(
            "SELECT region_code, product_url_key, cn_product_code FROM products "
            "WHERE listed_variant_count = 0"
        )
    }
    must_bundle = delisted | {
        product_key(row["region_code"] or "", row)
        for row in store.conn.execute(
            "SELECT region_code, product_url_key, cn_product_code FROM products "
            "WHERE region_code = 'CN'"
        )
    }

    targets: list[tuple[str, str, Path]] = []
    out: dict[str, dict[str, str]] = {}
    for key, info in thumbnails.items():
        url = info.get("url") or ""
        record = dict(info)
        record["url"] = url
        if key in must_bundle and url:
            region, _, token = key.partition("|")
            relative = Path("thumbs") / region / f"{_safe_name(token)}.jpg"
            record["local"] = relative.as_posix()
            targets.append((key, url, web_dir / relative))
        out[key] = record

    if not targets:
        return out

    if logger:
        logger.info("downloading %d bundled thumbnails (delisted + CN)", len(targets))
    session = requests.Session()
    # 源站对高并发很敏感：连接被重置 / TLS 提前关闭都出现过，所以少量并发 + 退避重试
    adapter = requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=8, max_retries=0)
    session.mount("https://", adapter)
    blocked = threading.Event()
    blocked_count = {"n": 0}

    def fetch_once(url: str, path: Path) -> bool:
        try:
            # 必须带上浏览器式的请求头：只带默认 UA 的请求会被 CN 图片源判成爬虫返回 567
            referer = "https://www.uniqlo.cn/" if "uniqlo.cn" in url else "https://www.uniqlo.com/"
            headers = {
                "User-Agent": USER_AGENT,
                "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Referer": referer,
            }
            response = session.get(url, timeout=REQUEST_TIMEOUT, stream=True, headers=headers)
            if response.status_code != 200:
                # 567/429/403：源站限流，本轮直接放弃，避免几小时的无效等待
                if response.status_code in (403, 429, 567):
                    blocked_count["n"] += 1
                    if blocked_count["n"] >= 5:
                        blocked.set()
                response.close()
                return False
            blocked_count["n"] = 0
            tmp = path.with_suffix(".part")
            with tmp.open("wb") as handle:
                for chunk in response.iter_content(64 * 1024):
                    handle.write(chunk)
            response.close()
            if tmp.stat().st_size <= 0:
                tmp.unlink(missing_ok=True)
                return False
            tmp.replace(path)
            return True
        except (requests.RequestException, OSError):
            return False

    def work(item: tuple[str, str, Path]) -> tuple[str, bool]:
        key, url, path = item
        if path.exists() and path.stat().st_size > 0:
            _shrink(path)
            return key, True
        if blocked.is_set():
            return key, False
        path.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(4):
            if fetch_once(url, path):
                _shrink(path)
                return key, path.stat().st_size > 0
            if blocked.is_set():
                return key, False
            time.sleep(0.3 * (attempt + 1))
        return key, False

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(work, targets))
    if blocked.is_set() and logger:
        logger.warning(
            "图片源返回 567/429，已中止本轮下载（已完成的文件保留）。"
            "请求已带浏览器 Referer/User-Agent；仍被拦截通常是源站临时限流，"
            "稍后重跑即可补齐（也可换一个代理节点/出口 IP 再试）"
        )
    failed = [key for key, ok in results if not ok]
    for key in failed:
        out[key].pop("local", None)
    if logger and failed:
        logger.warning("thumbnail download failed for %d products", len(failed))
    return out

