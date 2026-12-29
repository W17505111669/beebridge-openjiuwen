"""任务 4 验证：生产态 UI-Only 对账/Saga 作废（0 SQL）与非 Dolibarr TargetSystemProfile 跨系统泛化能力。"""
from __future__ import annotations

import uuid
from typing import List

import pytest

from apps.chaos_proxy.fault_catalog import FaultId
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    query_dolibarr_records,
    query_dolibarr_records_via_ui,
    void_dolibarr_record_via_ui,
)
from packages.openjiuwen_legacy_mcp.errors import InvariantViolationError
from packages.openjiuwen_legacy_mcp.schemas import CompiledSkillSpec, ElementFingerprint, SOPStep
from packages.openjiuwen_legacy_mcp.workflow_engine import BeeBridgeWorkflowEngine
from packages.twin_sandbox.profiles import load_target_profile
from packages.twin_sandbox.snapshot_capture import capture_twin_snapshot
from packages.twin_sandbox.twin_runner import ShadowTwinSandbox


@pytest.mark.asyncio
async def test_non_dolibarr_internal_expense_profile_twin_generalization() -> None:
    profile = load_target_profile("internal-expense-ticket")
    assert profile.entry_path == "/expense/submit.html"
    assert profile.list_table_id == "expense-ledger-table"

    raw_html = """<!DOCTYPE html>
<html><body>
  <form id="expense-ticket-form" action="/expense/api/submit" method="post">
    <a href="#" id="toggle-cost-center">Expand Cost Center</a>
    <div class="cost-center-row" style="display:none;">
      <input id="dept-code" name="department_code" type="text" />
    </div>
    <input id="ticket-ref" name="ticket_ref" type="text" />
    <input id="applicant" name="applicant" type="text" />
    <input id="reimburse-total" name="reimburse_total" type="text" />
    <button id="btn-submit-expense" name="submit_expense" data-testid="submit-expense" type="submit">Submit Expense Ticket</button>
  </form>
</body></html>"""

    snap = capture_twin_snapshot(
        snapshot_id="snap_expense_demo",
        target_url="https://intranet.example.local/expense/submit.html",
        raw_html=raw_html,
        failed_step_id=5,
        error_code="BB_E002_LOCATOR_NOT_FOUND",
    )

    expense_skill = CompiledSkillSpec(
        skill_id="internal-expense-ticket",
        version="1.0.0",
        target_url="https://intranet.example.local/expense/submit.html",
        steps=[
            SOPStep(step_id=1, intent="expand_cost_center", action="click", selector="#toggle-cost-center"),
            SOPStep(step_id=2, intent="fill_ticket_ref", action="fill", selector="#ticket-ref", value_key="ticket_ref"),
            SOPStep(step_id=3, intent="fill_applicant", action="fill", selector="#applicant", value_key="applicant"),
            SOPStep(step_id=4, intent="fill_dept", action="fill", selector="#dept-code", value_key="department_code"),
            SOPStep(step_id=5, intent="fill_total", action="fill", selector="#reimburse-total", value_key="reimburse_total"),
            SOPStep(
                step_id=6,
                intent="submit_expense",
                action="click",
                selector="#btn-submit-expense",
                fingerprint=ElementFingerprint(
                    stable_attrs={"name": "submit_expense", "type": "submit", "data-testid": "submit-expense"},
                    text_label="Submit Expense Ticket",
                    aria_role="button",
                    dom_path="html/body/form",
                    business_intent="submit_expense",
                ),
            ),
        ],
    )

    sandbox = ShadowTwinSandbox(profile=profile)
    cases = [
        {"ticket_ref": f"EXP-{uuid.uuid4().hex[:5]}", "applicant": "ZhangSan", "department_code": "RD-01", "reimburse_total": 420.5},
        {"ticket_ref": f"EXP-{uuid.uuid4().hex[:5]}", "applicant": "LiSi", "department_code": "OPS-02", "reimburse_total": 1850.0},
        {"ticket_ref": f"EXP-{uuid.uuid4().hex[:5]}", "applicant": "WangWu", "department_code": "FIN-03", "reimburse_total": 9900.25},
    ]
    report = await sandbox.verify_patch_in_twin(snap, expense_skill, cases)
    assert report.status == "VERIFIED_READY_FOR_APPROVAL"
    assert report.passed_count == 3 and report.total_count == 3
    assert report.outbound_prod_calls == 0

    with pytest.raises(InvariantViolationError):
        await sandbox.verify_patch_in_twin(snap, expense_skill, cases, simulate_tamper=True)


@pytest.mark.asyncio
async def test_dolibarr_ui_only_reconcile_and_ui_saga_void_verified_by_oracle(tmp_path) -> None:
    ensure_legacy_stack_ready(wait_seconds=25.0)
    engine = BeeBridgeWorkflowEngine(runtime_dir=tmp_path / "rt", db_oracle_mode=False, redis_url="")

    k_ok = f"UI-OK-{uuid.uuid4().hex[:6].upper()}"
    k_f12 = f"UI-F12-{uuid.uuid4().hex[:6].upper()}"
    created: List[str] = [k_ok, k_f12]

    try:
        # 1. 默认生产路径走 Playwright UI-Only 对账（reconcile_mode == ui_playwright）
        res_ok = await engine.execute_order(
            {"idempotency_key": k_ok, "vendor": "UIReconcileCorp", "amount": 13500.0, "tax_id": "TAX-UI-1"},
            sync_treasury=True,
        )
        assert res_ok["status"] == "POSTED"
        assert res_ok["reconcile_mode"] == "ui_playwright"
        assert res_ok["reconciliation_rate"] == 1.0

        ui_rows = await query_dolibarr_records_via_ui(
            engine.erp_url, k_ok, vault=engine.vault, secret_handle=engine.secret_handle
        )
        assert len(ui_rows) == 1
        assert ui_rows[0]["status"] == "POSTED"
        assert abs(float(ui_rows[0]["amount"]) - 13500.0) < 1e-4

        # 独立 MariaDB Oracle 交叉核验一致性
        oracle_erp = query_dolibarr_records(ERP_DB_NAME, idempotency_key=k_ok)
        oracle_fin = query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=k_ok)
        assert len(oracle_erp) == 1 and oracle_erp[0]["status"] == "POSTED"
        assert len(oracle_fin) == 1 and oracle_fin[0]["status"] == "POSTED"

        # 2. UI 作废原语：经 Dolibarr Web 编辑页关闭条目（0 SQL） -> Oracle 验证已变为 VOIDED
        void_res = await void_dolibarr_record_via_ui(
            engine.erp_url, k_ok, vault=engine.vault, secret_handle=engine.secret_handle, reason="ui void test",
            rowid=str(ui_rows[0]["rowid"]), expected=ui_rows[0],
        )
        assert void_res["status"] == "VOIDED" and void_res["mode"] == "ui_playwright"
        assert void_res["affected"] is None and void_res["action_sent"] is True
        assert query_dolibarr_records(ERP_DB_NAME, idempotency_key=k_ok)[0]["status"] == "VOIDED"

        # 3. F12 跨库篡改触发 字段不一致时保留两账原记录，转人工核实
        res_f12 = await engine.execute_order(
            {"idempotency_key": k_f12, "vendor": "UISagaCorp", "amount": 21000.0, "tax_id": "TAX-UI-2"},
            chaos_faults=[FaultId.F12],
            sync_treasury=True,
        )
        # Previously this demanded ROLLED_BACK on mismatched fields without independent permission.
        assert res_f12["status"] == "REVIEW_REQUIRED"
        assert res_f12["rollback_steps"] == []
        for name, db, amount in [("erp", ERP_DB_NAME, 21000.0), ("treasury", TREASURY_DB_NAME, 18900.0)]:
            rows = query_dolibarr_records(db, k_f12)
            assert len(rows) == len(res_f12[name + "_rows"]) == 1
            assert rows[0]["rowid"] == res_f12[name + "_rows"][0]["rowid"]
            assert rows[0]["status"] == "POSTED" and rows[0]["amount"] == amount
    finally:
        delete_dolibarr_test_records(created, ERP_DB_NAME)
        delete_dolibarr_test_records(created, TREASURY_DB_NAME)
