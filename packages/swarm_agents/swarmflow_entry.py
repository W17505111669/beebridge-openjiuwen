"""Step 14：WorkSwarm SwarmFlow 六角色消息驱动原生编排入口（openjiuwen.agent_teams + InProcessMessager + ConcurrencyGovernor + BudgetLedger）。"""
from __future__ import annotations

import logging

import argparse
import asyncio
import os
import time
import uuid

from contextvars import ContextVar
from copy import copy
from dataclasses import dataclass, field, replace

from packages.swarm_agents.runtime import Run, SnapshotReader, TOOLS
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml
from openjiuwen.agent_teams import InProcessMessager, TeamMemberSpec, TeamRole, TeamSpec
from openjiuwen.agent_teams.messager.base import MessagerTransportConfig
from openjiuwen.agent_teams.schema.events import EventMessage
from openjiuwen.agent_teams.workflow.concurrency import (
    ConcurrencyGovernor,
    ConcurrencyLimits,
    WorkflowAdmission,
)
from openjiuwen.agent_teams.workflow.engine.budget import BudgetLedger
from openjiuwen.agent_teams.workflow.swarmflow_infra import SwarmflowInfra

from packages.openjiuwen_legacy_mcp.audit_facts import evidence, frozen_result, projection
from packages.openjiuwen_legacy_mcp.skill_stage import SkillStage
from packages.openjiuwen_legacy_mcp.fault_catalog import FaultId
from packages.openjiuwen_legacy_mcp.playwright_interceptor import PlaywrightChaosInterceptor
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    ensure_legacy_stack_ready,
)
from packages.openjiuwen_legacy_mcp.errors import (
    AmbiguityHaltError,
    HighRiskApprovalRequiredError,
    LocatorNotFoundError,
)
from packages.openjiuwen_legacy_mcp.jit_compiler import JITSkillCompiler
from packages.openjiuwen_legacy_mcp.metrics import record_self_heal_outcome
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle, CompiledSkillSpec, TwinSnapshot
from packages.openjiuwen_legacy_mcp.tier1_compiled import BrowserSessionManager, Tier1CompiledExecutor
from packages.openjiuwen_legacy_mcp.tier2_multimodal import Tier2MultimodalHealer, meter_replies, RetryBudgetExhausted
from packages.openjiuwen_legacy_mcp.workflow_engine import (
    BeeBridgeWorkflowEngine,
    ERPWriteGate,
    OrderSettlement,
    TwinHealOutcome,
    WorkflowHooks,
)
from packages.twin_sandbox.snapshot_capture import PlaywrightTrafficRecorder, capture_live_twin_snapshot
from packages.twin_sandbox.twin_runner import ShadowTwinSandbox

logger = logging.getLogger(__name__)

TEMPLATE_PATH = Path(__file__).resolve().parent / "agent_templates.yaml"


def load_swarm_topology() -> Dict[str, Any]:
    topo = yaml.safe_load(TEMPLATE_PATH.read_text(encoding="utf-8"))
    if {role: set(config["allowed_tools"]) for role, config in topo["roles"].items()} != TOOLS:
        raise PermissionError("Role tools differ from runtime policy")
    return topo


def build_beebridge_team_spec(
    *,
    budget_tokens: Optional[int] = None,
    llm_model: Optional[str] = None,
    vlm_model: Optional[str] = None,
) -> Tuple[TeamSpec, Dict[str, TeamMemberSpec]]:
    """构造 openjiuwen TeamSpec 与 6 角色 TeamMemberSpec 原生拓扑。"""
    topo = load_swarm_topology()
    eff_budget = int(budget_tokens if budget_tokens is not None else topo.get("token_budget", 50000))
    eff_llm = llm_model or os.getenv("LLM_MODEL_NAME", "qwen-plus")
    eff_vlm = vlm_model or os.getenv("VLM_MODEL_NAME", "qwen3-vl-plus")

    team_spec = TeamSpec(
        team_name=topo["team_name"],
        display_name="BeeBridge 4.0 Self-Healing Legacy MCP Swarm",
        conversation_mode="team",
        leader_member_name="leader",
        language="cn",
        dispatch_mode="swarmflow",
        enable_member_messaging=True,
        evolution_enabled=True,
        metadata={
            "token_budget": eff_budget,
            "progressive_tool_exposure": bool(topo.get("progressive_tool_exposure", True)),
        },
    )

    members: Dict[str, TeamMemberSpec] = {}
    for role_name, cfg in topo["roles"].items():
        role_enum = TeamRole.LEADER if role_name == "leader" else TeamRole.TEAMMATE
        model_choice = (
            eff_vlm
            if role_name == "weaver"
            else (eff_llm if role_name in {"leader", "scout", "guardian"} else "tier1-zero-token")
        )
        members[role_name] = TeamMemberSpec(
            member_name=role_name,
            display_name=role_name.capitalize(),
            desc=cfg["description"],
            prompt=f"Role={role_name}; scope={cfg['permission_scope']}; tools={cfg['allowed_tools']}",
            model_name=model_choice,
            role_type=role_enum,
        )
    return team_spec, members


def build_swarmflow_infra(
    budget_tokens: int = 50000,
    *,
    max_workflows: int = 16,
    max_agents_total: int = 64,
) -> SwarmflowInfra:
    """实例化 openjiuwen 原生 SwarmflowInfra（统一 BudgetLedger 与 ConcurrencyGovernor）。"""
    _, members = build_beebridge_team_spec(budget_tokens=budget_tokens)
    limits = ConcurrencyLimits(max_workflows=max_workflows, agents_per_run=len(members), max_agents_total=max_agents_total)
    governor = ConcurrencyGovernor(limits, agents_per_run_cap=len(members))
    ledger = BudgetLedger(total=budget_tokens)
    return SwarmflowInfra(
        model_resolver=lambda role_name: members[role_name].model_name if role_name in members else "qwen-plus",
        worker_base_spec=members["runner"],
        human_base_spec=members["guardian"],
        concurrency_governor=governor,
        budget=ledger,
        external_cli_agents=(),
        expert_specs=members,
    )


@dataclass
class _SwarmOrderContext:
    run_id: str
    tool_name: str
    raw_payload: Dict[str, Any]
    norm_payload: Dict[str, Any]
    used_skill: CompiledSkillSpec
    admission: WorkflowAdmission
    interceptor: Optional[PlaywrightChaosInterceptor]
    approved_interrupt_id: str
    sync_treasury: bool
    capture_screenshots: bool
    include_screenshot_b64: bool
    hooks: WorkflowHooks
    done_future: asyncio.Future[Dict[str, Any]]
    recorder: PlaywrightTrafficRecorder = field(default_factory=PlaywrightTrafficRecorder)
    browser_mgr: Optional[BrowserSessionManager] = None
    live_page: Any = None
    approver_sig: str = "auto_policy_allow"
    snapshot: Optional[TwinSnapshot] = None
    failed_step: int = 0
    reader: SnapshotReader | None = None
    heal: Optional[TwinHealOutcome] = None
    exec_res: Dict[str, Any] = field(default_factory=dict)
    role_handoffs: List[Dict[str, Any]] = field(default_factory=list)
    settlement: OrderSettlement | None = None


class BeeBridgeSwarmOrchestrator:
    """基于 openjiuwen InProcessMessager + ConcurrencyGovernor + BudgetLedger 的真实六角色协同管道。"""

    def __init__(
        self,
        *,
        runtime_dir: Optional[Path] = None,
        skills_root: Optional[Path] = None,
        erp_url: Optional[str] = None,
        treasury_url: Optional[str] = None,
        budget_tokens: int = 50000,
        max_workflows: int = 16,
        redis_url: Optional[str] = None,
        headless: Optional[bool] = None,
        high_amount_threshold: Optional[float] = None,
        db_oracle_mode: Optional[bool] = None,
        checkpointer: Optional[Any] = None,
        audit_ledger: Optional[Any] = None,
        memory_store: Optional[Any] = None,
    ) -> None:
        from packages.openjiuwen_legacy_mcp.config import get_settings

        cfg = get_settings()
        self.team_spec, self.members = build_beebridge_team_spec(budget_tokens=budget_tokens)
        self._shared_infra = build_swarmflow_infra(budget_tokens=budget_tokens, max_workflows=max_workflows)
        self.engine = BeeBridgeWorkflowEngine(
            runtime_dir=runtime_dir,
            skills_root=skills_root,
            erp_url=erp_url,
            treasury_url=treasury_url,
            redis_url=redis_url if redis_url is not None else cfg.redis_url,
            headless=headless,
            high_amount_threshold=high_amount_threshold,
            db_oracle_mode=db_oracle_mode,
            checkpointer=checkpointer,
            audit_ledger=audit_ledger,
            memory_store=memory_store,
        )
        self.runtime_dir = self.engine.runtime_dir
        self.skills_root = self.engine.skills_root
        self.erp_url = self.engine.erp_url
        self.treasury_url = self.engine.treasury_url
        self.headless = self.engine.headless
        self.vault = self.engine.vault
        self.secret_handle = self.engine.secret_handle
        self.policy = self.engine.policy_engine
        self.checkpointer = self.engine.checkpointer
        self.audit_ledger = self.engine.audit_ledger
        self.memory_store = self.engine.memory_store
        self.evolver = self.engine.evolver
        self.reconciler = self.engine.reconciler
        self._local = ContextVar("swarm_execution", default=None)

    @property
    def infra(self):
        active = self._local.get()
        return active[0] if active else self._shared_infra

    @property
    def messages_log(self):
        active = self._local.get()
        return active[1] if active else []

    @property
    def run_nodes(self):
        active = self._local.get()
        return active[2] if active else []

    def _record_node(self, role: str, status: str, tokens: int, latency_ms: float, detail: str, *, paid=0) -> None:
        if tokens > paid:
            self.infra.budget.add(tokens - paid)
            self.infra.budget.add_phase(role, tokens - paid)
        self.run_nodes.append(
            {
                "role": role,
                "status": status,
                "tokens": tokens,
                "latency_ms": round(latency_ms, 2),
                "detail": detail,
            }
        )

    async def execute_order(
        self,
        payload: Dict[str, Any],
        *,
        tool_name: str = "erp.create_voucher",
        run_id: str = "",
        root_run_id: str = "",
        chaos_faults: Optional[List[FaultId]] = None,
        interceptor: Optional[PlaywrightChaosInterceptor] = None,
        approved_interrupt_id: str = "",
        sync_treasury: bool = True,
        capture_screenshots: bool = True,
        include_screenshot_b64: bool = False,
        hooks: Optional[WorkflowHooks] = None,
    ) -> Dict[str, Any]:
        eff_run = run_id or f"swarm_{uuid.uuid4().hex[:8]}"
        order = self.engine.normalize_order(payload)
        if order is None:
            return {"status": "UNVERIFIED", "run_id": eff_run, "reason": "Incomplete or invalid order"}
        idem_key = order["idempotency_key"]
        async with self.engine.idempotency_lock(idem_key):
            if self.audit_ledger.writes_frozen():
                return frozen_result(eff_run, idem_key)
            governor = self.infra.concurrency_governor
            admission = await governor.admit_workflow()
            if admission is None:
                raise RuntimeError("ConcurrencyGovernor capacity reached: active workflows at cap")
            token = None
            try:
                infra = copy(self._shared_infra)
                infra.budget = BudgetLedger(total=self._shared_infra.budget.total)
                token = self._local.set((infra, [], []))
                execution = Run(self.runtime_dir / "web_requests.db", eff_run, root_run_id,
                                approved_interrupt_id, budget=infra.budget)
                self.engine.bind_replay_events(execution, order)
                stage = SkillStage(eff_run, "dolibarr-erp-sync", self.runtime_dir, self.skills_root)
                async with execution.guard(sync_treasury), stage:
                    result = await self._execute_order_locked(
                        order,
                        eff_run=eff_run, root_run_id=root_run_id,
                        idem_key=idem_key,
                        tool_name=tool_name,
                        chaos_faults=chaos_faults,
                        interceptor=interceptor,
                        approved_interrupt_id=approved_interrupt_id,
                        sync_treasury=sync_treasury,
                        capture_screenshots=capture_screenshots,
                        include_screenshot_b64=include_screenshot_b64,
                        hooks=replace(hooks or WorkflowHooks(), runtime=execution, stage=stage), admission=admission,
                    )
                    execution.finish(result)
                    stage.settle(result)
                    return result
            finally:
                if token is not None:
                    self._local.reset(token)
                await governor.release_workflow(admission.ticket)

    async def _execute_order_locked(
        self,
        payload: Dict[str, Any],
        *,
        eff_run: str, root_run_id: str, admission: WorkflowAdmission,
        idem_key: str,
        tool_name: str = "erp.create_voucher",
        chaos_faults: Optional[List[FaultId]] = None,
        interceptor: Optional[PlaywrightChaosInterceptor] = None,
        approved_interrupt_id: str = "",
        sync_treasury: bool = True,
        capture_screenshots: bool = True,
        include_screenshot_b64: bool = False,
        hooks: Optional[WorkflowHooks] = None,
    ) -> Dict[str, Any]:
        scope = self.engine.ledger_scope()
        if (self.erp_url, self.treasury_url) != scope[:2] or (sync_treasury and not self.engine.independent_ledgers()):
            return self.engine.scope_error(eff_run, payload)
        execution = hooks.runtime
        stage = hooks.stage
        norm_payload = payload
        loop = asyncio.get_running_loop()
        done_future: asyncio.Future[Dict[str, Any]] = loop.create_future()
        active_faults = list(chaos_faults or [])
        eff_interceptor = interceptor or (PlaywrightChaosInterceptor(active_faults) if active_faults else None)
        eff_hooks = hooks or WorkflowHooks()

        ctx = _SwarmOrderContext(
            run_id=eff_run,
            tool_name=tool_name,
            raw_payload=dict(payload),
            norm_payload=norm_payload,
            used_skill=self.engine.load_active_skill(self.erp_url).model_copy(deep=True),
            admission=admission,
            interceptor=eff_interceptor,
            approved_interrupt_id=approved_interrupt_id,
            sync_treasury=sync_treasury,
            capture_screenshots=capture_screenshots,
            include_screenshot_b64=include_screenshot_b64,
            hooks=eff_hooks,
            done_future=done_future,
        )

        messagers: Dict[str, InProcessMessager] = {}
        channel_id = uuid.uuid4().hex
        topic_name = f"beebridge.swarm.{channel_id}"

        def _node_id(role_name: str) -> str:
            return f"{role_name}@{channel_id}"

        async def _publish(sender: str, event_type: str, data: Dict[str, Any]) -> None:
            enriched = {
                **data,
                "role_handoffs": list(ctx.role_handoffs),
                "run_nodes": list(self.run_nodes),
                "budget_spent": self.infra.budget.spent,
                "budget_remaining": self.infra.budget.remaining(),
                "messager_events": len(self.messages_log),
            }
            await messagers[sender].publish(
                topic_name,
                EventMessage(event_type=event_type, sender_id=sender, payload=enriched),
            )
            if eff_hooks.publish_event is not None:
                await eff_hooks.publish_event(event_type, execution.event(enriched))

        async def _handoff(sender: str, target: str, event_type: str, data: Dict[str, Any]) -> None:
            ctx.role_handoffs.append({"from": sender, "to": target, "event": event_type, "run_id": ctx.run_id})
            if eff_hooks.publish_event is not None:
                await eff_hooks.publish_event(
                    "swarm_handoff",
                    execution.event({
                        "run_id": ctx.run_id,
                        "from_role": sender,
                        "to_role": target,
                        "event": event_type,
                        "role": target,
                        "role_status": "RUNNING",
                        "role_handoffs": list(ctx.role_handoffs),
                        "run_nodes": list(self.run_nodes),
                        "budget_spent": self.infra.budget.spent,
                        "budget_remaining": self.infra.budget.remaining(),
                        "messager_events": len(self.messages_log),
                    }),
                )
            await messagers[sender].send(
                _node_id(target),
                EventMessage(event_type=event_type, sender_id=_node_id(sender), payload=data),
            )

        async def _check_budget_or_abort(role: str) -> bool:
            if not self.infra.budget.exhausted:
                return False
            self._record_node(
                role,
                "BUDGET_EXHAUSTED",
                0,
                0.0,
                f"BudgetLedger exhausted ({self.infra.budget.spent}/{self.infra.budget.total})",
            )
            facts = evidence(ctx.run_id, "dolibarr-erp-sync", "BUDGET_EXHAUSTED",
                             skill=ctx.used_skill, reason=f"Budget exhausted before {role}",
                             report=ctx.heal.verification_report if ctx.heal else None)
            facts["action_id"] = execution.action_id
            facts["evidence_refs"]["actions"] = execution.bind({})["actions"]
            bundle = self.audit_ledger.seal(
                AuditBundle(
                    run_id=ctx.run_id,
                    idempotency_key=idem_key,
                    tool_name=ctx.tool_name,
                    tier_used="BudgetGuard", outcome="BUDGET_EXHAUSTED",
                    evidence_v2=facts, twin_verified=facts["twin_state"] == "VERIFIED",
                    reconciliation_rate=0.0,
                    approver_signature=f"budget_exhausted:{role}",
                )
            )
            abort_out = {
                "status": "BUDGET_EXHAUSTED",
                "run_id": ctx.run_id,
                "idempotency_key": idem_key,
                "aborted_role": role,
                **projection(bundle),
                "reason": f"Swarm token budget exhausted before role={role}",
            }
            await _publish(role, "budget_exhausted", abort_out)
            if not ctx.done_future.done():
                ctx.done_future.set_result(abort_out)
            return True

        # --- 1. Leader Handler: 任务分解、Budget 检查、向 Guardian 派单 ---
        async def _leader_p2p(msg: EventMessage) -> None:
            t0 = time.perf_counter()
            async with ctx.admission.agent_gate.acquire():
                await _publish(
                    "leader",
                    "run_started",
                    {"run_id": ctx.run_id, "tool_name": ctx.tool_name, **ctx.norm_payload, "role": "leader", "role_status": "RUNNING"},
                )
                self._record_node(
                    "leader",
                    "OK",
                    0,
                    (time.perf_counter() - t0) * 1000,
                    f"Decomposed {idem_key} & verified budget ({self.infra.budget.remaining()} left)",
                )
                await _publish(
                    "leader",
                    "dispatch_order",
                    {"run_id": ctx.run_id, "idempotency_key": idem_key, **ctx.norm_payload, "role": "leader", "role_status": "RUNNING"},
                )
            await _handoff("leader", "guardian", "policy_check_request", dict(ctx.norm_payload))

        # --- 2. Guardian Handler: 前置风控策略与 Redis GraphInterrupt 门控 ---
        async def _recovery_event(event, data):
            if data.get("source") == "scout" and eff_hooks.publish_event:
                await eff_hooks.publish_event(event, data)

        async def _guardian_p2p(msg: EventMessage) -> None:
            t0 = time.perf_counter()
            halted = False
            pending_out: Optional[Dict[str, Any]] = None
            async with ctx.admission.agent_gate.acquire():
                if msg.event_type == "runtime_gate_halt":
                    pending_out = execution.finish(dict(msg.payload))
                    self._record_node(
                        "guardian",
                        "SUSPENDED",
                        0,
                        (time.perf_counter() - t0) * 1000,
                        f"Runtime gate {pending_out.get('interrupt_id', '')}",
                    )
                    await _publish("guardian", "interrupt_pending", pending_out)
                    if not ctx.done_future.done():
                        ctx.done_future.set_result(pending_out)
                    return

                if msg.event_type == "request_candidate_permit":
                    if await _check_budget_or_abort("guardian"):
                        return
                    if self.engine.authorize_trial(ctx.hooks, ctx.tool_name, ctx.norm_payload, ctx.sync_treasury,
                                                   ctx.used_skill, ctx.interceptor, scope):
                        await _handoff("guardian", "runner", "replay_healed_skill_request", {})
                    else:
                        ctx.settlement = OrderSettlement(
                            self.engine, ctx.run_id, ctx.tool_name, ctx.norm_payload, ctx.used_skill,
                            ctx.interceptor, ctx.sync_treasury, ctx.approver_sig, {"approval_halt": True},
                            ctx.heal, ctx.hooks, ctx.approved_interrupt_id, scope=scope,
                        )
                        await _handoff("guardian", "scout", "read_order", {})
                    return

                halted, pending_out, approver_sig = await self.engine._check_policy_and_interrupt(
                    ctx.run_id, ctx.tool_name, ctx.norm_payload, ctx.approved_interrupt_id,
                    WorkflowHooks(runtime=execution, publish_event=_recovery_event),
                    sync_treasury=ctx.sync_treasury, skill=ctx.used_skill,
                    interceptor=ctx.interceptor, root_run_id=root_run_id,
                )
                ctx.approver_sig = approver_sig
                if halted and pending_out is not None:
                    if pending_out["status"] != "PENDING_APPROVAL":
                        self._record_node("guardian", pending_out["status"], 0, 0.0, pending_out.get("reason", "Replay"))
                        event = "run_completed" if pending_out["status"] in ("POSTED", "RECONCILED") else "reconciliation_pending"
                        await _publish("guardian", event, pending_out)
                        ctx.done_future.set_result(pending_out)
                        return
                    self._record_node(
                        "guardian",
                        "SUSPENDED",
                        0,
                        (time.perf_counter() - t0) * 1000,
                        f"GraphInterrupt {pending_out['interrupt_id']}",
                    )
                    await _publish("guardian", "interrupt_pending", pending_out)
                    if not ctx.done_future.done():
                        ctx.done_future.set_result(pending_out)
                    return
                self._record_node(
                    "guardian",
                    "OK",
                    0,
                    (time.perf_counter() - t0) * 1000,
                    f"Policy cleared ({approver_sig})",
                )
            await _handoff("guardian", "runner", "execute_tier1_request", {"approver_sig": ctx.approver_sig})

        # --- 3. Runner Handler: Tier-1 0 Token Playwright 执行与漂移熔断转交 Scout ---
        async def _release_browser() -> None:
            if ctx.browser_mgr is not None:
                try:
                    await ctx.browser_mgr.__aexit__(None, None, None)
                except Exception as exc:
                    logger.debug("Ignored non-fatal exception: %s", exc)
                ctx.browser_mgr = None
                ctx.live_page = None
                ctx.reader = None

        async def _execute_attempt(msg: EventMessage, t0: float) -> Tuple[str, str, Dict[str, Any]]:
            def check() -> None:
                if ctx.heal and not stage.current(self.engine.load_active_skill(), ctx.used_skill):
                    raise PermissionError("Candidate or baseline changed")
                self.engine.check_order_write(
                    ctx.run_id, ctx.tool_name, ctx.norm_payload, ctx.sync_treasury, ctx.used_skill,
                    ctx.interceptor, ctx.approved_interrupt_id, scope,
                )

            action = execution.current
            gate = ERPWriteGate(action, check)
            executor = Tier1CompiledExecutor(
                vault=self.vault,
                on_event=eff_hooks.on_trace, check_write=gate,
                capture_screenshots=ctx.capture_screenshots,
                include_screenshot_b64=ctx.include_screenshot_b64,
            )
            try:
                gate.start(executor, ctx.live_page, ctx.norm_payload, scope)
                if ctx.heal:
                    stage.begin()
                receipt = await executor.execute(
                    ctx.run_id, ctx.used_skill, ctx.live_page, dict(ctx.norm_payload), secret_handle=self.secret_handle
                )
                ctx.exec_res = gate.outcome(executor, receipt)
                self._record_node(
                    "runner",
                    "OK",
                    0,
                    (time.perf_counter() - t0) * 1000,
                    f"Tier1 v{ctx.used_skill.version} ({msg.event_type})",
                )
                next_handoff = ("scout", "read_order", {})
            except (HighRiskApprovalRequiredError, AmbiguityHaltError) as exc:
                if (action.phase != "AUTHORIZED" or ctx.approved_interrupt_id or ctx.heal
                        or executor.write_phase != "PRE_SUBMIT"):
                    ctx.exec_res = self.engine.failed_attempt(executor, exc)
                    return "scout", "read_order", {}
                action.renew(confirmed_unsent=True)
                pending = await self.engine.runtime_interrupt(
                    executor, ctx.used_skill, exc, ctx.run_id, ctx.tool_name, ctx.norm_payload, ctx.sync_treasury, scope,
                    ctx.interceptor,
                )
                if pending is None:
                    ctx.exec_res = self.engine.failed_attempt(executor, exc)
                    return "scout", "read_order", {}
                self._record_node("runner", "HALTED", 0, (time.perf_counter() - t0) * 1000,
                                  f"Gate halt -> {pending['interrupt_id']}")
                next_handoff = ("guardian", "runtime_gate_halt", pending)
            except LocatorNotFoundError as exc:
                if (action.phase == "AUTHORIZED" and not ctx.approved_interrupt_id and ctx.heal is None
                        and executor.write_phase == "PRE_SUBMIT" and not gate.started and not executor._sent_request
                        and self.engine.can_replay(ctx.used_skill, exc)):
                    action.renew(confirmed_unsent=True)
                    ctx.reader = SnapshotReader.bind(capture_live_twin_snapshot, ctx.live_page, ctx.recorder,
                                                     self.vault.registered_plaintexts())
                    failed_step = exc.details["failed_step"]
                    self._record_node("runner", "DRIFT_HALT", 0, (time.perf_counter() - t0) * 1000, f"Drift step={failed_step}")
                    next_handoff = (
                        "scout",
                        "capture_twin_snapshot_request",
                        {"failed_step": failed_step, "error_code": exc.code.value, "error": str(exc)},
                    )
                else:
                    ctx.exec_res = self.engine.failed_attempt(executor, exc)
                    next_handoff = ("scout", "read_order", {})
            except Exception as exc:
                logger.warning("ERP execution interrupted: %s", type(exc).__name__)
                ctx.exec_res = self.engine.failed_attempt(executor, exc)
                next_handoff = ("scout", "read_order", {})
            return next_handoff

        async def _runner_p2p(msg: EventMessage) -> None:
            t0 = time.perf_counter()
            async with ctx.admission.agent_gate.acquire():
                if scope != self.engine.ledger_scope() or not self.engine.skill_matches(ctx.used_skill, scope[0]):
                    ctx.done_future.set_result(self.engine.scope_error(ctx.run_id, ctx.norm_payload))
                    return
                await asyncio.to_thread(ensure_legacy_stack_ready, 25.0)
                blocked = await self.engine._precheck_order(ctx.run_id, ctx.norm_payload)
                if blocked:
                    self._record_node("runner", blocked["status"], 0, 0.0, blocked["reason"])
                    if ctx.heal is None:
                        await _publish("runner", "reconciliation_pending", blocked)
                        ctx.done_future.set_result(blocked)
                        return
                    next_handoff = ("auditor", "reconcile_and_audit_request", {})
                else:
                    ctx.browser_mgr = BrowserSessionManager(
                        headless=self.headless, action_page=True,
                        interceptor=ctx.interceptor,
                        dolibarr_login={"base_url": scope[0], "vault": self.vault, "secret_handle": self.secret_handle},
                    )
                    ctx.live_page = await ctx.browser_mgr.__aenter__()
                    ctx.recorder.attach(ctx.live_page)
                    if scope != self.engine.ledger_scope() or not self.engine.skill_matches(ctx.used_skill, scope[0]):
                        ctx.done_future.set_result(self.engine.scope_error(ctx.run_id, ctx.norm_payload))
                        return
                    next_handoff = await _execute_attempt(msg, t0)
                if blocked or next_handoff[1] == "read_order":
                    ctx.settlement = OrderSettlement(
                        self.engine, ctx.run_id, ctx.tool_name, ctx.norm_payload, ctx.used_skill,
                        ctx.interceptor, ctx.sync_treasury, ctx.approver_sig, ctx.exec_res or {},
                        ctx.heal, ctx.hooks, ctx.approved_interrupt_id, scope=scope,
                    )
                    if blocked:
                        ctx.settlement.block_replay(blocked)
                if next_handoff[1] != "capture_twin_snapshot_request":
                    await _release_browser()
            await _handoff("runner", *next_handoff)

        # --- 4. Scout Handler: 故障抓拍脱敏快照 (DOM/CSS/Canvas/SoM/HAR) ---
        async def _scout_p2p(msg: EventMessage) -> None:
            t0 = time.perf_counter()
            async with ctx.admission.agent_gate.acquire():
                failed_step = int(msg.payload.get("failed_step", 11))
                error_code = str(msg.payload.get("error_code", "BB_E002_LOCATOR_NOT_FOUND"))
                if ctx.reader is None:
                    raise PermissionError("No authorized snapshot reader")
                ctx.failed_step = failed_step
                ctx.snapshot = await ctx.reader.capture(
                    snapshot_id=f"twin_snap_{uuid.uuid4().hex[:6]}",
                    failed_step_id=failed_step,
                    error_code=error_code,
                )
                ctx.reader = None
                # The snapshot is self-contained. Rechecking the ledger needs a free browser slot.
                await _release_browser()
                self._record_node(
                    "scout",
                    "OK",
                    0,
                    (time.perf_counter() - t0) * 1000,
                    f"Captured {ctx.snapshot.snapshot_id} (0 secrets)",
                )
                await _publish(
                    "scout",
                    "twin_snapshot_ready",
                    {
                        "run_id": ctx.run_id,
                        "snapshot_id": ctx.snapshot.snapshot_id,
                        "som_marks_count": len(ctx.snapshot.som_marks),
                        "som_screenshot_b64": ctx.snapshot.som_screenshot_b64,
                        "role": "scout",
                        "role_status": "COMPLETED",
                    },
                )
            await _handoff("scout", "weaver", "heal_in_twin_request", {"snapshot_id": ctx.snapshot.snapshot_id})

        # --- 5. Weaver Handler: 断网影子沙箱 VLM 自愈 + JIT 编译 + 3/3 形式化回归 ---
        async def _weaver_p2p(msg: EventMessage) -> None:
            t0 = time.perf_counter()
            async with ctx.admission.agent_gate.acquire():
                if await _check_budget_or_abort("weaver"):
                    return
                assert ctx.snapshot is not None
                twin = ShadowTwinSandbox(healer=Tier2MultimodalHealer())
                try:
                    before = self.infra.budget.spent
                    with meter_replies(self.infra.budget):
                        patch = await twin.run_offline_healing(
                            ctx.snapshot, ctx.used_skill.model_copy(deep=True),
                            registered_secrets=self.vault.registered_plaintexts(),
                        )
                    evolved_from_ver = ctx.used_skill.version
                    evolved, diff_lines = JITSkillCompiler().compile_candidate(ctx.used_skill, patch, stage, failed_step=ctx.failed_step)
                    twin_cases = [
                        {"idempotency_key": f"TW1-{uuid.uuid4().hex[:5]}", "vendor": "TwinCaseA", "amount": 1200.0, "tax_id": "TA1"},
                        {"idempotency_key": f"TW2-{uuid.uuid4().hex[:5]}", "vendor": "TwinCaseB", "amount": 48000.0, "tax_id": "TA2"},
                        {"idempotency_key": f"TW3-{uuid.uuid4().hex[:5]}", "vendor": "TwinCaseC", "amount": 9500.5, "tax_id": "TA3"},
                    ]
                    bound_report = await stage.verify(twin, ctx.snapshot, evolved, twin_cases)
                except RetryBudgetExhausted:
                    if await _check_budget_or_abort("weaver"):
                        return
                    raise
                except Exception:
                    record_self_heal_outcome("failed")
                    raise
                record_self_heal_outcome("compiled" if stage.twin == "VERIFIED" else "fallback")
                twin_passed = f"{bound_report['passed_count']}/{bound_report['total_count']}"
                ctx.used_skill = evolved
                ctx.heal = TwinHealOutcome(
                    evolved_skill=evolved,
                    diff_lines=diff_lines,
                    twin_passed=twin_passed,
                    prompt_tokens=int(patch.prompt_tokens),
                    completion_tokens=int(patch.completion_tokens),
                    model_name=str(patch.model_name),
                    som_screenshot_b64=ctx.snapshot.som_screenshot_b64,
                    outbound_prod_calls=bound_report["outbound_prod_calls"],
                    verification_report=bound_report,
                    evolved_from=evolved.evolved_from or evolved_from_ver,
                )
                total_tok = int(patch.prompt_tokens + patch.completion_tokens)
                self._record_node("weaver", "COMPLETED", total_tok, (time.perf_counter() - t0) * 1000, f"Twin {twin_passed} -> v{evolved.version}",
                                  paid=self.infra.budget.spent - before)
                await _publish(
                    "weaver",
                    "twin_healed" if stage.twin == "VERIFIED" else "twin_failed",
                    {
                        "run_id": ctx.run_id,
                        "new_version": evolved.version,
                        "evolved_from": evolved.evolved_from or evolved_from_ver,
                        "twin_passed": twin_passed,
                        "prompt_tokens": int(patch.prompt_tokens),
                        "completion_tokens": int(patch.completion_tokens),
                        "model_name": str(patch.model_name),
                        "diff_lines": diff_lines,
                        "som_screenshot_b64": ctx.snapshot.som_screenshot_b64,
                        "outbound_prod_calls": bound_report["outbound_prod_calls"],
                        "verification_report": dict(bound_report),
                        "role": "weaver",
                        "role_status": "HEALED" if stage.twin == "VERIFIED" else "FAILED",
                    },
                )
            await _handoff("weaver", "guardian", "request_candidate_permit", {"new_version": ctx.used_skill.version})

        # Zero-token settlement must still run after model budget exhaustion.
        async def _settle_p2p(role: str, msg: EventMessage) -> None:
            flow = ctx.settlement
            if flow is None:
                raise ValueError("Missing settlement")
            t0 = time.perf_counter()
            async with ctx.admission.agent_gate.acquire():
                await flow.advance(role, msg.event_type)
                out = flow.result
                self._record_node(role, out["role_status"] if out else "OK", 0,
                                  (time.perf_counter() - t0) * 1000, msg.event_type)
            if out is None:
                await _handoff(role, *flow.next_step, {})
                return
            out.update(
                budget_spent=self.infra.budget.spent, budget_remaining=self.infra.budget.remaining(),
                governor_ticket=ctx.admission.ticket, role_handoffs=list(ctx.role_handoffs),
                run_nodes=list(self.run_nodes), messager_events=len(self.messages_log),
                run_tree=self.render_run_tree(eff_run),
            )
            execution.finish(out)
            audit_event = "audit_committed" if out["audit_status"] == "SEALED" else "audit_pending"
            await _publish("auditor", audit_event, {"bundle_sha256": out["audit_sha256"], **out})
            event = {"POSTED": "run_completed", "ROLLED_BACK": "saga_rolled_back"}.get(
                out["status"], "reconciliation_pending",
            )
            await _publish("auditor", event, out)
            if not ctx.done_future.done():
                ctx.done_future.set_result(out)

        role_handlers = {
            "leader": _leader_p2p,
            "guardian": _guardian_p2p,
            "runner": _runner_p2p,
            "scout": _scout_p2p,
            "weaver": _weaver_p2p,
            "auditor": None,
        }

        try:
            for role, handler in role_handlers.items():
                m = InProcessMessager(config=MessagerTransportConfig(node_id=_node_id(role), team_name=self.team_spec.team_name))
                messagers[role] = m
                await m.start()

                async def _on_topic(msg: EventMessage, r: str = role) -> None:
                    self.messages_log.append({"receiver": r, "channel": "pubsub", "sender": msg.sender_id, "event": msg.event_type})

                async def _on_p2p(msg: EventMessage, r: str = role, h=handler) -> None:
                    self.messages_log.append(
                        {"receiver": r, "channel": "p2p", "sender": msg.sender_id, "event": msg.event_type, "payload": msg.payload}
                    )
                    try:
                        if ctx.settlement is not None:
                            await _settle_p2p(r, msg)
                        elif h is not None:
                            await h(msg)
                        else:
                            raise ValueError("Unexpected audit request")
                    except (Exception, asyncio.CancelledError) as exc:
                        if not ctx.done_future.done():
                            ctx.done_future.set_exception(exc)

                await m.subscribe(topic_name, _on_topic)
                await m.register_direct_message_handler(_on_p2p)
            await messagers["leader"].send(
                _node_id("leader"),
                EventMessage(event_type="start_order", sender_id="coordinator", payload=dict(norm_payload)),
            )
            out = await ctx.done_future
            out["budget_spent"] = self.infra.budget.spent
            out["budget_remaining"] = self.infra.budget.remaining()
            out["governor_ticket"] = admission.ticket
            out["role_handoffs"] = list(ctx.role_handoffs)
            out["run_nodes"] = list(self.run_nodes)
            out["messager_events"] = len(self.messages_log)
            out["run_tree"] = self.render_run_tree(eff_run)
            return out
        finally:
            await _release_browser()
            for m in messagers.values():
                for op in (m.unregister_direct_message_handler, lambda: m.unsubscribe(topic_name), m.stop):
                    try:
                        await op()
                    except Exception as _exc:
                        logger.debug("Ignored non-fatal exception: %s", _exc)

    def render_run_tree(self, run_id: str) -> str:
        """渲染可审计的 WorkSwarm SwarmFlow 运行树文本视图。"""
        lines = [
            f"WorkSwarm Team `{self.team_spec.team_name}` [run_id={run_id}] "
            f"(budget={self.infra.budget.spent}/{self.infra.budget.total}, msgs={len(self.messages_log)})"
        ]
        for idx, node in enumerate(self.run_nodes):
            branch = "└──" if idx == len(self.run_nodes) - 1 else "├──"
            lines.append(
                f"  {branch} [{node['role']}] status={node['status']} tokens={node['tokens']} "
                f"latency={node['latency_ms']}ms | {node['detail']}"
            )
        return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="BeeBridge 4.0 WorkSwarm SwarmFlow Entrypoint")
    parser.add_argument("--dry-run", action="store_true", help="Print 6-role SwarmFlow TeamSpec topology and budget")
    parser.add_argument("--verify-topology", action="store_true", help="Validate SwarmflowInfra and 6 TeamMemberSpec definitions")
    parser.add_argument("--budget", type=int, default=50000, help="Team token budget")
    args = parser.parse_args()

    team_spec, members = build_beebridge_team_spec(budget_tokens=args.budget)
    infra = build_swarmflow_infra(budget_tokens=args.budget)
    if args.dry_run or args.verify_topology:
        roles = ",".join(members.keys())
        logger.info("SWARM_TEAM=%s BUDGET=%s ROLES=%s", team_spec.team_name, infra.budget.total, roles)
        for name, spec in members.items():
            logger.info("  - %s (%s): model=%s | %s", name, spec.role_type.value, spec.model_name, spec.desc)


if __name__ == "__main__":
    main()
