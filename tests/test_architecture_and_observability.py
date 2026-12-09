"""L4 工程成熟度硬门禁测试：生产弱口令、trace_id 透传、架构单向依赖、静默异常清零与依赖锁定。"""
from __future__ import annotations

import ast
import json
import logging
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_production_env_rejects_default_downstream_passwords(monkeypatch: pytest.MonkeyPatch) -> None:
    """BEEBRIDGE_ENV=production 必须拒绝 Dolibarr/MariaDB/Expense Portal 默认开发密码。"""
    from packages.openjiuwen_legacy_mcp.config import get_settings

    try:
        monkeypatch.setenv("BEEBRIDGE_ENV", "production")
        monkeypatch.setenv("CREDENTIAL_VAULT_KEY", "prod_vault_key_xyz_2026_secure")
        monkeypatch.setenv("OPS_CONSOLE_API_KEY", "prod_console_token_xyz_2026_secure")
        monkeypatch.setenv("OPS_APPROVER_API_KEY", "prod_approver_token_abc_2026_secure")

        monkeypatch.setenv("DOLIBARR_ADMIN_PASSWORD", "BeeBridgeAdmin2026")
        monkeypatch.setenv("MARIADB_PASSWORD", "ProdMariaDB#2026_Strong")
        monkeypatch.setenv("EXPENSE_PORTAL_PASSWORD", "ProdExpense#2026_Strong")
        with pytest.raises(RuntimeError, match="DOLIBARR_ADMIN_PASSWORD"):
            get_settings(reload=True)

        monkeypatch.setenv("DOLIBARR_ADMIN_PASSWORD", "ProdDoliAdmin#2026_Strong")
        monkeypatch.setenv("MARIADB_PASSWORD", "doli_pass_2026")
        with pytest.raises(RuntimeError, match="MARIADB_PASSWORD"):
            get_settings(reload=True)

        monkeypatch.setenv("MARIADB_PASSWORD", "ProdMariaDB#2026_Strong")
        monkeypatch.setenv("EXPENSE_PORTAL_PASSWORD", "ExpensePass2026!")
        with pytest.raises(RuntimeError, match="EXPENSE_PORTAL_PASSWORD"):
            get_settings(reload=True)

        monkeypatch.setenv("EXPENSE_PORTAL_PASSWORD", "ProdExpense#2026_Strong")
        cfg = get_settings(reload=True)
        assert cfg.beebridge_env == "production"
    finally:
        monkeypatch.undo()
        get_settings(reload=True)


def test_trace_id_middleware_and_json_log_formatter() -> None:
    """验证 /api/health 透传自定义 X-Trace-Id 与自动生成 X-Trace-Id，且 JSON 日志格式合法。"""
    from apps.ops_console.backend import api as ops_api
    from packages.openjiuwen_legacy_mcp.logging_config import JsonLogFormatter, reset_trace_id, set_trace_id

    client = TestClient(ops_api.app)
    r_custom = client.get("/api/health", headers={"X-Trace-Id": "test-trace-123"})
    assert r_custom.status_code == 200
    assert r_custom.headers.get("X-Trace-Id") == "test-trace-123"

    r_auto = client.get("/api/health")
    assert r_auto.status_code == 200
    auto_tid = r_auto.headers.get("X-Trace-Id", "")
    assert len(auto_tid) >= 8

    tok = set_trace_id("unit-trace-999")
    try:
        formatter = JsonLogFormatter()
        rec = logging.LogRecord("test.logger", logging.INFO, __file__, 1, "hello %s", ("world",), None)
        parsed = json.loads(formatter.format(rec))
        assert parsed["trace_id"] == "unit-trace-999"
        assert parsed["message"] == "hello world"
        assert parsed["level"] == "INFO"
    finally:
        reset_trace_id(tok)


def test_packages_have_zero_reverse_imports_from_apps() -> None:
    """AST 静态架构门禁：packages/ 下禁止任何反向导入 apps.*。"""
    violations: list[str] = []
    for py_file in sorted((REPO_ROOT / "packages").rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("apps"):
                violations.append(f"{py_file.relative_to(REPO_ROOT)}:{node.lineno}: from {node.module}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("apps"):
                        violations.append(f"{py_file.relative_to(REPO_ROOT)}:{node.lineno}: import {alias.name}")
    assert violations == [], f"Forbidden packages -> apps reverse imports found: {violations}"


def test_zero_silent_except_pass_in_core_codebase() -> None:
    """卫生硬门禁：apps/ 与 packages/ 不得残留任何多行静默 except ...: pass。"""
    violations: list[str] = []
    for folder in (REPO_ROOT / "apps", REPO_ROOT / "packages"):
        for py_file in sorted(folder.rglob("*.py")):
            lines = py_file.read_text(encoding="utf-8", errors="ignore").splitlines()
            for i in range(len(lines) - 1):
                if re.match(r"^\s*except\b.*:\s*$", lines[i]) and re.match(r"^\s*pass\s*(#.*)?$", lines[i + 1]):
                    violations.append(f"{py_file.relative_to(REPO_ROOT)}:{i+1}-{i+2}")
    assert violations == [], f"Silent except-pass blocks found: {violations}"


def test_reproducible_lockfile_and_pinned_docker_images() -> None:
    """可复现性硬门禁：根目录必须存在 requirements.lock，且 docker-compose.yml 不得包含 :latest。"""
    lock_file = REPO_ROOT / "requirements.lock"
    assert lock_file.is_file(), "requirements.lock missing!"
    assert "==" in lock_file.read_text(encoding="utf-8")

    dc_text = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert ":latest" not in dc_text, "docker-compose.yml must not use floating :latest image tags!"

    dockerfile_text = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "USER appuser" in dockerfile_text, "Dockerfile must drop root privileges!"
    assert "requirements.lock" in dockerfile_text, "Dockerfile must install from requirements.lock!"

    assert (REPO_ROOT / "DESIGN.md").is_file(), "DESIGN.md missing!"
    assert (REPO_ROOT / "CHANGELOG.md").is_file(), "CHANGELOG.md missing!"
    assert (REPO_ROOT / ".github/workflows/ci.yml").is_file(), "CI workflow missing!"
