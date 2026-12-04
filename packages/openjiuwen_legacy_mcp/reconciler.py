"""Step 16：跨老系统三方业务对账器（Reconciler）与 Saga 逆向冲销引擎（支持 UI-Only 异步补偿 + Oracle 同步回退）。"""
from __future__ import annotations

import inspect
from typing import Any, Awaitable, Callable, Dict, List, Tuple, Union

from packages.openjiuwen_legacy_mcp.errors import ReconciliationFailedError, SagaCompensationTriggeredError


class BusinessReconciler:
    """auditor 核心对账器：绝不轻信前端成功提示，强制从真实目标系统（UI 页面抓取或评测 Oracle）逐字段核对。"""

    def reconcile(
        self,
        expected: Dict[str, Any],
        erp_rows: List[Dict[str, Any]],
        finance_rows: List[Dict[str, Any]] | None = None,
    ) -> Tuple[float, Dict[str, Any]]:
        key = str(expected["idempotency_key"])
        erp_match = next((r for r in erp_rows if str(r.get("idempotency_key")) == key and r.get("status") == "POSTED"), None)
        if erp_match is None:
            raise ReconciliationFailedError(f"ERP voucher {key} not found in POSTED state", {"idempotency_key": key})

        checks: Dict[str, bool] = {
            "erp_idempotency_key": str(erp_match.get("idempotency_key")) == key,
            "erp_amount": abs(float(erp_match.get("amount", -1)) - float(expected["amount"])) < 1e-6,
            "erp_tax_id": str(erp_match.get("tax_id", "")) == str(expected.get("tax_id", "")),
        }
        if finance_rows is not None:
            fin_match = next((r for r in finance_rows if str(r.get("idempotency_key")) == key and r.get("status") == "POSTED"), None)
            checks["finance_exists"] = fin_match is not None
            checks["finance_amount"] = (
                fin_match is not None and abs(float(fin_match.get("amount", -1)) - float(expected["amount"])) < 1e-6
            )

        rate = round(sum(1 for ok in checks.values() if ok) / len(checks), 4)
        if rate < 1.0:
            raise ReconciliationFailedError(
                f"Reconciliation failed for {key}: rate={rate:.2%}",
                {"idempotency_key": key, "rate": rate, "checks": checks},
            )
        return rate, checks


class SagaCompensator:
    """跨无接口老系统分布式事务补偿器：按逆序执行 UI 作废操作（或受控补偿动作），杜绝脏账。"""

    def __init__(self) -> None:
        self._stack: List[Tuple[str, Callable[[], Union[Dict[str, Any], Awaitable[Dict[str, Any]]]]]] = []

    def record_step(self, step_name: str, compensate_fn: Callable[[], Dict[str, Any]]) -> None:
        self._stack.append((step_name, compensate_fn))

    def record_async_step(
        self,
        step_name: str,
        compensate_fn: Callable[[], Awaitable[Dict[str, Any]]],
    ) -> None:
        self._stack.append((step_name, compensate_fn))

    def rollback_all(self, reason: str) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        while self._stack:
            step_name, fn = self._stack.pop()
            res = fn()
            if inspect.isawaitable(res):
                raise RuntimeError(f"Async compensation step {step_name} requires `await arollback_all(...)`")
            results.append({"compensated_step": step_name, "result": res, "reason": reason})
        return results

    async def arollback_all(self, reason: str) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        while self._stack:
            step_name, fn = self._stack.pop()
            res = fn()
            if inspect.isawaitable(res):
                res = await res
            results.append({"compensated_step": step_name, "result": res, "reason": reason})
        return results
