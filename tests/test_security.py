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


def test_production_env_rejects_default_weak_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    from packages.openjiuwen_legacy_mcp.config import get_settings

    try:
        monkeypatch.setenv("BEEBRIDGE_ENV", "production")
        monkeypatch.setenv("CREDENTIAL_VAULT_KEY", "beebridge_dev_vault_master_key_change_in_prod")
        monkeypatch.setenv("OPS_CONSOLE_API_KEY", "beebridge_console_dev_token_2026")
        with pytest.raises(RuntimeError, match="BEEBRIDGE_ENV=production"):
            get_settings(reload=True)

        monkeypatch.setenv("CREDENTIAL_VAULT_KEY", "p9X4kM8vR2nL7wQ5tZ1cB6hJ3dF0yG4u")
        monkeypatch.setenv("OPS_CONSOLE_API_KEY", "s8W2mN6qK9pR4vT1xZ7bC3jH5fD0gL2y")
        prod_cfg = get_settings(reload=True)
        assert prod_cfg.beebridge_env == "production"
    finally:
        monkeypatch.undo()
        get_settings(reload=True)
