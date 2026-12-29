"""Audit assertions against isolated ledgers, simulated targets and the real HTTP boundary."""
import json
from types import SimpleNamespace

import pytest

from apps.ops_console.backend import api, execution_service as svc
from packages.openjiuwen_legacy_mcp import workflow_engine as wf
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopTaskRunner
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle, DesktopAppProfile
from packages.swarm_agents import swarmflow_entry as swarm
from test_desktop_hold import Window
from test_order_evidence import ERP, ORDER, ROW, Read, books as books
from test_web_transactions import site as site

GOOD = dict(status="VERIFIED_READY_FOR_APPROVAL", passed_count=3, total_count=3, outbound_prod_calls=0)


def test_no_implied_twin_success():
    from packages.openjiuwen_legacy_mcp.audit_facts import twin_state

    assert twin_state(None) == "NOT_RUN"
    assert twin_state(GOOD) == "VERIFIED"
    for change in (dict(outbound_prod_calls=1), dict(passed_count=2), dict(total_count=4),
                   dict(status="REJECTED"), dict(outbound_prod_calls=False), dict(total_count=3.0)):
        assert twin_state(dict(GOOD, **change)) == "FAILED"


def test_legacy_digests_survive_new_append(tmp_path):
    # Literal 4.1 fixture, signed before evidence_v2 was introduced.
    old = dict(tool_name="erp.create_voucher", tier_used="Tier1_Compiled", twin_verified=False,
               reconciliation_rate=None, before_after_screenshots_sha256=[], dom_diff=[],
               approver_signature="auto_policy_allow")
    first = dict(old, run_id="sim-chain-1", idempotency_key="SIM-1", created_at="2026-12-23T01:00:01+00:00",
                 prev_bundle_sha256="GENESIS",
                 bundle_sha256="sha256:6d45765d0c561ecdb3f7a903e8d5740d3caad16e09e1913f5f9212626b1bb745")
    second = dict(old, run_id="sim-chain-2", idempotency_key="SIM-2", created_at="2026-12-23T01:00:02+00:00",
                  prev_bundle_sha256=first["bundle_sha256"], outcome="UNVERIFIED",
                  bundle_sha256="sha256:ed87371c4b147741145082fe14d04c232e2eb696c781cc7b9686850cf4ef4a91")
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps([first, second]), encoding="utf8")
    ledger = AuditLedger(path)
    assert ledger.verify_audit_chain()
    ledger.append(AuditBundle(**old, run_id="R3", idempotency_key="K3", outcome="UNVERIFIED",
                              evidence_v2={"twin_state": "NOT_RUN"}))
    assert ledger.verify_audit_chain()
    records = json.loads(path.read_text(encoding="utf8"))
    assert records[:2] == [first, second] and records[2]["prev_bundle_sha256"] == second["bundle_sha256"]
    assert records[2]["evidence_v2"]["twin_state"] == "NOT_RUN"
    records[2]["evidence_v2"]["twin_state"] = "VERIFIED"
    path.write_text(json.dumps(records), encoding="utf8")
    assert not ledger.verify_audit_chain()


@pytest.mark.parametrize("entry", [wf.BeeBridgeWorkflowEngine, swarm.BeeBridgeSwarmOrchestrator])
async def test_hot_path_has_ledger_proof_but_no_twin(books, entry):
    engine = entry(**books.config)
    out = await engine.execute_order(ORDER, sync_treasury=False)
    bundle, = engine.audit_ledger.list_bundles()
    assert not bundle.twin_verified
    assert (out["business_state"], out["twin_state"], out["audit_status"]) == ("VERIFIED", "NOT_RUN", "SEALED")
    assert out["evidence_v2"] == bundle.evidence_v2
    assert bundle.evidence_v2["evidence_refs"]["erp"] == ["7"]
    assert bundle.evidence_v2["action_id"] and bundle.evidence_v2["scope"]["run_id"] == out["run_id"]


@pytest.mark.parametrize("change,state", [
    (None, "NOT_RUN"), ({}, "FAILED"), (dict(outbound_prod_calls=1), "FAILED"),
    (dict(run_id="other"), "FAILED"), (dict(profile_id="other"), "FAILED"),
    (dict(skill_version="other"), "FAILED"), (dict(candidate_sha256="other"), "FAILED"),
    (dict(app_type="desktop"), "FAILED"), (dict(passed_count=3), "VERIFIED"),
])
async def test_heal_is_not_proof_and_twin_is_independent_of_bad_posting(books, change, state):
    engine = wf.BeeBridgeWorkflowEngine(**books.config)
    skill = engine.load_active_skill()
    report = {}
    if change:
        from packages.openjiuwen_legacy_mcp.audit_facts import bind_report
        report = bind_report(GOOD, "R", "dolibarr-erp-sync", skill)
        report.update(change)
    elif change == {}:
        report = GOOD
    heal = wf.TwinHealOutcome(skill, twin_passed="3/3", verification_report=report)
    books.before[ERP] = Read(dict(ROW, vendor="wrong"))
    flow = wf.OrderSettlement(engine, "R", "erp.create_voucher", ORDER, skill, None, False,
                              "allow", {}, heal, wf.WorkflowHooks())
    result = await flow.run()
    bundle, = engine.audit_ledger.list_bundles()
    assert bundle.twin_verified is (state == "VERIFIED")
    assert result["status"] == bundle.outcome == "REVIEW_REQUIRED"
    assert result["twin_state"] == state and result["business_state"] == "REVIEW_REQUIRED"
    assert bundle.evidence_v2["reason"] == result["reason"]


def test_receipt_stays_compatible_without_learning_or_verified_credit(site):
    site.profile.reconcile_mode = "receipt_text"
    site.evidence = {"reconcile_checks": dict(mode="receipt_text", receipt_visible=True, submitted=True)}
    out = site.trigger(payload={"total_cost": 1}).json()
    assert out["status"] == "POSTED"
    replay = site.trigger(payload={"total_cost": 1}).json()
    for row in (out, site.rows()[0], replay):
        assert (row["business_state"], row["evidence_level"]) == ("UNVERIFIED", "RECEIPT_ONLY")
        assert (row["audit_status"], row["twin_state"]) == ("SEALED", "NOT_RUN")
        assert row["reconciliation_rate"] is None
    assert len(site.writes) == 1 and not api.MEMORY_STORE.list_all()
    assert api.EVENT_BUS.zero_token_hits_count == 0


def test_failed_posting_preserves_current_three_of_three_in_history(site, monkeypatch):
    def fake_result(prof, skill, run_id):
        from packages.openjiuwen_legacy_mcp.audit_facts import bind_report
        return bind_report(GOOD, run_id, prof.profile_id, skill)

    async def failed(prof, data, *, skill, run_id, **kwargs):
        return dict(status="FAILED", skill_version=skill.version, skill=skill, run_id=run_id, healed=True,
                    twin_passed="3/3", verification_report=fake_result(prof, skill, run_id),
                    reconciliation_rate=0.0, outbound_prod_calls=0, token_used=1, prompt_tokens=1,
                    completion_tokens=0, latency_ms=1, model_name="fixture", reason="Rejected")

    monkeypatch.setattr(svc, "execute_profile_order_with_twin", failed)
    result = site.trigger(payload={"total_cost": 10}).json()
    for row in (result, site.rows()[0]):
        assert (row["business_state"], row["twin_state"], row["audit_status"]) == ("FAILED", "VERIFIED", "SEALED")
    assert api.LEDGER.list_bundles()[0].twin_verified


def block_ledger(ledger):
    # Real append to an unavailable ledger target, no fake append or fake recovery.
    path = ledger.ledger_path
    original = path.read_bytes()
    path.unlink()
    path.mkdir()
    return original


def restore_ledger(path, original):
    path.rmdir()
    path.write_bytes(original)


@pytest.mark.parametrize("entry", [wf.BeeBridgeWorkflowEngine, swarm.BeeBridgeSwarmOrchestrator])
async def test_real_ledger_fault_freezes_restart_and_only_evidence_is_recovered(books, entry, monkeypatch):
    runner = entry(**books.config)
    ledger = runner.audit_ledger
    path = ledger.ledger_path
    original = []
    submit = wf.Tier1CompiledExecutor.execute

    async def submit_then_break(*args, **kwargs):
        result = await submit(*args, **kwargs)
        original.append(block_ledger(ledger))
        return result

    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", submit_then_break)
    result = await runner.execute_order(ORDER, sync_treasury=False)
    assert (result["status"], result["audit_status"], result["audit_sha256"]) == ("POSTED", "PENDING", "")
    assert not runner.memory_store.list_all()
    restore_ledger(path, original[0])
    restarted = entry(**books.config)
    frozen = await restarted.execute_order(dict(ORDER, idempotency_key="another"))
    assert frozen["status"] == "REVIEW_REQUIRED" and frozen["audit_status"] == "PENDING"
    pending = restarted.audit_ledger
    assert pending.verify_audit_chain() and not pending.list_bundles()
    assert pending.recover_pending() == 1
    assert not pending.writes_frozen() and pending.recover_pending() == 0
    recovered, = pending.list_bundles()
    assert recovered.outcome == "POSTED" and recovered.evidence_v2 == result["evidence_v2"]
    assert pending.verify_audit_chain() and books.writes == [ERP] and not books.voids


def test_http_freeze_covers_other_keys_and_history_resolves_on_recovery(site, monkeypatch):
    write = svc.execute_profile_order_with_twin
    original = []

    async def fail(*args, **kwargs):
        result = await write(*args, **kwargs)
        original.append(block_ledger(api.LEDGER))
        return result

    monkeypatch.setattr(svc, "execute_profile_order_with_twin", fail)
    result = site.trigger(payload={"total_cost": 1}).json()
    assert result["status"] == "POSTED" and result["audit_status"] == "PENDING"
    assert site.rows()[0]["audit_status"] == "PENDING"
    path = api.LEDGER.ledger_path
    restore_ledger(path, original[0])
    api.LEDGER = AuditLedger(path)
    assert site.trigger(idempotency_key="T2", payload={"total_cost": 1}).status_code == 409
    assert api.LEDGER.recover_pending() == 1
    for row in (site.rows()[0], site.trigger(payload={"total_cost": 1}).json()):
        assert row["audit_status"] == "SEALED" and row["audit_sha256"] == api.LEDGER.list_bundles()[0].bundle_sha256
    assert len(site.writes) == 1


async def test_rail_ignores_success_flags_from_tool_inputs(tmp_path):
    from packages.openjiuwen_legacy_mcp.rail import BeeBridgeLegacyMCPRail

    ledger = AuditLedger(tmp_path / "audit.json")
    rail = BeeBridgeLegacyMCPRail(audit_ledger=ledger, checkpointer=SimpleNamespace())
    ctx = SimpleNamespace(inputs={"tool_name": "erp.create_voucher",
                                 "arguments": dict(reconciliation_rate=1.0, twin_verified=True)}, extra={})
    await rail.after_tool_call(ctx)
    entry, = ledger.list_bundles()
    assert not entry.twin_verified and entry.reconciliation_rate is None
    assert entry.evidence_v2["business_state"] == "UNVERIFIED"
    assert not rail.memory_store.list_all()


async def test_desktop_hot_click_is_not_ledger_or_web_twin(tmp_path, monkeypatch):
    from packages.openjiuwen_legacy_mcp import desktop_auto_agent as desktop

    backend = Window()
    backend.read_control_text = lambda *_: ""
    runner = DesktopTaskRunner(backend, skills_root=tmp_path / "skills")
    profile = DesktopAppProfile(profile_id="qa", display_name="Demo", window_title_regex="Demo",
                                controls=[dict(field_key="submit", action="click", control_name="Save")])
    blocked = await runner.execute_task(profile, {})
    assert blocked.status == "REVIEW_REQUIRED" and not backend.saved
    blocked = await runner.execute_task(profile, {"business_ref": "00027"})
    assert blocked.status == "REVIEW_REQUIRED" and not backend.saved
    assert not runner.audit_ledger.list_bundles()
    monkeypatch.setattr(desktop, "extract_ocr_words_from_png", lambda _: [])
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    controlled = desktop.DesktopAutoAgent(backend=backend, audit_ledger=runner.audit_ledger)
    result = await controlled.auto_run(title_regex="Demo", profile_id="qa", goal="Save", params={"business_ref": "00027"})
    entry, = runner.audit_ledger.list_bundles()
    assert entry.idempotency_key == "DSK-" + result.run_id
    assert entry.evidence_v2["evidence_refs"]["business_id"] == result.business_id == "00027"
    assert backend.saved == [("click", "old")]
    assert not entry.twin_verified and entry.reconciliation_rate is None
    assert result.audit["twin_state"] == "NOT_RUN" and result.status == "UNVERIFIED"


async def test_lost_append_ack_restarts_without_duplication(books, monkeypatch):
    runner = wf.BeeBridgeWorkflowEngine(**books.config)
    ledger = runner.audit_ledger
    original = ledger.append

    def lost(bundle):
        original(bundle)
        raise OSError("append acknowledgement lost")

    monkeypatch.setattr(ledger, "append", lost)
    result = await runner.execute_order(ORDER, sync_treasury=False)
    assert (result["status"], result["audit_status"], result["audit_sha256"]) == ("POSTED", "PENDING", "")
    restart = AuditLedger(ledger.ledger_path)
    assert restart.writes_frozen() and restart.verify_audit_chain()
    before = ledger.ledger_path.read_bytes()
    assert restart.recover_pending() == 1 and restart.recover_pending() == 0
    assert ledger.ledger_path.read_bytes() == before
    assert len(restart.list_bundles()) == 1 and books.writes == [ERP]


async def test_freeze_even_between_treasury_approval_and_dispatch(books):
    runner = wf.BeeBridgeWorkflowEngine(**books.config)
    fault = []

    async def freeze(event, data):
        if data.get("event") == "SYNC_TREASURY":
            fault.append(block_ledger(runner.audit_ledger))

    out = await runner.execute_order(ORDER, hooks=wf.WorkflowHooks(publish_event=freeze))
    assert out["status"] == "REVIEW_REQUIRED" and books.writes == [ERP]
    assert out["audit_status"] == "PENDING" and len(fault) == 1


async def test_frozen_desktop_blocks_before_any_edit(tmp_path):
    from packages.openjiuwen_legacy_mcp.desktop_auto_agent import DesktopAutoAgent

    backend = Window()
    ledger = AuditLedger(tmp_path / "audit.json")
    block_ledger(ledger)
    agent = DesktopAutoAgent(backend=backend, audit_ledger=ledger, skills_root=tmp_path / "skills")
    with pytest.raises(PermissionError):
        await agent.auto_run(title_regex="Demo", goal="Save", params={"Vendor": "new"})
    assert backend.vendor == "old" and not backend.saved


async def test_queue_failure_keeps_business_verdict_and_freezes_restart(books, monkeypatch):
    runner = wf.BeeBridgeWorkflowEngine(**books.config)
    ledger = runner.audit_ledger
    submit = wf.Tier1CompiledExecutor.execute

    async def submit_then_break(*args, **kwargs):
        result = await submit(*args, **kwargs)
        def broken():
            raise OSError("queue offline")
        monkeypatch.setattr(ledger, "_queue", broken)
        return result

    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", submit_then_break)
    out = await runner.execute_order(ORDER, sync_treasury=False)
    assert out["status"] == "POSTED" and out["audit_status"] == "PENDING"
    restart = AuditLedger(ledger.ledger_path)
    assert restart.writes_frozen() and restart.recover_pending() == 1
    assert not restart.writes_frozen() and restart.list_bundles()[0].outcome == "POSTED"
    assert books.writes == [ERP]


@pytest.mark.parametrize("raw", ["", "[]", "{}", "null", "[[1]]", "[[null,null,null]]"])
def test_corrupt_fallback_cannot_clear_freeze(tmp_path, raw):
    ledger = AuditLedger(tmp_path / "ledger.json")
    ledger.fallback_path.write_text(raw, encoding="utf8")
    with pytest.raises(ValueError):
        ledger.recover_pending()
    assert ledger.fallback_path.read_text(encoding="utf8") == raw
    assert ledger.writes_frozen() and ledger.list_bundles() == []


def test_later_hot_run_cannot_inherit_same_app_twin():
    bus = api.ConsoleEventBus(redis_url="")
    bus._update_state("twin_healed", dict(profile_id="A", app_type="web", run_id="1",
                                         verification_report=GOOD))
    bus._update_state("run_started", dict(profile_id="A", app_type="web", run_id="2"))
    assert not bus.twin_verification_for("A", "web")


def test_mismatched_legacy_flag_cannot_override_v2(tmp_path):
    ledger = AuditLedger(tmp_path / "ledger.json")
    ledger.seal(AuditBundle(run_id="r", idempotency_key="k", tool_name="demo", tier_used="T",
                            reconciliation_rate=None, twin_verified=True,
                            evidence_v2={"action_id":"a", "twin_state":"NOT_RUN"}))
    assert not ledger.list_bundles()[0].twin_verified


@pytest.fixture
def cli_desktop(site, tmp_path, monkeypatch):
    from packages.openjiuwen_legacy_mcp import cli, desktop_auto_agent as desktop
    from packages.openjiuwen_legacy_mcp.config import get_settings

    monkeypatch.setattr(get_settings(), "repo_root", tmp_path)
    monkeypatch.chdir(tmp_path)
    runtime = tmp_path / "apps" / "ops_console" / "backend" / ".runtime"
    monkeypatch.setattr(api, "LEDGER", AuditLedger(runtime / "audit_ledger.json"))
    old = tmp_path / "packages" / "swarm_agents"
    old.mkdir(parents=True)
    for name in ("desktop_auto_audit.json", "systemview_audit_ledger.json"):
        (old / name).write_bytes(b"[ ]")

    window = Window()
    monkeypatch.setattr(desktop, "Win32DesktopBackend", lambda **_: window)
    monkeypatch.setattr(desktop, "extract_ocr_words_from_png", lambda _: [])
    monkeypatch.setattr(desktop.DesktopAutoAgent, "_window_pid", lambda *_: 0)
    monkeypatch.setattr(desktop.DesktopAutoAgent, "_visible_windows_for_pid", lambda *_: [])
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))

    # Keep both real SystemView command bodies. A nonexistent executable is a
    # tripwire after their ledger gate. Do not access a native window or process.
    def offline_controller(self, *, audit_ledger=None):
        self.audit_ledger = audit_ledger or AuditLedger(old / "systemview_audit_ledger.json")
        self._user32 = SimpleNamespace(GetCursorPos=lambda _: True, GetForegroundWindow=lambda: 1)

    monkeypatch.setattr(cli.SystemViewController, "__init__", offline_controller)
    return cli, window, old


@pytest.mark.parametrize("args", [
    ["desktop-auto", "--title-regex", "Demo", "--goal", "Save"],
    ["systemview-run", "--exe", "missing.exe"],
    ["systemview-build", "--exe", "missing.exe"],
])
def test_pending_http_evidence_freezes_desktop_cli(site, cli_desktop, args, monkeypatch):
    cli, window, old = cli_desktop
    write = svc.execute_profile_order_with_twin
    backup = []

    async def submit(*a, **kw):
        result = await write(*a, **kw)
        backup.append(block_ledger(api.LEDGER))
        return result

    monkeypatch.setattr(svc, "execute_profile_order_with_twin", submit)
    assert site.trigger(payload={"total_cost": 1}).json()["audit_status"] == "PENDING"
    restore_ledger(api.LEDGER.ledger_path, backup[0])
    with pytest.raises(PermissionError, match="Audit recovery"):
        cli.main(args)
    assert not window.saved
    assert api.LEDGER.recover_pending() == 1
    assert all(p.read_bytes() == b"[ ]" for p in old.glob("*.json"))


def test_pending_desktop_cli_freezes_http_and_mcp(site, cli_desktop, monkeypatch):
    from packages.openjiuwen_legacy_mcp.mcp_server import BeeBridgeMCPGateway

    cli, window, old = cli_desktop
    backup = []
    click = window.click_relative

    def save(*a):
        click(*a)
        backup.append(block_ledger(api.LEDGER))

    monkeypatch.setattr(window, "click_relative", save)
    assert cli.main(["desktop-auto", "--title-regex", "Demo", "--goal", "Save",
                     "--profile-id", "demo", "--params", '{"business_ref":"00028"}']) == 0
    restore_ledger(api.LEDGER.ledger_path, backup[0])
    assert site.trigger(payload={"total_cost": 1}).status_code == 409
    assert not site.writes
    gateway = BeeBridgeMCPGateway(redis_url="", erp_url=ERP, treasury_url="https://treasury.invalid")
    assert gateway.audit_ledger.writes_frozen() and gateway.audit_ledger.recover_pending() == 1
    assert not api.LEDGER.writes_frozen() and api.LEDGER.verify_audit_chain()
    assert api.LEDGER.list_bundles()[0].evidence_v2["scope"]["app_type"] == "desktop"
    assert window.saved == [("click", "old")]
    assert all(p.read_bytes() == b"[ ]" for p in old.glob("*.json"))


@pytest.mark.parametrize("damage", ["empty", "wrong_schema"])
def test_existing_damaged_sqlite_queue_cannot_be_reinitialized(tmp_path, damage):
    import sqlite3
    from contextlib import closing

    ledger = AuditLedger(tmp_path / "audit.json")
    if damage == "empty":
        ledger.queue_path.write_bytes(b"")
    else:
        with closing(sqlite3.connect(ledger.queue_path)) as db:
            db.execute("CREATE TABLE unrelated (k TEXT)")
    before = ledger.queue_path.read_bytes()
    assert ledger.writes_frozen()
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        ledger.recover_pending()
    assert ledger.queue_path.read_bytes() == before


def test_interleaved_emergency_writers_preserve_both_actions(tmp_path, monkeypatch):
    from packages.openjiuwen_legacy_mcp import audit_ledger

    ledger = AuditLedger(tmp_path / "audit.json")
    other = AuditLedger(ledger.ledger_path)

    def broken():
        raise OSError("SQLite unavailable")

    def item(key):
        return AuditBundle(run_id=key, idempotency_key=key, tool_name="qa", tier_used="T",
                           twin_verified=False, reconciliation_rate=None,
                           evidence_v2={"action_id": key, "twin_state": "NOT_RUN"})

    write = audit_ledger.atomic_write_json

    def interleave(path, data):
        # The first writer has prepared its snapshot, but has not replaced the file yet.
        monkeypatch.setattr(audit_ledger, "atomic_write_json", write)
        other.seal(item("second"))
        write(path, data)

    monkeypatch.setattr(ledger, "_queue", broken)
    monkeypatch.setattr(other, "_queue", broken)
    monkeypatch.setattr(audit_ledger, "atomic_write_json", interleave)
    ledger.seal(item("first"))
    restart = AuditLedger(ledger.ledger_path)
    assert restart.writes_frozen()
    assert restart.recover_pending() == 2 and restart.recover_pending() == 0
    assert {b.run_id for b in restart.list_bundles()} == {"first", "second"}
    assert restart.verify_audit_chain() and not restart.writes_frozen()


async def test_recovered_mcp_cache_reads_signature_without_replay(books, monkeypatch):
    from packages.openjiuwen_legacy_mcp.mcp_server import BeeBridgeMCPGateway

    gateway = BeeBridgeMCPGateway(**{k: v for k, v in books.config.items() if k != "db_oracle_mode"})
    gateway.engine.db_oracle_mode = False
    ledger = gateway.audit_ledger
    submit = wf.Tier1CompiledExecutor.execute
    backup = []

    async def save(*args, **kwargs):
        result = await submit(*args, **kwargs)
        backup.append(block_ledger(ledger))
        return result

    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", save)
    first = await gateway.erp_create_voucher(**ORDER)
    assert first["status"] == "POSTED" and first["audit_status"] == "PENDING"
    restore_ledger(ledger.ledger_path, backup[0])
    blocked = await gateway.erp_create_voucher(**dict(ORDER, idempotency_key="other"))
    assert AuditLedger(ledger.ledger_path).recover_pending() == 1
    cached = await gateway.erp_create_voucher(**ORDER)
    assert cached["idempotent_replay"] and cached["audit_status"] == "SEALED"
    assert cached["audit_sha256"] == ledger.list_bundles()[0].bundle_sha256 and books.writes == [ERP]
    assert blocked.get("audit_blocked") and not blocked.get("evidence_v2")
    _pending_item(ledger, monkeypatch, "B")
    again = await gateway.erp_create_voucher(**ORDER)
    assert ledger.writes_frozen() and again["audit_status"] == "SEALED"
    assert again["audit_sha256"] == cached["audit_sha256"] and books.writes == [ERP]


def test_late_heal_does_not_replace_newer_hot_run():
    bus = api.ConsoleEventBus(redis_url="")
    same = dict(profile_id="qa", app_type="web")
    bus._update_state("run_started", dict(same, run_id="old"))
    bus._update_state("run_started", dict(same, run_id="new"))
    bus._update_state("twin_healed", dict(same, run_id="old", verification_report=GOOD))
    bus._update_state("run_completed", dict(same, run_id="new", status="POSTED", twin_state="NOT_RUN"))
    assert not bus.twin_verification_for("qa", "web")
    bus._update_state("run_started", dict(same, run_id="latest"))
    bus._update_state("twin_healed", dict(same, run_id="latest", verification_report=GOOD))
    bus._update_state("run_completed", dict(same, run_id="old", verification_report=GOOD))
    assert bus.twin_verification_for("qa", "web")["run_id"] == "latest"


@pytest.mark.parametrize("canvas", [False, True])
async def test_freeze_after_selector_resolution_prevents_submit(tmp_path, monkeypatch, canvas):
    from packages.openjiuwen_legacy_mcp import tier1_compiled as tier
    from packages.openjiuwen_legacy_mcp.schemas import SOPStep

    ledger = AuditLedger(tmp_path / "audit.json")
    executor = tier.Tier1CompiledExecutor(vault=None, check_write=ledger.check_write)
    clicks = []

    class Target:
        def locator(self, *_):
            return SimpleNamespace(first=self, count=self.count)

        async def count(self):
            block_ledger(ledger)
            return 1

        async def click(self, *args, **kwargs):
            clicks.append("submit")

        async def scroll_into_view_if_needed(self, **kwargs):
            return None

        async def bounding_box(self):
            return dict(x=0, y=0, width=100, height=40)

    async def candidates(_):
        return []

    monkeypatch.setattr(tier, "extract_candidates_from_page", candidates)
    target = Target()
    page = SimpleNamespace(frames=[target], mouse=target)
    step = SOPStep(step_id=1, action="click_canvas" if canvas else "click", intent="submit", selector="#save")
    with pytest.raises(PermissionError, match="Audit recovery"):
        await executor._dispatch_step(page, step, {}, None)
    assert not clicks and ledger.writes_frozen()


@pytest.mark.parametrize("expense", [False, True])
async def test_freeze_during_void_detail_prevents_final_click(tmp_path, monkeypatch, expense):
    from contextlib import asynccontextmanager
    from packages.openjiuwen_legacy_mcp import dolibarr_adapter, tier1_compiled, ui_profile_adapter
    from packages.twin_sandbox.profiles import load_target_profile

    ledger = AuditLedger(tmp_path / "audit.json")
    clicks = []

    class Target:
        async def goto(self, url, **kwargs):
            self.url = url
            return SimpleNamespace(ok=True, url=url, request=SimpleNamespace(redirected_from=None))

        def locator(self, selector):
            self.selector = selector
            self.first = self
            return self

        async def count(self):
            return 1

        async def is_visible(self):
            return True

        async def wait_for_load_state(self, *_):
            return None

        async def wait_for(self, **kwargs):
            return None

        async def click(self, **kwargs):
            clicks.append(self.selector)
            if not expense:
                self.url += "&action=edit"

        async def evaluate(self, script, binding=None, **kwargs):
            if not expense:
                assert binding["edit"] == self.url and binding["id"] == "7"
                assert binding["save"] is False, "Save reached after the ledger froze"
                block_ledger(ledger)
                return True
            if expense and "ticketNo" in script:
                return dict(key="O1", ticket="O1", status="POSTED", visible="POSTED",
                            vendor="A", amount="123.40", tax="T")
            block_ledger(ledger)
            return dict(ids=["7"], method="post", url=self.url, action=ERP + "/expense/void", target="")

        @asynccontextmanager
        async def expect_navigation(self, **kwargs):
            yield None

    @asynccontextmanager
    async def browser(**kwargs):
        page = Target()
        yield (None, None, page) if expense else page

    async def card(*args):
        return ROW

    async def login(*args):
        return None

    monkeypatch.setattr(tier1_compiled, "BrowserSessionManager", browser)
    monkeypatch.setattr(dolibarr_adapter, "parse_dolibarr_card_from_page", card)
    monkeypatch.setattr(ui_profile_adapter, "managed_playwright_browser", browser)
    monkeypatch.setattr(ui_profile_adapter, "login_profile_page", login)
    kwargs = dict(rowid="7", expected=ORDER, vault=None, secret_handle=None, check_write=ledger.check_write)
    with pytest.raises(PermissionError, match="Audit recovery"):
        if expense:
            await ui_profile_adapter.void_profile_record_via_ui(
                load_target_profile("legacy-expense-portal"), ERP, "O1",
                detail_url=ERP + "/expense/detail.html?id=7", **kwargs)
        else:
            await dolibarr_adapter.void_dolibarr_record_via_ui(ERP, "O1", **kwargs)
    assert ledger.writes_frozen()
    assert clicks == [] if expense else len(clicks) == 1 and "edit" in clicks[0]


def _pending_item(ledger, monkeypatch, key):
    from packages.openjiuwen_legacy_mcp.audit_facts import projection

    append = ledger.append

    def lost_ack(bundle):
        append(bundle)
        raise OSError("ack unavailable")

    with monkeypatch.context() as m:
        m.setattr(ledger, "append", lost_ack)
        pending = ledger.seal(AuditBundle(
            run_id=key, idempotency_key=key, tool_name="qa", tier_used="T",
            twin_verified=False, reconciliation_rate=None,
            evidence_v2={"action_id": key, "twin_state": "NOT_RUN"},
        ))
    return {"run_id": key, **projection(pending)}


def test_unreadable_directory_cannot_hide_emergency_queue(tmp_path, monkeypatch):
    import os
    from pathlib import Path

    ledger = AuditLedger(tmp_path / "audit.json")
    assert not ledger.writes_frozen()

    def unavailable(*args, **kwargs):
        raise PermissionError("queue unavailable")

    with monkeypatch.context() as m:
        m.setattr(ledger, "_queue", unavailable)
        ledger.seal(AuditBundle(run_id="R", idempotency_key="K", tool_name="qa", tier_used="T",
                                twin_verified=False, reconciliation_rate=None,
                                evidence_v2={"action_id":"R", "twin_state":"NOT_RUN"}))
    assert ledger.writes_frozen()

    def fail_scan(scan):
        def checked(path="."):
            if not isinstance(path, int) and Path(path) == tmp_path:
                raise PermissionError("enumeration denied")
            return scan(path)
        return checked

    with monkeypatch.context() as m:
        for name in ("scandir", "listdir"):
            m.setattr(os, name, fail_scan(getattr(os, name)))
        assert ledger.verify_audit_chain() and ledger.writes_frozen()
        with pytest.raises(PermissionError):
            ledger.recover_pending()
    assert ledger.recover_pending() == 1 and not ledger.writes_frozen()


def test_history_resolves_only_acknowledged_actions_despite_other_pending(site, monkeypatch):
    ledger = api.LEDGER
    svc.append_run_history(_pending_item(ledger, monkeypatch, "A"))
    assert site.rows()[0]["audit_status"] == "PENDING"
    assert ledger.recover_pending() == 1
    assert site.rows()[0]["audit_status"] == "SEALED"
    svc.append_run_history(_pending_item(ledger, monkeypatch, "B"))
    assert ledger.writes_frozen()
    rows = {r["run_id"]: r for r in site.rows()}
    assert rows["A"]["audit_status"] == "SEALED"
    assert rows["A"]["audit_sha256"] == ledger.list_bundles()[0].bundle_sha256
    assert rows["B"]["audit_status"] == "PENDING" and not rows["B"]["audit_sha256"]
    assert ledger.recover_pending() == 1 and len(ledger.list_bundles()) == 2


@pytest.mark.parametrize("damage", ["chain", "queue", "emergency"])
def test_damaged_state_prevents_projection(tmp_path, monkeypatch, damage):
    import sqlite3
    from contextlib import closing

    ledger = AuditLedger(tmp_path / "audit.json")
    first = _pending_item(ledger, monkeypatch, "A")
    assert ledger.recover_pending() == 1
    second = _pending_item(ledger, monkeypatch, "B")
    if damage == "chain":
        ledger.ledger_path.write_text("[", encoding="utf8")
    elif damage == "queue":
        with closing(sqlite3.connect(ledger.queue_path)) as db, db:
            db.execute("UPDATE pending SET digest='broken'")
    else:
        ledger.fallback_path.write_text("[]", encoding="utf8")
    ledger.resolve_pending([first, second])
    assert all(row["audit_status"] == "PENDING" and not row["audit_sha256"] for row in [first, second])
    assert ledger.writes_frozen()
