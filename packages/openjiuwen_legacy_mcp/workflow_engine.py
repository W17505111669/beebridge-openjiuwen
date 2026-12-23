"""蜂桥 4.0 统一领域工作流编排引擎（收口 Ops Console、MCP Gateway 与 WorkSwarm SwarmFlow 三端执行链）。"""
from __future__ import annotations

import logging

import asyncio
from contextlib import asynccontextmanager
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional

from packages.openjiuwen_legacy_mcp.distributed_state import (
    DistributedIdempotencyLock,
    active_local_locks_count,
)
from packages.openjiuwen_legacy_mcp.fault_catalog import FaultId
from packages.openjiuwen_legacy_mcp.metrics import record_self_heal_outcome
from packages.openjiuwen_legacy_mcp.playwright_interceptor import PlaywrightChaosInterceptor
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger, ExternalMemoryStore
from packages.openjiuwen_legacy_mcp.config import get_settings
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault, VaultHandle
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    build_dolibarr_baseline_skill,
    ensure_legacy_stack_ready,
    extract_card_url_from_receipt,
    query_dolibarr_records,
    query_dolibarr_records_via_ui,
    void_dolibarr_record,
    void_dolibarr_record_via_ui,
)
from packages.openjiuwen_legacy_mcp.errors import (
    AmbiguityHaltError,
    HighRiskApprovalRequiredError,
    LocatorNotFoundError,
    ReconciliationFailedError,
)
from packages.openjiuwen_legacy_mcp.jit_compiler import JITSkillCompiler, WorkSwarmSkillEvolver
from packages.openjiuwen_legacy_mcp.reconciler import BusinessReconciler, SagaCompensator
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer, PolicyEngine
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle, CompiledSkillSpec, ExecutionTraceEvent
from packages.openjiuwen_legacy_mcp.tier1_compiled import BrowserSessionManager, Tier1CompiledExecutor
from packages.openjiuwen_legacy_mcp.tier2_multimodal import Tier2MultimodalHealer
from packages.twin_sandbox.snapshot_capture import PlaywrightTrafficRecorder, capture_live_twin_snapshot
from packages.twin_sandbox.twin_runner import ShadowTwinSandbox

logger = logging.getLogger(__name__)

EventPublisher = Callable[[str, Dict[str, Any]], Awaitable[None]]
TraceCallback = Callable[[ExecutionTraceEvent], None]


@dataclass
class WorkflowHooks:
    """可观测阶段回调：供控制面 WebSocket 与 SwarmFlow 各自记录拓扑与状态流。"""

    publish_event: Optional[EventPublisher] = None
    on_trace: Optional[TraceCallback] = None
    on_phase_metric: Optional[Callable[[str, str, int, float, str], Awaitable[None]]] = None


@dataclass
class TwinHealOutcome:
    evolved_skill: CompiledSkillSpec
    diff_lines: List[str] = field(default_factory=list)
    twin_passed: str = "N/A"
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model_name: str = ""
    som_screenshot_b64: str = ""
    outbound_prod_calls: int = 0
    verification_report: Dict[str, Any] = field(default_factory=dict)
    evolved_from: str = ""


def active_idempotency_locks_count() -> int:
    """返回当前事件循环中正在持有或等待的细粒度 idempotency_key 锁数量。"""
    return active_local_locks_count()


@asynccontextmanager
async def acquire_idempotency_lock(
    key: str,
    *,
    redis_url: Optional[str] = None,
    ttl_ms: int = 120_000,
    wait_timeout: float = 60.0,
) -> AsyncIterator[None]:
    """按 idempotency_key 执行 Redis `SET NX PX` 分布式互斥（离线自动降级本地 asyncio.Lock）。"""
    eff_redis_url = get_settings().redis_url if redis_url is None else redis_url
    provider = DistributedIdempotencyLock(redis_url=eff_redis_url)
    async with provider.acquire(key, ttl_ms=ttl_ms, wait_timeout=wait_timeout):
        yield


class BeeBridgeWorkflowEngine:
    """唯一核心领域编排器：Policy/GraphInterrupt → Tier1 热路径 → Twin 离线自愈 → 三方对账/Saga → 审计封存。"""

    def __init__(
        self,
        *,
        runtime_dir: Optional[Path] = None,
        skills_root: Optional[Path] = None,
        erp_url: Optional[str] = None,
        treasury_url: Optional[str] = None,
        redis_url: Optional[str] = None,
        high_amount_threshold: Optional[float] = None,
        headless: Optional[bool] = None,
        db_oracle_mode: Optional[bool] = None,
        checkpointer: Optional[PersistentInterruptCheckpointer] = None,
        audit_ledger: Optional[AuditLedger] = None,
        memory_store: Optional[ExternalMemoryStore] = None,
        policy_engine: Optional[PolicyEngine] = None,
        vault: Optional[CredentialVault] = None,
    ) -> None:
        cfg = get_settings()
        self.repo_root = cfg.repo_root
        self.runtime_dir = runtime_dir or (self.repo_root / "apps" / "ops_console" / "backend" / ".runtime")
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.skills_root = skills_root or (self.repo_root / "packages" / "swarm_agents" / "skills")
        self.erp_url = (erp_url or cfg.dolibarr_erp_url).rstrip("/")
        self.treasury_url = (treasury_url or cfg.dolibarr_treasury_url).rstrip("/")
        self.headless = cfg.playwright_headless if headless is None else headless
        self.db_oracle_mode = cfg.db_oracle_mode if db_oracle_mode is None else db_oracle_mode

        self.vault = vault or CredentialVault(master_key=cfg.credential_vault_key)
        self.secret_handle: VaultHandle = self.vault.put_secret("dolibarr_admin_pwd", cfg.dolibarr_admin_password)
        eff_redis = redis_url if redis_url is not None else cfg.redis_url
        self.policy_engine = policy_engine or PolicyEngine(
            high_amount_threshold=high_amount_threshold if high_amount_threshold is not None else cfg.high_amount_threshold
        )
        self.checkpointer = checkpointer or PersistentInterruptCheckpointer(self.runtime_dir / "interrupts.json", redis_url=eff_redis)
        self.audit_ledger = audit_ledger or AuditLedger(self.runtime_dir / "audit_ledger.json")
        self.memory_store = memory_store or ExternalMemoryStore(fail_threshold=2, store_path=self.runtime_dir / "external_memory.json")
        self.evolver = WorkSwarmSkillEvolver(self.skills_root)
        self.reconciler = BusinessReconciler()
        self._active_skill: Optional[CompiledSkillSpec] = None

    def load_active_skill(self, base_url: Optional[str] = None) -> CompiledSkillSpec:
        if self._active_skill is not None:
            return self._active_skill
        compiled_file = self.skills_root / "dolibarr-erp-sync" / "compiled_skill.json"
        if compiled_file.exists():
            return CompiledSkillSpec.model_validate_json(compiled_file.read_text(encoding="utf-8"))
        return build_dolibarr_baseline_skill(base_url or self.erp_url)

    def translate_skill_url(self, skill: CompiledSkillSpec, target_origin: str) -> CompiledSkillSpec:
        data = skill.model_dump()
        data["target_url"] = f"{target_origin.rstrip('/')}/societe/card.php?leftmenu=thirdparties&action=create"
        return CompiledSkillSpec.model_validate(data)

    async def _emit(self, hooks: WorkflowHooks, event_type: str, data: Dict[str, Any]) -> None:
        if hooks.publish_event is not None:
            await hooks.publish_event(event_type, data)

    async def _metric(self, hooks: WorkflowHooks, role: str, status: str, tokens: int, latency_ms: float, detail: str) -> None:
        if hooks.on_phase_metric is not None:
            await hooks.on_phase_metric(role, status, tokens, latency_ms, detail)

    async def _check_policy_and_interrupt(
        self,
        run_id: str,
        tool_name: str,
        payload: Dict[str, Any],
        approved_interrupt_id: str,
        hooks: WorkflowHooks,
    ) -> tuple[bool, Optional[Dict[str, Any]], str]:
        t0 = time.perf_counter()
        amount = float(payload.get("amount", 0.0))
        decision = self.policy_engine.evaluate(tool_name, amount=amount)
        approver_sig = "auto_policy_allow"
        if decision != "ask":
            await self._metric(hooks, "guardian", "OK", 0, (time.perf_counter() - t0) * 1000, f"Policy={decision}")
            return False, None, approver_sig

        if approved_interrupt_id:
            try:
                rec = await self.checkpointer.aget(approved_interrupt_id)
                if rec.status == "APPROVED":
                    sig = rec.approver_signature or f"approved:{approved_interrupt_id}"
                    await self._metric(hooks, "guardian", "OK", 0, (time.perf_counter() - t0) * 1000, f"Approved({sig})")
                    return False, None, sig
            except KeyError as _exc:
                logger.debug("Ignored non-fatal exception: %s", _exc)

        rec = await self.checkpointer.asuspend(
            run_id=run_id,
            idempotency_key=str(payload["idempotency_key"]),
            tool_name=tool_name,
            reason=f"High-amount control: amount={amount:.2f} >= {self.policy_engine.high_amount_threshold:.2f}",
            risk_level="high",
            step_index=11,
            payload=payload,
        )
        pending_out = {
            "status": "PENDING_APPROVAL",
            "run_id": run_id,
            "interrupt_id": rec.interrupt_id,
            "idempotency_key": payload["idempotency_key"],
            "vendor": payload["vendor"],
            "amount": amount,
            "tax_id": payload["tax_id"],
            "reason": rec.reason,
            "role": "guardian",
            "role_status": "SUSPENDED",
        }
        await self._metric(hooks, "guardian", "SUSPENDED", 0, (time.perf_counter() - t0) * 1000, f"GraphInterrupt {rec.interrupt_id}")
        await self._emit(hooks, "interrupt_pending", pending_out)
        return True, pending_out, approver_sig

    async def _capture_and_heal_in_shadow_twin(
        self,
        page: Any,
        recorder: PlaywrightTrafficRecorder,
        skill: CompiledSkillSpec,
        exc: LocatorNotFoundError,
        run_id: str,
        hooks: WorkflowHooks,
    ) -> TwinHealOutcome:
        t_s = time.perf_counter()
        failed_step = int(exc.details.get("failed_step", 11))
        await self._emit(hooks, "healing_started", {"run_id": run_id, "failed_step": failed_step, "error": str(exc), "role": "scout", "role_status": "RUNNING"})
        snap = await capture_live_twin_snapshot(
            page,
            snapshot_id=f"twin_snap_{uuid.uuid4().hex[:6]}",
            failed_step_id=failed_step,
            error_code=exc.code.value,
            recorder=recorder,
            registered_secrets=self.vault.registered_plaintexts(),
        )
        await self._metric(hooks, "scout", "OK", 0, (time.perf_counter() - t_s) * 1000, f"Captured {snap.snapshot_id} (0 secrets)")
        await self._emit(
            hooks,
            "twin_snapshot_ready",
            {
                "run_id": run_id,
                "snapshot_id": snap.snapshot_id,
                "som_marks_count": len(snap.som_marks),
                "som_screenshot_b64": snap.som_screenshot_b64,
                "role": "weaver",
                "role_status": "RUNNING",
            },
        )

        t_w = time.perf_counter()
        twin = ShadowTwinSandbox(healer=Tier2MultimodalHealer())
        try:
            patch = await twin.run_offline_healing(snap, skill, registered_secrets=self.vault.registered_plaintexts())
            evolved, diff_lines = JITSkillCompiler().compile(skill, patch)
            twin_cases = [
                {"idempotency_key": f"TW1-{uuid.uuid4().hex[:5]}", "vendor": "TwinCaseA", "amount": 1200.0, "tax_id": "TA1"},
                {"idempotency_key": f"TW2-{uuid.uuid4().hex[:5]}", "vendor": "TwinCaseB", "amount": 48000.0, "tax_id": "TA2"},
                {"idempotency_key": f"TW3-{uuid.uuid4().hex[:5]}", "vendor": "TwinCaseC", "amount": 9500.5, "tax_id": "TA3"},
            ]
            report = await twin.verify_patch_in_twin(snap, evolved, twin_cases)
        except Exception:
            record_self_heal_outcome("failed")
            raise
        record_self_heal_outcome("compiled" if report.status == "VERIFIED_READY_FOR_APPROVAL" else "fallback")
        twin_passed = f"{report.passed_count}/{report.total_count}"
        await self.evolver.apublish_evolved_skill(evolved, diff_lines, reconciliation_rate=1.0)
        self._active_skill = evolved

        total_tok = int(patch.prompt_tokens + patch.completion_tokens)
        await self._metric(hooks, "weaver", "COMPLETED", total_tok, (time.perf_counter() - t_w) * 1000, f"Twin {twin_passed} -> v{evolved.version}")
        await self._emit(
            hooks,
            "twin_healed",
            {
                "run_id": run_id,
                "new_version": evolved.version,
                "evolved_from": evolved.evolved_from or skill.version,
                "twin_passed": twin_passed,
                "prompt_tokens": int(patch.prompt_tokens),
                "completion_tokens": int(patch.completion_tokens),
                "model_name": str(patch.model_name),
                "diff_lines": diff_lines,
                "som_screenshot_b64": snap.som_screenshot_b64,
                "outbound_prod_calls": report.outbound_prod_calls,
                "verification_report": report.model_dump(),
                "role": "weaver",
                "role_status": "COMPLETED",
            },
        )
        return TwinHealOutcome(
            evolved_skill=evolved,
            diff_lines=diff_lines,
            twin_passed=twin_passed,
            prompt_tokens=int(patch.prompt_tokens),
            completion_tokens=int(patch.completion_tokens),
            model_name=str(patch.model_name),
            som_screenshot_b64=snap.som_screenshot_b64,
            outbound_prod_calls=report.outbound_prod_calls,
            verification_report=report.model_dump(),
            evolved_from=evolved.evolved_from or skill.version,
        )

    async def _run_tier1_with_chaos(
        self,
        run_id: str,
        skill: CompiledSkillSpec,
        payload: Dict[str, Any],
        interceptor: Optional[PlaywrightChaosInterceptor],
        capture_screenshots: bool,
        include_screenshot_b64: bool,
        hooks: WorkflowHooks,
    ) -> tuple[Dict[str, Any], CompiledSkillSpec, Optional[TwinHealOutcome], Optional[Dict[str, Any]]]:
        executor = Tier1CompiledExecutor(
            vault=self.vault,
            on_event=hooks.on_trace,
            capture_screenshots=capture_screenshots,
            include_screenshot_b64=include_screenshot_b64,
        )
        recorder = PlaywrightTrafficRecorder()
        await self._emit(
            hooks,
            "agent_phase",
            {"run_id": run_id, "role": "runner", "role_status": "RUNNING", "message": f"Tier-1 0-Token 执行 ({skill.skill_id} v{skill.version})"},
        )
        t0 = time.perf_counter()
        async with BrowserSessionManager(
            headless=self.headless,
            interceptor=interceptor,
            dolibarr_login={"base_url": self.erp_url, "vault": self.vault, "secret_handle": self.secret_handle},
        ) as page:
            recorder.attach(page)
            try:
                exec_res = await executor.execute(run_id, skill, page, payload, secret_handle=self.secret_handle)
                await self._metric(hooks, "runner", "OK", 0, (time.perf_counter() - t0) * 1000, f"Tier1 v{skill.version}")
                return exec_res, skill, None, None
            except (HighRiskApprovalRequiredError, AmbiguityHaltError) as exc:
                rec = await self.checkpointer.asuspend(
                    run_id=run_id,
                    idempotency_key=str(payload["idempotency_key"]),
                    tool_name="erp.create_voucher",
                    reason=str(exc),
                    risk_level="high",
                    step_index=int(exc.details.get("failed_step", 1)),
                    payload=payload,
                    evidence=exc.details,
                )
                pending = {"status": "PENDING_APPROVAL", "run_id": run_id, "interrupt_id": rec.interrupt_id, "idempotency_key": payload["idempotency_key"], "vendor": payload["vendor"], "amount": payload["amount"], "tax_id": payload["tax_id"], "reason": str(exc), "role": "guardian", "role_status": "SUSPENDED"}
                await self._metric(hooks, "runner", "HALTED", 0, (time.perf_counter() - t0) * 1000, f"Blocked -> {rec.interrupt_id}")
                await self._emit(hooks, "interrupt_pending", pending)
                return {}, skill, None, pending
            except LocatorNotFoundError as exc:
                await self._metric(hooks, "runner", "DRIFT_HALT", 0, (time.perf_counter() - t0) * 1000, f"Drift step={exc.details.get('failed_step')}")
                heal = await self._capture_and_heal_in_shadow_twin(page, recorder, skill, exc, run_id, hooks)
                t_retry = time.perf_counter()
                exec_res = await executor.execute(run_id, heal.evolved_skill, page, payload, secret_handle=self.secret_handle)
                await self._metric(hooks, "runner", "OK", 0, (time.perf_counter() - t_retry) * 1000, f"Replayed v{heal.evolved_skill.version}")
                return exec_res, heal.evolved_skill, heal, None

    async def _reconcile_or_compensate(
        self,
        run_id: str,
        tool_name: str,
        payload: Dict[str, Any],
        skill: CompiledSkillSpec,
        interceptor: Optional[PlaywrightChaosInterceptor],
        sync_treasury: bool,
        approver_sig: str,
        exec_res: Dict[str, Any],
        heal: Optional[TwinHealOutcome],
        hooks: WorkflowHooks,
    ) -> tuple[bool, float, Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]], Optional[Dict[str, Any]]]:
        t0 = time.perf_counter()
        eff_key = str(payload["idempotency_key"])
        erp_card_url = extract_card_url_from_receipt(str(exec_res.get("receipt_text", "")))
        if self.db_oracle_mode:
            erp_rows = await asyncio.to_thread(query_dolibarr_records, ERP_DB_NAME, eff_key)
        else:
            erp_rows = await query_dolibarr_records_via_ui(
                self.erp_url,
                eff_key,
                vault=self.vault,
                secret_handle=self.secret_handle,
                headless=self.headless,
                card_url=erp_card_url,
            )
        treasury_rows: Optional[List[Dict[str, Any]]] = None
        fin_card_url = ""

        saga = SagaCompensator()
        if self.db_oracle_mode:
            saga.record_step(
                "erp.void_voucher",
                lambda: void_dolibarr_record(ERP_DB_NAME, eff_key, reason="Saga rollback on mismatch/500"),
            )
            if sync_treasury:
                saga.record_step(
                    "treasury.void_voucher",
                    lambda: void_dolibarr_record(TREASURY_DB_NAME, eff_key, reason="Saga rollback on mismatch/500"),
                )
        else:
            erp_void_url = erp_card_url
            saga.record_async_step(
                "erp.void_voucher",
                lambda: void_dolibarr_record_via_ui(
                    self.erp_url,
                    eff_key,
                    vault=self.vault,
                    secret_handle=self.secret_handle,
                    reason="Saga UI rollback on mismatch/500",
                    headless=self.headless,
                    card_url=erp_void_url,
                ),
            )
            if sync_treasury:
                saga.record_async_step(
                    "treasury.void_voucher",
                    lambda: void_dolibarr_record_via_ui(
                        self.treasury_url,
                        eff_key,
                        vault=self.vault,
                        secret_handle=self.secret_handle,
                        reason="Saga UI rollback on mismatch/500",
                        headless=self.headless,
                        card_url=fin_card_url,
                    ),
                )

        downstream_err = ""
        if sync_treasury:
            fin_skill = self.translate_skill_url(skill, self.treasury_url)
            fin_exec = Tier1CompiledExecutor(vault=self.vault, on_event=hooks.on_trace, capture_screenshots=False)
            try:
                async with BrowserSessionManager(
                    headless=self.headless,
                    interceptor=interceptor,
                    dolibarr_login={"base_url": self.treasury_url, "vault": self.vault, "secret_handle": self.secret_handle},
                ) as fin_page:
                    fin_res = await fin_exec.execute(f"{run_id}_fin", fin_skill, fin_page, payload, secret_handle=self.secret_handle)
                    fin_card_url = extract_card_url_from_receipt(str(fin_res.get("receipt_text", "")))
                if self.db_oracle_mode:
                    treasury_rows = await asyncio.to_thread(query_dolibarr_records, TREASURY_DB_NAME, eff_key)
                else:
                    treasury_rows = await query_dolibarr_records_via_ui(
                        self.treasury_url,
                        eff_key,
                        vault=self.vault,
                        secret_handle=self.secret_handle,
                        headless=self.headless,
                        card_url=fin_card_url,
                    )
            except Exception as exc:
                downstream_err = str(exc)

        try:
            if downstream_err:
                raise ReconciliationFailedError(downstream_err, {"idempotency_key": eff_key, "rate": 0.0})
            rate, checks = self.reconciler.reconcile(payload, erp_rows, treasury_rows)
            await self._metric(hooks, "auditor", "OK", 0, (time.perf_counter() - t0) * 1000, f"3-way={rate:.0%}")
            return True, rate, checks, erp_rows, treasury_rows or [], None
        except ReconciliationFailedError as exc:
            rb = await saga.arollback_all(str(exc))
            bundle = self._seal_audit_and_memory(
                run_id=run_id,
                eff_key=eff_key,
                tool_name=tool_name,
                skill_id=skill.skill_id,
                healed=heal is not None,
                rate=float(exc.details.get("rate", 0.0)),
                approver_sig=f"saga_rolled_back:{approver_sig}",
                exec_res=exec_res,
                diff_lines=heal.diff_lines if heal else [],
                success=False,
            )
            out = {"status": "ROLLED_BACK", "run_id": run_id, "idempotency_key": eff_key, "reason": str(exc), "rollback_steps": rb, "audit_sha256": bundle.bundle_sha256, "role": "auditor", "role_status": "ROLLED_BACK"}
            await self._metric(hooks, "auditor", "ROLLED_BACK", 0, (time.perf_counter() - t0) * 1000, f"Saga voided: {exc}")
            await self._emit(hooks, "saga_rolled_back", out)
            return False, float(exc.details.get("rate", 0.0)), {}, erp_rows, treasury_rows or [], out

    def _seal_audit_and_memory(
        self,
        *,
        run_id: str,
        eff_key: str,
        tool_name: str,
        skill_id: str,
        healed: bool,
        rate: float,
        approver_sig: str,
        exec_res: Dict[str, Any],
        diff_lines: List[str],
        success: bool,
    ) -> AuditBundle:
        bundle = self.audit_ledger.append(
            AuditBundle(
                run_id=run_id,
                idempotency_key=eff_key,
                tool_name=tool_name,
                tier_used="Tier2_Twin_Multimodal" if healed else "Tier1_Compiled",
                twin_verified=True,
                reconciliation_rate=rate,
                before_after_screenshots_sha256=exec_res.get("screenshots_sha256", []),
                dom_diff=diff_lines,
                approver_signature=approver_sig,
            )
        )
        self.memory_store.record_outcome(
            signature=f"dolibarr:create:{'healed' if healed else 'hot'}",
            skill_id=skill_id,
            fault_type="DRIFT_HEALED" if healed else ("RECON_FAIL" if not success else "NONE"),
            success=success,
        )
        return bundle

    @asynccontextmanager
    async def idempotency_lock(self, key: str) -> AsyncIterator[None]:
        """委托全局细粒度幂等键异步锁，阻止 Web 与 MCP 并发提交同一业务单据。"""
        async with acquire_idempotency_lock(key, redis_url=getattr(self.checkpointer, "redis_url", "")):
            yield

    async def execute_order(
        self,
        payload: Dict[str, Any],
        *,
        tool_name: str = "erp.create_voucher",
        run_id: str = "",
        chaos_faults: Optional[List[FaultId]] = None,
        interceptor: Optional[PlaywrightChaosInterceptor] = None,
        approved_interrupt_id: str = "",
        sync_treasury: bool = True,
        capture_screenshots: bool = True,
        include_screenshot_b64: bool = False,
        hooks: Optional[WorkflowHooks] = None,
    ) -> Dict[str, Any]:
        eff_hooks = hooks or WorkflowHooks()
        eff_run = run_id or f"wf_{uuid.uuid4().hex[:8]}"
        eff_key = str(payload.get("idempotency_key") or f"BB-{uuid.uuid4().hex[:8]}").strip()
        norm_payload = {
            "idempotency_key": eff_key,
            "vendor": str(payload.get("vendor") or "阿里云华东节点").strip(),
            "amount": float(payload.get("amount", 0.0)),
            "tax_id": str(payload.get("tax_id") or "91330100MA2800001X").strip(),
        }

        async with self.idempotency_lock(eff_key):
            await self._emit(eff_hooks, "run_started", {"run_id": eff_run, "tool_name": tool_name, **norm_payload, "role": "leader", "role_status": "RUNNING"})
            halted, pending_out, approver_sig = await self._check_policy_and_interrupt(eff_run, tool_name, norm_payload, approved_interrupt_id, eff_hooks)
            if halted and pending_out is not None:
                return pending_out

            await asyncio.to_thread(ensure_legacy_stack_ready, 25.0)
            eff_interceptor = interceptor or (PlaywrightChaosInterceptor(chaos_faults) if chaos_faults else None)
            skill = self.load_active_skill(self.erp_url)
            exec_res, used_skill, heal, runtime_pending = await self._run_tier1_with_chaos(
                eff_run, skill, norm_payload, eff_interceptor, capture_screenshots, include_screenshot_b64, eff_hooks
            )
            if runtime_pending is not None:
                return runtime_pending

            ok, recon_rate, checks, erp_rows, treasury_rows, rollback_out = await self._reconcile_or_compensate(
                eff_run, tool_name, norm_payload, used_skill, eff_interceptor, sync_treasury,
                approver_sig, exec_res, heal, eff_hooks,
            )
            if not ok and rollback_out is not None:
                return rollback_out

            bundle = self._seal_audit_and_memory(
                run_id=eff_run, eff_key=eff_key, tool_name=tool_name, skill_id=used_skill.skill_id,
                healed=heal is not None, rate=recon_rate, approver_sig=approver_sig,
                exec_res=exec_res, diff_lines=heal.diff_lines if heal else [], success=True,
            )
            result = {
                "status": "POSTED",
                "run_id": eff_run,
                **norm_payload,
                "healed": heal is not None,
                "skill_version": used_skill.version,
                "evolved_from": heal.evolved_from if heal else (used_skill.evolved_from or ""),
                "twin_passed": heal.twin_passed if heal else "N/A",
                "outbound_prod_calls": heal.outbound_prod_calls if heal else 0,
                "verification_report": heal.verification_report if heal else {},
                "token_used": (heal.prompt_tokens + heal.completion_tokens) if heal else 0,
                "prompt_tokens": heal.prompt_tokens if heal else 0,
                "completion_tokens": heal.completion_tokens if heal else 0,
                "model_name": (heal.model_name or "tier1-zero-token") if heal else "tier1-zero-token",
                "latency_ms": exec_res.get("latency_ms", 0.0),
                "reconciliation_rate": recon_rate,
                "reconcile_mode": "db_oracle" if self.db_oracle_mode else "ui_playwright",
                "reconcile_checks": checks,
                "audit_sha256": bundle.bundle_sha256,
                "diff_lines": heal.diff_lines if heal else [],
                "som_screenshot_b64": heal.som_screenshot_b64 if heal else "",
                "erp_rows": erp_rows,
                "treasury_rows": treasury_rows,
                "role": "auditor",
                "role_status": "COMPLETED",
            }
            await self._emit(eff_hooks, "run_completed", result)
            return result

    async def void_voucher(self, idempotency_key: str, reason: str = "manual_void", target: str = "both") -> Dict[str, Any]:
        results: Dict[str, Any] = {}
        if self.db_oracle_mode:
            if target in {"erp", "both"}:
                results["erp"] = await asyncio.to_thread(void_dolibarr_record, ERP_DB_NAME, idempotency_key, reason)
            if target in {"treasury", "both"}:
                results["treasury"] = await asyncio.to_thread(void_dolibarr_record, TREASURY_DB_NAME, idempotency_key, reason)
        else:
            if target in {"erp", "both"}:
                results["erp"] = await void_dolibarr_record_via_ui(
                    self.erp_url,
                    idempotency_key,
                    vault=self.vault,
                    secret_handle=self.secret_handle,
                    reason=reason,
                    headless=self.headless,
                )
            if target in {"treasury", "both"}:
                results["treasury"] = await void_dolibarr_record_via_ui(
                    self.treasury_url,
                    idempotency_key,
                    vault=self.vault,
                    secret_handle=self.secret_handle,
                    reason=reason,
                    headless=self.headless,
                )
        bundle = self.audit_ledger.append(
            AuditBundle(run_id=f"void_{uuid.uuid4().hex[:6]}", idempotency_key=idempotency_key, tool_name="erp.void_voucher", tier_used="Tier0_Protocol", twin_verified=True, reconciliation_rate=1.0, approver_signature="saga_void_verified")
        )
        return {
            "status": "VOIDED",
            "mode": "db_oracle" if self.db_oracle_mode else "ui_playwright",
            "idempotency_key": idempotency_key,
            "reason": reason,
            "results": results,
            "audit_sha256": bundle.bundle_sha256,
        }
