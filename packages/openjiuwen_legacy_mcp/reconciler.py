"""Step 16：跨老系统三方业务对账器（Reconciler）与 Saga 逆向冲销引擎（支持 UI-Only 异步补偿 + Oracle 同步回退）。"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

from .compensation import Creation, VoidAuthority, VoidPlan, void_verdict

from packages.openjiuwen_legacy_mcp.errors import ReconciliationFailedError
from packages.openjiuwen_legacy_mcp.order_evidence import amount_minor, judge, judge_fields


def _dolibarr_fields(row: dict) -> dict:
    # Both Dolibarr ledgers write name_alias, nom, siren, capital.
    fields = {k: str(row.get(k) or "").strip() for k in ("idempotency_key", "vendor", "tax_id")}
    fields["amount_minor"] = amount_minor(row.get("amount"))
    return fields


class BusinessReconciler:
    """auditor 核心对账器：绝不轻信前端成功提示，强制从真实目标系统（UI 页面抓取或评测 Oracle）逐字段核对。"""

    def compare_expense_fields(self, expected: dict, ticket: dict) -> tuple[float, dict]:
        """Compare fields only. This does not prove ledger presence or uniqueness."""
        wanted = _dolibarr_fields(expected)
        observed = dict(_dolibarr_fields(ticket), status=ticket.get("status"))
        status = judge_fields(wanted, observed)
        if status != "VERIFIED":
            raise ReconciliationFailedError("Expense fields differ", {"status": status, "rate": 0.0})
        return 1.0, {field: True for field in wanted}

    def reconcile(
        self,
        expected: Dict[str, Any],
        erp_rows: List[Dict[str, Any]],
        finance_rows: List[Dict[str, Any]] | None = None,
        *,
        compare_vendor: bool = False,
    ) -> Tuple[float, Dict[str, Any]]:
        wanted = _dolibarr_fields(expected)
        checks = {}
        for target, rows in (("erp", erp_rows), ("finance", finance_rows)):
            if target == "finance" and rows is None:
                continue
            observed = [
                dict(_dolibarr_fields(r), rowid=r.get("rowid"), status=r.get("status"))
                for r in rows
            ]
            result = judge(wanted, observed, complete=getattr(rows, "complete", False))
            if result != "VERIFIED":
                raise ReconciliationFailedError(
                    f"{target}: {result}",
                    {"idempotency_key": wanted["idempotency_key"], "rate": 0.0,
                     "status": result, "target": target, "checks": checks},
                )
            checks.update({f"{target}_{field}": True for field in ("idempotency_key", "amount", "tax_id", "vendor")})
        checks["vendor"] = True
        if finance_rows is not None:
            checks["finance_exists"] = True
        return 1.0, checks


class SagaCompensator:
    """Guardian builds the reverse list only after all creation evidence matches.

    A command result is diagnostic only. Scout supplies new observations after
    every attempt. An unresolved downstream operation stops the reverse walk.
    """

    def __init__(self, plan: VoidPlan, authority: VoidAuthority):
        self.plan = plan
        self.authority = authority
        self.steps = [
            {"target": c.target, "rowid": c.rowid, "result": {"status": "NOT_ATTEMPTED"}}
            for c in reversed(plan.created)
        ]
        self._attempted = set()
        self._claimed = False
        self._authorized: Creation | None = None

    @classmethod
    def prepare(cls, authority: VoidAuthority, run_id: str, order: dict, sources: dict[str, str],
                rows: dict[str, list]) -> SagaCompensator | None:
        plan = authority.lookup(order["idempotency_key"])
        if plan is None:
            return None
        if type(plan) is not VoidPlan or not plan.valid_for(run_id, order, sources):
            raise ValueError("Invalid creation evidence")
        saga = cls(plan, authority)
        if saga.observe(rows) is None:
            raise ValueError("Creation evidence differs from current records")
        return saga

    def observe(self, rows: dict[str, list]) -> list[tuple[str, str, str]] | None:
        observed = []
        for c in self.plan.created:
            ledger = rows.get(c.target)
            if getattr(ledger, "complete", False) is not True or len(ledger) != 1:
                return None
            record = ledger[0]
            status = record.get("status")
            if (str(record.get("rowid")) != c.rowid or not self.plan.matches(record)
                    or status not in ("POSTED", "VOIDED")):
                return None
            observed.append((c.target, c.rowid, status))
        return observed

    def verdict(self, rows: dict[str, list]) -> str:
        observed = self.observe(rows)
        owned = {(c.target, c.rowid) for c in self.plan.created}
        return void_verdict(owned, observed or [], complete=observed is not None)

    def readback_proof(self, rows: dict[str, list], read_at: dict[str, str]) -> dict | None:
        """Bind each target to the last independent observation, never to an action receipt."""
        observed = self.observe(rows)
        if not observed or any(not read_at.get(target) for target, _, _ in observed):
            return None
        return {
            "original_run_id": self.plan.run_id,
            "targets": [
                dict(target=target, source=creation.source, rowid=rid, status=status, read_at=read_at[target])
                for creation, (target, rid, status) in zip(self.plan.created, observed, strict=True)
            ],
        }

    def pending(self, rows: dict[str, list]) -> Creation | None:
        observed = self.observe(rows)
        if observed is None:
            return None
        for c, (_, _, status) in zip(reversed(self.plan.created), reversed(observed), strict=False):
            if status == "POSTED":
                return None if c in self._attempted else c
        return None

    def authorize(self, rows: dict[str, list]) -> Creation | None:
        item = self.pending(rows)
        if item and not self._claimed:
            self._claimed = self.authority.consume(self.plan) is True
        self._authorized = item if self._claimed else None
        return self._authorized

    async def attempt(self, item: Creation, action) -> None:
        if item != self._authorized or item in self._attempted or item not in self.plan.created:
            raise ValueError("No unspent compensation permission")
        self._authorized = None
        self._attempted.add(item)
        step = next(s for s in self.steps if s["target"] == item.target)
        try:
            step["result"] = await action(item)
        except Exception as exc:
            step["result"] = {"status": "UNVERIFIED", "error": type(exc).__name__}
