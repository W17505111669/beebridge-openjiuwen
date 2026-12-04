"""Step 17：ExternalMemoryRail 经验隔离库、BeeBridgeMemoryProvider 与 SHA-256 链式防篡改审计账本。"""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from openjiuwen.core.memory.external.provider import MemoryProvider
from openjiuwen.harness.rails.memory.external_memory_rail import ExternalMemoryRail
from pydantic import BaseModel

from packages.openjiuwen_legacy_mcp.schemas import AuditBundle
from packages.openjiuwen_legacy_mcp.storage_utils import atomic_write_json, get_file_lock, locked_read_json


class ExperienceEntry(BaseModel):
    signature: str
    skill_id: str
    fault_type: str
    hits: int = 0
    failures: int = 0
    status: Literal["ACTIVE", "QUARANTINED"] = "ACTIVE"


class ExternalMemoryStore:
    """持久化经验治理库，自动隔离连续失败经验，阻断脏修复经验污染后续推理。"""

    def __init__(self, fail_threshold: int = 2, store_path: Optional[Path] = None) -> None:
        self.fail_threshold = fail_threshold
        self.store_path = store_path
        self._entries: Dict[str, ExperienceEntry] = {}
        self._mem_lock = threading.RLock()
        if self.store_path is not None:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            with get_file_lock(self.store_path):
                if not self.store_path.exists():
                    atomic_write_json(self.store_path, {})
                else:
                    raw = locked_read_json(self.store_path, {})
                    self._entries = {k: ExperienceEntry(**v) for k, v in raw.items()}

    def _persist(self) -> None:
        if self.store_path is not None:
            atomic_write_json(self.store_path, {k: v.model_dump() for k, v in self._entries.items()})

    def record_outcome(self, signature: str, skill_id: str, fault_type: str, success: bool) -> ExperienceEntry:
        lock = get_file_lock(self.store_path) if self.store_path is not None else self._mem_lock
        with lock:
            if self.store_path is not None and self.store_path.exists():
                raw = locked_read_json(self.store_path, {})
                for k, v in raw.items():
                    if k not in self._entries:
                        self._entries[k] = ExperienceEntry(**v)
            entry = self._entries.get(signature) or ExperienceEntry(signature=signature, skill_id=skill_id, fault_type=fault_type)
            entry.hits += 1
            if not success:
                entry.failures += 1
                if entry.failures >= self.fail_threshold:
                    entry.status = "QUARANTINED"
            self._entries[signature] = entry
            self._persist()
            return entry

    def is_usable(self, signature: str) -> bool:
        entry = self._entries.get(signature)
        return entry is not None and entry.status == "ACTIVE"

    def list_active(self) -> List[ExperienceEntry]:
        return [e for e in self._entries.values() if e.status == "ACTIVE"]

    def list_quarantined(self) -> List[ExperienceEntry]:
        return [e for e in self._entries.values() if e.status == "QUARANTINED"]

    def list_all(self) -> List[ExperienceEntry]:
        return list(self._entries.values())


class BeeBridgeMemoryProvider(MemoryProvider):
    """继承 openjiuwen Core MemoryProvider 的经验记忆提供器：仅检索 ACTIVE 经验，严格屏蔽 QUARANTINED 脏经验。"""

    def __init__(self, store: Optional[ExternalMemoryStore] = None) -> None:
        self.store = store or ExternalMemoryStore()
        self._initialized = True

    @property
    def name(self) -> str:
        return "beebridge-external-memory"

    async def initialize(self, **kwargs: Any) -> None:
        self._initialized = True

    def is_available(self) -> bool:
        return self._initialized

    def system_prompt_block(self) -> str | dict[str, str]:
        active = self.store.list_active()
        quarantined = self.store.list_quarantined()
        return (
            f"[BeeBridge ExternalMemory] active_heuristics={len(active)}, "
            f"quarantined_blocked={len(quarantined)} ({[q.signature for q in quarantined]})"
        )

    async def prefetch(self, query: str, **kwargs: Any) -> str:
        active = self.store.list_active()
        if not active:
            return ""
        matched = [
            f"- {e.signature} ({e.skill_id} / {e.fault_type}, hits={e.hits}, failures={e.failures})"
            for e in active
            if not query or e.skill_id in query or e.fault_type in query or e.signature in query
        ]
        if not matched:
            matched = [f"- {e.signature} ({e.skill_id}/{e.fault_type})" for e in active[:5]]
        return "Verified BeeBridge Experiences:\n" + "\n".join(matched)

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "memory.query_active_heuristics",
                "description": "Retrieve verified active UI healing heuristics (excluding quarantined patches)",
                "parameters": {"type": "object", "properties": {"fault_type": {"type": "string"}}},
            }
        ]

    async def handle_tool_call(self, tool_name: str, args: dict) -> str:
        fault = str(args.get("fault_type", ""))
        active = [e.model_dump() for e in self.store.list_active() if not fault or e.fault_type == fault]
        return json.dumps({"active": active, "quarantined_count": len(self.store.list_quarantined())}, ensure_ascii=False)

    async def sync_turn(self, user_msg: str, assistant_msg: str, **kwargs: Any) -> None:
        return None

    async def on_session_end(self, messages: list[dict[str, Any]]) -> None:
        return None

    async def shutdown(self) -> None:
        self._initialized = False


def create_beebridge_external_memory_rail(
    store: Optional[ExternalMemoryStore] = None,
    *,
    user_id: str = "beebridge-ops",
    scope_id: str = "dolibarr-erp-sync",
    session_id: str = "default",
) -> ExternalMemoryRail:
    """构造真实 openjiuwen ExternalMemoryRail 实例。"""
    return ExternalMemoryRail(
        provider=BeeBridgeMemoryProvider(store=store),
        user_id=user_id,
        scope_id=scope_id,
        session_id=session_id,
    )


class AuditLedger:
    """不可篡改 SHA-256 链式审计账本：每条审计包串联前序哈希，改动任意字节即验真失败。"""

    def __init__(self, ledger_path: Path) -> None:
        self.ledger_path = ledger_path
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with get_file_lock(self.ledger_path):
            if not self.ledger_path.exists():
                atomic_write_json(self.ledger_path, [])

    def _load(self) -> List[Dict]:
        return locked_read_json(self.ledger_path, [])

    @staticmethod
    def _compute_hash(bundle: AuditBundle) -> str:
        payload = bundle.model_dump(exclude={"bundle_sha256"})
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return "sha256:" + hashlib.sha256(raw).hexdigest()

    def append(self, bundle: AuditBundle) -> AuditBundle:
        with get_file_lock(self.ledger_path):
            chain = self._load()
            prev_hash = chain[-1]["bundle_sha256"] if chain else "GENESIS"
            bundle.prev_bundle_sha256 = prev_hash
            bundle.bundle_sha256 = self._compute_hash(bundle)
            chain.append(bundle.model_dump())
            atomic_write_json(self.ledger_path, chain)
            return bundle

    def verify_audit_chain(self) -> bool:
        with get_file_lock(self.ledger_path):
            chain = self._load()
        expected_prev = "GENESIS"
        for item in chain:
            b = AuditBundle(**item)
            if b.prev_bundle_sha256 != expected_prev:
                return False
            if b.bundle_sha256 != self._compute_hash(b):
                return False
            expected_prev = b.bundle_sha256
        return True

    def list_bundles(self) -> List[AuditBundle]:
        with get_file_lock(self.ledger_path):
            chain = self._load()
        return [AuditBundle(**item) for item in chain]
