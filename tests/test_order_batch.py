"""Offline pilot. Only the ERP boundary is substituted."""
import io
import json
from threading import Event, Thread

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from packages.openjiuwen_legacy_mcp import operation_store as store
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer
from packages.swarm_agents import order_batch as batch
from packages.swarm_agents.order_batch import next_action


def test_recovery_never_guesses():
    assert next_action("SENDING") == "READ_BACK"
    assert next_action("VERIFIED") == "PROJECT"
    assert next_action("UNKNOWN") == "HOLD"
    assert next_action("PENDING_APPROVAL") == "WAIT"
    assert next_action("NOT_STARTED") == "PREFLIGHT"
    assert next_action("RESERVED") == "RECHECK"
    assert next_action("READY") == "GATE"
    assert next_action("UNVERIFIED") == "READ_BACK"


BASE = "/api/order-batches"
MAPPING = dict(business_id="id", customer_id="customer", order_date="date", amount="amount")
ADMIN = {"X-API-Key": "fixture-approver"}


class Crash(BaseException):
    pass


def posted(ref, erp_id, amount=100):
    return dict(rowid=erp_id, idempotency_key=ref, customer_id="C1",
                status="POSTED", amount_minor=amount, order_date="2026-12-24")


class ERP:
    def __init__(self):
        self.window = "test-session-1"
        self.ledger = {}
        self.calls = []
        self.reads = []
        self.sleeps = []
        self.faults = {}
        self.incomplete = set()
        self.before_gate = self.after_gate = lambda: None

    def lookup(self, ref):
        self.reads.append(ref)
        if ref in self.incomplete:
            return EvidenceRows([], complete=False)
        return EvidenceRows(self.ledger.get(ref, []), complete=True)

    def create(self, order, *, gate, binding):
        self.before_gate()
        gate()
        assert binding == self.window and gate.action_id
        ref = order["business_id"]
        self.calls.append(ref)
        self.after_gate()
        fault = self.faults.get(ref)
        if fault == "REJECT":
            return {"status": "REJECTED"}
        if fault != "LOST_NOT_SAVED":
            self.ledger.setdefault(ref, []).append(posted(ref, "SO-" + ref, order["amount_minor"]))
        if fault == "CRASH":
            raise Crash
        if fault in ("LOST_NOT_SAVED", "LOST_SAVED"):
            self.incomplete.add(ref)
            raise TimeoutError
        return {"status": "POSTED", "receipt_ref": "SO-" + ref}

    def resolve(self, alias):
        if alias in ("qa", "alias"):
            return batch.OrderTarget("tenant", "erp", "v1", lambda: self.window,
                                     self.lookup, self.create)


@pytest.fixture
def pilot(monkeypatch, tmp_path):
    from apps.ops_console.backend import api
    from apps.ops_console.backend.routers import order_batches
    monkeypatch.setenv("OPS_CONSOLE_API_KEY", "fixture-operator")
    monkeypatch.setenv("OPS_APPROVER_API_KEY", "fixture-approver")
    monkeypatch.setenv("BEEBRIDGE_LOCAL_NO_AUTH", "false")
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "false")
    monkeypatch.setenv("HIGH_AMOUNT_THRESHOLD", "50000")
    monkeypatch.setattr(api, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(api, "CHECKPOINTER", PersistentInterruptCheckpointer(tmp_path / "interrupts.json", redis_url=""))
    monkeypatch.setattr(api, "LEDGER", AuditLedger(tmp_path / "audit_ledger.json"))
    erp = ERP()
    monkeypatch.setattr(order_batches, "resolve_target", erp.resolve)
    monkeypatch.setattr(order_batches, "sleep", erp.sleeps.append)
    erp.service = order_batches.service
    erp.db = tmp_path / "web_requests.db"
    with TestClient(api.app, headers={"X-API-Key": "fixture-operator"}) as client:
        erp.client = client
        yield erp


def preview(pilot, *rows, target="qa"):
    book = Workbook()
    book.active.append(list(MAPPING.values()))
    for ref, amount in rows:
        book.active.append([ref, "C1", "2026-12-24", amount])
    data = io.BytesIO()
    book.save(data)
    response = pilot.client.post(BASE + "/preview", data={
        "mapping": json.dumps(MAPPING), "target": target, "worksheet": "Sheet",
    }, files={"file": ("test.xlsx", data.getvalue())})
    assert response.status_code == 200, response.text
    return {"preview_id": response.json()["preview_id"]}


def current(pilot, batch_id):
    result = pilot.client.get(BASE + "/" + batch_id)
    assert result.status_code == 200, result.text
    return result.json()


def start(pilot, *rows, target="qa"):
    result = pilot.client.post(BASE, json=preview(pilot, *rows, target=target))
    assert result.status_code == 200, result.text
    return current(pilot, result.json()["batch_id"])


def act(pilot, report, action, *, admin=False, code=200, **data):
    url = BASE + "/" + report["batch_id"]
    result = pilot.client.post(url + "/" + action, json={"revision": report["revision"], **data},
                               headers=ADMIN if admin else None)
    assert result.status_code == code, result.text
    return current(pilot, report["batch_id"])


def test_server_preview_double_start_revision_and_events(pilot):
    body = preview(pilot, ("001", 1), ("001", 1), ("BAD", "=1"))
    assert pilot.client.post(BASE, json=dict(body, approved=True)).status_code == 422
    assert pilot.client.post(BASE, json={"preview_id": "a" * 64}).status_code == 404
    assert pilot.client.post(BASE, json=preview(pilot, ("X", 1), target="live")).status_code == 409
    first = pilot.client.post(BASE, json=body).json()
    report = pilot.client.post(BASE, json=body).json()
    assert first["batch_id"] == report["batch_id"]
    assert pilot.calls == ["001"]
    assert report["state"] == "COMPLETED" and report["current_row"] is None
    assert report["counts"] == {"VERIFIED": 2, "INVALID": 1}
    a, b, c = report["rows"]
    assert a["disposition"] == "CREATED" and b["disposition"] == "REUSED"
    assert a["erp_id"] == b["erp_id"] == "SO-001"
    assert a["action_id"] == b["action_id"] and a["evidence_ref"]
    assert c["raw"]["amount"] == "=1"
    assert pilot.client.get(BASE).json()["items"][0]["batch_id"] == report["batch_id"]
    act(pilot, first, "export", code=409)
    act(pilot, report, "resume", approved=True, code=422)
    act(pilot, report, "reconcile", state="VERIFIED", code=422)
    assert not list(pilot.db.parent.rglob("*.xlsx"))
    with store.transaction(pilot.db) as con:
        phases = [r[0] for r in con.execute(
            "SELECT state FROM batch_events WHERE source_row=2 ORDER BY revision")]
        assert phases.index("RESERVED") < phases.index("SENDING") < phases.index("VERIFIED")
        assert con.execute("SELECT count(*) FROM operation_permits WHERE consumed_at IS NOT NULL").fetchone()[0] == 1


def test_preexisting_rejected_and_cross_batch_alias(pilot):
    pilot.ledger = {"OLD": [posted("OLD", 42)], "OTHER": [posted("OTHER", 32, 300)]}
    pilot.faults["NO"] = "REJECT"
    report = start(pilot, ("OLD", 1), ("OTHER", 1), ("NO", 1), ("NEW", 1))
    assert [r["state"] for r in report["rows"]] == ["VERIFIED", "REVIEW_REQUIRED", "FAILED", "VERIFIED"]
    assert report["rows"][0]["disposition"] == "EXISTING"
    assert pilot.calls == ["NO", "NEW"]
    pilot.ledger.clear()
    again = start(pilot, ("NO", 1), ("NEW", 1), ("NEXT", 1), target="alias")
    assert again["rows"][1]["state"] == "REVIEW_REQUIRED"
    assert pilot.calls == ["NO", "NEW", "NEXT"]


def test_uncertainty_freezes_target_and_reconcile_never_sends(pilot):
    pilot.faults = {"A": "LOST_SAVED", "B": "LOST_NOT_SAVED"}
    report = start(pilot, ("A", 1), ("A", 1), ("B", 1), ("C", 1))
    assert report["state"] == "FROZEN" and report["current_row"] == 2
    assert report["rows"][0]["state"] == "UNVERIFIED"
    assert report["rows"][1]["state"] == "WAIT_FIRST"
    assert "reconcile" in report["allowed_actions"] and pilot.calls == ["A"]
    assert start(pilot, ("X", 1), target="alias")["state"] == "FROZEN"
    act(pilot, report, "resume", code=409)
    act(pilot, report, "resume", code=403, reason="continue")
    pilot.incomplete.clear()
    report = act(pilot, report, "reconcile", source_row=2)
    assert report["state"] == "PAUSED" and pilot.calls == ["A"]
    assert [r["disposition"] for r in report["rows"][:2]] == ["CREATED", "REUSED"]
    report = act(pilot, report, "resume")
    assert pilot.calls == ["A", "B"] and report["state"] == "FROZEN"
    pilot.incomplete.clear()
    report = act(pilot, report, "reconcile")
    assert report["state"] == "FROZEN"
    assert pilot.sleeps[-3:] == [1, 3, 10]
    act(pilot, report, "resume", admin=True, reason=" ", code=422)
    report = act(pilot, report, "resume", admin=True, reason="checked by QA")
    assert pilot.calls == ["A", "B", "C"]
    assert report["rows"][2]["state"] == "UNVERIFIED"
    assert "reconcile" in report["allowed_actions"]
    start(pilot, ("B", 1), ("D", 1), target="alias")
    assert pilot.calls == ["A", "B", "C", "D"]


def decide(pilot, row, decision, code=200, **options):
    url = "/api/approvals/" + row["interrupt_id"] + "/resume"
    response = pilot.client.post(url, headers=ADMIN, json=dict(decision=decision, **options))
    assert response.status_code == code, response.text


def test_approval_center_and_revalidation(pilot):
    report = start(pilot, ("A", 50000), ("B", 50001), ("C", 50002), ("D", 1))
    assert report["state"] == "AWAITING_APPROVAL" and pilot.calls == ["D"]
    a, b, c, _ = report["rows"]
    items = pilot.client.get("/api/approvals").json()["items"]
    assert {r["interrupt_id"] for r in items} == {a["interrupt_id"], b["interrupt_id"], c["interrupt_id"]}
    assert all(r["payload"]["sync_treasury"] is False for r in items)
    decide(pilot, a, "APPROVE")
    decide(pilot, a, "APPROVE", code=409)
    decide(pilot, b, "REJECT")
    pilot.window = "different-window"
    decide(pilot, c, "APPROVE")
    result = current(pilot, report["batch_id"])
    assert [r["state"] for r in result["rows"]] == ["VERIFIED", "REJECTED_BLOCKED", "REVIEW_REQUIRED", "VERIFIED"]
    assert result["rows"][0]["interrupt_id"] == a["interrupt_id"]
    assert pilot.calls == ["D", "A"] and not pilot.client.get("/api/approvals").json()["items"]


@pytest.mark.parametrize("command", ["pause", "cancel"])
def test_interrupt_between_rows_while_sending(pilot, command):
    waiting, release = Event(), Event()
    def block():
        waiting.set()
        assert release.wait(10)
    pilot.after_gate = block
    body = preview(pilot, ("A", 1), ("B", 1))
    worker = Thread(target=lambda: pilot.client.post(BASE, json=body))
    worker.start()
    try:
        assert waiting.wait(8)
        bid = pilot.client.get(BASE).json()["items"][0]["batch_id"]
        report = current(pilot, bid)
        assert report["rows"][0]["state"] == "SENDING"
        act(pilot, report, command)
    finally:
        release.set()
        worker.join(10)
    result = current(pilot, bid)
    assert pilot.calls == ["A"] and result["rows"][0]["state"] == "VERIFIED"
    if command == "pause":
        assert result["state"] == "PAUSED"
        assert act(pilot, result, "resume")["state"] == "COMPLETED"
        assert pilot.calls == ["A", "B"]
    else:
        assert result["state"] == "CANCELLED" and result["rows"][1]["state"] == "CANCELLED"
        act(pilot, result, "resume", code=409)


@pytest.mark.parametrize("after", [False, True])
def test_fresh_leader_after_exit_rechecks_only_proven_unsent(pilot, after):
    def crash():
        raise Crash
    if after:
        pilot.faults["A"] = "CRASH"
    else:
        pilot.before_gate = crash
    leader = pilot.service()
    snapshot, _ = leader.start(**preview(pilot, ("A", 1), ("B", 1)))
    bid = snapshot["batch_id"]
    with pytest.raises(Crash):
        leader.run(bid)
    assert current(pilot, bid)["rows"][0]["state"] == ("SENDING" if after else "RESERVED")
    pilot.before_gate = lambda: None
    result = act(pilot, current(pilot, bid), "resume")
    assert result["counts"] == {"VERIFIED": 2}
    assert pilot.calls == ["A", "B"]
    assert [e["phase"] for e in store.events(pilot.db, ("tenant", "erp", "CREATE", "A"))].count("SENDING") == 1


def test_export_callback_only_sees_persisted_projection(pilot, monkeypatch):
    from apps.ops_console.backend.routers import order_batches
    report = start(pilot, ("A", 1))
    reads = pilot.reads.copy()
    def unavailable(snapshot):
        raise OSError
    monkeypatch.setattr(order_batches, "export_batch", unavailable)
    failed = act(pilot, report, "export", code=503)
    assert failed["export_state"] == "FAILED" and failed["rows"] == report["rows"]
    monkeypatch.setattr(order_batches, "export_batch", lambda snapshot: "fixture-1")
    exported = act(pilot, failed, "export")
    assert exported["export_state"] == "EXPORTED" and exported["file_ref"] == "fixture-1"
    assert pilot.calls == ["A"] and pilot.reads == reads


def test_changed_target_between_preview_and_start_needs_fresh_preview(pilot, monkeypatch):
    from apps.ops_console.backend.routers import order_batches
    from dataclasses import replace
    body = preview(pilot, ("A", 1))
    monkeypatch.setattr(order_batches, "resolve_target", lambda alias: replace(pilot.resolve(alias), tenant="other"))
    assert pilot.client.post(BASE, json=body).status_code == 409
    assert not pilot.calls


def test_cancel_pending_approval_leaves_no_actionable_checkpoint(pilot):
    report = start(pilot, ("A", 50000))
    act(pilot, report, "cancel")
    assert not pilot.client.get("/api/approvals").json()["items"]
    decide(pilot, report["rows"][0], "APPROVE", code=409)
    assert not pilot.calls


@pytest.mark.parametrize("reject", [True, False])
def test_receipt_or_rejection_survives_failed_first_read(pilot, monkeypatch, reject):
    def stale(order, *, gate, binding):
        response = create(order, gate=gate, binding=binding)
        pilot.incomplete.add("A")
        if reject:
            return {"status": "REJECTED"}
        return dict(response, receipt_ref="STALE")
    create = pilot.create
    monkeypatch.setattr(pilot, "create", stale)
    report = start(pilot, ("A", 1), ("B", 1))
    assert report["state"] == "FROZEN"
    pilot.incomplete.clear()
    result = act(pilot, report, "reconcile")
    assert result["rows"][0]["state"] != "VERIFIED" and result["state"] == "FROZEN"
    assert pilot.calls == ["A"]
    if not reject:
        assert result["rows"][0]["receipt_ref"] == "STALE"
    else:
        pilot.ledger.clear()
        assert act(pilot, result, "reconcile")["rows"][0]["state"] == "FAILED"


@pytest.mark.parametrize("before_finish", [True, False])
def test_crash_after_seal_reuses_one_independent_audit_record(pilot, monkeypatch, before_finish):
    finish = store.finish
    def crash(*args, **kwargs):
        if not before_finish:
            finish(*args, **kwargs)
        raise Crash
    leader = pilot.service()
    snapshot, _ = leader.start(**preview(pilot, ("A", 1)))
    bid = snapshot["batch_id"]
    with monkeypatch.context() as m:
        m.setattr(store, "finish", crash)
        with pytest.raises(Crash):
            leader.run(bid)
    previous, = leader.ledger.list_bundles()
    report = act(pilot, current(pilot, bid), "resume")
    assert report["rows"][0]["evidence_ref"] == previous.bundle_sha256
    assert leader.ledger.list_bundles() == [previous]
    assert report["rows"][0]["state"] == "VERIFIED" and pilot.calls == ["A"]


def test_guard_rechecks_policy_after_approval(pilot, monkeypatch):
    report = start(pilot, ("A", 50000))
    monkeypatch.setenv("HIGH_AMOUNT_THRESHOLD", "50001")
    decide(pilot, report["rows"][0], "APPROVE")
    assert current(pilot, report["batch_id"])["rows"][0]["state"] == "REVIEW_REQUIRED"
    assert not pilot.calls


def test_cancel_before_external_save_never_consumes_permit(pilot):
    def stop():
        bid = pilot.service().list_batches()["items"][0]["batch_id"]
        pilot.service().control(bid, pilot.service().get(bid)["revision"], "cancel")
    pilot.before_gate = stop
    report = start(pilot, ("A", 1))
    assert not pilot.calls and report["rows"][0]["state"] == "CANCELLED"
    with store.transaction(pilot.db) as con:
        assert not con.execute("SELECT 1 FROM operation_permits WHERE consumed_at IS NOT NULL").fetchall()


def test_events_are_atomic_with_row_transition(pilot):
    leader = pilot.service()
    snapshot, _ = leader.start(**preview(pilot, ("A", 1)))
    with store.transaction(pilot.db) as con:
        con.execute("""CREATE TRIGGER break_event BEFORE INSERT ON batch_events WHEN NEW.state='READY'
                    BEGIN SELECT RAISE(ABORT,'stop'); END""")
    leader.run(snapshot["batch_id"])
    assert not pilot.calls and current(pilot, snapshot["batch_id"])["rows"][0]["state"] == "NOT_STARTED"


def test_preflight_freeze_can_be_cleared_only_after_complete_lookup(pilot):
    pilot.incomplete.add("A")
    report = start(pilot, ("A", 1), ("B", 1))
    assert report["state"] == "FROZEN" and not pilot.calls
    act(pilot, report, "resume", admin=True, reason="ignore", code=409)
    pilot.incomplete.clear()
    result = act(pilot, report, "reconcile")
    assert result["state"] == "PAUSED" and not pilot.calls
    assert act(pilot, result, "resume")["rows"][0]["state"] == "REVIEW_REQUIRED"
    assert pilot.calls == ["B"]


def test_manual_lookup_retries_temporary_failure_without_another_save(pilot, monkeypatch):
    pilot.faults["A"] = "LOST_SAVED"
    report = start(pilot, ("A", 1), ("B", 1))
    pilot.incomplete.clear()
    lookup = pilot.lookup
    calls = []
    def temporary(ref):
        calls.append(ref)
        if len(calls) < 3:
            raise OSError
        return lookup(ref)
    monkeypatch.setattr(pilot, "lookup", temporary)
    assert act(pilot, report, "reconcile")["rows"][0]["state"] == "VERIFIED"
    assert pilot.sleeps == [1, 3, 10] and pilot.calls == ["A"]


def test_replay_requires_saved_proof_matching_signed_bundle(pilot, monkeypatch):
    finish = store.finish
    def crash(*args, **kwargs):
        finish(*args, **kwargs)
        raise Crash
    leader = pilot.service()
    snapshot, _ = leader.start(**preview(pilot, ("A", 1)))
    bid = snapshot["batch_id"]
    with monkeypatch.context() as m:
        m.setattr(store, "finish", crash)
        with pytest.raises(Crash):
            leader.run(bid)
    with store.transaction(pilot.db) as con:
        saved = json.loads(con.execute("SELECT result FROM operations").fetchone()[0])
        saved["evidence_v2"]["evidence_refs"]["erp_id"] = "NOT-A"
        con.execute("UPDATE operations SET result=?", (json.dumps(saved),))
    report = act(pilot, current(pilot, bid), "resume")
    assert report["rows"][0]["state"] != "VERIFIED" and report["state"] == "FROZEN"
    assert pilot.calls == ["A"]


def test_only_approver_can_decide_and_no_demo_bypass(pilot, monkeypatch):
    report = start(pilot, ("A", 50000))
    row = report["rows"][0]
    url = "/api/approvals/" + row["interrupt_id"] + "/resume"
    assert pilot.client.post(url, json={"decision": "APPROVE"}).status_code == 403
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "true")
    assert not pilot.client.get("/api/approvals").json()["items"]
    assert pilot.client.post(url, json={"decision": "APPROVE"}).status_code == 403
    assert pilot.client.get(BASE, headers={"X-API-Key": "invalid"}).status_code == 401
    assert not pilot.calls


def test_approved_without_execution_stays_unsent_on_next_approval(pilot):
    report = start(pilot, ("A", 50000), ("B", 50000))
    a, b = report["rows"]
    decide(pilot, b, "APPROVE", auto_execute=False)
    decide(pilot, a, "APPROVE")
    result = current(pilot, report["batch_id"])
    assert pilot.calls == ["A"] and result["rows"][1]["state"] == "APPROVED_NOT_EXECUTED"


@pytest.mark.parametrize("checkpoint_gap", [False, True])
def test_recover_send_before_earlier_approved_row(pilot, monkeypatch, checkpoint_gap):
    leader = pilot.service()
    snapshot, _ = leader.start(**preview(pilot, ("A", 50000), ("B", 1)))
    bid = snapshot["batch_id"]
    pilot.faults["B"] = "CRASH"
    with monkeypatch.context() as m:
        if checkpoint_gap:
            consume = store.consume
            def crash(*args):
                consume(*args)
                raise Crash
            m.setattr(store, "consume", crash)
        with pytest.raises(Crash):
            leader.run(bid)
    expected = [] if checkpoint_gap else ["B"]
    assert pilot.calls == expected
    pilot.incomplete.add("B")
    decide(pilot, current(pilot, bid)["rows"][0], "APPROVE")
    report = current(pilot, bid)
    assert pilot.calls == expected
    assert report["state"] == "FROZEN" and report["rows"][1]["state"] == "UNVERIFIED"
    assert report["current_row"] == 3


@pytest.mark.parametrize("fault", ["LOST_SAVED", "CRASH"])
def test_recovery_never_substitutes_a_new_window(pilot, fault):
    pilot.faults["A"] = fault
    leader = pilot.service()
    snapshot, _ = leader.start(**preview(pilot, ("A", 1)))
    bid = snapshot["batch_id"]
    if fault == "CRASH":
        with pytest.raises(Crash):
            leader.run(bid)
    else:
        leader.run(bid)
    pilot.window = "other-window"
    pilot.incomplete.clear()
    pilot.ledger["A"] = [posted("A", "WRONG")]
    report = act(pilot, current(pilot, bid), "reconcile" if fault == "LOST_SAVED" else "resume")
    assert report["rows"][0]["state"] == "UNVERIFIED"
    assert report["rows"][0]["reason_code"] == "TARGET_CHANGED"
    assert report["state"] == "FROZEN" and pilot.calls == ["A"]
    assert not leader.ledger.list_bundles()


def test_cancel_then_admin_release_only_unrelated_batches(pilot):
    pilot.faults["A"] = "LOST_NOT_SAVED"
    report = act(pilot, start(pilot, ("A", 1), ("B", 1)), "cancel")
    other = start(pilot, ("A", 1), ("C", 1), target="alias")
    assert other["state"] == "FROZEN"
    act(pilot, report, "resume", code=409)
    act(pilot, report, "resume", reason="operator", code=403)
    updated = act(pilot, report, "resume", admin=True, reason="admin")
    assert updated["state"] == "CANCELLED" and updated["rows"][1]["state"] == "CANCELLED"
    assert updated["rows"][0]["release_reason"] == "admin"
    act(pilot, other, "resume")
    assert pilot.calls == ["A", "C"]


@pytest.mark.parametrize("during", [True, False])
def test_snapshot_records_original_version_and_time(pilot, during):
    leader = pilot.service()
    snapshot, _ = leader.start(**preview(pilot, ("A", 1)))
    bid, rev = snapshot["batch_id"], snapshot["revision"]
    seen = []
    def export(old):
        seen.append(old)
        if during:
            pilot.service().run(bid)
        return "snapshot-1"
    leader.export = export
    result = leader.export_snapshot(bid, rev)
    if not during:
        assert result["export_state"] == "EXPORTED"
        leader.run(bid)
    fresh = current(pilot, bid)
    assert seen[0]["rows"][0]["state"] == "NOT_STARTED"
    assert fresh["rows"][0]["state"] == "VERIFIED"
    assert fresh["export_state"] == "SNAPSHOT" and fresh["file_ref"] == "snapshot-1"
    assert fresh["export_revision"] == rev and fresh["snapshot_at"] == seen[0]["snapshot_at"]
    assert fresh["snapshot_at"] and pilot.calls == ["A"]


def test_overlapping_export_cannot_publish_over_another_version(pilot):
    leader = pilot.service()
    snapshot = start(pilot, ("A", 1))
    bid = snapshot["batch_id"]
    overlapping = []
    def export(old):
        other = pilot.service()
        other.export = lambda copy: "raced"
        try:
            other.export_snapshot(bid, other.get(bid)["revision"])
        except batch.Conflict:
            overlapping.append("blocked")
        return "first"
    leader.export = export
    result = leader.export_snapshot(bid, snapshot["revision"])
    assert overlapping == ["blocked"]
    assert result["file_ref"] == "first" and result["export_state"] == "EXPORTED"


def test_unprojected_approval_never_executes_after_conflicting_decision(pilot, monkeypatch):
    leader = pilot.service()
    report, _ = leader.start(**preview(pilot, ("A", 50000), ("B", 1)))
    bid = report["batch_id"]
    update = batch._Order.update
    def stop(self, state, *args, **kwargs):
        if state == "PENDING_APPROVAL":
            raise Crash
        return update(self, state, *args, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(batch._Order, "update", stop)
        with pytest.raises(Crash):
            leader.run(bid)
    todo, = pilot.client.get("/api/approvals").json()["items"]
    decide(pilot, todo, "APPROVE", code=409)
    assert leader.checkpoint.get(todo["interrupt_id"]).status == "PENDING"
    result = act(pilot, current(pilot, bid), "resume")
    assert pilot.calls == ["B"] and result["rows"][0]["interrupt_id"] == todo["interrupt_id"]
    decide(pilot, result["rows"][0], "APPROVE")
    assert pilot.calls == ["B", "A"]


def test_cancelled_row_blocks_decision_even_before_unsent_cleanup(pilot, monkeypatch):
    leader = pilot.service()
    report = start(pilot, ("A", 50000))
    def stop(*args, **kwargs):
        raise Crash
    with monkeypatch.context() as m:
        m.setattr(store, "close_unsent", stop)
        with pytest.raises(Crash):
            leader.control(report["batch_id"], report["revision"], "cancel")
    assert current(pilot, report["batch_id"])["state"] == "CANCELLED"
    assert not pilot.client.get("/api/approvals").json()["items"]
    decide(pilot, report["rows"][0], "APPROVE", code=409)
    assert not pilot.calls and leader.checkpoint.get(report["rows"][0]["interrupt_id"]).status == "PENDING"


def test_changed_approval_window_cannot_reuse_a_matching_foreign_order(pilot):
    report = start(pilot, ("A", 50000))
    pilot.window = "other"
    pilot.ledger["A"] = [posted("A", "WRONG", 5000000)]
    decide(pilot, report["rows"][0], "APPROVE")
    row = current(pilot, report["batch_id"])["rows"][0]
    assert row["state"] == "REVIEW_REQUIRED" and not row["erp_id"]
    assert not pilot.calls and not pilot.service().ledger.list_bundles()


def test_pause_during_approved_lookup_defers_one_time_claim(pilot, monkeypatch):
    report = start(pilot, ("A", 50000))
    bid = report["batch_id"]
    leader = pilot.service()
    lookup = pilot.lookup

    def pause(ref):
        leader.control(bid, leader.get(bid)["revision"], "pause")
        return lookup(ref)

    with monkeypatch.context() as m:
        m.setattr(pilot, "lookup", pause)
        decide(pilot, report["rows"][0], "APPROVE")
    paused = current(pilot, bid)
    assert paused["state"] == "PAUSED" and not pilot.calls
    assert paused["rows"][0]["state"] == "PENDING_APPROVAL"
    result = act(pilot, paused, "resume")
    assert result["state"] == "COMPLETED" and result["counts"] == {"VERIFIED": 1}
    assert result["rows"][0]["interrupt_id"] == report["rows"][0]["interrupt_id"]
    assert pilot.calls == ["A"]


@pytest.mark.parametrize("decision,fault,status,outcome,guardian,level,calls", [
    ("APPROVE", None, "APPROVED", "VERIFIED", "COMPLETED", "LEDGER", ["A"]),
    ("APPROVE", "LOST_NOT_SAVED", "APPROVED", "UNVERIFIED", "COMPLETED", "NONE", ["A"]),
    ("REJECT", None, "REJECTED", "REJECTED_BLOCKED", "REJECTED", "NONE", []),
])
def test_order_approval_event_survives_console_reconnect(
        pilot, monkeypatch, decision, fault, status, outcome, guardian, level, calls):
    from apps.ops_console.backend import api
    from apps.ops_console.backend.event_bus import ConsoleEventBus

    monkeypatch.setattr(api, "EVENT_BUS", ConsoleEventBus(runtime_dir=pilot.db.parent))
    pilot.faults["A"] = fault
    report = start(pilot, ("A", 50000))
    iid = report["rows"][0]["interrupt_id"]
    with pilot.client.websocket_connect("/ws/events") as ws:
        assert ws.receive_json()["event_type"] == "init"
        response = pilot.client.post(f"/api/approvals/{iid}/resume", headers=ADMIN, json={"decision": decision})
        assert response.status_code == 200 and response.json()["status"] == outcome
        live = ws.receive_json()
    row, = current(pilot, report["batch_id"])["rows"]
    assert row["state"] == outcome and pilot.calls == calls
    assert live["event_type"] == "interrupt_resumed"
    with pilot.client.websocket_connect("/ws/events") as ws:
        snapshot = ws.receive_json()["data"]
    assert snapshot["history"][-1] == live
    assert snapshot["active_roles"]["guardian"] == guardian
    for item in (live["data"], snapshot["last_run_summary"]):
        assert item["status"] == item["decision"] == status
        assert item["outcome"] == outcome and item["role_status"] == guardian
        assert item["evidence_level"] == level and item["evidence_ref"] == row["evidence_ref"]
        assert item["profile_id"] == "qa" and item["action_id"] == row["action_id"]
        assert item["interrupt_id"] == iid and item["root_run_id"] == row["run_id"]
