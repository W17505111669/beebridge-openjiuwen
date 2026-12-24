import pytest
from packages.openjiuwen_legacy_mcp.reconciler import BusinessReconciler
from packages.openjiuwen_legacy_mcp.errors import ReconciliationFailedError
from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows

def test_vendor_conflict():
    data = dict(idempotency_key="QA-EXP-001", amount=123.45, tax_id="QA01", vendor="原商户")
    row = dict(data,status="POSTED")
    r = BusinessReconciler()
    assert r.compare_expense_fields(data, row)[0] == 1.0
    with pytest.raises(ReconciliationFailedError):
        r.compare_expense_fields(dict(data,vendor="新商户"), row)

def test_expense_verification_needs_full_ledger_and_real_id():
    data = dict(idempotency_key="QA-EXP-001", amount=123.45, tax_id="QA01", vendor="原商户")
    receipt = dict(data, status="POSTED")
    row = dict(receipt, rowid=7)
    full = EvidenceRows([row], complete=True)
    r = BusinessReconciler()
    assert r.reconcile(data, full, compare_vendor=True)[0] == 1.0
    with pytest.raises(ReconciliationFailedError):
        r.reconcile(dict(data, vendor="新商户"), full, compare_vendor=True)
    for rows in ([receipt], [row], EvidenceRows([receipt], complete=True), EvidenceRows([row], complete=False)):
        with pytest.raises(ReconciliationFailedError):
            r.reconcile(data, rows, compare_vendor=True)
