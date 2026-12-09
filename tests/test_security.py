"""安全红线专项测试：零明文凭据隔离、DOM/HAR/PII 脱敏、外发 Prompt 防泄露阻断、真实 Dolibarr 浏览器零泄密。"""
from __future__ import annotations

import json
import socket
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, Generator

import httpx
import pytest
import uvicorn
from cryptography.fernet import InvalidToken
from fastapi import FastAPI, Request

from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    DOLIBARR_ADMIN_PASSWORD,
    DOLIBARR_ERP_URL,
    ERP_DB_NAME,
    build_dolibarr_baseline_skill,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    query_dolibarr_records,
)
from packages.openjiuwen_legacy_mcp.errors import SecretLeakError
from packages.openjiuwen_legacy_mcp.sanitizer import (
    sanitize_headers,
    sanitize_html,
    verify_no_secret_leak,
)
from packages.openjiuwen_legacy_mcp.schemas import SOPStep
from packages.openjiuwen_legacy_mcp.som_annotator import extract_sanitized_a11y_tree
from packages.openjiuwen_legacy_mcp.tier1_compiled import BrowserSessionManager, Tier1CompiledExecutor
from packages.openjiuwen_legacy_mcp.tier2_multimodal import Tier2MultimodalHealer


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _LiveServer:
    def __init__(self, app: FastAPI, health_path: str = "/health") -> None:
        port = _free_port()
        self.url = f"http://127.0.0.1:{port}"
        self.health_path = health_path
        self._srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        self._thread = threading.Thread(target=self._srv.run, daemon=True)

    def start(self) -> None:
        self._thread.start()
        deadline = time.time() + 10.0
        while time.time() < deadline:
            try:
                if httpx.get(f"{self.url}{self.health_path}", timeout=1.0).status_code == 200:
                    return
            except Exception:
                pass
            time.sleep(0.1)
        raise RuntimeError(f"Server failed to start at {self.url}")

    def stop(self) -> None:
        self._srv.should_exit = True
        self._thread.join(timeout=5.0)


@pytest.fixture(scope="module")
def dolibarr_erp_ready() -> Generator[str, None, None]:
    proc = ensure_legacy_stack_ready()
    try:
        yield DOLIBARR_ERP_URL
    finally:
        if proc is not None:
            proc.terminate()


def test_vault_pbkdf2_fernet_encryption_and_wrong_key_rejected(tmp_path: Path) -> None:
    vault_file = tmp_path / "vault.json"
    v1 = CredentialVault(master_key="master_key_alpha_2026", storage_path=vault_file)
    secret = "SuperSecret#ERP!99"
    handle = v1.put_secret("doli_op_pwd", secret)

    raw_disk = vault_file.read_text(encoding="utf-8")
    assert secret not in raw_disk
    assert handle.ref_key == "doli_op_pwd"

    v_ok = CredentialVault(master_key="master_key_alpha_2026", storage_path=vault_file)
    assert v_ok.registered_plaintexts() == [secret]

    v_wrong = CredentialVault(master_key="wrong_master_key", storage_path=vault_file)
    with pytest.raises(InvalidToken):
        v_wrong.registered_plaintexts()


def test_vault_handle_never_exposes_plaintext() -> None:
    vault = CredentialVault(master_key="handle_isolation_key")
    secret = "TopSecretPass#888"
    handle = vault.put_secret("op_pwd", secret)

    assert secret not in str(handle)
    assert secret not in repr(handle)
    assert secret not in handle.placeholder
    assert secret not in json.dumps({"handle": str(handle), "placeholder": handle.placeholder})


def test_sanitizer_strips_passwords_pii_headers_and_api_keys() -> None:
    raw_html = (
        '<form><input id="password" name="password" type="password" value="PlainPwd#123" />'
        '<p>Contact 13912345678 ID 110101199001011234 Card 6222021234567890123 Key sk-abcdef1234567890</p></form>'
    )
    secrets_list = ["PlainPwd#123"]
    cleaned_html = sanitize_html(raw_html, registered_secrets=secrets_list)
    assert "PlainPwd#123" not in cleaned_html
    assert "13912345678" not in cleaned_html
    assert "110101199001011234" not in cleaned_html
    assert "6222021234567890123" not in cleaned_html
    assert "sk-abcdef1234567890" not in cleaned_html
    assert verify_no_secret_leak(cleaned_html, secrets_list)

    clean_headers = sanitize_headers(
        {
            "Cookie": "DOLSESSID_abc=xyz999",
            "Authorization": "Bearer sk-abcdef1234567890",
            "X-API-Key": "PlainPwd#123",
            "Content-Type": "application/json",
        },
        registered_secrets=secrets_list,
    )
    assert clean_headers["Cookie"] == "***HEADER_REDACTED***"
    assert clean_headers["Authorization"] == "***HEADER_REDACTED***"
    assert clean_headers["X-API-Key"] == "***HEADER_REDACTED***"
    assert clean_headers["Content-Type"] == "application/json"

    with pytest.raises(SecretLeakError):
        verify_no_secret_leak("payload leaked PlainPwd#123", secrets_list)


@pytest.mark.asyncio
async def test_tier2_healer_blocks_secret_leak_before_http_call() -> None:
    call_counter = {"count": 0}
    stub_app = FastAPI()

    @stub_app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @stub_app.post("/v1/chat/completions")
    async def completions(req: Request) -> dict:
        call_counter["count"] += 1
        return {"choices": [{"message": {"content": "{}"}}], "usage": {}}

    srv = _LiveServer(stub_app)
    srv.start()
    try:
        healer = Tier2MultimodalHealer(
            llm_base_url=f"{srv.url}/v1",
            llm_api_key="local-key",
            llm_model="test-llm",
        )
        secret = "UltraSecretVaultPwd#2026"
        step = SOPStep(step_id=11, intent="submit_thirdparty", action="click", selector="input[name='save']")
        with pytest.raises(SecretLeakError):
            await healer.heal_in_twin(
                sanitized_html="<form></form>",
                failed_step=step,
                error_message=f"error leaked password={secret}",
                registered_secrets=[secret],
            )
        assert call_counter["count"] == 0, "Outbound HTTP call MUST be blocked before transmission"
    finally:
        srv.stop()


@pytest.mark.asyncio
async def test_real_playwright_dolibarr_safe_fill_secret_zero_leak(dolibarr_erp_ready: str) -> None:
    secret = DOLIBARR_ADMIN_PASSWORD
    vault = CredentialVault(master_key="pw_test_master_key")
    secret_handle = vault.put_secret("dolibarr_admin_pwd", secret)
    events = []

    skill = build_dolibarr_baseline_skill(dolibarr_erp_ready)
    executor = Tier1CompiledExecutor(vault=vault, on_event=events.append)
    key = f"SEC-{uuid.uuid4().hex[:6]}"
    payload: Dict[str, object] = {
        "idempotency_key": key,
        "vendor": f"SecTestCorp_{key}",
        "amount": 5000.0,
        "tax_id": "91310000SEC01",
    }

    try:
        async with BrowserSessionManager(
            headless=True,
            dolibarr_login={"base_url": dolibarr_erp_ready, "vault": vault, "secret_handle": secret_handle},
        ) as page:
            # 再验证一次密码输入框在 a11y 与 HTML 中零明文泄露
            await page.goto(f"{dolibarr_erp_ready}/index.php", wait_until="domcontentloaded")
            login_a11y = await extract_sanitized_a11y_tree(page, vault.registered_plaintexts())
            assert verify_no_secret_leak(json.dumps(login_a11y, ensure_ascii=False), vault.registered_plaintexts())

            res = await executor.execute(
                run_id="sec_run_1",
                skill=skill,
                page=page,
                payload=payload,
                secret_handle=secret_handle,
            )
            assert res["token_used"] == 0
            assert "POSTED:" in res["receipt_text"]

            a11y = await extract_sanitized_a11y_tree(page, vault.registered_plaintexts())
            cleaned_html = sanitize_html(await page.content(), registered_secrets=vault.registered_plaintexts())

        rows = query_dolibarr_records(ERP_DB_NAME, idempotency_key=key)
        assert len(rows) == 1 and rows[0]["status"] == "POSTED"

        trace_blob = json.dumps([e.model_dump() for e in events], ensure_ascii=False)
        a11y_blob = json.dumps(a11y, ensure_ascii=False)

        assert verify_no_secret_leak(trace_blob, vault.registered_plaintexts())
        assert verify_no_secret_leak(a11y_blob, vault.registered_plaintexts())
        assert verify_no_secret_leak(cleaned_html, vault.registered_plaintexts())
        assert secret not in trace_blob
        assert secret not in a11y_blob
        assert secret not in cleaned_html
    finally:
        delete_dolibarr_test_records([key], ERP_DB_NAME)


def test_production_env_rejects_weak_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """BEEBRIDGE_ENV=production 必须拒绝默认弱密钥、弱控制台 Token 及未分离的审批密钥。"""
    from packages.openjiuwen_legacy_mcp.config import get_settings

    try:
        monkeypatch.setenv("BEEBRIDGE_ENV", "production")
        monkeypatch.setenv("CREDENTIAL_VAULT_KEY", "beebridge_dev_vault_master_key_change_in_prod")
        monkeypatch.setenv("OPS_CONSOLE_API_KEY", "prod_console_token_xyz_2026_secure")
        monkeypatch.setenv("OPS_APPROVER_API_KEY", "prod_approver_token_abc_2026_secure")
        with pytest.raises(RuntimeError, match="CREDENTIAL_VAULT_KEY"):
            get_settings(reload=True)

        monkeypatch.setenv("CREDENTIAL_VAULT_KEY", "prod_vault_key_xyz_2026_secure")
        monkeypatch.setenv("OPS_CONSOLE_API_KEY", "beebridge_console_dev_token_2026")
        with pytest.raises(RuntimeError, match="OPS_CONSOLE_API_KEY"):
            get_settings(reload=True)

        monkeypatch.setenv("OPS_CONSOLE_API_KEY", "prod_console_token_xyz_2026_secure")
        monkeypatch.setenv("OPS_APPROVER_API_KEY", "prod_console_token_xyz_2026_secure")
        with pytest.raises(RuntimeError, match="Maker-Checker"):
            get_settings(reload=True)

        monkeypatch.setenv("OPS_APPROVER_API_KEY", "prod_approver_token_abc_2026_secure")
        monkeypatch.setenv("DOLIBARR_ADMIN_PASSWORD", "ProdDoliAdmin#2026_Strong")
        monkeypatch.setenv("MARIADB_PASSWORD", "ProdMariaDB#2026_Strong")
        monkeypatch.setenv("EXPENSE_PORTAL_PASSWORD", "ProdExpense#2026_Strong")
        cfg = get_settings(reload=True)
        assert cfg.beebridge_env == "production"
        assert cfg.ops_approver_api_key == "prod_approver_token_abc_2026_secure"
    finally:
        monkeypatch.undo()
        get_settings(reload=True)


def test_dolibarr_query_supports_unlimited_full_table_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    """query_dolibarr_records(limit=None) 必须生成无 LIMIT 200 截断的全表 SQL。"""
    from packages.openjiuwen_legacy_mcp import dolibarr_adapter

    executed_sql: list[str] = []

    class _FakeCursor:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def execute(self, sql, params=None):
            executed_sql.append(sql)
        def fetchall(self):
            return [(1, "V1", "KEY-1", 100.0, "TAX1", 1)]

    class _FakeConn:
        def cursor(self):
            return _FakeCursor()
        def close(self):
            pass

    monkeypatch.setattr(dolibarr_adapter, "_connect_mariadb", lambda db: _FakeConn())
    rows = dolibarr_adapter.query_dolibarr_records("doli_erp", limit=None)
    assert len(rows) == 1
    assert "LIMIT" not in executed_sql[-1].upper()


def test_root_apache_license_file_present() -> None:
    """仓库根目录必须包含标准 Apache-2.0 LICENSE 文件。"""
    lic = Path(__file__).resolve().parents[1] / "LICENSE"
    assert lic.is_file(), "Root LICENSE file missing!"
    assert "Apache License" in lic.read_text(encoding="utf-8")


def test_target_profile_ssrf_and_scheme_protection() -> None:
    """TargetSystemProfile 必须阻断 file://、javascript: 与云元数据 SSRF 地址。"""
    from pydantic import ValidationError
    from packages.openjiuwen_legacy_mcp.schemas import TargetSystemProfile

    base = {
        "profile_id": "ssrf-test",
        "display_name": "SSRF Test",
        "entry_path": "/form",
        "list_path": "/list",
    }
    for bad_url in (
        "file:///etc/passwd",
        "ftp://127.0.0.1/data",
        "javascript:alert(1)",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://100.100.100.200/latest/meta-data/",
    ):
        with pytest.raises(ValidationError):
            TargetSystemProfile.model_validate({**base, "base_url": bad_url})

    ok = TargetSystemProfile.model_validate({**base, "base_url": "http://127.0.0.1:8104"})
    assert ok.base_url == "http://127.0.0.1:8104"


def test_api_input_validation_offline_fallback_and_maker_checker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """验证 MCPTriggerRequest 参数校验(422)、离线 /api/approvals & /api/demo/reset 降级(200)及 Maker-Checker 审批隔离(403)。"""
    from fastapi.testclient import TestClient
    from apps.ops_console.backend import api as ops_api
    from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer

    monkeypatch.setenv("PUBLIC_DEMO_MODE", "false")
    monkeypatch.setenv("OPS_CONSOLE_API_KEY", "op_key_2026_test")
    monkeypatch.setenv("OPS_APPROVER_API_KEY", "approver_key_2026_test")

    client = TestClient(ops_api.app)
    op_headers = {"X-API-Key": "op_key_2026_test"}
    approver_headers = {"X-API-Key": "approver_key_2026_test"}

    # 1.1 Negative amount & empty vendor rejected with 422
    r_neg = client.post("/api/mcp/trigger", json={"vendor": "Acme", "amount": -500}, headers=op_headers)
    assert r_neg.status_code == 422
    r_empty = client.post("/api/mcp/trigger", json={"vendor": "   ", "amount": 100}, headers=op_headers)
    assert r_empty.status_code == 422

    # 1.3 SSRF import rejected with 422
    r_ssrf = client.post(
        "/api/profiles/import",
        json={
            "profile": {
                "profile_id": "evil-ssrf",
                "display_name": "Evil",
                "entry_path": "/a",
                "list_path": "/b",
                "base_url": "http://169.254.169.254/latest/meta-data/",
            }
        },
        headers=op_headers,
    )
    assert r_ssrf.status_code == 422

    # 1.2 Offline /api/approvals returns 200 (never 500)
    async def _boom_pending():
        raise ConnectionError("Redis offline")

    monkeypatch.setattr(ops_api.CHECKPOINTER, "alist_pending", _boom_pending)
    r_app = client.get("/api/approvals", headers=op_headers)
    assert r_app.status_code == 200
    assert r_app.json()["checkpointer_available"] is False

    # 1.2 Offline /api/demo/reset returns 200 with warnings (never 500)
    r_reset = client.post("/api/demo/reset", headers=op_headers)
    assert r_reset.status_code == 200
    assert "warnings" in r_reset.json()

    # 2.1 Maker-Checker: operator key gets 403 on approval resume; approver key passes auth (404 for unknown id)
    r_forbid = client.post(
        "/api/approvals/INT-NOPE/resume",
        json={"decision": "APPROVE", "approver_id": "op_user", "auto_execute": False},
        headers=op_headers,
    )
    assert r_forbid.status_code == 403
    assert r_forbid.json()["detail"]["error_code"] == "MAKER_CHECKER_FORBIDDEN"

    # 2.1 HITL TTL expiration returns 410 Gone
    cp = PersistentInterruptCheckpointer(tmp_path / "int_ttl.json", redis_url="")
    rec = cp.suspend(
        run_id="r1",
        idempotency_key="K-TTL-1",
        tool_name="erp.create_voucher",
        reason="high amount",
        risk_level="high",
        step_index=6,
        payload={"idempotency_key": "K-TTL-1", "vendor": "V1", "amount": 60000.0},
        ttl_sec=1,
    )
    rec.expires_at = "2020-01-01T00:00:00+00:00"
    cp._save_record(rec)
    assert cp.list_pending() == []
    assert cp.get(rec.interrupt_id).status == "EXPIRED"

    monkeypatch.setattr(ops_api, "CHECKPOINTER", cp)
    r_exp = client.post(
        f"/api/approvals/{rec.interrupt_id}/resume",
        json={"decision": "APPROVE", "approver_id": "boss", "auto_execute": False},
        headers=approver_headers,
    )
    assert r_exp.status_code == 410
    assert r_exp.json()["detail"]["error_code"] == "INTERRUPT_EXPIRED"


def test_expense_portal_rejects_negative_and_invalid_amount(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Legacy Expense Portal 必须拒绝负数、零、非数字金额与空供应商(422)。"""
    from fastapi.testclient import TestClient
    from apps.legacy_expense_portal import server as exp_server

    monkeypatch.setenv("EXPENSE_DB_PATH", str(tmp_path / "exp.db"))
    app = exp_server.create_expense_portal_app()
    client = TestClient(app)
    login_resp = client.post("/login", data={"username": "finance_ops", "password": "ExpensePass2026!"}, follow_redirects=False)
    assert login_resp.status_code == 303

    for bad_data in (
        {"ticket_no": "T-1", "vendor_name": "V1", "expense_amount": "-100", "cost_center": "CC1"},
        {"ticket_no": "T-2", "vendor_name": "V1", "expense_amount": "0", "cost_center": "CC1"},
        {"ticket_no": "T-3", "vendor_name": "V1", "expense_amount": "not_a_number", "cost_center": "CC1"},
        {"ticket_no": "T-4", "vendor_name": "   ", "expense_amount": "100", "cost_center": "CC1"},
    ):
        resp = client.post("/expense/submit", data=bad_data, follow_redirects=False)
        assert resp.status_code == 422, f"Expected 422 for {bad_data}, got {resp.status_code}"
