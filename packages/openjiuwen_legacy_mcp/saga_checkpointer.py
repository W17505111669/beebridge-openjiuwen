"""Step 15：openJiuwen Core BaseKVStore(Redis 7 AOF) + CheckpointerFactory + GraphInterrupt 持久化断点与风控策略引擎。"""
from __future__ import annotations

import hashlib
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


class PolicyEngine:
    """对齐 WorkSwarm /permissions (allow / ask / deny) 的动态风控策略引擎。"""

    DENY_TOOLS = {
        "erp.drop_ledger",
        "erp.batch_delete_all",
        "dolibarr.drop_database",
        "dolibarr.batch_delete_all",
    }

    def __init__(self, high_amount_threshold: float = 50000.0) -> None:
        self.high_amount_threshold = high_amount_threshold

    def evaluate(
        self,
        tool_name: str,
        amount: float = 0.0,
        is_first_l2_heal: bool = False,
        is_ambiguous: bool = False,
    ) -> Literal["allow", "ask", "deny"]:
        if tool_name in self.DENY_TOOLS:
            return "deny"
        if amount >= self.high_amount_threshold or is_first_l2_heal or is_ambiguous:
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
        if rec.status != "PENDING" or not rec.expires_at:
            return False
        cur = now or datetime.now(timezone.utc)
        try:
            exp = datetime.fromisoformat(rec.expires_at)
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            return cur >= exp
        except ValueError:
            return False

    def _redis_sync_client(self) -> Optional[redis.Redis]:
        if not self.redis_url:
            return None
        try:
            c = redis.Redis.from_url(self.redis_url, decode_responses=False, socket_connect_timeout=1.5)
            c.ping()
            return c
        except (redis.exceptions.RedisError, OSError):
            return None

    def _load(self) -> Dict[str, Dict[str, Any]]:
        data: Dict[str, Dict[str, Any]] = locked_read_json(self.store_path, {})
        rc = self._redis_sync_client()
        if rc is not None:
            try:
                for k in rc.scan_iter(match=f"{self.redis_prefix}*"):
                    raw = rc.get(k)
                    if raw:
                        decoded = _decode_kv_value(raw) if isinstance(raw, bytes) else raw
                        if isinstance(decoded, str) and decoded.lstrip().startswith("{"):
                            rec = json.loads(decoded)
                            data[rec["interrupt_id"]] = rec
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
        self._save_record(rec)
        return rec

    def get(self, interrupt_id: str) -> InterruptRecord:
        with get_file_lock(self.store_path):
            data = self._load()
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
    ) -> InterruptRecord:
        with get_file_lock(self.store_path):
            data = self._load()
            if interrupt_id not in data:
                raise KeyError(f"Interrupt not found: {interrupt_id}")
            rec = InterruptRecord(**data[interrupt_id])
            if rec.status == "EXPIRED" or self._is_expired(rec):
                rec.status = "EXPIRED"
                self._save_record(rec)
                record_hitl_outcome("expired")
                raise TimeoutError(f"Interrupt {interrupt_id} has expired at {rec.expires_at}")
            sig = hashlib.sha256(f"{interrupt_id}:{approver_id}:{decision}:{comment}".encode("utf-8")).hexdigest()[:24]
            rec.status = "APPROVED" if decision == "APPROVE" else "REJECTED"
            rec.approver_signature = f"{approver_id}_sha256_{sig}"
            rec.approver_role = approver_role
            rec.resumed_at = datetime.now(timezone.utc).isoformat()
            self._save_record(rec)
            record_hitl_outcome(rec.status)
            return rec

    async def asuspend(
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
        with get_file_lock(self.store_path):
            data = locked_read_json(self.store_path, {})
            data[rec.interrupt_id] = rec.model_dump()
            atomic_write_json(self.store_path, data)
        if self.redis_url:
            kv = RedisKVStore(self.redis_url, namespace=self.redis_prefix.rstrip(":"))
            try:
                await kv.set(rec.interrupt_id, rec.model_dump_json())
            except (redis.exceptions.RedisError, OSError, TimeoutError) as exc:
                logger.warning("Redis asuspend(%s) offline fallback to local snapshot: %s", rec.interrupt_id, exc)
            finally:
                await kv.aclose()
        return rec

    async def aget(self, interrupt_id: str) -> InterruptRecord:
        if self.redis_url:
            kv = RedisKVStore(self.redis_url, namespace=self.redis_prefix.rstrip(":"))
            try:
                raw = await kv.get(interrupt_id)
                if isinstance(raw, str):
                    return InterruptRecord.model_validate_json(raw)
            except (redis.exceptions.RedisError, OSError) as exc:
                logger.warning("Redis aget(%s) offline fallback to local snapshot: %s", interrupt_id, exc)
            finally:
                await kv.aclose()
        return self.get(interrupt_id)

    async def alist_pending(self) -> List[InterruptRecord]:
        if self.redis_url:
            kv = RedisKVStore(self.redis_url, namespace=self.redis_prefix.rstrip(":"))
            try:
                items = await kv.get_by_prefix("")
                out: List[InterruptRecord] = []
                for val in items.values():
                    if isinstance(val, str):
                        rec = InterruptRecord.model_validate_json(val)
                        if rec.status == "PENDING":
                            if self._is_expired(rec):
                                rec.status = "EXPIRED"
                                await kv.set(rec.interrupt_id, rec.model_dump_json())
                            else:
                                out.append(rec)
                if out:
                    return out
            finally:
                await kv.aclose()
        return self.list_pending()

    async def aresume_from_interrupt(
        self,
        interrupt_id: str,
        decision: Literal["APPROVE", "REJECT"],
        approver_id: str,
        comment: str = "",
        approver_role: str = "approver",
    ) -> InterruptRecord:
        rec = await self.aget(interrupt_id)
        if rec.status == "EXPIRED" or self._is_expired(rec):
            rec.status = "EXPIRED"
            with get_file_lock(self.store_path):
                data = locked_read_json(self.store_path, {})
                data[rec.interrupt_id] = rec.model_dump()
                atomic_write_json(self.store_path, data)
            if self.redis_url:
                kv = RedisKVStore(self.redis_url, namespace=self.redis_prefix.rstrip(":"))
                try:
                    await kv.set(rec.interrupt_id, rec.model_dump_json())
                except (redis.exceptions.RedisError, OSError, TimeoutError) as exc:
                    logger.warning("Redis expire(%s) offline fallback to local snapshot: %s", rec.interrupt_id, exc)
                finally:
                    await kv.aclose()
            record_hitl_outcome("expired")
            raise TimeoutError(f"Interrupt {interrupt_id} has expired at {rec.expires_at}")
        sig = hashlib.sha256(f"{interrupt_id}:{approver_id}:{decision}:{comment}".encode("utf-8")).hexdigest()[:24]
        rec.status = "APPROVED" if decision == "APPROVE" else "REJECTED"
        rec.approver_signature = f"{approver_id}_sha256_{sig}"
        rec.approver_role = approver_role
        rec.resumed_at = datetime.now(timezone.utc).isoformat()
        with get_file_lock(self.store_path):
            data = locked_read_json(self.store_path, {})
            data[rec.interrupt_id] = rec.model_dump()
            atomic_write_json(self.store_path, data)
        if self.redis_url:
            kv = RedisKVStore(self.redis_url, namespace=self.redis_prefix.rstrip(":"))
            try:
                await kv.set(rec.interrupt_id, rec.model_dump_json())
            except (redis.exceptions.RedisError, OSError, TimeoutError) as exc:
                logger.warning("Redis aresume(%s) offline fallback to local snapshot: %s", rec.interrupt_id, exc)
            finally:
                await kv.aclose()
        record_hitl_outcome(rec.status)
        return rec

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
