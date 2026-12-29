"""Step 17：ExternalMemoryRail 经验隔离库、BeeBridgeMemoryProvider 与 SHA-256 链式防篡改审计账本。"""
from __future__ import annotations

import hashlib
import json
import threading
import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from openjiuwen.core.memory.external.provider import MemoryProvider
from openjiuwen.harness.rails.memory.external_memory_rail import ExternalMemoryRail
from pydantic import BaseModel

from packages.openjiuwen_legacy_mcp.audit_facts import projection
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle
from packages.openjiuwen_legacy_mcp.storage_utils import atomic_write_json, get_file_lock, locked_read_json


logger = logging.getLogger(__name__)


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


# Last resort when no local sink remains writable. Shared across instances in this process.
_unsaved: dict[Path, dict[str, tuple]] = {}


class AuditLedger:
    """不可篡改 SHA-256 链式审计账本：每条审计包串联前序哈希，改动任意字节即验真失败。"""

    def __init__(self, ledger_path: Path) -> None:
        self.ledger_path = ledger_path
        self.queue_path = ledger_path.with_name(ledger_path.name + ".pending.sqlite3")
        self._unsaved = _unsaved.setdefault(ledger_path.resolve(), {})
        self.fallback_path = ledger_path.with_name(ledger_path.name + ".pending.json")
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with get_file_lock(self.ledger_path):
            if not self.ledger_path.exists() and not self.queue_path.exists() and not self.fallback_path.exists():
                atomic_write_json(self.ledger_path, [])

    def _load(self) -> List[Dict]:
        chain = json.loads(self.ledger_path.read_text(encoding="utf8"))
        if not isinstance(chain, list):
            raise ValueError("Invalid audit ledger")
        return chain

    @staticmethod
    def _compute_hash(bundle: AuditBundle) -> str:
        payload = bundle.model_dump(exclude={"bundle_sha256"})
        if bundle.outcome is None:
            # Pre-outcome entries were signed without this key.
            payload.pop("outcome", None)
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return "sha256:" + hashlib.sha256(raw).hexdigest()

    def _queue(self) -> sqlite3.Connection:
        # Claim creation exclusively. A truncated or unrelated file is never a fresh queue.
        with get_file_lock(self.queue_path):
            try:
                self.queue_path.touch(exist_ok=False)
            except FileExistsError:
                new = False
            else:
                new = True
            db = sqlite3.connect(self.queue_path.resolve().as_uri() + "?mode=rw", timeout=10, uri=True)
            try:
                if new:
                    db.execute("CREATE TABLE pending (action TEXT PRIMARY KEY, payload TEXT, digest TEXT)")
                db.execute("SELECT action, payload, digest FROM pending LIMIT 0")
            except sqlite3.Error:
                db.close()
                raise
            return db

    def _emergency_files(self) -> list[Path]:
        # glob suppresses permission errors. Enumeration failure must keep writes frozen.
        name = self.fallback_path.name
        return [path for path in self.ledger_path.parent.iterdir()
                if path.name == name or (path.name.startswith(name + ".") and path.name.endswith(".json"))]

    def _pending(self, db: sqlite3.Connection) -> tuple[list[Path], list[tuple[str, str, AuditBundle]]]:
        records = db.execute("SELECT action,payload,digest FROM pending ORDER BY rowid").fetchall()
        files = self._emergency_files()
        for path in files:
            records.extend(self._fallback(path))
        records.extend(self._unsaved.values())
        pending = []
        for action, payload, digest in records:
            if (not isinstance(payload, str) or not isinstance(action, str) or not action
                    or hashlib.sha256(payload.encode()).hexdigest() != digest):
                raise ValueError("Damaged pending evidence")
            bundle = AuditBundle.model_validate_json(payload)
            if (bundle.evidence_v2 or {}).get("action_id") != action:
                raise ValueError("Mismatched action")
            pending.append((action, payload, bundle))
        return files, pending

    def resolve_pending(self, rows: list[dict]) -> None:
        """An unrelated freeze must not downgrade a previously recovered action."""
        waiting = [r for r in rows if r.get("audit_status") == "PENDING" and r.get("evidence_v2")]
        if not waiting:
            return
        try:
            with get_file_lock(self.ledger_path), closing(self._queue()) as db:
                chain = self._load()
                if not self._valid(chain):
                    return
                _, pending = self._pending(db)
                unconfirmed = {action for action, _, _ in pending}
                sealed = {(item.get("evidence_v2") or {}).get("action_id"): AuditBundle(**item)
                          for item in chain if item.get("evidence_v2")}
        except (OSError, ValueError, TypeError, sqlite3.Error):
            return
        for row in waiting:
            action = row["evidence_v2"].get("action_id")
            bundle = sealed.get(action)
            if (action and action not in unconfirmed and bundle and bundle.run_id == row.get("run_id")
                    and bundle.evidence_v2 == row["evidence_v2"]):
                row.update(projection(bundle))

    def writes_frozen(self) -> bool:
        """A damaged queue or unreadable chain cannot permit another write."""
        try:
            if self._unsaved or self._emergency_files():
                return True
            with closing(self._queue()) as db:
                if db.execute("SELECT 1 FROM pending LIMIT 1").fetchone():
                    return True
            return not self.verify_audit_chain()
        except (OSError, ValueError, TypeError, sqlite3.Error):
            return True

    def check_write(self) -> None:
        if self.writes_frozen():
            raise PermissionError("Audit recovery required. Writes frozen.")

    @staticmethod
    def _fallback(path: Path) -> list:
        records = json.loads(path.read_text(encoding="utf8"))
        if (not isinstance(records, list) or not records or any(
            not isinstance(r, list) or len(r) != 3 or not all(isinstance(v, str) and v for v in r)
            for r in records
        )):
            raise ValueError("Damaged emergency audit queue")
        return records

    def seal(self, bundle: AuditBundle) -> AuditBundle:
        """Persist a minimal recovery record before touching the JSON ledger."""
        action = bundle.evidence_v2["action_id"]
        bundle.twin_verified = bundle.evidence_v2.get("twin_state") == "VERIFIED"
        # Do not queue a replayable payload, DOM changes, or raw screenshots.
        payload = bundle.model_dump_json(exclude={"dom_diff", "bundle_sha256", "prev_bundle_sha256"})
        digest = hashlib.sha256(payload.encode()).hexdigest()
        with get_file_lock(self.ledger_path):
            record = (action, payload, digest)
            try:
                with closing(self._queue()) as db, db:
                    db.execute("INSERT INTO pending VALUES (?,?,?)", record)
            except (OSError, sqlite3.Error):
                try:
                    # Per-action files avoid a cross-process read/modify/write race during SQLite outages.
                    path = self.fallback_path.with_name(f"{self.fallback_path.name}.{digest}.json")
                    atomic_write_json(path, [record])
                except (OSError, ValueError, TypeError):
                    self._unsaved[action] = record
                    logger.critical("Both audit sinks unavailable for %s. Keep process open for recovery.", action)
                return bundle
            try:
                with closing(self._queue()) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    if not db.execute("SELECT 1 FROM pending WHERE action=?", (action,)).fetchone():
                        # Another process already completed recovery.
                        return next(b for b in self.list_bundles() if (b.evidence_v2 or {}).get("action_id") == action)
                    signed = self.append(bundle.model_copy(deep=True))
                    db.execute("DELETE FROM pending WHERE action=?", (action,))
                return signed
            except Exception as exc:
                logger.error("Audit pending for %s (%s)", action, type(exc).__name__)
                return bundle

    def recover_pending(self) -> int:
        """Evidence only. No callbacks, business tools or orders are available here."""
        with get_file_lock(self.ledger_path), closing(self._queue()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not self.verify_audit_chain():
                raise ValueError("Invalid audit chain")
            seen = {(b.evidence_v2 or {}).get("action_id"): b for b in self.list_bundles()}
            files, pending = self._pending(db)
            for action, payload, bundle in pending:
                if action in seen:
                    # A crash may occur after atomic replacement but before queue cleanup.
                    if seen[action].model_dump_json(exclude={"dom_diff", "bundle_sha256", "prev_bundle_sha256"}) != payload:
                        raise ValueError("Conflicting action")
                else:
                    seen[action] = self.append(bundle)
                db.execute("DELETE FROM pending WHERE action=?", (action,))
            for path in files:
                path.unlink()
            self._unsaved.clear()
            return len(pending)

    def append(self, bundle: AuditBundle) -> AuditBundle:
        with get_file_lock(self.ledger_path):
            chain = self._load()
            if not self._valid(chain):
                raise ValueError("Invalid audit chain")
            prev_hash = chain[-1]["bundle_sha256"] if chain else "GENESIS"
            bundle.prev_bundle_sha256 = prev_hash
            bundle.bundle_sha256 = self._compute_hash(bundle)
            chain.append(bundle.model_dump(exclude={"outcome"} if bundle.outcome is None else set()))
            atomic_write_json(self.ledger_path, chain)
            return bundle

    def verify_audit_chain(self) -> bool:
        try:
            with get_file_lock(self.ledger_path):
                return self._valid(self._load())
        except (OSError, ValueError, TypeError):
            return False

    def _valid(self, chain: list) -> bool:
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
