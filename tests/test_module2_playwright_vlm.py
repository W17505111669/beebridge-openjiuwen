"""Module 2 真实集成测试：真实 Dolibarr 异步 Playwright 执行器 + SoM 视觉标注 + 真实阿里云百炼 LLM/VLM 多模态自愈。"""
from __future__ import annotations

import json
import socket
import threading
import time
import uuid
from typing import Any, Dict, Generator, List

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request

from apps.chaos_proxy.fault_catalog import FaultId
from apps.chaos_proxy.playwright_interceptor import PlaywrightChaosInterceptor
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
from packages.openjiuwen_legacy_mcp.errors import (
    AmbiguityHaltError,
    ConfigurationError,
    HighRiskApprovalRequiredError,
    LocatorNotFoundError,
)
from packages.openjiuwen_legacy_mcp.jit_compiler import JITSkillCompiler
from packages.openjiuwen_legacy_mcp.schemas import ElementFingerprint, SOPStep
from packages.openjiuwen_legacy_mcp.som_annotator import annotate_page_with_som, extract_sanitized_a11y_tree
from packages.openjiuwen_legacy_mcp.tier1_compiled import (
    BrowserSessionManager,
    Tier0ProtocolExecutor,
    Tier1CompiledExecutor,
)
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
def m2_live_dolibarr() -> Generator[Dict[str, Any], None, None]:
    proc = ensure_legacy_stack_ready()
    tracked_keys: List[str] = []
    try:
        yield {"url": DOLIBARR_ERP_URL, "tracked": tracked_keys}
    finally:
        delete_dolibarr_test_records(tracked_keys, ERP_DB_NAME)
        if proc is not None:
            proc.terminate()


@pytest.mark.asyncio
async def test_tier1_real_chromium_hot_path_zero_token_and_screenshots(m2_live_dolibarr: Dict[str, Any]) -> None:
    erp_url = m2_live_dolibarr["url"]
    vault = CredentialVault(master_key="m2_key_1")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)
    events = []
    executor = Tier1CompiledExecutor(vault=vault, on_event=events.append)
    skill = build_dolibarr_baseline_skill(erp_url)
    key = f"M2-HOT-{uuid.uuid4().hex[:6]}"
    m2_live_dolibarr["tracked"].append(key)

    async with BrowserSessionManager(
        headless=True,
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as page:
        res = await executor.execute(
            run_id="m2_hot_1",
            skill=skill,
            page=page,
            payload={"idempotency_key": key, "vendor": f"HotVendor_{key}", "amount": 11800.0, "tax_id": "TAX01"},
            secret_handle=secret,
        )

    assert res["token_used"] == 0
    assert res["trace_count"] == 6
    assert len(res["screenshots_sha256"]) == 12
    assert len(set(res["screenshots_sha256"])) >= 2
    assert all(e.token_used == 0 for e in events)
    rows = query_dolibarr_records(ERP_DB_NAME, idempotency_key=key)
    assert len(rows) == 1 and rows[0]["amount"] == pytest.approx(11800.0)

    t0 = await Tier0ProtocolExecutor().aexecute_query(f"{erp_url}/index.php")
    assert t0["token_used"] == 0


@pytest.mark.asyncio
async def test_tier1_real_chromium_f01_f02_6d_disambiguation_and_f04_iframe(m2_live_dolibarr: Dict[str, Any]) -> None:
    erp_url = m2_live_dolibarr["url"]
    vault = CredentialVault(master_key="m2_key_2")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)
    executor = Tier1CompiledExecutor(vault=vault)
    skill = build_dolibarr_baseline_skill(erp_url)

    # F01 + F02: ID 全改写 + 同义文案替换 -> 六维指纹 0 Token 自动消解提交
    k1 = f"M2-F012-{uuid.uuid4().hex[:6]}"
    m2_live_dolibarr["tracked"].append(k1)
    async with BrowserSessionManager(
        headless=True,
        interceptor=PlaywrightChaosInterceptor([FaultId.F01, FaultId.F02]),
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as page:
        res1 = await executor.execute(
            run_id="m2_f01_f02",
            skill=skill,
            page=page,
            payload={"idempotency_key": k1, "vendor": f"Disambig_{k1}", "amount": 13500.0, "tax_id": "TAX12"},
            secret_handle=secret,
        )
    assert res1["token_used"] == 0
    assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=k1)) == 1

    # F04: 嵌套 iframe 包裹 -> 自动跨 Frame 定位并 0 Token 提交落库
    k2 = f"M2-F04-{uuid.uuid4().hex[:6]}"
    m2_live_dolibarr["tracked"].append(k2)
    async with BrowserSessionManager(
        headless=True,
        interceptor=PlaywrightChaosInterceptor([FaultId.F04]),
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as page:
        res2 = await executor.execute(
            run_id="m2_f04",
            skill=skill,
            page=page,
            payload={"idempotency_key": k2, "vendor": f"Iframe_{k2}", "amount": 14600.0, "tax_id": "TAX04"},
            secret_handle=secret,
        )
        assert len(page.frames) >= 2
    assert res2["token_used"] == 0
    assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=k2)) == 1


@pytest.mark.asyncio
async def test_tier1_real_chromium_f07_ambiguity_halt_zero_clicks(m2_live_dolibarr: Dict[str, Any]) -> None:
    erp_url = m2_live_dolibarr["url"]
    vault = CredentialVault(master_key="m2_key_3")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)
    executor = Tier1CompiledExecutor(vault=vault)

    # 弱稳定属性指纹遇到 F02+F07 双相似按钮 -> 余量 < 0.12 立即熔断，严禁在生产页面点击！
    ambig_fp = ElementFingerprint(
        text_label="Save",
        aria_role="button",
        dom_path="div/form",
        stable_attrs={"type": "submit"},
    )
    skill = build_dolibarr_baseline_skill(erp_url)
    skill.steps[-1].fingerprint = ambig_fp
    key = f"M2-F07-{uuid.uuid4().hex[:6]}"

    async with BrowserSessionManager(
        headless=True,
        interceptor=PlaywrightChaosInterceptor([FaultId.F02, FaultId.F07]),
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as page:
        with pytest.raises(AmbiguityHaltError) as exc_info:
            await executor.execute(
                run_id="m2_f07",
                skill=skill,
                page=page,
                payload={"idempotency_key": key, "vendor": f"Halt_{key}", "amount": 25000.0, "tax_id": "TAX07"},
                secret_handle=secret,
            )
        assert exc_info.value.details["uniqueness_margin"] < 0.12

    assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=key)) == 0, "Ambiguity halt must click 0 times"


@pytest.mark.asyncio
async def test_tier1_real_chromium_f05_modal_f08_canvas_and_f10_captcha_halts(m2_live_dolibarr: Dict[str, Any]) -> None:
    erp_url = m2_live_dolibarr["url"]
    vault = CredentialVault(master_key="m2_key_4")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)
    executor = Tier1CompiledExecutor(vault=vault)
    skill = build_dolibarr_baseline_skill(erp_url)

    # F05: 阻断弹窗熔断
    async with BrowserSessionManager(
        headless=True,
        interceptor=PlaywrightChaosInterceptor([FaultId.F05]),
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as page:
        with pytest.raises(LocatorNotFoundError) as exc5:
            await executor.execute(
                run_id="m2_f05_halt",
                skill=skill,
                page=page,
                payload={"idempotency_key": f"M2-F05-{uuid.uuid4().hex[:6]}", "vendor": "A", "amount": 100.0, "tax_id": "T"},
                secret_handle=secret,
            )
        assert exc5.value.details.get("fault") == "F05"

    # F08: Canvas 图形按钮 -> 基线熔断（标记 canvas_detected），演进为 click_canvas 后 0 Token 点击入库！
    k8 = f"M2-F08-{uuid.uuid4().hex[:6]}"
    m2_live_dolibarr["tracked"].append(k8)
    async with BrowserSessionManager(
        headless=True,
        interceptor=PlaywrightChaosInterceptor([FaultId.F08]),
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as page:
        with pytest.raises(LocatorNotFoundError) as exc8:
            await executor.execute(
                run_id="m2_f08_halt",
                skill=skill,
                page=page,
                payload={"idempotency_key": k8, "vendor": f"Canvas_{k8}", "amount": 19900.0, "tax_id": "TAX08"},
                secret_handle=secret,
            )
        assert exc8.value.details.get("canvas_detected") is True

        canvas_skill = skill.model_copy(deep=True)
        canvas_skill.version = "1.2.0"
        canvas_skill.steps[-1] = SOPStep(
            step_id=11,
            intent="submit_thirdparty_canvas",
            action="click_canvas",
            selector="#canvas-submit-btn",
            visual_bbox=(10.0, 5.0, 160.0, 30.0),
            origin="L1_healed",
        )
        res8 = await executor.execute(
            run_id="m2_f08_healed",
            skill=canvas_skill,
            page=page,
            payload={"idempotency_key": k8, "vendor": f"Canvas_{k8}", "amount": 19900.0, "tax_id": "TAX08"},
            secret_handle=secret,
        )
        assert res8["token_used"] == 0
        assert "POSTED:" in res8["receipt_text"]
    assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=k8)) == 1

    # F10: 图形验证码触发 human_session 审批挂起
    async with BrowserSessionManager(
        headless=True,
        interceptor=PlaywrightChaosInterceptor([FaultId.F10]),
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as page:
        with pytest.raises(HighRiskApprovalRequiredError) as exc10:
            await executor.execute(
                run_id="m2_f10_halt",
                skill=skill,
                page=page,
                payload={"idempotency_key": f"M2-F10-{uuid.uuid4().hex[:6]}", "vendor": "A", "amount": 100.0, "tax_id": "T"},
                secret_handle=secret,
            )
        assert exc10.value.details.get("fault") == "F10"


@pytest.mark.asyncio
async def test_som_annotator_real_chromium_overlay_and_cleanup(m2_live_dolibarr: Dict[str, Any]) -> None:
    erp_url = m2_live_dolibarr["url"]
    vault = CredentialVault(master_key="m2_som_key")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)

    async with BrowserSessionManager(
        headless=True,
        interceptor=PlaywrightChaosInterceptor([FaultId.F05, FaultId.F08]),
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as page:
        await page.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        som_png, som_marks = await annotate_page_with_som(page, registered_secrets=vault.registered_plaintexts())
        a11y = await extract_sanitized_a11y_tree(page, registered_secrets=vault.registered_plaintexts())

        assert som_png.startswith(b"\x89PNG")
        assert len(som_png) > 5000
        assert any(m["is_canvas"] and m["selector"] == "#canvas-submit-btn" for m in som_marks)
        assert any(m["selector"] == "#compliance-consent-check" for m in som_marks)
        assert all(len(m["bbox"]) == 4 and m["bbox"][2] > 0 and m["bbox"][3] > 0 for m in som_marks)
        assert await page.locator("#__beebridge_som_layer__").count() == 0
        assert any(n["id"] == "canvas-submit-btn" for n in a11y)


@pytest.mark.asyncio
async def test_tier2_real_http_vlm_som_patch_retry_and_missing_key_error(m2_live_dolibarr: Dict[str, Any]) -> None:
    erp_url = m2_live_dolibarr["url"]
    unconfigured = Tier2MultimodalHealer(llm_base_url="", llm_api_key="", vlm_base_url="", vlm_api_key="")
    step11 = SOPStep(step_id=11, intent="submit_thirdparty", action="click", selector="input[name='save']")
    with pytest.raises(ConfigurationError):
        await unconfigured.heal_in_twin(sanitized_html="<form></form>", failed_step=step11)

    received_requests: List[Dict[str, Any]] = []
    call_idx = {"n": 0}
    stub_app = FastAPI()

    @stub_app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @stub_app.post("/v1/chat/completions")
    async def chat_completions(req: Request) -> dict:
        body = await req.json()
        received_requests.append(body)
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            return {
                "model": "qwen3-vl-plus",
                "choices": [{"message": {"content": "NOT_JSON_RETRY_ME"}}],
                "usage": {"prompt_tokens": 900, "completion_tokens": 20},
            }
        patch_json = {
            "patch_id": "patch_f08_canvas",
            "level": "L1_locator",
            "added_steps": [],
            "updated_selector": "#canvas-submit-btn",
            "updated_action": "click_canvas",
            "visual_bbox": [10.0, 5.0, 160.0, 30.0],
            "updated_fingerprint": {
                "stable_attrs": {"data-chaos-fault": "F08"},
                "text_label": "Create third party",
                "aria_role": "canvas",
                "business_intent": "submit_thirdparty",
            },
            "reasoning": "通过 SoM 截图识别到 #canvas-submit-btn 绘制按钮热区",
        }
        return {
            "model": "qwen3-vl-plus",
            "choices": [{"message": {"content": f"```json\n{json.dumps(patch_json, ensure_ascii=False)}\n```"}}],
            "usage": {"prompt_tokens": 1100, "completion_tokens": 140},
        }

    vault = CredentialVault(master_key="m2_stub_vlm")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)
    srv = _LiveServer(stub_app)
    srv.start()
    try:
        async with BrowserSessionManager(
            headless=True,
            interceptor=PlaywrightChaosInterceptor([FaultId.F08]),
            dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
        ) as page:
            await page.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
            raw_html = await page.content()
            a11y = await extract_sanitized_a11y_tree(page, vault.registered_plaintexts())
            som_png, som_marks = await annotate_page_with_som(page, registered_secrets=vault.registered_plaintexts())

        healer = Tier2MultimodalHealer(
            llm_base_url=f"{srv.url}/v1",
            llm_api_key="local-key",
            llm_model="qwen-plus",
            vlm_base_url=f"{srv.url}/v1",
            vlm_api_key="local-key",
            vlm_model="qwen3-vl-plus",
        )
        patch = await healer.heal_in_twin(
            sanitized_html=raw_html,
            failed_step=step11,
            accessibility_tree=a11y,
            som_marks=som_marks,
            som_screenshot_bytes=som_png,
            error_message="Canvas button F08 detected",
            max_retries=1,
        )
        assert patch.level == "L1_locator"
        assert patch.updated_action == "click_canvas"
        assert patch.updated_selector == "#canvas-submit-btn"
        assert patch.prompt_tokens == 2000
        assert patch.completion_tokens == 160
        assert len(received_requests) == 2
        user_msg = received_requests[1]["messages"][1]["content"]
        assert isinstance(user_msg, list)
        img_part = next(p for p in user_msg if p["type"] == "image_url")
        assert img_part["image_url"]["url"].startswith("data:image/png;base64,iVBOR")
    finally:
        srv.stop()


@pytest.mark.asyncio
async def test_tier2_live_configured_env_endpoint(m2_live_dolibarr: Dict[str, Any]) -> None:
    erp_url = m2_live_dolibarr["url"]
    healer = Tier2MultimodalHealer()
    assert healer.has_live_llm(), ".env LLM_API_KEY must be configured"

    vault = CredentialVault(master_key="m2_live_f05")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)

    async with BrowserSessionManager(
        headless=True,
        interceptor=PlaywrightChaosInterceptor([FaultId.F05]),
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as page:
        await page.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        raw_html = await page.content()
        a11y = await extract_sanitized_a11y_tree(page, vault.registered_plaintexts())
        som_png, som_marks = await annotate_page_with_som(page, registered_secrets=vault.registered_plaintexts())

    step11 = build_dolibarr_baseline_skill(erp_url).steps[-1]
    patch = await healer.heal_in_twin(
        sanitized_html=raw_html,
        failed_step=step11,
        accessibility_tree=a11y,
        som_marks=som_marks,
        som_screenshot_bytes=som_png if healer.has_live_vlm() else None,
        error_message="Unexpected F05 compliance modal blocking flow",
        registered_secrets=vault.registered_plaintexts(),
    )
    print(
        f"[LIVE MODEL DOLIBARR F05] model={patch.model_name}, level={patch.level}, "
        f"added_steps={[s.selector for s in patch.added_steps]}, "
        f"prompt_tokens={patch.prompt_tokens}, completion_tokens={patch.completion_tokens}, latency_ms={patch.latency_ms}"
    )
    assert patch.prompt_tokens > 0
    assert patch.completion_tokens > 0


@pytest.mark.asyncio
async def test_tier2_live_vlm_f08_canvas_som_penetration(m2_live_dolibarr: Dict[str, Any]) -> None:
    erp_url = m2_live_dolibarr["url"]
    vault = CredentialVault(master_key="m2_live_vlm_key")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)
    executor = Tier1CompiledExecutor(vault=vault)
    healer = Tier2MultimodalHealer()
    assert healer.has_live_vlm(), ".env VLM_API_KEY must be configured"
    skill = build_dolibarr_baseline_skill(erp_url)
    k_live = f"M2-LIVE-F08-{uuid.uuid4().hex[:6]}"
    m2_live_dolibarr["tracked"].append(k_live)

    async with BrowserSessionManager(
        headless=True,
        interceptor=PlaywrightChaosInterceptor([FaultId.F08]),
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as page:
        await page.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        raw_html = await page.content()
        a11y = await extract_sanitized_a11y_tree(page, vault.registered_plaintexts())
        som_png, som_marks = await annotate_page_with_som(page, registered_secrets=vault.registered_plaintexts())

        step11 = skill.steps[-1]
        patch = await healer.heal_in_twin(
            sanitized_html=raw_html,
            failed_step=step11,
            accessibility_tree=a11y,
            som_marks=som_marks,
            som_screenshot_bytes=som_png,
            error_message="F08 Canvas submit button replaced input[name='save']",
            registered_secrets=vault.registered_plaintexts(),
        )
        print(
            f"[LIVE VLM DOLIBARR F08] model={patch.model_name}, level={patch.level}, action={patch.updated_action}, "
            f"selector={patch.updated_selector}, bbox={patch.visual_bbox}, "
            f"prompt_tokens={patch.prompt_tokens}, completion_tokens={patch.completion_tokens}, "
            f"latency_ms={patch.latency_ms}"
        )
        assert patch.prompt_tokens > 0
        assert patch.completion_tokens > 0
        assert "canvas" in patch.updated_selector.lower() or patch.updated_action == "click_canvas"

        evolved, _ = JITSkillCompiler().compile(skill, patch)
        res = await executor.execute(
            run_id="m2_live_f08_replay",
            skill=evolved,
            page=page,
            payload={"idempotency_key": k_live, "vendor": f"LiveCanvas_{k_live}", "amount": 28800.0, "tax_id": "TAXLIVE"},
            secret_handle=secret,
        )
        assert res["token_used"] == 0
        assert "POSTED:" in res["receipt_text"]

    assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=k_live)) == 1
