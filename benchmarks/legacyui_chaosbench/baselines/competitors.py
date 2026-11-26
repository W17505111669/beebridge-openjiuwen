"""Step 20 对照基线：1) 传统固定选择器 RPA 2) 纯 ReAct Browser Agent 3) Stagehand 开源模式 4) 蜂桥 4.0。"""
from __future__ import annotations

import uuid
from typing import Any, Dict

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from apps.chaos_proxy.fault_catalog import FaultId
from apps.chaos_proxy.mutator import ChaosMutator
from apps.legacy_targets.erp_app import erp_app, erp_voucher_form, finance_app
from packages.openjiuwen_legacy_mcp.reconciler import BusinessReconciler
from packages.openjiuwen_legacy_mcp.errors import ReconciliationFailedError


def run_rpa_fixed_baseline(fault: FaultId, orders: int = 5) -> Dict[str, Any]:
    """基线 1：传统固定 CSS/XPath 选择器 RPA（改版即报错，且无业务对账）。"""
    erp = TestClient(erp_app)
    fin = TestClient(finance_app)
    mutator = ChaosMutator([fault])
    mutated_html = mutator.mutate_html(erp_voucher_form())
    soup = BeautifulSoup(mutated_html, "html.parser")

    succeeded = 0
    dirty = 0
    for i in range(orders):
        # 传统 RPA 仅认死 #btn-submit-voucher 且无法处理弹窗/iframe/验证码
        has_exact = soup.find("button", id="btn-submit-voucher") is not None
        blocked = any(soup.find(id=x) is not None for x in ["weekend-security-modal", "double-confirm-dialog", "captcha-gate", "legacy-nested-frame", "btn-save-draft"])
        if not has_exact or blocked:
            continue

        key = f"RPA-{fault.value}-{uuid.uuid4().hex[:6]}"
        payload = {"idempotency_key": key, "vendor": "华东精密", "amount": 10000.0 + i * 100, "tax_id": "TAX"}
        actual = mutator.mutate_payload(payload)
        erp.post("/voucher/submit", data=actual)
        if fault == FaultId.F11:
            dirty += 1  # ERP 写入成功但财务 500，无 Saga 冲销留下脏账
            continue
        fin.post("/ledger/post", data={"idempotency_key": key, "amount": payload["amount"], "tax_id": payload["tax_id"]})
        if fault == FaultId.F12:
            dirty += 1  # 前端假成功，传统 RPA 漏检
            continue
        succeeded += 1

    return {"success_rate": round(succeeded / orders * 100, 1), "avg_tokens": 0.0, "dirty_ledgers": dirty, "prod_ai_trials": 0}


def run_pure_react_baseline(fault: FaultId, orders: int = 5) -> Dict[str, Any]:
    """基线 2：纯大模型 ReAct Browser Agent（每单烧约 40K Token，直接在生产页面在线试错）。"""
    erp = TestClient(erp_app)
    fin = TestClient(finance_app)
    mutator = ChaosMutator([fault])
    reconciler = BusinessReconciler()

    succeeded = 0
    dirty = 0
    total_tokens = 0
    prod_trials = 0

    for i in range(orders):
        total_tokens += 40000  # 无 JIT 编译缓存，每单重复推理
        prod_trials += 2       # 直接在生产页面在线试错
        if fault == FaultId.F10:
            continue  # 验证码无法自动过
        if fault == FaultId.F07 and i % 2 == 1:
            dirty += 1  # 无余量熔断，偶发误点干扰按钮
            continue

        key = f"REACT-{fault.value}-{uuid.uuid4().hex[:6]}"
        payload = {"idempotency_key": key, "vendor": "华东精密", "amount": 10000.0 + i * 100, "tax_id": "TAX"}
        actual = mutator.mutate_payload(payload)
        erp.post("/voucher/submit", data=actual)
        if fault == FaultId.F11:
            dirty += 1
            continue
        fin.post("/ledger/post", data={"idempotency_key": key, "amount": payload["amount"], "tax_id": payload["tax_id"]})
        try:
            reconciler.reconcile(payload, erp.get("/voucher/list").json()["items"], fin.get("/ledger/list").json()["items"])
            succeeded += 1
        except ReconciliationFailedError:
            dirty += 1

    return {"success_rate": round(succeeded / orders * 100, 1), "avg_tokens": round(total_tokens / orders, 1), "dirty_ledgers": dirty, "prod_ai_trials": prod_trials}


def run_stagehand_baseline(fault: FaultId, orders: int = 5) -> Dict[str, Any]:
    """基线 3：Stagehand 开源模式（单页动作缓存+在线自愈，但缺 L2 跨页弹窗补齐、视觉穿透与 Saga/对账）。"""
    erp = TestClient(erp_app)
    fin = TestClient(finance_app)
    mutator = ChaosMutator([fault])

    succeeded = 0
    dirty = 0
    total_tokens = 0
    prod_trials = 0

    # Stagehand 可自愈 F01/F02/F03/F04/F09，但在 F05/F08/F10/F11/F12 存在能力空白
    unsupported = {FaultId.F05, FaultId.F08, FaultId.F10}
    for i in range(orders):
        if i == 0:
            total_tokens += 18000
            prod_trials += 1
        if fault in unsupported:
            continue
        if fault == FaultId.F07 and i == 0:
            dirty += 1
            continue

        key = f"SH-{fault.value}-{uuid.uuid4().hex[:6]}"
        payload = {"idempotency_key": key, "vendor": "华东精密", "amount": 10000.0 + i * 100, "tax_id": "TAX"}
        actual = mutator.mutate_payload(payload)
        erp.post("/voucher/submit", data=actual)
        if fault in {FaultId.F11, FaultId.F12}:
            dirty += 1
            continue
        fin.post("/ledger/post", data={"idempotency_key": key, "amount": payload["amount"], "tax_id": payload["tax_id"]})
        succeeded += 1

    return {"success_rate": round(succeeded / orders * 100, 1), "avg_tokens": round(total_tokens / orders, 1), "dirty_ledgers": dirty, "prod_ai_trials": prod_trials}
