"""openJiuwen DeepAgentRail 通用遗产系统虚拟化插件栈（BeeBridgeLegacyMCPRail + SkillUseRail + ExternalMemoryRail）。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.rails.memory.external_memory_rail import ExternalMemoryRail
from openjiuwen.harness.rails.skills.skill_use_rail import SkillUseRail

from packages.openjiuwen_legacy_mcp.audit_ledger import (
    AuditLedger,
    ExternalMemoryStore,
    create_beebridge_external_memory_rail,
)
from packages.openjiuwen_legacy_mcp.saga_checkpointer import (
    PersistentInterruptCheckpointer,
    PolicyEngine,
)
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle


def _extract_tool_call_info(ctx: AgentCallbackContext) -> tuple[str, Dict[str, Any]]:
    inputs = ctx.inputs
    if isinstance(inputs, dict):
        tool_name = str(inputs.get("tool_name") or inputs.get("name") or "")
        args = inputs.get("arguments") or inputs.get("args") or inputs.get("input") or {}
        if isinstance(args, dict):
            return tool_name, dict(args)
        return tool_name, {}
    tool_call = getattr(inputs, "tool_call", None)
    if tool_call is not None:
        tname = str(getattr(tool_call, "name", "") or "")
        targs = getattr(tool_call, "arguments", {}) or {}
        return tname, dict(targs) if isinstance(targs, dict) else {}
    tool_name = str(getattr(inputs, "tool_name", "") or "")
    return tool_name, {}


class BeeBridgeLegacyMCPRail(DeepAgentRail):
    """遵循 openjiuwen DeepAgentRail 生命周期钩子的通用遗产系统防错拦截插件（可 3 行挂载至任意 Agent）。"""

    rail_name = "openjiuwen-legacy-mcp"

    def __init__(
        self,
        *,
        policy_engine: Optional[PolicyEngine] = None,
        checkpointer: Optional[PersistentInterruptCheckpointer] = None,
        memory_store: Optional[ExternalMemoryStore] = None,
        audit_ledger: Optional[AuditLedger] = None,
        skill_id: str = "dolibarr-erp-sync",
    ) -> None:
        super().__init__()
        self.policy_engine = policy_engine or PolicyEngine()
        self.checkpointer = checkpointer or PersistentInterruptCheckpointer()
        self.memory_store = memory_store or ExternalMemoryStore()
        self.audit_ledger = audit_ledger
        self.skill_id = skill_id
        self.mounted_agent: Any = None
        self.lifecycle_log: List[Dict[str, Any]] = []

    def init(self, agent: Any) -> None:
        self.mounted_agent = agent
        self.lifecycle_log.append({"event": "init", "agent": getattr(agent, "name", str(type(agent).__name__))})

    def uninit(self, agent: Any) -> None:
        self.lifecycle_log.append({"event": "uninit", "agent": getattr(agent, "name", str(type(agent).__name__))})
        self.mounted_agent = None

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        ctx.extra["beebridge_rail_active"] = True
        self.lifecycle_log.append({"event": "before_invoke"})

    async def after_invoke(self, ctx: AgentCallbackContext) -> None:
        self.lifecycle_log.append({"event": "after_invoke"})

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        tool_name, args = _extract_tool_call_info(ctx)
        if not tool_name:
            return
        amount = float(args.get("amount", 0.0) or 0.0)
        is_first_l2 = bool(args.get("is_first_l2_heal", False))
        is_ambiguous = bool(args.get("is_ambiguous", False))
        decision = self.policy_engine.evaluate(
            tool_name,
            amount=amount,
            is_first_l2_heal=is_first_l2,
            is_ambiguous=is_ambiguous,
        )
        self.lifecycle_log.append({"event": "before_tool_call", "tool_name": tool_name, "decision": decision})
        ctx.extra["last_tool_name"] = tool_name
        ctx.extra["last_tool_args"] = args

        if decision == "deny":
            raise PermissionError(f"PolicyEngine denied high-risk tool call: {tool_name}")

        if decision == "ask":
            approved_id = str(args.get("approved_interrupt_id", "") or "")
            if approved_id:
                rec = await self.checkpointer.aget(approved_id)
                if rec.status == "APPROVED":
                    ctx.extra["approved_interrupt"] = rec.model_dump()
                    return
            run_id = str(args.get("run_id") or getattr(ctx.session, "session_id", lambda: "rail_run")())
            rec = await self.checkpointer.asuspend(
                run_id=run_id,
                idempotency_key=str(args.get("idempotency_key", run_id)),
                tool_name=tool_name,
                reason=f"PolicyEngine gate=ask (amount={amount}, first_l2={is_first_l2}, ambiguous={is_ambiguous})",
                risk_level="high",
                step_index=int(args.get("step_index", 11)),
                payload=args,
            )
            ctx.extra["suspended_interrupt_id"] = rec.interrupt_id
            raise self.checkpointer.to_graph_interrupt(rec)

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        tool_name, args = _extract_tool_call_info(ctx)
        sig = str(args.get("experience_signature") or f"{tool_name}:tier1")
        fault_code = str(args.get("fault_code") or "NONE")
        self.memory_store.record_outcome(sig, self.skill_id, fault_code, success=True)
        self.lifecycle_log.append({"event": "after_tool_call", "tool_name": tool_name, "signature": sig})

        if self.audit_ledger is not None and tool_name:
            run_id = str(args.get("run_id") or "rail_run")
            idem_key = str(args.get("idempotency_key") or run_id)
            approver_sig = str(ctx.extra.get("approved_interrupt", {}).get("approver_signature", "auto_policy_allow"))
            self.audit_ledger.append(
                AuditBundle(
                    run_id=run_id,
                    idempotency_key=idem_key,
                    tool_name=tool_name,
                    tier_used=str(args.get("tier_used", "Tier1_Compiled")),
                    twin_verified=bool(args.get("twin_verified", True)),
                    reconciliation_rate=float(args.get("reconciliation_rate", 1.0)),
                    approver_signature=approver_sig,
                )
            )

    async def on_tool_exception(self, ctx: AgentCallbackContext) -> None:
        tool_name, args = _extract_tool_call_info(ctx)
        sig = str(args.get("experience_signature") or f"{tool_name}:failed")
        fault_code = str(args.get("fault_code") or "RUNTIME_ERROR")
        entry = self.memory_store.record_outcome(sig, self.skill_id, fault_code, success=False)
        self.lifecycle_log.append(
            {
                "event": "on_tool_exception",
                "tool_name": tool_name,
                "signature": sig,
                "memory_status": entry.status,
                "error": str(ctx.exception or ""),
            }
        )


def build_beebridge_rail_stack(
    skills_dir: Path | str,
    *,
    policy_engine: Optional[PolicyEngine] = None,
    checkpointer: Optional[PersistentInterruptCheckpointer] = None,
    memory_store: Optional[ExternalMemoryStore] = None,
    audit_ledger: Optional[AuditLedger] = None,
    evolution_store: Any = None,
) -> Dict[str, Any]:
    """一键构建 openjiuwen 三重核心 Rail 栈：DeepAgentRail + SkillUseRail + ExternalMemoryRail。"""
    mem_store = memory_store or ExternalMemoryStore()
    return {
        "legacy_mcp_rail": BeeBridgeLegacyMCPRail(
            policy_engine=policy_engine,
            checkpointer=checkpointer,
            memory_store=mem_store,
            audit_ledger=audit_ledger,
        ),
        "skill_use_rail": SkillUseRail(
            skills_dir=str(skills_dir),
            skill_mode="auto_list",
            evolution_store=evolution_store,
        ),
        "external_memory_rail": create_beebridge_external_memory_rail(store=mem_store),
    }
