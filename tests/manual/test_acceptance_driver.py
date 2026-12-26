"""Acceptance driver refuses incomplete or ineligible traces, including successful exit codes."""
import pytest

from acceptance_driver import check_stop, check_loss, row_view, datetime_ns


def test_termination_evidence_proves_the_exact_stage():
    before = dict(phase="RESERVED", sends=0, rows=0, exports=0, stores="AUTHORIZED")
    received = dict(phase="SENDING", sends=1, rows=1, exports=0, stores="SENDING")
    final = dict(phase="VERIFIED", sends=1, rows=1, exports=0, stores="VERIFIED")
    for case, code, proof in (("before", 71, before), ("sent", 72, received), ("verified", 73, final)):
        check_stop(case, code, proof)
        for change in (dict(sends=2), dict(stores="HOLD"), dict(exports=1)):
            with pytest.raises(ValueError):
                check_stop(case, code, dict(proof, **change))
        with pytest.raises(ValueError):
            check_stop(case, 0, proof)


def test_loss_needs_incomplete_then_complete_lookup_and_frozen_queue():
    attempts = [dict(idempotency_key="A", at_ns=20)]
    pending = {"A":"LOST_SAVED"}
    queries = [dict(idempotency_key="A", at_ns=10, complete=True),
               dict(idempotency_key="A", at_ns=30, complete=False),
               dict(idempotency_key="A", at_ns=40, complete=True)]
    check_loss(pending, attempts, queries, ["A"])
    for subset in (queries[:2], queries[::2], []):
        with pytest.raises(ValueError):
            check_loss(pending, attempts, subset, ["A"])
    with pytest.raises(ValueError):
        check_loss(pending, attempts, queries, [])


def test_recovery_projection_preserves_invalid_formulas_and_normalized_amounts():
    raw = dict(amount="=2+1", business_id="00001", customer_id="C1", order_date="2026-12-23")
    invalid = row_view(dict(source_row=2, raw=raw, business_state="INVALID", order=None))
    assert invalid["amount_text"] == "=2+1" and invalid["amount_minor"] == ""
    order = dict(amount_minor=4999999, business_id="00001", customer_id="C1", order_date="2026-12-23")
    ok = row_view(dict(source_row=3, raw=dict(raw, amount="49999.99"), business_state="VERIFIED", order=order))
    assert ok["amount_minor"] == 4999999 and ok["business_id"] == "00001"
    assert datetime_ns("1970-01-01T00:01:00.123456+00:00") == 60123456000


def test_review_labels_simulation_and_the_actual_stop(tmp_path):
    from run_order_acceptance import report
    from order_answer import write_json
    write_json(tmp_path / "manifest.json", {
        "mode":"ISOLATED_SIMULATION", "case":"sent", "build":"build", "batch_id":"example", "elapsed_seconds":1,
        "reimport_requests":0, "export_requests":[0,0], "model_calls":0, "voids":0,
        "counts":{"CREATED":69, "UNVERIFIED":2}, "controls":{"final_rows":79,"requests":76,"verified_lines":79},
    })
    write_json(tmp_path / "interruption.json", {"phase":"SENDING","exit_code":72,"total_requests":19})
    report(tmp_path)
    text = (tmp_path / "review.md").read_text(encoding="utf8")
    for term in ("模拟", "SENDING", "72", "19", "未验收"):
        assert term in text


def test_unavailable_or_miscounted_preflight_cannot_start_the_trial():
    from acceptance_driver import preflight_summary
    counts = dict(REQUEST_CREATE=70, NEEDS_APPROVAL=10, EXISTING=5, CONFLICT=5, WAIT_FIRST=5, INVALID=5)
    view = dict(preview_id="test", source_sha256="digest", target_preview=dict(complete=True, counts=counts))
    assert preflight_summary(view)["counts"] == counts
    for target in (None, dict(complete=False, counts=counts), dict(complete=True, counts={"REQUEST_CREATE":100})):
        with pytest.raises(ValueError):
            preflight_summary(dict(view, target_preview=target))
