"""Shared Runner contracts observed at synthetic target boundaries."""
import asyncio

import pytest

from apps.ops_console.backend import api
from packages.openjiuwen_legacy_mcp import intent, operation_store as store
from test_compensation_proof import ERP, FIN, ORDER, ENTRIES, books as books, gateway, row, swarm, wf, workflow
from test_desktop_hold import agent as agent, desktop
from test_audit_facts import cli_desktop as cli_desktop
from test_web_transactions import site as site


def test_recovery_uses_only_readback():
    from packages.swarm_agents.runtime import route
    assert route("SENDING", "CREATE") == "scout"
    assert route("RESERVED", "VOID_OWNED") == "guardian"
    assert route("AUTHORIZED", "CREATE") == "runner"
    assert route("AUTHORIZED", "OTHER") == "stop"


def erp_key():
    return intent.identity(wf.ERP_DB_NAME, "dolibarr-erp-sync", "CREATE", "SIM-A")


@pytest.mark.parametrize("entry", ENTRIES)
async def test_lost_send_does_not_reopen_from_fixed_mcp(books, entry):
    books.omit.add(ERP)
    books.lost.add(ERP)
    first = await workflow(books, entry).execute_order(ORDER, sync_treasury=False)
    again = await gateway(books).erp_create_voucher(**ORDER)
    assert books.attempts == [ERP]
    assert first["status"] == again["status"] == "UNVERIFIED"
    assert first["action_id"] == again["action_id"]
    db = books.config["runtime_dir"] / "web_requests.db"
    assert store.inspect_operation(db, erp_key())["state"] == "UNVERIFIED"


@pytest.mark.parametrize("entry", ENTRIES)
async def test_runner_commits_before_erp_and_separate_funds(books, entry):
    db = books.config["runtime_dir"] / "web_requests.db"
    seen = []

    def record(target):
        if db.exists():
            with store.transaction(db) as con:
                seen.append((target, [r[0] for r in con.execute(
                    "SELECT action_id FROM operation_permits WHERE consumed_at IS NOT NULL ORDER BY rowid")]))
    books.after = record
    result = await workflow(books, entry).execute_order(ORDER)
    assert [target for target, _ in seen] == [ERP, FIN]
    assert seen[0][1] == [result["action_id"]]
    assert len(set(seen[1][1])) == 2
    assert result["status"] == "POSTED"
    assert store.inspect_operation(db, erp_key())["state"] == "VERIFIED"
    replay = await gateway(books).erp_create_voucher(**ORDER)
    assert replay["idempotent_replay"] and replay["action_id"] == result["action_id"]
    assert books.attempts == [ERP, FIN]


async def test_swarm_initialization_failure_releases_governor(books, monkeypatch):
    app = workflow(books, swarm.BeeBridgeSwarmOrchestrator)
    def broken(*_):
        raise ValueError("bad skill")
    monkeypatch.setattr(app.engine, "load_active_skill", broken)
    with pytest.raises(ValueError, match="bad skill"):
        await app.execute_order(ORDER)
    assert app.infra.concurrency_governor.snapshot().active_workflows == 0


async def test_swarm_concurrency_and_zero_budget_reconciliation(books, monkeypatch):
    app = swarm.BeeBridgeSwarmOrchestrator(**books.config, db_oracle_mode=False, budget_tokens=0)
    gate = asyncio.Barrier(2)

    async def create(self, run, skill, page, payload, **kw):
        await asyncio.wait_for(gate.wait(), timeout=5)
        books.rows[ERP].append(row(ERP, **payload))
        return {"did_submit": True}

    async def read(target, key, **kw):
        return wf.EvidenceRows([r for r in books.rows[target] if r["idempotency_key"] == key], complete=True)

    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", create)
    monkeypatch.setattr(wf, "query_dolibarr_records_via_ui", read)
    out = await asyncio.gather(*(app.execute_order(dict(ORDER, idempotency_key=k), sync_treasury=False)
                                 for k in ("SIM-A", "SIM-B")))
    assert [r["status"] for r in out] == ["POSTED", "POSTED"]
    for item, other in zip(out, reversed(out), strict=False):
        assert other["idempotency_key"] not in item["run_tree"]
        assert item["budget_spent"] == item["budget_remaining"] == 0
        assert item["audit_sha256"] != other["audit_sha256"]
    assert app.infra.concurrency_governor.snapshot().active_workflows == 0


async def test_desktop_no_second_save_after_uncertain_receipt(agent, monkeypatch):
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    args = dict(profile_id="demo", title_regex="Demo", goal="Save", params={"Vendor": "new"})
    first = await agent.auto_run(**args)
    second = await agent.auto_run(**args)
    assert agent.backend.saved == [("click", "new")]
    assert second.action_id == first.action_id
    db = agent.audit_ledger.ledger_path.parent / "web_requests.db"
    key = intent.identity("local", "desktop:demo", "EXECUTE", "000013")
    assert store.inspect_operation(db, key)["state"] == "UNVERIFIED"


async def test_windows_profile_case_cannot_repeat_save(agent, monkeypatch):
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    args = dict(title_regex="Demo", goal="Save", params={"Vendor": "new"})
    first = await agent.auto_run(profile_id="DeMo", **args)
    second = await agent.auto_run(profile_id="DEMO", **args)
    assert agent.backend.saved == [("click", "new")]
    assert second.idempotent_replay and first.action_id == second.action_id
    assert (first.profile_id, second.profile_id) == ("DeMo", "DEMO")
    db = agent.audit_ledger.ledger_path.parent / "web_requests.db"
    assert store.inspect_operation(db, ("local", "desktop:demo", "EXECUTE", "000013"))["state"] == "UNVERIFIED"


@pytest.mark.parametrize("branch", ["erp", "desktop"])
@pytest.mark.parametrize("change", ["expired", "listed", "missing", "claimed", "decided", "wrong_root", "invalid", "scope"])
async def test_pending_replay_requires_current_checkpoint(books, agent, tmp_path, branch, change):
    engine = workflow(books, wf.BeeBridgeWorkflowEngine)
    checkpoint = engine.checkpointer
    agent.checkpointer = checkpoint
    bus = api.ConsoleEventBus(runtime_dir=tmp_path)
    key = erp_key() if branch == "erp" else ("local", "desktop:demo", "EXECUTE", "000013")

    async def run(changed=False):
        if branch == "erp":
            return await engine.execute_order(dict(ORDER, amount=63000), sync_treasury=not changed)
        result = await agent.auto_run(profile_id="demo", title_regex="D.*" if changed else "Demo",
                                      goal="Save", params={"amount": "63000"})
        return result.to_dict()

    first = await run()
    iid = first["interrupt_id"]
    assert first["status"] == "PENDING_APPROVAL" and iid
    assert (await run())["interrupt_id"] == iid
    assert bus.snapshot_state()["data"]["operation_phases"][first["action_id"]]["state"] == "PENDING_APPROVAL"
    await bus.publish("interrupt_pending", first)
    rec = checkpoint.get(iid)
    if change in ("expired", "listed"):
        rec.expires_at = "2020-01-01T00:00:00+00:00"
        rec.binding = rec.fingerprint()
        checkpoint._save_record(rec)
        if change == "listed":
            assert checkpoint.list_pending() == [] and checkpoint.get(iid).status == "EXPIRED"
    elif change == "missing":
        checkpoint.store_path.write_text("{}", encoding="utf8")
    elif change == "claimed":
        assert store.claim_decision(tmp_path / "web_requests.db", rec.run_id, iid, None, reservation=key) == "NEW"
    elif change == "decided":
        checkpoint.resume_from_interrupt(iid, "REJECT", "operator")
    elif change == "wrong_root":
        rec.run_id = "other"
        rec.binding = rec.fingerprint()
        checkpoint._save_record(rec)
    elif change == "invalid":
        rec.payload["intent"]["plan_version"] = "broken"
        checkpoint._save_record(rec)
    replay = await run(change == "scope")
    assert replay["status"] == "REVIEW_REQUIRED" and not replay.get("interrupt_id")
    assert replay["action_id"] == first["action_id"] and replay["root_run_id"] == first["root_run_id"]
    assert not books.attempts and not agent.backend.saved and agent.backend.vendor == "old"
    assert store.reserve(tmp_path / "web_requests.db", key, "other") == "CONFLICT"
    if change == "scope":
        assert (await run())["interrupt_id"] == iid
    else:
        snapshot = bus.snapshot_state()["data"]
        assert snapshot["operation_phases"][first["action_id"]]["state"] == "REVIEW_REQUIRED"
        assert snapshot["last_run_summary"]["status"] == "REVIEW_REQUIRED"
        assert not snapshot["last_run_summary"].get("interrupt_id")


def test_desktop_overview_does_not_reopen_expired_pending(site, agent, monkeypatch):
    from apps.ops_console.backend.routers import desktop as router
    from apps.ops_console.backend import execution_service as svc

    monkeypatch.setattr(router, "DesktopAutoAgent", lambda **kw: agent)
    monkeypatch.setattr(api, "EVENT_BUS", api.ConsoleEventBus(runtime_dir=api.RUNTIME_DIR))
    monkeypatch.setattr(svc, "_safe_query_rows_sync", lambda *_: {"rows": [], "available": True})
    monkeypatch.setattr(svc, "_safe_query_expense_sync", lambda *_: {"rows": [], "available": True})
    body = dict(profile_id="demo", title_regex="Demo", goal="Save", params={"amount": "63000"})
    first = site.client.post("/api/desktop/auto-run", json=body).json()
    rec = api.CHECKPOINTER.get(first["interrupt_id"])
    rec.expires_at = "2020-01-01T00:00:00+00:00"
    api.CHECKPOINTER._save_record(rec)
    overview = site.client.get("/api/overview").json()
    assert overview["pending_approvals"] == [] and not agent.backend.saved
    assert overview["last_run_summary"]["status"] == "REVIEW_REQUIRED"
    assert not overview["last_run_summary"].get("interrupt_id")


def test_web_events_have_real_causality_and_durable_reconnect(site):
    out = site.trigger(payload={"total_cost":120}).json()
    events = [e["data"] for e in api.EVENT_BUS.history if e["data"].get("run_id") == out["run_id"]]
    assert len(events) >= 3
    assert all(e["action_id"] == out["action_id"] and e["source"] and e["outcome"]
               and e["evidence_level"] for e in events)
    seq = [e["seq"] for e in events]
    assert seq == sorted(set(seq))
    fresh = api.ConsoleEventBus(redis_url="", runtime_dir=api.RUNTIME_DIR)
    assert fresh.snapshot_state()["data"]["operation_phases"][out["action_id"]]["state"] == "UNVERIFIED"


@pytest.mark.parametrize("entry", ENTRIES)
async def test_late_erp_row_recovers_read_only(books, entry):
    books.omit.add(ERP)
    books.lost.add(ERP)
    first = await workflow(books, entry).execute_order(ORDER, sync_treasury=False)
    assert first["status"] == "UNVERIFIED"
    books.rows[ERP].append(row(ERP))
    trace = len(books.trace)
    observed = await gateway(books).erp_create_voucher(**ORDER)
    assert books.trace[trace:] == [("read", ERP)]
    assert observed["status"] == "RECONCILED"
    assert observed["business_state"] == "VERIFIED"
    assert observed["action_id"] == first["action_id"]
    assert not books.voids


@pytest.mark.parametrize("entry", ENTRIES)
async def test_unknown_tool_cannot_reach_runner(books, entry):
    result = await workflow(books, entry).execute_order(ORDER, tool_name="OTHER")
    assert result["status"] == "REVIEW_REQUIRED"
    assert not books.attempts and not books.voids


@pytest.mark.parametrize("entry", ENTRIES)
async def test_erp_lost_after_cancel_is_read_only(books, entry, monkeypatch):
    async def send_and_cancel(*args, **kw):
        books.attempts.append(ERP)
        raise asyncio.CancelledError

    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", send_and_cancel)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(workflow(books, entry).execute_order(ORDER, sync_treasury=False), timeout=2)
    assert books.attempts == [ERP]
    again = await gateway(books).erp_create_voucher(**ORDER)
    assert again["status"] == "UNVERIFIED"
    assert books.trace[-1] == ("read", ERP)
    assert store.inspect_operation(books.config["runtime_dir"] / "web_requests.db", erp_key())["state"] == "UNVERIFIED"


def test_no_retrospective_healing_events(site):
    site.evidence = {"heal_meta": {"snapshot_id": "untrusted"}, "diff_lines": [], "som_screenshot_b64": ""}
    from apps.ops_console.backend import execution_service as svc
    original = svc.execute_profile_order_with_twin
    async def untrusted(*args, **kw):
        data = await original(*args, **kw)
        data.update(healed=True)
        return data
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(svc, "execute_profile_order_with_twin", untrusted)
        result = site.trigger(payload={"total_cost": 120})
    assert result.status_code == 200
    assert not any(e["event_type"] in {"twin_snapshot_ready", "twin_healed"} for e in api.EVENT_BUS.history)


async def test_fixed_desktop_without_binding_is_readonly(books, monkeypatch):
    from packages.openjiuwen_legacy_mcp import mcp_server
    def unexpected(*args, **kw):
        raise AssertionError("Unbound desktop writer was constructed")
    monkeypatch.setattr(mcp_server, "Win32DesktopBackend", unexpected)
    server = mcp_server.create_official_mcp_server(gateway=gateway(books))
    import json
    response = await server.call_tool("desktop.execute_task", {"profile_id": "demo", "payload": {}, "approved": True})
    if isinstance(response, tuple):
        response = response[0]
    assert json.loads(response[0].text)["status"] == "REVIEW_REQUIRED"


def test_rejection_closes_original_desktop_reservation(site, agent, monkeypatch):
    from apps.ops_console.backend.routers import desktop as router
    monkeypatch.setattr(router, "DesktopAutoAgent", lambda **kw: agent)
    body = dict(profile_id="demo", title_regex="Demo", goal="Save", params={"amount": "63000"})
    pending = site.client.post("/api/desktop/auto-run", json=body).json()
    assert pending["status"] == "PENDING_APPROVAL"
    assert site.client.post("/api/desktop/auto-run", json=body).json()["interrupt_id"] == pending["interrupt_id"]
    assert site.decide(pending["interrupt_id"], decision="REJECT").json()["status"] == "REJECTED_BLOCKED"
    key = intent.identity("local", "desktop:demo", "EXECUTE", "000013")
    row = store.inspect_operation(api.RUNTIME_DIR / "web_requests.db", key)
    assert row["state"] == "HOLD"
    assert row["action_id"] == pending["action_id"]
    assert not agent.backend.saved


def test_model_free_role_contract():
    roles = swarm.load_swarm_topology()["roles"]
    writers = {k for k, v in roles.items() if set(v["allowed_tools"]) & {"CREATE","SYNC_TREASURY","VOID_OWNED","EXPORT"}}
    assert writers == {"runner"}


async def test_desktop_guard_denial_before_first_edit(agent, monkeypatch):
    attempts = []

    def deny(*args):
        attempts.append("blocked")
        raise PermissionError("revoked")
    monkeypatch.setattr(store, "consume", deny)
    with pytest.raises(PermissionError, match="revoked"):
        await agent.auto_run(profile_id="demo", title_regex="Demo", goal="Save", params={"Vendor": "new"})
    assert attempts == ["blocked"] and agent.backend.vendor == "old" and not agent.backend.saved


@pytest.mark.parametrize("entry", ["CLI", "MCP"])
def test_desktop_first_high_then_http_rebound(site, cli_desktop, monkeypatch, entry):
    from contextlib import redirect_stdout
    from io import StringIO
    import json
    from packages.openjiuwen_legacy_mcp import cli, mcp_server
    from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer

    _, window, _ = cli_desktop
    runtime = api.LEDGER.ledger_path.parent
    monkeypatch.setattr(api, "RUNTIME_DIR", runtime)
    monkeypatch.setattr(api, "CHECKPOINTER", PersistentInterruptCheckpointer(runtime / "interrupts.json", redis_url=""))

    async def plan(*args, **kw):
        return [{"action": "click", "target": "Save", "value": ""}]

    monkeypatch.setattr(desktop.DesktopAutoAgent, "_plan_actions_with_llm", plan)
    monkeypatch.setattr(desktop, "_detect_canvas_regions", lambda *_: [])
    body = dict(profile_id="demo", title_regex="Demo", goal="Delete", params={"Vendor": "new", "business_ref": "000013"})
    if entry == "CLI":
        buf = StringIO()
        with redirect_stdout(buf):
            cli.main(["desktop-auto", "--title-regex", "Demo", "--profile-id", "demo", "--goal", "Delete",
                      "--params", json.dumps(body["params"])])
        first = json.loads(buf.getvalue())
    else:
        server = mcp_server.create_official_mcp_server(gateway=mcp_server.BeeBridgeMCPGateway(
            runtime_dir=api.RUNTIME_DIR, skills_root=api.SKILLS_ROOT, redis_url=""))
        response = asyncio.run(server.call_tool("desktop.auto_run", body))
        if isinstance(response, tuple):
            response = response[0]
        first = json.loads(response[0].text)
    assert first["status"] == "PENDING_APPROVAL" and first["interrupt_id"]
    assert not window.saved and window.vendor == "old"
    alias = site.client.post("/api/desktop/auto-run", json=dict(body, profile_id="DEMO")).json()
    assert alias["interrupt_id"] == first["interrupt_id"] and alias["action_id"] == first["action_id"]
    pending = site.client.post("/api/desktop/auto-run", json=body).json()
    assert pending["interrupt_id"] == first["interrupt_id"]
    result = site.decide(first["interrupt_id"]).json()["execution_result"]
    assert result["status"] == "UNVERIFIED"
    assert first["action_id"] != result["action_id"]
    assert result["root_run_id"] == first["run_id"]
    assert window.saved == [("click", "new")]


def test_ordered_window_navigation_and_save_have_distinct_actions(site, agent, monkeypatch):
    from apps.ops_console.backend.routers import desktop as router
    from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode
    window = agent.backend
    inspect = window.inspect_controls

    def controls(hwnd):
        if window.saved:
            return inspect(hwnd)
        return [*inspect(hwnd)[:2], DesktopControlNode("3", "Button", "Next", (.45,.75,.18,.08))]

    def observe(*_):
        return desktop.desktop_outcome.Observation(
            labels=frozenset({"Saved"}) if len(window.saved) > 1 else frozenset(),
            page="second" if window.saved else "first", number="000013",
        )
    monkeypatch.setattr(router, "DesktopAutoAgent", lambda **kw: agent)
    monkeypatch.setattr(router, "Win32DesktopBackend", lambda: window)
    monkeypatch.setattr(window, "matching_windows", lambda *_: [window.find_window("Demo")], raising=False)
    monkeypatch.setattr(window, "window_process_id", lambda *_: 7, raising=False)
    monkeypatch.setattr(window, "window_usable", lambda *_: True, raising=False)
    monkeypatch.setattr(window, "inspect_controls", controls)
    monkeypatch.setattr(desktop.desktop_outcome, "observe", observe)
    body = dict(title_regex="Demo", profile_id="demo",
                steps=[{"goal":"Next","params":{"Vendor":"new"}}, {"goal":"Save","params":{"Vendor":"new"}}])
    out = site.client.post("/api/desktop/workflow", json=body).json()
    steps = out["workflow_steps"]
    assert [s["status"] for s in steps] == ["NAVIGATED", "COMPLETED"]
    assert len({s["action_id"] for s in steps}) == 2
    assert all(s["root_run_id"] == steps[0]["run_id"] for s in steps)
    assert len(window.saved) == 2
    site.client.post("/api/desktop/workflow", json=body)
    assert len(window.saved) == 2


@pytest.mark.parametrize("body", ["new URLSearchParams({total_cost:'120'})", "'autosave'"])
def test_real_web_autosave_stops_before_second_post(site, monkeypatch, body):
    from contextlib import asynccontextmanager
    from apps.ops_console.backend import execution_service as svc
    from packages.openjiuwen_legacy_mcp import ui_profile_adapter as ui
    from packages.openjiuwen_legacy_mcp.tier1_compiled import managed_playwright_browser

    site.profile = site.profile.model_copy(update={
        "submit_button_selector": "#save", "write_endpoint_paths": ["/save"], "list_path": "",
        "reconcile_mode": "receipt_text", "receipt_selector": "#receipt",
    })
    key = store.web_key("qa-local", "T-001")
    posts = []

    async def handle(route):
        if route.request.method == "POST":
            op = store.inspect_operation(api.RUNTIME_DIR / "web_requests.db", key)
            posts.append((route.request.post_data, op["state"], op["action_id"]))
            return await route.fulfill(body="ok")
        await route.fulfill(content_type="text/html", body="""
            <form><input id="amount" oninput="fetch('/save',{method:'POST',body:BODY})">
            <button id="save" type="button" onclick="fetch('/save',{method:'POST',body:'click'})">Save</button>
            <span id="receipt"></span></form>""".replace("BODY", body))

    @asynccontextmanager
    async def browser(**kw):
        async with managed_playwright_browser(headless=True) as (_, _, page):
            await page.route("**/*", handle)
            yield page
    monkeypatch.setattr(ui, "BrowserSessionManager", browser)
    monkeypatch.setattr(svc, "execute_profile_order_with_twin", ui.execute_profile_order_with_twin)
    monkeypatch.setattr(svc, "_load_active_skill_sync", lambda *_: ui.build_profile_baseline_skill(site.profile))
    result = site.trigger(payload={"total_cost":120}).json()
    expected = [] if body == "'autosave'" else [("total_cost=120", "SENDING", result["action_id"])]
    assert result["status"] == ("UNVERIFIED" if expected else "REVIEW_REQUIRED")
    assert posts == expected
    assert site.trigger(payload={"total_cost":120}).status_code == 409
    assert posts == expected


async def test_custom_skill_folder_cannot_switch_desktop_runtime(cli_desktop, site):
    _, window, _ = cli_desktop
    root = api.LEDGER.ledger_path.parent
    app = desktop.DesktopAutoAgent(backend=window, skills_root=root / "alternate" / "skills")
    db = root / "web_requests.db"
    store.migrate(db)
    db.unlink()
    with pytest.raises(store.StoreUnavailable):
        await app.auto_run(profile_id="demo", title_regex="Demo", goal="Save",
                           params={"business_ref": "00027", "Vendor": "new"})
    assert not window.saved and window.vendor == "old"


async def test_swarm_drift_does_not_move_budget_or_events(books, monkeypatch):
    from types import SimpleNamespace
    from packages.openjiuwen_legacy_mcp.tier2_multimodal import PlanPatch
    from packages.twin_sandbox.twin_runner import VerificationReport

    app = workflow(books, swarm.BeeBridgeSwarmOrchestrator)
    ready, done = asyncio.Event(), asyncio.Event()
    signals = {"A": [], "B": []}
    calls = []

    async def create(self, run, skill, page, payload, **kwargs):
        if run == "A":
            ready.set()
            await asyncio.wait_for(done.wait(), timeout=10)
        elif not done.is_set():
            self.write_phase = "PRE_SUBMIT"
            raise wf.LocatorNotFoundError("No field", {"failed_step": 2})
        self._begin_submit()
        calls.append(run)
        books.rows[ERP].append(row(ERP, **payload))
        return {"did_submit": True}

    async def read(target, key, **kw):
        return wf.EvidenceRows([r for r in books.rows[target] if r["idempotency_key"] == key], complete=True)

    async def capture(*_, **kw):
        return SimpleNamespace(snapshot_id="B", som_marks=[], som_screenshot_b64="")

    async def repair(*_, **kw):
        return PlanPatch(patch_id="B", level="L1_locator", updated_selector="#submit",
                         prompt_tokens=3, completion_tokens=2, model_name="offline")

    async def verify(*args, **kw):
        return VerificationReport(status="VERIFIED_READY_FOR_APPROVAL", passed_count=3,
                                  total_count=3, outbound_prod_calls=0)

    async def observe(label):
        async def hook(event, data):
            signals[label].append((event, data))
            if event == "twin_healed":
                done.set()
        return await app.execute_order(dict(ORDER, idempotency_key=label), sync_treasury=False, run_id=label,
                                       hooks=wf.WorkflowHooks(publish_event=hook))

    create.supports_write_gate = True
    monkeypatch.setattr(swarm.Tier1CompiledExecutor, "execute", create)
    monkeypatch.setattr(swarm, "capture_live_twin_snapshot", capture)
    monkeypatch.setattr(swarm, "Tier2MultimodalHealer", lambda: None)
    monkeypatch.setattr(swarm, "ShadowTwinSandbox", lambda **kw: SimpleNamespace(
        run_offline_healing=repair, verify_patch_in_twin=verify))
    monkeypatch.setattr(wf, "query_dolibarr_records_via_ui", read)
    normal = asyncio.create_task(observe("A"))
    await asyncio.wait_for(ready.wait(), timeout=5)
    drift = await observe("B")
    hot = await normal
    assert sorted(calls) == ["A", "B"]
    assert hot["budget_spent"] == 0 and drift["budget_spent"] == 5
    assert hot["status"] == drift["status"] == "POSTED"
    assert hot["twin_state"] == "NOT_RUN" and drift["twin_state"] == "VERIFIED"
    assert not any(n["role"] == "weaver" for n in hot["run_nodes"])
    assert {n["role"] for n in drift["run_nodes"]} == {"leader","guardian","scout","weaver","runner","auditor"}
    for label, events in signals.items():
        assert {e["run_id"] for _, e in events} == {label}
        assert [e["seq"] for _, e in events] == list(range(1, len(events)+1))
    assert app.infra.concurrency_governor.snapshot().active_workflows == 0


def test_unsupported_web_action_never_reaches_submission(site):
    result = site.trigger(tool_name="OTHER", payload={"total_cost": 120})
    assert result.status_code == 403
    assert not site.writes and not site.health


def test_late_expense_row_uses_only_readback(site, monkeypatch):
    from apps.ops_console.backend import execution_service as svc
    site.profile = svc.load_target_profile("legacy-expense-portal")
    site.result = "UNVERIFIED"
    body = dict(payload={}, amount=120, tax_id="AC")
    first = site.trigger(**body).json()
    reads = []

    async def delayed(profile, origin, key, *args, **kwargs):
        reads.append(key)
        return wf.EvidenceRows([dict(rowid=8, idempotency_key=key, amount=120, vendor="Lab",
                                     tax_id="AC", status="POSTED")], complete=True)

    monkeypatch.setattr(svc, "query_profile_records_via_ui", delayed)
    result = site.trigger(**body).json()
    assert reads == ["T-001"] and len(site.writes) == 1
    assert result["action_id"] == first["action_id"]
    assert result["business_state"] == "VERIFIED" and result["audit_status"] == "SEALED"
    assert site.trigger(**body).json()["idempotent_replay"]
    assert len(site.writes) == len(reads) == 1


@pytest.mark.parametrize("entry", ENTRIES)
async def test_missing_store_stops_erp_before_write(books, entry):
    app = workflow(books, entry)
    db = books.config["runtime_dir"] / "web_requests.db"
    store.migrate(db)
    db.unlink()
    with pytest.raises(store.StoreUnavailable):
        await app.execute_order(ORDER)
    assert not books.attempts and not books.voids


def test_web_role_failure_records_real_phase(site, monkeypatch):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from apps.ops_console.backend import execution_service as svc
    from packages.openjiuwen_legacy_mcp import ui_profile_adapter as ui

    @asynccontextmanager
    async def browser(**kw):
        yield SimpleNamespace(on=lambda *_: None)

    async def drift(self, *args, **kw):
        self.write_phase = "PRE_SUBMIT"
        raise wf.LocatorNotFoundError("before send", {"failed_step": 2})

    async def capture(*args, **kw):
        raise RuntimeError("capture unavailable")

    site.profile = site.profile.model_copy(update={"reconcile_mode": "none"})
    drift.supports_write_gate = True
    monkeypatch.setattr(ui, "BrowserSessionManager", browser)
    monkeypatch.setattr(ui, "capture_live_twin_snapshot", capture)
    monkeypatch.setattr(ui.Tier1CompiledExecutor, "execute", drift)
    monkeypatch.setattr(svc, "execute_profile_order_with_twin", ui.execute_profile_order_with_twin)
    monkeypatch.setattr(svc, "_load_active_skill_sync", lambda *_: ui.build_profile_baseline_skill(site.profile))
    response = site.trigger(payload={"total_cost":120})
    assert response.status_code == 422
    events = [e["data"] for e in api.EVENT_BUS.history]
    assert any(e.get("source") == "scout" and e["outcome"] == "FAILED" for e in events)
    assert all(e.get("source") != "weaver" for e in events)
    assert not site.writes
    rows = store.events(api.RUNTIME_DIR / "web_requests.db", store.web_key("qa-local", "T-001"))
    assert "SENDING" not in [r["phase"] for r in rows]


@pytest.mark.parametrize("first_endpoint", ["/save", "/autosave", "https://other.invalid/save"])
async def test_range_only_allows_one_declared_request_through_readback(tmp_path, first_endpoint):
    from packages.openjiuwen_legacy_mcp import ui_profile_adapter as ui
    from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
    from packages.openjiuwen_legacy_mcp.tier1_compiled import managed_playwright_browser
    from packages.swarm_agents.runtime import Run, WriteGate
    from test_web_transactions import profile

    target = profile().model_copy(update={"submit_button_selector": "#send", "write_endpoint_paths": ["/save"]})
    target.custom_fields = target.custom_fields[:1]
    target.custom_fields[0].field_type = "range"
    run = Run(tmp_path / "web_requests.db", "range")
    key = store.web_key("qa-local", "range")
    assert run.claim(key, "CREATE", "content") is None
    run.current.authorize("range plan", run.deadline)
    gate = WriteGate(run.current, lambda: None)
    skill = ui.build_profile_baseline_skill(target)
    exec_ui = wf.Tier1CompiledExecutor(vault=CredentialVault(master_key="test-runtime-range-2026"),
                                       capture_screenshots=False, check_write=gate, action_timeout_ms=1000)
    from packages.openjiuwen_legacy_mcp.web_submission import FormSubmission
    payload = {"total_cost": 45, "idempotency_key": "range"}
    exec_ui.submission = FormSubmission.create(target, target.base_url, payload, {})
    posts = []

    async def serve(route):
        req = route.request
        if req.method == "POST":
            posts.append((req.url, req.post_data, req.headers["step"], store.inspect_operation(run.db, key)["state"]))
            await route.fulfill(body="ok")
        else:
            await route.fulfill(content_type="text/html", body=f"""
                <form><input type="range" id="amount" oninput="fetch('{first_endpoint}',{{method:'POST',headers:{{step:'edit'}},body:new URLSearchParams({{total_cost:45}})}})">
                <button id="send" type="button" onclick="fetch('/save',{{method:'POST',headers:{{step:'click'}},body:new URLSearchParams({{total_cost:45}})}})">Submit</button>
                </form>""")
    async with managed_playwright_browser(headless=True) as (_, _, page):
        await page.route("**/*", serve)
        await exec_ui.execute("range", skill, page, payload, write_paths=("/save",))
        await page.evaluate("fetch('/save',{method:'POST',body:'late'}).then(()=>true,()=>false)")
    effect = "edit" if first_endpoint == "/save" else "click"
    assert posts == [(target.base_url + "/save", "total_cost=45", effect, "SENDING")]


@pytest.mark.parametrize("target", [ERP, FIN])
@pytest.mark.parametrize("receipt", ["malformed", "conflict", "match"])
async def test_late_erp_readback_keeps_original_receipt_constraints(books, monkeypatch, target, receipt):
    original = wf.Tier1CompiledExecutor.execute

    async def save(self, run, skill, page, payload, **kw):
        result = await original(self, run, skill, page, payload, **kw)
        if page.target == target:
            if receipt == "malformed":
                result["receipt_text"] = "POSTED:malformed"
            elif receipt == "conflict":
                result["receipt_text"] = "POSTED:" + target + "/societe/card.php?socid=57"
        return result

    save.supports_write_gate = True
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", save)
    books.omit.add(target)
    result = await workflow(books, ENTRIES[0]).execute_order(ORDER, sync_treasury=target == FIN)
    assert result["status"] == "UNVERIFIED"
    books.rows[target].append(row(target))
    recovered = await gateway(books).erp_create_voucher(**ORDER)
    assert recovered["status"] == ("RECONCILED" if receipt == "match" else "UNVERIFIED")
    assert books.attempts == ([ERP] if target == ERP else [ERP, FIN]) and not books.voids
    db = books.config["runtime_dir"] / "web_requests.db"
    assert store.inspect_operation(db, erp_key())["state"] == ("VERIFIED" if receipt == "match" else "UNVERIFIED")


@pytest.mark.parametrize("first_sync", [False, True])
async def test_replay_never_claims_new_treasury_scope(books, first_sync):
    app = workflow(books, ENTRIES[1])
    if first_sync:
        original = await app.execute_order(ORDER, sync_treasury=True)
    else:
        original = await gateway(books).erp_create_voucher(**ORDER)
    assert original["status"] == "POSTED"
    again = await app.execute_order(ORDER, sync_treasury=not first_sync)
    assert again["sync_treasury"] is first_sync
    assert again["status"] == ("POSTED" if first_sync else "REVIEW_REQUIRED")
    if not first_sync:
        assert again["reconciliation_rate"] == 0 and again["business_state"] == "REVIEW_REQUIRED"
        assert again["original_audit_sha256"] == original["audit_sha256"]
    assert books.attempts == ([ERP, FIN] if first_sync else [ERP])
    assert again["action_id"] == original["action_id"]


@pytest.mark.parametrize("when", ["before", "after_edit", "document_changed"])
async def test_ordinary_desktop_uses_current_threshold_and_document(agent, monkeypatch, when):
    from dataclasses import replace
    window = agent.backend
    original = window.inspect_controls
    settings = agent.audit_ledger.ledger_path.parent / "user_settings.json"
    document = ["000013"]

    def controls(hwnd):
        fields = original(hwnd)
        fields[0] = replace(fields[0], text="Amount")
        return fields

    def edit(hwnd, rx, ry, value):
        window.vendor = value
        if when == "after_edit":
            settings.write_text('{"high_amount_threshold": 100}', encoding="utf8")
        if when == "document_changed":
            document[0] = "000014"

    monkeypatch.setattr(window, "inspect_controls", controls)
    monkeypatch.setattr(window, "set_control_text", edit)
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    monkeypatch.setattr(desktop.desktop_outcome, "context_business_id", lambda *_: document[0])
    if when == "before":
        settings.write_text('{"high_amount_threshold": 100}', encoding="utf8")
    out = await agent.auto_run(profile_id="demo", title_regex="Demo", goal="Save", params={"Amount": "120"})
    assert window.saved == []
    assert window.vendor == ("old" if when == "before" else "120")
    assert out.status in {"INPUT_UNVERIFIED", "PENDING_APPROVAL", "REVIEW_REQUIRED"}


async def test_late_finance_reconciles_and_emits_durable_phases(books):
    app = workflow(books, ENTRIES[1])
    books.lost.add(FIN)
    books.omit.add(FIN)
    result = await app.execute_order(ORDER)
    assert result["status"] == "UNVERIFIED"
    books.rows[FIN].append(row(FIN))
    events = []

    async def observe(kind, data):
        events.append((kind, data))

    for _ in range(2):
        events.clear()
        out = await app.execute_order(ORDER, hooks=wf.WorkflowHooks(publish_event=observe))
        assert out["status"] == "RECONCILED"
        assert events[-1][1]["action_id"] == out["action_id"]
        assert events[-1][1]["phase"] == "VERIFIED"
        if _ == 0:
            assert any(e[1]["source"] == "scout" for e in events)
        phases = api.ConsoleEventBus(runtime_dir=app.runtime_dir).snapshot_state()["data"]["operation_phases"]
        assert all(phases[a["action_id"]]["state"] == "VERIFIED" for a in result["actions"])


async def test_cancelled_standalone_finance_closes_uncertainty(books, monkeypatch):
    gw = gateway(books)
    await gw.erp_create_voucher(**ORDER)

    async def send_and_cancel(*args, **kw):
        books.attempts.append(FIN)
        raise asyncio.CancelledError

    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", send_and_cancel)
    with pytest.raises(asyncio.CancelledError):
        await gw.finance_reconcile_ledger("SIM-A", "Vendor-A", 123.40, "T01")
    phases = api.ConsoleEventBus(runtime_dir=gw.runtime_dir).snapshot_state()["data"]["operation_phases"]
    assert sorted(action["state"] for action in phases.values()) == ["UNVERIFIED", "VERIFIED"]
    assert books.attempts == [ERP, FIN]


def test_web_terminal_phase_matches_registry(site):
    result = site.trigger(payload={"total_cost": 120}).json()
    terminal = api.EVENT_BUS.history[-1]["data"]
    assert terminal["action_id"] == result["action_id"]
    assert terminal["phase"] == "UNVERIFIED"


@pytest.mark.parametrize("kind", ["erp", "desktop"])
@pytest.mark.parametrize("decision", ["REJECT", "APPROVE"])
def test_early_erp_and_desktop_decisions_require_matching_reservation(site, agent, books, monkeypatch, kind, decision):
    from apps.ops_console.backend import execution_service as svc
    from apps.ops_console.backend.routers import desktop as router

    monkeypatch.setattr(router, "DesktopAutoAgent", lambda **kw: agent)
    monkeypatch.setattr(svc, "_build_swarm_orchestrator", lambda: swarm.BeeBridgeSwarmOrchestrator(
        **books.config, db_oracle_mode=False, checkpointer=api.CHECKPOINTER, audit_ledger=api.LEDGER))
    early = []
    suspend = api.CHECKPOINTER.asuspend

    async def interrupt(**kw):
        record = await suspend(**kw)
        response = await asyncio.to_thread(site.decide, record.interrupt_id, decision=decision)
        early.append((response.status_code, api.CHECKPOINTER.get(record.interrupt_id).status))
        return record
    monkeypatch.setattr(api.CHECKPOINTER, "asuspend", interrupt)
    if kind == "erp":
        pending = site.client.post("/api/mcp/trigger",
                                   json=dict(ORDER, amount=63000, faults=[], sync_treasury=False)).json()
    else:
        pending = site.client.post("/api/desktop/auto-run", json=dict(
            profile_id="demo", title_regex="Demo", goal="Save", params={"amount": "63000"})).json()
    assert early == [(409, "PENDING")]
    assert site.decide(pending["interrupt_id"], decision="REJECT").json()["status"] == "REJECTED_BLOCKED"
    assert not agent.backend.saved and not books.attempts


@pytest.mark.parametrize("entry", ENTRIES)
async def test_erp_pending_event_observes_durable_pending(books, entry):
    app = workflow(books, entry)
    observed = []
    async def publish(event, data):
        if event == "interrupt_pending":
            row = store.inspect_operation(books.config["runtime_dir"] / "web_requests.db", erp_key())
            observed.append((row["state"], row["interrupt_id"], row["action_id"]))
    result = await app.execute_order(dict(ORDER, amount=63000), hooks=wf.WorkflowHooks(publish_event=publish))
    assert observed == [("PENDING_APPROVAL", result["interrupt_id"], result["action_id"])]


@pytest.mark.parametrize("failure", [False, True])
def test_desktop_events_have_same_ids_through_init_or_pending(site, agent, monkeypatch, failure):
    from apps.ops_console.backend.routers import desktop as router
    def construct(**kw):
        if failure:
            raise ValueError("bad window")
        return agent
    monkeypatch.setattr(router, "DesktopAutoAgent", construct)
    site.client.post("/api/desktop/auto-run", json=dict(
        profile_id="demo", title_regex="Demo", goal="Save", params={"amount": "63000"}))
    first, last = [e["data"] for e in api.EVENT_BUS.history]
    for key in ("action_id", "run_id", "root_run_id"):
        assert first[key] and first[key] == last[key]
    if not failure:
        assert site.rows()[0]["action_id"] == first["action_id"]


def test_http_replay_terminates_on_existing_action(site, books, monkeypatch):
    from apps.ops_console.backend import execution_service as svc
    monkeypatch.setattr(svc, "_build_swarm_orchestrator", lambda: swarm.BeeBridgeSwarmOrchestrator(
        **books.config, db_oracle_mode=False, checkpointer=api.CHECKPOINTER, audit_ledger=api.LEDGER))
    body = dict(ORDER, sync_treasury=False, faults=[])
    initial = site.client.post("/api/mcp/trigger", json=body).json()
    api.EVENT_BUS.history.clear()
    again = site.client.post("/api/mcp/trigger", json=body).json()
    assert again["idempotent_replay"]
    events = list(api.EVENT_BUS.history)
    assert events[-1]["event_type"] == "run_completed"
    assert events[-1]["data"]["phase"] == "VERIFIED"
    assert all(e["data"]["action_id"] == initial["action_id"] for e in events)
    assert books.attempts == [ERP] and len(site.rows("events")) == 1


def test_desktop_refused_window_keeps_event_identity(site, agent, monkeypatch):
    from apps.ops_console.backend.routers import desktop as router
    monkeypatch.setattr(router, "DesktopAutoAgent", lambda **kw: agent)
    monkeypatch.setattr(agent.backend, "matching_windows", lambda _: [], raising=False)
    result = site.client.post("/api/desktop/auto-run", json=dict(
        profile_id="demo", title_regex="Demo", goal="Save", params={"Vendor": "new"})).json()
    first, last = [e["data"] for e in api.EVENT_BUS.history]
    assert result["status"] == "WINDOW_CHANGED"
    assert first["run_id"] == last["run_id"] == result["run_id"]
    assert first["action_id"] == last["action_id"] == result["action_id"]
    assert not agent.backend.saved


@pytest.mark.parametrize("mode", ["resident", "cdp"])
@pytest.mark.parametrize("cancel", [False, True])
async def test_browser_handback_cannot_release_delayed_post(tmp_path, monkeypatch, mode, cancel):
    from types import SimpleNamespace
    from packages.openjiuwen_legacy_mcp import ui_profile_adapter as ui, tier1_compiled as tier
    from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
    from packages.swarm_agents.runtime import Run, WriteGate
    from test_web_transactions import profile

    target = profile().model_copy(update={"submit_button_selector": "#send", "write_endpoint_paths": ["/save"],
                                         "list_path": "", "reconcile_mode": "receipt_text",
                                         "receipt_selector": "#receipt"})
    target.custom_fields = target.custom_fields[:1]
    run = Run(tmp_path / "web_requests.db", mode)
    assert run.claim(store.web_key("qa-local", mode), "CREATE", "body") is None
    run.current.authorize("plan", run.deadline)
    gate = WriteGate(run.current, lambda: None)
    posts, disconnected = [], []
    receive = asyncio.Event()

    async def serve(route):
        req = route.request
        if req.method == "POST":
            posts.append(req.post_data)
            await route.fulfill(body="ok")
            receive.set()
            return
        await route.fulfill(content_type="text/html", body="""
            <form><input id="amount"><button id="send" type="button">Submit</button></form>
            <span id="receipt"></span><script>
              send.onclick = async () => {
                await fetch('/save',{method:'POST',body:new URLSearchParams({total_cost:45})});
                receipt.innerText='received';
                window.setTimeout(()=>fetch('/save',{method:'POST',body:new URLSearchParams({total_cost:45})}), 2200);
              };
            </script>""")

    async with tier.managed_playwright_browser(headless=True) as (browser, context, original):
        await context.route("**/*", serve)
        await original.goto(target.base_url + "/input")
        await original.evaluate("window.keep = 'original'")

        async def resident(**kw):
            return context

        async def attach(*a, **kw):
            return browser

        async def stop():
            disconnected.append(len(context.pages))

        async def start():
            return SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=attach), stop=stop)

        monkeypatch.setattr(tier, "_ensure_resident_context_locked", resident)
        monkeypatch.setattr(tier, "async_playwright", lambda: SimpleNamespace(start=start))
        task = asyncio.create_task(ui.execute_profile_order_with_twin(
            target, {"total_cost": 45, "idempotency_key": mode}, vault=CredentialVault(master_key="test-runtime-owned-2026"),
            skills_root=tmp_path, capture_screenshots=False, browser_mode=mode, check_write=gate,
        ))
        await asyncio.wait_for(receive.wait(), timeout=12)
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await task
        await asyncio.sleep(2.5)
        assert posts == ["total_cost=45"]
        assert context.pages == [original] and await original.evaluate("window.keep") == "original"
        assert disconnected == ([1] if mode == "cdp" else [])


async def test_controlled_tab_requires_distinct_new_page(tmp_path, monkeypatch):
    from packages.openjiuwen_legacy_mcp import tier1_compiled as tier, ui_profile_adapter as ui
    from packages.swarm_agents.runtime import Run, WriteGate
    from test_web_transactions import profile

    target = profile().model_copy(update={"submit_button_selector": "#send", "write_endpoint_paths": ["/save"],
                                         "list_path": "", "reconcile_mode": "none"})
    target.custom_fields = target.custom_fields[:1]
    run = Run(tmp_path / "web_requests.db", "borrowed")
    assert run.claim(store.web_key("qa-local", "borrowed"), "CREATE", "body") is None
    run.current.authorize("plan", run.deadline)
    gate = WriteGate(run.current, lambda: None)
    visits = []

    async def serve(route):
        visits.append(route.request.url)
        await route.fulfill(content_type="text/html", body='<input id="amount"><button id="send">Submit</button>')

    async with tier.managed_playwright_browser(headless=True) as (_, context, original):
        await context.route("**/*", serve)
        async def resident(**kw):
            return context
        async def failed_new_page():
            return original
        monkeypatch.setattr(tier, "_ensure_resident_context_locked", resident)
        monkeypatch.setattr(context, "new_page", failed_new_page)
        with pytest.raises(PermissionError):
            await ui.execute_profile_order_with_twin(
                target, {"total_cost": 45, "idempotency_key": "borrowed"}, vault=None, skills_root=tmp_path,
                browser_mode="resident", check_write=gate, capture_screenshots=False)
        assert run.current.phase == "AUTHORIZED" and not visits and not original.is_closed()
        async with tier.managed_playwright_browser(browser_mode="resident") as (_, _, page):
            assert page is original
        assert not original.is_closed()


@pytest.mark.parametrize("wrapper", ["manager", "managed"])
@pytest.mark.parametrize("fault", ["none", "close", "both"])
async def test_owned_page_retirement_disconnects_after_neutralizing_late_sends(monkeypatch, wrapper, fault):
    from types import SimpleNamespace
    from packages.openjiuwen_legacy_mcp import tier1_compiled as tier

    user_tab = object()
    context = SimpleNamespace(pages=[user_tab])
    disconnects = []
    slots = asyncio.BoundedSemaphore(1)
    active = tier.get_active_browser_count()

    async def new_page():
        owned = SimpleNamespace(context=context, url="about:blank", is_closed=lambda: owned not in context.pages)
        async def close(*, run_before_unload):
            assert not run_before_unload
            if fault != "none":
                raise RuntimeError("close failed")
            context.pages.remove(owned)

        async def goto(url, **kwargs):
            owned.url = url

        owned.close, owned.goto = close, goto
        context.pages.append(owned)
        return owned

    async def attach(*args, **kwargs):
        return SimpleNamespace(contexts=[context])

    async def stop():
        disconnects.append([p.url for p in context.pages if p is not user_tab])

    async def start():
        return SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=attach), stop=stop)

    context.new_page = new_page
    monkeypatch.setattr(tier, "async_playwright", lambda: SimpleNamespace(start=start))
    monkeypatch.setattr(tier, "get_browser_semaphore", lambda kind: slots)
    factory = tier.BrowserSessionManager if wrapper == "manager" else tier.managed_playwright_browser

    async def execute():
        async with factory(browser_mode="cdp", action_page=True) as session:
            page = session if wrapper == "manager" else session[2]
            page.url = "https://example.invalid/queued-submit"
            if fault == "both":
                raise ValueError("execution failed")

    if fault == "none":
        await execute()
    else:
        with pytest.raises(ValueError if fault == "both" else RuntimeError,
                           match="execution failed" if fault == "both" else "close failed"):
            await execute()
    assert disconnects == ([[]] if fault == "none" else [["about:blank"]])
    assert user_tab in context.pages and not slots.locked() and tier.get_active_browser_count() == active
