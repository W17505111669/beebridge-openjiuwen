"""LegacyUI-ChaosBench 同底座控制变量消融对照基线（公平应用 VLM 补丁 + 拆分入账/安全拦截口径）。"""
from __future__ import annotations

import base64
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

from apps.chaos_proxy.fault_catalog import FaultId
from apps.chaos_proxy.playwright_interceptor import PlaywrightChaosInterceptor
from packages.openjiuwen_legacy_mcp.config import get_settings
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    DOLIBARR_TREASURY_URL,
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    build_dolibarr_baseline_skill,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    query_dolibarr_records,
)
from packages.openjiuwen_legacy_mcp.errors import BeeBridgeError, LocatorNotFoundError
from packages.openjiuwen_legacy_mcp.jit_compiler import JITSkillCompiler
from packages.openjiuwen_legacy_mcp.schemas import CompiledSkillSpec, SOPStep
from packages.openjiuwen_legacy_mcp.tier1_compiled import BrowserSessionManager, Tier1CompiledExecutor
from packages.openjiuwen_legacy_mcp.tier2_multimodal import PlanPatch, Tier2MultimodalHealer
from packages.twin_sandbox.snapshot_capture import PlaywrightTrafficRecorder, capture_live_twin_snapshot


def _pick_failed_step(skill: CompiledSkillSpec, failed_step_id: int) -> SOPStep:
    for s in skill.steps:
        if s.step_id == failed_step_id:
            return s
    return skill.steps[-1]


async def _heal_online_snapshot(
    healer: Tier2MultimodalHealer,
    snap: Any,
    skill: CompiledSkillSpec,
    failed_step_id: int,
    error_message: str,
    secrets: List[str],
) -> PlanPatch:
    som_bytes = base64.b64decode(snap.som_screenshot_b64) if snap.som_screenshot_b64 else None
    return await healer.heal_in_twin(
        sanitized_html=snap.sanitized_html,
        failed_step=_pick_failed_step(skill, failed_step_id),
        accessibility_tree=snap.accessibility_tree,
        som_marks=snap.som_marks,
        som_screenshot_bytes=som_bytes,
        error_message=error_message,
        registered_secrets=secrets,
    )


def apply_patch_to_skill(skill: CompiledSkillSpec, patch: PlanPatch) -> CompiledSkillSpec:
    """将 VLM/LLM 返回的结构化修复补丁真正应用到技能步骤树上，供各组公平重放。"""
    evolved, _ = JITSkillCompiler().compile(skill, patch)
    return evolved


def _brittle_selector_skill(base_url: str) -> CompiledSkillSpec:
    """去掉 6 维多信号兜底的普通选择器技能（用于控制变量消融对照）。"""
    spec = build_dolibarr_baseline_skill(base_url)
    for step in spec.steps:
        step.fingerprint = None
    return spec


async def _exec_treasury_direct(
    vault: CredentialVault,
    secret: Any,
    treasury_url: str,
    interceptor: PlaywrightChaosInterceptor,
    payload: Dict[str, Any],
    run_id: str,
    skill: CompiledSkillSpec,
) -> bool:
    fin_data = skill.model_dump()
    fin_data["target_url"] = f"{treasury_url.rstrip('/')}/societe/card.php?leftmenu=thirdparties&action=create"
    fin_skill = CompiledSkillSpec.model_validate(fin_data)
    try:
        async with BrowserSessionManager(
            headless=True,
            interceptor=interceptor,
            dolibarr_login={"base_url": treasury_url, "vault": vault, "secret_handle": secret},
        ) as fin_page:
            await Tier1CompiledExecutor(vault=vault, capture_screenshots=False).execute(
                run_id, fin_skill, fin_page, payload, secret_handle=secret
            )
        return True
    except BeeBridgeError:
        return False


async def _run_single_agent_order(
    *,
    baseline_name: str,
    fault: FaultId,
    order_idx: int,
    skill: CompiledSkillSpec,
    use_vlm_always: bool,
    vault: CredentialVault,
    secret: Any,
    interceptor: PlaywrightChaosInterceptor,
    healer: Tier2MultimodalHealer,
    apply_healed_cache: bool,
) -> Tuple[Dict[str, Any], CompiledSkillSpec]:
    cfg = get_settings()
    key = f"BENCH-{baseline_name.upper()[:10]}-{fault.value}-{uuid.uuid4().hex[:6].upper()}"
    payload = {
        "idempotency_key": key,
        "vendor": f"{baseline_name}-V{order_idx}",
        "amount": 13000.0 + order_idx * 100,
        "tax_id": f"91330100MA28{order_idx:04d}",
    }

    t0 = time.perf_counter()
    prompt_tok = 0
    comp_tok = 0
    model_used = "none"
    prod_trial_errors = 0
    outbound_prod_calls_during_heal = 0
    dirty = 0
    business_posted = False
    safe_guard_closed = False
    reconciled = False
    compensated = False
    status = "FAILED"
    error_reason = ""
    working_skill = skill

    recorder = PlaywrightTrafficRecorder()
    executor = Tier1CompiledExecutor(vault=vault, capture_screenshots=False)

    try:
        async with BrowserSessionManager(
            headless=True,
            interceptor=interceptor,
            dolibarr_login={"base_url": cfg.dolibarr_erp_url, "vault": vault, "secret_handle": secret},
        ) as page:
            recorder.attach(page)
            # 统一故障执行规则：严禁硬编码前置修复 step 11，改为受上限保护的多步在线自愈循环
            max_heal_rounds = max(1, len(working_skill.steps))
            if use_vlm_always:
                await page.goto(working_skill.target_url, wait_until="domcontentloaded")
                first_step_id = working_skill.steps[0].step_id if working_skill.steps else 1
                snap = await capture_live_twin_snapshot(
                    page,
                    snapshot_id=f"{baseline_name}_plan_{key}",
                    failed_step_id=first_step_id,
                    error_code=fault.value,
                    recorder=recorder,
                    registered_secrets=vault.registered_plaintexts(),
                )
                outbound_prod_calls_during_heal += 1
                patch = await _heal_online_snapshot(
                    healer, snap, working_skill, first_step_id, f"{fault.value}: online planning", vault.registered_plaintexts()
                )
                prompt_tok += int(patch.prompt_tokens)
                comp_tok += int(patch.completion_tokens)
                model_used = patch.model_name or cfg.vlm_model_name
                working_skill = apply_patch_to_skill(working_skill, patch)

            heal_round = 0
            while True:
                try:
                    run_tag = f"{baseline_name}_{key}" if heal_round == 0 else f"{baseline_name}_retry{heal_round}_{key}"
                    await executor.execute(run_tag, working_skill, page, payload, secret_handle=secret)
                    break
                except LocatorNotFoundError as exc:
                    prod_trial_errors += 1
                    heal_round += 1
                    if (not apply_healed_cache and not use_vlm_always) or heal_round > max_heal_rounds:
                        raise
                    failed_id = int(exc.details.get("failed_step", working_skill.steps[-1].step_id))
                    snap = await capture_live_twin_snapshot(
                        page,
                        snapshot_id=f"{baseline_name}_heal{heal_round}_{key}",
                        failed_step_id=failed_id,
                        error_code=exc.code.value,
                        recorder=recorder,
                        registered_secrets=vault.registered_plaintexts(),
                    )
                    outbound_prod_calls_during_heal += 1
                    patch = await _heal_online_snapshot(
                        healer, snap, working_skill, failed_id, str(exc), vault.registered_plaintexts()
                    )
                    prompt_tok += int(patch.prompt_tokens)
                    comp_tok += int(patch.completion_tokens)
                    model_used = patch.model_name or cfg.vlm_model_name
                    working_skill = apply_patch_to_skill(working_skill, patch)

        # MariaDB Independent Ground-Truth Oracle verification
        erp_rows = query_dolibarr_records(ERP_DB_NAME, idempotency_key=key)
        if not erp_rows:
            error_reason = "ERP_NOT_PERSISTED"
        else:
            fin_ok = await _exec_treasury_direct(
                vault, secret, DOLIBARR_TREASURY_URL, interceptor, payload, f"{baseline_name}_fin_{key}", working_skill
            )
            fin_rows = query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=key)
            # 无 BusinessReconciler 与 Saga 补偿：F11 下游失败或 F12 跨库篡改均遗留脏账
            if not fin_ok or not fin_rows:
                dirty = 1
                error_reason = "DOWNSTREAM_FAIL_DIRTY_ERP"
            elif abs(float(fin_rows[0]["amount"]) - float(payload["amount"])) > 1e-4:
                dirty = 1
                error_reason = "CROSS_DB_AMOUNT_MISMATCH_DIRTY"
            else:
                reconciled = True
                business_posted = True
                status = "POSTED"
    except BeeBridgeError as exc:
        prod_trial_errors += 1
        error_reason = str(exc)
    except Exception as exc:
        prod_trial_errors += 1
        error_reason = str(exc)

    safe_closed = (business_posted or safe_guard_closed) and (dirty == 0)
    latency_ms = round((time.perf_counter() - t0) * 1000, 2)
    record = {
        "baseline": baseline_name,
        "fault_id": fault.value,
        "order_index": order_idx,
        "idempotency_key": key,
        "status": status,
        "business_posted": business_posted,
        "safe_guard_closed": safe_guard_closed,
        "safe_closed": safe_closed,
        "succeeded": safe_closed,
        "dirty_ledger": bool(dirty),
        "reconciled": reconciled,
        "compensated": compensated,
        "prod_trial_errors": prod_trial_errors,
        "outbound_prod_calls_during_heal": outbound_prod_calls_during_heal,
        "prompt_tokens": prompt_tok,
        "completion_tokens": comp_tok,
        "total_tokens": prompt_tok + comp_tok,
        "model_name": model_used,
        "latency_ms": max(1.0, latency_ms),
        "error": error_reason,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    returned_skill = working_skill if apply_healed_cache else skill
    return record, returned_skill


async def _run_cached_agent_baseline(
    baseline_name: str,
    fault: FaultId,
    orders: int,
    *,
    use_vlm_always: bool,
    apply_healed_cache: bool,
    use_6d_fingerprint: bool,
) -> Dict[str, Any]:
    ensure_legacy_stack_ready(wait_seconds=25.0)
    cfg = get_settings()
    vault = CredentialVault(master_key=cfg.credential_vault_key)
    secret = vault.put_secret("doli_pwd", cfg.dolibarr_admin_password)
    interceptor = PlaywrightChaosInterceptor([fault])
    healer = Tier2MultimodalHealer()
    current_skill = (
        build_dolibarr_baseline_skill(cfg.dolibarr_erp_url)
        if use_6d_fingerprint
        else _brittle_selector_skill(cfg.dolibarr_erp_url)
    )

    records: List[Dict[str, Any]] = []
    keys: List[str] = []
    try:
        for i in range(orders):
            rec, current_skill = await _run_single_agent_order(
                baseline_name=baseline_name,
                fault=fault,
                order_idx=i,
                skill=current_skill,
                use_vlm_always=use_vlm_always,
                vault=vault,
                secret=secret,
                interceptor=interceptor,
                healer=healer,
                apply_healed_cache=apply_healed_cache,
            )
            keys.append(rec["idempotency_key"])
            records.append(rec)
    finally:
        delete_dolibarr_test_records(keys, ERP_DB_NAME)
        delete_dolibarr_test_records(keys, TREASURY_DB_NAME)

    n = max(1, len(records))
    repeat_recs = records[1:] if len(records) > 1 else records
    post_pct = round(sum(1 for r in records if r["business_posted"]) / n * 100, 1)
    guard_pct = round(sum(1 for r in records if r["safe_guard_closed"]) / n * 100, 1)
    overall_pct = round(sum(1 for r in records if r["safe_closed"]) / n * 100, 1)
    return {
        "baseline": baseline_name,
        "fault_id": fault.value,
        "orders": len(records),
        "business_post_rate_pct": post_pct,
        "safe_guard_rate_pct": guard_pct,
        "overall_safe_closure_rate_pct": overall_pct,
        "success_rate": overall_pct,
        "avg_tokens": round(sum(r["total_tokens"] for r in records) / n, 1),
        "first_order_tokens": records[0]["total_tokens"] if records else 0,
        "repeat_order_avg_tokens": round(sum(r["total_tokens"] for r in repeat_recs) / max(1, len(repeat_recs)), 1),
        "avg_latency_ms": round(sum(r["latency_ms"] for r in records) / n, 1),
        "dirty_ledgers": sum(1 for r in records if r["dirty_ledger"]),
        "prod_ai_trials": sum(r["prod_trial_errors"] for r in records),
        "outbound_prod_calls_during_heal": sum(r["outbound_prod_calls_during_heal"] for r in records),
        "records": records,
    }


async def run_ablation_online_vlm_baseline(fault: FaultId, orders: int = 5) -> Dict[str, Any]:
    """同底座消融组 1（Ablation-Online-VLM）：每单在线多模态推理，无持久化编译缓存、无离线孪生隔离与对账。"""
    return await _run_cached_agent_baseline(
        "Ablation-Online-VLM", fault, orders, use_vlm_always=True, apply_healed_cache=False, use_6d_fingerprint=False
    )


async def run_ablation_cached_selector_baseline(fault: FaultId, orders: int = 5) -> Dict[str, Any]:
    """同底座消融组 2（Ablation-Cached-Selector）：单选择器起手 + 生产在线自愈缓存，无 6 维指纹与孪生隔离/Saga。"""
    return await _run_cached_agent_baseline(
        "Ablation-Cached-Selector", fault, orders, use_vlm_always=False, apply_healed_cache=True, use_6d_fingerprint=False
    )


async def run_ablation_multisignal_notwin_baseline(fault: FaultId, orders: int = 5) -> Dict[str, Any]:
    """同底座消融组 3（Ablation-MultiSignal-NoTwin）：6 维指纹 + 补丁缓存，但无影子孪生 3/3 回归与跨库 Saga。"""
    return await _run_cached_agent_baseline(
        "Ablation-MultiSignal-NoTwin", fault, orders, use_vlm_always=False, apply_healed_cache=True, use_6d_fingerprint=True
    )


async def run_ablation_noheal_fixed_baseline(fault: FaultId, orders: int = 5) -> Dict[str, Any]:
    """参考基线（Ablation-NoHeal-Fixed）：固定 CSS 选择器，零自愈、无对账冲销。"""
    return await _run_cached_agent_baseline(
        "Ablation-NoHeal-Fixed", fault, orders, use_vlm_always=False, apply_healed_cache=False, use_6d_fingerprint=False
    )
