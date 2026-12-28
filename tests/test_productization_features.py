"""产品化升级回归测试：设置中心与 Vault 加密、本地免鉴权边界、Web 表单校验/回读、UIA 混合识别与启动器。"""
from __future__ import annotations

from pathlib import Path
import socket
import threading
import time
from typing import Any, Dict, List

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.testclient import TestClient
import httpx
import pytest
import uvicorn

from apps.ops_console.backend import api as ops_api
from apps.ops_console.backend.routers import settings as settings_router
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger, ExternalMemoryStore
from packages.openjiuwen_legacy_mcp.ai_discovery_enhancer import (
    enhance_desktop_profile_with_vlm,
    enhance_web_profile_with_vlm,
    resolve_active_vlm_config,
)
from packages.openjiuwen_legacy_mcp.desktop_adapter import (
    DesktopControlNode,
    Win32DesktopBackend,
    inspect_controls_hybrid,
    inspect_desktop_window_to_profile,
)
from packages.openjiuwen_legacy_mcp.desktop_auto_agent import DesktopAutoAgent
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer
from packages.openjiuwen_legacy_mcp.schemas import (
    DesktopAppProfile,
    DesktopControlSpec,
    FormFieldSpec,
    TargetSystemProfile,
)
from packages.openjiuwen_legacy_mcp.user_settings import (
    LLM_PROVIDER_PRESETS,
    detect_installed_browsers,
    load_user_settings,
    resolve_effective_browser_options,
)
from packages.openjiuwen_legacy_mcp.windows_ocr import extract_ocr_words_from_png
from scripts.launch_beebridge import pick_local_port


@pytest.fixture()
def isolated_product_console(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("BEEBRIDGE_ENV", "development")
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "false")
    monkeypatch.setenv("BEEBRIDGE_LOCAL_NO_AUTH", "false")
    monkeypatch.setenv("OPS_CONSOLE_API_KEY", "prod_test_console_key_2026")
    monkeypatch.setenv("OPS_APPROVER_API_KEY", "prod_test_approver_key_2026")
    monkeypatch.delenv("BEEBRIDGE_BROWSER_MODE", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("VLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("VLM_BASE_URL", raising=False)
    # The settings router writes to os.environ. Track even an initially absent key.
    monkeypatch.setenv("HIGH_AMOUNT_THRESHOLD", "")

    orig_runtime = ops_api.RUNTIME_DIR
    orig_cp = ops_api.CHECKPOINTER
    orig_ledger = ops_api.LEDGER
    orig_mem = ops_api.MEMORY_STORE

    ops_api.RUNTIME_DIR = tmp_path / "runtime"
    ops_api.CHECKPOINTER = PersistentInterruptCheckpointer(ops_api.RUNTIME_DIR / "interrupts.json", redis_url="")
    ops_api.LEDGER = AuditLedger(ops_api.RUNTIME_DIR / "audit_ledger.json")
    ops_api.MEMORY_STORE = ExternalMemoryStore(store_path=ops_api.RUNTIME_DIR / "external_memory.json")

    try:
        yield TestClient(ops_api.app)
    finally:
        ops_api.RUNTIME_DIR = orig_runtime
        ops_api.CHECKPOINTER = orig_cp
        ops_api.LEDGER = orig_ledger
        ops_api.MEMORY_STORE = orig_mem


def test_settings_crud_vault_encryption_ssrf_and_diagnostics(isolated_product_console: TestClient) -> None:
    headers = {"X-API-Key": "prod_test_console_key_2026"}

    # 1. GET /api/settings returns presets, browser list, CDP status
    res = isolated_product_console.get("/api/settings", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert "settings" in data
    assert "deepseek" in data["presets"]
    assert "dashscope" in data["presets"]
    assert isinstance(data["installed_browsers"], list)
    assert len(data["installed_browsers"]) == 3
    assert data["llm_key_configured"] is False

    # 2. SSRF URLs blocked with 422
    bad_ssrf = isolated_product_console.put(
        "/api/settings",
        headers=headers,
        json={"llm_base_url": "http://169.254.169.254/latest/meta-data"},
    )
    assert bad_ssrf.status_code == 422

    # 3. PUT /api/settings encrypts API keys in Vault, never writes plaintext JSON
    secret_llm = "sk-beebridge-llm-secret-99887766"
    secret_vlm = "sk-beebridge-vlm-secret-11223344"
    upd = isolated_product_console.put(
        "/api/settings",
        headers=headers,
        json={
            "browser_mode": "visible_persistent",
            "browser_channel": "auto",
            "llm_provider": "dashscope",
            "llm_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "llm_model_name": "qwen-plus",
            "vlm_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "vlm_model_name": "qwen3-vl-plus",
            "high_amount_threshold": 88000,
            "developer_mode": True,
            "llm_api_key": secret_llm,
            "vlm_api_key": secret_vlm,
        },
    )
    assert upd.status_code == 200
    upd_body = upd.json()
    assert upd_body["settings"]["browser_mode"] == "visible_persistent"
    assert upd_body["settings"]["high_amount_threshold"] == 88000.0
    assert upd_body["settings"]["developer_mode"] is True
    assert upd_body["llm_key_configured"] is True
    assert upd_body["vlm_key_configured"] is True
    assert secret_llm not in upd.text
    assert secret_vlm not in upd.text
    assert upd_body["llm_key_masked"].startswith("sk-")
    assert upd_body["llm_key_masked"].endswith("7766")

    settings_file = ops_api.RUNTIME_DIR / "user_settings.json"
    assert settings_file.exists()
    raw_disk = settings_file.read_text(encoding="utf-8")
    assert secret_llm not in raw_disk
    assert secret_vlm not in raw_disk

    # 4. Diagnostics endpoint strips secrets completely
    diag = isolated_product_console.get("/api/settings/diagnostics", headers=headers)
    assert diag.status_code == 200
    diag_body = diag.json()
    assert diag_body["llm_key_configured"] is True
    assert diag_body["vlm_key_configured"] is True
    assert diag_body["high_amount_threshold"] == 88000.0
    assert secret_llm not in diag.text
    assert secret_vlm not in diag.text


def test_settings_test_llm_connectivity_and_secret_scrubbing(
    isolated_product_console: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"X-API-Key": "prod_test_console_key_2026"}
    secret_key = "sk-live-supersecret-44556677"

    class _FakeAsyncClient:
        next_status = 200
        next_text = '{"model": "deepseek-chat", "choices": []}'

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_FakeAsyncClient":
            return self

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            return None

        async def post(self, url: str, headers: Dict[str, str], json: Dict[str, Any]) -> httpx.Response:
            return httpx.Response(
                status_code=self.next_status,
                text=self.next_text,
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(settings_router.httpx, "AsyncClient", _FakeAsyncClient)

    ok_res = isolated_product_console.post(
        "/api/settings/test-llm",
        headers=headers,
        json={
            "target": "llm",
            "base_url": "https://api.deepseek.com/v1",
            "model_name": "deepseek-chat",
            "api_key": secret_key,
        },
    )
    assert ok_res.status_code == 200
    # A 200 response without a model answer cannot pass a capability probe.
    assert ok_res.json()["ok"] is False
    assert secret_key not in ok_res.text

    _FakeAsyncClient.next_status = 401
    _FakeAsyncClient.next_text = "Invalid API key"
    auth_fail = isolated_product_console.post(
        "/api/settings/test-llm",
        headers=headers,
        json={
            "target": "llm",
            "base_url": "https://api.deepseek.com/v1",
            "model_name": "deepseek-chat",
            "api_key": secret_key,
        },
    )
    assert auth_fail.status_code == 200
    assert auth_fail.json()["ok"] is False
    assert auth_fail.json()["status_code"] == 401

    # Upstream echoing the secret in 500 body MUST be scrubbed
    _FakeAsyncClient.next_status = 500
    _FakeAsyncClient.next_text = f"upstream crash with bearer {secret_key}"
    err_res = isolated_product_console.post(
        "/api/settings/test-llm",
        headers=headers,
        json={
            "target": "llm",
            "base_url": "https://api.deepseek.com/v1",
            "model_name": "deepseek-chat",
            "api_key": secret_key,
        },
    )
    assert err_res.status_code == 200
    assert err_res.json()["ok"] is False
    assert secret_key not in err_res.text


def test_local_desktop_no_auth_mode_strictly_blocked_in_production(
    isolated_product_console: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Default: auth required
    r_unauth = isolated_product_console.get("/api/auth/verify")
    assert r_unauth.status_code == 401

    # Local desktop mode enabled in development -> zero-auth for REST and WS
    monkeypatch.setenv("BEEBRIDGE_LOCAL_NO_AUTH", "true")
    monkeypatch.setenv("BEEBRIDGE_BROWSER_MODE", "visible_persistent")
    health = isolated_product_console.get("/api/health").json()
    assert health["local_desktop_mode"] is True
    assert health["auth_required"] is False
    assert health["browser_mode"] == "visible_persistent"
    assert isolated_product_console.get("/api/auth/verify").status_code == 200
    assert isolated_product_console.get("/api/settings").status_code == 200
    with isolated_product_console.websocket_connect("/ws/events") as ws:
        snap = ws.receive_json()
        assert "event_type" in snap

    # Production MUST ignore BEEBRIDGE_LOCAL_NO_AUTH and enforce strict auth
    monkeypatch.setenv("BEEBRIDGE_ENV", "production")
    health_prod = isolated_product_console.get("/api/health").json()
    assert health_prod["local_desktop_mode"] is False
    assert health_prod["auth_required"] is True
    assert isolated_product_console.get("/api/auth/verify").status_code == 401
    assert isolated_product_console.get("/api/settings").status_code == 401


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_live_html5_and_aria_form_discovery_validation_and_readback_e2e(
    isolated_product_console: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """端到端实测：HTML5 非法输入阻断（零假成功）+ 合法表单真实写入、字段 DOM 回读、步骤时间线与整页截图。"""
    from json import loads as json_loads

    submissions: List[Dict[str, Any]] = []
    form_app = FastAPI()

    @form_app.get("/FormTest", response_class=HTMLResponse)
    async def get_form() -> str:
        return """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>复杂表单验证靶场</title></head>
<body style="padding:24px;font-family:sans-serif;">
  <h1>表单测试</h1>
  <form id="demoForm" action="/FormTest/submit" method="post" onsubmit="event.preventDefault(); submitViaFetch();">
    <div><label for="textInput">普通文本</label><input id="textInput" name="textInput" type="text" required /></div>
    <div><label for="emailInput">电子邮箱</label><input id="emailInput" name="emailInput" type="email" required /></div>
    <div><label for="urlInput">网址</label><input id="urlInput" name="urlInput" type="url" required /></div>
    <div><label for="telInput">联系电话</label><input id="telInput" name="telInput" type="tel" /></div>
    <div><label for="searchInput">关键词搜索</label><input id="searchInput" name="searchInput" type="search" /></div>
    <div><label for="timeInput">时间</label><input id="timeInput" name="timeInput" type="time" /></div>
    <div><label for="dateTimeInput">日期时间</label><input id="dateTimeInput" name="dateTimeInput" type="datetime-local" /></div>
    <div><label for="monthInput">月份</label><input id="monthInput" name="monthInput" type="month" /></div>
    <div><label for="weekInput">周次</label><input id="weekInput" name="weekInput" type="week" /></div>
    <div><label for="passwordInput">业务口令</label><input id="passwordInput" name="passwordInput" type="password" /></div>
    <div><label for="colorInput">颜色选择</label><input id="colorInput" name="colorInput" type="color" value="#000000" /></div>
    <div><label for="rangeInput">范围滑块</label><input id="rangeInput" name="rangeInput" type="range" min="0" max="100" value="50" /></div>
    <div><label for="selectInput">下拉选择</label>
      <select id="selectInput" name="selectInput">
        <option value="opt1">选项一</option>
        <option value="opt2">选项二</option>
      </select>
    </div>
    <div><label for="multiSelectInput">多选下拉</label>
      <select id="multiSelectInput" name="multiSelectInput" multiple>
        <option value="m1">标签A</option>
        <option value="m2">标签B</option>
        <option value="m3">标签C</option>
      </select>
    </div>
    <fieldset>
      <legend>单选分组</legend>
      <label for="radio1"><input id="radio1" name="radioGroup" type="radio" value="r1" /> 方案一</label>
      <label for="radio2"><input id="radio2" name="radioGroup" type="radio" value="r2" /> 方案二</label>
      <label for="radio3"><input id="radio3" name="radioGroup" type="radio" value="r3" /> 方案三</label>
    </fieldset>
    <div><label for="check1">同意条款</label><input id="check1" name="check1" type="checkbox" /></div>
    <div class="ant-form-item">
      <label class="ant-form-item-label">部门分类</label>
      <div id="deptCombo" role="combobox" aria-label="部门分类" tabindex="0" onclick="document.getElementById('deptPopup').style.display='block'">请选择</div>
      <div id="deptPopup" role="listbox" style="display:none;">
        <div role="option" onclick="document.getElementById('deptCombo').textContent='财务部';document.getElementById('deptPopup').style.display='none'">财务部</div>
        <div role="option" onclick="document.getElementById('deptCombo').textContent='研发部';document.getElementById('deptPopup').style.display='none'">研发部</div>
      </div>
    </div>
    <div><label for="disabledInput">禁用字段</label><input id="disabledInput" type="text" disabled value="skip" /></div>
    <div><label for="readonlyInput">只读字段</label><input id="readonlyInput" type="text" readonly value="skip" /></div>
    <div><label for="fileInput">单文件上传</label><input id="fileInput" name="fileInput" type="file" accept=".txt,.pdf" /></div>
    <div><label for="multiFileInput">多文件上传</label><input id="multiFileInput" name="multiFileInput" type="file" multiple accept=".txt" /></div>
    <div style="height:950px;background:#f8fafc;margin:16px 0;">Spacer for full-page screenshot verification</div>
    <button id="btnSubmit" type="submit">提交</button>
  </form>
  <div id="resultBanner"></div>
  <div class="error"></div>
  <script>
    async function submitViaFetch() {
      const fd = new FormData();
      fd.append('textInput', document.getElementById('textInput').value);
      fd.append('emailInput', document.getElementById('emailInput').value);
      fd.append('urlInput', document.getElementById('urlInput').value);
      fd.append('telInput', document.getElementById('telInput').value);
      fd.append('searchInput', document.getElementById('searchInput').value);
      fd.append('timeInput', document.getElementById('timeInput').value);
      fd.append('dateTimeInput', document.getElementById('dateTimeInput').value);
      fd.append('monthInput', document.getElementById('monthInput').value);
      fd.append('weekInput', document.getElementById('weekInput').value);
      fd.append('passwordInput', document.getElementById('passwordInput').value);
      fd.append('colorInput', document.getElementById('colorInput').value);
      fd.append('rangeInput', document.getElementById('rangeInput').value);
      fd.append('selectInput', document.getElementById('selectInput').value);
      fd.append('multiSelectInput', JSON.stringify(Array.from(document.getElementById('multiSelectInput').selectedOptions).map(o => o.value)));
      const checkedRadio = document.querySelector('input[type="radio"][name="radioGroup"]:checked');
      fd.append('radioGroup', checkedRadio ? checkedRadio.value : '');
      fd.append('check1', String(document.getElementById('check1').checked));
      fd.append('deptCombo', document.getElementById('deptCombo').textContent.trim());
      const sf = document.getElementById('fileInput').files[0];
      if (sf) fd.append('singleFile', sf, sf.name);
      for (const mf of Array.from(document.getElementById('multiFileInput').files)) {
        fd.append('multiFiles', mf, mf.name);
      }
      const response = await fetch('/FormTest/submit', { method: 'POST', body: fd });
      const result = await response.json();
      if (response.ok && result.ok) document.getElementById('resultBanner').textContent = 'SUBMITTED_OK';
      if (result.rejected) document.querySelector('.error').textContent = 'Rejected';
    }
  </script>
</body>
</html>"""

    @form_app.post("/FormTest/submit")
    async def post_form(request: Request) -> JSONResponse:
        form = await request.form()
        if form.get("textInput") == "reject":
            return JSONResponse({"ok": False, "rejected": True})
        if form.get("textInput") == "server-error":
            return JSONResponse({"ok": False}, status_code=500)
        single_upload = form.get("singleFile")
        single_name = str(getattr(single_upload, "filename", "")) if single_upload is not None else ""
        single_bytes = b""
        if single_upload is not None and not isinstance(single_upload, str):
            single_bytes = await single_upload.read()
        multi_uploads = form.getlist("multiFiles")
        multi_names = [str(getattr(u, "filename", "")) for u in multi_uploads]
        submissions.append(
            {
                "textInput": str(form.get("textInput") or ""),
                "emailInput": str(form.get("emailInput") or ""),
                "urlInput": str(form.get("urlInput") or ""),
                "telInput": str(form.get("telInput") or ""),
                "searchInput": str(form.get("searchInput") or ""),
                "timeInput": str(form.get("timeInput") or ""),
                "dateTimeInput": str(form.get("dateTimeInput") or ""),
                "monthInput": str(form.get("monthInput") or ""),
                "weekInput": str(form.get("weekInput") or ""),
                "passwordInput": str(form.get("passwordInput") or ""),
                "colorInput": str(form.get("colorInput") or ""),
                "rangeInput": str(form.get("rangeInput") or ""),
                "selectInput": str(form.get("selectInput") or ""),
                "multiSelectInput": str(form.get("multiSelectInput") or "[]"),
                "radioGroup": str(form.get("radioGroup") or ""),
                "check1": str(form.get("check1") or "") == "true",
                "deptCombo": str(form.get("deptCombo") or ""),
                "singleFileName": single_name,
                "singleFileContent": single_bytes.decode("utf-8", errors="ignore"),
                "multiFileNames": multi_names,
            }
        )
        return JSONResponse({"ok": True})

    port = _find_free_port()
    server = uvicorn.Server(uvicorn.Config(form_app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{port}"
        deadline = time.perf_counter() + 6.0
        while time.perf_counter() < deadline:
            try:
                if httpx.get(f"{base_url}/FormTest", timeout=0.5, trust_env=False).status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)

        # Ensure headless mode for deterministic CI execution
        monkeypatch.setenv("BEEBRIDGE_BROWSER_MODE", "headless")
        headers = {"X-API-Key": "prod_test_console_key_2026"}

        # 1. Discover fields via real Playwright (disable external VLM call for deterministic CI)
        disc = isolated_product_console.post(
            "/api/profiles/discover",
            headers=headers,
            json={
                "url": f"{base_url}/FormTest",
                "profile_id": "test-html5-form",
                "display_name": "复杂表单验证靶场",
                "enable_ai_enhance": False,
            },
        )
        assert disc.status_code == 200, disc.text
        prof = disc.json()["profile"]
        fields_by_sel = {f["selector"]: f for f in prof["custom_fields"]}
        assert fields_by_sel["#emailInput"]["field_type"] == "email"
        assert fields_by_sel["#urlInput"]["field_type"] == "url"
        assert fields_by_sel["#telInput"]["field_type"] == "tel"
        assert fields_by_sel["#searchInput"]["field_type"] == "search"
        assert fields_by_sel["#timeInput"]["field_type"] == "time"
        assert fields_by_sel["#dateTimeInput"]["field_type"] == "datetime-local"
        assert fields_by_sel["#monthInput"]["field_type"] == "month"
        assert fields_by_sel["#weekInput"]["field_type"] == "week"
        assert fields_by_sel["#passwordInput"]["field_type"] == "password"
        assert fields_by_sel["#colorInput"]["field_type"] == "color"
        assert fields_by_sel["#rangeInput"]["field_type"] == "range"
        assert fields_by_sel["#selectInput"]["field_type"] == "select"
        assert fields_by_sel["#multiSelectInput"]["field_type"] == "select"
        assert fields_by_sel["#multiSelectInput"]["multiple"] is True
        assert fields_by_sel['input[type="radio"][name="radioGroup"]']["field_type"] == "radio"
        assert len(fields_by_sel['input[type="radio"][name="radioGroup"]']["options"]) == 3
        assert fields_by_sel["#check1"]["field_type"] == "checkbox"
        assert fields_by_sel["#deptCombo"]["field_type"] == "select"
        assert fields_by_sel["#fileInput"]["field_type"] == "file"
        assert fields_by_sel["#fileInput"]["multiple"] is False
        assert fields_by_sel["#fileInput"]["accept"] == ".txt,.pdf"
        assert fields_by_sel["#multiFileInput"]["field_type"] == "file"
        assert fields_by_sel["#multiFileInput"]["multiple"] is True
        assert "#disabledInput" not in fields_by_sel
        assert "#readonlyInput" not in fields_by_sel
        skipped_by_sel = {s["selector"]: s["reason"] for s in prof["skipped_fields"]}
        assert skipped_by_sel.get("#disabledInput") == "disabled"
        assert skipped_by_sel.get("#readonlyInput") == "readonly"

        # Verify POST /api/files/stage multipart staging (single + multiple + filename sanitization)
        stage_single = isolated_product_console.post(
            "/api/files/stage",
            headers=headers,
            files=[("files", ("receipt 01?.txt", b"hello-single-receipt", "text/plain"))],
        )
        assert stage_single.status_code == 200, stage_single.text
        staged_s = stage_single.json()
        assert staged_s["ok"] is True
        assert len(staged_s["paths"]) == 1
        assert Path(staged_s["paths"][0]).is_file()

        stage_multi = isolated_product_console.post(
            "/api/files/stage",
            headers=headers,
            files=[
                ("files", ("attach_a.txt", b"alpha", "text/plain")),
                ("files", ("attach_b.txt", b"bravo", "text/plain")),
            ],
        )
        assert stage_multi.status_code == 200, stage_multi.text
        staged_m = stage_multi.json()
        assert staged_m["ok"] is True
        assert len(staged_m["paths"]) == 2
        assert all(Path(p).is_file() for p in staged_m["paths"])

        # Register discovered profile
        prof.update(reconcile_mode="receipt_text", receipt_selector="#resultBanner", amount_field_key="",
                    write_endpoint_paths=["/FormTest/submit"])
        imp = isolated_product_console.post("/api/profiles/import", headers=headers, json={"profile": prof})
        assert imp.status_code == 200

        key_by_sel = {f["selector"]: f["key"] for f in prof["custom_fields"]}

        # 2. Invalid email/url/color MUST fail with HTTP 422 (ZERO fake POSTED, ZERO backend POSTs!)
        bad_payload = {
            key_by_sel["#textInput"]: "测试文本",
            key_by_sel["#emailInput"]: "213",
            key_by_sel["#urlInput"]: "123",
            key_by_sel["#colorInput"]: "213",
        }
        bad_run = isolated_product_console.post(
            "/api/mcp/trigger",
            headers=headers,
            json={
                "profile_id": "test-html5-form",
                "idempotency_key": "BAD-001",
                "vendor": "Test",
                "amount": 100.0,
                "tax_id": "T1",
                "payload": bad_payload,
            },
        )
        assert bad_run.status_code == 422, bad_run.text
        assert len(submissions) == 0

        # Invalid email/url with valid color -> caught by HTML5 form.checkValidity()
        bad_html5 = {
            key_by_sel["#textInput"]: "测试文本",
            key_by_sel["#emailInput"]: "not-an-email",
            key_by_sel["#urlInput"]: "not-a-url",
            key_by_sel["#colorInput"]: "#2563eb",
        }
        bad_run2 = isolated_product_console.post(
            "/api/mcp/trigger",
            headers=headers,
            json={
                "profile_id": "test-html5-form",
                "idempotency_key": "BAD-002",
                "vendor": "Test",
                "amount": 100.0,
                "tax_id": "T1",
                "payload": bad_html5,
            },
        )
        assert bad_run2.status_code == 422, bad_run2.text
        assert "表单格式校验未通过" in bad_run2.text
        assert len(submissions) == 0

        # 3. Valid input -> real submit, masked password, uploaded files, multi-select, grouped radio
        secret_pwd = "S3cretP@ss_2026_NoLeak!"
        good_payload = {
            key_by_sel["#textInput"]: "蜂桥真实写入测试",
            key_by_sel["#emailInput"]: "ops@example.com",
            key_by_sel["#urlInput"]: "https://example.com/demo",
            key_by_sel["#telInput"]: "13800138000",
            key_by_sel["#searchInput"]: "蜂桥测试",
            key_by_sel["#timeInput"]: "14:30",
            key_by_sel["#dateTimeInput"]: "2026-12-22T14:30",
            key_by_sel["#monthInput"]: "2026-12",
            key_by_sel["#weekInput"]: "2026-W52",
            key_by_sel["#passwordInput"]: secret_pwd,
            key_by_sel["#colorInput"]: "#2563eb",
            key_by_sel["#rangeInput"]: "78",
            key_by_sel["#selectInput"]: "opt2",
            key_by_sel["#multiSelectInput"]: ["m1", "m3"],
            key_by_sel['input[type="radio"][name="radioGroup"]']: "r2",
            key_by_sel["#check1"]: True,
            key_by_sel["#deptCombo"]: "研发部",
            key_by_sel["#fileInput"]: staged_s["paths"][0],
            key_by_sel["#multiFileInput"]: staged_m["paths"],
        }
        good_run = isolated_product_console.post(
            "/api/mcp/trigger",
            headers=headers,
            json={
                "profile_id": "test-html5-form",
                "idempotency_key": "GOOD-001",
                "vendor": "Test",
                "amount": 100.0,
                "tax_id": "T1",
                "payload": good_payload,
            },
        )
        assert good_run.status_code == 200, good_run.text
        assert secret_pwd not in good_run.text, "Plaintext password leaked in trigger response!"
        good_body = good_run.json()
        assert good_body["status"] == "POSTED"
        assert len(good_body["field_readbacks"]) >= 12
        assert all(item["matched"] for item in good_body["field_readbacks"])
        rb_by_sel = {item["selector"]: item for item in good_body["field_readbacks"]}
        assert rb_by_sel["#passwordInput"]["expected"] == "••••••"
        assert rb_by_sel["#passwordInput"]["actual"] == f"•••••• ({len(secret_pwd)} chars)"
        assert rb_by_sel["#fileInput"]["actual"] == staged_s["filenames"][0]
        assert rb_by_sel["#multiFileInput"]["actual"] == ", ".join(staged_m["filenames"])
        assert rb_by_sel["#multiSelectInput"]["actual"] == "m1, m3"
        assert rb_by_sel['input[type="radio"][name="radioGroup"]']["actual"] == "r2"
        assert len(good_body["step_timeline"]) >= 13
        assert len(good_body["screenshot_b64"]) > 2000

        # Verify actual server received the exact values (including password & uploaded files)!
        assert len(submissions) == 1
        sub = submissions[0]
        assert sub["textInput"] == "蜂桥真实写入测试"
        assert sub["emailInput"] == "ops@example.com"
        assert sub["urlInput"] == "https://example.com/demo"
        assert sub["telInput"] == "13800138000"
        assert sub["searchInput"] == "蜂桥测试"
        assert sub["timeInput"] == "14:30"
        assert sub["dateTimeInput"] == "2026-12-22T14:30"
        assert sub["monthInput"] == "2026-12"
        assert sub["weekInput"] == "2026-W52"
        assert sub["passwordInput"] == secret_pwd
        assert sub["colorInput"].lower() == "#2563eb"
        assert sub["rangeInput"] == "78"
        assert sub["selectInput"] == "opt2"
        assert json_loads(sub["multiSelectInput"]) == ["m1", "m3"]
        assert sub["radioGroup"] == "r2"
        assert sub["check1"] is True
        assert sub["deptCombo"] == "研发部"
        assert sub["singleFileName"] == staged_s["filenames"][0]
        assert sub["singleFileContent"] == "hello-single-receipt"
        assert sub["multiFileNames"] == staged_m["filenames"]

        # Verify /api/runs persisted field_readbacks/step_timeline with zero plaintext password leak
        runs_resp = isolated_product_console.get("/api/runs?profile_id=test-html5-form", headers=headers)
        assert secret_pwd not in runs_resp.text, "Plaintext password leaked in /api/runs!"
        runs = runs_resp.json()
        assert runs["count"] >= 1
        latest = runs["items"][0]
        assert latest["status"] == "POSTED"
        assert len(latest["field_readbacks"]) >= 18
        assert len(latest["step_timeline"]) >= 19

        for marker, expected, http, rate in [
            ("reject", "FAILED", 200, 0.0),
            ("server-error", "UNVERIFIED", 500, None),
        ]:
            run = isolated_product_console.post(
                "/api/mcp/trigger", headers=headers,
                json={"profile_id": "test-html5-form", "idempotency_key": marker.upper(),
                      "vendor": "Test", "amount": 100.0, "tax_id": "T1",
                      "payload": {**good_payload, key_by_sel["#textInput"]: marker}},
            )
            assert run.status_code == 200, run.text
            result = run.json()
            assert result["status"] == expected
            assert result["reconciliation_rate"] == rate
            assert result["reconcile_checks"]["response_status"] == http
            assert len(submissions) == 1
            latest = isolated_product_console.get("/api/runs?profile_id=test-html5-form", headers=headers).json()["items"][0]
            assert latest["status"] == expected
            assert latest["reconcile_checks"] == result["reconcile_checks"]
            assert latest["reconciliation_rate"] == rate
            bundle = ops_api.LEDGER.list_bundles()[-1]
            assert bundle.run_id == result["run_id"] and bundle.outcome == expected
            assert bundle.reconciliation_rate == rate and not bundle.twin_verified
            assert ops_api.LEDGER.verify_audit_chain()

        # Verify high-amount HITL suspension also redacts password in interrupts.json
        pend_run = isolated_product_console.post(
            "/api/mcp/trigger",
            headers=headers,
            json={
                "profile_id": "test-html5-form",
                "idempotency_key": "PEND-PWD-001",
                "vendor": "Test",
                "amount": 999999.0,
                "tax_id": "T1",
                "payload": good_payload,
            },
        )
        assert pend_run.status_code == 200, pend_run.text
        assert pend_run.json()["status"] == "PENDING_APPROVAL"
        assert secret_pwd not in pend_run.text
        int_file = ops_api.RUNTIME_DIR / "interrupts.json"
        assert int_file.is_file()
        assert secret_pwd not in int_file.read_text(encoding="utf-8"), "Plaintext password leaked in interrupts.json!"

        # Verify per-profile screenshot isolation in /api/overview?profile_id=...
        ov_hit = isolated_product_console.get("/api/overview?profile_id=test-html5-form", headers=headers).json()
        assert len(ov_hit["latest_prod_screenshot_b64"]) > 200
        ov_other = isolated_product_console.get("/api/overview?profile_id=unrelated-app-xyz", headers=headers).json()
        assert ov_other["latest_prod_screenshot_b64"] == ""
        assert ov_other["latest_twin_som_screenshot_b64"] == ""
    finally:
        server.should_exit = True
        thread.join(timeout=3.0)


def test_desktop_hybrid_uia_merge_and_utilities(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # 1. Hybrid merge adds UIA controls when Win32 finds < 6 controls and deduplicates high-IoU boxes
    class _FakeWin32(Win32DesktopBackend):
        def inspect_controls(self, hwnd: int) -> List[DesktopControlNode]:
            return [
                DesktopControlNode(
                    control_id="1",
                    class_name="Edit",
                    text="",
                    rel_bbox=(0.01, 0.01, 0.20, 0.03),
                    screen_bbox=(10, 10, 210, 40),
                )
            ]

    uia_nodes = [
        # Duplicate of Win32 Edit -> should be filtered by IoU > 0.75
        DesktopControlNode(
            control_id="uia:dup",
            class_name="UIA:Edit",
            text="Duplicate",
            rel_bbox=(0.01, 0.01, 0.20, 0.03),
            screen_bbox=(10, 10, 210, 40),
        ),
        # Distinct modern WPF button -> should be merged
        DesktopControlNode(
            control_id="uia:saveBtn",
            class_name="UIA:Button",
            text="保存设置",
            rel_bbox=(0.30, 0.30, 0.12, 0.04),
            screen_bbox=(300, 300, 420, 340),
        ),
    ]
    from packages.openjiuwen_legacy_mcp import desktop_adapter

    monkeypatch.setattr(desktop_adapter, "is_uia_available", lambda: True)
    monkeypatch.setattr(desktop_adapter, "inspect_uia_controls", lambda hwnd, rect: uia_nodes)

    merged, added = inspect_controls_hybrid(_FakeWin32(), 999, (0, 0, 1000, 1000))
    assert added == 1
    assert len(merged) == 2
    assert any(n.class_name == "UIA:Button" and n.text == "保存设置" for n in merged)

    # 2. Browser detection & launcher port selection & settings default check
    browsers = detect_installed_browsers()
    assert {b["channel"] for b in browsers} == {"msedge", "chrome", "chromium"}
    free_port = pick_local_port(preferred=8190, span=20)
    assert 8190 <= free_port < 65536

    cfg = load_user_settings(tmp_path)
    assert cfg.high_amount_threshold == 50000.0
    assert isinstance(DesktopAutoAgent(skills_root=tmp_path), DesktopAutoAgent)


def test_start_beebridge_bat_crlf_ascii_and_cdp_reopen_url(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    bat_path = repo_root / "Start-BeeBridge.bat"
    assert bat_path.is_file()
    raw_bytes = bat_path.read_bytes()
    assert all(b < 128 for b in raw_bytes), "Start-BeeBridge.bat must contain pure ASCII bytes"
    assert b"\r\n" in raw_bytes, "Start-BeeBridge.bat must use Windows CRLF line endings"
    assert raw_bytes.count(b"\n") == raw_bytes.count(b"\r\n"), "Found bare LF in Start-BeeBridge.bat"
    bat_text = raw_bytes.decode("ascii")
    exit_code_idx = bat_text.index('set "EXIT_CODE=%ERRORLEVEL%"')
    close_paren_idx = bat_text.index(")")
    assert exit_code_idx > close_paren_idx, 'set "EXIT_CODE=%ERRORLEVEL%" must be outside if (...) block'

    from packages.openjiuwen_legacy_mcp import user_settings
    from scripts import launch_beebridge

    spawned_cmds: List[List[str]] = []

    class _FakeProc:
        def poll(self) -> int | None:
            return None

    def _fake_popen(cmd: List[str], **_kwargs: Any) -> _FakeProc:
        spawned_cmds.append(list(cmd))
        return _FakeProc()

    fake_browsers = [
        {
            "channel": "msedge",
            "name": "Microsoft Edge",
            "installed": True,
            "executable_path": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            "supports_cdp": True,
            "recommended": True,
        }
    ]
    monkeypatch.setattr(launch_beebridge, "detect_installed_browsers", lambda: fake_browsers)
    monkeypatch.setattr(launch_beebridge.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(launch_beebridge.time, "sleep", lambda _s: None)

    result_label = launch_beebridge.open_desktop_window("http://127.0.0.1:8100")
    assert "Microsoft Edge" in result_label
    assert len(spawned_cmds) == 1
    assert "--app=http://127.0.0.1:8100" in spawned_cmds[0]
    assert "--new-window" not in spawned_cmds[0]

    spawned_cmds.clear()
    monkeypatch.setattr(user_settings, "detect_installed_browsers", lambda: fake_browsers)
    monkeypatch.setattr(
        user_settings,
        "probe_cdp_endpoint",
        lambda cdp_url, timeout_s=0.4: {
            "connected": True,
            "browser": "Edg/131.0",
            "pages_count": 1,
            "cdp_url": cdp_url,
            "error": "",
        },
    )
    monkeypatch.setattr(user_settings.subprocess, "Popen", _fake_popen)

    res = user_settings.launch_cdp_browser(
        tmp_path,
        channel="msedge",
        port=9222,
        open_url="http://127.0.0.1:9000/FormTest",
    )
    assert res["ok"] is True
    assert len(spawned_cmds) == 1
    assert spawned_cmds[0][0].endswith("msedge.exe")
    assert any(arg.startswith("--user-data-dir=") for arg in spawned_cmds[0])
    assert "http://127.0.0.1:9000/FormTest" in spawned_cmds[0]


def test_settings_env_sync_resident_mode_and_auto_chromium_preference(
    isolated_product_console: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    headers = {"X-API-Key": "prod_test_console_key_2026"}
    # DeepSeek preset defaults to https://api.deepseek.com + deepseek-flash
    ds = LLM_PROVIDER_PRESETS["deepseek"]
    assert ds["llm_base_url"] == "https://api.deepseek.com"
    assert ds["llm_model_name"] == "deepseek-flash"
    assert ds["vlm_base_url"] == "https://api.deepseek.com"
    assert ds["vlm_model_name"] == "deepseek-flash"

    # Empty saved fields overlay from .env vars and report env_synced=True
    monkeypatch.setenv("LLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("LLM_MODEL_NAME", "deepseek-flash")
    monkeypatch.setenv("VLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("VLM_MODEL_NAME", "deepseek-flash")
    get_res = isolated_product_console.get("/api/settings", headers=headers)
    assert get_res.status_code == 200
    body = get_res.json()
    assert body["env_synced"] is True
    assert body["settings"]["llm_base_url"] == "https://api.deepseek.com"
    assert body["settings"]["llm_model_name"] == "deepseek-flash"
    assert body["settings"]["vlm_base_url"] == "https://api.deepseek.com"
    assert body["settings"]["vlm_model_name"] == "deepseek-flash"
    assert isinstance(body["resident_browser_status"], dict)

    # browser_mode="resident" persists cleanly
    upd = isolated_product_console.put("/api/settings", headers=headers, json={"browser_mode": "resident"})
    assert upd.status_code == 200
    assert upd.json()["settings"]["browser_mode"] == "resident"

    # browser_channel="auto" prefers Playwright Chromium (eff_channel="") when installed
    from packages.openjiuwen_legacy_mcp import user_settings

    monkeypatch.setattr(
        user_settings,
        "detect_installed_browsers",
        lambda: [
            {"channel": "msedge", "installed": True, "executable_path": "msedge.exe"},
            {"channel": "chrome", "installed": True, "executable_path": "chrome.exe"},
            {"channel": "chromium", "installed": True, "executable_path": "chromium.exe"},
        ],
    )
    opts = resolve_effective_browser_options(tmp_path)
    assert opts["browser_channel"] == ""


def test_desktop_denoising_ocr_and_vlm_discovery_enhancer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import asyncio
    import io
    import json
    import sys

    from PIL import Image, ImageDraw, ImageFont

    from packages.openjiuwen_legacy_mcp import ai_discovery_enhancer as enhancer
    from packages.openjiuwen_legacy_mcp import desktop_adapter

    # 1. Button style classification & BS_GROUPBOX exclusion & CheckBox/RadioButton typing
    nodes = [
        DesktopControlNode("1", "Button", "Scan Options", (0.10, 0.10, 0.40, 0.40), win_style=0x0007),  # BS_GROUPBOX
        DesktopControlNode("2", "Button", "Hex", (0.15, 0.20, 0.08, 0.04), win_style=0x0003),  # BS_AUTOCHECKBOX
        DesktopControlNode("3", "Button", "Exact Value", (0.15, 0.26, 0.12, 0.04), win_style=0x0009),  # BS_AUTORADIOBUTTON
        DesktopControlNode("4", "Button", "First Scan", (0.15, 0.34, 0.12, 0.05), win_style=0x0000),  # BS_PUSHBUTTON
        DesktopControlNode("5", "Edit", "", (0.28, 0.20, 0.25, 0.04), win_style=0x0080),
        DesktopControlNode("6", "Button", "Disabled Btn", (0.30, 0.34, 0.12, 0.05), enabled=False, win_style=0x0000),
        DesktopControlNode("7", "Static", "Search Value", (0.02, 0.02, 0.12, 0.03)),
    ]

    class _FakeBackend:
        last_disabled_skipped = 2

        def find_window(self, title_regex: str) -> Any:
            return (1234, "Legacy Scanner", (0, 0, 800, 600))

        def capture_window_png(self, hwnd: int) -> Any:
            return (b"", (0, 0, 800, 600))

        def inspect_controls(self, hwnd: int) -> List[DesktopControlNode]:
            return nodes

        def click_relative(self, hwnd: int, rx: float, ry: float) -> None:
            return None

        def set_control_text(self, hwnd: int, rx: float, ry: float, value: str) -> None:
            return None

        def read_control_text(self, hwnd: int, control_name: str, control_id: str = "") -> str:
            return ""

        def inspect_menu_tree(self, hwnd: int) -> Dict[str, int]:
            return {"file > open": 101, "file > -": 102, "help > ---": 103}

    monkeypatch.setattr(desktop_adapter, "is_uia_available", lambda: False)
    prof = inspect_desktop_window_to_profile(
        title_regex="Legacy Scanner",
        backend=_FakeBackend(),
        ocr_words=[{"text": "TargetValue", "rel_bbox": (0.28, 0.16, 0.12, 0.03)}],
    )
    by_name = {c.control_name: c for c in prof.controls}
    assert all(c.class_name != "Static" for c in prof.controls)
    assert "Scan Options" not in by_name
    assert "Disabled Btn" not in by_name
    assert "Search Value" not in by_name
    assert by_name["Hex"].control_type == "CheckBox"
    assert by_name["Exact Value"].control_type == "RadioButton"
    assert by_name["First Scan"].control_type == "Button"
    assert any(c.control_type == "Edit" and "TargetValue" in c.control_name for c in prof.controls)
    assert "file > open" in prof.menu_commands
    assert "file > -" not in prof.menu_commands
    assert "help > ---" not in prof.menu_commands
    assert prof.disabled_controls_skipped == 2

    # 2. Windows WinRT OCR on a synthetic PNG with crisp text
    if sys.platform == "win32":
        img = Image.new("RGB", (420, 120), color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        font: Any = ImageFont.load_default()
        for font_path in (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\segoeui.ttf"):
            if Path(font_path).is_file():
                font = ImageFont.truetype(font_path, 34)
                break
        draw.text((24, 38), "Sample Rate 120", fill=(0, 0, 0), font=font)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        words = extract_ocr_words_from_png(buf.getvalue(), timeout_s=8.0)
        joined = " ".join(w["text"] for w in words).lower()
        assert "sample" in joined or "rate" in joined or "120" in joined, f"Unexpected OCR output: {words}"

    # 3. ai_discovery_enhancer: VLM config resolution, multimodal parsing, and secret-scrubbing fallback
    monkeypatch.setenv("VLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("VLM_MODEL_NAME", "deepseek-flash")
    monkeypatch.setenv("VLM_API_KEY", "sk-vlm-secret-check-778899")
    cfg = resolve_active_vlm_config(runtime_dir=tmp_path)
    assert cfg["endpoint"] == "https://api.deepseek.com/chat/completions"
    assert cfg["model_name"] == "deepseek-flash"

    web_prof = TargetSystemProfile(
        profile_id="vlm-web-test",
        display_name="FormTest",
        base_url="http://127.0.0.1:9000",
        entry_path="/FormTest",
        list_path="/FormTest",
        custom_fields=[
            FormFieldSpec(key="field_1", label="field_1", selector="#u", field_type="text"),
            FormFieldSpec(key="field_2", label="field_2", selector="#p", field_type="password"),
        ],
    )
    desk_prof = DesktopAppProfile(
        profile_id="vlm-desk-test",
        display_name="Legacy App",
        window_title_regex="Legacy",
        controls=[
            DesktopControlSpec(field_key="field_1", control_type="Edit", control_name="field_1", class_name="Edit", rel_bbox=(0.1, 0.1, 0.2, 0.04)),
            DesktopControlSpec(field_key="noise_panel", control_type="Button", control_name="Noise", class_name="Window", rel_bbox=(0.5, 0.5, 0.4, 0.4)),
        ],
    )

    class _FakeVlmClient:
        mode = "ok"
        captured_payload: Dict[str, Any] = {}

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> "_FakeVlmClient":
            return self

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            return None

        async def post(self, url: str, headers: Dict[str, str], json: Dict[str, Any]) -> httpx.Response:
            _FakeVlmClient.captured_payload = dict(json)
            if self.mode == "error":
                raise httpx.ConnectError("upstream failed with sk-vlm-secret-check-778899")
            if "desktop" in str(json["messages"][0]["content"]).lower():
                content = json_mod.dumps(
                    {
                        "controls": [
                            {"index": 0, "keep": True, "field_key": "scan_value", "control_name": "扫描数值", "control_type": "Edit"},
                            {"index": 1, "keep": False},
                        ],
                        "suggestions": ["输入目标数值并点击 First Scan"],
                        "summary": "桌面增强完成",
                    },
                    ensure_ascii=False,
                )
            else:
                content = (
                    "```json\n"
                    + json_mod.dumps(
                        {
                            "display_name": "智能增强表单",
                            "fields": [
                                {"index": 0, "key": "user_account", "label": "用户账号"},
                                {"index": 1, "key": "user_account", "label": "登录密码"},
                            ],
                            "suggestions": ["填写账号密码"],
                            "summary": "Web增强完成",
                        },
                        ensure_ascii=False,
                    )
                    + "\n```"
                )
            return httpx.Response(
                status_code=200,
                json={"choices": [{"message": {"content": content}}]},
                request=httpx.Request("POST", url),
            )

    json_mod = json
    monkeypatch.setattr(enhancer.httpx, "AsyncClient", _FakeVlmClient)

    upd_web, meta_web = asyncio.run(
        enhance_web_profile_with_vlm(web_prof, "aW1hZ2U=", [{"tag": "input", "type": "password", "placeholder": "secret"}], runtime_dir=tmp_path)
    )
    assert meta_web["enhanced"] is True
    assert meta_web["mode"] == "vlm_multimodal"
    assert upd_web.display_name == "智能增强表单"
    assert [f.key for f in upd_web.custom_fields] == ["user_account", "user_account_2"]
    assert upd_web.custom_fields[1].selector == "#p"
    assert upd_web.custom_fields[1].field_type == "password"
    user_parts = _FakeVlmClient.captured_payload["messages"][1]["content"]
    assert any(p.get("type") == "image_url" for p in user_parts)

    upd_desk, meta_desk = asyncio.run(
        enhance_desktop_profile_with_vlm(desk_prof, "aW1hZ2U=", "", runtime_dir=tmp_path)
    )
    assert meta_desk["enhanced"] is True
    assert meta_desk["pruned_count"] == 1
    assert len(upd_desk.controls) == 1
    assert upd_desk.controls[0].field_key == "scan_value"
    assert upd_desk.controls[0].control_name == "扫描数值"

    # Failure MUST scrub API key and fall back gracefully without raising
    _FakeVlmClient.mode = "error"
    fb_web, fb_meta = asyncio.run(
        enhance_web_profile_with_vlm(web_prof, "aW1hZ2U=", [], runtime_dir=tmp_path)
    )
    assert fb_meta["enhanced"] is False
    assert fb_meta["mode"] == "dom_heuristic_fallback"
    assert "sk-vlm-secret-check-778899" not in str(fb_meta)
    assert fb_web.ai_enhancement["enhanced"] is False

    # Hardened JSON parser: trailing comma + truncated mid-array recovery
    trailing_parsed = enhancer._parse_json_object('```json\n{"summary": "ok", "suggestions": ["a",],}\n```')
    assert trailing_parsed["summary"] == "ok"
    assert trailing_parsed["suggestions"] == ["a"]
    trunc_parsed = enhancer._parse_json_object(
        '{"controls":[{"index":0,"keep":true,"field_key":"scan_val","control_name":"数值"},{"index":1,"keep":tr'
    )
    assert trunc_parsed["controls"][0]["field_key"] == "scan_val"

