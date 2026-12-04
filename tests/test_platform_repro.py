"""任务 1 跨平台复现与 Docker 编排契约测试（解耦 WSL Ubuntu-22.04 硬编码）。"""
from __future__ import annotations

from pathlib import Path
import pytest

from packages.openjiuwen_legacy_mcp import dolibarr_adapter

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_build_container_start_cmd_cross_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Linux / macOS: 直接使用本机 docker CLI
    monkeypatch.setattr(dolibarr_adapter.sys, "platform", "linux")
    monkeypatch.setattr(dolibarr_adapter.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None)
    cmd_linux = dolibarr_adapter._build_container_start_cmd()
    assert cmd_linux[:2] == ["docker", "start"]
    assert "wsl.exe" not in cmd_linux

    # 2. Windows + 原生 Docker CLI 可用：优先使用原生 docker
    monkeypatch.setattr(dolibarr_adapter.sys, "platform", "win32")
    monkeypatch.setattr(dolibarr_adapter, "_has_native_docker", lambda: True)
    cmd_win_native = dolibarr_adapter._build_container_start_cmd()
    assert cmd_win_native[:2] == ["docker", "start"]

    # 3. Windows + 无原生 Docker：回退至 WSL，且不硬编码 Ubuntu-22.04
    monkeypatch.setattr(dolibarr_adapter, "_has_native_docker", lambda: False)
    monkeypatch.setattr(dolibarr_adapter.shutil, "which", lambda name: "C:/Windows/System32/wsl.exe" if name.startswith("wsl") else None)
    monkeypatch.delenv("WSL_DISTRO", raising=False)
    cmd_wsl_default = dolibarr_adapter._build_container_start_cmd()
    assert cmd_wsl_default[0].endswith("wsl.exe")
    assert "-d" not in cmd_wsl_default

    # 4. Windows + 显式设置 WSL_DISTRO
    monkeypatch.setenv("WSL_DISTRO", "Debian")
    cmd_wsl_custom = dolibarr_adapter._build_container_start_cmd()
    assert cmd_wsl_custom[1:3] == ["-d", "Debian"]


def test_dockerfile_compose_and_mariadb_init_scripts_present() -> None:
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert '.[full]' in dockerfile
    assert "playwright install --with-deps chromium" in dockerfile

    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "docker/mariadb-init:/docker-entrypoint-initdb.d:ro" in compose
    assert "${MARIADB_ROOT_PASSWORD:-" in compose
    assert "${DOLIBARR_ADMIN_PASSWORD:-" in compose

    init_sql = (REPO_ROOT / "docker" / "mariadb-init" / "01_init.sql").read_text(encoding="utf-8")
    assert "doli_erp" in init_sql and "doli_treasury" in init_sql
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'pythonpath = ["."]' in pyproject
