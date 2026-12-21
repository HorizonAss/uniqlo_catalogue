"""Deploy ``output/web`` to a free static host (GitHub Pages / Cloudflare Pages).

Cross-platform replacement for shell wrappers: everything is one Python command,
so there is no PowerShell/cmd quoting to fight with.

    # 体检 + 打印可用方式（不做任何上传）
    python tools/deploy_web.py --target instructions

    # GitHub Pages: 推送到 gh-pages 分支（孤立提交，仓库历史不会膨胀）
    python tools/deploy_web.py --target github --remote https://github.com/<you>/<repo>.git

    # Cloudflare Pages: 需要 Node 18+（npx wrangler）
    python tools/deploy_web.py --target cloudflare --project uniqlo-catalogue

    # 只演练，不真的推送/上传
    python tools/deploy_web.py --target github --remote <url> --dry-run
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TOKEN_ENV_NAMES = ("GITHUB_TOKEN", "GH_TOKEN")
USERINFO_RE = re.compile(r"(https?://)[^/@\s]+@")


def redact(text: str) -> str:
    """Hide credentials that may appear inside a remote URL."""
    return USERINFO_RE.sub(r"\1***@", text)


def token_from_env(explicit: str = "") -> tuple[str, str]:
    """Return ``(token, env_name)`` from the environment; never from argv."""
    if explicit:
        return os.environ.get(explicit, ""), explicit
    for name in TOKEN_ENV_NAMES:
        value = os.environ.get(name, "")
        if value:
            return value, name
    return "", ""


def with_token_user(url: str) -> str:
    """``https://github.com/x`` -> ``https://x-access-token@github.com/x``.

    GitHub accepts any username when the password is a PAT; supplying one avoids
    git prompting for a username that has no way to be answered non-interactively.
    """
    if not url.lower().startswith("https://") or "@" in url.split("//", 1)[1].split("/", 1)[0]:
        return url
    return re.sub(r"^https://", "https://x-access-token@", url, count=1)


def write_askpass(directory: Path) -> Path:
    """A tiny helper git calls for the password; the token never enters argv."""
    if os.name == "nt":
        path = directory / "askpass.cmd"
        path.write_text("@echo %UQ_GIT_TOKEN%\r\n", encoding="ascii")
    else:
        path = directory / "askpass.sh"
        path.write_text('#!/bin/sh\nprintf \'%s\\n\' "$UQ_GIT_TOKEN"\n', encoding="utf-8")
        path.chmod(0o700)
    return path


def _extra_tool_paths(name: str) -> list[str]:
    """Extra locations to look in when the tool is not on PATH.

    Git is often installed without being added to PATH, and the bundled
    PortableGit (used by some automated setups) lives under the temp dir.
    """
    paths: list[str] = []
    explicit = os.environ.get("GIT_EXE") or os.environ.get(f"{name.upper()}_EXE")
    if explicit:
        paths.append(explicit)
    if name == "git":
        if os.name == "nt":
            paths += [
                r"C:\Program Files\Git\cmd\git.exe",
                r"C:\Program Files\Git\bin\git.exe",
                r"C:\Program Files (x86)\Git\cmd\git.exe",
                os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Programs\Git\cmd\git.exe"),
                os.path.join(tempfile.gettempdir(), r"PortableGit\cmd\git.exe"),
                os.path.join(tempfile.gettempdir(), r"PortableGit\bin\git.exe"),
            ]
        else:
            paths += ["/usr/bin/git", "/usr/local/bin/git", "/opt/homebrew/bin/git"]
    return [path for path in paths if path and Path(path).exists()]


def resolve_tool(name: str) -> str | None:
    """Find an executable, preferring a form subprocess can actually launch."""
    candidates = [f"{name}.cmd", name, f"{name}.exe", f"{name}.bat"] if os.name == "nt" else [name]
    for candidate in candidates:
        found = shutil.which(candidate)
        if found:
            return found
    found = shutil.which(name)
    if found:
        return found
    for path in _extra_tool_paths(name):
        return path
    return None


def run(
    command: list[str],
    cwd: Path | None = None,
    dry_run: bool = False,
    env: dict[str, str] | None = None,
) -> int:
    label = redact(" ".join(str(part) for part in command))
    print(f"  $ {label}")
    if dry_run:
        return 0
    completed = subprocess.run(command, cwd=str(cwd) if cwd else None, env=env)
    return completed.returncode


def run_capture(
    command: list[str],
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    """Run a command and return ``(code, stdout, stderr)`` (credentials redacted)."""
    completed = subprocess.run(
        command, cwd=str(cwd) if cwd else None, env=env,
        capture_output=True, text=True,
    )
    return (
        completed.returncode,
        redact(completed.stdout or ""),
        redact(completed.stderr or ""),
    )


def remote_branch_sha(git: str, remote: str, branch: str, env: dict[str, str] | None = None) -> str:
    """Ask the server what ``branch`` points at right now ('' when it does not exist)."""
    code, stdout, _stderr = run_capture([git, "ls-remote", "--heads", remote, branch], env=env)
    if code != 0:
        return ""
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].endswith(f"/{branch}"):
            return parts[0]
    return ""


def explain_push_failure(stderr: str) -> None:
    lowered = (stderr or "").lower()
    if "hung up" in lowered or "unexpected disconnect" in lowered or "rpc failed" in lowered:
        print(
            "\n推送在传输阶段被断开。常见原因与处理：\n"
            "  1) 数据量大 + 代理/防火墙缓冲：命令里已自动加 http.postBuffer / HTTP1.1，\n"
            "     仍失败就先执行一次\n"
            "       git config --global http.postBuffer 524288000\n"
            "       git config --global http.version HTTP/1.1\n"
            "  2) VPN/公司代理干扰 TLS：断开代理或改用 SSH 地址\n"
            "       --remote git@github.com:HorizonAss/uniqlo_catalogue.git\n"
            "  3) 网络抖动：直接重跑一次本命令（会重新完整上传）\n"
            "  4) 仓库有单次推送大小限制（大文件/Git LFS 未启用）：把 Excel 从站点里去掉\n"
            "       python -m src.main --markets UK,AU,US,CN --output-dir output \\\n"
            "           --build-web --web-only --no-web-workbook\n"
            "     这样站点从 400 MB 降到约 375 MB，压缩后更小。"
        )
    elif "protected branch" in lowered or "hook declined" in lowered:
        print("\n分支被保护或 hook 拒绝：把 gh-pages 的分支保护关掉，或换一个分支名。")
    elif "large files" in lowered or "exceeds" in lowered:
        print("\n触发了仓库/文件大小限制：参考上面的第 4 条，用 --no-web-workbook 减小体积。")


def preflight(output_dir: Path, host: str) -> bool:
    print("== 部署前体检 ==")
    code = run([sys.executable, str(ROOT / "tools" / "check_deploy.py"), str(output_dir),
                "--host", host])
    if code != 0:
        print("\n体检未通过，已中止。")
        return False
    run([sys.executable, str(ROOT / "tools" / "web_version.py"), str(output_dir)])
    return True


PROXY_ENV_KEYS = (
    "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy",
)
# 常见的本地代理端口：Clash Verge / Clash Meta 默认 7897，Clash for Windows 7890，等
COMMON_PROXY_PORTS = (7897, 7890, 7891, 7892, 1080, 10808, 10809, 20171, 2080)


def _normalize_proxy(url: str) -> str:
    value = (url or "").strip()
    if value and "://" not in value:
        value = "http://" + value
    return value


def _windows_system_proxy() -> str:
    """Read the Windows "system proxy" (what Clash Verge sets when 系统代理 is on)."""
    if os.name != "nt":
        return ""
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            try:
                enabled = winreg.QueryValueEx(key, "ProxyEnable")[0]
            except OSError:
                return ""
            if not enabled:
                return ""
            try:
                server = str(winreg.QueryValueEx(key, "ProxyServer")[0])
            except OSError:
                return ""
        server = server.strip()
        if not server:
            return ""
        if "=" in server:
            parts = dict(item.split("=", 1) for item in server.split(";") if "=" in item)
            server = parts.get("https") or parts.get("http") or next(iter(parts.values()), "")
        return _normalize_proxy(server)
    except Exception:  # noqa: BLE001 - 代理探测失败不应影响部署
        return ""


def _port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.35) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def detect_proxy(explicit: str = "auto") -> tuple[str, str]:
    """Find a proxy to use for git/upload commands.

    Returns ``(proxy_url, source)``; ``proxy_url`` is ``""`` when no proxy should
    be used. ``explicit`` may be ``auto`` (default), ``none``/``direct``, or a
    proxy URL such as ``http://127.0.0.1:7897``.
    """
    value = (explicit or "auto").strip()
    lowered = value.lower()
    if lowered in ("none", "off", "direct", "no", "false", "0"):
        return "", "disabled"
    if lowered not in ("", "auto", "system", "on", "true", "1"):
        return _normalize_proxy(value), "参数 --proxy"
    for name in PROXY_ENV_KEYS:
        env_value = os.environ.get(name)
        if env_value:
            return _normalize_proxy(env_value), f"环境变量 {name}"
    system_proxy = _windows_system_proxy()
    if system_proxy:
        return system_proxy, "Windows 系统代理"
    for port in COMMON_PROXY_PORTS:
        if _port_open(port):
            return f"http://127.0.0.1:{port}", f"本地代理端口 {port}"
    return "", "none"


def apply_proxy(env: dict[str, str], proxy_url: str) -> None:
    if not proxy_url:
        return
    for key in PROXY_ENV_KEYS:
        env[key] = proxy_url


def clear_proxy(env: dict[str, str]) -> None:
    for key in PROXY_ENV_KEYS:
        env.pop(key, None)


def check_remote(git: str, remote: str, token: str = "", proxy: str = "auto") -> tuple[str, str]:
    """Classify the remote before pushing.

    Returns ``(status, detail)`` where status is one of:
    ``ok`` (has refs), ``empty`` (repo exists but has no commits yet - normal for
    a brand-new repo), ``missing``, ``auth``, ``network``, ``unknown``.

    Note: ``--exit-code`` is deliberately **not** used. With it git returns 2 for
    an empty repository, which is a perfectly valid first-deploy state.
    """
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    proxy_url, _source = detect_proxy(proxy)
    if proxy_url:
        apply_proxy(env, proxy_url)
    elif (proxy or "").strip().lower() in ("none", "off", "direct", "no", "false", "0"):
        clear_proxy(env)
    url = remote
    if token:
        url = with_token_user(remote)
        env["UQ_GIT_TOKEN"] = token
        env["GIT_ASKPASS"] = str(write_askpass(Path(tempfile.gettempdir())))
    try:
        completed = subprocess.run(
            [git, "ls-remote", url],
            capture_output=True, text=True, timeout=60, env=env,
        )
    except subprocess.TimeoutExpired:
        return "network", "连接超时（检查网络/代理，或仓库地址是否写错）"
    except OSError as error:
        return "unknown", f"{type(error).__name__}: {error}"

    detail = (completed.stderr or completed.stdout or "").strip()
    last_line = detail.splitlines()[-1] if detail else ""

    if completed.returncode == 0:
        refs = [line for line in completed.stdout.splitlines() if line.strip()]
        return ("ok", f"{len(refs)} 个 ref") if refs else ("empty", "仓库存在但还没有任何提交")

    lowered = detail.lower()
    if completed.returncode == 2 or "does not appear to be a git repository" in lowered:
        # exit code 2 == no refs found; older git may use this wording
        return "empty", "仓库存在但还没有任何提交"
    if "repository not found" in lowered or "404" in lowered:
        return "missing", "仓库不存在，或它是私有仓库而当前凭据无权访问"
    if "authentication failed" in lowered or "could not read username" in lowered \
            or "invalid username or password" in lowered or "permission denied" in lowered:
        return "auth", "认证失败：token 无效/过期/权限不足（需要 repo 或 Contents:write）"
    if "could not resolve host" in lowered or "timed out" in lowered:
        return "network", "无法解析/连接 github.com（检查网络或代理）"
    return "unknown", redact(last_line) or f"git ls-remote 退出码 {completed.returncode}"


def deploy_github(
    web: Path,
    remote: str,
    branch: str,
    message: str,
    dry_run: bool,
    check_only_remote: bool = True,
    token_env: str = "",
    proxy: str = "auto",
) -> int:
    if not remote:
        print("github 部署需要 --remote <git 仓库地址>")
        return 2
    # 凭据绝不允许出现在 URL 里：会进 shell 历史、进程列表和日志
    if USERINFO_RE.search(remote):
        print(
            "remote 地址里带了凭据（形如 https://user:token@github.com/...）。\n"
            "  这种写法会被记录进 shell 历史、进程列表和日志，请改成：\n"
            "      --remote https://github.com/<user>/<repo>.git\n"
            "  然后二选一提供 token：\n"
            "      · 直接运行，git 弹窗时把 token 粘到“密码”处（凭据管理器会记住）\n"
            "      · 先 $env:GITHUB_TOKEN = 'ghp_xxx' 再运行（仅当前会话生效）"
        )
        return 2
    git = resolve_tool("git")
    if not git:
        print("未找到 git（Windows 可装 Git for Windows，或改用 --target cloudflare）")
        return 2

    token, token_name = token_from_env(token_env)

    env = dict(os.environ)
    push_remote = remote
    if token:
        print(f"\n== 使用环境变量 {token_name} 里的 token 认证（不会出现在命令行/日志）==")
        push_remote = with_token_user(remote)
        env["UQ_GIT_TOKEN"] = token
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_ASKPASS"] = str(write_askpass(Path(tempfile.gettempdir())))
    else:
        print(
            "\n== 未检测到 token，将以交互方式认证 ==\n"
            "   git 会弹出凭据窗口/提示时，把 Personal Access Token 粘到 **密码** 位置；\n"
            "   Windows 会记进「凭据管理器」，同一仓库以后不再询问。\n"
            "   想免交互：先 $env:GITHUB_TOKEN = 'ghp_xxx'（只在本会话生效），再跑本命令。"
        )

    explicit_proxy = (proxy or "").strip().lower() not in (
        "", "auto", "system", "on", "true", "1", "none", "off", "direct", "no", "false", "0"
    )
    proxy_url, proxy_source = detect_proxy(proxy)
    if proxy_url:
        apply_proxy(os.environ, proxy_url)
        apply_proxy(env, proxy_url)
        if not explicit_proxy:
            print(f"\n== 使用代理 {proxy_url}（来源：{proxy_source}）==")
    elif (proxy or "").strip().lower() in ("none", "off", "direct", "no", "false", "0"):
        clear_proxy(os.environ)
        clear_proxy(env)
        print("\n== 已关闭代理（直连）==")

    if check_only_remote and not dry_run:
        print("\n== 检查远程仓库 ==")
        status, detail = check_remote(git, remote, token=token, proxy=proxy)
        if status == "ok":
            print(f"  {redact(remote)} 可访问（{detail}）")
        elif status == "empty":
            print(f"  {redact(remote)} 可访问：{detail}")
            print("  首次部署会在这里创建 gh-pages 分支，属于正常情况。")
        else:
            print(f"  无法访问 {redact(remote)}（{status}）")
            print(f"  {detail}")
            hints = {
                "missing": (
                    "1) 在 GitHub 上建一个**空仓库**（不要勾 README/.gitignore/license）\n"
                    "     仓库 -> New repository -> 只填名字 -> Create repository\n"
                    "   2) 如果是私有仓库，需要提供有权限的 token（见上一步提示）"
                ),
                "auth": (
                    "认证失败。按你实际用的方式处理：\n"
                    "   ・用 Git Credential Manager（推荐）：先手动执行一次\n"
                    "       git ls-remote <仓库地址>\n"
                    "     让它在浏览器里完成 GitHub 授权（本工具的检查阶段禁用了终端提示，\n"
                    "     避免卡住，所以第一次授权请在外面做）\n"
                    "   ・用 PAT：重新生成，勾选 repo（Fine-grained 需该仓库 Contents: Read and write）\n"
                    "   ・私有仓库：必须带 token 或已登录，公开仓库读不需要认证"
                ),
                "network": "检查网络/代理；公司网络可先设置 HTTPS_PROXY 再重试",
                "unknown": "把上面的原始错误发给维护者，或先用 --skip-remote-check 跳过检查",
            }
            print("\n" + hints.get(status, hints["unknown"]))
            print(
                "\n注意：不需要先把整个项目上传到 GitHub —— 本工具只把 output/web 推到一个\n"
                "孤立的 gh-pages 分支，仓库里不会出现源码、数据库或缓存。"
            )
            return 3

    message = message or f"deploy: web {datetime.now().isoformat(timespec='seconds')}"
    local_sha = ""
    with tempfile.TemporaryDirectory(prefix="uniqlo-gh-pages-") as tmp:
        work = Path(tmp)
        print("\n== 准备 gh-pages 提交 ==")
        steps = [
            [git, "init", "-q"],
            [git, "checkout", "-q", "-b", branch],
        ]
        for step in steps:
            if run(step, cwd=work, dry_run=dry_run) != 0:
                return 1
        if not dry_run:
            for item in web.iterdir():
                target = work / item.name
                if item.is_dir():
                    shutil.copytree(item, target)
                else:
                    shutil.copy2(item, target)
            # Jekyll 会吞掉以 _ 开头的路径
            (work / ".nojekyll").write_text("", encoding="utf-8")
        for step in (
            [git, "add", "-A"],
            [git, "-c", "user.name=uniqlo-crawler", "-c", "user.email=crawler@localhost",
             "commit", "-q", "-m", message],
        ):
            if run(step, cwd=work, dry_run=dry_run, env=env) != 0:
                return 1

        # large-ish pack over HTTPS: raise the buffer and pin HTTP/1.1, both of
        # which avoid the "remote end hung up unexpectedly" class of failures
        # behind proxies and TLS-inspecting firewalls
        push_command = [
            git, "-c", "http.postBuffer=524288000", "-c", "http.version=HTTP/1.1",
            "push", "--force", push_remote, f"HEAD:{branch}",
        ]
        print(f"  $ {redact(' '.join(push_command))}")
        code, _stdout, stderr = (0, "", "")
        if not dry_run:
            code, _stdout, stderr = run_capture(push_command, cwd=work, env=env)
            local_sha = run_capture([git, "rev-parse", "HEAD"], cwd=work, env=env)[1].strip()
        push_failed = code != 0
        if push_failed:
            explain_push_failure(stderr)

    # A dropped connection can leave the server-side ref updated while the client
    # reports failure (a retry then just says "Everything up-to-date"), so ask the
    # server what it actually has instead of trusting the exit code alone.
    if not dry_run:
        print("\n== 校验服务端分支 ==")
        server_sha = remote_branch_sha(git, push_remote, branch, env=env)
        if not server_sha:
            print(f"  ✗ 服务端没有找到 {branch}：推送没有落地。")
            print("    重跑一次本命令；若仍失败，看上面的原因提示（代理/网络/体积）。")
            return 1
        if local_sha and server_sha != local_sha:
            print(f"  ✗ 服务端 {branch} = {server_sha[:7]}，本地 = {local_sha[:7]}（不一致）")
            print("    重跑一次本命令。")
            return 1
        print(f"  ✓ 服务端 {branch} = {server_sha[:7]}，与本地提交一致")
        if push_failed:
            print("    注意：git 客户端报了错，但服务端已收到该提交（回执丢失），以这里为准。")

    print(f"\n已推送到 {branch}。GitHub Pages 通常 30-90 秒后生效，然后用下面的命令确认：")
    print(f"  python tools/web_version.py output --url https://<user>.github.io/<repo>/")
    return 0


def deploy_cloudflare(web: Path, project: str, dry_run: bool) -> int:
    npx = resolve_tool("npx")
    if not npx:
        print("未找到 npx（需要 Node.js 18+）。也可以控制台上传：--target instructions")
        return 2
    print("\n== 上传到 Cloudflare Pages ==")
    code = run(
        [npx, "--yes", "wrangler@latest", "pages", "deploy", ".", "--project-name", project,
         "--commit-dirty=true"],
        cwd=web,
        dry_run=dry_run,
    )
    if code != 0:
        print("wrangler 部署失败；首次使用请先执行：npx wrangler login")
        return code
    print(f"\n部署完成，确认线上版本：")
    print(f"  python tools/web_version.py output --url https://{project}.pages.dev/")
    return 0


def instructions(output_dir: Path) -> int:
    web = output_dir / "web"
    print(
        f"""
手动上传方式（不需要任何命令行工具）
  1. 打开 https://dash.cloudflare.com/ -> Workers & Pages -> Create -> Pages
     -> Upload assets
  2. 把整个目录拖进去：{web}
  3. 首次如果被拒，是因为 Excel 超过 25 MiB，先重新生成一次：
       python -m src.main --markets UK,AU,US,CN --output-dir output \\
           --build-web --web-only --no-web-workbook

GitHub Pages（仓库 + 分支，两个平台都免费永久）
  1. 建一个公开空仓库
  2. Settings -> Pages -> Source: Deploy from a branch -> gh-pages / root
  3. 提供 token（二选一，别写进 URL）：
       $env:GITHUB_TOKEN = 'ghp_xxx'      # 仅当前会话有效
       python tools/deploy_web.py --target github --remote <仓库地址>
     或者不设变量，让 git 弹窗时把 token 填在“密码”处（会被凭据管理器记住）
"""
    )
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="部署 output/web 到免费静态托管")
    parser.add_argument("--target", default="instructions",
                        choices=["instructions", "github", "cloudflare"])
    parser.add_argument("--output-dir", default="output")
    parser.add_argument("--remote", default="", help="GitHub 仓库地址")
    parser.add_argument("--branch", default="gh-pages")
    parser.add_argument("--project", default="uniqlo-catalogue", help="Cloudflare Pages 项目名")
    parser.add_argument("--message", default="", help="提交信息")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--skip-check", action="store_true")
    parser.add_argument("--skip-remote-check", action="store_true",
                        help="跳过 git ls-remote 校验（离线或走代理时用）")
    parser.add_argument("--token-env", default="",
                        help="从哪个环境变量读 token（默认自动尝试 GITHUB_TOKEN / GH_TOKEN）")
    parser.add_argument("--proxy", default="auto",
                        help="上传用的代理：auto（默认：环境变量→系统代理→常见本地端口），"
                             "也可以填 http://127.0.0.1:7897 或 none 直连")
    args = parser.parse_args(argv[1:])

    output_dir = (ROOT / args.output_dir).resolve()
    web = output_dir / "web"
    if not (web / "index.html").exists():
        print(f"找不到 {web / 'index.html'}，先跑一次采集（--build-web）")
        return 2

    if args.target == "instructions":
        if not args.skip_check:
            preflight(output_dir, "cloudflare")
        return instructions(output_dir)

    host = "github" if args.target == "github" else "cloudflare"
    if not args.skip_check and not preflight(output_dir, host):
        return 1

    if args.target == "github":
        return deploy_github(
            web, args.remote, args.branch, args.message, args.dry_run,
            check_only_remote=not args.skip_remote_check,
            token_env=args.token_env,
            proxy=args.proxy,
        )
    return deploy_cloudflare(web, args.project, args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

