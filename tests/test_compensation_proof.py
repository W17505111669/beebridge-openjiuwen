"""Offline transaction traces on the production engine, Swarm and MCP paths."""
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import dolibarr_adapter as adapter
from packages.openjiuwen_legacy_mcp import mcp_server as mcp
from packages.openjiuwen_legacy_mcp import workflow_engine as wf
from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows
from packages.swarm_agents import swarmflow_entry as swarm


def test_void_requires_all_targets():
    from packages.openjiuwen_legacy_mcp.compensation import void_verdict
    own = {("erp", "7"), ("treasury", "9")}
    first = [("erp", "7", "VOIDED")]
    assert void_verdict(own, [], complete=True) == "REVIEW_REQUIRED"
    assert void_verdict(own, first, complete=True) == "REVIEW_REQUIRED"
    assert void_verdict(own, first+[("treasury", "9", "VOIDED")],
                        complete=True) == "ROLLED_BACK"
    for other in [first[0], ("treasury", "7", "VOIDED"), ("treasury", "9", "POSTED")]:
        assert void_verdict(own, first+[other], complete=True) == "REVIEW_REQUIRED"
    assert void_verdict(set(), [], complete=True) == "REVIEW_REQUIRED"
    assert void_verdict({("erp", "7")}, first, complete=False) == "REVIEW_REQUIRED"


ERP = "https://erp.invalid"
FIN = "https://treasury.invalid"
ORDER = dict(idempotency_key="SIM-A", vendor="Vendor-A", amount=123.40, tax_id="T01")
CHECK = dict(idempotency_key="SIM-A", vendor="Vendor-A", expected_amount=123.40, tax_id="T01")
ENTRIES = [wf.BeeBridgeWorkflowEngine, swarm.BeeBridgeSwarmOrchestrator]


def row(target, **changes):
    return {**ORDER, "rowid": 7 if target == ERP else 9, "status": "POSTED", **changes}


@pytest.fixture
def books(tmp_path, monkeypatch):
    b = SimpleNamespace(
        rows={ERP: [], FIN: []}, attempts=[], voids=[], trace=[], lost=set(), omit=set(),
        void_mode={}, incomplete=set(), tamper={}, after=None, before_void=None,
        config=dict(runtime_dir=tmp_path, skills_root=tmp_path / "skills", redis_url="",
                    erp_url=ERP, treasury_url=FIN),
    )

    @asynccontextmanager
    async def browser(**kwargs):
        yield SimpleNamespace(target=kwargs["dolibarr_login"]["base_url"], on=lambda *_: None)

    async def create(self, run, skill, page, payload, **kwargs):
        self._begin_submit()
        target = page.target
        b.trace.append(("write", target))
        b.attempts.append(target)
        record = row(target, **b.tamper.get(target, {}))
        if target not in b.omit:
            b.rows[target].append(record)
        if b.after:
            b.after(target)
        if target in b.lost:
            raise TimeoutError("lost response")
        return dict(status="POSTED", did_submit=True,
                    receipt_text=f"POSTED:{target}/societe/card.php?socid={record['rowid']}")

    async def read(target, key, **kwargs):
        b.trace.append(("read", target))
        return EvidenceRows([dict(r) for r in b.rows[target]], complete=target not in b.incomplete)

    async def void(target, key, **kwargs):
        rid = kwargs.get("rowid")
        b.trace.append(("void", target))
        b.voids.append((target, rid))
        mode = b.void_mode.get(target, "ok")
        if mode == "timeout":
            raise TimeoutError("unknown")
        if mode not in ("zero", "lie"):
            for record in b.rows[target]:
                if str(record["rowid"]) == str(rid):
                    record["status"] = "VOIDED"
                    if mode == "wrong":
                        record["rowid"] = 42
                    if mode == "vendor":
                        record["vendor"] = "other"
        if b.before_void:
            b.before_void(target)
        return dict(status="VOIDED", affected=int(mode not in ("zero", "already")), rowid=rid,
                    idempotency_key=key, base_url=target)

    for module in (wf, swarm, mcp):
        monkeypatch.setattr(module, "BrowserSessionManager", browser, raising=False)
        monkeypatch.setattr(module, "ensure_legacy_stack_ready", lambda *_: None, raising=False)
        monkeypatch.setattr(module, "query_dolibarr_records_via_ui", read, raising=False)
        monkeypatch.setattr(module, "void_dolibarr_record_via_ui", void, raising=False)
    create.supports_write_gate = True
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", create)
    return b


def gateway(books):
    gw = mcp.BeeBridgeMCPGateway(**books.config)
    gw.engine.db_oracle_mode = False
    return gw


def workflow(books, entry):
    return entry(**books.config, db_oracle_mode=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ENTRIES)
async def test_guardian_must_independently_allow_treasury(books, entry):
    app = workflow(books, entry)
    engine = getattr(app, "engine", app)
    engine.policy_engine.evaluate = lambda name, **_: "deny" if name == "SYNC_TREASURY" else "allow"
    out = await app.execute_order(ORDER)
    assert (out["status"], books.attempts, books.voids) == ("REVIEW_REQUIRED", [ERP], [])
    assert engine.audit_ledger.list_bundles()[-1].outcome == "REVIEW_REQUIRED"


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("target", [ERP, FIN])
@pytest.mark.parametrize("missing", [False, True])
async def test_lost_callback_always_reads_never_replays(books, entry, target, missing):
    books.lost.add(target)
    if missing:
        books.omit.add(target)
    app = workflow(books, entry)
    out = await app.execute_order(ORDER, sync_treasury=target == FIN)
    assert out["status"] == ("UNVERIFIED" if missing else "POSTED")
    assert books.attempts == ([ERP] if target == ERP else [ERP, FIN])
    assert not books.voids and books.trace[-1] == ("read", target)
    assert app.audit_ledger.list_bundles()[-1].outcome == out["status"]


@pytest.mark.asyncio
async def test_swarm_handoffs_precede_actions_and_survive_budget_exhaustion(books):
    app = workflow(books, swarm.BeeBridgeSwarmOrchestrator)
    books.after = lambda target: app.infra.budget.add(50000) if target == ERP else None

    async def record(event, data):
        if event == "swarm_handoff":
            books.trace.append((data["to_role"], data["event"]))

    out = await app.execute_order(ORDER, hooks=wf.WorkflowHooks(publish_event=record))
    assert out["status"] == "POSTED"
    assert books.trace.index(("runner", "SYNC_TREASURY")) < books.trace.index(("write", FIN))
    assert [(h["from"], h["to"]) for h in out["role_handoffs"]] == [
        ("leader", "guardian"), ("guardian", "runner"), ("runner", "scout"), ("scout", "auditor"),
        ("auditor", "leader"), ("leader", "guardian"), ("guardian", "runner"),
        ("runner", "scout"), ("scout", "auditor"),
    ]
    assert books.trace.count(("read", ERP)) >= 3
    assert out["budget_remaining"] == 0 and app.audit_ledger.verify_audit_chain()


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ENTRIES)
async def test_scope_cannot_expand_after_approval_or_rejection(books, entry):
    app = workflow(books, entry)
    high = dict(ORDER, amount=63000)
    pending = await app.execute_order(high, sync_treasury=False)
    iid = pending["interrupt_id"]
    await app.checkpointer.aresume_from_interrupt(iid, "APPROVE", "test-approver")
    result = await app.execute_order(high, sync_treasury=True, approved_interrupt_id=iid)
    assert result["status"] == "REVIEW_REQUIRED"
    assert books.attempts == books.voids == []


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["erp", "both"])
async def test_manual_mcp_cannot_void_by_key_even_with_forged_ownership(books, target):
    books.rows[ERP] = [row(ERP)]
    gw = gateway(books)
    out = await gw.legacy_server.call_tool("erp.void_voucher", dict(
        idempotency_key="SIM-A", target=target, owned=[["erp", "7"]], approved=True,
    ))
    assert (out["status"], books.voids) == ("REVIEW_REQUIRED", [])
    assert books.rows[ERP][0]["status"] == "POSTED"
    assert gw.audit_ledger.list_bundles()[-1].outcome == "REVIEW_REQUIRED"


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["amount", "vendor", "missing", "wrong_tax", "truncated"])
async def test_mcp_no_false_rollback_or_funds_without_verified_erp(books, bad):
    books.rows[ERP] = [] if bad == "missing" else [row(ERP)]
    if bad in ("amount", "vendor", "wrong_tax"):
        books.rows[ERP][0].update({"amount": {"amount": 123.41}, "vendor": {"vendor": "B"},
                                   "wrong_tax": {"tax_id": "T02"}}[bad])
    if bad == "truncated":
        books.incomplete.add(ERP)
    books.void_mode = {ERP: "zero", FIN: "zero"}
    out = await gateway(books).legacy_server.call_tool("finance.reconcile_ledger", CHECK)
    assert out["status"] in ("REVIEW_REQUIRED", "UNVERIFIED"), (out, books.trace, books.rows)
    assert books.attempts == books.voids == []


@pytest.mark.asyncio
async def test_mcp_reads_both_ledgers_again_instead_of_key_cache(books):
    books.rows = {ERP: [row(ERP)], FIN: [row(FIN)]}
    gw = gateway(books)
    call = gw.legacy_server.call_tool
    out = await call("finance.reconcile_ledger", dict(CHECK, sync_treasury=False))
    assert out["status"] == "RECONCILED" and out["reconciliation_rate"] == 1
    assert (await call("finance.reconcile_ledger", dict(CHECK, vendor="B")))["status"] == "REVIEW_REQUIRED"
    books.rows[FIN][0]["status"] = "VOIDED"
    assert (await call("finance.reconcile_ledger", CHECK))["status"] == "REVIEW_REQUIRED"
    assert books.attempts == books.voids == []


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", [False, True])
async def test_mcp_can_sync_once_after_verified_creation(books, lost):
    gw = gateway(books)
    assert (await gw.erp_create_voucher(**ORDER))["status"] == "POSTED"
    if lost:
        books.lost.add(FIN)
        books.omit.add(FIN)
    out = await gw.legacy_server.call_tool("finance.reconcile_ledger", CHECK)
    assert out["status"] == ("UNVERIFIED" if lost else "RECONCILED")
    again = await gw.finance_reconcile_ledger(**CHECK)
    assert again["status"] in (("UNVERIFIED", "REVIEW_REQUIRED") if lost else ("RECONCILED",))
    assert books.attempts == [ERP, FIN] and books.voids == []


@pytest.mark.asyncio
async def test_existing_erp_is_not_an_authorization_for_mcp_sync(books):
    books.rows[ERP] = [row(ERP)]
    out = await gateway(books).finance_reconcile_ledger(**CHECK)
    assert out["status"] in ("REVIEW_REQUIRED", "UNVERIFIED")
    assert books.attempts == books.voids == []


class Permit:
    """Offline evidence service, kept across engine restarts."""
    def __init__(self, plan):
        self.plan = plan
        self.claims = []

    def lookup(self, key):
        return self.plan

    def consume(self, plan):
        if self.claims or self.plan != plan:
            return False
        self.claims.append(plan)
        return True


def proof():
    from packages.openjiuwen_legacy_mcp.compensation import Creation, VoidPlan
    return VoidPlan("R", "SIM-A", "Vendor-A", 12340, "T01", (
        Creation("erp", ERP, "7"), Creation("treasury", FIN, "9"),
    ), complete=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("mode", ["ok", "zero", "lie", "wrong", "vendor", "timeout", "already"])
async def test_void_in_reverse_with_independent_read_after_every_attempt(books, entry, mode):
    app = workflow(books, entry)
    engine = getattr(app, "engine", app)
    engine.void_authority = Permit(proof())
    books.void_mode[ERP] = mode
    out = await app.execute_order(ORDER, run_id="R")
    expected = "ROLLED_BACK" if mode in ("ok", "already") else "REVIEW_REQUIRED"
    assert out["status"] == expected and out["reconciliation_rate"] == 0.0
    assert books.voids == [(FIN, "9"), (ERP, "7")]
    assert [step["target"] for step in out["rollback_steps"]] == ["treasury", "erp"]
    assert books.trace.index(("void", FIN)) < books.trace.index(("void", ERP))
    assert ("read", FIN) in books.trace[books.trace.index(("void", FIN))+1:books.trace.index(("void", ERP))]
    assert ("read", ERP) in books.trace[books.trace.index(("void", ERP))+1:]
    assert engine.audit_ledger.list_bundles()[-1].outcome == expected
    if entry is swarm.BeeBridgeSwarmOrchestrator:
        assert [h["from"] for h in out["role_handoffs"] if h["event"] == "VOID_OWNED"] == ["guardian"] * 2
    restarted = workflow(books, wf.BeeBridgeWorkflowEngine)
    restarted.void_authority = engine.void_authority
    replay = await restarted.void_voucher("SIM-A")
    assert replay["status"] == expected
    assert books.voids == [(FIN, "9"), (ERP, "7")]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["timeout", "zero", "wrong"])
async def test_unresolved_downstream_blocks_erp_void(books, mode):
    app = workflow(books, wf.BeeBridgeWorkflowEngine)
    app.void_authority = Permit(proof())
    books.void_mode[FIN] = mode
    out = await app.execute_order(ORDER, run_id="R")
    assert out["status"] == "REVIEW_REQUIRED"
    assert books.voids == [(FIN, "9")]
    assert books.rows[ERP] == [row(ERP)]
    assert [step["target"] for step in out["rollback_steps"]] == ["treasury", "erp"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["run", "id", "source", "incomplete", "missing", "duplicate", "unknown"])
async def test_even_permit_cannot_override_missing_or_wrong_proof(books, bad):
    plan = proof()
    if bad == "run":
        plan = replace(plan, run_id="old")
    if bad == "incomplete":
        plan = replace(plan, complete=False)
    if bad in ("id", "source"):
        change = {"rowid": "42"} if bad == "id" else {"source": ERP}
        plan = replace(plan, created=(plan.created[0], replace(plan.created[1], **change)))
    if bad == "missing":
        plan = replace(plan, created=plan.created[:1])
    if bad == "duplicate":
        plan = replace(plan, created=plan.created + plan.created[:1])
    if bad == "unknown":
        books.omit.add(FIN)
        books.lost.add(FIN)
    engine = workflow(books, wf.BeeBridgeWorkflowEngine)
    engine.void_authority = Permit(plan)
    out = await engine.execute_order(dict(ORDER, owned=True), run_id="R")
    assert out["status"] in ("REVIEW_REQUIRED", "UNVERIFIED")
    assert books.voids == engine.void_authority.claims == []


def test_db_zero_affected_must_identify_the_single_object(monkeypatch):
    class DB:
        rowcount = 0

        def cursor(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def execute(self, sql, values):
            self.sql, self.values = sql, values

        def close(self):
            pass

    db = DB()
    monkeypatch.setattr(adapter, "_connect_mariadb", lambda db_name: db)
    result = adapter.void_dolibarr_record("test", "SIM-A", rowid="7", expected=ORDER)
    assert result["affected"] == 0 and result["rowid"] == "7" and result["status"] != "VOIDED"
    assert "rowid" in db.sql and "7" in map(str, db.values) and "Vendor-A" in db.values

@pytest.mark.asyncio
async def test_restart_reloads_consumed_plan_and_never_repeats_void(books, tmp_path):
    import json
    from dataclasses import asdict
    from packages.openjiuwen_legacy_mcp.compensation import Creation, VoidPlan

    class FilePermit:
        path = tmp_path / "permit.json"

        def lookup(self, key):
            data = json.loads(self.path.read_text())["plan"]
            data["created"] = tuple(Creation(**r) for r in data["created"])
            return VoidPlan(**data)

        def consume(self, plan):
            data = json.loads(self.path.read_text())
            if data["consumed"] or plan != self.lookup(plan.key):
                return False
            data["consumed"] = True
            self.path.write_text(json.dumps(data))
            return True

    FilePermit.path.write_text(json.dumps(dict(plan=asdict(proof()), consumed=False)))
    engine = workflow(books, wf.BeeBridgeWorkflowEngine)
    engine.void_authority = FilePermit()
    books.void_mode[ERP] = "timeout"
    assert (await engine.execute_order(ORDER, run_id="R"))["status"] == "REVIEW_REQUIRED"
    assert json.loads(FilePermit.path.read_text())["consumed"]
    del engine
    restarted = workflow(books, wf.BeeBridgeWorkflowEngine)
    restarted.void_authority = FilePermit()
    assert (await restarted.void_voucher("SIM-A"))["status"] == "REVIEW_REQUIRED"
    books.rows[ERP][0]["status"] = "VOIDED"  # original timed-out change becomes visible
    assert (await restarted.void_voucher("SIM-A"))["status"] == "ROLLED_BACK"
    assert books.voids == [(FIN, "9"), (ERP, "7")]
    books.incomplete.add(FIN)
    assert (await restarted.void_voucher("SIM-A"))["status"] == "REVIEW_REQUIRED"


@pytest.mark.asyncio
async def test_previously_voided_owned_record_only_reads(books):
    engine = workflow(books, wf.BeeBridgeWorkflowEngine)
    engine.void_authority = Permit(proof())
    books.rows = {target: [row(target, status="VOIDED")] for target in (ERP, FIN)}
    assert (await engine.void_voucher("SIM-A"))["status"] == "ROLLED_BACK"
    assert books.trace == [("read", ERP), ("read", FIN)]
    assert engine.void_authority.claims == []


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ENTRIES)
async def test_rejection_cannot_reach_runner(books, entry):
    app = workflow(books, entry)
    high = dict(ORDER, amount=63000)
    iid = (await app.execute_order(high))["interrupt_id"]
    await app.checkpointer.aresume_from_interrupt(iid, "REJECT", "test-approver")
    out = await app.execute_order(high, approved_interrupt_id=iid)
    assert out["status"] == "REVIEW_REQUIRED"
    assert books.trace == []


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ENTRIES)
async def test_approved_scope_still_allows_funds(books, entry):
    app = workflow(books, entry)
    high = dict(ORDER, amount=63000)
    books.tamper = {ERP: dict(amount=63000), FIN: dict(amount=63000)}
    iid = (await app.execute_order(high))["interrupt_id"]
    await app.checkpointer.aresume_from_interrupt(iid, "APPROVE", "test-approver")
    out = await app.execute_order(high, approved_interrupt_id=iid)
    assert out["status"] == "POSTED"
    assert books.attempts == [ERP, FIN]


@pytest.mark.asyncio
async def test_no_key_only_adapter_operations(monkeypatch):
    from packages.openjiuwen_legacy_mcp import tier1_compiled

    def forbidden(*args, **kwargs):
        pytest.fail("A bare key must not reach the ledger")

    monkeypatch.setattr(adapter, "_connect_mariadb", forbidden)
    monkeypatch.setattr(tier1_compiled, "BrowserSessionManager", forbidden)
    assert adapter.void_dolibarr_record("test", "SIM-A")["affected"] == 0
    result = await adapter.void_dolibarr_record_via_ui(ERP, "SIM-A", vault=None, secret_handle=None)
    assert result["affected"] is None and result["action_sent"] is False and result["status"] != "VOIDED"


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [None, "rowid", "vendor", "status"])
async def test_ui_void_scopes_one_record_and_checks_its_fields(monkeypatch, changed):
    from packages.openjiuwen_legacy_mcp import tier1_compiled
    clicks = []
    record = row(ERP)
    if changed:
        record[changed] = {"rowid": 9, "vendor": "other", "status": "VOIDED"}[changed]

    class Page:
        def on(self, event, callback):
            if event == "request":
                self.request = callback

        def remove_listener(self, event, callback):
            pass

        async def goto(self, url, **kwargs):
            self.url = url
            return SimpleNamespace(ok=True)

        def locator(self, selector):
            self.selector = selector
            return self

        async def count(self):
            return 1

        async def click(self):
            clicks.append(self.selector)
            self.url += "&action=edit"

        async def evaluate(self, script, binding):
            assert binding["edit"] == self.url and binding["id"] == "7"
            assert binding["key"] == "SIM-A" and binding["vendor"] == "Vendor-A"
            assert binding["tax"] == "T01" and binding["minor"] == 12340
            if binding["save"]:
                clicks.append("save")
                record["status"] = "VOIDED"
                self.url = binding["card"]
                self.request(SimpleNamespace(method="POST", url=self.url))
            return True

        async def wait_for_url(self, url, **kwargs):
            assert self.url == url

        async def wait_for_load_state(self, *args):
            pass

    @asynccontextmanager
    async def browser(**kwargs):
        yield Page()

    async def card(page, **kwargs):
        return dict(record)

    monkeypatch.setattr(tier1_compiled, "BrowserSessionManager", browser)
    monkeypatch.setattr(adapter, "parse_dolibarr_card_from_page", card)
    result = await adapter.void_dolibarr_record_via_ui(ERP, "SIM-A", vault=None, secret_handle=None,
                                                       rowid="7", expected=ORDER)
    assert len(clicks) == (0 if changed else 2)
    assert result["rowid"] == "7" and result["affected"] is None
    assert result["action_sent"] is (not changed)
    assert result["status"] == ("UNVERIFIED" if changed else "VOIDED")

@pytest.mark.asyncio
async def test_dolibarr_form_must_bind_to_approved_card_before_change_and_save(monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from playwright.async_api import async_playwright
    from packages.openjiuwen_legacy_mcp import tier1_compiled

    card = f"{ERP}/societe/card.php?socid=7"
    form = f"""<form name="formsoc" method="post" action="{card}">
        <input type="hidden" name="socid" value="7">
        <input type="hidden" name="action" value="update">
        <input name="name" value="Vendor-A"><input name="name_alias" value="SIM-A">
        <input name="capital" value="123.40"><input name="idprof1" value="T01">
        <select name="status" onchange="console.log('changed')">
            <option selected value="1">Active</option><option value="0">Closed</option>
        </select><input type="submit" name="save" value="Save"></form>"""
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()
        page.set_default_timeout(3000)
        changes, posts = [], []
        page.on("console", lambda msg: changes.append(msg.text) if msg.text == "changed" else None)

        async def respond(route):
            request = route.request
            if request.method == "POST":
                posts.append((request.url, parse_qs(request.post_data)))
            detail = f"""<span class="banner-object-name-alias">SIM-A</span>
                <div class="arearef"><span class="refid">Vendor-A</span></div>
                <div class="statusref"><span class="badge-status">{"Closed" if posts else "Active"}</span></div>
                <table class="tableforfield"><tr><td>Capital</td><td>123.40</td></tr>
                <tr><td>Tax</td><td>T01</td></tr></table>
                <a class="butAction" href="{card}&amp;action=edit">Edit</a>"""
            is_edit = "action" in parse_qs(urlsplit(request.url).query)
            await route.fulfill(body=edit if is_edit else detail, content_type="text/html")

        @asynccontextmanager
        async def session(**kwargs):
            yield page

        await page.route("**/*", respond)
        monkeypatch.setattr(tier1_compiled, "BrowserSessionManager", session)
        cases = {
            "valid": form,
            "other": form.replace("socid=7", "socid=8").replace('value="7"', 'value="8"'),
            "action": form.replace("socid=7", "socid=8"),
            "hidden": form.replace('value="7"', 'value="8"'),
            "duplicate": form.replace("</form>", '<input name="socid" value="7"></form>'),
            "alias_id": form.replace("</form>", '<input name="id" value="8"></form>'),
            "override": form.replace('name="save"', 'name="save" formaction="/other"'),
            "method": form.replace('method="post"', 'method="get"'),
            "submit_method": form.replace('name="save"', 'name="save" formmethod="get"'),
            "order": form.replace("SIM-A", "SIM-B"),
            "vendor": form.replace("Vendor-A", "Vendor-B"),
            "tax": form.replace("T01", "T02"),
            "amount": form.replace("123.40", "123.41"),
            "extra_status": '<select name="status"></select>' + form,
            "extra_save": '<input type="submit" name="save">' + form,
            "extra_form": form + form,
            "external": form.replace('name="save"', 'form="unknown" name="save"'),
            "drift": form.replace("console.log", "this.form.action='/other'; console.log"),
            "drift_vendor": form.replace("console.log", "this.form.elements.name.value='B'; console.log"),
        }
        try:
            for case, edit in cases.items():
                changes.clear()
                posts.clear()
                result = await adapter.void_dolibarr_record_via_ui(
                    ERP, "SIM-A", rowid="7", expected=ORDER, vault=None, secret_handle=None,
                    check_write=lambda: None,
                )
                if case == "valid":
                    assert len(posts) == 1 and posts[0][0] == card
                    assert posts[0][1]["socid"] == ["7"] and posts[0][1]["status"] == ["0"]
                    assert result["affected"] is None and result["status"] == "VOIDED"
                    assert result["action_sent"] is True and result["observed_status"] == "VOIDED"
                else:
                    assert not posts and result["affected"] is None and result["action_sent"] is False, case
                    assert changes == (["changed"] if case.startswith("drift") else []), case
        finally:
            await browser.close()


@pytest.mark.asyncio
async def test_reverse_list_rejects_out_of_order_execution(books):
    from packages.openjiuwen_legacy_mcp.reconciler import SagaCompensator

    plan = proof()
    rows = {"erp": EvidenceRows([row(ERP)], complete=True), "treasury": EvidenceRows([row(FIN)], complete=True)}
    saga = SagaCompensator.prepare(Permit(plan), "R", ORDER, {"erp": ERP, "treasury": FIN}, rows)
    assert saga.authorize(rows) == plan.created[1]

    async def forbidden(item):
        pytest.fail("An ERP action cannot use the treasury authorization")

    with pytest.raises(ValueError):
        await saga.attempt(plan.created[0], forbidden)


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ENTRIES)
async def test_receipt_missing_does_not_even_enter_reverse_list(books, entry):
    app = workflow(books, entry)
    engine = getattr(app, "engine", app)
    engine.void_authority = Permit(proof())
    books.lost.add(FIN)
    out = await app.execute_order(ORDER, run_id="R")
    assert out["status"] == "REVIEW_REQUIRED"
    assert books.voids == out["rollback_steps"] == engine.void_authority.claims == []


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ENTRIES)
async def test_scope_changes_between_guardian_and_runner_fail_closed(books, entry):
    app = workflow(books, entry)
    engine = getattr(app, "engine", app)

    async def redirect(event, data):
        if event == "swarm_handoff" and data.get("event") == "SYNC_TREASURY":
            engine.treasury_url = "https://unapproved.invalid"

    out = await app.execute_order(ORDER, hooks=wf.WorkflowHooks(publish_event=redirect))
    assert out["status"] == "REVIEW_REQUIRED"
    assert books.attempts == [ERP] and not books.voids


@pytest.mark.asyncio
async def test_swarm_only_runner_writes_and_scout_reads_after_void(books):
    app = workflow(books, swarm.BeeBridgeSwarmOrchestrator)
    app.engine.void_authority = Permit(proof())

    async def track(event, data):
        if event == "swarm_handoff":
            books.trace.append(("role", data["to_role"]))

    out = await app.execute_order(ORDER, run_id="R", hooks=wf.WorkflowHooks(publish_event=track))
    role = None
    voided = False
    for kind, value in books.trace:
        if kind == "role":
            role = value
        elif kind in ("write", "void"):
            assert role == "runner"
            voided |= kind == "void"
        elif voided:
            assert role == "scout"
    assert out["status"] == "ROLLED_BACK" and role == "auditor"
    assert books.attempts == [ERP, FIN] and books.voids == [(FIN, "9"), (ERP, "7")]


@pytest.mark.asyncio
async def test_healed_submission_timeout_uses_read_only_recovery(books, monkeypatch):
    first = wf.Tier1CompiledExecutor.execute
    count = 0

    async def drift_once(self, run, skill, *args, **kwargs):
        nonlocal count
        count += 1
        if count == 1:
            self.write_phase = "PRE_SUBMIT"
            raise wf.LocatorNotFoundError("drift before submit", {"failed_step": 2})
        return await first(self, run, skill, *args, **kwargs)

    async def capture(*args, **kw):
        return SimpleNamespace(snapshot_id="offline", som_marks=[], som_screenshot_b64="")

    async def propose(*args, **kw):
        from packages.openjiuwen_legacy_mcp.tier2_multimodal import PlanPatch
        return PlanPatch(patch_id="P", level="L1_locator", updated_selector="#submit")

    async def verify(*args, **kw):
        from packages.twin_sandbox.twin_runner import VerificationReport
        return VerificationReport(status="VERIFIED_READY_FOR_APPROVAL", passed_count=3,
                                  total_count=3, outbound_prod_calls=0)

    drift_once.supports_write_gate = True
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", drift_once)
    monkeypatch.setattr(wf, "capture_live_twin_snapshot", capture)
    monkeypatch.setattr(wf, "Tier2MultimodalHealer", lambda: None)
    monkeypatch.setattr(wf, "ShadowTwinSandbox", lambda **kw: SimpleNamespace(
        run_offline_healing=propose, verify_patch_in_twin=verify))
    books.lost.add(ERP)
    books.omit.add(ERP)
    out = await workflow(books, wf.BeeBridgeWorkflowEngine).execute_order(ORDER)
    assert out["status"] == "UNVERIFIED" and books.trace[-1] == ("read", ERP)
    assert count == 2 and out["twin_state"] == "VERIFIED"
    assert books.attempts == [ERP] and books.voids == []


@pytest.mark.asyncio
@pytest.mark.parametrize("alias", [ERP, "https://ERP.INVALID:443/", "https://erp.invalid././", "DB"])
async def test_mcp_requires_independent_ledgers(books, monkeypatch, alias):
    if alias == "DB":
        gw = gateway(books)
        gw.engine.db_oracle_mode = True
        monkeypatch.setattr(wf, "TREASURY_DB_NAME", wf.ERP_DB_NAME.upper())
        monkeypatch.setattr(wf, "query_dolibarr_records", lambda db, key: [row(ERP)])
    else:
        books.config["treasury_url"] = alias
        gw = gateway(books)
        books.rows[ERP] = [row(ERP)]
        books.rows[gw.treasury_url] = books.rows[ERP]
    out = await gw.legacy_server.call_tool("finance.reconcile_ledger", CHECK)
    assert out["status"] == "REVIEW_REQUIRED"
    assert books.attempts == books.voids == []


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ENTRIES)
async def test_sync_cannot_write_when_ledgers_alias(books, entry):
    books.config["treasury_url"] = ERP
    out = await workflow(books, entry).execute_order(ORDER)
    assert out["status"] == "REVIEW_REQUIRED"
    assert books.attempts == books.voids == []


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["redirect", "rowid", "vendor", "amount", "tax_id", "missing", "ok"])
async def test_profile_preclick_binding_with_real_dom(change, monkeypatch, tmp_path):
    from apps.ops_console.backend import api, execution_service as svc
    from packages.openjiuwen_legacy_mcp.compensation import Creation, VoidPlan
    from packages.openjiuwen_legacy_mcp import ui_profile_adapter as ui
    from packages.twin_sandbox.profiles import load_target_profile

    prof = load_target_profile("legacy-expense-portal")
    url = ERP + "/expense/detail.html?id=7"
    writes, reads = [], []
    record = row(ERP, detail_url=url)
    receipt = dict(run_id="R", reconcile_checks={"submitted": True}, detail_url=url,
                   ui_rows=EvidenceRows([record], complete=True))
    plan = VoidPlan("R", "SIM-A", "Vendor-A", 12340, "T01",
                    (Creation(prof.profile_id, ERP + prof.entry_path, "7"),), True)
    monkeypatch.setattr(api, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(api, "WEB_VOID_AUTHORITY", Permit(plan), raising=False)

    async def read(*args, **kwargs):
        reads.append("read")
        observed = dict(record, status="VOIDED" if writes == ["id=7"] else "POSTED")
        return EvidenceRows([observed], complete=True)

    async def serve(route):
        posted = route.request.method == "POST"
        if posted:
            writes.append(route.request.post_data)
        status = "VOIDED" if posted else "POSTED"
        rid = "8" if change == "rowid" else "7"
        replacement = url.replace("id=7", "id=8") if change == "redirect" else url
        fields = (f'<span id="detail-vendor-name">{"Vendor-B" if change == "vendor" else "Vendor-A"}</span>'
                  f'<span id="detail-expense-amount">{"123.41" if change == "amount" else "123.40"}</span>'
                  f'<span id="detail-cost-center">{"T02" if change == "tax_id" else "T01"}</span>')
        html = f"""<script>history.replaceState(null,"","{replacement}")</script>
            <div id="expense-receipt" data-ticket-no="SIM-A" data-status="{status}">
              <span id="detail-ticket-no">SIM-A</span><span id="detail-status">{status}</span>
              {fields if change != "missing" else ""}
              <form method="post" action="/expense/void"><input type="hidden" name="id" value="{rid}">
              <button type="submit" id="btn-void-expense">Void</button></form>
            </div>"""
        await route.fulfill(content_type="text/html", body=html)

    managed = ui.managed_playwright_browser

    @asynccontextmanager
    async def browser(**kwargs):
        async with managed(headless=True) as session:
            await session[2].route("**/*", serve)
            yield session

    async def publish(*args):
        pass

    monkeypatch.setattr(ui, "managed_playwright_browser", browser)
    monkeypatch.setattr(svc, "query_profile_records_via_ui", read)
    status, steps = await svc._compensate_profile(prof, ERP, ORDER, receipt, None, None, True, publish)
    assert writes == (["id=7"] if change == "ok" else [])
    assert status == ("ROLLED_BACK" if change == "ok" else "REVIEW_REQUIRED")
    assert reads == ["read", "read"]
    if change == "ok":
        assert steps[0]["result"]["rowid"] == "7"
    elif change == "rowid":
        assert steps[0]["result"].get("rowid") != "7"


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("recipient", ["scout", "auditor"])
async def test_scope_changes_around_readback(books, entry, recipient):
    app = workflow(books, entry)
    engine = getattr(app, "engine", app)

    async def redirect(event, data):
        if event == "swarm_handoff" and data.get("to_role") == recipient:
            engine.erp_url = "https://other.invalid"

    out = await app.execute_order(ORDER, sync_treasury=False, hooks=wf.WorkflowHooks(publish_event=redirect))
    assert out["status"] == "REVIEW_REQUIRED"
    assert books.attempts == [ERP] and books.voids == []


@pytest.mark.asyncio
async def test_missing_mcp_skill_resource_uses_baseline(books):
    import json
    from mcp.shared.memory import create_connected_server_and_client_session

    async with create_connected_server_and_client_session(mcp.create_official_mcp_server(gateway(books))) as session:
        out = await session.read_resource("beebridge://skills/dolibarr-erp-sync")
    assert json.loads(out.contents[0].text)["target_url"] == ERP + "/societe/card.php?leftmenu=thirdparties&action=create"


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("kind", ["target", "goto"])
async def test_wrong_saved_skill_cannot_navigate_other_ledger(books, entry, kind):
    app = workflow(books, entry)
    engine = getattr(app, "engine", app)
    skill = adapter.build_dolibarr_baseline_skill(ERP)
    if kind == "goto":
        skill.steps.insert(0, skill.steps[0].model_copy(update=dict(
            step_id=0, action="goto", selector="https://other.invalid/create",
        )))
    else:
        skill.target_url = "https://other.invalid/societe/card.php?leftmenu=thirdparties&action=create"
    compiled = engine.skills_root / "dolibarr-erp-sync" / "compiled_skill.json"
    compiled.parent.mkdir(parents=True, exist_ok=True)
    compiled.write_text(skill.model_dump_json(), encoding="utf8")
    out = await app.execute_order(ORDER)
    assert out["status"] == "REVIEW_REQUIRED"
    assert books.attempts == books.voids == []


@pytest.mark.asyncio
async def test_healed_replay_rejects_misdirected_skill(books, monkeypatch):
    first = wf.Tier1CompiledExecutor.execute
    calls = []

    async def drift(self, run, skill, *args, **kwargs):
        calls.append(skill.target_url)
        if len(calls) == 1:
            self.write_phase = "PRE_SUBMIT"
            raise wf.LocatorNotFoundError("drift", {"failed_step": 2})
        return await first(self, run, skill, *args, **kwargs)

    async def heal(self, page, recorder, skill, *args):
        return wf.TwinHealOutcome(adapter.build_dolibarr_baseline_skill("https://other.invalid"))

    drift.supports_write_gate = True
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", drift)
    monkeypatch.setattr(wf.BeeBridgeWorkflowEngine, "_capture_and_heal_in_shadow_twin", heal)
    out = await workflow(books, wf.BeeBridgeWorkflowEngine).execute_order(ORDER)
    assert out["status"] == "REVIEW_REQUIRED"
    assert len(calls) == 1 and not books.attempts


@pytest.mark.asyncio
async def test_treasury_translates_all_navigation_steps(books, monkeypatch):
    app = workflow(books, wf.BeeBridgeWorkflowEngine)
    skill = adapter.build_dolibarr_baseline_skill(ERP)
    skill.steps.insert(0, skill.steps[0].model_copy(update=dict(
        step_id=0, action="goto", selector=skill.target_url,
    )))
    app._active_skill = skill
    first = wf.Tier1CompiledExecutor.execute
    navigations = []

    async def tracked(self, run, skill, *args, **kwargs):
        navigations.append((skill.target_url, skill.steps[0].selector))
        return await first(self, run, skill, *args, **kwargs)

    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", tracked)
    out = await app.execute_order(ORDER)
    assert out["status"] == "POSTED"
    assert navigations[1][0].startswith(FIN) and navigations[1][1] == navigations[1][0]


@pytest.mark.asyncio
async def test_mcp_continuation_cannot_change_database_after_erp_creation(books, monkeypatch):
    gw = gateway(books)
    gw.engine.db_oracle_mode = True

    def read(db, key):
        return [dict(r) for r in books.rows[ERP if db == wf.ERP_DB_NAME else FIN]]

    monkeypatch.setattr(wf, "query_dolibarr_records", read)
    assert (await gw.erp_create_voucher(**ORDER))["status"] == "POSTED"
    monkeypatch.setattr(wf, "TREASURY_DB_NAME", "another_fixture")
    out = await gw.finance_reconcile_ledger(**CHECK)
    assert out["status"] == "REVIEW_REQUIRED"
    assert books.attempts == [ERP] and not books.voids
