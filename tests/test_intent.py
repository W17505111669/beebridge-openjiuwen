"""Bound approvals on the real entry paths, using only synthetic ledgers and windows."""
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from apps.ops_console.backend import api, execution_service as svc
from apps.ops_console.backend.routers import desktop as desktop_router
from packages.openjiuwen_legacy_mcp.rail import BeeBridgeLegacyMCPRail
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PolicyEngine
from erp_form_fixture import routed_page
from test_compensation_proof import ENTRIES, ERP, FIN, ORDER, books as books, workflow, wf, swarm, row
from test_desktop_hold import agent as agent, desktop
from test_web_transactions import site as site

execute_compiled = wf.Tier1CompiledExecutor.execute


@pytest.mark.parametrize("profile", ["internal-expense-ticket", "legacy-expense-portal"])
def test_expense_templates_share_one_business_target(site, profile):
    site.profile = svc.load_target_profile(profile).model_copy(update={"base_url": "https://expense.invalid"})
    reply = site.trigger(payload={}, amount=63000, tax_id="AC")
    assert reply.status_code == 200
    rec = api.CHECKPOINTER.get(reply.json()["interrupt_id"])
    assert rec.payload["intent"]["identity"] == ["local", "legacy-expense-portal", "SUBMIT", "T-001"]
    assert not site.writes and not site.health


@pytest.mark.parametrize("entry", ENTRIES)
async def test_policy_is_current_even_in_a_running_engine(books, entry):
    app = workflow(books, entry)
    settings = books.config["runtime_dir"] / "user_settings.json"
    settings.write_text('{"high_amount_threshold": 120}', encoding="utf8")
    out = await app.execute_order(ORDER)
    assert (books.attempts, books.voids) == ([], [])
    assert out["status"] == "PENDING_APPROVAL"


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("reason", ["no_auto", "elapsed", "wrong_root", "changed_policy"])
async def test_approved_resume_requires_current_permission(books, entry, reason, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from packages.openjiuwen_legacy_mcp import saga_checkpointer

    app = workflow(books, entry)
    order = dict(ORDER, amount=63000)
    iid = (await app.execute_order(order))["interrupt_id"]
    rec = await app.checkpointer.aresume_from_interrupt(iid, "APPROVE", "offline", execute=reason != "no_auto")
    if reason == "elapsed":
        class Later(datetime):
            @classmethod
            def now(cls, tz=timezone.utc):
                return datetime.fromisoformat(rec.expires_at) + timedelta(seconds=1)
        monkeypatch.setattr(saga_checkpointer, "datetime", Later)
    if reason == "changed_policy":
        settings = books.config["runtime_dir"] / "user_settings.json"
        settings.write_text('{"high_amount_threshold": 92000}', encoding="utf8")
    out = await app.execute_order(order, approved_interrupt_id=iid,
                                  root_run_id="other" if reason == "wrong_root" else rec.run_id)
    assert (books.attempts, books.voids) == ([], [])
    assert out["status"] == "REVIEW_REQUIRED"


@pytest.mark.parametrize("change", ["customer", "amount", "document", "same"])
def test_desktop_approval_includes_hidden_tab_fields(agent, site, monkeypatch, change):
    from packages.openjiuwen_legacy_mcp import desktop_tabs

    pages = {"Main": {"Vendor": "old"}, "Other": {"单号": "0007", "金额": "63000", "客户": "A"}}
    monkeypatch.setattr(desktop_tabs, "plan",
                        lambda h, b, c, params, goal: desktop_tabs._plan(pages, "Main", 2, params, goal))
    monkeypatch.setattr(desktop_router, "DesktopAutoAgent", lambda **kw: agent)
    monkeypatch.setattr(desktop, "DesktopAutoAgent", lambda **kw: agent)
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    result = site.client.post("/api/desktop/auto-run", json={
        "title_regex": "Demo", "profile_id": "demo", "goal": "Save", "params": {"Vendor": "new"},
    })
    assert result.json()["status"] == "PENDING_APPROVAL" and not agent.backend.saved
    if change == "amount":
        pages["Other"]["金额"] = "83000"
    if change == "customer":
        pages["Other"]["客户"] = "B"
    if change == "document":
        pages["Other"]["单号"] = "0008"
    reply = site.decide(result.json()["interrupt_id"])
    assert reply.status_code == 200
    if change == "same":
        assert agent.backend.saved == [("click", "new")]
    else:
        assert (agent.backend.saved, agent.backend.vendor) == ([], "old")
        assert reply.json()["status"] == "INPUT_UNVERIFIED"


async def test_low_risk_desktop_uses_explicit_persistent_ref_without_editing_it(agent, monkeypatch):
    monkeypatch.setattr(desktop.desktop_outcome, "context_business_id", lambda *_: "")
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    result = await agent.auto_run(profile_id="demo", title_regex="Demo", goal="Save",
                                  params={"Vendor": "new", "business_ref": " 0012 "})
    assert agent.backend.saved == [("click", "new")]
    assert result.business_id == "0012"
    assert "business_ref" not in result.fields_updated


@pytest.mark.parametrize("entry", ENTRIES)
async def test_skill_changed_during_precheck_cannot_use_claim(books, entry, monkeypatch):
    app = workflow(books, entry)
    engine = getattr(app, "engine", app)
    order = dict(ORDER, amount=63000)
    iid = (await app.execute_order(order))["interrupt_id"]
    await app.checkpointer.aresume_from_interrupt(iid, "APPROVE", "offline")
    precheck = engine._precheck_order

    async def check(*args, **kwargs):
        result = await precheck(*args, **kwargs)
        engine._active_skill = engine.load_active_skill().model_copy(update={"version": "2.0.0"})
        return result

    monkeypatch.setattr(engine, "_precheck_order", check)
    out = await app.execute_order(order, approved_interrupt_id=iid)
    assert (books.attempts, books.voids) == ([], [])
    assert out["status"] == "REVIEW_REQUIRED"


def test_approval_does_not_follow_changed_web_skill_during_probe(site, monkeypatch):
    iid = site.trigger().json()["interrupt_id"]
    probe = svc.httpx.AsyncClient.get

    async def probe_and_change(self, url):
        result = await probe(self, url)
        skill = svc._load_active_skill_sync(site.profile.profile_id).model_copy(update={"version": "2.0.0"})
        monkeypatch.setattr(svc, "_load_active_skill_sync", lambda *_: skill)
        return result

    monkeypatch.setattr(svc.httpx.AsyncClient, "get", probe_and_change)
    response = site.decide(iid)
    assert not site.writes
    assert response.status_code == 409


def test_approved_web_locator_change_stops_before_using_a_new_plan(site, monkeypatch):
    from packages.openjiuwen_legacy_mcp import ui_profile_adapter as ui
    from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows

    @asynccontextmanager
    async def session(**kwargs):
        yield SimpleNamespace(on=lambda *_: None)

    async def empty(*args, **kwargs):
        return EvidenceRows([], complete=True)

    async def missing(*args, **kwargs):
        raise ui.LocatorNotFoundError("field changed", {"failed_step": 2})

    async def unexpected_repair(*args, **kwargs):
        pytest.fail("Approval cannot authorize a regenerated plan")

    monkeypatch.setattr(ui, "BrowserSessionManager", session)
    monkeypatch.setattr(ui, "query_profile_records_via_ui", empty)
    monkeypatch.setattr(ui.Tier1CompiledExecutor, "execute", missing)
    monkeypatch.setattr(ui, "capture_live_twin_snapshot", unexpected_repair)
    monkeypatch.setattr(svc, "execute_profile_order_with_twin", ui.execute_profile_order_with_twin)
    site.profile = svc.load_target_profile("legacy-expense-portal").model_copy(update={"login_path": ""})
    iid = site.trigger(payload={}, amount=63000, tax_id="AC").json()["interrupt_id"]
    out = site.decide(iid)
    assert out.json()["status"] in ("REVIEW_REQUIRED", "UNVERIFIED")
    assert not out.json()["execution_result"].get("healed")


def expire_after(monkeypatch, rec):
    from datetime import datetime, timedelta, timezone
    from packages.openjiuwen_legacy_mcp import saga_checkpointer

    class Later(datetime):
        @classmethod
        def now(cls, tz=timezone.utc):
            return datetime.fromisoformat(rec.expires_at) + timedelta(seconds=1)

    monkeypatch.setattr(saga_checkpointer, "datetime", Later)


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("change", ["expiry", "policy", "deny", "skill"])
async def test_late_treasury_revalidates_after_precheck(books, monkeypatch, entry, change):
    app = workflow(books, entry)
    engine = getattr(app, "engine", app)
    order = dict(ORDER, amount=63000)
    books.tamper = {ERP: dict(amount=63000), FIN: dict(amount=63000)}
    iid = (await app.execute_order(order))["interrupt_id"]
    rec = await app.checkpointer.aresume_from_interrupt(iid, "APPROVE", "offline")
    precheck = engine._precheck_order

    async def check(*args, **kwargs):
        result = await precheck(*args, **kwargs)
        if kwargs.get("treasury"):
            if change == "expiry":
                expire_after(monkeypatch, rec)
            if change == "policy":
                engine.policy_engine.high_amount_threshold = 92000
            if change == "deny":
                engine.policy_engine.evaluate = lambda name, **kw: "deny" if name == "SYNC_TREASURY" else "ask"
            if change == "skill":
                engine._active_skill = engine.load_active_skill().model_copy(update={"version": "2.0.0"})
        return result

    monkeypatch.setattr(engine, "_precheck_order", check)
    out = await app.execute_order(order, approved_interrupt_id=iid)
    assert (books.attempts, books.voids) == ([ERP], [])
    assert out["status"] == app.audit_ledger.list_bundles()[-1].outcome == "REVIEW_REQUIRED"
    assert out["erp_rows"] == [row(ERP, amount=63000)] and not out["treasury_rows"]


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("target", [ERP, FIN])
async def test_late_expiry_while_locating_submit(books, monkeypatch, entry, target):
    from packages.openjiuwen_legacy_mcp import tier1_compiled
    located = []

    app = workflow(books, entry)
    engine = getattr(app, "engine", app)
    order = dict(ORDER, amount=63000)
    books.tamper = {ERP: dict(amount=63000), FIN: dict(amount=63000)}
    skill = engine.load_active_skill()
    skill.steps = [skill.steps[-1].model_copy(update={"fingerprint": None})]
    engine._active_skill = skill
    iid = (await app.execute_order(order))["interrupt_id"]
    rec = await app.checkpointer.aresume_from_interrupt(iid, "APPROVE", "offline")
    create = wf.Tier1CompiledExecutor.execute

    async def execute(self, run, current, page, *args, **kw):
        if page.target == target:
            return await execute_compiled(self, run, current, routed_page(page), *args, **kw)
        return await create(self, run, current, page, *args, **kw)

    async def locate(page):
        located.append(page.target)
        expire_after(monkeypatch, rec)
        return []

    async def resolve(self, page, *args):
        return page

    async def navigate(*args, **kw):
        pass

    async def click(**kw):
        books.attempts.append(target)
        raise TimeoutError("lost response")

    @asynccontextmanager
    async def browser(**kw):
        yield SimpleNamespace(target=kw["dolibarr_login"]["base_url"], on=lambda *_: None, goto=navigate,
                              frames=[], locator=lambda _: SimpleNamespace(first=SimpleNamespace(click=click)))

    for module in (wf, swarm):
        monkeypatch.setattr(module, "BrowserSessionManager", browser)
    monkeypatch.setattr(tier1_compiled, "extract_candidates_from_page", locate)
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", execute)
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "_resolve_frame_for_selector", resolve)
    out = await app.execute_order(order, approved_interrupt_id=iid, capture_screenshots=False)
    assert located == [target]
    assert (books.attempts, books.voids) == (([ERP] if target == FIN else []), [])
    assert out["status"] == "REVIEW_REQUIRED"


@pytest.mark.parametrize("change", ["threshold", "expiry"])
def test_late_web_ledger_read_invalidates_approval(site, monkeypatch, change):
    from packages.openjiuwen_legacy_mcp import ui_profile_adapter as ui
    from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows

    @asynccontextmanager
    async def session(**kwargs):
        yield SimpleNamespace(on=lambda *_: None)

    async def read(*args, **kwargs):
        if change == "threshold":
            monkeypatch.setenv("HIGH_AMOUNT_THRESHOLD", "92000")
        else:
            expire_after(monkeypatch, api.CHECKPOINTER.get(iid))
        return EvidenceRows([], complete=True)

    async def submit(self, run, skill, page, payload, **kwargs):
        site.writes.append(payload)
        raise RuntimeError("no real submission")

    monkeypatch.setattr(ui, "BrowserSessionManager", session)
    monkeypatch.setattr(ui, "query_profile_records_via_ui", read)
    monkeypatch.setattr(ui.Tier1CompiledExecutor, "execute", submit)
    monkeypatch.setattr(svc, "execute_profile_order_with_twin", ui.execute_profile_order_with_twin)
    site.profile = svc.load_target_profile("legacy-expense-portal").model_copy(update={"login_path": ""})
    iid = site.trigger(payload={}, amount=63000, tax_id="AC").json()["interrupt_id"]
    result = site.decide(iid)
    assert not site.writes
    assert result.status_code == 409


@pytest.mark.parametrize("change", ["other", "same", "expiry", "before_edit"])
def test_late_desktop_hidden_changes_exclude_expected_edits(agent, site, monkeypatch, change):
    from packages.openjiuwen_legacy_mcp import desktop_tabs

    pages = {"Main": {"Vendor": "old"}, "Other": {"单号": "0007", "金额": "63000", "客户": "A"}}
    monkeypatch.setattr(desktop_tabs, "plan",
                        lambda h, b, c, params, goal: desktop_tabs._plan(pages, "Main", 2, params, goal))
    monkeypatch.setattr(desktop_router, "DesktopAutoAgent", lambda **kw: agent)
    monkeypatch.setattr(desktop, "DesktopAutoAgent", lambda **kw: agent)
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    result = site.client.post("/api/desktop/auto-run", json={
        "title_regex": "Demo", "profile_id": "demo", "goal": "Save", "params": {"Vendor": "new"},
    })
    iid = result.json()["interrupt_id"]
    edit = agent.backend.set_control_text
    claim = api.CHECKPOINTER.claim_approval

    async def after_claim(*a, **kw):
        rec = await claim(*a, **kw)
        if change == "before_edit":
            pages["Other"]["客户"] = "B"
        return rec

    def after_edit(*args):
        edit(*args)
        pages["Main"]["Vendor"] = "new"
        if change == "other":
            pages["Other"]["客户"] = "B"
        if change == "expiry":
            expire_after(monkeypatch, api.CHECKPOINTER.get(iid))

    monkeypatch.setattr(api.CHECKPOINTER, "claim_approval", after_claim)
    monkeypatch.setattr(agent.backend, "set_control_text", after_edit)
    response = site.decide(iid)
    assert response.status_code == 200
    assert agent.backend.saved == ([("click", "new")] if change == "same" else [])
    if change == "before_edit":
        assert agent.backend.vendor == "old"
    if change != "same":
        assert response.json()["status"] == "INPUT_UNVERIFIED"


async def test_late_rail_cannot_reuse_root_in_another_session(site):
    from openjiuwen.core.graph.pregel.base import GraphInterrupt

    rail = BeeBridgeLegacyMCPRail(checkpointer=api.CHECKPOINTER)
    args = dict(ORDER, amount=63000, run_id="root")
    ctx = SimpleNamespace(inputs=dict(tool_name="erp.create_voucher", arguments=args), extra={},
                          session=SimpleNamespace(session_id=lambda: "source"))
    with pytest.raises(GraphInterrupt):
        await rail.before_tool_call(ctx)
    iid = ctx.extra["suspended_interrupt_id"]
    await api.CHECKPOINTER.aresume_from_interrupt(iid, "APPROVE", "offline")
    args.update(approved_interrupt_id=iid)
    ctx.session = SimpleNamespace(session_id=lambda: "other")
    with pytest.raises(PermissionError):
        await rail.before_tool_call(ctx)
    ctx.session = SimpleNamespace(session_id=lambda: "source")
    await rail.before_tool_call(ctx)


@pytest.mark.parametrize("status", ["REJECTED", "EXPIRED", "APPROVED"])
async def test_late_stale_redis_snapshot_cannot_reopen_a_terminal_decision(site, monkeypatch, status):
    from packages.openjiuwen_legacy_mcp import saga_checkpointer as cp_module
    cp = api.CHECKPOINTER
    iid = site.trigger().json()["interrupt_id"]
    pending = cp.get(iid)
    if status == "APPROVED":
        cp.resume_from_interrupt(iid, "APPROVE", "offline")
    elif status == "REJECTED":
        cp.resume_from_interrupt(iid, "REJECT", "offline")
    else:
        cp._save_record(pending.model_copy(update={"status": "EXPIRED"}))
    stale = pending.model_dump_json()
    client = SimpleNamespace(scan_iter=lambda **kw: [iid], get=lambda key: stale,
                             set=lambda *a: None, close=lambda: None)

    async def get(*args):
        return stale

    async def close():
        pass

    monkeypatch.setattr(cp, "_redis_sync_client", lambda: client)
    monkeypatch.setattr(cp, "redis_url", "redis://offline.invalid")
    monkeypatch.setattr(cp_module, "RedisKVStore", lambda *a, **kw: SimpleNamespace(get=get, aclose=close))
    # A conflicting mirror cannot grant authority or rewrite the original local terminal decision.
    visible = status if status != "APPROVED" else "EXPIRED"
    assert (await cp.aget(iid)).status == visible
    assert cp.get(iid).status == visible
    with pytest.raises((ValueError, TimeoutError)):
        await cp.aresume_from_interrupt(iid, "APPROVE", "offline")
    monkeypatch.setattr(cp, "_redis_sync_client", lambda: None)
    assert cp.get(iid).status == status


@pytest.mark.parametrize("title", ["采购", "采购 0002", "销售"])
async def test_title_is_not_a_stable_desktop_alias(agent, monkeypatch, title):
    monkeypatch.setattr(agent.backend, "find_window", lambda *_: (1, title, (0, 0, 320, 200)))
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    preview = await agent.auto_run(title_regex=title, goal="Save", dry_run_dialog_cancel=True)
    assert preview.status == "DRY_RUN"
    blocked = await agent.auto_run(title_regex=title, goal="Save", params={"Vendor": "new"})
    assert (agent.backend.saved, agent.backend.vendor) == ([], "old")
    assert blocked.status == "INPUT_UNVERIFIED"
    allowed = await agent.auto_run(title_regex=title, profile_id="purchasing", goal="Save", params={"Vendor": "new"})
    assert agent.backend.saved == [("click", "new")]
    assert allowed.profile_id == "purchasing"


def test_refuse_first_and_preserve_order_id():
    from packages.openjiuwen_legacy_mcp.intent import identity, gate

    assert gate("deny", bound=True) == "DENY"
    assert gate("unknown", bound=True) == "DENY"
    assert gate("ask", bound=False) == "PENDING_APPROVAL"
    assert identity("T", "ERP", "CREATE", " 001 ") == ("T","ERP","CREATE","001")
    assert gate("ask", bound=True) == gate("allow", bound=False) == "ALLOW"
    for i in range(4):
        parts = ["T", "ERP", "CREATE", "001"]
        parts[i] = "  "
        with pytest.raises(ValueError):
            identity(*parts)


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("amount,count", [(49999.99, 2), (50000, 0), (50000.01, 0)])
async def test_exact_threshold(books, entry, amount, count):
    books.tamper = {ERP: dict(amount=amount), FIN: dict(amount=amount)}
    app = workflow(books, entry)
    result = await app.execute_order(dict(ORDER, amount=amount))
    assert (len(books.attempts), len(books.voids)) == (count, 0)
    assert result["status"] == ("POSTED" if count else "PENDING_APPROVAL")


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("change", ["amount", "customer", "target", "threshold", "skill", "root", "expired",
                                     "role", "signature", "replay"])
async def test_erp_binding_checked_before_any_target(books, entry, change):
    app = workflow(books, entry)
    engine = getattr(app, "engine", app)
    order = dict(ORDER, amount=63000)
    books.tamper = {ERP: dict(amount=63000), FIN: dict(amount=63000)}
    pending = await app.execute_order(order)
    iid = pending["interrupt_id"]
    rec = await app.checkpointer.aresume_from_interrupt(iid, "APPROVE", "offline")
    if change == "amount":
        order["amount"] = 83000
    elif change == "customer":
        order["vendor"] = "customer B"
    elif change == "target":
        engine.treasury_url = "https://changed.invalid"
    elif change == "threshold":
        engine.policy_engine.high_amount_threshold = 100000
    elif change == "skill":
        engine._active_skill = engine.load_active_skill().model_copy(update={"version": "2.0.0"})
    elif change == "replay":
        result = await app.execute_order(order, approved_interrupt_id=iid)
        assert result["status"] == "POSTED" and books.attempts == [ERP, FIN]
        # Restart against empty reads. A missing result is not a second permission.
        app = workflow(books, entry)
        books.rows = {ERP: [], FIN: []}
    else:
        if change == "expired":
            rec.expires_at = "2020-01-01T00:00:00+00:00"
        if change == "root":
            rec.run_id = "unrelated"
        if change == "role":
            rec.approver_role = "operator"
        if change == "signature":
            rec.approver_signature = ""
        app.checkpointer._save_record(rec)
    result = await app.execute_order(order, approved_interrupt_id=iid)
    assert (books.attempts, books.voids) == (([ERP, FIN] if change == "replay" else []), [])
    assert result["status"] == "REVIEW_REQUIRED"


@pytest.mark.parametrize("change", ["no_id", "unknown", "threshold", "skill", "target"])
@pytest.mark.parametrize("expense", [True, False])
def test_web_and_expense_before_probe(site, monkeypatch, change, expense):
    if expense:
        site.profile = svc.load_target_profile("legacy-expense-portal")
    body = dict(ORDER, amount=63000 if change not in ("no_id", "unknown") else 25,
                profile_id=site.profile.profile_id)
    if not expense:
        body["payload"] = {"total_cost": body["amount"]}
    if change == "no_id":
        body.pop("idempotency_key")
    if change == "unknown":
        monkeypatch.setattr(PolicyEngine, "evaluate", lambda *_a, **_kw: "unknown")
    result = site.client.post("/api/mcp/trigger", json=body)
    if change not in ("no_id", "unknown"):
        iid = result.json()["interrupt_id"]
        if change == "threshold":
            monkeypatch.setattr(svc, "load_user_settings", lambda *_: SimpleNamespace(high_amount_threshold=100000))
        elif change == "skill":
            skill = svc._load_active_skill_sync(site.profile.profile_id).model_copy(update={"version": "2.0.0"})
            monkeypatch.setattr(svc, "_load_active_skill_sync", lambda *_: skill)
        elif expense:
            monkeypatch.setattr(svc, "_get_expense_portal_url", lambda: "https://other.invalid")
        else:
            site.profile.base_url = "https://other.invalid"
        result = site.decide(iid)
    assert (len(site.writes), len(site.health)) == (0, 0)
    assert result.status_code in (403, 409, 422)


async def test_rail_claim_only_once_for_original_arguments(site):
    from openjiuwen.core.graph.pregel.base import GraphInterrupt

    rail = BeeBridgeLegacyMCPRail(checkpointer=api.CHECKPOINTER)
    args = dict(ORDER, amount=63000, run_id="root")
    ctx = SimpleNamespace(inputs=dict(tool_name="erp.create_voucher", arguments=args), extra={})
    with pytest.raises(GraphInterrupt):
        await rail.before_tool_call(ctx)
    iid = ctx.extra["suspended_interrupt_id"]
    await api.CHECKPOINTER.aresume_from_interrupt(iid, "APPROVE", "offline")
    args.update(approved_interrupt_id=iid, vendor="other")
    with pytest.raises(PermissionError):
        await rail.before_tool_call(ctx)
    args.update(vendor=ORDER["vendor"])
    await rail.before_tool_call(ctx)
    with pytest.raises(PermissionError):
        await rail.before_tool_call(ctx)


def test_legacy_desktop_without_scope_requires_review(site):
    data = dict(app_type="desktop", profile_id="demo", title_regex="Demo", goal="Save",
                params={"单号": "0001"}, write_phase="PRE_SUBMIT")
    old = api.CHECKPOINTER.suspend("old", "0001", "desktop.auto.demo", "old", "high", 1, data)
    response = site.decide(old.interrupt_id, auto_execute=False)
    assert response.status_code == 409
    assert response.json()["detail"]["error_code"] == "REVIEW_REQUIRED"


async def test_decision_cannot_be_rewritten(site):
    iid = site.trigger().json()["interrupt_id"]
    cp = api.CHECKPOINTER
    cp.resume_from_interrupt(iid, "REJECT", "offline")
    with pytest.raises(ValueError):
        await cp.aresume_from_interrupt(iid, "APPROVE", "offline")
    assert cp.get(iid).status == "REJECTED"


async def test_rail_stale_approval_even_for_low_risk(site):
    rail = BeeBridgeLegacyMCPRail(checkpointer=api.CHECKPOINTER)
    ctx = SimpleNamespace(inputs=dict(tool_name="erp.create_voucher",
                                     arguments=dict(ORDER, approved_interrupt_id="INT-other")), extra={})
    with pytest.raises(PermissionError):
        await rail.before_tool_call(ctx)


@pytest.mark.parametrize("change", ["no_id", "self_approved", "unknown", "deny"])
async def test_desktop_guard_before_edits(agent, monkeypatch, change):
    monkeypatch.setattr(desktop.desktop_outcome, "context_business_id",
                        lambda *_: "" if change == "no_id" else "0001")
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    if change in {"unknown", "deny"}:
        monkeypatch.setattr(PolicyEngine, "evaluate", lambda *_a, **_kw: change)
    goal = "Delete" if change == "self_approved" else "Save"
    agent.backend.plan = [{"action": "click", "target": "Save", "value": ""}]
    result = await agent.auto_run(profile_id="demo", title_regex="Demo", goal=goal, params={"Vendor": "new"},
                                  approved=change == "self_approved")
    assert (agent.backend.saved, agent.backend.vendor) == ([], "old")
    assert result.status in {"INPUT_UNVERIFIED", "REVIEW_REQUIRED", "PENDING_APPROVAL"}


@pytest.mark.parametrize("change", ["vendor", "document", "threshold", "plan", "same"])
def test_desktop_rebuilds_plan_and_snapshot_before_saving(site, agent, monkeypatch, change):
    monkeypatch.setattr(desktop_router, "DesktopAutoAgent", lambda **kw: agent)
    monkeypatch.setattr(desktop, "DesktopAutoAgent", lambda **kw: agent)
    window = agent.backend
    window.document = "0001"
    monkeypatch.setattr(desktop.desktop_outcome, "context_business_id", lambda *_: window.document)
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    window.plan = [{"action": "click", "target": "Save", "value": ""}]
    result = site.client.post("/api/desktop/auto-run", json={
        "title_regex": "Demo", "profile_id": "demo", "goal": "Delete", "params": {"Vendor": "new"},
    })
    assert result.json()["status"] == "PENDING_APPROVAL" and not window.saved
    iid = result.json()["interrupt_id"]
    rec = api.CHECKPOINTER.get(iid)
    if change == "vendor":
        rec.payload["params"]["Vendor"] = "changed"
        api.CHECKPOINTER._save_record(rec)
    if change == "document":
        window.document = "0002"
    if change == "threshold":
        monkeypatch.setenv("HIGH_AMOUNT_THRESHOLD", "99999")
    if change == "plan":
        window.plan = [{"action": "menu", "target": "File > Export", "value": ""}]
    response = site.decide(iid)
    if change == "same":
        assert window.saved == [("click", "new")]
        assert response.json()["execution_result"]["business_id"] == "0001"
        assert site.decide(iid).status_code == 409
        assert len(window.saved) == 1
    else:
        assert (window.saved, window.vendor) == ([], "old")
        assert response.status_code == 409 or response.json()["status"] in ("INPUT_UNVERIFIED", "REVIEW_REQUIRED")
