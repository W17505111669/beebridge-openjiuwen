"""Step 15：openJiuwen Core BaseKVStore(Redis 7 AOF) + CheckpointerFactory + GraphInterrupt 持久化断点与风控策略引擎。"""
from __future__ import annotations

import asyncio
import hashlib
import math
import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

import redis
import redis.asyncio as aioredis
from openjiuwen.core.foundation.store.base_kv_store import BaseKVStore
from openjiuwen.core.graph.pregel.base import GraphInterrupt, Interrupt
from openjiuwen.core.session.checkpointer import (
    Checkpointer,
    CheckpointerFactory,
    CheckpointerProvider,
)
from openjiuwen.core.session.checkpointer.persistence import PersistenceCheckpointer
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from pydantic import BaseModel, Field

from packages.openjiuwen_legacy_mcp.intent import digest, identity, web_target
from packages.openjiuwen_legacy_mcp.user_settings import load_user_settings
from packages.openjiuwen_legacy_mcp.amounts import APPROVAL_CEILING
from packages.openjiuwen_legacy_mcp.metrics import record_hitl_outcome
from packages.openjiuwen_legacy_mcp.storage_utils import (
    atomic_write_json,
    get_file_lock,
    locked_read_json,
)

logger = logging.getLogger(__name__)

_STR_TAG = b"\x00STR:"
_BIN_TAG = b"\x00BIN:"


def _encode_kv_value(value: str | bytes) -> bytes:
    if isinstance(value, bytes):
        return _BIN_TAG + value
    return _STR_TAG + value.encode("utf-8")


def _decode_kv_value(raw: Optional[bytes | str]) -> Optional[str | bytes]:
    if raw is None:
        return None
    if isinstance(raw, str):
        return raw
    if raw.startswith(_BIN_TAG):
        return raw[len(_BIN_TAG) :]
    if raw.startswith(_STR_TAG):
        return raw[len(_STR_TAG) :].decode("utf-8")
    return raw.decode("utf-8", errors="ignore")


class _RedisPipelineWrapper:
    """适配器：保证 openjiuwen BaseKVStore.pipeline() 的 async set/get/exists/delete/execute 与值编码完全一致。"""

    def __init__(self, store: "RedisKVStore") -> None:
        self._store = store
        self._pipe = store.client.pipeline(transaction=False)
        self._ops: List[str] = []

    async def set(self, key: str, value: str | bytes) -> "_RedisPipelineWrapper":
        self._ops.append("set")
        self._pipe.set(self._store.prefixed(key), _encode_kv_value(value))
        return self

    async def get(self, key: str) -> "_RedisPipelineWrapper":
        self._ops.append("get")
        self._pipe.get(self._store.prefixed(key))
        return self

    async def exists(self, key: str) -> "_RedisPipelineWrapper":
        self._ops.append("exists")
        self._pipe.exists(self._store.prefixed(key))
        return self

    async def delete(self, key: str) -> "_RedisPipelineWrapper":
        self._ops.append("delete")
        self._pipe.delete(self._store.prefixed(key))
        return self

    async def execute(self) -> List[Any]:
        raw_res = await self._pipe.execute()
        out: List[Any] = []
        for op, item in zip(self._ops, raw_res, strict=False):
            if op == "get":
                out.append(_decode_kv_value(item))
            elif op == "exists":
                out.append(bool(item))
            else:
                out.append(item)
        self._ops.clear()
        return out


class RedisKVStore(BaseKVStore):
    """基于 redis.asyncio 的真实 Redis 7 BaseKVStore 实现，支撑 openjiuwen PersistenceCheckpointer。"""

    def __init__(
        self,
        redis_url: Optional[str] = None,
        *,
        namespace: str = "beebridge:cp",
    ) -> None:
        self.redis_url = redis_url or os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
        self.namespace = namespace.rstrip(":")
        self.client: aioredis.Redis = aioredis.from_url(self.redis_url, decode_responses=False)

    def prefixed(self, key: str) -> str:
        prefix = f"{self.namespace}:"
        return key if key.startswith(prefix) else f"{prefix}{key}"

    def _strip_prefix(self, full_key: bytes | str) -> str:
        text = full_key.decode("utf-8") if isinstance(full_key, bytes) else full_key
        prefix = f"{self.namespace}:"
        return text[len(prefix) :] if text.startswith(prefix) else text

    async def set(self, key: str, value: str | bytes) -> None:
        await self.client.set(self.prefixed(key), _encode_kv_value(value))

    async def exclusive_set(self, key: str, value: str | bytes, expiry: int | None = None) -> bool:
        ok = await self.client.set(self.prefixed(key), _encode_kv_value(value), nx=True, ex=expiry)
        return bool(ok)

    async def get(self, key: str) -> str | bytes | None:
        raw = await self.client.get(self.prefixed(key))
        return _decode_kv_value(raw)

    async def exists(self, key: str) -> bool:
        return bool(await self.client.exists(self.prefixed(key)))

    async def delete(self, key: str) -> None:
        await self.client.delete(self.prefixed(key))

    async def mget(self, keys: List[str]) -> List[str | bytes | None]:
        if not keys:
            return []
        raws = await self.client.mget([self.prefixed(k) for k in keys])
        return [_decode_kv_value(r) for r in raws]

    async def batch_delete(self, keys: List[str], batch_size: Optional[int] = None) -> int:
        if not keys:
            return 0
        size = max(1, int(batch_size or 200))
        deleted = 0
        for i in range(0, len(keys), size):
            chunk = [self.prefixed(k) for k in keys[i : i + size]]
            deleted += int(await self.client.delete(*chunk))
        return deleted

    async def get_by_prefix(self, prefix: str) -> dict[str, str | bytes]:
        pattern = f"{self.prefixed(prefix)}*"
        matched_keys: List[bytes] = []
        async for k in self.client.scan_iter(match=pattern):
            matched_keys.append(k)
        if not matched_keys:
            return {}
        raws = await self.client.mget(matched_keys)
        result: dict[str, str | bytes] = {}
        for k, val in zip(matched_keys, raws, strict=False):
            decoded = _decode_kv_value(val)
            if decoded is not None:
                result[self._strip_prefix(k)] = decoded
        return result

    async def delete_by_prefix(self, prefix: str, batch_size: Optional[int] = None) -> None:
        pattern = f"{self.prefixed(prefix)}*"
        matched_keys = [k async for k in self.client.scan_iter(match=pattern)]
        if not matched_keys:
            return
        size = max(1, int(batch_size or 200))
        for i in range(0, len(matched_keys), size):
            await self.client.delete(*matched_keys[i : i + size])

    def pipeline(self) -> Any:
        return _RedisPipelineWrapper(self)

    async def aclose(self) -> None:
        await self.client.aclose()


@CheckpointerFactory.register("redis")
class RedisCheckpointerProvider(CheckpointerProvider):
    """注册至 openjiuwen CheckpointerFactory('redis') 的真实 Redis 7 检查点提供器。"""

    async def create(self, conf: dict) -> Checkpointer:
        redis_url = conf.get("redis_url") or os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
        namespace = conf.get("namespace", "beebridge:cp")
        kv_store = RedisKVStore(redis_url=redis_url, namespace=namespace)
        return PersistenceCheckpointer(kv_store)


class InterruptRecord(BaseModel):
    interrupt_id: str
    run_id: str
    idempotency_key: str
    tool_name: str
    reason: str
    risk_level: str
    step_index: int
    payload: Dict[str, Any] = Field(default_factory=dict)
    evidence: Dict[str, Any] = Field(default_factory=dict)
    twin_diff: List[str] = Field(default_factory=list)
    screenshot_b64: str = ""
    status: Literal["PENDING", "APPROVED", "REJECTED", "EXPIRED"] = "PENDING"
    approver_signature: str = ""
    approver_role: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    expires_at: str = ""
    resumed_at: str = ""
    binding: str = ""
    decision_digest: str = ""
    execute_approved: bool = False

    def fingerprint(self) -> str:
        return digest([self.interrupt_id, self.run_id, self.idempotency_key, self.tool_name,
                       self.created_at, self.expires_at, self.step_index, self.payload])

    def has_scope(self) -> bool:
        scope = self.payload.get("intent")
        return bool(self.binding and self.run_id.strip() and self.tool_name.strip()
                    and self.idempotency_key.strip() and self.payload.get("write_phase") == "PRE_SUBMIT"
                    and isinstance(scope, dict) and all(scope.get(k) for k in
                        ("identity", "plan_version", "skill_version", "policy_version"))
                    and self.binding == self.fingerprint())

    def decision_fingerprint(self) -> str:
        return digest([self.binding, self.approver_signature, self.approver_role,
                       self.resumed_at, self.status, self.execute_approved])


class PolicyEngine:
    """对齐 WorkSwarm /permissions (allow / ask / deny) 的动态风控策略引擎。"""

    DENY_TOOLS = {
        "erp.drop_ledger",
        "erp.batch_delete_all",
        "dolibarr.drop_database",
        "dolibarr.batch_delete_all",
    }

    def __init__(self, high_amount_threshold: float | None = None, *, runtime_dir: Path | None = None) -> None:
        self.runtime_dir = runtime_dir
        self._threshold = high_amount_threshold

    @property
    def high_amount_threshold(self) -> float:
        if self._threshold is not None:
            return self._threshold
        if self.runtime_dir is not None:
            return load_user_settings(self.runtime_dir).high_amount_threshold
        return float(APPROVAL_CEILING)

    @high_amount_threshold.setter
    def high_amount_threshold(self, value: float) -> None:
        self._threshold = value

    def evaluate(
        self,
        tool_name: str,
        amount: float = 0.0,
        is_first_l2_heal: bool = False,
        is_ambiguous: bool = False,
    ) -> Literal["allow", "ask", "deny"]:
        threshold = self.high_amount_threshold
        if (not tool_name.strip() or tool_name.strip() in self.DENY_TOOLS or not math.isfinite(amount)
                or not math.isfinite(threshold) or threshold <= 0):
            return "deny"
        if amount >= min(threshold, APPROVAL_CEILING) or is_first_l2_heal or is_ambiguous:
            return "ask"
        return "allow"


class PersistentInterruptCheckpointer:
    """持久化断点存储：双写 Redis 7 AOF 与本地 JSON 快照，支持进程重启恢复 GraphInterrupt。"""

    def __init__(
        self,
        store_path: Optional[Path] = None,
        *,
        redis_url: Optional[str] = None,
        redis_prefix: str = "beebridge:interrupts:",
    ) -> None:
        from packages.openjiuwen_legacy_mcp.config import get_settings

        self.store_path = store_path or (Path.cwd() / ".beebridge_interrupts.json")
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        with get_file_lock(self.store_path):
            if not self.store_path.exists():
                atomic_write_json(self.store_path, {})
        self.redis_url = redis_url if redis_url is not None else get_settings().redis_url
        self.redis_prefix = redis_prefix
        self.default_ttl_sec = get_settings().hitl_approval_ttl_sec

    @staticmethod
    def _compute_expires_at(created_at_iso: str, ttl_sec: int) -> str:
        base = datetime.fromisoformat(created_at_iso)
        return (base + timedelta(seconds=max(1, int(ttl_sec)))).isoformat()

    @staticmethod
    def _is_expired(rec: InterruptRecord, now: Optional[datetime] = None) -> bool:
        if not rec.expires_at:
            return True
        cur = now or datetime.now(timezone.utc)
        try:
            exp = datetime.fromisoformat(rec.expires_at)
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            return cur >= exp
        except ValueError:
            return True

    def _redis_sync_client(self) -> Optional[redis.Redis]:
        if not self.redis_url:
            return None
        try:
            c = redis.Redis.from_url(self.redis_url, decode_responses=False, socket_connect_timeout=1.5)
            c.ping()
            return c
        except (redis.exceptions.RedisError, OSError):
            return None

    def _load(self, interrupt_id: str = "") -> Dict[str, Dict[str, Any]]:
        data: Dict[str, Dict[str, Any]] = locked_read_json(self.store_path, {})
        rc = self._redis_sync_client()
        if rc is not None:
            try:
                keys = ([self.redis_prefix + interrupt_id] if interrupt_id
                        else rc.scan_iter(match=f"{self.redis_prefix}*"))
                for k in keys:
                    raw = rc.get(k)
                    if raw:
                        decoded = _decode_kv_value(raw) if isinstance(raw, bytes) else raw
                        if isinstance(decoded, str) and decoded.lstrip().startswith("{"):
                            rec = json.loads(decoded)
                            iid = rec["interrupt_id"]
                            local = data.get(iid)
                            if not local or local == rec:
                                data[iid] = rec
                            elif local.get("status") not in ("REJECTED", "EXPIRED"):
                                # A disconnected terminal decision must never be reopened by a
                                # stale mirror. Other disagreements cannot authorize a write.
                                data[iid] = (rec if rec.get("status") in ("REJECTED", "EXPIRED")
                                             else {**local, "status": "EXPIRED"})
            finally:
                rc.close()
        return data

    def _save_record(self, rec: InterruptRecord) -> None:
        with get_file_lock(self.store_path):
            data = locked_read_json(self.store_path, {})
            data[rec.interrupt_id] = rec.model_dump()
            atomic_write_json(self.store_path, data)

        rc = self._redis_sync_client()
        if rc is not None:
            try:
                rc.set(f"{self.redis_prefix}{rec.interrupt_id}", _encode_kv_value(rec.model_dump_json()))
            finally:
                rc.close()

    def suspend(
        self,
        run_id: str,
        idempotency_key: str,
        tool_name: str,
        reason: str,
        risk_level: str,
        step_index: int,
        payload: Dict[str, Any],
        evidence: Optional[Dict[str, Any]] = None,
        twin_diff: Optional[List[str]] = None,
        screenshot_b64: str = "",
        ttl_sec: Optional[int] = None,
    ) -> InterruptRecord:
        interrupt_id = f"INT-{uuid.uuid4().hex[:8].upper()}"
        now_iso = datetime.now(timezone.utc).isoformat()
        eff_ttl = self.default_ttl_sec if ttl_sec is None else ttl_sec
        rec = InterruptRecord(
            interrupt_id=interrupt_id,
            run_id=run_id,
            idempotency_key=idempotency_key,
            tool_name=tool_name,
            reason=reason,
            risk_level=risk_level,
            step_index=step_index,
            payload=payload,
            evidence=evidence or {},
            twin_diff=list(twin_diff or []),
            screenshot_b64=screenshot_b64,
            created_at=now_iso,
            expires_at=self._compute_expires_at(now_iso, eff_ttl),
        )
        if "intent" in payload:
            rec.binding = rec.fingerprint()
        self._save_record(rec)
        return rec

    def get(self, interrupt_id: str) -> InterruptRecord:
        with get_file_lock(self.store_path):
            data = self._load(interrupt_id)
        if interrupt_id not in data:
            raise KeyError(f"Interrupt not found: {interrupt_id}")
        return InterruptRecord(**data[interrupt_id])

    @property
    def using_redis(self) -> bool:
        return bool(self.redis_url)

    def list_pending(self) -> List[InterruptRecord]:
        with get_file_lock(self.store_path):
            data = self._load()
        out: List[InterruptRecord] = []
        expired_recs: List[InterruptRecord] = []
        for v in data.values():
            if v.get("status") == "PENDING":
                rec = InterruptRecord(**v)
                if self._is_expired(rec):
                    rec.status = "EXPIRED"
                    expired_recs.append(rec)
                else:
                    out.append(rec)
        for rec in expired_recs:
            self._save_record(rec)
            record_hitl_outcome("expired")
        return out

    def list_all(self) -> List[InterruptRecord]:
        with get_file_lock(self.store_path):
            data = self._load()
        return [InterruptRecord(**v) for v in data.values()]

    def resume_from_interrupt(
        self,
        interrupt_id: str,
        decision: Literal["APPROVE", "REJECT"],
        approver_id: str,
        comment: str = "",
        approver_role: str = "approver",
        *, execute: bool = True,
    ) -> InterruptRecord:
        with get_file_lock(self.store_path):
            data = self._load(interrupt_id)
            if interrupt_id not in data:
                raise KeyError(f"Interrupt not found: {interrupt_id}")
            rec = InterruptRecord(**data[interrupt_id])
            if rec.status == "EXPIRED":
                # A mirror conflict is treated as expired for this read only.
                raise TimeoutError(f"Interrupt {interrupt_id} expired or differs from its mirror")
            if rec.status == "PENDING" and self._is_expired(rec):
                rec.status = "EXPIRED"
                self._save_record(rec)
                record_hitl_outcome("expired")
                raise TimeoutError(f"Interrupt {interrupt_id} has expired at {rec.expires_at}")
            if rec.status != "PENDING" or decision not in ("APPROVE", "REJECT"):
                raise ValueError("Approval already decided or invalid decision")
            if not approver_id.strip() or approver_role not in (
                "approver", "local_desktop", "public_demo_approver", "dev_operator_approver",
            ):
                raise ValueError("Approver identity required")
            if decision == "APPROVE" and rec.binding and not rec.has_scope():
                raise ValueError("Approval evidence changed")
            sig = hashlib.sha256(f"{interrupt_id}:{approver_id}:{decision}:{comment}".encode("utf-8")).hexdigest()[:24]
            rec.status = "APPROVED" if decision == "APPROVE" else "REJECTED"
            rec.approver_signature = f"{approver_id}_sha256_{sig}"
            rec.approver_role = approver_role
            rec.resumed_at = datetime.now(timezone.utc).isoformat()
            rec.execute_approved = execute and decision == "APPROVE"
            rec.decision_digest = rec.decision_fingerprint()
            self._save_record(rec)
            record_hitl_outcome(rec.status)
            return rec

    async def asuspend(self, *args: Any, **kwargs: Any) -> InterruptRecord:
        return await asyncio.to_thread(self.suspend, *args, **kwargs)

    async def aget(self, interrupt_id: str) -> InterruptRecord:
        return await asyncio.to_thread(self.get, interrupt_id)

    async def alist_pending(self) -> List[InterruptRecord]:
        return await asyncio.to_thread(self.list_pending)

    def pending_matches(self, rec: InterruptRecord | None, row: dict, *, scope: dict | None = None) -> bool:
        """Validate a pending operation projection without claiming or changing its reservation."""
        try:
            if (not rec or row.get("decision_claimed") or rec.status != "PENDING" or rec.interrupt_id != row["interrupt_id"]
                    or rec.run_id != row["root_run_id"] or self._is_expired(rec) or not rec.has_scope()
                    or rec.resumed_at or rec.decision_digest or self._marker(rec.interrupt_id).exists()):
                return False
            bound = rec.payload["intent"]
            if scope is not None and bound != scope:
                return False
            tenant, target, action, reference = identity(*bound["identity"])
            tool = "erp.create_voucher"
            if rec.payload.get("app_type") == "order_batch":
                if (action != "CREATE" or not rec.payload.get("batch_id")
                        or rec.payload.get("sync_treasury") is not False or rec.payload.get("order_digest")
                        or rec.payload.get("business_id") != reference
                        or type(rec.payload.get("source_row")) is not int):
                    return False
                tool = "erp.create_order"
            elif rec.payload.get("order_digest"):
                profile = rec.payload["profile_id"]
                if (target != web_target(profile) or action != "SUBMIT"
                        or row["legacy_digest"] != rec.payload["order_digest"]):
                    return False
                tool = f"{profile.replace('-', '_')}.submit_entry"
            elif rec.payload.get("app_type") == "desktop":
                profile = rec.payload["profile_id"].casefold()
                if target != "desktop:" + profile or action != "EXECUTE":
                    return False
                tool = "desktop.auto." + profile
                if rec.payload.get("continuation"):
                    action += "_AFTER_" + rec.payload["continuation"]
            return (rec.tool_name == tool and rec.idempotency_key == reference
                    and (tenant, target, action, reference) == identity(*json.loads(row["k"])))
        except (AttributeError, KeyError, TypeError, ValueError, OSError):
            return False

    def current_pending(self, row: dict, scope: dict) -> bool:
        try:
            return self.pending_matches(self.get(row["interrupt_id"]), row, scope=scope)
        except (AttributeError, KeyError, TypeError, ValueError, OSError, redis.exceptions.RedisError):
            return False

    async def aresume_from_interrupt(self, *args: Any, **kwargs: Any) -> InterruptRecord:
        return await asyncio.to_thread(self.resume_from_interrupt, *args, **kwargs)

    def _approval(self, iid: str, *, tool: str, key: str, scope: dict, attempt: str,
                  root: str = "") -> InterruptRecord | None:
        try:
            rec = self.get(iid)
        except KeyError:
            return None
        if (rec.interrupt_id != iid or rec.status != "APPROVED" or not rec.execute_approved
                or not rec.has_scope() or self._is_expired(rec) or not rec.approver_signature
                or rec.decision_digest != rec.decision_fingerprint()
                or rec.tool_name != tool or rec.idempotency_key != key or not attempt
                or (root and root != rec.run_id) or rec.payload["intent"] != scope):
            return None
        return rec

    def approval_matches(self, iid: str, **expected: Any) -> bool:
        """Check scope before a read-only lookup, without claiming permission to dispatch."""
        return self._approval(iid, **expected) is not None

    def _marker(self, iid: str) -> Path:
        return self.store_path.with_name(self.store_path.name + ".claims") / digest(iid)

    def current_claim(self, iid: str, *, tool: str, key: str, scope: dict, attempt: str,
                      root: str = "") -> InterruptRecord | None:
        """Recheck at the click boundary without issuing or consuming a second approval."""
        rec = self._approval(iid, tool=tool, key=key, scope=scope, attempt=attempt, root=root)
        marker = self._marker(iid)
        if not rec or not marker.is_file() or marker.read_text("ascii") != digest([rec.decision_digest, attempt]):
            return None
        return None if self._is_expired(rec) else rec

    async def claim_approval(
        self, iid: str, *, tool: str, key: str, scope: dict, attempt: str,
        root: str = "", continuation: bool = False,
    ) -> InterruptRecord | None:
        """Claim before dispatch. A crash or an uncertain claim never permits retry."""
        check = self.current_claim if continuation else self._approval
        rec = await asyncio.to_thread(check, iid, tool=tool, key=key, scope=scope, attempt=attempt, root=root)
        if continuation or not rec:
            return rec
        # Exclusive creation also serializes independent processes on this installation.
        owner = digest([rec.decision_digest, attempt])
        marker = self._marker(iid)
        marker.parent.mkdir(exist_ok=True)
        try:
            with marker.open("x", encoding="ascii") as claim:
                claim.write(owner)
                claim.flush()
                os.fsync(claim.fileno())
        except FileExistsError:
            return None
        if self.redis_url:
            kv = RedisKVStore(self.redis_url, namespace="claims:" + self.redis_prefix.rstrip(":"))
            try:
                if not await kv.exclusive_set(iid, owner):
                    return None
            except (redis.exceptions.RedisError, OSError, TimeoutError):
                return None
            finally:
                await kv.aclose()
        return None if self._is_expired(rec) else rec

    @staticmethod
    def to_graph_interrupt(rec: InterruptRecord) -> GraphInterrupt:
        """封装为真实 openjiuwen GraphInterrupt(Interrupt(...)) 异常。"""
        return GraphInterrupt(
            Interrupt(
                {
                    "interrupt_id": rec.interrupt_id,
                    "run_id": rec.run_id,
                    "idempotency_key": rec.idempotency_key,
                    "tool_name": rec.tool_name,
                    "reason": rec.reason,
                    "risk_level": rec.risk_level,
                    "step_index": rec.step_index,
                    "payload": rec.payload,
                    "twin_diff": rec.twin_diff,
                }
            )
        )

    @staticmethod
    def build_interactive_resume_input(
        rec: InterruptRecord,
        node_id: str = "guardian_approval_gate",
    ) -> InteractiveInput:
        """构造 openjiuwen InteractiveInput 对象，绑定审批人签名与决策恢复挂起图。"""
        inp = InteractiveInput()
        decision_payload = {
            "interrupt_id": rec.interrupt_id,
            "status": rec.status,
            "approver_signature": rec.approver_signature,
            "resumed_at": rec.resumed_at,
        }
        inp.answer(rec.interrupt_id, decision_payload)
        inp.update(node_id, decision_payload)
        return inp
