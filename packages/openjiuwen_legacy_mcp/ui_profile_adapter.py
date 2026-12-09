"""基于 TargetSystemProfile 驱动的零核心改码通用老系统 UI 适配与 Twin 闭环执行器。"""
from __future__ import annotations

import logging

import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from packages.openjiuwen_legacy_mcp.fault_catalog import FaultId
from packages.openjiuwen_legacy_mcp.playwright_interceptor import PlaywrightChaosInterceptor
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault, VaultHandle
from packages.openjiuwen_legacy_mcp.errors import LocatorNotFoundError
from packages.openjiuwen_legacy_mcp.jit_compiler import JITSkillCompiler, WorkSwarmSkillEvolver
from packages.openjiuwen_legacy_mcp.reconciler import BusinessReconciler
from packages.openjiuwen_legacy_mcp.schemas import (
    CompiledSkillSpec,
    ElementFingerprint,
    SOPStep,
    TargetSystemProfile,
)
from packages.openjiuwen_legacy_mcp.tier1_compiled import (
    BrowserSessionManager,
    Tier1CompiledExecutor,
    managed_playwright_browser,
)
from packages.openjiuwen_legacy_mcp.tier2_multimodal import Tier2MultimodalHealer
from packages.twin_sandbox.snapshot_capture import PlaywrightTrafficRecorder, capture_live_twin_snapshot
from packages.twin_sandbox.twin_runner import ShadowTwinSandbox

logger = logging.getLogger(__name__)


def build_profile_baseline_skill(
    profile: TargetSystemProfile,
    *,
    base_url: Optional[str] = None,
    version: str = "1.0.0",
) -> CompiledSkillSpec:
    """仅依据 TargetSystemProfile 声明生成初始 0-Token Tier-1 确定性 Playwright SOP。"""
    origin = (base_url or profile.base_url).rstrip("/")
    entry_url = f"{origin}{profile.entry_path}"
    alias_map = {
        "idempotency_key": profile.idempotency_field_aliases[0] if profile.idempotency_field_aliases else "idempotency_key",
        "vendor": profile.entity_field_aliases[0] if profile.entity_field_aliases else "vendor",
        "amount": profile.amount_field_aliases[0] if profile.amount_field_aliases else "amount",
        "tax_id": profile.secondary_field_aliases[0] if profile.secondary_field_aliases else "tax_id",
    }
    steps: List[SOPStep] = [
        SOPStep(step_id=1, intent="open_profile_entry", action="goto", selector=entry_url),
    ]
    for logical_key in ("idempotency_key", "vendor", "amount", "tax_id"):
        sel = profile.field_selectors.get(logical_key)
        if not sel:
            continue
        attr_name = alias_map[logical_key]
        steps.append(
            SOPStep(
                step_id=len(steps) + 1,
                intent=f"fill_{logical_key}",
                action="fill",
                selector=sel,
                value_key=logical_key,
                fingerprint=ElementFingerprint(
                    stable_attrs={"name": attr_name},
                    business_intent=f"fill_{logical_key}",
                ),
            )
        )

    submit_sel = profile.submit_button_selector or "button[type='submit'], input[type='submit']"
    submit_id = submit_sel.lstrip("#") if submit_sel.startswith("#") else ""
    submit_attrs: Dict[str, str] = {"type": "submit"}
    if submit_id:
        submit_attrs["id"] = submit_id
    steps.append(
        SOPStep(
            step_id=len(steps) + 1,
            intent="submit_profile_entry",
            action="click",
            selector=submit_sel,
            fingerprint=ElementFingerprint(
                stable_attrs=submit_attrs,
                text_label="提交报销单",
                aria_role="button",
                dom_path="html/body/form/button",
                business_intent="submit_profile_entry",
            ),
        )
    )
    return CompiledSkillSpec(
        skill_id=profile.profile_id,
        version=version,
        target_url=entry_url,
        steps=steps,
        zero_token_ready=True,
    )


async def login_profile_page(
    page: Page,
    profile: TargetSystemProfile,
    base_url: str,
    vault: CredentialVault,
    secret_handle: VaultHandle,
) -> None:
    """按 Profile 声明完成表单登录；密文仅通过 CredentialVault 密文句柄注入。"""
    if not profile.login_path:
        return
    origin = base_url.rstrip("/")
    await page.goto(f"{origin}{profile.login_path}", wait_until="domcontentloaded")
    await page.fill(profile.login_user_selector, profile.login_username)
    await vault.safe_fill_secret(page, profile.login_password_selector, secret_handle)
    async with page.expect_navigation(wait_until="domcontentloaded"):
        await page.click(profile.login_submit_selector)


async def query_profile_records_via_ui(
    profile: TargetSystemProfile,
    base_url: str,
    idempotency_key: str,
    vault: CredentialVault,
    secret_handle: VaultHandle,
    *,
    headless: bool = True,
) -> List[Dict[str, Any]]:
    """纯 UI 浏览器读取台账页表格核对凭单（0 SQL），用于生产态对账。"""
    origin = base_url.rstrip("/")
    async with managed_playwright_browser(headless=headless, viewport={"width": 1280, "height": 860}, kind="live") as (_, _, page):
        await login_profile_page(page, profile, origin, vault, secret_handle)
        list_url = f"{origin}{profile.list_path}?q={idempotency_key}"
        await page.goto(list_url, wait_until="domcontentloaded")
        table_sel = f"#{profile.list_table_id}" if profile.list_table_id else "table"
        await page.wait_for_selector(table_sel, timeout=5000)

        rows = await page.eval_on_selector_all(
            f"{table_sel} tbody tr",
            """(trs) => trs.map(tr => {
                const tds = Array.from(tr.querySelectorAll('td'));
                const link = tr.querySelector('a[href]');
                return {
                    cells: tds.map(td => (td.innerText || '').trim()),
                    href: link ? link.getAttribute('href') : ''
                };
            })""",
        )
        matched: List[Dict[str, Any]] = []
        for r in rows:
            cells = r.get("cells") or []
            if len(cells) < 6:
                continue
            if cells[1] == idempotency_key:
                matched.append(
                    {
                        "id": int(cells[0]) if cells[0].isdigit() else cells[0],
                        "idempotency_key": cells[1],
                        "vendor": cells[2],
                        "amount": float(cells[3].replace(",", "")),
                        "tax_id": cells[4],
                        "status": cells[5],
                        "detail_url": urljoin(origin, r.get("href") or ""),
                    }
                )
        return matched


async def void_profile_record_via_ui(
    profile: TargetSystemProfile,
    base_url: str,
    idempotency_key: str,
    vault: CredentialVault,
    secret_handle: VaultHandle,
    *,
    detail_url: str = "",
    headless: bool = True,
) -> Dict[str, Any]:
    """纯 UI 点击作废按钮关闭异构系统凭单（0 SQL），触发 Saga 补偿。"""
    origin = base_url.rstrip("/")
    async with managed_playwright_browser(headless=headless, viewport={"width": 1280, "height": 860}, kind="live") as (_, _, page):
        await login_profile_page(page, profile, origin, vault, secret_handle)
        target_url = detail_url
        if not target_url:
            await page.goto(f"{origin}{profile.list_path}?q={idempotency_key}", wait_until="domcontentloaded")
            href = await page.eval_on_selector_all(
                f"#{profile.list_table_id} tbody tr",
                """(trs, key) => {
                    for (const tr of trs) {
                        const tds = tr.querySelectorAll('td');
                        if (tds.length >= 2 && (tds[1].innerText || '').trim() === key) {
                            const a = tr.querySelector('a[href]');
                            return a ? a.getAttribute('href') : '';
                        }
                    }
                    return '';
                }""",
                idempotency_key,
            )
            if not href:
                return {"status": "NOT_FOUND", "mode": "ui_playwright", "affected": 0}
            target_url = urljoin(origin, href)

        await page.goto(target_url, wait_until="domcontentloaded")
        void_sel = profile.void_button_selector or "#btn-void-expense"
        if await page.locator(void_sel).count() == 0:
            return {"status": "ALREADY_VOIDED", "mode": "ui_playwright", "affected": 0}

        async with page.expect_navigation(wait_until="domcontentloaded"):
            await page.click(void_sel)

        new_status = "VOIDED"
        if profile.receipt_selector:
            try:
                st_attr = await page.locator(profile.receipt_selector).first.get_attribute("data-status")
                if st_attr:
                    new_status = st_attr.strip()
            except PlaywrightError as _exc:
                logger.debug("Ignored non-fatal exception: %s", _exc)
        return {
            "status": new_status,
            "mode": "ui_playwright",
            "affected": 1,
            "idempotency_key": idempotency_key,
            "detail_url": page.url,
        }


async def execute_profile_order_with_twin(
    profile: TargetSystemProfile,
    payload: Dict[str, Any],
    *,
    vault: CredentialVault,
    secret_handle: VaultHandle,
    skills_root: Path,
    skill: Optional[CompiledSkillSpec] = None,
    base_url: Optional[str] = None,
    chaos_faults: Optional[List[FaultId]] = None,
    headless: bool = True,
    capture_screenshots: bool = True,
    include_screenshot_b64: bool = False,
    on_trace: Optional[Any] = None,
) -> Dict[str, Any]:
    """零核心改码通用闭环执行器：Tier-1 0-Token -> ShadowTwinSandbox 断网自愈 -> JIT 回编译 -> UI 对账。"""
    origin = (base_url or profile.base_url).rstrip("/")
    run_id = f"prof_{uuid.uuid4().hex[:8]}"
    eff_skill = skill or build_profile_baseline_skill(profile, base_url=origin)
    if eff_skill.target_url != f"{origin}{profile.entry_path}":
        eff_skill = eff_skill.model_copy(update={"target_url": f"{origin}{profile.entry_path}"})
    interceptor = PlaywrightChaosInterceptor(chaos_faults) if chaos_faults else None

    trace_shots: List[str] = []

    def _collect_trace(ev: Any) -> None:
        if getattr(ev, "screenshot_b64", None):
            trace_shots.append(str(ev.screenshot_b64))
        if on_trace is not None:
            on_trace(ev)

    executor = Tier1CompiledExecutor(
        vault=vault,
        on_event=_collect_trace,
        capture_screenshots=capture_screenshots,
        include_screenshot_b64=include_screenshot_b64,
    )
    recorder = PlaywrightTrafficRecorder()
    heal_meta: Optional[Dict[str, Any]] = None

    async with BrowserSessionManager(headless=headless, interceptor=interceptor, dolibarr_login=None) as page:
        recorder.attach(page)
        await login_profile_page(page, profile, origin, vault, secret_handle)
        try:
            exec_res = await executor.execute(run_id, eff_skill, page, payload, secret_handle=secret_handle)
        except LocatorNotFoundError as exc:
            failed_step = int(exc.details.get("failed_step", eff_skill.steps[-1].step_id))
            snap = await capture_live_twin_snapshot(
                page,
                snapshot_id=f"twin_{profile.profile_id}_{uuid.uuid4().hex[:6]}",
                failed_step_id=failed_step,
                error_code=exc.code.value,
                recorder=recorder,
                registered_secrets=vault.registered_plaintexts(),
            )
            twin = ShadowTwinSandbox(healer=Tier2MultimodalHealer(), profile=profile)
            patch = await twin.run_offline_healing(snap, eff_skill, registered_secrets=vault.registered_plaintexts())
            evolved_from_ver = eff_skill.version
            evolved, diff_lines = JITSkillCompiler().compile(eff_skill, patch)
            alias_cases = [
                {
                    "idempotency_key": f"TW-{uuid.uuid4().hex[:5]}",
                    "vendor": f"TwinVendor-{n}",
                    "amount": 1200.0 + n * 500,
                    "tax_id": f"CC-{n:02d}",
                }
                for n in range(1, 4)
            ]
            report = await twin.verify_patch_in_twin(snap, evolved, alias_cases)
            if report.passed_count != report.total_count:
                raise RuntimeError(f"Twin verification failed: {report.passed_count}/{report.total_count}")
            evolver = WorkSwarmSkillEvolver(skills_root)
            await evolver.apublish_evolved_skill(evolved, diff_lines, reconciliation_rate=1.0)
            eff_skill = evolved
            heal_meta = {
                "healed": True,
                "evolved_from": evolved.evolved_from or evolved_from_ver,
                "twin_passed": f"{report.passed_count}/{report.total_count}",
                "outbound_prod_calls": report.outbound_prod_calls,
                "verification_report": report.model_dump(),
                "som_marks_count": len(snap.som_marks),
                "som_screenshot_b64": snap.som_screenshot_b64,
                "prompt_tokens": int(patch.prompt_tokens),
                "completion_tokens": int(patch.completion_tokens),
                "total_tokens": int(patch.prompt_tokens + patch.completion_tokens),
                "model_name": str(patch.model_name),
                "diff_lines": diff_lines,
                "snapshot_id": snap.snapshot_id,
                "snapshot_sha256": snap.content_sha256,
                "registered_secrets": vault.registered_plaintexts(),
                "sanitized_html": snap.sanitized_html,
            }
            exec_res = await executor.execute(run_id, eff_skill, page, payload, secret_handle=secret_handle)

        if profile.receipt_selector:
            try:
                await page.locator(profile.receipt_selector).first.wait_for(state="visible", timeout=3500)
            except PlaywrightError as _exc:
                logger.debug("Ignored non-fatal exception: %s", _exc)
        detail_url = page.url
        if include_screenshot_b64:
            _, final_shot_b64 = await executor._screenshot_digest(page, encode_b64=True)
            if final_shot_b64:
                trace_shots.append(final_shot_b64)

    ui_rows = await query_profile_records_via_ui(
        profile,
        origin,
        str(payload["idempotency_key"]),
        vault,
        secret_handle,
        headless=headless,
    )
    reconciler = BusinessReconciler()
    recon_rate, checks = reconciler.reconcile(payload, ui_rows, None)
    return {
        "status": "POSTED",
        "run_id": run_id,
        "skill": eff_skill,
        "skill_version": eff_skill.version,
        "evolved_from": heal_meta["evolved_from"] if heal_meta else (eff_skill.evolved_from or ""),
        "healed": heal_meta is not None,
        "token_used": heal_meta["total_tokens"] if heal_meta else 0,
        "prompt_tokens": heal_meta["prompt_tokens"] if heal_meta else 0,
        "completion_tokens": heal_meta["completion_tokens"] if heal_meta else 0,
        "model_name": heal_meta["model_name"] if heal_meta else "tier1-zero-token",
        "twin_passed": heal_meta["twin_passed"] if heal_meta else "N/A",
        "outbound_prod_calls": heal_meta["outbound_prod_calls"] if heal_meta else 0,
        "verification_report": heal_meta["verification_report"] if heal_meta else {},
        "diff_lines": heal_meta["diff_lines"] if heal_meta else [],
        "som_screenshot_b64": heal_meta["som_screenshot_b64"] if heal_meta else "",
        "prod_screenshot_b64": trace_shots[-1] if trace_shots else "",
        "heal_meta": heal_meta,
        "reconciliation_rate": recon_rate,
        "reconcile_checks": checks,
        "ui_rows": ui_rows,
        "detail_url": detail_url,
        "latency_ms": exec_res.get("latency_ms", 0.0),
    }
