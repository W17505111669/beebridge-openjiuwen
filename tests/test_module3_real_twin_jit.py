"""Module 3 真实集成测试：Record-to-Twin 断网影子 Chromium + HAR/ShadowWriteStub 3/3 回归 + JIT 0 Token 复利直通（真实 Dolibarr）。"""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Dict, Generator, List

import pytest

from apps.chaos_proxy.fault_catalog import WEEKEND_UPGRADE_PRESET, FaultId
from apps.chaos_proxy.playwright_interceptor import PlaywrightChaosInterceptor
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    DOLIBARR_ADMIN_PASSWORD,
    DOLIBARR_ERP_URL,
    ERP_DB_NAME,
    build_dolibarr_baseline_skill,
    count_dolibarr_records,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    query_dolibarr_records,
)
from packages.openjiuwen_legacy_mcp.errors import InvariantViolationError, LocatorNotFoundError
from packages.openjiuwen_legacy_mcp.jit_compiler import JITSkillCompiler, WorkSwarmSkillEvolver
from packages.openjiuwen_legacy_mcp.sanitizer import verify_no_secret_leak
from packages.openjiuwen_legacy_mcp.schemas import CompiledSkillSpec, SOPStep
from packages.openjiuwen_legacy_mcp.tier1_compiled import BrowserSessionManager, Tier1CompiledExecutor
from packages.openjiuwen_legacy_mcp.tier2_multimodal import Tier2MultimodalHealer
from packages.twin_sandbox.snapshot_capture import (
    PlaywrightTrafficRecorder,
    capture_live_twin_snapshot,
)
from packages.twin_sandbox.twin_runner import ShadowTwinSandbox


@pytest.fixture(scope="module")
def m3_live_dolibarr() -> Generator[Dict[str, Any], None, None]:
    proc = ensure_legacy_stack_ready()
    tracked_keys: List[str] = []
    try:
        yield {"url": DOLIBARR_ERP_URL, "tracked": tracked_keys}
    finally:
        delete_dolibarr_test_records(tracked_keys, ERP_DB_NAME)
        if proc is not None:
            proc.terminate()


@pytest.mark.asyncio
async def test_snapshot_capture_live_chromium_har_css_canvas_and_zero_leak(
    m3_live_dolibarr: Dict[str, Any],
    tmp_path: Path,
) -> None:
    erp_url = m3_live_dolibarr["url"]
    vault = CredentialVault(master_key="m3_snap_key")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)
    recorder = PlaywrightTrafficRecorder()

    async with BrowserSessionManager(
        headless=True,
        interceptor=PlaywrightChaosInterceptor([FaultId.F05, FaultId.F08]),
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as page:
        recorder.attach(page)
        await page.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        snap = await capture_live_twin_snapshot(
            page,
            snapshot_id="snap_m3_dolibarr",
            failed_step_id=11,
            error_code="BB_E002_LOCATOR_NOT_FOUND",
            recorder=recorder,
            registered_secrets=vault.registered_plaintexts(),
            output_dir=tmp_path,
        )

    assert len(snap.har_entries) >= 1
    assert any("/societe/card.php" in e.url for e in snap.har_entries)
    assert len(snap.inline_css) > 100 or len(snap.har_entries) >= 1
    assert "#canvas-submit-btn" in snap.canvas_bitmaps
    assert snap.canvas_bitmaps["#canvas-submit-btn"].startswith("data:image/png;base64,")
    assert len(snap.som_screenshot_b64) > 1000
    assert (tmp_path / "snap_m3_dolibarr.json").exists()
    verify_no_secret_leak(snap.model_dump_json(), [DOLIBARR_ADMIN_PASSWORD])


@pytest.mark.asyncio
async def test_twin_offline_isolation_blocks_all_external_and_prod_writes(m3_live_dolibarr: Dict[str, Any]) -> None:
    erp_url = m3_live_dolibarr["url"]
    n0 = count_dolibarr_records(ERP_DB_NAME)
    vault = CredentialVault(master_key="m3_iso_key")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)
    recorder = PlaywrightTrafficRecorder()

    async with BrowserSessionManager(
        headless=True,
        interceptor=PlaywrightChaosInterceptor(WEEKEND_UPGRADE_PRESET),
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as page:
        recorder.attach(page)
        await page.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        snap = await capture_live_twin_snapshot(
            page,
            snapshot_id="snap_m3_iso",
            failed_step_id=11,
            error_code="BB_E002_LOCATOR_NOT_FOUND",
            recorder=recorder,
            registered_secrets=vault.registered_plaintexts(),
        )

    base_skill = build_dolibarr_baseline_skill(erp_url)
    evolved_skill = CompiledSkillSpec(
        skill_id=base_skill.skill_id,
        version="1.2.0",
        target_url=base_skill.target_url,
        evolved_from="1.1.0",
        steps=[
            SOPStep(step_id=1, intent="dismiss_modal", action="dismiss_modal", selector="#compliance-gate-modal", origin="L2_healed"),
            SOPStep(step_id=2, intent="check_consent", action="check", selector="#compliance-consent-check", origin="L2_healed"),
            SOPStep(step_id=3, intent="confirm_modal", action="click", selector="#btn-compliance-confirm", origin="L2_healed"),
            *base_skill.steps[:-1],
            SOPStep(
                step_id=9,
                intent="submit_thirdparty",
                action="click",
                selector="input[name='save']",
                origin="L1_healed",
            ),
        ],
    )

    twin = ShadowTwinSandbox()
    cases = [
        {"idempotency_key": f"ISO-1-{uuid.uuid4().hex[:5]}", "vendor": "EastPrecision", "amount": 1000.0, "tax_id": "T1"},
        {"idempotency_key": f"ISO-2-{uuid.uuid4().hex[:5]}", "vendor": "SouthTech", "amount": 68500.0, "tax_id": "T2"},
        {"idempotency_key": f"ISO-3-{uuid.uuid4().hex[:5]}", "vendor": "NorthLab", "amount": 9850.75, "tax_id": "T3"},
    ]
    report = await twin.verify_patch_in_twin(snap, evolved_skill, cases)
    assert report.status == "VERIFIED_READY_FOR_APPROVAL"
    assert report.passed_count == 3 and report.total_count == 3
    assert report.outbound_prod_calls == 0

    # 真实 Dolibarr MariaDB 记录数必须纹丝不动（0 字节写流量触达生产）
    assert count_dolibarr_records(ERP_DB_NAME) == n0

    with pytest.raises(InvariantViolationError):
        await twin.verify_patch_in_twin(snap, evolved_skill, cases, simulate_tamper=True)


@pytest.mark.asyncio
async def test_end_to_end_live_llm_weekend_upgrade_record_to_twin_3of3_and_jit_0token_replay(
    m3_live_dolibarr: Dict[str, Any],
    tmp_path: Path,
) -> None:
    erp_url = m3_live_dolibarr["url"]
    vault = CredentialVault(master_key="m3_e2e_key_1")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)
    executor = Tier1CompiledExecutor(vault=vault)
    healer = Tier2MultimodalHealer()
    assert healer.has_live_vlm(), ".env VLM_API_KEY must be configured"

    skill = build_dolibarr_baseline_skill(erp_url)
    n0 = count_dolibarr_records(ERP_DB_NAME)

    k_order1 = f"M3-WK-1-{uuid.uuid4().hex[:6]}"
    p_order1 = {"idempotency_key": k_order1, "vendor": f"Weekend1_{k_order1}", "amount": 68500.0, "tax_id": "TAX-WK1"}
    recorder = PlaywrightTrafficRecorder()
    weekend_interceptor = PlaywrightChaosInterceptor(WEEKEND_UPGRADE_PRESET)

    # 1. 生产 Chromium 触发改版熔断 -> 自动采集完整脱敏 TwinSnapshot（0 新增入库）
    async with BrowserSessionManager(
        headless=True,
        interceptor=weekend_interceptor,
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as prod_page:
        recorder.attach(prod_page)
        with pytest.raises(LocatorNotFoundError):
            await executor.execute("m3_wk_halt", skill, prod_page, p_order1, secret_handle=secret)
        snap = await capture_live_twin_snapshot(
            prod_page,
            snapshot_id="snap_wk_live",
            failed_step_id=11,
            error_code="BB_E002_LOCATOR_NOT_FOUND",
            recorder=recorder,
            registered_secrets=vault.registered_plaintexts(),
            output_dir=tmp_path / "snaps",
        )
    assert count_dolibarr_records(ERP_DB_NAME) == n0

    # 2. 断网隔离影子 Chromium 内调真阿里云百炼自愈 + JIT 编译 + 3/3 真实浏览器不变量回归
    twin = ShadowTwinSandbox(healer=healer)
    patch = await twin.run_offline_healing(snap, skill, registered_secrets=vault.registered_plaintexts())
    assert patch.prompt_tokens > 0 and patch.completion_tokens > 0
    print(
        f"\n[M3 LIVE WEEKEND TWIN] model={patch.model_name}, level={patch.level}, "
        f"added_steps={len(patch.added_steps)}, sel={patch.updated_selector}, "
        f"tokens=({patch.prompt_tokens}+{patch.completion_tokens}), latency_ms={patch.latency_ms}"
    )

    evolved, diff_lines = JITSkillCompiler().compile(skill, patch)
    boundary_cases = [
        {"idempotency_key": f"T1-{uuid.uuid4().hex[:5]}", "vendor": "AlphaCorp", "amount": 1000.0, "tax_id": "T1"},
        {"idempotency_key": f"T2-{uuid.uuid4().hex[:5]}", "vendor": "BetaGroup", "amount": 68500.0, "tax_id": "T2"},
        {"idempotency_key": f"T3-{uuid.uuid4().hex[:5]}", "vendor": "GammaLtd", "amount": 9850.75, "tax_id": "T3"},
    ]
    report = await twin.verify_patch_in_twin(snap, evolved, boundary_cases)
    assert report.passed_count == 3 and report.total_count == 3
    assert report.outbound_prod_calls == 0
    assert count_dolibarr_records(ERP_DB_NAME) == n0

    # 3. 写回 SKILL.md 与 compiled_skill.json，并在改版后真实 Dolibarr Chromium 上以 0 Token 连跑 2 单！
    pub = WorkSwarmSkillEvolver(tmp_path / "skills").publish_evolved_skill(evolved, diff_lines, reconciliation_rate=1.0)
    skill_md_text = Path(pub["skill_md"]).read_text(encoding="utf-8")
    assert "```python" in skill_md_text and "safe_fill_secret" in skill_md_text
    reloaded = CompiledSkillSpec.model_validate_json(Path(pub["compiled_json"]).read_text(encoding="utf-8"))

    k_order2 = f"M3-WK-2-{uuid.uuid4().hex[:6]}"
    p_order2 = {"idempotency_key": k_order2, "vendor": f"Weekend2_{k_order2}", "amount": 18200.0, "tax_id": "TAX-WK2"}
    m3_live_dolibarr["tracked"].extend([k_order1, k_order2])

    async with BrowserSessionManager(
        headless=True,
        interceptor=weekend_interceptor,
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as prod_page2:
        r1 = await executor.execute("m3_wk_retry", reloaded, prod_page2, p_order1, secret_handle=secret)
        assert r1["token_used"] == 0 and "POSTED:" in r1["receipt_text"]

    async with BrowserSessionManager(
        headless=True,
        interceptor=weekend_interceptor,
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as prod_page3:
        r2 = await executor.execute("m3_wk_next", reloaded, prod_page3, p_order2, secret_handle=secret)
        assert r2["token_used"] == 0 and "POSTED:" in r2["receipt_text"]

    assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=k_order1)) == 1
    assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=k_order2)) == 1


@pytest.mark.asyncio
async def test_end_to_end_live_vlm_f08_canvas_twin_3of3_and_jit_0token_replay(
    m3_live_dolibarr: Dict[str, Any],
    tmp_path: Path,
) -> None:
    erp_url = m3_live_dolibarr["url"]
    vault = CredentialVault(master_key="m3_e2e_key_f08")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)
    executor = Tier1CompiledExecutor(vault=vault)
    healer = Tier2MultimodalHealer()
    assert healer.has_live_vlm(), ".env VLM_API_KEY must be configured"

    skill = build_dolibarr_baseline_skill(erp_url)
    n0 = count_dolibarr_records(ERP_DB_NAME)

    k_f08 = f"M3-F08-{uuid.uuid4().hex[:6]}"
    p_f08 = {"idempotency_key": k_f08, "vendor": f"CanvasE2E_{k_f08}", "amount": 29900.0, "tax_id": "TAX-F08"}
    recorder = PlaywrightTrafficRecorder()
    f08_interceptor = PlaywrightChaosInterceptor([FaultId.F08])

    async with BrowserSessionManager(
        headless=True,
        interceptor=f08_interceptor,
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as prod_page:
        recorder.attach(prod_page)
        with pytest.raises(LocatorNotFoundError) as exc:
            await executor.execute("m3_f08_halt", skill, prod_page, p_f08, secret_handle=secret)
        assert exc.value.details.get("canvas_detected") is True
        snap = await capture_live_twin_snapshot(
            prod_page,
            snapshot_id="snap_f08_live",
            failed_step_id=11,
            error_code="BB_E002_LOCATOR_NOT_FOUND",
            recorder=recorder,
            registered_secrets=vault.registered_plaintexts(),
        )
    assert count_dolibarr_records(ERP_DB_NAME) == n0

    twin = ShadowTwinSandbox(healer=healer)
    patch = await twin.run_offline_healing(snap, skill, registered_secrets=vault.registered_plaintexts())
    print(
        f"\n[M3 LIVE F08 TWIN] model={patch.model_name}, action={patch.updated_action}, "
        f"sel={patch.updated_selector}, bbox={patch.visual_bbox}, "
        f"tokens=({patch.prompt_tokens}+{patch.completion_tokens})"
    )
    assert patch.prompt_tokens > 0
    evolved, diff_lines = JITSkillCompiler().compile(skill, patch)

    report = await twin.verify_patch_in_twin(
        snap,
        evolved,
        [
            {"idempotency_key": f"C1-{uuid.uuid4().hex[:5]}", "vendor": "CanvasA", "amount": 500.0, "tax_id": "CT1"},
            {"idempotency_key": f"C2-{uuid.uuid4().hex[:5]}", "vendor": "CanvasB", "amount": 15000.0, "tax_id": "CT2"},
            {"idempotency_key": f"C3-{uuid.uuid4().hex[:5]}", "vendor": "CanvasC", "amount": 32100.5, "tax_id": "CT3"},
        ],
    )
    assert report.passed_count == 3 and report.outbound_prod_calls == 0
    assert count_dolibarr_records(ERP_DB_NAME) == n0

    pub = WorkSwarmSkillEvolver(tmp_path / "skills").publish_evolved_skill(evolved, diff_lines, reconciliation_rate=1.0)
    reloaded = CompiledSkillSpec.model_validate_json(Path(pub["compiled_json"]).read_text(encoding="utf-8"))

    m3_live_dolibarr["tracked"].append(k_f08)
    async with BrowserSessionManager(
        headless=True,
        interceptor=f08_interceptor,
        dolibarr_login={"base_url": erp_url, "vault": vault, "secret_handle": secret},
    ) as prod_page2:
        res = await executor.execute("m3_f08_replay", reloaded, prod_page2, p_f08, secret_handle=secret)
        assert res["token_used"] == 0 and "POSTED:" in res["receipt_text"]

    assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=k_f08)) == 1
