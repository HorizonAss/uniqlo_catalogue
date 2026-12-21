"""Publish ``output/web`` to ``gh-pages`` and keep version records on ``main``.

    # 最常用：先推 gh-pages（最新站点），再把版本记录 + 源码快照提交到 main
    $env:GITHUB_TOKEN = 'ghp_xxx'          # 仅当前终端有效
    python tools/publish.py --remote https://github.com/<you>/<repo>.git

    # 只写版本记录（不重新推站点）
    python tools/publish.py --remote ... --skip-pages

    # 只推站点（不写版本记录）
    python tools/publish.py --remote ... --skip-main

    # 演练：只生成记录文件，不 clone、不 commit、不 push
    python tools/publish.py --remote ... --dry-run

两个分支的职责
--------------
* ``gh-pages``：只有最新一次发布的静态站点（孤立提交、force push），仓库体积不随
  更新历史膨胀；
* ``main``：项目源码 + ``releases/<run_id>/``（release.json / manifest.json /
  summary.json / release.md）+ ``VERSION_LOG.md``，每次发布追加一个提交和一个
  ``release-<时间>`` 标签 —— 版本记录就是 main 的 git 历史。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import deploy_web as dw  # noqa: E402

# 源码快照要带上的东西（不含 output/cache/data 以及带凭据的本地笔记）
SOURCE_FILES = (
    ".gitignore",
    "README.md",
    "UNIQLO_Crawler_README_v2_Web_Excel.md",
    "requirements.txt",
    "requirements-dev.txt",
    "pytest.ini",
)
SOURCE_DIRS = ("src", "tools", "tests", "scripts", "config", "docs", "etc", "audit")
COPY_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", "*.log")
# 绝不能进公开仓库的文件名（凭据 / 本地发布笔记）
SECRET_NAME_RE = re.compile(
    r"(token|secret|credential|passwd|password|\.env$|\.pem$|\.key$|id_rsa|id_ed25519)", re.I
)
SECRET_CONTENT_RE = re.compile(
    rb"(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|gho_[A-Za-z0-9]{20,})"
)


def _should_skip(relative: str) -> bool:
    name = Path(relative).name
    if name in ("manually update.txt", "VERSION_LOG.md"):
        return True
    return bool(SECRET_NAME_RE.search(name))


def find_secrets(work: Path) -> list[str]:
    """Return files that still look like they contain a credential."""
    hits: list[str] = []
    for path in work.rglob("*"):
        if not path.is_file() or ".git" in path.parts:
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if SECRET_CONTENT_RE.search(data):
            hits.append(str(path.relative_to(work)))
    return hits


# --------------------------------------------------------------------- helpers
def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def release_stamp(iso: str) -> str:
    """2026-12-13T09:09:45Z -> 20261213-090945"""
    digits = re.sub(r"[^0-9]", "", iso or "")
    if len(digits) >= 14:
        return f"{digits[:8]}-{digits[8:14]}"
    return digits or datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def collect_release(web: Path, notes: str) -> dict:
    manifest_path = web / "data" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    summary_path = web / "data" / "summary.json"
    summary = {}
    if summary_path.exists():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))

    files = [path for path in web.rglob("*") if path.is_file()]
    total_bytes = sum(path.stat().st_size for path in files)
    index_html = web / "index.html"
    run_id = str(manifest.get("run_id") or "") or release_stamp(manifest.get("generated_at", ""))
    return {
        "schema_version": 1,
        "run_id": run_id,
        "generated_at": manifest.get("generated_at"),
        "published_at": utc_now(),
        "program_version": manifest.get("program_version"),
        "config_version": manifest.get("config_version"),
        "total_records": manifest.get("total_records"),
        "markets": [
            {
                "code": item.get("code"),
                "name": item.get("name"),
                "currency_code": item.get("currency_code"),
                "variant_count": item.get("variant_count"),
            }
            for item in manifest.get("markets", [])
        ],
        "totals": summary.get("totals", {}),
        "by_region": summary.get("by_region", {}),
        "by_stock_status": summary.get("by_stock_status", {}),
        "web": {
            "file_count": len(files),
            "bytes": total_bytes,
            "index_html_sha256": sha256_file(index_html) if index_html.exists() else "",
        },
        "manifest_sha256": sha256_file(manifest_path),
        "workbook": manifest.get("downloads", {}),
        "search_index": [
            {
                "region_code": item.get("region_code"),
                "record_count": item.get("record_count"),
                "bytes": item.get("bytes"),
                "sha256": item.get("sha256"),
            }
            for item in manifest.get("search_index", [])
        ],
        "pages": {"branch": "gh-pages", "commit": ""},
        "notes": notes,
        "record_sources": ["data/manifest.json", "data/summary.json"],
    }


def render_release_md(record: dict) -> str:
    totals = record.get("totals") or {}
    web = record.get("web") or {}
    pages = record.get("pages") or {}
    lines = [
        f"# UNIQLO 四地区商品目录 · 版本 {record.get('run_id')}",
        "",
        f"- 采集时间（数据版本）：`{record.get('generated_at')}`",
        f"- 发布时间：`{record.get('published_at')}`",
        f"- 程序 / 配置版本：`{record.get('program_version')}` / `{record.get('config_version')}`",
        f"- 商品数：{totals.get('products', '—'):,}" if isinstance(totals.get("products"), int) else "- 商品数：—",
        f"- 变体数：{totals.get('variants', '—'):,}" if isinstance(totals.get("variants"), int) else "- 变体数：—",
        f"- 网页文件数 / 体积：{web.get('file_count', '—')} 个 / {web.get('bytes', 0) / 1048576:.1f} MB",
        f"- 官网商品页 / gh-pages 提交：`{pages.get('branch')}` @ `{pages.get('commit') or '—'}`",
        "",
        "## 各市场",
        "",
        "| 市场 | 名称 | 变体数 |",
        "|---|---|---|",
    ]
    for market in record.get("markets") or []:
        lines.append(f"| {market.get('code')} | {market.get('name')} | {market.get('variant_count'):,} |"
                     if isinstance(market.get("variant_count"), int)
                     else f"| {market.get('code')} | {market.get('name')} | — |")
    lines += [
        "",
        "## 校验",
        "",
        f"- `data/manifest.json` SHA256：`{record.get('manifest_sha256')}`",
        f"- `index.html` SHA256：`{web.get('index_html_sha256')}`",
    ]
    workbook = record.get("workbook") or {}
    if workbook:
        lines.append(
            f"- Excel：`{workbook.get('workbook')}` / {workbook.get('bytes', 0) / 1048576:.1f} MB / "
            f"SHA256 `{workbook.get('sha256')}`"
        )
    changes = record.get("changes") or {}
    page_changes = changes.get("page") or []
    if page_changes:
        lines += ["", "## 页面改动", ""]
        lines += [f"- `{item}`" for item in page_changes]
    others = [
        item
        for key in ("tools", "tests", "docs", "other")
        for item in (changes.get(key) or [])
    ]
    if others:
        lines += ["", "## 其它源码改动", ""]
        lines += [f"- `{item}`" for item in others]
    notes = (record.get("notes") or "").strip()
    if notes:
        lines += ["", "## 备注", "", notes]
    lines += [
        "",
        "> 静态站点只保留最新一次（`gh-pages` 分支，孤立提交）；",
        "> 每次发布的记录与当时的 manifest / summary 快照保存在本目录，历史保存在 `main`。",
        "",
    ]
    return "\n".join(lines)


def render_version_log(releases_dir: Path) -> str:
    records = []
    if releases_dir.is_dir():
        for path in sorted(releases_dir.glob("*/release.json")):
            try:
                records.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                continue
    records.sort(key=lambda item: item.get("published_at") or item.get("generated_at") or "", reverse=True)
    lines = [
        "# 版本记录",
        "",
        "> 每次发布（`python tools/publish.py`）都会在这里追加一条，并在 `main` 上留下一个提交和标签；",
        "> 站点本身的最新内容在 `gh-pages` 分支（只保留最新一次）。",
        "",
        "| 发布 (UTC) | 数据版本 (UTC) | run_id | 商品 | 变体 | 网页 | gh-pages 提交 | 记录 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for record in records:
        totals = record.get("totals") or {}
        web = record.get("web") or {}
        pages = record.get("pages") or {}
        products = totals.get("products")
        variants = totals.get("variants")
        size = f"{web.get('bytes', 0) / 1048576:.0f} MB" if web.get("bytes") else "—"
        rel = f"releases/{record.get('run_id', '')}/release.md"
        lines.append(
            "| {pub} | {gen} | {run} | {products} | {variants} | {size} | {commit} | [{run}]({rel}) |".format(
                pub=record.get("published_at") or "—",
                gen=record.get("generated_at") or "—",
                run=record.get("run_id") or "—",
                products=f"{products:,}" if isinstance(products, int) else "—",
                variants=f"{variants:,}" if isinstance(variants, int) else "—",
                size=size,
                commit=(pages.get("commit") or "—")[:7],
                rel=rel,
            )
        )
    lines.append("")
    return "\n".join(lines)


# 页面相关文件：改动这些就等于“页面发生了变化”
PAGE_PREFIXES = (
    "src/web_assets/",
    "src/web_catalog.py",
    "src/thumbnails.py",
)


def classify_changes(paths: list[str]) -> dict[str, list[str]]:
    """Split changed paths into page / tooling / tests / docs / release-record."""
    groups = {"page": [], "tools": [], "tests": [], "docs": [], "record": [], "other": []}
    for path in sorted(paths):
        if path.startswith("releases/") or path == "VERSION_LOG.md":
            groups["record"].append(path)
        elif path.startswith(PAGE_PREFIXES):
            groups["page"].append(path)
        elif path.startswith("tools/"):
            groups["tools"].append(path)
        elif path.startswith("tests/"):
            groups["tests"].append(path)
        elif path.startswith(("docs/", "README", "UNIQLO_Crawler")):
            groups["docs"].append(path)
        else:
            groups["other"].append(path)
    return groups


def build_commit_message(record: dict, changes: dict[str, list[str]], override: str = "") -> str:
    """Commit subject reflects data release + which page files changed."""
    run_id = record.get("run_id") or ""
    generated = record.get("generated_at") or ""
    subject = override.strip() or f"release: {run_id} ({generated})"
    if not override.strip() and changes.get("page"):
        subject += f" · 页面改动 {len(changes['page'])} 项"

    totals = record.get("totals") or {}
    lines = [
        subject,
        "",
        f"数据版本: {generated}",
        f"商品: {totals.get('products', '—')}  变体: {record.get('total_records', '—')}",
    ]
    labels = [
        ("page", "页面改动"),
        ("tools", "工具改动"),
        ("tests", "测试改动"),
        ("docs", "文档改动"),
        ("other", "其它改动"),
    ]
    for key, label in labels:
        items = changes.get(key) or []
        if not items:
            continue
        lines.append("")
        lines.append(f"{label} ({len(items)}):")
        lines.extend(f"  - {item}" for item in items[:40])
        if len(items) > 40:
            lines.append(f"  - … 还有 {len(items) - 40} 个文件")
    notes = (record.get("notes") or "").strip()
    if notes:
        lines += ["", "备注:", f"  {notes}"]
    return "\n".join(lines)


def changed_paths(git: str, work: Path, env: dict[str, str]) -> list[str]:
    """Files staged/changed compared with the previous main commit."""
    completed = subprocess.run(
        [git, "diff", "--cached", "--name-only"],
        cwd=str(work), env=env, capture_output=True, text=True,
    )
    if completed.returncode != 0:
        return []
    return [line.strip() for line in completed.stdout.splitlines() if line.strip()]


# ------------------------------------------------------------------------ git
def git_available() -> str:
    git = dw.resolve_tool("git")
    if not git:
        raise SystemExit(
            "找不到 git。请安装 Git for Windows 并让 git 在 PATH 中，"
            "或设置环境变量 GIT_EXE 指向 git.exe。"
        )
    return git


def git_env(token: str) -> dict[str, str]:
    env = dict(os.environ)
    if token:
        env["UQ_GIT_TOKEN"] = token
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_ASKPASS"] = str(dw.write_askpass(Path(tempfile.gettempdir())))
    return env


def run_git(git: str, args: list[str], cwd: Path | None, env: dict[str, str]) -> int:
    print(f"  $ git {' '.join(args)}")
    completed = subprocess.run([git] + args, cwd=str(cwd) if cwd else None, env=env)
    return completed.returncode


def sync_source(work: Path) -> int:
    copied = 0
    for name in SOURCE_FILES:
        source = ROOT / name
        if not source.exists() or _should_skip(name):
            continue
        shutil.copy2(source, work / name)
        copied += 1
    for name in SOURCE_DIRS:
        source = ROOT / name
        if not source.exists():
            continue
        target = work / name
        if target.exists():
            shutil.rmtree(target)

        def ignore(directory: str, names: list[str]) -> set[str]:
            skipped = set(COPY_IGNORE(directory, names))
            for item in names:
                if _should_skip(str(Path(directory, item).relative_to(ROOT))):
                    skipped.add(item)
            return skipped

        shutil.copytree(source, target, ignore=ignore)
        copied += 1
    return copied


def write_release_files(work: Path, record: dict, web: Path) -> None:
    release_id = record["run_id"]
    rel_dir = work / "releases" / release_id
    rel_dir.mkdir(parents=True, exist_ok=True)
    (rel_dir / "release.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (rel_dir / "release.md").write_text(render_release_md(record), encoding="utf-8")
    for name in ("manifest.json", "summary.json"):
        source = web / "data" / name
        if source.exists():
            shutil.copy2(source, rel_dir / name)
    (work / "VERSION_LOG.md").write_text(
        render_version_log(work / "releases"), encoding="utf-8"
    )


def deploy_main(
    git: str,
    remote: str,
    push_remote: str,
    env: dict[str, str],
    record: dict,
    args: argparse.Namespace,
    dry_run: bool,
) -> int:
    branch = args.main_branch
    with tempfile.TemporaryDirectory(prefix="uniqlo-main-") as tmp:
        work = Path(tmp) / "main"
        remote_main = dw.remote_branch_sha(git, push_remote, branch, env=env) if not dry_run else ""
        if dry_run:
            print("\n== 演练：只生成 main 分支里的记录文件（不 clone / 不 commit / 不 push）==")
            work.mkdir(parents=True)
        elif remote_main:
            print(f"\n== 拉取 {branch} 分支（当前 {remote_main[:7]}）==")
            if run_git(git, ["clone", "-q", "--branch", branch, "--single-branch",
                             push_remote, str(work)], None, env) != 0:
                print("  拉取 main 失败；确认 token 有 repo 写权限。")
                return 1
        else:
            print(f"\n== 远程还没有 {branch}：新建 {branch} 分支 ==")
            work.mkdir(parents=True)
            if run_git(git, ["init", "-q"], work, env) != 0 \
                    or run_git(git, ["checkout", "-q", "-b", branch], work, env) != 0:
                return 1

        copied = sync_source(work)
        print(f"  同步源码：{copied} 项")
        secrets = find_secrets(work)
        if secrets:
            print("  ✗ 发现疑似凭据，已停止（不会提交到公开仓库）：")
            for item in secrets:
                print(f"      {item}")
            return 1
        initial = not remote_main
        changes: dict[str, list[str]] = {}
        if not dry_run:
            # 先暂存源码，看看相对上一次发布改了哪些文件（用于 commit 信息/版本记录）
            if run_git(git, ["add", "-A"], work, env) != 0:
                return 1
            if not initial:
                changes = classify_changes(changed_paths(git, work, env))
        record["changes"] = changes

        write_release_files(work, record, args.output_dir / "web")
        print(f"  写入版本记录：releases/{record['run_id']}/ 与 VERSION_LOG.md")

        if dry_run:
            print(f"  记录：{record['run_id']}  {record.get('generated_at')}  "
                  f"商品 {record.get('totals', {}).get('products')}  变体 {record.get('total_records')}")
            return 0

        commit_message = build_commit_message(record, changes, args.message)
        if changes.get("page"):
            print("  页面改动：" + ", ".join(changes["page"][:6]) +
                  (f" 等 {len(changes['page'])} 个文件" if len(changes["page"]) > 6 else ""))
        identity = ["-c", "user.name=uniqlo-crawler", "-c", "user.email=crawler@localhost"]
        if run_git(git, ["add", "-A"], work, env) != 0:
            return 1
        if run_git(git, identity + ["commit", "-q", "-m", commit_message], work, env) != 0:
            print("  没有改动可提交（或提交失败），检查上面的输出。")
            return 1

        tag = f"release-{release_stamp(record.get('generated_at') or '')}"
        existing = subprocess.run(
            [git, "tag", "-l", tag], cwd=str(work), env=env, capture_output=True, text=True
        ).stdout.strip()
        push_refs = [f"HEAD:refs/heads/{branch}"]
        tag_pushed = False
        if not existing:
            if run_git(git, identity + ["tag", "-a", tag, "-m", commit_message], work, env) == 0:
                push_refs.append(f"refs/tags/{tag}")
                tag_pushed = True
        push_args = ["-c", "http.postBuffer=524288000", "-c", "http.version=HTTP/1.1",
                     "push", push_remote] + push_refs
        if run_git(git, push_args, work, env) != 0:
            dw.explain_push_failure("")
            return 1

        local_sha = subprocess.run(
            [git, "rev-parse", "HEAD"], cwd=str(work), env=env, capture_output=True, text=True
        ).stdout.strip()
        server_sha = dw.remote_branch_sha(git, push_remote, branch, env=env)
        if not server_sha or server_sha != local_sha:
            print(f"  ✗ 服务端 {branch} = {server_sha[:7] or '缺失'}，本地 = {local_sha[:7]}")
            return 1
        print(f"  ✓ 服务端 {branch} = {server_sha[:7]}（{tag}{'，标签已推' if tag_pushed else ''}）")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="发布站点到 gh-pages，并把版本记录提交到 main")
    parser.add_argument("--remote", required=True, help="GitHub 仓库地址")
    parser.add_argument("--output-dir", default="output", help="包含 web/ 的输出目录")
    parser.add_argument("--main-branch", default="main")
    parser.add_argument("--pages-branch", default="gh-pages")
    parser.add_argument("--message", default="", help="main 上的提交信息")
    parser.add_argument("--notes", default="", help="写进版本记录的备注")
    parser.add_argument("--skip-pages", action="store_true", help="不重新推 gh-pages，只写 main 记录")
    parser.add_argument("--skip-main", action="store_true", help="只推 gh-pages，不写 main 记录")
    parser.add_argument("--skip-remote-check", action="store_true")
    parser.add_argument("--token-env", default="", help="从哪个环境变量读 token（默认 GITHUB_TOKEN / GH_TOKEN）")
    parser.add_argument("--proxy", default="auto",
                        help="git/上传使用的代理：auto（默认：环境变量→系统代理→常见本地端口），"
                             "也可以填 http://127.0.0.1:7897 或 none 直连")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv[1:])

    output_dir = (ROOT / args.output_dir).resolve()
    web = output_dir / "web"
    if not (web / "index.html").exists():
        print(f"找不到 {web / 'index.html'}，先跑一次采集（--build-web）")
        return 2
    args.output_dir = output_dir

    if dw.USERINFO_RE.search(args.remote):
        print("remote 地址里带了凭据，请改用 --remote https://github.com/<user>/<repo>.git 并通过 GITHUB_TOKEN 认证。")
        return 2

    git = git_available()
    token, token_name = dw.token_from_env(args.token_env)
    proxy_url, proxy_source = dw.detect_proxy(args.proxy)
    if proxy_url:
        # 让 git（clone / push / ls-remote）都走代理
        dw.apply_proxy(os.environ, proxy_url)
        print(f"\n== 使用代理 {proxy_url}（来源：{proxy_source}）==")
    elif (args.proxy or "").strip().lower() in ("none", "off", "direct", "no", "false", "0"):
        dw.clear_proxy(os.environ)
        print("\n== 已关闭代理（直连）==")
    env = git_env(token)
    if proxy_url:
        dw.apply_proxy(env, proxy_url)
    push_remote = dw.with_token_user(args.remote) if token else args.remote
    if token:
        print(f"\n== 使用环境变量 {token_name} 里的 token 认证（不会出现在命令行/日志）==")

    record = collect_release(web, args.notes)

    pages_code = 0
    if not args.skip_pages:
        pages_code = dw.deploy_github(
            web, args.remote, args.pages_branch, args.message, args.dry_run,
            check_only_remote=not args.skip_remote_check, token_env=args.token_env,
            proxy=proxy_url if proxy_url else "none",
        )
        if pages_code != 0:
            print("\ngh-pages 推送失败，未写 main 记录（避免记录指向未发布的版本）。")
            return pages_code
        if not args.dry_run:
            pages_sha = dw.remote_branch_sha(git, push_remote, args.pages_branch, env=env)
            record["pages"]["commit"] = pages_sha
            print(f"\ngh-pages 提交：{pages_sha[:7]}")
        else:
            record["pages"]["commit"] = "(dry-run)"
    else:
        print("\n跳过 gh-pages 推送（--skip-pages）：记录的 pages.commit 留空。")

    if args.skip_main:
        print("\n跳过 main 记录（--skip-main）。")
        return 0

    code = deploy_main(git, args.remote, push_remote, env, record, args, args.dry_run)
    if code != 0:
        return code
    if args.dry_run:
        print("\n演练完成：没有 clone / commit / push 任何东西。")
        return 0
    print(f"\n完成：gh-pages 已是最新站点；版本记录在 {args.main_branch} 分支，"
          f"共 {record.get('total_records')} 条记录、商品 {record.get('totals', {}).get('products')} 件。")
    print("  查看历史：仓库主页切换到 main 分支，或看 VERSION_LOG.md / releases/。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
