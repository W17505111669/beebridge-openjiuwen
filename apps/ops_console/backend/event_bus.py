"""Step 18：蜂桥 4.0 控制面实时事件总线（WebSocket `WS /ws/events` 广播 + 状态快照）。"""
from __future__ import annotations

import asyncio
from collections import deque
import logging
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Set

from fastapi import WebSocket

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_ALL_ROLES = ("leader", "scout", "weaver", "runner", "guardian", "auditor")


class ConsoleEventBus:
    """Thread- and asyncio-safe live event bus for Ops Console WebSocket subscribers."""

    def __init__(self, max_history: int = 200) -> None:
        self._connections: Set[WebSocket] = set()
        self.history: Deque[Dict[str, Any]] = deque(maxlen=max_history)
        self.latest_prod_screenshot_b64: str = ""
        self.latest_twin_som_screenshot_b64: str = ""
        self.active_roles: Dict[str, str] = {role: "IDLE" for role in _ALL_ROLES}
        self.cumulative_prompt_tokens: int = 0
        self.cumulative_completion_tokens: int = 0
        self.last_run_summary: Dict[str, Any] = {}
        self.last_twin_verification: Dict[str, Any] = {}
        self.active_profile_id: str = "dolibarr-erp-sync"
        self.total_handoffs_count: int = 0
        self.last_handoff_route: str = ""
        self.total_messager_events: int = 0
        self.zero_token_hits_count: int = 0
        self.hitl_recoveries_count: int = 0
        self.vault_masked_count: int = 0
        self.last_swarm_meta: Dict[str, Any] = {
            "role_handoffs": [],
            "run_nodes": [],
            "budget_spent": 0,
            "budget_remaining": 50000,
            "messager_events": 0,
            "run_tree": "",
        }
        self._counted_token_runs: Set[str] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def reset_metrics(self) -> None:
        self.cumulative_prompt_tokens = 0
        self.cumulative_completion_tokens = 0
        self.last_run_summary = {}
        self.last_twin_verification = {}
        self.total_handoffs_count = 0
        self.last_handoff_route = ""
        self.total_messager_events = 0
        self.zero_token_hits_count = 0
        self.hitl_recoveries_count = 0
        self.vault_masked_count = 0
        self.active_roles = {role: "IDLE" for role in _ALL_ROLES}
        self._counted_token_runs.clear()
        self.last_swarm_meta = {
            "role_handoffs": [],
            "run_nodes": [],
            "budget_spent": 0,
            "budget_remaining": 50000,
            "messager_events": 0,
            "run_tree": "",
        }

    def bind_loop(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        try:
            self._loop = loop or asyncio.get_running_loop()
        except RuntimeError:
            logger.debug("No active asyncio event loop available during bind_loop")

    async def connect(self, websocket: WebSocket) -> None:
        self.bind_loop()
        await websocket.accept()
        self._connections.add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections.discard(websocket)

    def _update_state(self, event_type: str, data: Dict[str, Any]) -> None:
        shot = data.get("screenshot_b64")
        if isinstance(shot, str) and len(shot) > 4000:
            self.latest_prod_screenshot_b64 = shot
        som_shot = data.get("som_screenshot_b64")
        if isinstance(som_shot, str) and len(som_shot) > 4000:
            self.latest_twin_som_screenshot_b64 = som_shot
        if event_type == "run_started":
            for r in _ALL_ROLES:
                self.active_roles[r] = "IDLE"
        role = data.get("role")
        status = data.get("role_status") or data.get("status")
        if isinstance(role, str) and role:
            self.active_roles[role] = str(status or "RUNNING")
        if event_type == "run_completed":
            for r in _ALL_ROLES:
                if self.active_roles.get(r) == "RUNNING":
                    self.active_roles[r] = "COMPLETED"
            self.active_roles["leader"] = "COMPLETED"
            self.active_roles["auditor"] = "COMPLETED"
            if data.get("healed"):
                self.active_roles["weaver"] = "HEALED"
        elif event_type == "saga_rolled_back":
            for r in _ALL_ROLES:
                if self.active_roles.get(r) == "RUNNING":
                    self.active_roles[r] = "IDLE"
            self.active_roles["auditor"] = "ROLLED_BACK"
        elif event_type == "interrupt_pending":
            for r in _ALL_ROLES:
                if self.active_roles.get(r) == "RUNNING":
                    self.active_roles[r] = "IDLE"
            self.active_roles["guardian"] = "SUSPENDED"
        elif event_type == "run_failed":
            for r in _ALL_ROLES:
                if self.active_roles.get(r) == "RUNNING":
                    self.active_roles[r] = "IDLE"
            self.active_roles["leader"] = "FAILED"
            if isinstance(role, str) and role:
                self.active_roles[role] = "FAILED"
        elif event_type == "interrupt_resumed":
            for r in _ALL_ROLES:
                if self.active_roles.get(r) == "RUNNING":
                    self.active_roles[r] = "IDLE"
            self.active_roles["guardian"] = "COMPLETED" if data.get("status") == "APPROVED" else "ROLLED_BACK"
        run_key = str(data.get("run_id") or "")
        if event_type in ("twin_healed", "run_completed"):
            p_tok = data.get("prompt_tokens")
            c_tok = data.get("completion_tokens")
            if isinstance(p_tok, int) or isinstance(c_tok, int):
                should_add = True
                if run_key:
                    if run_key in self._counted_token_runs:
                        should_add = False
                    else:
                        self._counted_token_runs.add(run_key)
                if should_add:
                    if isinstance(p_tok, int):
                        self.cumulative_prompt_tokens += max(0, p_tok)
                    if isinstance(c_tok, int):
                        self.cumulative_completion_tokens += max(0, c_tok)
        if event_type in ("run_completed", "run_failed", "interrupt_pending", "interrupt_resumed", "saga_rolled_back"):
            self.last_run_summary = dict(data)
        if event_type == "twin_snapshot_ready":
            self.vault_masked_count += 1
        if event_type == "swarm_handoff":
            self.total_handoffs_count += 1
            fr = str(data.get("from_role") or "")
            to = str(data.get("to_role") or "")
            if fr and to:
                self.last_handoff_route = f"{fr} -> {to}"
        if event_type == "interrupt_resumed" and data.get("status") == "APPROVED":
            self.hitl_recoveries_count += 1
        if event_type == "run_completed" and data.get("token_used", -1) == 0 and not data.get("healed"):
            self.zero_token_hits_count += 1
        if event_type == "twin_healed" or (event_type == "run_completed" and data.get("verification_report")):
            ver_rep = data.get("verification_report")
            if isinstance(ver_rep, dict) and ver_rep:
                self.last_twin_verification = {
                    "profile_id": str(data.get("profile_id") or self.active_profile_id),
                    "new_version": str(data.get("new_version") or data.get("skill_version") or ""),
                    "evolved_from": str(data.get("evolved_from") or ""),
                    "twin_passed": str(data.get("twin_passed") or f"{ver_rep.get('passed_count', 0)}/{ver_rep.get('total_count', 0)}"),
                    "outbound_prod_calls": int(data.get("outbound_prod_calls", ver_rep.get("outbound_prod_calls", 0))),
                    "diff_lines": list(data.get("diff_lines") or []),
                    "model_name": str(data.get("model_name") or ""),
                    "prompt_tokens": int(data.get("prompt_tokens") or 0),
                    "completion_tokens": int(data.get("completion_tokens") or 0),
                    "verification_report": ver_rep,
                }
        if isinstance(data.get("messager_events"), int):
            self.total_messager_events = max(self.total_messager_events, int(data["messager_events"]))
        swarm_keys = ("role_handoffs", "run_nodes", "budget_spent", "budget_remaining", "messager_events", "run_tree")
        if any(k in data for k in swarm_keys):
            for k in swarm_keys:
                if k in data:
                    self.last_swarm_meta[k] = data[k]

    def snapshot_state(self) -> Dict[str, Any]:
        return {
            "event_type": "init",
            "timestamp": _now_iso(),
            "data": {
                "history": list(self.history)[-60:],
                "latest_prod_screenshot_b64": self.latest_prod_screenshot_b64,
                "latest_twin_som_screenshot_b64": self.latest_twin_som_screenshot_b64,
                "active_roles": dict(self.active_roles),
                "cumulative_prompt_tokens": self.cumulative_prompt_tokens,
                "cumulative_completion_tokens": self.cumulative_completion_tokens,
                "last_run_summary": dict(self.last_run_summary),
                "last_twin_verification": dict(self.last_twin_verification),
                "active_profile_id": self.active_profile_id,
                "last_swarm_meta": dict(self.last_swarm_meta),
            },
        }

    async def broadcast(self, payload: Dict[str, Any]) -> None:
        stale: List[WebSocket] = []
        for ws in list(self._connections):
            try:
                await ws.send_json(payload)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self._connections.discard(ws)

    async def publish(self, event_type: str, data: Dict[str, Any] | None = None) -> Dict[str, Any]:
        self.bind_loop()
        body = dict(data or {})
        self._update_state(event_type, body)
        body["active_roles"] = dict(self.active_roles)
        envelope = {
            "event_type": event_type,
            "timestamp": _now_iso(),
            "data": body,
        }
        self.history.append(envelope)
        await self.broadcast(envelope)
        return envelope

    def publish_nowait(self, event_type: str, data: Dict[str, Any] | None = None) -> Dict[str, Any]:
        body = dict(data or {})
        self._update_state(event_type, body)
        body["active_roles"] = dict(self.active_roles)
        envelope = {
            "event_type": event_type,
            "timestamp": _now_iso(),
            "data": body,
        }
        self.history.append(envelope)
        try:
            running_loop = asyncio.get_running_loop()
            running_loop.create_task(self.broadcast(envelope))
            return envelope
        except RuntimeError:
            if self._loop and self._loop.is_running():
                try:
                    asyncio.run_coroutine_threadsafe(self.broadcast(envelope), self._loop)
                except Exception:
                    logger.warning("Failed to dispatch threadsafe WebSocket broadcast", exc_info=True)
        return envelope
