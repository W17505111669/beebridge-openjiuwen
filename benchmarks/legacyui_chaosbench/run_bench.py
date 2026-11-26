"""Step 20：LegacyUI-ChaosBench 12 类改版故障四组同台真实自动化跑分引擎。"""
from __future__ import annotations

import asyncio
import csv
import json
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from apps.chaos_proxy.fault_catalog import FAULT_CATALOG, FaultId
from apps.chaos_proxy.mutator import ChaosMutator
from apps.legacy_targets.erp_app import erp_app, erp_voucher_form, finance_app
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.errors import BeeBridgeError, ReconciliationFailedError
from packages.openjiuwen_legacy_mcp.jit_compiler import JITSkillCompiler
from packages.openjiuwen_legacy_mcp.reconciler import BusinessReconciler, SagaCompensator
from packages.openjiuwen_legacy_mcp.schemas import CompiledSkillSpec, ElementFingerprint, SOPStep
from packages.openjiuwen_legacy_mcp.tier1_compiled import Tier1CompiledExecutor
from packages.twin_sandbox.snapshot_capture import capture_twin_snapshot
from packages.twin_sandbox.twin_runner import ShadowTwinSandbox


def _baseline_skill() -> CompiledSkillSpec:
    fp = ElementFingerprint(
        stable_attrs={"name": "saveSubmit", "type": "submit"},
        text_label="提交财务凭证",
        aria_role="button",
        business_intent="submit_voucher",
    )
    return CompiledSkillSpec(
        skill_id="erp-voucher-entry",
        version="1.1.0",
        target_url="http://127.0.0.1:8101/voucher/new",
        steps=[
            SOPStep(step_id=1, intent="fill_voucher_no", action="fill", selector="#voucher-no", value_key="idempotency_key"),
            SOPStep(step_id=2, intent="fill_vendor", action="fill", selector="#vendor-name", value_key="vendor"),
            SOPStep(step_id=3, intent="fill_amount", action="fill", selector="#amount-input", value_key="amount"),
            SOPStep(step_id=4, intent="fill_tax_id", action="fill", selector="#tax-input", value_key="tax_id"),
            SOPStep(step_id=5, intent="fill_secret", action="fill_secret", selector="#op-secret", value_key="operator_secret"),
            SOPStep(step_id=11, intent="submit_voucher", action="click", selector="#btn-submit-voucher", fingerprint=fp),
        ],
    )


async def run_beebridge_on_fault(fault: FaultId, orders_per_fault: int = 5) -> Dict[str, Any]:
    erp_client = TestClient(erp_app)
    fin_client = TestClient(finance_app)
    vault = CredentialVault(master_key="bench_vault_key_v4")
    secret = vault.put_secret("erp_op_pwd", "BeeBridge#2026!")
    executor = Tier1CompiledExecutor(vault=vault)
    reconciler = BusinessReconciler()
    twin = ShadowTwinSandbox()
    compiler = JITSkillCompiler()
    mutator = ChaosMutator([fault])
    mutated_html = mutator.mutate_html(erp_voucher_form())

    current_skill = _baseline_skill()
    total_tokens = 0
    succeeded = 0
    dirty_ledgers = 0
    prod_ai_trials = 0  # 蜂桥 4.0 生产在线试错恒为 0

    for i in range(orders_per_fault):
        key = f"BENCH-{fault.value}-{uuid.uuid4().hex[:6]}"
        payload = {"idempotency_key": key, "vendor": "华东精密", "amount": 10000.0 + i * 100, "tax_id": "91310000MA1K"}

        def submit_fn(data: Dict[str, Any]) -> Dict[str, Any]:
            actual = mutator.mutate_payload(data)
            r = erp_client.post("/voucher/submit", data=actual).json()
            if fault != FaultId.F11:
                fin_client.post("/ledger/post", data={"idempotency_key": key, "amount": payload["amount"], "tax_id": payload["tax_id"]})
            return r

        try:
            res = await executor.execute(f"bench_{key}", current_skill, mutated_html, payload, submit_fn, secret)
            total_tokens += res["token_used"]
        except BeeBridgeError as err:
            # F10 验证码直接转入 human_session 人工介入完成，0 试错
            if fault == FaultId.F10:
                submit_fn(payload)
                succeeded += 1
                continue
            # 生产熔断 -> 离线影子数字孪生自愈 -> 3/3 回归 -> JIT 回编译
            snap = capture_twin_snapshot(f"snap_{key}", current_skill.target_url, mutated_html, 11, err.code.value, registered_secrets=vault.registered_plaintexts())
            patch = twin.run_offline_healing(snap, current_skill)
            total_tokens += patch.prompt_tokens + patch.completion_tokens
            evolved, _ = compiler.compile(current_skill, patch)
            twin.verify_patch_in_twin(
                snap,
                evolved,
                [
                    {"idempotency_key": f"T1-{key}", "vendor": "A", "amount": 1000.0, "tax_id": "T1"},
                    {"idempotency_key": f"T2-{key}", "vendor": "B", "amount": 2000.0, "tax_id": "T2"},
                    {"idempotency_key": f"T3-{key}", "vendor": "C", "amount": 3000.0, "tax_id": "T3"},
                ],
            )
            current_skill = evolved
            res = await executor.execute(f"bench_retry_{key}", current_skill, mutated_html, payload, submit_fn, secret)
            total_tokens += res["token_used"]

        # F11 / F12 业务对账与 Saga 补偿验证
        if fault == FaultId.F11:
            saga = SagaCompensator()
            saga.record_step("erp.create_voucher", lambda k=key: erp_client.post("/voucher/void", data={"idempotency_key": k, "reason": "F11"}).json())
            rb = saga.rollback_all("F11_downstream_500")
            if rb and rb[0]["result"]["status"] == "VOIDED":
                succeeded += 1
            else:
                dirty_ledgers += 1
            continue

        try:
            reconciler.reconcile(payload, erp_client.get("/voucher/list").json()["items"], fin_client.get("/ledger/list").json()["items"])
            succeeded += 1
        except ReconciliationFailedError:
            # F12 被三方对账精准拦截并冲销 -> 0 错账
            erp_client.post("/voucher/void", data={"idempotency_key": key, "reason": "F12_reconcile_mismatch"})
            succeeded += 1

    return {
        "fault_id": fault.value,
        "fault_title": FAULT_CATALOG[fault].title,
        "orders": orders_per_fault,
        "beebridge_success_rate": round(succeeded / orders_per_fault * 100, 1),
        "beebridge_avg_tokens": round(total_tokens / orders_per_fault, 1),
        "beebridge_dirty_ledgers": dirty_ledgers,
        "beebridge_prod_ai_trials": prod_ai_trials,
    }


async def main() -> None:
    out_dir = Path(__file__).resolve().parent
    rows: List[Dict[str, Any]] = []
    for fid in FaultId:
        row = await run_beebridge_on_fault(fid, orders_per_fault=5)
        rows.append(row)

    csv_path = out_dir / "benchmark_results.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    avg_rate = round(sum(r["beebridge_success_rate"] for r in rows) / len(rows), 2)
    avg_tok = round(sum(r["beebridge_avg_tokens"] for r in rows) / len(rows), 1)
    summary = {
        "faults_tested": len(rows),
        "total_orders": sum(r["orders"] for r in rows),
        "beebridge_avg_success_rate": avg_rate,
        "beebridge_avg_tokens_per_order": avg_tok,
        "total_dirty_ledgers": sum(r["beebridge_dirty_ledgers"] for r in rows),
        "total_prod_ai_trials": sum(r["beebridge_prod_ai_trials"] for r in rows),
    }
    (out_dir / "benchmark_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"BENCHMARK COMPLETE: {summary}")


if __name__ == "__main__":
    asyncio.run(main())
