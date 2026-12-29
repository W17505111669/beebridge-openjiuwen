"""Offline order evidence tests. Only browser/DB I/O is substituted."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from web_permits import permit

from packages.openjiuwen_legacy_mcp import dolibarr_adapter as adapter, tier1_compiled, workflow_engine as wf
from packages.openjiuwen_legacy_mcp.errors import ReconciliationFailedError
from packages.openjiuwen_legacy_mcp.reconciler import BusinessReconciler
from packages.swarm_agents import swarmflow_entry as swarm


def test_one_order_one_verified_row():
    from packages.openjiuwen_legacy_mcp.order_evidence import judge

    x = dict(idempotency_key="O1", vendor="A", amount_minor=12340, tax_id="T")
    r = dict(x, rowid=7, status="POSTED")
    assert judge(x, [r], complete=True) == "VERIFIED"
    assert judge(x, [r, dict(r, rowid=8)], complete=True) == "REVIEW_REQUIRED"
    assert judge(x, [dict(r, vendor="B")], complete=True) == "REVIEW_REQUIRED"
    assert judge(x, [r], complete=False) == "UNVERIFIED"
    assert judge(x, [dict(r, status="UNKNOWN")], complete=True) == "UNVERIFIED"


ORDER = dict(idempotency_key="O1", vendor="A", amount=123.40, tax_id="T")
ROW = dict(ORDER, rowid=7, status="POSTED")
ERP, FIN = "https://erp.invalid", "https://treasury.invalid"


class Read(list):
    def __init__(self, *rows, complete=True):
        super().__init__(rows)
        self.complete = complete


def test_repeated_id_must_have_identical_facts():
    from packages.openjiuwen_legacy_mcp.order_evidence import judge

    x = dict(idempotency_key="O1", customer_id="C9", order_date="2026-12-01", amount_minor=12340)
    r = dict(x, rowid=7, status="POSTED")
    assert judge(x, [r, dict(r)], complete=True) == "VERIFIED"
    assert judge(x, [r, dict(r, customer_id="C8")], complete=True) == "UNVERIFIED"
    assert judge(x, [dict(r, order_date="2026-12-02")], complete=True) == "REVIEW_REQUIRED"
    assert judge(x, [dict(r, customer_id="C8")], complete=True) == "REVIEW_REQUIRED"
    for missing in ({"rowid": 0}, {"idempotency_key": ""}, {"amount_minor": None}):
        assert judge(x, [dict(r, **missing)], complete=True) == "UNVERIFIED"


@pytest.mark.parametrize("rows, verdict", [
    (Read(ROW, dict(ROW, rowid=8)), "REVIEW_REQUIRED"),
    (Read(dict(ROW, vendor="B")), "REVIEW_REQUIRED"),
    (Read(dict(ROW, tax_id="X")), "REVIEW_REQUIRED"),
    (Read(dict(ROW, amount="123.41")), "REVIEW_REQUIRED"),
    (Read(dict(ROW, status="VOIDED")), "REVIEW_REQUIRED"),
    (Read(dict(ROW, amount="123.4000001")), "UNVERIFIED"),
    (Read(dict(ROW, amount=None)), "UNVERIFIED"),
    (Read(dict(ROW, amount="NaN")), "UNVERIFIED"),
    (Read(dict(ROW, tax_id="")), "UNVERIFIED"),
    (Read(dict(ROW, vendor=None)), "UNVERIFIED"),
    (Read(dict(ROW, rowid=None)), "UNVERIFIED"),
    (Read(ROW, complete=False), "UNVERIFIED"),
    (Read(), "UNVERIFIED"),
])
@pytest.mark.parametrize("target", ["erp", "treasury"])
def test_legacy_reconciler_checks_each_ledger(target, rows, verdict):
    erp, fin = (rows, None) if target == "erp" else (Read(ROW), rows)
    with pytest.raises(ReconciliationFailedError) as failure:
        BusinessReconciler().reconcile(ORDER, erp, fin, compare_vendor=False)
    assert failure.value.details["status"] == verdict


def test_expense_compatibility_still_rejects_duplicates_and_incomplete_views():
    ticket = dict(ORDER, status="POSTED")
    for rows in ([ticket, dict(ticket)], Read(ticket, complete=False), [dict(ticket, vendor="B")]):
        with pytest.raises(ReconciliationFailedError):
            BusinessReconciler().reconcile(ORDER, rows, compare_vendor=True)


CARD = dict(alias="O1", vendor="A", statusClass="badge-status4", statusText="Open",
            capitalText="123.40", profId1Text="T")


@pytest.mark.asyncio
@pytest.mark.parametrize("change,field,want", [
    (dict(alias=""), "idempotency_key", ""),
    (dict(statusClass="", statusText=""), "status", "UNKNOWN"),
    (dict(statusClass="", statusText="not open"), "status", "UNKNOWN"),
    (dict(statusText="error"), "status", "UNKNOWN"),
    (dict(statusText="Closed"), "status", "UNKNOWN"),
    (dict(capitalText="bad"), "amount", None),
    (dict(capitalText="123.40000000000000001"), "amount", None),
    (dict(capitalText="12,34"), "amount", None),
    (dict(capitalText="1,234.56"), "amount", 1234.56),
])
async def test_card_never_invents_business_facts(change, field, want):
    async def read(_script):
        return dict(CARD, **change)

    page = SimpleNamespace(url=f"{ERP}/societe/card.php?socid=7", evaluate=read)
    row = await adapter.parse_dolibarr_card_from_page(page, expected_key="O1")
    assert row[field] == want


def listing(ids, *, next_page=None, last=False, loaded=True):
    more = f"{ERP}/societe/list.php?search_status=-1&page={next_page}"
    return dict(links=[f"{ERP}/societe/card.php?socid={i}" for i in ids],
                next=more if next_page is not None else "", last=last, loaded=loaded)


async def read_pages(monkeypatch, pages, *, conflict=False, receipt=""):
    class Page:
        calls = 0

        async def goto(self, url, **kwargs):
            self.url = url
            return SimpleNamespace(ok=True)

        async def evaluate(self, script):
            qs = parse_qs(urlsplit(self.url).query)
            if "socid" not in qs:
                return pages[int(qs.get("page", ["0"])[0])]
            key = "O1" if qs["socid"][0] in ("7", "8") else "O10"
            self.calls += 1
            return dict(CARD, alias=key, vendor="B" if conflict and self.calls > 1 else "A")

    @asynccontextmanager
    async def browser(**kwargs):
        yield Page()

    monkeypatch.setattr(tier1_compiled, "BrowserSessionManager", browser)
    return await adapter.query_dolibarr_records_via_ui(
        ERP, "O1", vault=None, secret_handle=None, card_url=receipt,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("pages", [
    [listing([7, 1, 2, 3, 4, 8], last=True)],
    [listing([7, 1, 2, 3, 4], next_page=1), listing([8], last=True)],
])
async def test_list_keeps_second_id_even_with_receipt(monkeypatch, pages):
    rows = await read_pages(monkeypatch, pages, receipt=f"{ERP}/societe/card.php?socid=7")
    assert rows.complete and [r["rowid"] for r in rows] == [7, 8]
    with pytest.raises(ReconciliationFailedError) as failure:
        BusinessReconciler().reconcile(ORDER, rows)
    assert failure.value.details["status"] == "REVIEW_REQUIRED"


@pytest.mark.asyncio
async def test_cross_page_repeated_id(monkeypatch):
    pages = [listing([7], next_page=1), listing([7], last=True)]
    rows = await read_pages(monkeypatch, pages)
    assert rows.complete and len(rows) == 1
    assert BusinessReconciler().reconcile(ORDER, rows)[0] == 1.0
    conflict = await read_pages(monkeypatch, pages, conflict=True)
    assert not conflict.complete


@pytest.mark.asyncio
@pytest.mark.parametrize("page", [
    listing([7], next_page=0), listing([], last=True, loaded=False),
    listing([7]), listing([7], next_page=2),
])
async def test_unproven_tail_cannot_verify_receipt(monkeypatch, page):
    rows = await read_pages(monkeypatch, [page], receipt=f"{ERP}/societe/card.php?socid=7")
    assert rows.complete is False


@pytest.fixture
def books(tmp_path, monkeypatch):
    env = SimpleNamespace(
        before={ERP: Read(), FIN: Read()},
        after={ERP: Read(ROW), FIN: Read(dict(ROW, rowid=9))},
        writes=[], voids=[], reads=[], receipts={},
        config=dict(runtime_dir=tmp_path, skills_root=tmp_path / "skills", redis_url="",
                    erp_url=ERP, treasury_url=FIN, db_oracle_mode=False),
    )

    async def read(target, key, **kwargs):
        env.reads.append(target)
        return (env.after if target in env.writes else env.before)[target]

    async def void(target, key, **kwargs):
        env.voids.append(target)
        return dict(affected=0)

    @asynccontextmanager
    async def browser(**kwargs):
        yield SimpleNamespace(target=kwargs["dolibarr_login"]["base_url"], on=lambda *_: None)

    async def save(self, run_id, skill, page, payload, **kwargs):
        env.writes.append(page.target)
        rid = 7 if page.target == ERP else 9
        return dict(status="POSTED", did_submit=True,
                    receipt_text=env.receipts.get(page.target, f"POSTED:{page.target}/societe/card.php?socid={rid}"))

    for module in (wf, swarm):
        monkeypatch.setattr(module, "ensure_legacy_stack_ready", lambda *_: None)
        monkeypatch.setattr(module, "BrowserSessionManager", browser)
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", save)
    monkeypatch.setattr(wf, "query_dolibarr_records_via_ui", read)
    monkeypatch.setattr(wf, "void_dolibarr_record_via_ui", void)
    return env


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [wf.BeeBridgeWorkflowEngine, swarm.BeeBridgeSwarmOrchestrator])
@pytest.mark.parametrize("oracle", [True, False])
@pytest.mark.parametrize("target", [ERP, FIN])
@pytest.mark.parametrize("reference", [
    "wrong_id", "wrong_ledger", "missing_id", "duplicate_id", "valid", "lost", "plain", "plain_wrong", "random",
])
async def test_receipt_must_match_independent_ledger(books, monkeypatch, entry, oracle, target, reference):
    def db_read(db, key):
        source = {wf.ERP_DB_NAME: ERP, wf.TREASURY_DB_NAME: FIN}[db]
        books.reads.append(source)
        return (books.after if source in books.writes else books.before)[source]

    monkeypatch.setattr(wf, "query_dolibarr_records", db_read)
    books.config["db_oracle_mode"] = oracle
    other, rid = (FIN, 7) if target == ERP else (ERP, 9)
    card = f"{target}/societe/card.php"
    books.receipts[target] = {
        "wrong_id": f"POSTED:{card}?socid=8",
        "wrong_ledger": f"POSTED:{other}/societe/card.php?socid={rid}",
        "missing_id": f"POSTED:{card}?id={rid}",
        "duplicate_id": f"POSTED:{card}?socid={rid}&socid=",
        "valid": f"POSTED:{card}?socid={rid}",
        "lost": "",
        "plain": f"{card}?socid={rid}",
        "plain_wrong": f"{card}?socid=8",
        "random": "not a card",
    }[reference]
    result = await entry(**books.config).execute_order(ORDER)
    accepted = reference in {"valid", "plain", "lost"}
    assert result["status"] in ({"POSTED"} if accepted else {"UNVERIFIED", "REVIEW_REQUIRED"})
    assert result["reconciliation_rate"] == (1.0 if accepted else 0)
    assert books.writes == ([ERP, FIN] if accepted or target == FIN else [ERP])
    assert books.reads[-1] == books.writes[-1]
    assert books.voids == []


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [wf.BeeBridgeWorkflowEngine, swarm.BeeBridgeSwarmOrchestrator])
@pytest.mark.parametrize("observed, verdict", [
    (Read(ROW, dict(ROW, rowid=8)), "REVIEW_REQUIRED"),
    (Read(dict(ROW, vendor="B")), "REVIEW_REQUIRED"),
    (Read(ROW, complete=False), "UNVERIFIED"),
    (Read(), "UNVERIFIED"),
    (Read(dict(ROW, status="UNKNOWN")), "UNVERIFIED"),
])
async def test_order_stops_before_finance_without_proof(books, entry, observed, verdict):
    books.after[ERP] = observed
    result = await entry(**books.config).execute_order(ORDER)
    assert result["status"] == verdict
    assert books.writes == [ERP] and books.voids == []
    assert result["erp_rows"] == observed
    assert result["reconciliation_rate"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", [wf.BeeBridgeWorkflowEngine, swarm.BeeBridgeSwarmOrchestrator])
@pytest.mark.parametrize("initial", [Read(ROW), Read(complete=False), [], Read(ROW, dict(ROW, rowid=8))])
async def test_order_requires_complete_empty_precheck(books, entry, initial):
    books.before[ERP] = initial
    result = await entry(**books.config).execute_order(ORDER)
    assert result["status"] in ("UNVERIFIED", "REVIEW_REQUIRED")
    assert books.writes == books.voids == []


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"idempotency_key": ""}, {"tax_id": None}, {"vendor": ""}, {"amount": "123.40000000000000001"},
])
async def test_missing_input_does_not_receive_defaults(books, change):
    result = await wf.BeeBridgeWorkflowEngine(**books.config).execute_order(dict(ORDER, **change))
    assert result["status"] == "UNVERIFIED"
    assert books.writes == books.voids == []


@pytest.mark.asyncio
@pytest.mark.parametrize("initial", [Read(ROW), Read(complete=False)])
async def test_treasury_precheck_prevents_second_write(books, initial):
    books.before[FIN] = initial
    result = await wf.BeeBridgeWorkflowEngine(**books.config).execute_order(ORDER)
    assert result["status"] in ("UNVERIFIED", "REVIEW_REQUIRED")
    assert FIN not in books.writes and books.voids == []


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"vendor": "B"}, {"tax_id": "Z"}, {"amount": "123.41"}])
async def test_treasury_mismatch_never_auto_voids(books, change):
    books.after[FIN] = Read(dict(ROW, rowid=9, **change))
    result = await wf.BeeBridgeWorkflowEngine(**books.config).execute_order(ORDER)
    assert result["status"] == "REVIEW_REQUIRED"
    assert books.writes == [ERP, FIN] and books.voids == []


@pytest.mark.asyncio
@pytest.mark.parametrize("sync", [True, False])
async def test_verified_order_needs_independent_read_after_each_write(books, sync):
    result = await wf.BeeBridgeWorkflowEngine(**books.config).execute_order(ORDER, sync_treasury=sync)
    assert result["status"] == "POSTED" and result["reconciliation_rate"] == 1
    assert books.writes == ([ERP, FIN] if sync else [ERP])
    assert books.reads.count(ERP) >= 2
    assert books.reads.count(FIN) >= 2 if sync else FIN not in books.reads
    assert books.voids == []


@pytest.mark.asyncio
async def test_no_auto_replay_on_ambiguous_submit_failure(books, monkeypatch):
    async def lost_receipt(self, run_id, skill, page, payload, **kwargs):
        books.writes.append(page.target)
        raise wf.LocatorNotFoundError("submit outcome lost", {"failed_step": 11})

    async def forbid_replay(*args):
        pytest.fail("An ambiguous write must not enter automatic healing and replay")

    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", lost_receipt)
    monkeypatch.setattr(wf.BeeBridgeWorkflowEngine, "_capture_and_heal_in_shadow_twin", forbid_replay)
    books.after[ERP] = Read()
    result = await wf.BeeBridgeWorkflowEngine(**books.config).execute_order(ORDER)
    assert result["status"] == "UNVERIFIED"
    assert books.writes == [ERP] and books.voids == []


@pytest.mark.asyncio
async def test_receipt_outside_list_cannot_establish_uniqueness(monkeypatch):
    rows = await read_pages(monkeypatch, [listing([], last=True)], receipt=f"{ERP}/societe/card.php?socid=7")
    assert not rows.complete


@pytest.mark.asyncio
async def test_explicit_empty_terminal_page_can_authorize_precheck(monkeypatch):
    rows = await read_pages(monkeypatch, [listing([], last=True)])
    assert rows.complete and not rows


def test_oracle_read_does_not_round_bad_precision_or_invent_state(monkeypatch):
    class Connection:
        def cursor(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def close(self):
            pass

        def execute(self, *_):
            pass

        def fetchall(self):
            return [(7, "A", "O1", "123.40000000000000001", "T", None)]

    monkeypatch.setattr(adapter, "_connect_mariadb", lambda db: Connection())
    rows = adapter.query_dolibarr_records(idempotency_key="O1")
    assert rows[0]["amount"] is None and rows[0]["status"] == "UNKNOWN"
    assert rows.complete


@pytest.mark.asyncio
async def test_real_dom_pagination_and_ambiguous_layouts(monkeypatch):
    from playwright.async_api import async_playwright

    row = '<tr class="oddeven"><td><a href="/societe/card.php?socid=7">A</a></td></tr>'
    other = '<tr><td><a href="/societe/card.php?socid=8">B</a></td></tr>'
    empty = '<tr><td colspan="2">No records found</td></tr>'
    end = '<span class="paginationnext disabled"></span>'
    more = '<a rel="next" href="/societe/list.php?search_status=-1&amp;page=1">Next</a>'
    state = {}
    card = """
    <div class="arearef"><span class="refid">A</span></div>
    <div class="banner-object-name-alias">O1</div>
    <div class="statusref"><span class="badge-status badge-status4">Open</span></div>
    <table class="tableforfield">
      <tr><td>Capital</td><td>123.40</td></tr>
      <tr><td>Professional ID 1</td><td>T</td></tr>
    </table>"""

    async def serve(route):
        url = urlsplit(route.request.url)
        if url.netloc != "erp.invalid":
            await route.abort()
            return
        if url.path == "/societe/card.php":
            html = card
        elif url.path == "/societe/list.php":
            html = state["second" if "page=1" in url.query else "first"]
        else:
            await route.abort()
            return
        await route.fulfill(content_type="text/html; charset=utf-8", body=html)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.route("**/*", serve)

        @asynccontextmanager
        async def session(**kwargs):
            yield page

        monkeypatch.setattr(tier1_compiled, "BrowserSessionManager", session)

        async def query(body, pager):
            state["first"] = f'<table class="liste">{body}</table>{pager}'
            return await adapter.query_dolibarr_records_via_ui(ERP, "O1", vault=None, secret_handle=None)

        state["second"] = f'<table class="liste">{row.replace("socid=7", "socid=8")}</table>{end}'
        try:
            full = await query(row, more)
            assert full.complete and [r["rowid"] for r in full] == [7, 8]
            assert full[0].items() >= ROW.items()
            assert (await query(empty, "")).complete
            for body, pager in [
                (row + other, end), (row + empty, end), (row, more + end),
                (row, '<span class="listtotal">1</span>'), (row, ""),
                (empty + other, end), ("", end), (row, '<div aria-busy="true"></div>' + end),
            ]:
                observed = await query(body, pager)
                assert not observed.complete, (body, pager)
        finally:
            await browser.close()


@pytest.mark.asyncio
async def test_profile_ledger_mapping_needs_explicit_coverage(monkeypatch):
    from playwright.async_api import async_playwright
    from packages.openjiuwen_legacy_mcp import ui_profile_adapter as profile_ui

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()
        state = {}

        async def serve(route):
            await route.fulfill(content_type="text/html; charset=utf-8", body=state["html"])

        await page.route("**/*", serve)

        @asynccontextmanager
        async def session(**kwargs):
            yield None, None, page

        monkeypatch.setattr(profile_ui, "managed_playwright_browser", session)
        profile = SimpleNamespace(profile_id="generic", list_path="/ledger", list_table_id="ledger", login_path="",
                                  custom_fields=[], amount_field_key=None,
                                  list_columns=["ID", "TicketNo", "VendorName", "ExpenseAmount", "CostCenter", "Status"])
        head = "<thead><tr>" + "".join(f"<th>{h}</th>" for h in profile.list_columns) + "</tr></thead>"
        row = "<tr><td>7</td><td>O1</td><td>A</td><td>123.40</td><td>T</td><td>POSTED</td></tr>"

        async def query(body, attrs="", extra=""):
            state["html"] = f'<table id="ledger" {attrs}>{head}<tbody>{body}</tbody></table>{extra}'
            return await profile_ui.query_profile_records_via_ui(profile, ERP, "O1", None, None)

        try:
            good = await query(row, 'data-complete="true" data-total="1"')
            assert good.complete and good[0]["id"] == good[0]["rowid"] == 7
            assert BusinessReconciler().reconcile(ORDER, good, compare_vendor=False)[0] == 1.0
            dup = await query(row + row.replace(">7<", ">8<"), 'data-complete="true" data-total="2"')
            with pytest.raises(ReconciliationFailedError):
                BusinessReconciler().reconcile(ORDER, dup)
            for raw in ("007", "\uff17", "\u0667"):
                ambiguous = await query(row.replace(">7<", f">{raw}<") + row, 'data-complete="true" data-total="2"')
                assert ambiguous.complete and [r["rowid"] for r in ambiguous] == [raw, 7]
                with pytest.raises(ReconciliationFailedError) as caught:
                    BusinessReconciler().reconcile(ORDER, ambiguous)
                assert caught.value.details["status"] == "REVIEW_REQUIRED"
            conflict = await query(row + row.replace("O1", "O2"), 'data-complete="true" data-total="2"')
            assert not conflict.complete
            assert not (await query(row)).complete
            assert not (await query(row, 'data-complete="true" data-total="2"')).complete
            assert not (await query(row, 'data-complete="true"', '<a href="?page=2" rel="next">Next</a>')).complete
            profile.list_table_id = "expense-ledger-table"
            profile.list_path = "/expense/ledger.html"
            head = ("<thead><tr><th>ID</th><th>报销单号</th><th>收款供应商</th><th>报销金额</th>"
                    "<th>成本中心</th><th>状态</th><th>操作</th></tr></thead>")
            row = row.replace("</tr>", '<td><a href="/expense/detail.html?id=7">查看</a></td></tr>')
            for profile_id in ("legacy-expense-portal", "internal-expense-ticket"):
                profile.profile_id = profile_id
                for n in (1, 100):
                    state["html"] = '<input name="q" value="O1"><table id="expense-ledger-table">' + head + row * n + "</table>"
                    rows = await profile_ui.query_profile_records_via_ui(profile, ERP, "O1", None, None)
                    assert rows.complete is (n == 1)
        finally:
            await browser.close()

@pytest.mark.asyncio
async def test_limit_change_cannot_skip_second_order(monkeypatch):
    first = listing([7, 1, 2, 3, 4], next_page=1)
    first["next"] += "&limit=100"
    rows = await read_pages(monkeypatch, [first, listing([9], last=True)])
    assert not rows.complete


async def _no_expense_receipt(script):
    from packages.twin_sandbox.profiles import load_target_profile

    return dict(url=load_target_profile("legacy-expense-portal").base_url + "/expense/submit",
                count=0, ticket=[], vendor=[], amount=[], tax=[], state=[])


@pytest.mark.asyncio
@pytest.mark.parametrize("initial,post,status,writes", [
    (Read(ROW), Read(ROW), "REVIEW_REQUIRED", 0),
    (Read(complete=False), Read(ROW), "UNVERIFIED", 0),
    ([], Read(ROW), "UNVERIFIED", 0),
    (Read(), Read(ROW), "POSTED", 1),
    (Read(), Read(ROW, dict(ROW, rowid=8)), "REVIEW_REQUIRED", 1),
    (Read(), Read(dict(ROW, vendor="B")), "REVIEW_REQUIRED", 1),
    (Read(), Read(), "UNVERIFIED", 1),
    (Read(), Read(ROW, complete=False), "UNVERIFIED", 1),
])
async def test_table_precheck_and_postcheck(monkeypatch, tmp_path, initial, post, status, writes):
    from packages.openjiuwen_legacy_mcp import ui_profile_adapter as ui
    from packages.twin_sandbox.profiles import load_target_profile
    from apps.ops_console.backend.execution_service import project_web_result

    issued = []

    async def read(*args, **kwargs):
        return post if issued else initial

    @asynccontextmanager
    async def session(**kwargs):
        yield SimpleNamespace(url=ERP, on=lambda *_: None, evaluate=_no_expense_receipt)

    async def save(*args, **kwargs):
        issued.append("POST")
        return {"did_submit": True, "write_http": 200}

    async def no_rejection(*args):
        return ""

    monkeypatch.setattr(ui, "query_profile_records_via_ui", read)
    monkeypatch.setattr(ui, "BrowserSessionManager", session)
    monkeypatch.setattr(ui.Tier1CompiledExecutor, "execute", save)
    monkeypatch.setattr(ui, "visible_text", no_rejection)
    profile = load_target_profile("legacy-expense-portal")
    result = await ui.execute_profile_order_with_twin(profile, ORDER, vault=None, skills_root=tmp_path,
                                                      check_write=permit(tmp_path, profile, "O1"))
    assert result["status"] == status
    assert project_web_result(result)["status"] == status
    assert len(issued) == writes
    assert result["reconcile_checks"]["submitted"] == bool(writes)


@pytest.mark.asyncio
@pytest.mark.parametrize("through_server", [True, False])
async def test_mcp_cached_erp_result_requires_exact_business_identity(books, through_server):
    from packages.openjiuwen_legacy_mcp.mcp_server import BeeBridgeMCPGateway

    gw = BeeBridgeMCPGateway(**{k: v for k, v in books.config.items() if k != "db_oracle_mode"})
    gw.engine.db_oracle_mode = False

    async def submit(**overrides):
        payload = dict(ORDER, **overrides)
        if through_server:
            return await gw.legacy_server.call_tool("erp.create_voucher", payload)
        return await gw.erp_create_voucher(**payload)

    assert (await submit())["status"] == "POSTED"
    assert (await submit())["idempotent_replay"]
    for change in (dict(vendor="B"), dict(tax_id="X"), dict(amount=123.41)):
        assert (await submit(**change))["status"] == "REVIEW_REQUIRED"
    assert (await submit(amount="123.40000000000000001"))["status"] == "UNVERIFIED"
    assert books.writes == [ERP]


@pytest.mark.asyncio
async def test_mcp_rejects_invalid_inputs_before_initial_submit(books):
    from packages.openjiuwen_legacy_mcp.mcp_server import BeeBridgeMCPGateway

    gw = BeeBridgeMCPGateway(**{k: v for k, v in books.config.items() if k != "db_oracle_mode"})
    gw.engine.db_oracle_mode = False
    for change in (dict(amount="123.40000000000000001"), dict(vendor=None), dict(tax_id=None)):
        result = await gw.legacy_server.call_tool("erp.create_voucher", dict(ORDER, **change))
        assert result["status"] == "UNVERIFIED"
    assert books.writes == []


@pytest.mark.parametrize("missing", ["idempotency_key", "vendor", "amount", "tax_id"])
def test_http_erp_never_fills_missing_business_inputs(monkeypatch, missing):
    from fastapi.testclient import TestClient
    from apps.ops_console.backend import api, execution_service as svc

    monkeypatch.setenv("BEEBRIDGE_LOCAL_NO_AUTH", "true")
    monkeypatch.setattr(api, "EVENT_BUS", api.ConsoleEventBus(redis_url=""))
    issued = []

    async def send(payload, **kwargs):
        issued.append(payload)
        return dict(status="POSTED")

    monkeypatch.setattr(svc, "_build_swarm_orchestrator", lambda: SimpleNamespace(execute_order=send))
    monkeypatch.setattr(svc, "append_run_history", lambda *_: None)
    response = TestClient(api.app).post("/api/mcp/trigger", json={k: v for k, v in ORDER.items() if k != missing})
    assert response.status_code == 422
    assert issued == []


@pytest.mark.asyncio
async def test_erp_resume_does_not_invent_absent_tax_id(monkeypatch):
    from apps.ops_console.backend import execution_service as svc
    from apps.ops_console.backend.routers.approvals import _resume_web

    async def run(req, **kwargs):
        assert "tax_id" not in req.model_fields_set
        return {"status": "UNVERIFIED"}

    monkeypatch.setattr(svc, "_run_trigger_via_engine", run)
    rec = SimpleNamespace(run_id="R", interrupt_id="I", tool_name="erp.create_voucher", idempotency_key="O1")
    await _resume_web(rec, dict(vendor="A", idempotency_key="O1", amount=123.40), "dolibarr-erp-sync", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["A", "B", "C"])
async def test_demo_fixture_declares_all_erp_fields(monkeypatch, scenario):
    from apps.ops_console.backend import api, execution_service as svc
    from apps.ops_console.backend.routers import scenarios

    async def run(req, **kwargs):
        assert set(ORDER) <= req.model_fields_set
        return {"status": "UNVERIFIED"}

    monkeypatch.setattr(api, "EVENT_BUS", api.ConsoleEventBus(redis_url=""))
    monkeypatch.setattr(svc, "_run_trigger_via_engine", run)
    monkeypatch.setattr(scenarios, "set_faults", lambda *_: None)
    monkeypatch.setattr(scenarios, "reset_chaos", lambda *_: None)
    await scenarios.trigger_preset_scenario(scenario)


@pytest.mark.asyncio
async def test_table_ambiguous_submit_never_heals_or_replays(monkeypatch, tmp_path):
    from packages.openjiuwen_legacy_mcp import ui_profile_adapter as ui
    from packages.twin_sandbox.profiles import load_target_profile

    issued = []

    async def read(*args, **kwargs):
        return Read()

    @asynccontextmanager
    async def session(**kwargs):
        yield SimpleNamespace(url=ERP, on=lambda *_: None)

    async def save(self, run_id, skill, *args, **kwargs):
        issued.append("POST")
        raise wf.LocatorNotFoundError("receipt lost", {"failed_step": skill.steps[-1].step_id})

    async def forbidden(*args, **kwargs):
        pytest.fail("post-click ambiguity must not auto-heal and replay")

    monkeypatch.setattr(ui, "query_profile_records_via_ui", read)
    monkeypatch.setattr(ui, "BrowserSessionManager", session)
    monkeypatch.setattr(ui.Tier1CompiledExecutor, "execute", save)
    monkeypatch.setattr(ui, "capture_live_twin_snapshot", forbidden)
    profile = load_target_profile("legacy-expense-portal")
    result = await ui.execute_profile_order_with_twin(
        profile, ORDER, vault=SimpleNamespace(registered_plaintexts=lambda: []), skills_root=tmp_path,
        check_write=permit(tmp_path, profile, "O1"),
    )
    assert result["status"] == "UNVERIFIED"
    assert issued == ["POST"]

@pytest.mark.asyncio
async def test_mcp_erp_cache_is_scoped_to_the_actual_target(books):
    from packages.openjiuwen_legacy_mcp.mcp_server import BeeBridgeMCPGateway

    gw = BeeBridgeMCPGateway(**{k: v for k, v in books.config.items() if k != "db_oracle_mode"})
    gw.engine.db_oracle_mode = False
    assert (await gw.erp_create_voucher(**ORDER))["status"] == "POSTED"
    gw.erp_url = "https://other.invalid"
    mismatch = await gw.legacy_server.call_tool("erp.create_voucher", ORDER)
    assert mismatch["status"] == "REVIEW_REQUIRED"
    gw.orchestrator.erp_url = gw.engine.erp_url = gw.erp_url
    books.before[gw.erp_url] = Read(complete=False)
    different_target = await gw.erp_create_voucher(**ORDER)
    assert different_target["status"] == "UNVERIFIED"
    assert not different_target.get("idempotent_replay")
    assert books.writes == [ERP]


@pytest.mark.asyncio
@pytest.mark.parametrize("path,expected", [
    ("", []),
    ("/expense/ledger.html", [("read", "O1"), ("write", "O1"), ("read", "O1")]),
])
async def test_table_requires_path_and_uses_one_normalized_key(monkeypatch, tmp_path, path, expected):
    from packages.openjiuwen_legacy_mcp import ui_profile_adapter as ui
    from packages.twin_sandbox.profiles import load_target_profile

    actions = []

    async def read(profile, origin, key, *args, **kw):
        actions.append(("read", key))
        return Read() if len(actions) == 1 else Read(ROW)

    @asynccontextmanager
    async def session(**kwargs):
        yield SimpleNamespace(url=ERP, on=lambda *_: None, evaluate=_no_expense_receipt)

    async def save(self, run, skill, page, payload, **kwargs):
        actions.append(("write", payload["idempotency_key"]))
        return {"did_submit": True, "write_http": 200}

    async def no_rejection(*args):
        return ""

    monkeypatch.setattr(ui, "query_profile_records_via_ui", read)
    monkeypatch.setattr(ui, "BrowserSessionManager", session)
    monkeypatch.setattr(ui.Tier1CompiledExecutor, "execute", save)
    monkeypatch.setattr(ui, "visible_text", no_rejection)
    profile = load_target_profile("legacy-expense-portal").model_copy(update={"list_path": path})
    order = dict(ORDER, idempotency_key=" O1 ")
    result = await ui.execute_profile_order_with_twin(profile, order, vault=None, skills_root=tmp_path,
                                                      check_write=permit(tmp_path, profile, "O1"))
    assert actions == expected
    assert result["status"] == ("POSTED" if path else "UNVERIFIED")
    assert result["reconcile_checks"]["submitted"] is bool(path)
    assert order["idempotency_key"] == " O1 "


@pytest.mark.asyncio
async def test_table_replay_block_retains_safe_twin_metrics(monkeypatch, tmp_path):
    from packages.openjiuwen_legacy_mcp import ui_profile_adapter as ui
    from packages.openjiuwen_legacy_mcp.tier2_multimodal import PlanPatch
    from packages.twin_sandbox.profiles import load_target_profile
    from packages.twin_sandbox.twin_runner import VerificationReport

    @asynccontextmanager
    async def session(**kwargs):
        yield SimpleNamespace(url=ERP, on=lambda *_: None)

    async def first_read(*args, **kwargs):
        return Read()

    async def replay_read(page, profile, origin, key):
        assert key == "O1"
        return Read(ROW)

    async def drift(self, *args, **kwargs):
        self.write_phase = "PRE_SUBMIT"
        raise wf.LocatorNotFoundError("form drift", {"failed_step": 2})
    drift.supports_write_gate = True

    async def capture(*args, **kwargs):
        return SimpleNamespace(som_marks=[], som_screenshot_b64="", snapshot_id="S", content_sha256="h",
                               sanitized_html="private-html-fixture")

    async def propose(*args, **kwargs):
        return PlanPatch(patch_id="P", level="L1_locator", updated_selector="#new",
                         prompt_tokens=15, completion_tokens=7, model_name="offline-fixture")

    async def verify(*args, **kwargs):
        return VerificationReport(status="VERIFIED_READY_FOR_APPROVAL", passed_count=3, total_count=3,
                                  outbound_prod_calls=2)

    async def publish(*args, **kwargs):
        pass

    monkeypatch.setattr(ui, "BrowserSessionManager", session)
    monkeypatch.setattr(ui, "query_profile_records_via_ui", first_read)
    monkeypatch.setattr(ui, "_read_profile_ledger", replay_read)
    monkeypatch.setattr(ui.Tier1CompiledExecutor, "execute", drift)
    monkeypatch.setattr(ui, "capture_live_twin_snapshot", capture)
    monkeypatch.setattr(ui, "Tier2MultimodalHealer", lambda: None)
    monkeypatch.setattr(ui, "ShadowTwinSandbox", lambda **_: SimpleNamespace(
        run_offline_healing=propose, verify_patch_in_twin=verify,
    ))
    monkeypatch.setattr(ui.WorkSwarmSkillEvolver, "apublish_evolved_skill", publish)
    profile = load_target_profile("legacy-expense-portal")
    result = await ui.execute_profile_order_with_twin(
        profile, dict(ORDER, idempotency_key=" O1 "),
        vault=SimpleNamespace(registered_plaintexts=lambda: ["private-vault-fixture"]), skills_root=tmp_path,
        check_write=permit(tmp_path, profile, "O1"),
    )
    assert result["status"] == "REVIEW_REQUIRED" and not result["healed"]
    assert result["verification_report"]["status"] == "REJECTED"
    assert not result["reconcile_checks"]["submitted"]
    assert (result["token_used"], result["prompt_tokens"], result["completion_tokens"]) == (22, 15, 7)
    assert result["model_name"] == "offline-fixture"
    assert result["twin_passed"] == "3/3" and result["outbound_prod_calls"] == 2
    assert result["verification_report"]["passed_count"] == 3
    assert result["evolved_from"] == "1.0.0"
    for marker in ("private-vault-fixture", "private-html-fixture", "registered_secrets", "sanitized_html"):
        assert marker not in str(result)
