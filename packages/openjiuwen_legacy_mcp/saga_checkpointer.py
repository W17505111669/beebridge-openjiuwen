"""Step 15：openJiuwen Core GraphInterrupt 持久化断点审批与风控策略引擎。"""
from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from packages.openjiuwen_legacy_mcp.errors import HighRiskApprovalRequiredError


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
    status: Literal["PENDING", "APPROVED", "REJECTED"] = "PENDING"
    approver_signature: str = ""


class PolicyEngine:
    """对齐 WorkSwarm /permissions (allow / ask / deny) 的动态风控策略引擎。"""

    DENY_TOOLS = {"erp.drop_ledger", "erp.batch_delete_all"}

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
    """持久化断点存储：支持进程重启后从磁盘/Redis 精确还原 GraphInterrupt 上下文。"""

    def __init__(self, store_path: Path) -> None:
        self.store_path = store_path
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.store_path.exists():
            self.store_path.write_text("{}", encoding="utf-8")

    def _load(self) -> Dict[str, Dict[str, Any]]:
        return json.loads(self.store_path.read_text(encoding="utf-8"))

    def _save(self, data: Dict[str, Dict[str, Any]]) -> None:
        self.store_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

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
    ) -> InterruptRecord:
        interrupt_id = f"INT-{uuid.uuid4().hex[:8].upper()}"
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
        )
        data = self._load()
        data[interrupt_id] = rec.dict()
        self._save(data)
        return rec

    def get(self, interrupt_id: str) -> InterruptRecord:
        data = self._load()
        if interrupt_id not in data:
            raise KeyError(f"Interrupt not found: {interrupt_id}")
        return InterruptRecord(**data[interrupt_id])

    def list_pending(self) -> List[InterruptRecord]:
        return [InterruptRecord(**v) for v in self._load().values() if v.get("status") == "PENDING"]

    def resume_from_interrupt(
        self,
        interrupt_id: str,
        decision: Literal["APPROVE", "REJECT"],
        approver_id: str,
        comment: str = "",
    ) -> InterruptRecord:
        data = self._load()
        if interrupt_id not in data:
            raise KeyError(f"Interrupt not found: {interrupt_id}")
        rec = InterruptRecord(**data[interrupt_id])
        sig = hashlib.sha256(f"{interrupt_id}:{approver_id}:{decision}:{comment}".encode("utf-8")).hexdigest()[:24]
        rec.status = "APPROVED" if decision == "APPROVE" else "REJECTED"
        rec.approver_signature = f"{approver_id}_sha256_{sig}"
        data[interrupt_id] = rec.dict()
        self._save(data)
        return rec
