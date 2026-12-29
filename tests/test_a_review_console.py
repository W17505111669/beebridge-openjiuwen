"""Regression tests for HTTP parameters, actual mutations and console event evidence."""
from types import SimpleNamespace

import pytest

from apps.ops_console.backend import api, execution_service as service
from packages.openjiuwen_legacy_mcp import desktop_fields
from packages.openjiuwen_legacy_mcp.desktop_choices import ChoiceDraft
from test_audit_facts import _pending_item
from test_compensation_proof import ERP, ORDER, books as books, swarm, wf, workflow
from test_desktop_grid import CELLS, inventory as inventory
from test_desktop_hold import DesktopControlNode, agent as agent, desktop
from test_web_transactions import site as site


@pytest.mark.parametrize("change", ["all", "idempotency_key", "vendor", "amount", "tax_id", "spaces"])
def test_expense_requires_real_fields_before_target_or_approval(site, change):
    site.profile = service.load_target_profile("legacy-expense-portal")
    data = dict(ORDER)
    if change == "all":
        data.clear()
    elif change == "spaces":
        data["idempotency_key"] = "  "
    else:
        data.pop(change)
    for _ in range(2):
        reply = site.client.post("/api/mcp/trigger", json=dict(data, profile_id=site.profile.profile_id))
        assert reply.status_code == 422
    assert not site.writes and not site.health and not api.CHECKPOINTER.list_all()


def test_expense_explicit_input_keeps_same_key_replay(site):
    site.profile = service.load_target_profile("legacy-expense-portal")
    data = dict(ORDER, profile_id=site.profile.profile_id)
    assert site.client.post("/api/mcp/trigger", json=data).status_code == 200
    assert site.client.post("/api/mcp/trigger", json=data).json()["idempotent_replay"]
    assert site.writes == [ORDER]


async def test_new_freeze_prevents_next_grid_edit(agent, inventory, monkeypatch):
    inspect = agent.backend.inspect_controls
    inventory.u = SimpleNamespace(GetParent=lambda h: 0)
    inventory.surface = 11
    inventory.header = ("PD-1", "A")
    panel = DesktopControlNode("11", "WindowsForms10.Window.8.app.1", "盘点明细", (.4, .55, .5, .1))
    monkeypatch.setattr(agent.backend, "inspect_controls", lambda h: inspect(h) + [panel])
    write = inventory.write

    def freeze_after_first(n, value):
        write(n, value)
        if n == 1:
            _pending_item(agent.audit_ledger, monkeypatch, "other-order")

    monkeypatch.setattr(inventory, "write", freeze_after_first)
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    try:
        result = await agent.auto_run(profile_id="demo", title_regex="Demo", goal="Save", params=CELLS)
    except PermissionError:
        assert agent.audit_ledger.writes_frozen()
    else:
        assert result.status == "INPUT_UNVERIFIED"
    assert inventory.rows == {1: "6", 2: "3", 3: "0", 4: ""}
    assert not agent.backend.saved


@pytest.mark.parametrize("kind", ["", "check", "radio"])
def test_choice_dispatch_rechecks_freeze(agent, monkeypatch, kind):
    draft = ChoiceDraft(agent, lambda: [], {})
    node = DesktopControlNode("21", "ComboBox" if not kind else "Button", "A", (.4, .3, .3, .1))
    calls = []
    monkeypatch.setattr(desktop_fields, "activate", lambda *args, **kw: calls.append("activate"))
    monkeypatch.setattr(desktop_fields, "set_combo", lambda *args, **kw: calls.append("combo"))
    _pending_item(agent.audit_ledger, monkeypatch, "another-order")
    with pytest.raises(PermissionError):
        draft._apply(SimpleNamespace(node=node, kind=kind), "B")
    assert not calls


@pytest.mark.parametrize("io_error", [False, True])
async def test_pending_order_replaces_old_success_and_emits_truthful_audit(books, monkeypatch, io_error):
    app = workflow(books, swarm.BeeBridgeSwarmOrchestrator)
    bus = api.ConsoleEventBus(max_history=100, redis_url="")
    events = []

    async def publish(name, data):
        bus._update_state(name, dict(data, profile_id="dolibarr-erp-sync", app_type="web"))
        events.append(name)

    await publish("run_completed", {"run_id": "old", "status": "POSTED"})
    if io_error:
        def fail(*args):
            raise OSError("offline fault")

        monkeypatch.setattr(app.audit_ledger, "append", fail)
    books.tamper[ERP] = {"vendor": "Other"}
    out = await app.execute_order(ORDER, run_id="current", sync_treasury=False,
                                  hooks=wf.WorkflowHooks(publish_event=publish))
    assert out["status"] == "REVIEW_REQUIRED"
    assert out["audit_status"] == ("PENDING" if io_error else "SEALED")
    assert ("audit_committed" in events) is not io_error
    assert ("audit_pending" in events) is io_error
    assert bus.last_run_summary["run_id"] == "current"
    assert bus.last_run_summary["status"] == "REVIEW_REQUIRED"
    assert bus.active_roles["leader"] != "RUNNING"
    await publish("reconciliation_pending", {"run_id": "old", "status": "UNVERIFIED"})
    assert bus.last_run_summary["run_id"] == "current"


async def test_pending_refresh_sees_persisted_erp_history(site, books, monkeypatch):
    app = workflow(books, swarm.BeeBridgeSwarmOrchestrator)
    monkeypatch.setattr(service, "_build_swarm_orchestrator", lambda: app)
    books.rows[ERP].append(dict(ORDER, rowid=11, status="POSTED"))
    refresh = []
    publish = api.EVENT_BUS.publish

    async def subscriber(name, data=None):
        if name == "reconciliation_pending":
            refresh.append([r["run_id"] for r in service.list_run_history()])
        return await publish(name, data)

    monkeypatch.setattr(api.EVENT_BUS, "publish", subscriber)
    result = await service._run_trigger_via_engine(api.MCPTriggerRequest(**ORDER, faults=[]))
    assert result["status"] == "REVIEW_REQUIRED" and not books.attempts
    assert refresh == [[result["run_id"]]]


@pytest.mark.parametrize("before", [True, False])
def test_http_runtime_gate_preserves_decision_and_never_replays_a_write(site, books, monkeypatch, before):
    def build():
        return swarm.BeeBridgeSwarmOrchestrator(
            **books.config, db_oracle_mode=False, checkpointer=api.CHECKPOINTER, audit_ledger=api.LEDGER,
        )

    monkeypatch.setattr(service, "_build_swarm_orchestrator", build)
    create = wf.Tier1CompiledExecutor.execute

    async def interrupt(self, *args, **kwargs):
        if before:
            self.write_phase = "PRE_SUBMIT"
            raise wf.AmbiguityHaltError("before click", {"failed_step": 2})
        await create(self, *args, **kwargs)
        raise wf.HighRiskApprovalRequiredError("after click", "offline", {"failed_step": 11})
    interrupt.supports_write_gate = True

    with monkeypatch.context() as m:
        m.setattr(wf.Tier1CompiledExecutor, "execute", interrupt)
        reply = site.client.post("/api/mcp/trigger", json=dict(ORDER, sync_treasury=False, faults=[]))
    assert reply.status_code == 200, reply.text
    out = reply.json()
    if before:
        assert out["status"] == "PENDING_APPROVAL" and not books.attempts
        resumed = site.decide(out["interrupt_id"])
        assert resumed.status_code == 200, resumed.text
        actual = resumed.json()["execution_result"]
        assert actual["root_run_id"] == out["run_id"]
        assert actual["status"] == "POSTED"
        assert site.decide(out["interrupt_id"]).status_code == 409
    else:
        assert out["status"] == "REVIEW_REQUIRED"
        assert not out.get("interrupt_id") and not api.CHECKPOINTER.list_pending()
        assert books.trace == [("read", ERP), ("write", ERP), ("read", ERP)]
    assert books.attempts == [ERP] and not books.voids
    bundle, = api.LEDGER.list_bundles()
    assert site.rows()[0]["status"] == bundle.outcome == ("POSTED" if before else "REVIEW_REQUIRED")
    assert bundle.evidence_v2["evidence_refs"]["erp"] == ["7"]
