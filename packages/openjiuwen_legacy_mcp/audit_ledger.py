"""Step 17：ExternalMemoryRail 经验隔离库与 SHA-256 链式防篡改审计账本。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel

from packages.openjiuwen_legacy_mcp.schemas import AuditBundle


class ExperienceEntry(BaseModel):
    signature: str
    skill_id: str
    fault_type: str
    hits: int = 0
    failures: int = 0
    status: Literal["ACTIVE", "QUARANTINED"] = "ACTIVE"


class ExternalMemoryStore:
    """对接 openJiuwen ExternalMemoryRail 抽象的持久化经验治理库，自动隔离连续失败经验。"""

    def __init__(self, fail_threshold: int = 2) -> None:
        self.fail_threshold = fail_threshold
        self._entries: Dict[str, ExperienceEntry] = {}

    def record_outcome(self, signature: str, skill_id: str, fault_type: str, success: bool) -> ExperienceEntry:
        entry = self._entries.get(signature) or ExperienceEntry(signature=signature, skill_id=skill_id, fault_type=fault_type)
        entry.hits += 1
        if not success:
            entry.failures += 1
            if entry.failures >= self.fail_threshold:
                entry.status = "QUARANTINED"
        self._entries[signature] = entry
        return entry

    def is_usable(self, signature: str) -> bool:
        entry = self._entries.get(signature)
        return entry is not None and entry.status == "ACTIVE"

    def list_quarantined(self) -> List[ExperienceEntry]:
        return [e for e in self._entries.values() if e.status == "QUARANTINED"]


class AuditLedger:
    """不可篡改 SHA-256 链式审计账本：每条审计包串联前序哈希，改动任意字节即验真失败。"""

    def __init__(self, ledger_path: Path) -> None:
        self.ledger_path = ledger_path
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.ledger_path.exists():
            self.ledger_path.write_text("[]", encoding="utf-8")

    def _load(self) -> List[Dict]:
        return json.loads(self.ledger_path.read_text(encoding="utf-8"))

    @staticmethod
    def _compute_hash(bundle: AuditBundle) -> str:
        payload = bundle.dict(exclude={"bundle_sha256"})
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return "sha256:" + hashlib.sha256(raw).hexdigest()

    def append(self, bundle: AuditBundle) -> AuditBundle:
        chain = self._load()
        prev_hash = chain[-1]["bundle_sha256"] if chain else "GENESIS"
        bundle.prev_bundle_sha256 = prev_hash
        bundle.bundle_sha256 = self._compute_hash(bundle)
        chain.append(bundle.dict())
        self.ledger_path.write_text(json.dumps(chain, ensure_ascii=False, indent=2), encoding="utf-8")
        return bundle

    def verify_audit_chain(self) -> bool:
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
        return [AuditBundle(**item) for item in self._load()]
