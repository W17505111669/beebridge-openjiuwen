"""Domain-agnostic 6-role SwarmSkill runner wired directly to openjiuwen.agent_teams."""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from openjiuwen.agent_teams import InProcessMessager
from openjiuwen.agent_teams.messager.base import MessagerTransportConfig
from openjiuwen.agent_teams.schema.events import EventMessage

from openjiuwen_swarmskill_ops.loader import (
    SwarmSkillDefinition,
    build_swarmflow_infra,
    load_swarmskill_definition,
)

PolicyCheckFn = Callable[[Dict[str, Any], bool], Awaitable[Dict[str, Any]]]
RunCompiledFn = Callable[[Dict[str, Any], Optional[Dict[str, Any]]], Awaitable[Dict[str, Any]]]
DiagnoseFaultFn = Callable[[Dict[str, Any], str], Awaitable[Dict[str, Any]]]
ShadowHealFn = Callable[[Dict[str, Any], Dict[str, Any]], Awaitable[Dict[str, Any]]]
AuditLedgerFn = Callable[[Dict[str, Any], Dict[str, Any]], Awaitable[Dict[str, Any]]]


async def _default_policy_check(payload: Dict[str, Any], approved: bool) -> Dict[str, Any]:
    amount = float(payload.get("amount", 0.0))
    threshold = float(payload.get("hitl_threshold", 10000.0))
    if amount > threshold and not approved:
        return {"allow": False, "reason": f"amount {amount} > threshold {threshold}", "tokens": 60}
    return {"allow": True, "reason": "policy_cleared", "tokens": 40}


async def _default_run_compiled(payload: Dict[str, Any], patch: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if payload.get("simulate_fault") and not patch:
        return {"ok": False, "error": f"LocatorNotFound: {payload.get('simulate_fault')}", "tokens": 0}
    return {"ok": True, "record_id": payload.get("task_id", "OPS-1"), "tokens": 0, "patched": bool(patch)}


async def _default_diagnose(payload: Dict[str, Any], error: str) -> Dict[str, Any]:
    return {"root_cause": error, "candidate_target": payload.get("fallback_selector", "[data-action='submit']"), "tokens": 180}


async def _default_shadow_heal(payload: Dict[str, Any], diagnosis: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "verified": True,
        "outbound_writes": 0,
        "patch": {"selector": diagnosis.get("candidate_target", "[data-action='submit']")},
        "tokens": 420,
    }


async def _default_audit(payload: Dict[str, Any], exec_res: Dict[str, Any]) -> Dict[str, Any]:
    if payload.get("simulate_divergence"):
        return {"balanced": False, "compensated": True, "tokens": 0}
    return {"balanced": True, "compensated": False, "tokens": 0}


@dataclass
class OpsHooks:
    policy_check: PolicyCheckFn = _default_policy_check
    run_compiled: RunCompiledFn = _default_run_compiled
    diagnose_fault: DiagnoseFaultFn = _default_diagnose
    shadow_heal: ShadowHealFn = _default_shadow_heal
    audit_consistency: AuditLedgerFn = _default_audit


@dataclass
class OpsExecutionResult:
    run_id: str
    status: str
    governor_ticket: str
    budget_spent: int
    budget_remaining: int
    messager_events: int
    role_handoffs: List[Dict[str, str]] = field(default_factory=list)
    run_nodes: List[Dict[str, Any]] = field(default_factory=list)
    patch_applied: Optional[Dict[str, Any]] = None
    reason: str = ""
    latency_ms: float = 0.0


class SelfHealingOpsRunner:
    """Runs generic operational tasks across the 6-role InProcessMessager topology."""

    def __init__(
        self,
        *,
        budget_tokens: int = 50000,
        max_workflows: int = 8,
        definition: Optional[SwarmSkillDefinition] = None,
    ) -> None:
        self.definition = definition or load_swarmskill_definition()
        self.team_spec, self.members, self.infra = build_swarmflow_infra(
            self.definition,
            budget_tokens=budget_tokens,
            max_workflows=max_workflows,
        )

    async def execute_task(
        self,
        payload: Dict[str, Any],
        *,
        run_id: str = "",
        approved: bool = False,
        hooks: Optional[OpsHooks] = None,
    ) -> OpsExecutionResult:
        t_start = time.perf_counter()
        eff_run = run_id or f"opswarm_{uuid.uuid4().hex[:8]}"
        eff_hooks = hooks or OpsHooks()

        admission = await self.infra.concurrency_governor.admit_workflow()
        if admission is None:
            raise RuntimeError("ConcurrencyGovernor capacity reached")

        loop = asyncio.get_running_loop()
        done: asyncio.Future[OpsExecutionResult] = loop.create_future()
        messagers: Dict[str, InProcessMessager] = {}
        topic_name = f"swarmskill.ops.{eff_run}"
        handoffs: List[Dict[str, str]] = []
        run_nodes: List[Dict[str, Any]] = []
        messages_log: List[Dict[str, Any]] = []
        patch_holder: Dict[str, Any] = {}
        exec_holder: Dict[str, Any] = {}

        def _nid(role: str) -> str:
            return f"{role}@{eff_run}"

        def _spend(role: str, tokens: int) -> None:
            if tokens > 0:
                self.infra.budget.add(tokens)
                self.infra.budget.add_phase(role, tokens)

        async def _handoff(sender: str, target: str, event: str, data: Dict[str, Any]) -> None:
            handoffs.append({"from": sender, "to": target, "event": event})
            await messagers[sender].publish(
                topic_name,
                EventMessage(event_type="handoff", sender_id=_nid(sender), payload={"to": target, "event": event}),
            )
            await messagers[sender].send(
                _nid(target),
                EventMessage(event_type=event, sender_id=_nid(sender), payload=data),
            )

        async def _leader(msg: EventMessage) -> None:
            if msg.event_type == "START":
                run_nodes.append({"role": "leader", "status": "OK", "event": "TASK_PLANNED"})
                await _handoff("leader", "guardian", "TASK_PLANNED", msg.payload)
                return
            if not done.done():
                done.set_result(
                    OpsExecutionResult(
                        run_id=eff_run,
                        status=str(msg.payload.get("status", msg.event_type)),
                        governor_ticket=admission.ticket,
                        budget_spent=self.infra.budget.spent,
                        budget_remaining=self.infra.budget.remaining(),
                        messager_events=len(messages_log),
                        role_handoffs=handoffs,
                        run_nodes=run_nodes,
                        patch_applied=patch_holder.get("patch"),
                        reason=str(msg.payload.get("reason", "")),
                        latency_ms=round((time.perf_counter() - t_start) * 1000, 2),
                    )
                )

        async def _guardian(msg: EventMessage) -> None:
            check = await eff_hooks.policy_check(msg.payload, approved)
            _spend("guardian", int(check.get("tokens", 0)))
            if not check.get("allow", False):
                run_nodes.append({"role": "guardian", "status": "SUSPENDED", "reason": check.get("reason", "")})
                await _handoff("guardian", "leader", "HITL_SUSPENDED", {"status": "HITL_SUSPENDED", "reason": check.get("reason", "")})
                return
            run_nodes.append({"role": "guardian", "status": "OK", "reason": "cleared"})
            await _handoff("guardian", "runner", "POLICY_CLEARED", msg.payload)

        async def _runner(msg: EventMessage) -> None:
            if self.infra.budget.exhausted:
                run_nodes.append({"role": "runner", "status": "BUDGET_EXHAUSTED"})
                await _handoff("runner", "leader", "BUDGET_EXHAUSTED", {"status": "BUDGET_EXHAUSTED", "reason": "budget exhausted"})
                return
            patch = msg.payload.get("patch") if msg.event_type == "SHADOW_VERIFIED_PATCH" else None
            res = await eff_hooks.run_compiled(payload, patch)
            _spend("runner", int(res.get("tokens", 0)))
            exec_holder.update(res)
            if res.get("ok"):
                run_nodes.append({"role": "runner", "status": "OK", "patched": bool(patch)})
                await _handoff("runner", "auditor", "EXECUTION_SUCCEEDED", res)
            else:
                run_nodes.append({"role": "runner", "status": "FAULT", "error": res.get("error", "")})
                await _handoff("runner", "scout", "FAULT_DETECTED", {"error": str(res.get("error", "unknown fault"))})

        async def _scout(msg: EventMessage) -> None:
            if self.infra.budget.exhausted:
                await _handoff("scout", "leader", "HEAL_ABORTED", {"status": "BUDGET_EXHAUSTED", "reason": "budget exhausted in scout"})
                return
            diag = await eff_hooks.diagnose_fault(payload, str(msg.payload.get("error", "")))
            _spend("scout", int(diag.get("tokens", 0)))
            run_nodes.append({"role": "scout", "status": "OK", "root_cause": diag.get("root_cause", "")})
            await _handoff("scout", "weaver", "DIAGNOSIS_READY", diag)

        async def _weaver(msg: EventMessage) -> None:
            if self.infra.budget.exhausted:
                await _handoff("weaver", "leader", "HEAL_ABORTED", {"status": "BUDGET_EXHAUSTED", "reason": "budget exhausted in weaver"})
                return
            heal = await eff_hooks.shadow_heal(payload, msg.payload)
            _spend("weaver", int(heal.get("tokens", 0)))
            outbound = int(heal.get("outbound_writes", 0))
            if not heal.get("verified") or outbound != 0:
                run_nodes.append({"role": "weaver", "status": "ABORTED", "outbound_writes": outbound})
                await _handoff(
                    "weaver",
                    "leader",
                    "HEAL_ABORTED",
                    {"status": "HEAL_ABORTED", "reason": f"shadow_verify={heal.get('verified')} outbound={outbound}"},
                )
                return
            patch_holder["patch"] = dict(heal.get("patch") or {})
            run_nodes.append({"role": "weaver", "status": "HEALED", "outbound_writes": 0})
            await _handoff("weaver", "runner", "SHADOW_VERIFIED_PATCH", {"patch": patch_holder["patch"]})

        async def _auditor(msg: EventMessage) -> None:
            audit = await eff_hooks.audit_consistency(payload, exec_holder)
            _spend("auditor", int(audit.get("tokens", 0)))
            if audit.get("balanced", True):
                final_status = "HEALED_AND_COMPLETED" if patch_holder.get("patch") else "COMPLETED"
            elif audit.get("compensated"):
                final_status = "COMPENSATED"
            else:
                final_status = "DIVERGENT"
            run_nodes.append({"role": "auditor", "status": final_status})
            await _handoff("auditor", "leader", "AUDIT_CLOSED", {"status": final_status})

        handlers = {
            "leader": _leader,
            "guardian": _guardian,
            "runner": _runner,
            "scout": _scout,
            "weaver": _weaver,
            "auditor": _auditor,
        }

        for role, handler in handlers.items():
            m = InProcessMessager(
                config=MessagerTransportConfig(node_id=_nid(role), team_name=self.team_spec.team_name)
            )
            await m.start()

            async def _on_pub(event: EventMessage, r: str = role) -> None:
                messages_log.append({"channel": "pubsub", "receiver": r, "event": event.event_type})

            async def _on_dm(event: EventMessage, r: str = role, h=handler) -> None:
                messages_log.append({"channel": "p2p", "receiver": r, "sender": event.sender_id, "event": event.event_type})
                try:
                    await h(event)
                except Exception as exc:
                    if not done.done():
                        done.set_exception(exc)

            await m.subscribe(topic_name, _on_pub)
            await m.register_direct_message_handler(_on_dm)
            messagers[role] = m

        try:
            await messagers["leader"].send(
                _nid("leader"),
                EventMessage(event_type="START", sender_id="coordinator", payload=dict(payload)),
            )
            return await done
        finally:
            try:
                await self.infra.concurrency_governor.release_workflow(admission.ticket)
            except Exception:
                pass
            for m in messagers.values():
                for op in (m.unregister_direct_message_handler(), m.unsubscribe(topic_name), m.stop()):
                    try:
                        await op
                    except Exception:
                        pass
