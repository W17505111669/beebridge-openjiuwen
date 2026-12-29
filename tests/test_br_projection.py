"""Desktop recovery after checkpoint interruption and console reconnect."""
import shutil

from packages.openjiuwen_legacy_mcp import operation_store as store
from test_br_desktop import agent as agent, api, desktop, document as document, site as site, submit


def test_checkpoint_missing_its_pending_registration(site, document, monkeypatch, tmp_path):
    api.EVENT_BUS.runtime_dir = tmp_path
    document.amount = "63000"
    monkeypatch.setattr(store, "suspend", lambda *a, **kw: None)
    first = submit(site, {})
    app = site.client.get("/api/approvals").json()
    assert site.decide(first["interrupt_id"]).status_code == 409
    assert not app["items"] and app["review_required"][0]["interrupt_id"] == first["interrupt_id"]
    assert site.rows()[0]["status"] == "REVIEW_REQUIRED"
    assert not document.saved


def test_desktop_approval_reconnect_shows_new_action(site, document, tmp_path, monkeypatch):
    api.EVENT_BUS.runtime_dir = tmp_path
    document.amount = "63000"
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(
        labels=frozenset({"POSTED 00707 | ok"}) if document.saved else frozenset()))
    first = submit(site, {})
    assert site.client.get("/api/approvals").json()["items"][0]["interrupt_id"] == first["interrupt_id"]
    approved = site.decide(first["interrupt_id"]).json()["execution_result"]
    state = api.EVENT_BUS.snapshot_state()["data"]
    assert approved["status"] == "COMPLETED" and len(document.saved) == 1
    assert state["last_run_summary"]["action_id"] == approved["action_id"] != first["action_id"]
    assert state["active_roles"]["guardian"] == "COMPLETED"
    assert state["operation_phases"][approved["action_id"]]["state"] == "VERIFIED"
    assert state["last_run_summary"]["status"] == "COMPLETED"


def test_desktop_signed_history_fences_both_old_databases(site, document, tmp_path):
    db = tmp_path / "web_requests.db"
    store.migrate(db)
    files = db, tmp_path / "web_requests.db.progress.db"
    for path in files:
        shutil.copyfile(path, path.with_suffix(".old"))
    assert submit(site, {})["status"] == "UNVERIFIED"
    assert len(document.saved) == 1
    for path in files:
        shutil.copyfile(path.with_suffix(".old"), path)
    assert submit(site, {}).get("status") != "COMPLETED"
    assert len(document.saved) == 1


def test_dropped_web_checkpoint_stops_all_actionable_projections(site, tmp_path):
    api.EVENT_BUS.runtime_dir = tmp_path
    pending = site.trigger().json()
    action = pending["action_id"]
    assert api.EVENT_BUS.snapshot_state()["data"]["operation_phases"][action]["state"] == "PENDING_APPROVAL"
    (tmp_path / "interrupts.json").write_text("{}", encoding="utf8")
    assert not site.client.get("/api/approvals").json()["items"]
    assert api.EVENT_BUS.snapshot_state()["data"]["operation_phases"][action]["state"] == "REVIEW_REQUIRED"
    assert site.rows()[0]["status"] == "REVIEW_REQUIRED"
    assert not site.writes
