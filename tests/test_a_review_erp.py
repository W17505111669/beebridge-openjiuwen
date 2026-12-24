"""Regression boundaries for phase A ERP writes, recovery and scoped evidence."""
from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import tier1_compiled
from packages.openjiuwen_legacy_mcp.tier2_multimodal import PlanPatch
from packages.twin_sandbox.twin_runner import VerificationReport
from erp_form_fixture import routed_page
from test_compensation_proof import (
    ERP, FIN, ORDER, ENTRIES, Permit, books, proof, row, swarm, wf, workflow,
)

execute_compiled = wf.Tier1CompiledExecutor.execute


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("target", [ERP, FIN])
async def test_explicit_non_submission_never_claims_a_concurrent_creation(books, monkeypatch, entry, target):
    create = wf.Tier1CompiledExecutor.execute

    async def skip(self, run, skill, page, *args, **kwargs):
        if page.target == target:
            books.rows[target].append(row(target))
            return {"status": "COMPLETED", "did_submit": False, "receipt_text": ""}
        return await create(self, run, skill, page, *args, **kwargs)

    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", skip)
    app = workflow(books, entry)
    out = await app.execute_order(ORDER)
    assert books.attempts == ([] if target == ERP else [ERP])
    assert out["status"] == out["business_state"] == "REVIEW_REQUIRED"
    assert app.audit_ledger.list_bundles()[-1].outcome == out["status"]
    assert not books.voids


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("change", ["existing", "incomplete", "empty", "risk_on_retry"])
async def test_healed_erp_requires_fresh_empty_ledger(books, monkeypatch, entry, change):
    create = wf.Tier1CompiledExecutor.execute
    calls = []
    browser, query = wf.BrowserSessionManager, wf.query_dolibarr_records_via_ui
    open_pages = []

    @asynccontextmanager
    async def session(**kwargs):
        async with browser(**kwargs) as page:
            open_pages.append(page)
            try:
                yield page
            finally:
                open_pages.remove(page)

    async def read(*args, **kwargs):
        if open_pages:
            pytest.fail("A ledger read may need the last browser slot")
        return await query(*args, **kwargs)

    async def drift(self, run, skill, *args, **kwargs):
        calls.append(run)
        if len(calls) == 1:
            self.write_phase = "PRE_SUBMIT"
            raise wf.LocatorNotFoundError("pre-click drift", {"failed_step": 2})
        result = await create(self, run, skill, *args, **kwargs)
        if change == "risk_on_retry":
            raise wf.AmbiguityHaltError("after replay click", {"failed_step": 11})
        return result
    drift.supports_write_gate = True

    async def capture(*args, **kwargs):
        return SimpleNamespace(snapshot_id="offline", som_marks=[], som_screenshot_b64="")

    async def propose(*args, **kwargs):
        if change == "existing":
            books.rows[ERP].append(row(ERP, rowid=6))
        if change == "incomplete":
            books.incomplete.add(ERP)
        return PlanPatch(patch_id="P", level="L1_locator", updated_selector="#submit",
                         prompt_tokens=3, completion_tokens=2, model_name="offline")

    async def verify(*args, **kwargs):
        return VerificationReport(status="VERIFIED_READY_FOR_APPROVAL", passed_count=3,
                                  total_count=3, outbound_prod_calls=0)

    async def publish(*args, **kwargs):
        return None

    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", drift)
    monkeypatch.setattr(wf, "query_dolibarr_records_via_ui", read)
    for module in (wf, swarm):
        monkeypatch.setattr(module, "BrowserSessionManager", session)
        monkeypatch.setattr(module, "capture_live_twin_snapshot", capture)
        monkeypatch.setattr(module, "Tier2MultimodalHealer", lambda: None)
        monkeypatch.setattr(module, "ShadowTwinSandbox", lambda **kw: SimpleNamespace(
            run_offline_healing=propose, verify_patch_in_twin=verify))
    app = workflow(books, entry)
    monkeypatch.setattr(app.evolver, "apublish_evolved_skill", publish)
    out = await app.execute_order(ORDER, sync_treasury=False)
    assert books.trace[:2] == [("read", ERP), ("read", ERP)]
    assert books.attempts == ([ERP] if change in {"empty", "risk_on_retry"} else [])
    assert out["status"] == {"existing": "REVIEW_REQUIRED", "incomplete": "UNVERIFIED",
                             "empty": "POSTED", "risk_on_retry": "REVIEW_REQUIRED"}[change]
    assert out["twin_state"] == "VERIFIED" and out["token_used"] == 5
    assert app.audit_ledger.list_bundles()[-1].outcome == out["status"]
    assert not open_pages
    assert not books.voids


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("sync", [False, True])
async def test_pre_submit_interruption_preserves_scope(books, monkeypatch, entry, sync):
    app = workflow(books, entry)

    async def pause(self, *args, **kw):
        self.write_phase = "PRE_SUBMIT"
        raise wf.AmbiguityHaltError("before click", {"failed_step": 2})
    pause.supports_write_gate = True

    with monkeypatch.context() as m:
        m.setattr(wf.Tier1CompiledExecutor, "execute", pause)
        pending = await app.execute_order(ORDER, sync_treasury=sync)
    assert not books.attempts and pending["status"] == "PENDING_APPROVAL"
    iid = pending["interrupt_id"]
    rec = await app.checkpointer.aresume_from_interrupt(iid, "APPROVE", "offline")
    assert rec.payload.get("write_phase") == "PRE_SUBMIT"
    assert rec.payload["sync_treasury"] is sync
    changed = await app.execute_order(ORDER, sync_treasury=not sync, approved_interrupt_id=iid)
    assert changed["status"] == "REVIEW_REQUIRED" and books.attempts == []
    result = await app.execute_order(ORDER, sync_treasury=sync, approved_interrupt_id=iid)
    assert result["status"] == "POSTED"
    assert books.attempts == ([ERP, FIN] if sync else [ERP])


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("missing", [False, True])
async def test_risk_during_receipt_is_read_only_even_if_erp_matches(books, monkeypatch, entry, missing):
    app = workflow(books, entry)
    create = wf.Tier1CompiledExecutor.execute
    if missing:
        books.omit.add(ERP)

    async def stop(*args, **kw):
        await create(*args, **kw)
        raise wf.HighRiskApprovalRequiredError("receipt blocked", "offline", {"failed_step": 11})

    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", stop)
    out = await app.execute_order(ORDER)
    assert out["status"] in {"REVIEW_REQUIRED", "UNVERIFIED"}
    assert not app.checkpointer.list_pending()
    assert books.attempts == [ERP] and not books.voids
    assert ("read", ERP) in books.trace[2:]
    assert app.audit_ledger.list_bundles()[-1].outcome == out["status"]


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("when", ["before", "dispatch", "receipt", "pre_click_timeout"])
async def test_risk_uses_actual_dispatch_boundary_even_with_misleading_step(books, monkeypatch, entry, when):
    app = workflow(books, entry)
    engine = getattr(app, "engine", app)
    skill = engine.load_active_skill()
    skill.steps = [
        tier1_compiled.SOPStep(step_id=2, action="goto", selector=skill.target_url, intent="open_profile_entry"),
        skill.steps[-1].model_copy(update={"fingerprint": None}),
    ]
    engine._active_skill = skill

    async def navigate(*args, **kw):
        pass

    async def locate(page):
        if when == "before":
            raise wf.AmbiguityHaltError("submit target ambiguous", {"failed_step": 11})
        if when == "pre_click_timeout":
            books.rows[ERP].append(row(ERP))
            raise TimeoutError("timeout before identifying submit target")
        return []

    async def resolve(self, page, *args):
        return page

    async def click(**kw):
        books.attempts.append(ERP)
        books.rows[ERP].append(row(ERP))
        if when == "dispatch":
            raise wf.AmbiguityHaltError("click response ambiguous", {"failed_step": 2})

    async def wait(*args, **kw):
        raise wf.AmbiguityHaltError("receipt ambiguous", {"failed_step": 2})

    @asynccontextmanager
    async def browser(**kw):
        yield routed_page(SimpleNamespace(on=lambda *_: None, goto=navigate, frames=[],
                                         locator=lambda _: SimpleNamespace(first=SimpleNamespace(click=click))))

    for module in (wf, swarm):
        monkeypatch.setattr(module, "BrowserSessionManager", browser)
    monkeypatch.setattr(tier1_compiled, "extract_candidates_from_page", locate)
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", execute_compiled)
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "_resolve_frame_for_selector", resolve)
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "_wait_post_submit_outcome", wait)
    out = await app.execute_order(ORDER, capture_screenshots=False)
    if when == "before":
        assert out["status"] == "PENDING_APPROVAL" and not books.attempts
        assert (await app.checkpointer.aget(out["interrupt_id"])).payload["write_phase"] == "PRE_SUBMIT"
    elif when == "pre_click_timeout":
        assert books.trace == [("read", ERP), ("read", ERP)]
        assert not books.attempts and out["status"] == "REVIEW_REQUIRED"
    else:
        assert books.attempts == [ERP] and not app.checkpointer.list_pending()
        assert out["status"] == "REVIEW_REQUIRED" and out["erp_rows"] == [row(ERP)]
        assert app.audit_ledger.list_bundles()[-1].outcome == out["status"]


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("target", [ERP, FIN])
async def test_unknown_risk_phase_never_authorizes_further_writes(books, monkeypatch, entry, target):
    app = workflow(books, entry)
    create = wf.Tier1CompiledExecutor.execute

    async def stop(self, run, skill, page, *args, **kwargs):
        result = await create(self, run, skill, page, *args, **kwargs)
        if page.target == target:
            raise wf.AmbiguityHaltError("phase missing")
        return result

    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", stop)
    out = await app.execute_order(ORDER)
    assert out["status"] == "REVIEW_REQUIRED" and not app.checkpointer.list_pending()
    assert books.attempts == ([ERP] if target == ERP else [ERP, FIN])
    assert not books.voids and books.trace[-1] == ("read", target)
    assert app.audit_ledger.list_bundles()[-1].outcome == out["status"]


@pytest.mark.parametrize("entry", ENTRIES)
async def test_real_erp_write_with_lost_callback_can_still_settle(books, entry):
    books.lost.add(ERP)
    out = await workflow(books, entry).execute_order(ORDER)
    assert out["status"] == "POSTED" and books.attempts == [ERP, FIN]
    assert books.trace[:3] == [("read", ERP), ("write", ERP), ("read", ERP)]


@pytest.mark.parametrize("recovery", [False, True])
async def test_compensation_proof_survives_sealing_and_read_only_recovery(books, recovery):
    app = workflow(books, wf.BeeBridgeWorkflowEngine)
    app.void_authority = Permit(proof())
    if recovery:
        for target in (ERP, FIN):
            books.rows[target].append(row(target, status="VOIDED"))
        out = await app.void_voucher("SIM-A")
        assert not books.voids
    else:
        out = await app.execute_order(ORDER, run_id="R")
        assert books.voids == [(FIN, "9"), (ERP, "7")]
    assert out["status"] == "ROLLED_BACK"
    assert out["evidence_level"] == "LEDGER"
    facts = out["evidence_v2"]
    assert app.audit_ledger.list_bundles()[-1].evidence_v2 == facts
    evidence = facts["evidence_refs"]["compensation"]
    assert evidence["original_run_id"] == "R"
    targets = evidence["targets"]
    assert [(t["target"], t["source"], t["rowid"], t["status"]) for t in targets] == [
        ("erp", ERP, "7", "VOIDED"), ("treasury", FIN, "9", "VOIDED")]
    assert all(datetime.fromisoformat(t["read_at"]).tzinfo for t in targets)
