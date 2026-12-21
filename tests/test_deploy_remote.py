"""Tests for the deploy helper's remote classification (no network needed)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.deploy_web import check_remote, redact, with_token_user  # noqa: E402


def make_fake_git(tmp_path: Path, exit_code: int, stdout: str = "", stderr: str = "") -> str:
    """A stand-in ``git`` that prints canned output and exits with ``exit_code``."""
    if os.name == "nt":
        script = tmp_path / "git.cmd"
        lines = ["@echo off"]
        if stdout:
            lines.append(f"echo {stdout}")
        if stderr:
            lines.append(f"echo {stderr} 1>&2")
        lines.append(f"exit /b {exit_code}")
        script.write_text("\r\n".join(lines) + "\r\n", encoding="ascii")
    else:
        script = tmp_path / "git.sh"
        parts = ["#!/bin/sh"]
        if stdout:
            parts.append(f"printf '%s\\n' {stdout!r}")
        if stderr:
            parts.append(f"printf '%s\\n' {stderr!r} >&2")
        parts.append(f"exit {exit_code}")
        script.write_text("\n".join(parts) + "\n", encoding="utf-8")
        script.chmod(0o755)
    return str(script)


def test_empty_repository_is_not_an_error(tmp_path):
    """git ls-remote exits 2 for a repo without refs - a brand-new repo, not a failure."""
    git = make_fake_git(tmp_path, 2)
    status, detail = check_remote(git, "https://github.com/u/r.git")
    assert status == "empty"
    assert "提交" in detail


def test_repository_with_refs_is_ok(tmp_path):
    git = make_fake_git(tmp_path, 0, stdout="abc123\\tHEAD")
    status, _detail = check_remote(git, "https://github.com/u/r.git")
    assert status == "ok"


def test_missing_repository(tmp_path):
    git = make_fake_git(tmp_path, 128, stderr="remote: Repository not found.")
    status, detail = check_remote(git, "https://github.com/u/nope.git")
    assert status == "missing"
    assert "不存在" in detail


def test_auth_failure(tmp_path):
    git = make_fake_git(tmp_path, 128, stderr="fatal: Authentication failed for 'https://github.com/u/r.git/'")
    status, detail = check_remote(git, "https://github.com/u/r.git")
    assert status == "auth"
    assert "token" in detail


def test_network_failure(tmp_path):
    git = make_fake_git(tmp_path, 128, stderr="fatal: unable to access 'https://github.com/u/r.git/': "
                                             "Could not resolve host: github.com")
    status, _detail = check_remote(git, "https://github.com/u/r.git")
    assert status == "network"


def test_credentials_are_redacted():
    assert redact("https://ghp_secret@github.com/u/r.git") == "https://***@github.com/u/r.git"
    assert redact("https://github.com/u/r.git") == "https://github.com/u/r.git"


def test_token_username_injection():
    assert with_token_user("https://github.com/u/r.git") == \
        "https://x-access-token@github.com/u/r.git"
    # already has a username -> untouched
    assert with_token_user("https://someone@github.com/u/r.git") == \
        "https://someone@github.com/u/r.git"
    # ssh remotes are untouched
    assert with_token_user("git@github.com:u/r.git") == "git@github.com:u/r.git"
