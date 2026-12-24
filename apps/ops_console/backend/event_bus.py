"""Step 18：蜂桥 4.0 控制面实时事件总线（WebSocket `WS /ws/events` 广播 + 状态快照）。"""
from __future__ import annotations

import asyncio
from collections import deque
from types import SimpleNamespace
from threading import Lock

from packages.openjiuwen_legacy_mcp import operation_store
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Deque, Dict, List, Optional, Set, Tuple
import uuid

from fastapi import WebSocket
import redis.asyncio as aioredis
import redis.exceptions

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_ALL_ROLES = ("leader", "scout", "weaver", "runner", "guardian", "auditor")
_MIN_SCREENSHOT_B64_LEN = 200
_PREVIEW_SLUG_RE = re.compile(r"[^A-Za-z0-9._\-]")


def _profile_preview_slug(profile_id: str) -> str:
    slug = _PREVIEW_SLUG_RE.sub("_", (profile_id or "").strip())[:96].strip("._")
    return slug or "default"


class ConsoleEventBus:
    """Thread- and asyncio-safe live event bus for Ops Console WebSocket subscribers."""

    def __init__(
        self,
        max_history: int = 200,
        *,
        redis_url: str = "",
        channel: str = "beebridge:console:events",
        runtime_dir: Path | None = None,
    ) -> None:
        self._connections: Set[WebSocket] = set()
        self.runtime_dir = runtime_dir
        self._meta_lock = Lock()
        self._run_meta = {}
        self._projection_lock = Lock()
        self._views = {}
        self.history: Deque[Dict[str, Any]] = deque(maxlen=max_history)
        self.redis_url: str = (redis_url or "").strip()
        self.channel: str = channel
        self.instance_id: str = uuid.uuid4().hex[:12]
        self._redis_pub_client: Optional[aioredis.Redis] = None
        self._redis_sub_task: Optional[asyncio.Task[None]] = None
        self._redis_fallback_logged: bool = False
        self.last_pubsub_mode: str = "redis_pubsub" if self.redis_url else "memory_only"
        self.latest_prod_screenshot_b64: str = ""
        self.latest_twin_som_screenshot_b64: str = ""
        self.prod_screenshots_by_profile: Dict[str, str] = {}
        self.som_screenshots_by_profile: Dict[str, str] = {}
        self.active_roles: Dict[str, str] = {role: "IDLE" for role in _ALL_ROLES}
        self.cumulative_prompt_tokens: int = 0
        self.cumulative_completion_tokens: int = 0
        self.last_run_summary: Dict[str, Any] = {}
        self.last_twin_verification: Dict[str, Any] = {}
        self._latest_runs: dict[str, str] = {}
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
        self._latest_runs.clear()
        self._views.clear()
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

    @staticmethod
    def _preview_paths(profile_id: str, runtime_dir: Path) -> Tuple[Path, Path]:
        base = Path(runtime_dir) / "previews"
        slug = _profile_preview_slug(profile_id)
        return base / f"{slug}.prod.b64", base / f"{slug}.som.b64"

    def set_profile_screenshots(
        self,
        profile_id: str,
        *,
        run_id: str = "",
        prod_b64: str = "",
        som_b64: str = "",
        runtime_dir: Optional[Path] = None,
    ) -> None:
        """按应用隔离缓存实时画面与 SoM 标注图（可选持久化至 runtime_dir/previews 以便重启后仍可展示）。"""
        pid = (profile_id or "").strip()
        prod = prod_b64 if isinstance(prod_b64, str) and len(prod_b64) > _MIN_SCREENSHOT_B64_LEN else ""
        som = som_b64 if isinstance(som_b64, str) and len(som_b64) > _MIN_SCREENSHOT_B64_LEN else ""
        if run_id and self._latest_runs.get(pid, run_id) != run_id:
            return
        if not pid or (not prod and not som):
            return
        if prod:
            self.prod_screenshots_by_profile[pid] = prod
            self.latest_prod_screenshot_b64 = prod
        if som:
            self.som_screenshots_by_profile[pid] = som
            self.latest_twin_som_screenshot_b64 = som
        if runtime_dir is None:
            return
        prod_path, som_path = self._preview_paths(pid, Path(runtime_dir))
        try:
            prod_path.parent.mkdir(parents=True, exist_ok=True)
            if prod:
                prod_path.write_text(prod, encoding="ascii")
            if som:
                som_path.write_text(som, encoding="ascii")
        except (OSError, UnicodeEncodeError) as exc:
            logger.warning("Failed to persist preview screenshots for profile %r: %s", pid, exc)

    def get_profile_screenshots(
        self,
        profile_id: str,
        *,
        runtime_dir: Optional[Path] = None,
    ) -> Tuple[str, str]:
        """返回指定应用的 (生产画面, SoM 标注图)；绝不回退到其他应用的全局截图。"""
        pid = (profile_id or "").strip()
        if not pid:
            return "", ""
        prod = self.prod_screenshots_by_profile.get(pid, "")
        som = self.som_screenshots_by_profile.get(pid, "")
        if runtime_dir is not None and pid not in self._latest_runs and (not prod or not som):
            prod_path, som_path = self._preview_paths(pid, Path(runtime_dir))
            try:
                if not prod and prod_path.is_file():
                    prod = prod_path.read_text(encoding="ascii").strip()
                    if prod:
                        self.prod_screenshots_by_profile[pid] = prod
                if not som and som_path.is_file():
                    som = som_path.read_text(encoding="ascii").strip()
                    if som:
                        self.som_screenshots_by_profile[pid] = som
            except (OSError, UnicodeDecodeError) as exc:
                logger.debug("Failed to load persisted preview screenshots for profile %r: %s", pid, exc)
        return prod, som

    async def connect(self, websocket: WebSocket) -> None:
        self.bind_loop()
        await websocket.accept()
        self._connections.add(websocket)
        self.start_redis_subscriber()

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections.discard(websocket)

    def start_redis_subscriber(self) -> None:
        """当配置 REDIS_URL 时启动后台 Pub/Sub 跨副本事件监听（失败自动降级本地广播）。"""
        if not self.redis_url:
            self.last_pubsub_mode = "memory_only"
            return
        if self._redis_sub_task is not None and not self._redis_sub_task.done():
            return
        try:
            loop = self._loop or asyncio.get_running_loop()
            self._redis_sub_task = loop.create_task(self._consume_redis_pubsub())
        except RuntimeError:
            logger.debug("Deferring Redis Pub/Sub subscriber startup until event loop is active")

    async def stop_redis_subscriber(self) -> None:
        if self._redis_sub_task is not None:
            self._redis_sub_task.cancel()
            try:
                await self._redis_sub_task
            except asyncio.CancelledError:
                logger.debug("Redis Pub/Sub subscriber task cancelled cleanly")
            self._redis_sub_task = None
        if self._redis_pub_client is not None:
            try:
                await self._redis_pub_client.aclose()
            except Exception as exc:
                logger.debug("Ignored Redis publisher close error: %s", exc)
            self._redis_pub_client = None

    async def _consume_redis_pubsub(self) -> None:
        sub_client: Optional[aioredis.Redis] = None
        pubsub: Any = None
        try:
            sub_client = aioredis.from_url(self.redis_url, socket_connect_timeout=1.5, decode_responses=True)
            pubsub = sub_client.pubsub()
            await pubsub.subscribe(self.channel)
            self.last_pubsub_mode = "redis_pubsub"
            async for msg in pubsub.listen():
                if not isinstance(msg, dict) or msg.get("type") != "message":
                    continue
                raw_data = msg.get("data")
                if not isinstance(raw_data, str):
                    continue
                try:
                    packet = json.loads(raw_data)
                except ValueError:
                    continue
                if packet.get("origin") == self.instance_id:
                    continue
                envelope = packet.get("envelope")
                if isinstance(envelope, dict) and envelope.get("event_type"):
                    self._update_state(str(envelope["event_type"]), dict(envelope.get("data") or {}))
                    self.history.append(envelope)
                    await self.broadcast(envelope)
        except asyncio.CancelledError:
            raise
        except (redis.exceptions.RedisError, OSError, RuntimeError) as exc:
            self.last_pubsub_mode = "memory_fallback"
            if not self._redis_fallback_logged:
                self._redis_fallback_logged = True
                logger.warning("Redis Pub/Sub subscriber offline (%s); continuing in local broadcast mode", exc)
        finally:
            if pubsub is not None:
                try:
                    await pubsub.close()
                except Exception as exc:
                    logger.debug("Ignored pubsub close error: %s", exc)
            if sub_client is not None:
                try:
                    await sub_client.aclose()
                except Exception as exc:
                    logger.debug("Ignored Redis subscriber close error: %s", exc)

    async def _publish_redis(self, envelope: Dict[str, Any]) -> None:
        if not self.redis_url:
            self.last_pubsub_mode = "memory_only"
            return
        try:
            if self._redis_pub_client is None:
                self._redis_pub_client = aioredis.from_url(
                    self.redis_url,
                    socket_connect_timeout=1.0,
                    socket_timeout=1.5,
                    decode_responses=True,
                )
            packet = json.dumps({"origin": self.instance_id, "envelope": envelope}, ensure_ascii=False)
            await self._redis_pub_client.publish(self.channel, packet)
            self.last_pubsub_mode = "redis_pubsub"
        except (redis.exceptions.RedisError, OSError, RuntimeError) as exc:
            self.last_pubsub_mode = "memory_fallback"
            if not self._redis_fallback_logged:
                self._redis_fallback_logged = True
                logger.warning("Redis Pub/Sub publish offline (%s); degraded to local in-memory WebSocket bus", exc)
            if self._redis_pub_client is not None:
                try:
                    await self._redis_pub_client.aclose()
                except Exception as close_exc:
                    logger.debug("Ignored Redis publisher cleanup error: %s", close_exc)
                self._redis_pub_client = None

    def twin_verification_for(self, profile_id: str, app_type: str) -> Dict[str, Any]:
        report = self.last_twin_verification
        if profile_id and report.get("profile_id") == profile_id and report.get("app_type") == app_type:
            return dict(report)
        return {}

    def _update_state(self, event_type: str, data: Dict[str, Any]) -> dict:
        # Each outgoing envelope has its own run's roles, even for late delivery.
        with self._projection_lock:
            return self._project(event_type, data)

    def _project(self, event_type, data):
        pid = str(data.get("profile_id") or "").strip()
        if pid and data.get("app_type") == "desktop":
            pid = "desktop:" + pid
        run_key = str(data.get("run_id") or "")
        if pid and event_type == "run_started":
            self._latest_runs[pid] = run_key
            self.prod_screenshots_by_profile.pop(pid, None)
            self.som_screenshots_by_profile.pop(pid, None)
        current_run = not self._latest_runs.get(pid) or self._latest_runs[pid] == run_key
        terminal_events = ("run_completed", "run_failed", "run_unverified", "saga_rolled_back", "reconciliation_pending")
        key = (pid, run_key)
        if key not in self._views or event_type == "run_started":
            if len(self._views) >= 64:
                self._views.pop(next(iter(self._views)))
            self._views[key] = SimpleNamespace(
                active_roles={r: "IDLE" for r in _ALL_ROLES},
                latest_prod_screenshot_b64="", latest_twin_som_screenshot_b64="",
                last_twin_verification={}, last_run_summary={},
                last_swarm_meta={"role_handoffs": [], "run_nodes": [], "budget_spent": 0,
                                 "budget_remaining": 50000, "messager_events": 0, "run_tree": ""},
            )
        view = self._views[key]
        shot = data.get("screenshot_b64")
        if isinstance(shot, str) and len(shot) > _MIN_SCREENSHOT_B64_LEN:
            view.latest_prod_screenshot_b64 = shot
            if pid and current_run:
                self.prod_screenshots_by_profile[pid] = shot
        som_shot = data.get("som_screenshot_b64")
        if isinstance(som_shot, str) and len(som_shot) > _MIN_SCREENSHOT_B64_LEN:
            view.latest_twin_som_screenshot_b64 = som_shot
            if pid and current_run:
                self.som_screenshots_by_profile[pid] = som_shot
        role = data.get("role")
        status = data.get("role_status") or data.get("status")
        if isinstance(role, str) and role:
            view.active_roles[role] = str(status or "RUNNING")
        if event_type == "run_completed":
            for r in _ALL_ROLES:
                if view.active_roles.get(r) == "RUNNING":
                    view.active_roles[r] = "COMPLETED"
            view.active_roles["leader"] = "COMPLETED"
            view.active_roles["auditor"] = "COMPLETED"
            if data.get("twin_state") == "VERIFIED":
                view.active_roles["weaver"] = "HEALED"
        elif event_type == "saga_rolled_back":
            for r in _ALL_ROLES:
                if view.active_roles.get(r) == "RUNNING":
                    view.active_roles[r] = "IDLE"
            view.active_roles["auditor"] = "ROLLED_BACK"
        elif event_type == "interrupt_pending":
            for r in _ALL_ROLES:
                if view.active_roles.get(r) == "RUNNING":
                    view.active_roles[r] = "IDLE"
            view.active_roles["guardian"] = "SUSPENDED"
        elif event_type in ("run_failed", "run_unverified", "reconciliation_pending"):
            terminal = "FAILED" if event_type == "run_failed" else "UNVERIFIED"
            if event_type == "reconciliation_pending" and data.get("status") == "REVIEW_REQUIRED":
                terminal = "REVIEW_REQUIRED"
            for r in _ALL_ROLES:
                if view.active_roles.get(r) == "RUNNING":
                    view.active_roles[r] = "IDLE"
            view.active_roles["leader"] = terminal
            if isinstance(role, str) and role:
                view.active_roles[role] = terminal
        elif event_type == "interrupt_resumed":
            for r in _ALL_ROLES:
                if view.active_roles.get(r) == "RUNNING":
                    view.active_roles[r] = "IDLE"
            view.active_roles["guardian"] = "COMPLETED" if data.get("status") == "APPROVED" else "REJECTED"
        if event_type in ("twin_healed", *terminal_events):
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
        if event_type in (*terminal_events, "interrupt_pending", "interrupt_resumed"):
            view.last_run_summary = dict(data)
        if event_type == "twin_snapshot_ready":
            self.vault_masked_count += 1
        if event_type == "swarm_handoff":
            self.total_handoffs_count += 1
            fr = str(data.get("from_role") or "")
            to = str(data.get("to_role") or "")
            if fr and to:
                self.last_handoff_route = f"{fr} -> {to}"
        if event_type == "interrupt_resumed" and data.get("status") == "APPROVED" and data.get("execution_result"):
            self.hitl_recoveries_count += 1
        if event_type == "run_completed" and data.get("token_used", -1) == 0 and not data.get("healed"):
            self.zero_token_hits_count += 1
        if event_type == "twin_healed" or (event_type == "run_completed" and data.get("verification_report")):
            ver_rep = data.get("verification_report")
            if (current_run and isinstance(ver_rep, dict) and ver_rep
                    and ver_rep.get("run_id", run_key) == run_key):
                view.last_twin_verification = {
                    "run_id": run_key,
                    "profile_id": str(data.get("profile_id") or "").strip(),
                    "app_type": str(data.get("app_type") or "web"),
                    "new_version": str(data.get("new_version") or data.get("skill_version") or ""),
                    "evolved_from": str(data.get("evolved_from") or ""),
                    "twin_passed": str(data.get("twin_passed") or f"{ver_rep.get('passed_count', 0)}/{ver_rep.get('total_count', 0)}"),
                    "outbound_prod_calls": int(
                        data["outbound_prod_calls"]
                        if data.get("outbound_prod_calls") is not None
                        else (ver_rep.get("outbound_prod_calls") or 0)
                    ),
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
                    view.last_swarm_meta[k] = data[k]

        if current_run or not run_key:
            for attr, value in vars(view).items():
                setattr(self, attr, value)
        return dict(view.active_roles)

    def _phases(self):
        if self.runtime_dir is None:
            return {}
        try:
            with operation_store.transaction(self.runtime_dir / "web_requests.db") as con:
                rows = con.execute("""SELECT action_id, root_run_id, state, interrupt_id, k, legacy_digest,
                                    EXISTS(SELECT 1 FROM operation_decisions d
                                           WHERE d.interrupt_id=operations.interrupt_id) AS decision_claimed
                                    FROM operations ORDER BY rowid DESC LIMIT 250""")
                phases = {r["action_id"]: dict(r) for r in rows}
                pending = [r for r in phases.values() if r["state"] == "PENDING_APPROVAL"]
        except (operation_store.StoreUnavailable, IndexError, KeyError):
            return None
        # Keep the durable history intact. Check current eligibility outside the SQL transaction.
        if pending:
            path = self.runtime_dir / "interrupts.json"
            checkpoint = None
            records = {}
            try:
                if path.is_file():
                    checkpoint = PersistentInterruptCheckpointer(path, redis_url=self.redis_url)
                    records = {rec.interrupt_id: rec for rec in checkpoint.list_all()}
            except (AttributeError, TypeError, ValueError, OSError, redis.exceptions.RedisError):
                logger.warning("Unable to verify current pending approvals")
            for row in pending:
                if not checkpoint or not checkpoint.pending_matches(records.get(row["interrupt_id"]), row):
                    row.update(state="REVIEW_REQUIRED", interrupt_id="")
        for row in phases.values():
            del row["k"], row["decision_claimed"], row["legacy_digest"]
        return phases

    def current_summary(self, phases=None):
        summary = dict(self.last_run_summary)
        if self.runtime_dir and summary.get("status") == "PENDING_APPROVAL" and summary.get("action_id"):
            if phases is None:
                phases = self._phases()
            phase = (phases or {}).get(summary["action_id"], {})
            if phase.get("state") != "PENDING_APPROVAL" or phase.get("interrupt_id") != summary.get("interrupt_id"):
                summary.update(status="REVIEW_REQUIRED", phase="REVIEW_REQUIRED", interrupt_id="",
                               outcome="REVIEW_REQUIRED", role_status="REVIEW_REQUIRED")
        return summary

    def _event_data(self, data):
        body = dict(data or {})
        run = body.get("run_id")
        if run:
            with self._meta_lock:
                prev, action = self._run_meta.get(run, (0, ""))
                body["seq"] = max(prev + 1, body.get("seq", 0))
                body.setdefault("action_id", action)
                self._run_meta[run] = body["seq"], body["action_id"]
                if len(self._run_meta) > 2048:
                    self._run_meta.pop(next(iter(self._run_meta)))
            body.setdefault("source", body.get("role") or "console")
            body.setdefault("outcome", body.get("role_status") or body.get("status") or "RUNNING")
            body.setdefault("evidence_level", "NONE")
        return body

    def snapshot_state(self) -> Dict[str, Any]:
        phases = self._phases()
        return {
            "event_type": "init",
            "timestamp": _now_iso(),
            "data": {
                "history": list(self.history)[-60:],
                "operation_phases": phases,
                "latest_prod_screenshot_b64": self.latest_prod_screenshot_b64,
                "latest_twin_som_screenshot_b64": self.latest_twin_som_screenshot_b64,
                "active_roles": dict(self.active_roles),
                "cumulative_prompt_tokens": self.cumulative_prompt_tokens,
                "cumulative_completion_tokens": self.cumulative_completion_tokens,
                "last_run_summary": self.current_summary(phases or {}),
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
        body = self._event_data(data)
        body["active_roles"] = self._update_state(event_type, body)
        envelope = {
            "event_type": event_type,
            "timestamp": _now_iso(),
            "data": body,
        }
        self.history.append(envelope)
        await self.broadcast(envelope)
        await self._publish_redis(envelope)
        return envelope

    def publish_nowait(self, event_type: str, data: Dict[str, Any] | None = None) -> Dict[str, Any]:
        body = self._event_data(data)
        body["active_roles"] = self._update_state(event_type, body)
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
