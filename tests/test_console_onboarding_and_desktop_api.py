"""离线+API 回归测试：新 React SPA 托管、Web URL 自动发现、Vault 凭据隔离、桌面窗口枚举与统一 HITL 审批。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi.testclient import TestClient
import pytest

from apps.ops_console.backend import api as ops_api
from apps.ops_console.backend.routers import desktop as desktop_router
from apps.ops_console.backend.routers import profiles as profiles_router
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger, ExternalMemoryStore
from packages.openjiuwen_legacy_mcp.desktop_auto_agent import AutoDesktopRunResult
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer
from packages.openjiuwen_legacy_mcp.schemas import DesktopAppProfile, DesktopControlSpec, FormFieldSpec, TargetSystemProfile


@pytest.fixture()
def isolated_console(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("BEEBRIDGE_LOCAL_NO_AUTH", "false")
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "false")
    monkeypatch.setenv("OPS_CONSOLE_API_KEY", "test_console_key_2026")
    monkeypatch.setenv("OPS_APPROVER_API_KEY", "test_approver_key_2026")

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


def test_new_react_spa_root_and_assets_served(isolated_console: TestClient) -> None:
    r = isolated_console.get("/")
    assert r.status_code == 200
    assert '<div id="root"></div>' in r.text
    assert "/assets/" in r.text


def test_web_discover_ssrf_blocked_and_custom_profile_crud_and_vault(
    isolated_console: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"X-API-Key": "test_console_key_2026"}

    # 1. SSRF URLs must be rejected with HTTP 422 before launching Playwright
    bad = isolated_console.post(
        "/api/profiles/discover",
        headers=headers,
        json={"url": "file:///etc/passwd"},
    )
    assert bad.status_code == 422

    bad_meta = isolated_console.post(
        "/api/profiles/discover",
        headers=headers,
        json={"url": "http://169.254.169.254/latest/meta-data"},
    )
    assert bad_meta.status_code == 422

    # 2. Mocked Playwright web discovery returns custom_fields + preview screenshot
    async def _fake_discover(url: str, **_kwargs: Any) -> Any:
        prof = TargetSystemProfile(
            profile_id="oa-leave-portal",
            display_name="Internal OA Leave Portal",
            base_url="http://127.0.0.1:9001",
            entry_path="/leave/apply",
            write_endpoint_paths=["/leave/submit"],
            list_path="/leave/list",
            submit_button_selector="#btn-apply",
            reconcile_mode="none",
            custom_fields=[
                FormFieldSpec(key="employee_name", label="员工姓名", selector="#emp_name", field_type="text", required=True),
                FormFieldSpec(key="days", label="请假天数", selector="#days", field_type="number", required=True),
            ],
        )
        return prof, [{"tag": "input", "name": "emp_name", "css_selector": "#emp_name"}], "iVBORw0KGgoAAAANSUhEUg=="

    monkeypatch.setattr(profiles_router, "discover_profile_with_preview", _fake_discover)

    disc = isolated_console.post(
        "/api/profiles/discover",
        headers=headers,
        json={"url": "http://127.0.0.1:9001/leave/apply", "display_name": "OA Leave"},
    )
    assert disc.status_code == 200
    body = disc.json()
    assert body["status"] == "DISCOVERED"
    assert body["screenshot_b64"].startswith("iVBOR")
    assert len(body["profile"]["custom_fields"]) == 2
    assert "employee_name" in body["mcp_tool_schema"]["inputSchema"]["properties"]

    # 3. Import custom profile & store encrypted credentials into Fernet Vault
    imp = isolated_console.post(
        "/api/profiles/import",
        headers=headers,
        json={"profile": body["profile"]},
    )
    assert imp.status_code == 200
    assert imp.json()["status"] == "REGISTERED"

    secret_pwd = "MySuperSecretOA#2026!"
    cred = isolated_console.post(
        "/api/profiles/oa-leave-portal/credentials",
        headers=headers,
        json={"username": "alice", "password": secret_pwd},
    )
    assert cred.status_code == 200
    cred_body = cred.json()
    assert cred_body["configured"] is True
    assert secret_pwd not in str(cred_body)
    assert cred_body["vault_ref"] == "{{VAULT:oa-leave-portal_pwd}}"

    vault_file = ops_api.RUNTIME_DIR / "vault.enc.json"
    assert vault_file.exists()
    assert secret_pwd not in vault_file.read_text(encoding="utf-8")

    # 4. Live ledger for custom profile returns run_history mode (never MariaDB fallback)
    led = isolated_console.get("/api/ledger/live?profile_id=oa-leave-portal", headers=headers)
    assert led.status_code == 200
    assert led.json()["mode"] == "run_history"

    # 5. Built-in demo profile is protected from deletion; custom profile can be deleted
    del_builtin = isolated_console.delete("/api/profiles/dolibarr-erp-sync", headers=headers)
    assert del_builtin.status_code == 400

    del_custom = isolated_console.delete("/api/profiles/oa-leave-portal", headers=headers)
    assert del_custom.status_code == 200
    assert del_custom.json()["status"] == "DELETED"


def test_desktop_windows_discover_save_and_hitl_approval_resume(
    isolated_console: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    op_headers = {"X-API-Key": "test_console_key_2026"}
    approver_headers = {"X-API-Key": "test_approver_key_2026"}

    monkeypatch.setattr(
        desktop_router,
        "list_visible_desktop_windows",
        lambda: [
            {
                "hwnd": 1001,
                "title": "Demo CAD 2002",
                "class_name": "ThunderRT6FormDC",
                "pid": 4242,
                "process_name": "democad.exe",
                "rect": [0, 0, 1024, 768],
                "suggested_regex": ".*Demo\\ CAD\\ 2002.*",
            }
        ],
    )
    wins = isolated_console.get("/api/desktop/windows", headers=op_headers)
    assert wins.status_code == 200
    assert wins.json()["count"] == 1
    assert wins.json()["windows"][0]["process_name"] == "democad.exe"

    # Save custom desktop profile & delete it later
    d_prof = DesktopAppProfile(
        profile_id="demo-cad-2002",
        display_name="Demo CAD 2002",
        window_title_regex=".*Demo CAD 2002.*",
        executable_name="democad.exe",
        controls=[
            DesktopControlSpec(field_key="sample_rate", control_type="Edit", control_name="Sample Rate", class_name="Edit", action="set_text"),
        ],
        menu_commands={"Options > Run": 201},
    )
    saved = isolated_console.post(
        "/api/desktop/profiles/save",
        headers=op_headers,
        json={"profile": d_prof.model_dump()},
    )
    assert saved.status_code == 200
    assert saved.json()["mcp_tool_schema"]["tool_name"] == "desktop.demo_cad_2002.auto_run"

    # Keep approval, reservation, permit consumption and audit real. Only the CAD surface is synthetic.
    from test_desktop_hold import Window, desktop
    from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode
    from packages.openjiuwen_legacy_mcp import operation_store as store

    call_log: list[Dict[str, Any]] = []
    key = ("local", "desktop:demo-cad-2002", "EXECUTE", "000007")
    db = ops_api.RUNTIME_DIR / "web_requests.db"

    class CadWindow(Window):
        def find_window(self, title_regex):
            return 1001, "Demo CAD 2002", (0, 0, 320, 200)

        def inspect_controls(self, hwnd):
            return [
                DesktopControlNode("1", "Static", "sample_rate", (.05, .20, .18, .07)),
                DesktopControlNode("2", "Edit", self.vendor, (.25, .20, .35, .07)),
                DesktopControlNode("3", "Button", "Run Simulation", (.45, .75, .18, .08)),
            ]

        def inspect_menu_tree(self, hwnd):
            return {}

        def click_relative(self, hwnd, rx, ry):
            assert store.inspect_operation(db, key)["state"] == "SENDING"
            super().click_relative(hwnd, rx, ry)

    window = CadWindow()
    window.vendor = ""

    class OfflineCadAgent(desktop.DesktopAutoAgent):
        def __init__(self, **kwargs):
            super().__init__(backend=window, **kwargs)

        async def auto_run(self, **kwargs: Any) -> AutoDesktopRunResult:
            call_log.append(kwargs)
            return await super().auto_run(**kwargs)

    def observe(*args):
        return desktop.desktop_outcome.Observation(labels=frozenset({"Saved"} if window.saved else set()))

    monkeypatch.setattr(desktop, "extract_ocr_words_from_png", lambda *_: [])
    monkeypatch.setattr(desktop.desktop_outcome, "observe", observe)
    monkeypatch.setattr(desktop_router, "DesktopAutoAgent", OfflineCadAgent)
    monkeypatch.setattr(desktop, "DesktopAutoAgent", OfflineCadAgent)

    run_res = isolated_console.post(
        "/api/desktop/auto-run",
        headers=op_headers,
        json={
            "title_regex": ".*Demo CAD 2002.*",
            "profile_id": "demo-cad-2002",
            "goal": "Run Simulation",
            "params": {"sample_rate": 25000000, "business_ref": "000007"},
        },
    )
    assert run_res.status_code == 200
    run_body = run_res.json()
    assert run_body["status"] == "PENDING_APPROVAL"
    assert run_body["run_id"] and run_body["action_id"]
    assert store.inspect_operation(db, key)["state"] == "PENDING_APPROVAL"
    assert not window.saved and window.vendor == ""
    interrupt_id = run_body["interrupt_id"]
    assert interrupt_id.startswith("INT-")
    assert ops_api.CHECKPOINTER.get(interrupt_id).idempotency_key == "000007"

    # Maker-Checker blocks operator from approving own desktop HITL interrupt
    forbidden = isolated_console.post(
        f"/api/approvals/{interrupt_id}/resume",
        headers=op_headers,
        json={"decision": "APPROVE", "approver_id": "op_self"},
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["detail"]["error_code"] == "MAKER_CHECKER_FORBIDDEN"
    assert ops_api.CHECKPOINTER.get(interrupt_id).status == "PENDING"
    assert store.inspect_operation(db, key)["state"] == "PENDING_APPROVAL"
    assert len(call_log) == 1 and window.vendor == "" and not window.saved

    # Independent approver approves & automatically resumes desktop agent with approved=True
    approved = isolated_console.post(
        f"/api/approvals/{interrupt_id}/resume",
        headers=approver_headers,
        json={"decision": "APPROVE", "approver_id": "lead_approver"},
    )
    assert approved.status_code == 200
    assert approved.json()["execution_result"]["status"] == "COMPLETED"
    completed = approved.json()["execution_result"]
    assert window.saved == [("click", "25000000")]
    assert completed["action_id"] != run_body["action_id"]
    assert completed["run_id"] != run_body["run_id"]
    assert store.inspect_operation(db, key)["state"] == "VERIFIED"
    assert ops_api.LEDGER.verify_audit_chain()
    bundle, = ops_api.LEDGER.list_bundles()
    assert completed["audit_sha256"] == bundle.bundle_sha256 and bundle.bundle_sha256.startswith("sha256:")
    assert bundle.run_id == completed["run_id"] and bundle.evidence_v2["action_id"] == completed["action_id"]
    assert len(call_log) == 2
    assert call_log[1]["approved"] is True

    # Run history contains desktop runs
    runs = isolated_console.get("/api/runs?profile_id=demo-cad-2002", headers=op_headers)
    assert runs.status_code == 200
    assert runs.json()["count"] == 1
    latest = runs.json()["items"][0]
    assert (latest["run_id"], latest["root_run_id"], latest["decision"]) == (
        completed["run_id"], run_body["run_id"], "APPROVED",
    )
    events = isolated_console.get("/api/runs?profile_id=demo-cad-2002&history=events", headers=op_headers)
    assert [r["status"] for r in events.json()["items"]] == ["COMPLETED", "PENDING_APPROVAL"]
    assert all(r["interrupt_id"] == interrupt_id for r in events.json()["items"])
    duplicate = isolated_console.post(f"/api/approvals/{interrupt_id}/resume", headers=approver_headers,
                                      json={"decision": "APPROVE"})
    assert duplicate.status_code == 409
    assert len(call_log) == 2

    # Delete custom desktop profile cleanly
    deleted = isolated_console.delete("/api/desktop/profiles/demo-cad-2002", headers=op_headers)
    assert deleted.status_code == 200


def test_web_profile_generator_filters_disabled_readonly_file_and_extracts_select_options() -> None:
    from packages.openjiuwen_legacy_mcp.profile_generator import build_profile_from_dom_info
    from packages.openjiuwen_legacy_mcp.ui_profile_adapter import build_profile_baseline_skill

    dom = {
        "title": "表单测试",
        "forms": [{"id": "testForm", "name": "", "action": "/FormTest", "method": "POST"}],
        "elements": [
            {"tag": "input", "type": "text", "id": "textInput", "name": "textInput", "css_selector": "#textInput", "label_text": "普通文本"},
            {"tag": "select", "type": "select", "id": "selectInput", "name": "selectInput", "css_selector": "#selectInput", "label_text": "下拉选择", "options": ["opt1", "opt2"]},
            {"tag": "input", "type": "radio", "id": "radio1", "name": "radioGroup", "css_selector": "#radio1", "label_text": "单选1"},
            {"tag": "input", "type": "checkbox", "id": "check1", "name": "check1", "css_selector": "#check1", "label_text": "多选1"},
            {"tag": "input", "type": "file", "id": "fileInput", "name": "fileInput", "css_selector": "#fileInput", "label_text": "文件上传"},
            {"tag": "input", "type": "text", "id": "disabledInput", "name": "disabledInput", "css_selector": "#disabledInput", "label_text": "禁用", "disabled": True},
            {"tag": "input", "type": "text", "id": "readonlyInput", "name": "readonlyInput", "css_selector": "#readonlyInput", "label_text": "只读", "readonly": True},
            {"tag": "button", "type": "submit", "id": "btnSubmit", "name": "", "css_selector": "#btnSubmit", "text": "提交表单"},
        ],
    }
    prof = build_profile_from_dom_info(target_url="http://127.0.0.1:9999/FormTest", dom_info=dom)
    keys = {f.key for f in prof.custom_fields}
    assert "textinput" in keys
    assert "selectinput" in keys
    assert "check1" in keys
    assert "fileinput" in keys
    assert "disabledinput" not in keys
    assert "readonlyinput" not in keys
    file_field = next(f for f in prof.custom_fields if f.key == "fileinput")
    assert file_field.field_type == "file"
    sel_field = next(f for f in prof.custom_fields if f.key == "selectinput")
    assert sel_field.field_type == "select"
    assert sel_field.options == ["opt1", "opt2"]
    assert prof.submit_button_label == "提交表单"

    skill = build_profile_baseline_skill(prof)
    actions_by_key = {s.value_key: s.action for s in skill.steps if s.value_key}
    assert actions_by_key["selectinput"] == "select"
    assert actions_by_key["check1"] == "check"
    assert actions_by_key["fileinput"] == "upload_file"
    assert actions_by_key["textinput"] == "fill"


def test_desktop_container_filtering_som_denoising_and_no_match_prevents_blind_click(
    tmp_path: Path,
) -> None:
    import asyncio
    import io
    from PIL import Image

    from packages.openjiuwen_legacy_mcp.desktop_adapter import (
        DesktopControlNode,
        inspect_desktop_window_to_profile,
        render_som_overlay,
    )
    from packages.openjiuwen_legacy_mcp.desktop_auto_agent import DesktopAutoAgent

    img = Image.new("RGB", (800, 600), color=(240, 240, 240))
    # Draw a blue icon in lower right that previously triggered blind GDI canvas clicks
    for x in range(600, 700):
        for y in range(420, 470):
            img.putpixel((x, y), (10, 90, 220))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png_bytes = buf.getvalue()

    class _MockWinBackend:
        def __init__(self) -> None:
            self.clicks: list[tuple[float, float]] = []

        def find_window(self, title_regex: str) -> tuple[int, str, tuple[int, int, int, int]]:
            return (777, "Cheat Engine", (0, 0, 800, 600))

        def capture_window_png(self, hwnd: int) -> tuple[bytes, tuple[int, int, int, int]]:
            return png_bytes, (0, 0, 800, 600)

        def inspect_controls(self, hwnd: int) -> list[DesktopControlNode]:
            return [
                DesktopControlNode("1", "Window", "", (0.01, 0.05, 0.96, 0.90)),
                DesktopControlNode("2", "msctls_progress32", "", (0.16, 0.10, 0.70, 0.03)),
                DesktopControlNode("3", "SysHeader32", "", (0.02, 0.16, 0.35, 0.03)),
                DesktopControlNode("4", "Edit", "", (0.48, 0.23, 0.30, 0.04)),
                DesktopControlNode("5", "Static", "Value:", (0.40, 0.23, 0.07, 0.04)),
                DesktopControlNode("6", "Button", "First Scan", (0.45, 0.18, 0.12, 0.04)),
            ]

        def inspect_menu_tree(self, hwnd: int) -> dict[str, int]:
            return {"File > Open Process": 106, "Edit > Settings": 124}

        def click_relative(self, hwnd: int, rx: float, ry: float) -> None:
            self.clicks.append((rx, ry))

        def set_control_text(self, hwnd: int, rx: float, ry: float, value: str) -> None:
            return None

        def read_control_text(self, hwnd: int, control_name: str, control_id: str = "") -> str:
            return ""

    be = _MockWinBackend()
    prof = inspect_desktop_window_to_profile(".*Cheat Engine.*", profile_id="cheatengine-i386", backend=be)
    assert prof.profile_id == "cheatengine-i386"
    classes = {c.class_name for c in prof.controls}
    assert "Window" not in classes
    assert "msctls_progress32" not in classes
    assert "SysHeader32" not in classes
    assert "Edit" in classes

    _, marks = render_som_overlay(png_bytes, be.inspect_controls(777))
    mark_classes = {m["class_name"] for m in marks}
    assert "Window" not in mark_classes

    # Unmatched gibberish goal must return NO_MATCH with ZERO blind clicks and preserved profile_id
    agent = DesktopAutoAgent(backend=be, skills_root=tmp_path / "skills", audit_ledger=AuditLedger(tmp_path / "audit.json"))  # type: ignore[arg-type]
    agent._window_pid = lambda _hwnd: 0  # type: ignore[method-assign]
    agent._visible_windows_for_pid = lambda _pid: []  # type: ignore[method-assign]
    res = asyncio.run(
        agent.auto_run(
            title_regex=".*Cheat Engine.*",
            profile_id="cheatengine-i386",
            goal="wqe",
            params={},
        )
    )
    assert res.status == "NO_MATCH"
    assert res.profile_id == "cheatengine-i386"
    assert be.clicks == []


def test_tutorial_status_and_dolibarr_unavailable_returns_503_not_500(
    isolated_console: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps.ops_console.backend import execution_service as svc

    headers = {"X-API-Key": "test_console_key_2026"}
    monkeypatch.setattr(
        svc,
        "check_tutorial_sandboxes_status",
        lambda: {
            "expense_portal": {"available": True, "url": "http://127.0.0.1:8104", "auto_startable": True},
            "dolibarr": {"available": False, "url": "http://127.0.0.1:8101", "requires_docker": True},
        },
    )
    st = isolated_console.get("/api/tutorial/status", headers=headers)
    assert st.status_code == 200
    assert st.json()["expense_portal"]["available"] is True
    assert st.json()["dolibarr"]["requires_docker"] is True

    # Dolibarr unavailable must map cleanly to HTTP 503 INFRA_UNAVAILABLE (not 500)
    class _FailingOrch:
        async def execute_order(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("Dolibarr/MariaDB stack failed to become ready in time via command: wsl.exe")

    monkeypatch.setattr(svc, "_build_swarm_orchestrator", lambda: _FailingOrch())
    r503 = isolated_console.post(
        "/api/mcp/trigger",
        headers=headers,
        json={"profile_id": "dolibarr-erp-sync", "vendor": "Test", "amount": 100.0,
              "idempotency_key": "SIM-OFFLINE-503", "tax_id": "TEST"},
    )
    assert r503.status_code == 503
    assert r503.json()["detail"]["error_code"] == "INFRA_UNAVAILABLE"

