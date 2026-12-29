"""Candidate trials through the production routes and SQLite permits, with synthetic targets."""
import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from apps.ops_console.backend import api, execution_service as svc
from packages.openjiuwen_legacy_mcp import intent, operation_store as store, ui_profile_adapter as ui
from packages.openjiuwen_legacy_mcp.tier2_multimodal import PlanPatch
from packages.swarm_agents.runtime import guarded_adapter
from packages.twin_sandbox.twin_runner import VerificationReport
from test_audit_facts import block_ledger
from test_compensation_proof import FIN, ERP, ORDER, ENTRIES, books as books, wf, swarm, workflow
from test_web_transactions import site as site


def test_candidate_must_not_replay_after_send():
    from packages.openjiuwen_legacy_mcp.skill_stage import can_trial

    assert can_trial("PRE_SUBMIT", "VERIFIED", 0, True)
    assert not can_trial("SENDING", "VERIFIED", 0, True)
    assert not can_trial("UNVERIFIED", "VERIFIED", 0, True)
    assert not can_trial("PRE_SUBMIT", "VERIFIED", 1, True)
    assert not can_trial("PRE_SUBMIT", "UNVERIFIED", 0, True)
    assert not can_trial("PRE_SUBMIT", "VERIFIED", 0, False)


def snapshot(root):
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def seed(root, skill):
    path = root / skill.skill_id
    (path / "history").mkdir(parents=True)
    (path / "history/v0.9.0.json").write_bytes(b"prior-version")
    (path / "SKILL.md").write_bytes(b"published")
    (path / "compiled_skill.json").write_text(skill.model_dump_json(), encoding="utf8")
    return snapshot(root)


def check_log(root, outcome, attempts):
    files = snapshot(root / "skill_stage")
    assert files and len({p.parent for p in files}) == 1
    assert b"PRIVATE" not in b"".join(files.values())
    records = {p.name: json.loads(data) for p, data in files.items()}
    assert records["candidate.json"]["base_version"] in {"1.0.0", "1.1.0"}
    assert records["candidate.json"]["candidate_sha256"] != records["candidate.json"]["base_sha256"]
    assert records["verification.json"]["passed_count"] == 3
    result = records["outcome.json"]
    assert result["attempts"] == attempts and result["status"] == outcome
    if outcome != "POSTED":
        assert result["quarantined"] and result["reason"]


def check_renewal(root, key, sent):
    events = store.events(root / "web_requests.db", key)
    before, after = [e for e in events if e["phase"] == "AUTHORIZED"]
    assert before["action_id"] != after["action_id"] and before["evidence_ref"] != after["evidence_ref"]
    assert [e["action_id"] for e in events if e["phase"] == "REVOKED"] == [before["action_id"]]
    assert [e["action_id"] for e in events if e["phase"] == "SENDING"] == ([after["action_id"]] if sent else [])


def simulate(monkeypatch, mode, target):
    """Only the browser, model and offline verifier are replaced. Exercise real compilation and policy."""
    trace = SimpleNamespace(repairs=[], trials=[], old_gate=None)

    async def capture(*args, **kw):
        return SimpleNamespace(snapshot_id="offline", som_marks=[], som_screenshot_b64="",
                               content_sha256="fake", sanitized_html="PRIVATE-html")

    async def propose(*args, **kw):
        trace.repairs.append("repair")
        return PlanPatch(patch_id="P", level="L1_locator", updated_selector="#submit-PRIVATE",
                         updated_action="confirm_dialog" if mode == "plan" else "",
                         prompt_tokens=3, completion_tokens=2, model_name="offline")

    async def verify(snap, candidate, cases):
        assert len(cases) == 3
        report = VerificationReport(status="VERIFIED_READY_FOR_APPROVAL", passed_count=3, total_count=3,
                                    outbound_prod_calls=int(mode == "outbound"),
                                    intercepted_writes=[{"vendor": "PRIVATE-vendor"}])
        if mode == "stale":
            return SimpleNamespace(model_dump=lambda: dict(report.model_dump(), run_id="other"),
                                   **report.model_dump())
        return report

    @guarded_adapter
    async def drift(self, run, skill, *args, **kw):
        if mode != "unspecified":
            self.write_phase = "PRE_SUBMIT"
        if getattr(args[0], "target", "") == FIN:
            return await target(self, run, skill, *args, **kw)
        if not skill.evolved_from:
            trace.old_gate = self.check_write
            if mode == "sent":
                await target(self, run, skill, *args, **kw)
            elif mode == "unknown":
                self.write_phase = "UNVERIFIED"
            raise wf.LocatorNotFoundError("drift", {"failed_step": 2})
        trace.trials.append(skill.version)
        if mode == "late":
            with pytest.raises(PermissionError):
                trace.old_gate()
        if mode == "second":
            raise wf.LocatorNotFoundError("second", {"failed_step": 2})
        if mode == "cancel":
            raise asyncio.CancelledError
        if mode == "cancel_sent":
            await target(self, run, skill, *args, **kw)
            raise asyncio.CancelledError
        if mode == "mutate":
            skill.steps[-1].selector = "#other"
        return await target(self, run, skill, *args, **kw)

    for module in (wf, swarm, ui):
        monkeypatch.setattr(module, "capture_live_twin_snapshot", capture)
        monkeypatch.setattr(module, "Tier2MultimodalHealer", lambda: None)
        monkeypatch.setattr(module, "ShadowTwinSandbox", lambda **kw: SimpleNamespace(
            run_offline_healing=propose, verify_patch_in_twin=verify))
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", drift)
    return trace


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("mode", ["accepted", "reject", "late", "cancel", "cancel_sent", "second", "sent", "unknown", "unspecified", "pending",
                                  "stale", "outbound", "plan", "mutate", "policy", "approved"])
async def test_erp_trial(books, entry, monkeypatch, mode):
    app = workflow(books, entry)
    engine = getattr(app, "engine", app)
    baseline = engine.load_active_skill()
    active = seed(engine.skills_root, baseline)
    if mode == "reject":
        books.omit.add(ERP)
    if mode == "pending":
        books.after = lambda _: block_ledger(app.audit_ledger)
    trace = simulate(monkeypatch, mode, wf.Tier1CompiledExecutor.execute)

    async def policy(event, data):
        if event == "twin_healed" and mode == "policy":
            monkeypatch.setattr(engine.policy_engine, "evaluate", lambda *_, **kw: "ask")

    order = dict(ORDER, amount=63000) if mode == "approved" else ORDER
    args = dict(sync_treasury=False, hooks=wf.WorkflowHooks(publish_event=policy))
    if mode == "approved":
        iid = (await app.execute_order(order, **args))["interrupt_id"]
        await app.checkpointer.aresume_from_interrupt(iid, "APPROVE", "offline")
        args["approved_interrupt_id"] = iid
    if mode in {"cancel", "cancel_sent"}:
        with pytest.raises(asyncio.CancelledError):
            await app.execute_order(order, **args)
        status = "CANCELLED"
    else:
        out = await app.execute_order(order, **args)
        status = out["status"]
        if mode == "pending":
            assert out["status"] == "POSTED" and out["audit_status"] == "PENDING"
        elif mode in {"accepted", "late"}:
            assert (status, out["business_state"], out["twin_state"]) == ("POSTED", "VERIFIED", "VERIFIED")
        elif mode == "reject":
            assert status == "UNVERIFIED" and out["twin_state"] == "VERIFIED"
        elif mode != "sent":
            assert status in {"REVIEW_REQUIRED", "UNVERIFIED"}
    repaired = mode not in {"sent", "unknown", "unspecified", "approved"}
    trial = mode in {"accepted", "late", "reject", "second", "cancel", "cancel_sent", "mutate", "pending"}
    sent = mode in {"accepted", "late", "reject", "sent", "cancel_sent", "pending"}
    assert len(trace.repairs) == int(repaired) and len(trace.trials) == int(trial)
    assert books.attempts == ([ERP] if sent else [])
    assert snapshot(engine.skills_root) == active and engine.load_active_skill() == baseline
    assert [m.signature for m in engine.memory_store.list_active()] == (
        ["dolibarr:create:hot"] if mode == "sent" else [])
    if repaired:
        check_log(engine.runtime_dir, "UNVERIFIED" if mode == "pending" else status, int(trial))
    if trial:
        key = intent.identity(wf.ERP_DB_NAME, baseline.skill_id, "CREATE", ORDER["idempotency_key"])
        check_renewal(engine.runtime_dir, key, sent)
        await workflow(books, entry).execute_order(ORDER, sync_treasury=False)
        assert len(trace.repairs) == len(trace.trials) == 1
        assert len(books.attempts) == int(sent)


async def test_swarm_budget_after_verification(books, monkeypatch):
    app = swarm.BeeBridgeSwarmOrchestrator(**books.config, db_oracle_mode=False, budget_tokens=4)
    active = seed(app.skills_root, app.engine.load_active_skill())
    trace = simulate(monkeypatch, "budget", wf.Tier1CompiledExecutor.execute)
    out = await app.execute_order(ORDER, sync_treasury=False)
    assert out["status"] == "BUDGET_EXHAUSTED" and out["budget_spent"] == 5
    assert out["audit_sha256"] and out["twin_state"] == "VERIFIED"
    assert len(trace.repairs) == 1 and not trace.trials and not books.attempts
    assert snapshot(app.skills_root) == active
    check_log(app.runtime_dir, out["status"], 0)


@pytest.mark.parametrize("mode", ["accepted", "late", "reject", "second", "sent", "unknown", "unspecified", "pending", "plan", "stale",
                                  "cancel", "cancel_sent", "receipt",
                                  "outbound", "mutate", "changed", "approved"])
def test_web_trial(site, monkeypatch, mode):
    site.profile = site.profile.model_copy(update={"reconcile_mode": "ui_table"})
    if mode == "receipt":
        site.profile = site.profile.model_copy(update={"reconcile_mode": "receipt_text", "receipt_selector": "#saved"})
    active = seed(api.SKILLS_ROOT, ui.build_profile_baseline_skill(site.profile))
    writes = []

    async def shot(*args, **kw):
        return b"screen"

    @asynccontextmanager
    async def browser(**kw):
        yield SimpleNamespace(on=lambda *_: None, url=site.profile.base_url, wait_for_load_state=shot,
                              screenshot=shot, viewport_size=None)

    async def read(*args, **kw):
        return wf.EvidenceRows(writes, complete=True)

    async def reread(*args, **kw):
        if mode == "changed":
            site.profile = site.profile.model_copy(update={"entry_path": "/other"})
        return await read()

    async def save(self, run, skill, page, payload, **kw):
        self._begin_submit()
        writes.append(dict(payload, rowid=7, status="POSTED"))
        if mode == "pending":
            block_ledger(api.LEDGER)
        return {"write_http": 200, "did_submit": True}

    async def visible(*args, **kw):
        if mode == "receipt" and args[1] == "#saved":
            return "Saved"
        return "Rejected" if mode == "reject" else ""

    monkeypatch.setattr(ui, "BrowserSessionManager", browser)
    monkeypatch.setattr(ui, "query_profile_records_via_ui", read)
    monkeypatch.setattr(ui, "_read_profile_ledger", reread)
    monkeypatch.setattr(ui, "visible_text", visible)
    monkeypatch.setattr(svc, "execute_profile_order_with_twin", ui.execute_profile_order_with_twin)
    trace = simulate(monkeypatch, mode, save)
    if mode in {"cancel", "cancel_sent"}:
        req = api.MCPTriggerRequest(profile_id="qa-local", idempotency_key="T-001", vendor="Lab",
                                    tax_id="T01", payload={"total_cost": 120})
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(svc._execute_heterogeneous_profile(req))
        assert len(trace.repairs) == len(trace.trials) == 1
        assert len(writes) == int(mode == "cancel_sent")
        assert snapshot(api.SKILLS_ROOT) == active and not api.MEMORY_STORE.list_active()
        check_renewal(api.RUNTIME_DIR, store.web_key("qa-local", "T-001"), mode == "cancel_sent")
        check_log(api.RUNTIME_DIR, "CANCELLED", 1)
        return
    if mode == "approved":
        result = site.decide(site.trigger().json()["interrupt_id"]).json()["execution_result"]
    else:
        result = site.trigger(payload={"total_cost": 120}, tax_id="T01").json()
    status = result["status"]
    if mode == "receipt":
        assert status == "POSTED" and result["business_state"] == "UNVERIFIED"
    elif mode == "pending":
        assert status == "POSTED" and result["audit_status"] == "PENDING"
    elif mode in {"accepted", "late"}:
        assert status == "POSTED" and result["business_state"] == "VERIFIED"
    elif mode == "reject":
        assert status == "FAILED" and result["twin_state"] == "VERIFIED"
    else:
        assert status in {"REVIEW_REQUIRED", "UNVERIFIED"}
    repaired = mode not in {"sent", "unknown", "unspecified", "approved"}
    trial = mode in {"accepted", "late", "reject", "second", "mutate", "pending", "receipt"}
    sent = mode in {"accepted", "late", "reject", "sent", "pending", "receipt"}
    assert len(trace.repairs) == int(repaired) and len(trace.trials) == int(trial)
    assert len(writes) == int(sent)
    assert snapshot(api.SKILLS_ROOT) == active and not api.MEMORY_STORE.list_active()
    if repaired:
        check_log(api.RUNTIME_DIR, "UNVERIFIED" if mode in {"pending", "receipt"} else status, int(trial))
        assert "PRIVATE" not in str(result["verification_report"])
    if trial:
        check_renewal(api.RUNTIME_DIR, store.web_key("qa-local", "T-001"), sent)


def test_offline_explicit_publication_still_available(tmp_path):
    base = wf.build_dolibarr_baseline_skill(ERP)
    seed(tmp_path, base)
    skill, diff = wf.JITSkillCompiler().compile(base, PlanPatch(
        patch_id="P", level="L1_locator", updated_selector="#submit"))
    wf.WorkSwarmSkillEvolver(tmp_path).publish_evolved_skill(skill, diff, reconciliation_rate=1.0)
    path = tmp_path / base.skill_id
    assert json.loads((path / "compiled_skill.json").read_text("utf8"))["version"] == "1.2.0"
    assert json.loads((path / "history/v1.1.0.json").read_text("utf8"))["version"] == "1.1.0"


@pytest.mark.parametrize("entry", ENTRIES)
async def test_candidate_files_are_private_to_each_run(books, monkeypatch, entry):
    app = workflow(books, entry)
    engine = getattr(app, "engine", app)
    active = seed(app.skills_root, engine.load_active_skill())
    books.omit.add(ERP)
    trace = simulate(monkeypatch, "reject", wf.Tier1CompiledExecutor.execute)
    root = engine.runtime_dir / "skill_stage"
    prior = {}
    for key in ("A", "B"):
        out = await app.execute_order(dict(ORDER, idempotency_key=key), sync_treasury=False,
                                      run_id="../PRIVATE-" + key)
        assert out["status"] == "UNVERIFIED"
        files = snapshot(root)
        assert prior.items() <= files.items()
        assert all("PRIVATE" not in str(name) for name in files)
        assert len(files) == len(prior) + 3
        prior = files
    assert len({name.parent for name in prior}) == 2
    assert snapshot(app.skills_root) == active
    assert len(books.attempts) == len(trace.repairs) == len(trace.trials) == 2


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("mutate", [False, True])
async def test_treasury_permit_binds_translated_baseline(books, monkeypatch, entry, mutate):
    app = workflow(books, entry)
    engine = getattr(app, "engine", app)
    initial = engine.load_active_skill()
    expected = initial.model_copy(deep=True, update={"target_url": wf.build_dolibarr_baseline_skill(FIN).target_url})
    save = wf.Tier1CompiledExecutor.execute
    plans = []

    async def target(self, run, skill, page, *args, **kw):
        if page.target == FIN:
            plans.append((skill.model_copy(deep=True), self.check_write.action.scope))
            if mutate:
                skill.steps[-1].selector = "#other"
        return await save(self, run, skill, page, *args, **kw)

    trace = simulate(monkeypatch, "sync", target)
    out = await app.execute_order(ORDER, run_id="sync")
    assert len(trace.repairs) == len(trace.trials) == 1
    assert books.attempts == ([ERP] if mutate else [ERP, FIN])
    assert out["status"] == ("REVIEW_REQUIRED" if mutate else "POSTED")
    binding = [[ORDER, engine.ledger_scope(), "7"], "sync", "auto_policy_allow", expected.model_dump(mode="json")]
    assert plans == [(expected, intent.digest(["SYNC_TREASURY", binding]))]
