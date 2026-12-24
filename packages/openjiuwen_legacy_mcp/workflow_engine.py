"""蜂桥 4.0 统一领域工作流编排引擎（收口 Ops Console、MCP Gateway 与 WorkSwarm SwarmFlow 三端执行链）。"""
from __future__ import annotations

import logging

import asyncio
from contextlib import asynccontextmanager
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from ipaddress import ip_address
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional

from packages.openjiuwen_legacy_mcp.audit_facts import evidence, frozen_result, projection
from packages.openjiuwen_legacy_mcp.erp_recovery import LedgerRecovery, VoidRecovery, recovery_lock
from packages.openjiuwen_legacy_mcp.erp_submission import DolibarrSubmission
from packages.openjiuwen_legacy_mcp.skill_stage import SkillStage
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
    _card_id,
    TREASURY_DB_NAME,
    build_dolibarr_baseline_skill,
    card_matches_rows,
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
from packages.swarm_agents.runtime import LedgerReader, Run, SnapshotReader, WriteGate
from packages.openjiuwen_legacy_mcp import intent, operation_store
from packages.openjiuwen_legacy_mcp.amounts import as_money
from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows
from packages.openjiuwen_legacy_mcp.compensation import Creation, VoidAuthority, VoidPlan
from packages.openjiuwen_legacy_mcp.reconciler import BusinessReconciler, SagaCompensator
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer, PolicyEngine
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle, CompiledSkillSpec, ExecutionTraceEvent
from packages.openjiuwen_legacy_mcp.tier1_compiled import BrowserSessionManager, Tier1CompiledExecutor, _is_submit_step
from packages.openjiuwen_legacy_mcp.tier2_multimodal import Tier2MultimodalHealer
from packages.twin_sandbox.snapshot_capture import PlaywrightTrafficRecorder, capture_live_twin_snapshot
from packages.twin_sandbox.twin_runner import ShadowTwinSandbox

logger = logging.getLogger(__name__)

EventPublisher = Callable[[str, Dict[str, Any]], Awaitable[None]]
TraceCallback = Callable[[ExecutionTraceEvent], None]


@dataclass
class WorkflowHooks:
    """可观测阶段回调：供控制面 WebSocket 与 SwarmFlow 各自记录拓扑与状态流。"""

    runtime: Run | None = field(default=None, kw_only=True)
    stage: SkillStage | None = field(default=None, kw_only=True)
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


class ApprovalChanged(PermissionError):
    """A previous decision cannot authorize this submission."""


class ERPWriteGate(WriteGate):
    """Bind one ERP attempt to its permit, dispatch boundary and observed network effect."""

    def start(self, executor: Tier1CompiledExecutor, page, order: dict, scope: tuple) -> None:
        executor.check_write = self
        self.blocked = False
        executor.submission = DolibarrSubmission.for_order(self.action, order, scope)
        # Initialization failures cannot authorize a repair. Only the adapter
        # can report PRE_SUBMIT once it has installed the request observer.
        executor.write_phase = "INITIALIZING"
        executor._sent_request = False
        self.page = page
        self.dispatch(executor.execute)

    def outcome(self, executor: Tier1CompiledExecutor, result: dict | None) -> dict:
        receipt = dict(result or {})
        receipt.pop("send_action_id", None)
        permitted = self.started and self.action.phase == "SENDING" and self.action.action_id == self.action_id
        # The browser may consume a permit during fill. In that case require
        # an observed request, even when a matching row shows up concurrently.
        sent = executor._sent_request or (not hasattr(self.page, "route") and (
            executor.write_phase == "MAY_HAVE_SUBMITTED" or receipt.get("did_submit") is True
        ))
        if self.blocked or not permitted or not sent or receipt.get("did_submit") is False:
            return {**receipt, "did_submit": False, "status": "UNVERIFIED"}
        return {**receipt, "send_action_id": self.action_id}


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
        void_authority: Optional[VoidAuthority] = None,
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
        self.policy_engine = policy_engine or PolicyEngine(high_amount_threshold, runtime_dir=self.runtime_dir)
        self.checkpointer = checkpointer or PersistentInterruptCheckpointer(self.runtime_dir / "interrupts.json", redis_url=eff_redis)
        self.audit_ledger = audit_ledger or AuditLedger(self.runtime_dir / "audit_ledger.json")
        self.memory_store = memory_store or ExternalMemoryStore(fail_threshold=2, store_path=self.runtime_dir / "external_memory.json")
        self.evolver = WorkSwarmSkillEvolver(self.skills_root)
        self.reconciler = BusinessReconciler()
        self.void_authority = void_authority
        self._active_skill: Optional[CompiledSkillSpec] = None

    def load_active_skill(self, base_url: Optional[str] = None) -> CompiledSkillSpec:
        if self._active_skill is not None:
            return self._active_skill
        compiled_file = self.skills_root / "dolibarr-erp-sync" / "compiled_skill.json"
        if compiled_file.exists():
            return CompiledSkillSpec.model_validate_json(compiled_file.read_text(encoding="utf-8"))
        return build_dolibarr_baseline_skill(base_url or self.erp_url)

    @staticmethod
    def _endpoint(url: str) -> tuple:
        # A different path on the same endpoint is not independent ledger evidence.
        parsed = urlsplit(url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
                or parsed.query or parsed.fragment or "%" in parsed.netloc or chr(92) in url):
            raise ValueError("Invalid ledger endpoint")
        host = parsed.hostname.rstrip(".").encode("idna").decode("ascii").lower()
        try:
            addr = ip_address(host)
        except ValueError:
            if not host or all(c.isdigit() or c == "." for c in host):
                raise ValueError("Ambiguous ledger endpoint")
        else:
            host = "localhost" if addr.is_loopback else str(addr)
        return host, parsed.port or (443 if parsed.scheme == "https" else 80)

    def independent_ledgers(self) -> bool:
        try:
            if self._endpoint(self.erp_url) == self._endpoint(self.treasury_url):
                return False
        except ValueError:
            return False
        if self.db_oracle_mode:
            names = {name.strip().casefold() for name in (ERP_DB_NAME, TREASURY_DB_NAME)}
            return len(names) == 2 and "" not in names
        return True

    def ledger_scope(self) -> tuple:
        return self.erp_url, self.treasury_url, self.db_oracle_mode, ERP_DB_NAME, TREASURY_DB_NAME

    @staticmethod
    def skill_matches(skill: CompiledSkillSpec, origin: str) -> bool:
        target = build_dolibarr_baseline_skill(origin).target_url
        return (skill.skill_id == "dolibarr-erp-sync" and skill.target_url == target
                and all(step.selector in ("", None, target) for step in skill.steps if step.action == "goto"))

    def translate_skill_url(self, skill: CompiledSkillSpec, target_origin: str) -> CompiledSkillSpec:
        if not self.skill_matches(skill, self.erp_url):
            raise ValueError("Unexpected ERP navigation")
        data = skill.model_dump()
        data["target_url"] = build_dolibarr_baseline_skill(target_origin).target_url
        for step in data["steps"]:
            if step["action"] == "goto":
                step["selector"] = data["target_url"]
        return CompiledSkillSpec.model_validate(data)

    @staticmethod
    def scope_error(run_id: str, payload: dict) -> dict:
        return {
            "status": "REVIEW_REQUIRED", "run_id": run_id, "idempotency_key": payload["idempotency_key"],
            "reason": "Ledger identity or skill navigation does not match the approved scope",
            "reconciliation_rate": 0.0,
        }

    async def _emit(self, hooks: WorkflowHooks, event_type: str, data: Dict[str, Any]) -> None:
        if hooks.publish_event is not None:
            await hooks.publish_event(event_type, hooks.runtime.event(data) if hooks.runtime else data)

    async def _metric(self, hooks: WorkflowHooks, role: str, status: str, tokens: int, latency_ms: float, detail: str) -> None:
        if hooks.on_phase_metric is not None:
            await hooks.on_phase_metric(role, status, tokens, latency_ms, detail)

    def _erp_scope(self, tool: str, order: dict, sync: bool, skill: CompiledSkillSpec, interceptor) -> dict:
        steps = ["CREATE"] + (["SYNC_TREASURY"] if sync else [])
        faults = sorted(f.value for f in interceptor.get_active_faults()) if interceptor else []
        return intent.scope(
            "dolibarr-erp-sync", "CREATE", order["idempotency_key"], tenant=ERP_DB_NAME,
            plan=[tool, order, steps, self.ledger_scope(), faults],
            threshold=self.policy_engine.high_amount_threshold, skill=skill.model_dump(mode="json"),
        )

    async def _approved_scope(self, iid: str, tool: str, order: dict, sync: bool, *,
                              skill: CompiledSkillSpec, attempt: str, interceptor,
                              root: str = "", continuation: bool = False) -> str:
        if self.load_active_skill(self.erp_url) != skill:
            return ""
        rec = await self.checkpointer.claim_approval(
            iid, tool=tool, key=order["idempotency_key"], attempt=attempt, root=root,
            scope=self._erp_scope(tool, order, sync, skill, interceptor), continuation=continuation,
        )
        return rec.approver_signature if rec else ""

    def check_order_write(self, run: str, tool: str, order: dict, sync: bool, skill: CompiledSkillSpec,
                          interceptor, approval: str, scope: tuple, *, treasury: bool = False) -> None:
        """Check the ordinary audit freeze and the original scope at each real submit."""
        self.audit_ledger.check_write()
        if interceptor and FaultId.F12 in interceptor.get_active_faults():
            raise ApprovalChanged("A request-rewriting fault cannot run on an approved ledger submission")
        if scope != self.ledger_scope() or not self.skill_matches(skill, self.erp_url):
            raise ApprovalChanged("Ledger or skill changed")
        action = "SYNC_TREASURY" if treasury else tool
        decision = self.policy_engine.evaluate(action, amount=order["amount"])
        if approval:
            if self.load_active_skill(self.erp_url) != skill or not self.checkpointer.current_claim(
                approval, tool=tool, key=order["idempotency_key"], attempt=run,
                scope=self._erp_scope(tool, order, sync, skill, interceptor),
            ):
                raise ApprovalChanged("Approval expired or scope changed")
        if intent.gate(decision, bound=bool(approval)) != "ALLOW":
            raise ApprovalChanged("Current policy forbids execution")

    def bind_replay_events(self, execution: Run, order: dict):
        """Read-only event correlation. Only claim() can admit or resume this order."""
        if execution.approval or not execution.db.with_name(execution.db.name + ".identity").exists():
            return
        key = intent.identity(ERP_DB_NAME, "dolibarr-erp-sync", "CREATE", order["idempotency_key"])
        row = operation_store.inspect_operation(execution.db, key)
        if row and row["digest"] == intent.digest([order, self.ledger_scope()]):
            execution.proposed = row["action_id"]
            execution.phase = row["state"]
            execution.root_run_id = row["root_run_id"]

    async def _check_policy_and_interrupt(
        self,
        run_id: str,
        tool_name: str,
        payload: Dict[str, Any],
        approved_interrupt_id: str,
        hooks: WorkflowHooks,
        *,
        sync_treasury: bool = True,
        skill: CompiledSkillSpec, interceptor, root_run_id: str = "",
    ) -> tuple[bool, Optional[Dict[str, Any]], str]:
        t0 = time.perf_counter()
        amount = float(payload.get("amount", 0.0))
        decision = self.policy_engine.evaluate(tool_name, amount=amount)
        approver_sig = "auto_policy_allow"
        verdict = intent.gate(decision, bound=False)
        if approved_interrupt_id and verdict != "DENY":
            approver_sig = await self._approved_scope(
                approved_interrupt_id, tool_name, payload, sync_treasury, skill=skill,
                interceptor=interceptor, root=root_run_id, attempt=run_id,
            )
            verdict = intent.gate(decision, bound=bool(approver_sig))
        if tool_name != "erp.create_voucher" or verdict == "DENY" or not approver_sig:
            return True, {
                "status": "REVIEW_REQUIRED", "run_id": run_id, "idempotency_key": payload["idempotency_key"],
                "reason": "Policy denied or approval scope mismatch", "reconciliation_rate": 0.0,
            }, ""
        execution = hooks.runtime
        key = intent.identity(ERP_DB_NAME, "dolibarr-erp-sync", "CREATE", payload["idempotency_key"])
        if approved_interrupt_id and not root_run_id:
            execution.root_run_id = (await self.checkpointer.aget(approved_interrupt_id)).run_id
        old = execution.claim(
            key, "CREATE", intent.digest([payload, self.ledger_scope()]), target_version=intent.digest(self.ledger_scope()),
            pending_check=lambda row: self.checkpointer.current_pending(
                row, self._erp_scope(tool_name, payload, sync_treasury, skill, interceptor)),
        )
        if old:
            if old["status"] == "UNVERIFIED" and old.get("idempotent_replay"):
                old = await self._recover_create(key, old, payload, skill, hooks)
            if sync_treasury and old.get("sync_treasury") is False and old["status"] in ("POSTED", "RECONCILED"):
                old = {"status": "REVIEW_REQUIRED", "business_state": "REVIEW_REQUIRED",
                       "reason": "Original creation did not authorize treasury sync",
                       "reconciliation_rate": 0.0, "sync_treasury": False, "idempotent_replay": True,
                       "run_id": run_id, "root_run_id": old["root_run_id"], "action_id": old["action_id"],
                       "original_audit_sha256": old.get("audit_sha256", ""),
                       "approval_id": old.get("approval_id", "")}
            return True, {**payload, **old}, ""
        if verdict == "ALLOW":
            self.authorize_create(execution, tool_name, payload, sync_treasury, skill, interceptor)
            await self._metric(hooks, "guardian", "OK", 0, (time.perf_counter() - t0) * 1000, f"Policy={decision}")
            return False, None, approver_sig

        pending_out = await self._suspend_before_submit(
            run_id, tool_name, payload, sync_treasury, self.ledger_scope(),
            f"High-amount control: amount={amount:.2f} >= {self.policy_engine.high_amount_threshold:.2f}", 11,
            skill=skill, interceptor=interceptor,
        )
        await self._metric(hooks, "guardian", "SUSPENDED", 0, (time.perf_counter() - t0) * 1000,
                           f"GraphInterrupt {pending_out['interrupt_id']}")
        execution.finish(pending_out)
        await self._emit(hooks, "interrupt_pending", pending_out)
        return True, pending_out, approver_sig

    async def _recover_create(self, key, old, order, skill, hooks):
        """A delayed receipt may settle an uncertain order. Never proceed to treasury or void."""
        execution = hooks.runtime
        row = operation_store.inspect_operation(execution.db, key)
        if not row or row["action_id"] != old["action_id"]:
            return old
        scope = self.ledger_scope()
        execution.proposed, execution.root_run_id = row["action_id"], row["root_run_id"]
        recovery = LedgerRecovery.load(execution.db, order, scope)
        if result := recovery.resume(self.audit_ledger):
            execution.phase = "VERIFIED"
            return result
        await self._emit(hooks, "agent_phase", {"role": "scout", "role_status": "RUNNING"})
        books = {"erp": await self._read_order(order)}
        saved = row["result"]
        if row["state"] != "UNVERIFIED" or saved.get("status") != "UNVERIFIED":
            return old
        if saved.get("sync_treasury") is not False:
            books["treasury"] = await self._read_order(order, treasury=True)
        if scope != self.ledger_scope():
            return old
        try:
            rate, checks = self.reconciler.reconcile(order, books["erp"], books.get("treasury"))
        except ReconciliationFailedError:
            return old
        recovery = LedgerRecovery.load(execution.db, order, scope)
        ids = {name: str(rows[0]["rowid"]) for name, rows in books.items()}
        reason = recovery.mismatch(ids)
        if reason == "Receipt mismatch":
            return {**old, "business_state": "REVIEW_REQUIRED", "reason": reason}
        if not recovery.pending:
            return (recovery.replay(self.audit_ledger, ids) or old) if not reason else old
        if reason:
            return {**old, "status": "REVIEW_REQUIRED", "business_state": "REVIEW_REQUIRED", "reason": reason}
        result = recovery.reconcile(self.audit_ledger, execution.run_id, "erp.create_voucher", skill, ids, rate)
        if result["audit_status"] == "SEALED":
            execution.phase = "VERIFIED"
        return {**result, "reconcile_checks": checks}

    def authorize_create(self, execution, tool, order, sync, skill, interceptor):
        binding = self._erp_scope(tool, order, sync, skill, interceptor)
        execution.snapshot_version = binding["skill_version"]
        execution.current.authorize(binding, execution.deadline)

    def authorize_trial(self, hooks, tool, order, sync, skill, interceptor, scope):
        """Guardian evaluates the replacement on the original reservation without inherited approval."""
        execution, stage = hooks.runtime, hooks.stage
        try:
            self.check_order_write(execution.run_id, tool, order, sync, skill, interceptor, "", scope)
        except ApprovalChanged:
            stage.reason = "POLICY_CHANGED"
            return False
        if (execution.approval or execution.current.phase != "RESERVED"
                or not stage.allow("PRE_SUBMIT", self.load_active_skill(), skill)):
            return False
        self.authorize_create(execution, tool, order, sync, skill, interceptor)
        return True

    async def _suspend_before_submit(
        self, run_id: str, tool_name: str, order: dict, sync: bool, scope: tuple,
        reason: str, step: int, details: dict | None = None, *, skill: CompiledSkillSpec, interceptor,
    ) -> dict:
        rec = await self.checkpointer.asuspend(
            run_id=run_id, idempotency_key=order["idempotency_key"], tool_name=tool_name,
            reason=reason, risk_level="high", step_index=step, evidence=details,
            payload={**order, "write_phase": "PRE_SUBMIT", "profile_id": "dolibarr-erp-sync",
                     "ledger_scope": list(scope), "erp_url": scope[0], "treasury_url": scope[1],
                     "sync_treasury": sync,
                     "faults": sorted(f.value for f in interceptor.get_active_faults()) if interceptor else [],
                     "intent": self._erp_scope(tool_name, order, sync, skill, interceptor)},
        )
        return {
            **order, "status": "PENDING_APPROVAL", "run_id": run_id, "interrupt_id": rec.interrupt_id,
            "reason": rec.reason, "role": "guardian", "role_status": "SUSPENDED",
        }

    async def runtime_interrupt(
        self, executor: Tier1CompiledExecutor, skill: CompiledSkillSpec,
        exc: HighRiskApprovalRequiredError | AmbiguityHaltError,
        run_id: str, tool_name: str, order: dict, sync: bool, scope: tuple, interceptor,
    ) -> dict | None:
        # Legacy executors may only identify the failed step. Never infer safety
        # from a step number once the executor has started dispatching a click.
        phase = getattr(executor, "write_phase", None)
        if (phase is None and not exc.details.get("write_phase") and not exc.details.get("did_submit")
                and self.can_replay(skill, exc)):
            phase = "PRE_SUBMIT"
        if phase != "PRE_SUBMIT" or scope != self.ledger_scope():
            return None
        step = exc.details.get("failed_step")
        return await self._suspend_before_submit(
            run_id, tool_name, order, sync, scope, str(exc), step if type(step) is int else 1, exc.details,
            skill=skill, interceptor=interceptor,
        )

    @staticmethod
    def failed_attempt(executor: Tier1CompiledExecutor | None, exc: Exception) -> dict:
        if isinstance(exc, ApprovalChanged):
            return {"approval_halt": True}
        if isinstance(exc, (HighRiskApprovalRequiredError, AmbiguityHaltError)):
            return {"risk_halt": exc.code.value}
        if executor is None or not isinstance(executor.check_write, ERPWriteGate):
            return {"did_submit": False}
        return executor.check_write.outcome(executor, {"status": "UNVERIFIED"})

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
        reader = SnapshotReader.bind(capture_live_twin_snapshot, page, recorder, self.vault.registered_plaintexts())
        snap = await reader.capture(
            snapshot_id=f"twin_snap_{uuid.uuid4().hex[:6]}",
            failed_step_id=failed_step,
            error_code=exc.code.value,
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
        stage = hooks.stage
        twin = ShadowTwinSandbox(healer=Tier2MultimodalHealer())
        try:
            patch = await twin.run_offline_healing(
                snap, skill.model_copy(deep=True), registered_secrets=self.vault.registered_plaintexts())
            evolved, diff_lines = JITSkillCompiler().compile_candidate(skill, patch, stage, failed_step=failed_step)
            twin_cases = [
                {"idempotency_key": f"TW1-{uuid.uuid4().hex[:5]}", "vendor": "TwinCaseA", "amount": 1200.0, "tax_id": "TA1"},
                {"idempotency_key": f"TW2-{uuid.uuid4().hex[:5]}", "vendor": "TwinCaseB", "amount": 48000.0, "tax_id": "TA2"},
                {"idempotency_key": f"TW3-{uuid.uuid4().hex[:5]}", "vendor": "TwinCaseC", "amount": 9500.5, "tax_id": "TA3"},
            ]
            bound_report = await stage.verify(twin, snap, evolved, twin_cases)
        except Exception:
            record_self_heal_outcome("failed")
            raise
        record_self_heal_outcome("compiled" if stage.twin == "VERIFIED" else "fallback")
        twin_passed = f"{bound_report['passed_count']}/{bound_report['total_count']}"

        total_tok = int(patch.prompt_tokens + patch.completion_tokens)
        await self._metric(hooks, "weaver", "COMPLETED", total_tok, (time.perf_counter() - t_w) * 1000, f"Twin {twin_passed} -> v{evolved.version}")
        await self._emit(
            hooks,
            "twin_healed" if stage.twin == "VERIFIED" else "twin_failed",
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
                "outbound_prod_calls": bound_report["outbound_prod_calls"],
                "verification_report": dict(bound_report),
                "role": "weaver",
                "role_status": "COMPLETED" if stage.twin == "VERIFIED" else "FAILED",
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
            outbound_prod_calls=bound_report["outbound_prod_calls"],
            verification_report=bound_report,
            evolved_from=evolved.evolved_from or skill.version,
        )

    @staticmethod
    def normalize_order(payload: dict) -> dict | None:
        if not isinstance(payload.get("idempotency_key"), str):
            return None
        order = {k: str(payload.get(k) or "").strip() for k in ("idempotency_key", "vendor", "tax_id")}
        if not all(order.values()):
            return None
        try:
            order["amount"] = as_money(payload.get("amount"))
        except ValueError:
            return None
        return order

    async def _read_order(self, payload: dict, *, treasury=False, card_url="") -> EvidenceRows:
        key = payload["idempotency_key"]
        try:
            origin = self.treasury_url if treasury else self.erp_url
            if self.db_oracle_mode:
                # The by-key SQL query explicitly has no LIMIT.
                db = TREASURY_DB_NAME if treasury else ERP_DB_NAME
                rows = await asyncio.to_thread(query_dolibarr_records, db, key)
            else:
                rows = await query_dolibarr_records_via_ui(
                    origin, key, vault=self.vault, secret_handle=self.secret_handle,
                    headless=self.headless, card_url=card_url,
                )
            complete = getattr(rows, "complete", self.db_oracle_mode)
            if card_url and not card_matches_rows(card_url, origin, rows):
                complete = False
            return EvidenceRows(rows, complete=complete)
        except Exception as exc:
            logger.warning("Order evidence unavailable: %s", type(exc).__name__)
            return EvidenceRows(complete=False)

    async def _precheck_order(self, run_id: str, payload: dict, *, treasury=False) -> dict | None:
        rows = await self._read_order(payload, treasury=treasury)
        if rows.complete and not rows:
            return None
        return {
            "status": "REVIEW_REQUIRED" if rows.complete else "UNVERIFIED",
            "reason": "Existing order" if rows.complete else "Incomplete pre-submit lookup",
            "run_id": run_id, "idempotency_key": payload["idempotency_key"],
            "treasury_rows" if treasury else "erp_rows": rows,
            "reconciliation_rate": 0.0,
        }

    @staticmethod
    def can_replay(
        skill: CompiledSkillSpec, failure: LocatorNotFoundError | HighRiskApprovalRequiredError | AmbiguityHaltError,
    ) -> bool:
        # A timeout at or after submit may be a lost receipt.
        if type(failure.details.get("failed_step")) is not int:
            return False
        for step in skill.steps:
            if _is_submit_step(step):
                return False
            if step.step_id == failure.details.get("failed_step"):
                return True
        return False

    async def _run_tier1_with_chaos(
        self,
        run_id: str,
        skill: CompiledSkillSpec,
        payload: Dict[str, Any],
        interceptor: Optional[PlaywrightChaosInterceptor],
        capture_screenshots: bool,
        include_screenshot_b64: bool,
        hooks: WorkflowHooks,
        scope: tuple,
        tool_name: str,
        sync_treasury: bool,
        approval: str,
    ) -> tuple[Dict[str, Any], CompiledSkillSpec, Optional[TwinHealOutcome], Optional[Dict[str, Any]]]:
        def check() -> None:
            if heal and not hooks.stage.current(self.load_active_skill(), skill):
                raise ApprovalChanged("Candidate or baseline changed")
            self.check_order_write(run_id, tool_name, payload, sync_treasury, skill, interceptor, approval, scope)

        execution = hooks.runtime
        action = execution.current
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
        heal = None
        while True:
            if scope != self.ledger_scope() or not self.skill_matches(skill, self.erp_url):
                return {}, skill, heal, self.scope_error(run_id, payload)
            if heal is not None:
                # The previous page has been released. UI lookup may need the last browser slot.
                blocked = await self._precheck_order(run_id, payload)
                if blocked:
                    return {}, skill, heal, blocked
            t0 = time.perf_counter()
            async with BrowserSessionManager(
                headless=self.headless, action_page=True,
                interceptor=interceptor,
                dolibarr_login={"base_url": scope[0], "vault": self.vault, "secret_handle": self.secret_handle},
            ) as page:
                recorder.attach(page)
                if scope != self.ledger_scope() or not self.skill_matches(skill, self.erp_url):
                    return {}, skill, heal, self.scope_error(run_id, payload)
                try:
                    gate = ERPWriteGate(action, check)
                    gate.start(executor, page, payload, scope)
                    if heal:
                        hooks.stage.begin()
                    exec_res = await executor.execute(run_id, skill, page, dict(payload), secret_handle=self.secret_handle)
                    await self._metric(hooks, "runner", "OK", 0, (time.perf_counter() - t0) * 1000, f"Tier1 v{skill.version}")
                    return gate.outcome(executor, exec_res), skill, heal, None
                except (HighRiskApprovalRequiredError, AmbiguityHaltError) as exc:
                    if action.phase != "AUTHORIZED" or approval or heal or executor.write_phase != "PRE_SUBMIT":
                        return self.failed_attempt(executor, exc), skill, heal, None
                    action.renew(confirmed_unsent=True)
                    pending = await self.runtime_interrupt(
                        executor, skill, exc, run_id, tool_name, payload, sync_treasury, scope, interceptor,
                    )
                    if pending is None:
                        return self.failed_attempt(executor, exc), skill, heal, None
                    await self._metric(hooks, "runner", "HALTED", 0, (time.perf_counter() - t0) * 1000,
                                       f"Blocked -> {pending['interrupt_id']}")
                    execution.finish(pending)
                    await self._emit(hooks, "interrupt_pending", pending)
                    return {}, skill, heal, pending
                except LocatorNotFoundError as exc:
                    if (action.phase != "AUTHORIZED" or approval or heal or executor.write_phase != "PRE_SUBMIT"
                            or gate.started or executor._sent_request or not self.can_replay(skill, exc)):
                        return self.failed_attempt(executor, exc), skill, heal, None
                    await self._metric(hooks, "runner", "DRIFT_HALT", 0, (time.perf_counter() - t0) * 1000, f"Drift step={exc.details.get('failed_step')}")
                    action.renew(confirmed_unsent=True)
                    heal = await self._capture_and_heal_in_shadow_twin(page, recorder, skill, exc, run_id, hooks)
                    skill = heal.evolved_skill
                    if not self.authorize_trial(hooks, tool_name, payload, sync_treasury, skill, interceptor, scope):
                        return {"approval_halt": True}, skill, heal, None
                except Exception as exc:
                    logger.warning("ERP execution interrupted: %s", type(exc).__name__)
                    return self.failed_attempt(executor, exc), skill, heal, None

    async def _sync_treasury(self, flow: OrderSettlement) -> dict:
        """Runner only. An exception after dispatch is never proof of non-submission."""
        executor = None
        try:
            skill = flow.finance_skill.model_copy(deep=True)
            async with BrowserSessionManager(
                headless=self.headless, interceptor=flow.interceptor, action_page=True,
                dolibarr_login={"base_url": self.treasury_url, "vault": self.vault, "secret_handle": self.secret_handle},
            ) as page:
                if flow.scope != self.ledger_scope() or not self.skill_matches(skill, self.treasury_url):
                    raise ValueError("Unexpected treasury navigation")

                def check() -> None:
                    if skill != flow.finance_skill or skill != flow.treasury_plan():
                        raise ApprovalChanged("Treasury skill changed")
                    self.check_order_write(flow.run_id, flow.tool, flow.order, True, flow.skill,
                                           flow.interceptor, flow.approval, flow.scope, treasury=True)

                gate = ERPWriteGate(flow.hooks.runtime.current, check)
                executor = Tier1CompiledExecutor(vault=self.vault, on_event=flow.hooks.on_trace, capture_screenshots=False,
                                                 check_write=gate)
                gate.start(executor, page, flow.order, flow.scope)
                receipt = await executor.execute(
                    f"{flow.run_id}_fin", skill, page, dict(flow.order), secret_handle=self.secret_handle,
                )
                return gate.outcome(executor, receipt)
        except Exception as exc:
            logger.warning("Treasury execution interrupted: %s", type(exc).__name__)
            return self.failed_attempt(executor, exc)

    def _seal_audit_and_memory(
        self,
        *,
        run_id: str,
        eff_key: str,
        tool_name: str,
        skill: CompiledSkillSpec,
        report: dict | None,
        healed: bool,
        rate: float,
        approver_sig: str,
        exec_res: Dict[str, Any],
        diff_lines: List[str],
        outcome: str,
        reason: str,
        books: dict,
        compensation: dict | None = None,
        runtime: Run | None = None,
    ) -> AuditBundle:
        refs = {target: [str(r["rowid"]) for r in rows if r.get("rowid") is not None]
                for target, rows in books.items()}
        if compensation:
            refs["compensation"] = compensation
        facts = evidence(run_id, "dolibarr-erp-sync", outcome, reason=reason, skill=skill,
                         report=report, refs=refs, level="LEDGER" if any(refs.values()) else "NONE")
        if runtime and runtime.actions:
            facts["action_id"] = runtime.action_id
            facts["evidence_refs"]["actions"] = runtime.bind({})["actions"]
        verified = facts["twin_state"] == "VERIFIED"
        bundle = self.audit_ledger.seal(AuditBundle(
            run_id=run_id, idempotency_key=eff_key, tool_name=tool_name,
            tier_used="Tier2_Twin_Multimodal" if healed else "Tier1_Compiled",
            twin_verified=verified, evidence_v2=facts, reconciliation_rate=rate, outcome=outcome,
            before_after_screenshots_sha256=exec_res.get("screenshots_sha256", []),
            dom_diff=diff_lines, approver_signature=approver_sig,
        ))
        if bundle.bundle_sha256 and not healed and outcome == "POSTED":
            self.memory_store.record_outcome(
                signature="dolibarr:create:hot", skill_id=skill.skill_id, fault_type="NONE", success=True,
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
        root_run_id: str = "",
        sync_treasury: bool = True,
        capture_screenshots: bool = True,
        include_screenshot_b64: bool = False,
        hooks: Optional[WorkflowHooks] = None,
    ) -> Dict[str, Any]:
        eff_run = run_id or f"wf_{uuid.uuid4().hex[:8]}"
        from dataclasses import replace
        execution = Run(self.runtime_dir / "web_requests.db", eff_run, root_run_id, approved_interrupt_id)
        stage = SkillStage(eff_run, "dolibarr-erp-sync", self.runtime_dir, self.skills_root)
        eff_hooks = replace(hooks or WorkflowHooks(), runtime=execution, stage=stage)
        norm_payload = self.normalize_order(payload)
        if norm_payload is None:
            return {"status": "UNVERIFIED", "run_id": eff_run, "reason": "Incomplete or invalid order"}
        eff_key = norm_payload["idempotency_key"]

        scope = self.ledger_scope()
        if sync_treasury and not self.independent_ledgers():
            return self.scope_error(eff_run, norm_payload)
        async with self.idempotency_lock(eff_key), execution.guard(sync_treasury), stage:
            if self.audit_ledger.writes_frozen():
                return frozen_result(eff_run, eff_key)
            self.bind_replay_events(execution, norm_payload)
            await self._emit(eff_hooks, "run_started", {"run_id": eff_run, "tool_name": tool_name, **norm_payload, "role": "leader", "role_status": "RUNNING"})
            skill = self.load_active_skill(self.erp_url).model_copy(deep=True)
            eff_interceptor = interceptor or (PlaywrightChaosInterceptor(chaos_faults) if chaos_faults else None)
            halted, pending_out, approver_sig = await self._check_policy_and_interrupt(
                eff_run, tool_name, norm_payload, approved_interrupt_id, eff_hooks, sync_treasury=sync_treasury,
                skill=skill, interceptor=eff_interceptor, root_run_id=root_run_id,
            )
            if halted and pending_out is not None:
                if pending_out.get("idempotent_replay"):
                    terminal = {"POSTED": "run_completed", "RECONCILED": "run_completed",
                                "PENDING_APPROVAL": "interrupt_pending"}.get(pending_out["status"], "reconciliation_pending")
                    await self._emit(eff_hooks, terminal, pending_out)
                return execution.finish(pending_out)

            if scope != self.ledger_scope() or not self.skill_matches(skill, self.erp_url):
                return execution.finish(self.scope_error(eff_run, norm_payload))
            await asyncio.to_thread(ensure_legacy_stack_ready, 25.0)
            blocked = await self._precheck_order(eff_run, norm_payload)
            if blocked:
                return execution.finish(blocked)
            exec_res, used_skill, heal, runtime_pending = await self._run_tier1_with_chaos(
                eff_run, skill, dict(norm_payload), eff_interceptor, capture_screenshots, include_screenshot_b64, eff_hooks, scope,
                tool_name, sync_treasury, approved_interrupt_id,
            )
            if runtime_pending is not None and "erp_rows" not in runtime_pending:
                return execution.finish(runtime_pending)

            flow = OrderSettlement(
                self, eff_run, tool_name, norm_payload, used_skill, eff_interceptor, sync_treasury,
                approver_sig, exec_res or {}, heal, eff_hooks, approved_interrupt_id, scope=scope,
            )
            if runtime_pending is not None:
                flow.block_replay(runtime_pending)
            result = execution.finish({**await flow.run(), "sync_treasury": sync_treasury})
            stage.settle(result)
            event = {"POSTED": "run_completed", "ROLLED_BACK": "saga_rolled_back"}.get(
                result["status"], "reconciliation_pending",
            )
            await self._emit(eff_hooks, event, result)
            return result

    async def void_voucher(self, idempotency_key: str, reason: str = "manual_void", target: str = "both") -> dict:
        """A key is only a lookup handle. Recovery never resends a compensation."""
        operation_store.migrate(self.runtime_dir / "web_requests.db")
        scope = self.ledger_scope()
        key = idempotency_key.strip()
        state = "REVIEW_REQUIRED"
        rows = {}
        read_at = {}
        proof = None
        recovery = None
        cached = None
        async with self.idempotency_lock(key):
            try:
                plan = self.void_authority.lookup(key) if key and self.void_authority else None
                if type(plan) is VoidPlan and key == plan.key:
                    order = dict(idempotency_key=key, vendor=plan.vendor, amount=plan.minor / 100, tax_id=plan.tax_id)
                    sources = {"erp": ERP_DB_NAME if self.db_oracle_mode else self.erp_url}
                    if len(plan.created) == 2:
                        sources["treasury"] = TREASURY_DB_NAME if self.db_oracle_mode else self.treasury_url
                    if (target in ("both", *sources) and plan.valid_for(plan.run_id, order, sources)
                            and (len(sources) == 1 or self.independent_ledgers())):
                        for name in sources:
                            rows[name] = await self._read_order(order, treasury=name == "treasury")
                            read_at[name] = datetime.now(timezone.utc).isoformat()
                        if scope == self.ledger_scope():
                            saga = SagaCompensator(plan, self.void_authority)
                            proof = saga.readback_proof(rows, read_at)
                            if proof:
                                recovery = VoidRecovery.load(self.runtime_dir / "web_requests.db", plan, order, scope)
                                state = saga.verdict(rows)
            except Exception as exc:
                state = "REVIEW_REQUIRED"
                logger.warning("Recovery evidence unavailable: %s", type(exc).__name__)
            run_id = f"void_{uuid.uuid4().hex[:8]}"
            refs = {"compensation": proof} if proof else {}
            if recovery:
                refs.update(root_run_id=recovery.root, actions=recovery.actions)
            with recovery_lock(self.runtime_dir / "web_requests.db"):
                if recovery and state == "ROLLED_BACK":
                    recovery = VoidRecovery.load(recovery.db, plan, order, scope)
                    cached = recovery.sealed(self.audit_ledger, proof)
                bundle = cached or self.audit_ledger.seal(AuditBundle(
                    run_id=run_id, idempotency_key=key, tool_name="erp.void_voucher",
                    tier_used="Tier0_Protocol", twin_verified=False, reconciliation_rate=0.0,
                    outcome=state, approver_signature="read_only_recovery",
                    evidence_v2=evidence(run_id, "dolibarr-erp-sync", state, reason=reason,
                                         level="LEDGER" if proof else "NONE", refs=refs),
                ))
                if recovery:
                    recovery.apply(bundle)
        return {
            "status": state, "run_id": bundle.run_id, "idempotency_key": key, "reason": reason, "results": rows,
            "root_run_id": recovery.root if recovery else bundle.run_id,
            "actions": recovery.actions if recovery else [], "idempotent_replay": cached is not None,
            "mode": "db_oracle" if self.db_oracle_mode else "ui_playwright", **projection(bundle),
        }


@dataclass
class OrderSettlement:
    """Shared post-submit protocol. Each transition executes under its receiving role."""
    engine: BeeBridgeWorkflowEngine
    run_id: str
    tool: str
    order: dict
    skill: CompiledSkillSpec
    interceptor: Optional[PlaywrightChaosInterceptor]
    sync: bool
    signature: str
    receipt: dict
    heal: Optional[TwinHealOutcome]
    hooks: WorkflowHooks
    approval: str = ""
    existing: bool = False
    finance_grant: str = ""
    next_step: tuple[str, str] = field(default=("scout", "read_order"), init=False)
    books: dict[str, EvidenceRows] = field(default_factory=dict, init=False)
    read_at: dict[str, str] = field(default_factory=dict, init=False)
    finance_receipt: dict | None = field(default=None, init=False)
    finance_skill: CompiledSkillSpec | None = field(default=None, init=False)
    saga: SagaCompensator | None = field(default=None, init=False)
    item: Creation | None = field(default=None, init=False)
    compensation_checked: bool = field(default=False, init=False)
    stopped: dict | None = field(default=None, init=False)
    result: dict | None = field(default=None, init=False)
    erp_id: str = field(default="", init=False)
    receipt_refs: dict = field(default_factory=dict, init=False)
    verified_refs: dict = field(default_factory=dict, init=False)
    recovery: LedgerRecovery | None = field(default=None, init=False)

    scope: tuple = ()
    reader: LedgerReader = field(init=False)

    def __post_init__(self):
        self.reader = LedgerReader(self.engine._read_order, self.engine.reconciler.reconcile)
        if self.hooks.runtime is None:
            self.hooks.runtime = Run(self.engine.runtime_dir / "web_requests.db", self.run_id)
            operation_store.migrate(self.hooks.runtime.db)
        if not self.scope:
            self.scope = self.engine.ledger_scope()
        if self.existing:
            self.recovery = LedgerRecovery.load(self.hooks.runtime.db, self.order, self.scope)
            if self.recovery.resume(self.engine.audit_ledger):
                self.recovery = LedgerRecovery.load(self.hooks.runtime.db, self.order, self.scope)
            if self.recovery.root:
                self.hooks.runtime.root_run_id = self.recovery.root

    def block_replay(self, precheck: dict) -> None:
        """Seal the blocking read and the twin report together, without another write."""
        self.books["erp"] = precheck["erp_rows"]
        self._stop(precheck["reason"], precheck["status"])

    async def advance(self, role: str, event: str) -> None:
        if self.result is not None or (role, event) != self.next_step:
            raise ValueError("Unexpected settlement handoff")
        # Consume before awaiting IO. A duplicate event must not repeat a write.
        self.next_step = ("", "")
        if self.scope != self.engine.ledger_scope() or (
            (self.sync or self.existing) and not self.engine.independent_ledgers()
        ):
            self._stop("Ledger targets changed or are not independently identifiable")
            if role == "auditor":
                self._audit()
            return
        if role == "scout":
            await self._read()
            self.next_step = ("auditor", "reconcile_and_audit_request")
        elif role == "auditor":
            self._audit()
        elif role == "leader":
            self.next_step = ("guardian", "permit_void" if event != "request_treasury" else "permit_treasury")
        elif role == "guardian":
            await self._guard(event)
        elif role == "runner":
            if self.engine.audit_ledger.writes_frozen():
                self._stop("Audit recovery required. Writes frozen.")
                return
            if event == "SYNC_TREASURY":
                self.finance_receipt = await self.engine._sync_treasury(self)
            elif event == "VOID_OWNED" and self.item and self.saga:
                await self.saga.attempt(self.item, self._void)
            else:
                raise ValueError("Unpermitted settlement action")
            self.next_step = ("scout", "read_order")

    async def run(self) -> dict:
        sender = "runner" if not self.existing else "leader"
        while self.result is None:
            role, event = self.next_step
            await self.engine._emit(self.hooks, "swarm_handoff", {
                "run_id": self.run_id, "from_role": sender, "to_role": role, "event": event,
                "role": role, "role_status": "RUNNING",
            })
            t0 = time.perf_counter()
            await self.advance(role, event)
            await self.engine._metric(self.hooks, role, self.result["status"] if self.result else "OK",
                                      0, (time.perf_counter() - t0) * 1000, event)
            sender = role
        return self.result

    @property
    def sources(self) -> dict[str, str]:
        e = self.engine
        sources = {"erp": ERP_DB_NAME if e.db_oracle_mode else e.erp_url}
        if self.sync:
            sources["treasury"] = TREASURY_DB_NAME if e.db_oracle_mode else e.treasury_url
        return sources

    async def _read(self) -> None:
        for target, receipt in (("erp", self.receipt), ("treasury", self.finance_receipt)):
            if target == "treasury" and receipt is None and not self.existing:
                continue
            text = str((receipt or {}).get("receipt_text") or "").strip()
            url = extract_card_url_from_receipt(text)
            rows = await self.reader.read(self.order, treasury=target == "treasury", card_url=url)
            # A lost response permits independent recovery. A malformed reference does not.
            if text:
                origin = self.engine.treasury_url if target == "treasury" else self.engine.erp_url
                rowid = url.removeprefix(f"{origin}/societe/card.php?socid=")
                self.receipt_refs[target] = rowid if card_matches_rows(url, origin, [{"rowid": rowid}]) else ""
                if not self.receipt_refs[target]:
                    rows.complete = False
            if receipt and any(receipt.get(k) for k in ("risk_halt", "approval_halt")):
                self.receipt_refs[target] = ""
            if receipt and receipt.get("did_submit") is False:
                self.receipt_refs[target] = ""
            self.books[target] = rows
            self.read_at[target] = datetime.now(timezone.utc).isoformat()

    def _audit(self) -> None:
        if self.stopped:
            self._finish(**self.stopped)
            return
        if self.saga:
            if self.saga.pending(self.books):
                self.next_step = ("leader", "request_compensation")
            else:
                self._finish(self.saga.verdict(self.books), "Independent compensation lookup")
            return
        erp = self.books["erp"]
        finance = self.books.get("treasury")
        for name, receipt, rows in (("ERP", self.receipt, erp), ("Treasury", self.finance_receipt, finance)):
            if receipt and receipt.get("approval_halt"):
                self._finish("REVIEW_REQUIRED", f"{name} permission changed, review required")
                return
            if receipt and receipt.get("risk_halt"):
                status = "REVIEW_REQUIRED" if rows and rows.complete else "UNVERIFIED"
                self._finish(status, f"{name} risk halt, read-only recovery ({receipt['risk_halt']})")
                return
        try:
            rate, checks = self.reader.reconcile(self.order, erp)
            # A matching row can belong to a concurrent writer. Only a lost
            # response (no submission verdict) can be recovered by readback.
            if not self.existing and not self._sent("CREATE", self.receipt):
                self._finish("REVIEW_REQUIRED", "ERP executor did not submit this order")
                return
            if self.erp_id and str(erp[0]["rowid"]) != self.erp_id:
                self._finish("REVIEW_REQUIRED", "ERP identity changed during settlement")
                return
            self.erp_id = str(erp[0]["rowid"])
            self.verified_refs["erp"] = self.erp_id
            if self.sync and self.finance_receipt is None and (
                finance is None or (finance.complete and not finance)
            ):
                if self.recovery and (reason := self.recovery.mismatch(self.verified_refs)):
                    self._finish("REVIEW_REQUIRED", reason)
                    return
                self.next_step = ("leader", "request_treasury")
                return
            if finance is not None:
                rate, checks = self.reader.reconcile(self.order, erp, finance)
                if self.finance_receipt is not None and not self._sent("SYNC_TREASURY", self.finance_receipt):
                    self._finish("REVIEW_REQUIRED", "Treasury executor did not submit this order")
                    return
                self.verified_refs["treasury"] = str(finance[0]["rowid"])
            if self.recovery:
                if reason := self.recovery.mismatch(self.verified_refs):
                    self._finish("REVIEW_REQUIRED", reason)
                    return
                ledger = self.engine.audit_ledger
                result = self.recovery.replay(ledger, self.verified_refs)
                if self.recovery.pending:
                    result = self.recovery.reconcile(ledger, self.run_id, self.tool, self.skill, self.verified_refs, rate)
                if result:
                    self.result = {**self.order, **result, "erp_rows": erp, "treasury_rows": finance,
                                   "erp_complete": erp.complete, "treasury_complete": finance.complete,
                                   "reconcile_checks": checks}
                    return
        except ReconciliationFailedError as exc:
            self._finish(exc.details["status"], str(exc))
            return

        if self.engine.void_authority is not None and not self.existing and not self.compensation_checked:
            self.next_step = ("leader", "check_compensation")
            return
        self._finish("RECONCILED" if self.existing else "POSTED", "", rate, checks)

    def _sent(self, kind: str, receipt: dict) -> bool:
        return receipt.get("did_submit") is not False and any(
            action.kind == kind and action.phase == "SENDING" and action.action_id == receipt.get("send_action_id")
            for action in self.hooks.runtime.actions
        )

    def _stop(self, reason: str, status: str = "REVIEW_REQUIRED") -> None:
        self.stopped = {"reason": reason, "status": status}
        self.next_step = ("auditor", "reconcile_and_audit_request")

    async def _guard(self, event: str) -> None:
        e = self.engine
        try:
            if event == "permit_void":
                if self.saga is None:
                    candidate = SagaCompensator.prepare(
                        e.void_authority, self.run_id, self.order, self.sources, self.books,
                    )
                    if candidate is None:
                        self.next_step = ("auditor", "reconcile_and_audit_request")
                        self.compensation_checked = True
                        return
                    for c in candidate.plan.created:
                        receipt = self.receipt if c.target == "erp" else self.finance_receipt
                        url = e.erp_url if c.target == "erp" else e.treasury_url
                        card = extract_card_url_from_receipt((receipt or {}).get("receipt_text", ""))
                        if not receipt or receipt.get("did_submit") is not True or str(_card_id(card, url)) != c.rowid:
                            self._stop("No matching creation receipt")
                            return
                    self.saga = candidate
                if e.policy_engine.evaluate("VOID_OWNED", amount=self.order["amount"]) not in ("allow", "ask"):
                    self._stop("Void denied by policy")
                    return
                self.item = self.saga.authorize(self.books)
                if self.item is None:
                    self._stop("Missing or spent void permission")
                    return
                self._reserve_secondary("VOID_OWNED", self.item)
                self.next_step = ("runner", "VOID_OWNED")
                return
            if not e.skill_matches(self.skill, e.erp_url):
                self._stop("Unexpected ERP navigation")
                return
            if not self.sync or (self.existing and self.erp_id != self.finance_grant):
                self._stop("No current treasury permission for this ERP record")
                return
            decision = e.policy_engine.evaluate("SYNC_TREASURY", amount=self.order["amount"])
            verified = self.approval and await e._approved_scope(
                self.approval, self.tool, self.order, True, attempt=self.run_id, skill=self.skill,
                interceptor=self.interceptor, continuation=True,
            )
            if (self.approval and not verified) or intent.gate(decision, bound=bool(verified)) != "ALLOW":
                self._stop("Treasury action requires separate permission")
                return
            blocked = await e._precheck_order(self.run_id, self.order, treasury=True)
            if blocked:
                self.books["treasury"] = blocked["treasury_rows"]
                self._stop(blocked["reason"], blocked["status"])
                return
            self._reserve_secondary("SYNC_TREASURY")
            self.next_step = ("runner", "SYNC_TREASURY")
        except Exception as exc:
            self._stop(f"Permission unavailable: {type(exc).__name__}")

    def treasury_plan(self):
        """ERP verification never covers another ledger. Translate the trusted baseline only."""
        base = self.engine.load_active_skill()
        if self.heal:
            current = self.hooks.stage and self.hooks.stage.current(base, self.skill)
        else:
            current = base == self.skill
        if not current:
            raise ApprovalChanged("ERP baseline changed before treasury sync")
        return self.engine.translate_skill_url(base, self.engine.treasury_url)

    def _reserve_secondary(self, kind, item=None):
        execution = self.hooks.runtime
        tenant = ERP_DB_NAME if item and item.target == "erp" else TREASURY_DB_NAME
        key = intent.identity(tenant, "dolibarr-erp-sync", kind, self.order["idempotency_key"])
        original = item.rowid if item else self.erp_id
        identity = [self.order, self.scope, original]
        if execution.claim(key, kind, intent.digest(identity)):
            raise PermissionError("Secondary action already reserved")
        execution.current.original = original
        plan = self.skill
        if kind == "SYNC_TREASURY":
            self.finance_skill = plan = self.treasury_plan()
        execution.current.authorize([identity, self.run_id, self.signature,
                                     plan.model_dump(mode="json")], execution.deadline)

    async def _void(self, item: Creation) -> dict:
        e = self.engine
        key = self.order["idempotency_key"]
        def check():
            e.audit_ledger.check_write()
            if (self.scope != e.ledger_scope() or item != self.item or
                    e.policy_engine.evaluate("VOID_OWNED", amount=self.order["amount"]) not in ("allow", "ask")):
                raise ApprovalChanged("Void scope changed")
        gate = WriteGate(self.hooks.runtime.current, check)
        gate.dispatch(void_dolibarr_record if e.db_oracle_mode else void_dolibarr_record_via_ui)
        kwargs = dict(rowid=item.rowid, expected=dict(self.order), reason="Authorized compensation",
                      check_write=gate)
        if e.db_oracle_mode:
            return await asyncio.to_thread(void_dolibarr_record, item.source, key, **kwargs)
        return await void_dolibarr_record_via_ui(
            item.source, key, vault=e.vault, secret_handle=e.secret_handle, headless=e.headless, **kwargs,
        )

    def _finish(self, status: str, reason: str, rate: float = 0.0, checks: dict | None = None) -> None:
        heal = self.heal
        if heal and status not in {"POSTED", "ROLLED_BACK"}:
            reason = f"{reason}. Candidate isolated, manual review required."
        proof = self.saga.readback_proof(self.books, self.read_at) if self.saga else None
        if status == "ROLLED_BACK" and not proof:
            status, reason = "REVIEW_REQUIRED", "Missing compensation readback"
        bundle = self.engine._seal_audit_and_memory(
            run_id=self.run_id, eff_key=self.order["idempotency_key"], tool_name=self.tool,
            skill=self.skill, report=(heal.verification_report or None) if heal else None,
            healed=heal is not None, rate=rate,
            approver_sig=self.signature, exec_res=self.receipt, diff_lines=heal.diff_lines if heal else [],
            outcome=status, reason=reason, books=self.books, compensation=proof, runtime=self.hooks.runtime,
        )
        self.result = {
            **self.order, "status": status, "run_id": self.run_id, "reason": reason,
            "receipt_refs": self.receipt_refs, "sync_treasury": self.sync,
            "verified_refs": self.verified_refs,
            "send_refs": {name: receipt["send_action_id"] for name, receipt in (
                ("erp", self.receipt), ("treasury", self.finance_receipt)
            ) if receipt and receipt.get("send_action_id")},
            "role": "auditor", "role_status": "COMPLETED" if rate else status,
            "reconciliation_rate": rate, "reconcile_checks": checks or {},
            **projection(bundle), "rollback_steps": self.saga.steps if self.saga else [],
            "erp_rows": self.books.get("erp", []), "erp_complete": getattr(self.books.get("erp"), "complete", False),
            "treasury_rows": self.books.get("treasury", []),
            "treasury_complete": getattr(self.books.get("treasury"), "complete", None),
            "reconcile_mode": "db_oracle" if self.engine.db_oracle_mode else "ui_playwright",
            "healed": heal is not None and bundle.twin_verified, "skill_version": self.skill.version,
            "evolved_from": heal.evolved_from if heal else (self.skill.evolved_from or ""),
            "twin_passed": heal.twin_passed if heal else "N/A",
            "outbound_prod_calls": heal.outbound_prod_calls if heal else 0,
            "verification_report": heal.verification_report if heal else {},
            "token_used": (heal.prompt_tokens + heal.completion_tokens) if heal else 0,
            "prompt_tokens": heal.prompt_tokens if heal else 0,
            "completion_tokens": heal.completion_tokens if heal else 0,
            "model_name": (heal.model_name or "tier1-zero-token") if heal else "tier1-zero-token",
            "latency_ms": self.receipt.get("latency_ms", 0.0),
            "diff_lines": heal.diff_lines if heal else [],
            "som_screenshot_b64": heal.som_screenshot_b64 if heal else "",
        }
