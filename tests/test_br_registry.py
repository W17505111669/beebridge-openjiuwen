"""Observe the original B review failures at the database and HTTP boundaries."""
from contextlib import closing
import json
import shutil
import sqlite3

import pytest

from apps.ops_console.backend import api
from packages.openjiuwen_legacy_mcp import operation_store as store
from test_web_transactions import site as site


@pytest.mark.parametrize("damage", ["old_snapshot", "missing_operations", "missing_events", "lost_decision"])
def test_progress_survives_same_installation_restore(tmp_path, damage):
    db = tmp_path / "web_requests.db"
    key = ("local", "erp", "CREATE", "0001")
    store.migrate(db)
    prior = shutil.copyfile(db, tmp_path / "prior")
    store.reserve(db, key, "d", root_run_id="r", action_id="a")
    store.suspend(db, key, "a", {"status": "PENDING_APPROVAL", "interrupt_id": "i"})
    assert store.claim_decision(db, "r", "i", None, reservation=key) == "NEW"
    assert store.inspect_operation(db, key)["decision_claimed"]
    if damage == "old_snapshot":
        shutil.copyfile(prior, db)
    else:
        table = {"missing_operations": "operations", "missing_events": "operation_events",
                 "lost_decision": "operation_decisions"}[damage]
        with closing(sqlite3.connect(db)) as con, con:
            con.execute("DELETE FROM " + table)
    with pytest.raises(store.StoreUnavailable):
        store.reserve(db, ("local", "erp", "CREATE", "0002"), "another")


def test_empty_approver_does_not_spend_decision(site):
    iid = site.trigger().json()["interrupt_id"]
    assert site.decide(iid, approver_id=" \t ").status_code in (409, 422)
    assert not site.writes
    assert site.decide(iid).status_code == 200
    assert len(site.writes) == 1
    assert site.decide(iid).status_code == 409


def test_interrupted_decision_removed_from_actionable_lists(site, tmp_path, monkeypatch):
    from apps.ops_console.backend import execution_service as svc

    def unavailable(*args):
        return {"available": False, "rows": []}

    monkeypatch.setattr(svc, "_safe_query_rows_sync", unavailable)
    monkeypatch.setattr(svc, "_safe_query_expense_sync", unavailable)
    pending = site.trigger().json()
    iid = pending["interrupt_id"]
    rec = api.CHECKPOINTER.get(iid)
    db = tmp_path / "web_requests.db"
    api.EVENT_BUS.runtime_dir = tmp_path
    assert site.client.get("/api/approvals").json()["items"][0]["interrupt_id"] == iid
    assert store.claim_decision(db, rec.run_id, iid,
                               (rec.payload["profile_id"], rec.idempotency_key, rec.payload["order_digest"])) == "NEW"
    assert site.trigger().status_code == 409
    body = site.client.get("/api/approvals").json()
    assert not body["items"]
    assert body["review_required"][0]["interrupt_id"] == iid
    overview = site.client.get("/api/overview").json()
    assert not overview["pending_approvals"]
    assert overview["review_required"] == body["review_required"]
    assert site.rows()[0]["status"] == "REVIEW_REQUIRED"
    assert site.rows("events")[0]["status"] == "PENDING_APPROVAL"
    assert api.EVENT_BUS.snapshot_state()["data"]["operation_phases"][pending["action_id"]]["state"] == "REVIEW_REQUIRED"
    assert site.decide(iid).status_code == 409
    assert api.CHECKPOINTER.get(iid).status == "PENDING"
    assert not site.writes


async def test_late_run_events_do_not_pollute_normal_task():
    bus = api.ConsoleEventBus(redis_url="")
    async def emit(run, name, **data):
        return (await bus.publish(name, dict(profile_id="demo", app_type="web", run_id=run, **data)))["data"]
    await emit("drift", "run_started", role="leader")
    await emit("drift", "twin_snapshot_ready", som_screenshot_b64="S"*300)
    await emit("normal", "run_started", role="leader")
    assert bus.get_profile_screenshots("demo") == ("", "")
    late = await emit("drift", "twin_healed", role="weaver", role_status="HEALED",
                      som_screenshot_b64="D"*300, run_nodes=[{"role": "weaver"}], budget_spent=5)
    assert late["active_roles"]["weaver"] == "HEALED"
    normal = await emit("normal", "run_completed", role="auditor", role_status="COMPLETED",
                        budget_spent=0, twin_state="NOT_RUN")
    state = bus.snapshot_state()["data"]
    assert normal["active_roles"]["weaver"] == "IDLE"
    assert not state["last_swarm_meta"]["run_nodes"]
    assert not state["latest_twin_som_screenshot_b64"]
    assert state["last_run_summary"]["run_id"] == "normal"


@pytest.mark.parametrize("old", ["legacy_expense_portal", "INTERNAL_EXPENSE_TICKET"])
def test_spelling_from_older_registry_cannot_be_rebooked(tmp_path, old):
    db = tmp_path / "web_requests.db"
    store.migrate(db)
    with store.transaction(db) as con:
        raw = json.dumps(["local", old, "SUBMIT", "0001"], separators=(",", ":"))
        con.execute("INSERT INTO operations(k,digest,state,root_run_id,action_id) VALUES (?,'v','SENDING','r','a')", (raw,))
        con.execute("INSERT INTO operation_events VALUES (?,1,'r','a','SENDING','')", (raw,))
    assert store.reserve(db, store.web_key("legacy-expense-portal", "0001"), "v") == "HOLD"
    assert store.inspect_operation(db, store.web_key("internal-expense-ticket", "0001"))["action_id"] == "a"


def test_legacy_web_alias_for_erp_forces_review_across_namespaces(tmp_path):
    db = tmp_path / "web_requests.db"
    assert store.reserve(db, ("local", "dolibarr_erp_sync", "SUBMIT", "0002"), "v") == "NEW"
    with pytest.raises(store.StoreUnavailable):
        store.reserve(db, ("erp_db", "dolibarr-erp-sync", "CREATE", "0002"), "v")
    assert store.reserve(db, ("erp_db", "dolibarr-erp-sync", "CREATE", "0003"), "v") == "NEW"


def test_restored_pair_with_newer_signed_history_rejects_migration(tmp_path):
    db = tmp_path / "web_requests.db"
    store.migrate(db)
    witness = tmp_path / "web_requests.db.progress.db"
    for path in (db, witness):
        shutil.copyfile(path, path.with_suffix(".previous"))
    store.reserve(db, ("local", "demo", "SUBMIT", "0001"), "v", action_id="later")
    (tmp_path / "run_history.json").write_text(json.dumps([
        dict(status="UNVERIFIED", action_id="later", business_state="UNVERIFIED",
             audit_sha256="f" * 64, actions=[dict(action_id="later", phase="SENDING")])]))
    store.migrate(db)
    for path in (db, witness):
        shutil.copyfile(path.with_suffix(".previous"), path)
    with pytest.raises(store.StoreUnavailable):
        store.migrate(db)


@pytest.mark.parametrize("record", ["desktop", "desktop_approval", "recovered"])
def test_top_level_terminal_or_pending_actions_also_detect_paired_rollback(tmp_path, record):
    db = tmp_path / "web_requests.db"
    store.migrate(db)
    witness = tmp_path / "web_requests.db.progress.db"
    for path in (db, witness):
        shutil.copyfile(path, path.with_suffix(".previous"))
    key = ("local", "desktop:demo", "EXECUTE", "0001")
    store.reserve(db, key, "v", action_id="request")
    item = dict(action_id="request", app_type="desktop", root_run_id="root")
    if record == "desktop_approval":
        item.update(status="PENDING_APPROVAL", interrupt_id="I")
    elif record == "recovered":
        item.update(status="RECONCILED", audit_sha256="signed", actions=[dict(action_id="request")])
    else:
        item.update(status="UNVERIFIED", audit_sha256="signed")
    (tmp_path / "run_history.json").write_text(json.dumps([item]))
    store.migrate(db)
    for path in (db, witness):
        shutil.copyfile(path.with_suffix(".previous"), path)
    with pytest.raises(store.StoreUnavailable):
        store.reserve(db, key, "v")
