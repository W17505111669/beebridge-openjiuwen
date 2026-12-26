"""openJiuwen DeepAgentRail 通用遗产系统虚拟化插件栈（BeeBridgeLegacyMCPRail + SkillUseRail + ExternalMemoryRail）。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.rails.skills.skill_use_rail import SkillUseRail

from packages.openjiuwen_legacy_mcp import intent
from packages.openjiuwen_legacy_mcp.audit_facts import evidence, projection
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
        self.checkpointer = checkpointer or PersistentInterruptCheckpointer()
        policy_root = getattr(getattr(self.checkpointer, "store_path", None), "parent", None)
        if audit_ledger:
            policy_root = audit_ledger.ledger_path.parent
        self.policy_engine = policy_engine or PolicyEngine(runtime_dir=policy_root)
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
        if self.audit_ledger and tool_name not in {"erp.void_voucher", "finance.reconcile_ledger"}:
            self.audit_ledger.check_write()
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

        approved_id = str(args.pop("approved_interrupt_id", "") or "")
        key = str(args.get("idempotency_key") or "").strip()
        session = getattr(getattr(ctx, "session", None), "session_id", "")
        session_id = str(session() if callable(session) else session)
        run_id = str(args.get("run_id") or session_id or "rail_run")
        verdict = intent.gate(decision, bound=False)
        if verdict == "DENY" or (not key and (approved_id or verdict == "PENDING_APPROVAL"
                                              or tool_name.startswith(("erp.", "desktop.", "dolibarr.")))):
            raise PermissionError(f"Policy denied or missing order: {tool_name}")

        if approved_id or verdict == "PENDING_APPROVAL":
            scope = intent.scope("rail:" + self.skill_id, tool_name, key,
                                 plan=[session_id, args], skill=self.skill_id, threshold=self.policy_engine.high_amount_threshold)
            if approved_id:
                rec = await self.checkpointer.claim_approval(
                    approved_id, tool=tool_name, key=key, scope=scope, root=run_id, attempt=run_id,
                )
                if not rec or intent.gate(decision, bound=True) != "ALLOW":
                    raise PermissionError("Approval is invalid or already used")
                ctx.extra["approved_interrupt"] = rec.model_dump()
                return
            rec = await self.checkpointer.asuspend(
                run_id=run_id,
                idempotency_key=key,
                tool_name=tool_name,
                reason=f"PolicyEngine gate=ask (amount={amount}, first_l2={is_first_l2}, ambiguous={is_ambiguous})",
                risk_level="high",
                step_index=int(args.get("step_index", 11)),
                payload={"arguments": args, "write_phase": "PRE_SUBMIT", "intent": scope},
            )
            ctx.extra["suspended_interrupt_id"] = rec.interrupt_id
            raise self.checkpointer.to_graph_interrupt(rec)

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        tool_name, args = _extract_tool_call_info(ctx)
        sig = str(args.get("experience_signature") or f"{tool_name}:tier1")
        self.lifecycle_log.append({"event": "after_tool_call", "tool_name": tool_name, "signature": sig})

        if self.audit_ledger is not None and tool_name:
            run_id = str(args.get("run_id") or "rail_run")
            idem_key = str(args.get("idempotency_key") or "")
            approver_sig = str(ctx.extra.get("approved_interrupt", {}).get("approver_signature", "auto_policy_allow"))
            bundle = self.audit_ledger.seal(
                AuditBundle(
                    run_id=run_id,
                    idempotency_key=idem_key,
                    tool_name=tool_name,
                    tier_used=str(args.get("tier_used", "Tier1_Compiled")),
                    twin_verified=False, reconciliation_rate=None, outcome="UNVERIFIED",
                    evidence_v2=evidence(run_id, self.skill_id, "UNVERIFIED", reason="Tool callback only"),
                    approver_signature=approver_sig,
                )
            )

            ctx.extra.update(projection(bundle))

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
