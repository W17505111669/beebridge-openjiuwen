"""Offline Chromium regressions for ledger coverage and receipt evidence."""
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import pytest
from playwright.async_api import async_playwright
from web_permits import permit

from packages.openjiuwen_legacy_mcp import dolibarr_adapter as erp
from packages.openjiuwen_legacy_mcp import tier1_compiled as tier
from packages.openjiuwen_legacy_mcp import ui_profile_adapter as ui
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.twin_sandbox.profiles import load_target_profile


ORIGIN = "https://fixture.invalid"
ORDER = dict(idempotency_key="SIM-A", vendor="Vendor-A", amount=123.40, tax_id="T01")
GENERIC = ["ID", "TicketNo", "VendorName", "ExpenseAmount", "CostCenter", "Status"]
EXPENSE = ["ID", "报销单号", "收款供应商", "报销金额", "成本中心", "状态", "操作"]
CELLS = ["7", "SIM-A", "Vendor-A", "123.40", "T01", "POSTED"]
DETAIL = "/expense/detail.html?id=7"
FORM = """<form id="expense-form" method="post" action="/expense/submit">
    <input id="ticket_no" name="ticket_no"><input id="vendor_name" name="vendor_name">
    <input id="expense_amount" name="expense_amount"><input id="cost_center" name="cost_center">
    <button type="submit" id="btn-submit-expense">提交报销单</button></form>"""


@pytest.fixture
async def browser(monkeypatch):
    async with async_playwright() as pw:
        chromium = await pw.chromium.launch()

        @asynccontextmanager
        async def session(**kwargs):
            page = await chromium.new_page()
            await page.route("**/*", routes)
            try:
                yield page
            finally:
                await page.close()

        @asynccontextmanager
        async def managed(**kwargs):
            async with session() as page:
                yield None, None, page

        def install(handler):
            nonlocal routes
            routes = handler

        routes = None
        monkeypatch.setattr(ui, "managed_playwright_browser", managed)
        monkeypatch.setattr(ui, "BrowserSessionManager", session)
        monkeypatch.setattr(tier, "BrowserSessionManager", session)
        try:
            yield install
        finally:
            await chromium.close()


def table(columns, cells):
    headers = "".join(f"<th>{label}</th>" for label in columns)
    row = "".join(f"<td>{cell}</td>" for cell in cells)
    body = f"<tr>{row}</tr>" if cells else '<tr><td colspan="7">暂无报销记录</td></tr>'
    return (f'<input name="q" value="SIM-A"><table id="expense-ledger-table" data-complete="true">'
            f'<thead><tr>{headers}</tr></thead><tbody>{body}</tbody></table>')


async def execute(tmp_path, **overrides):
    profile = load_target_profile("legacy-expense-portal").model_copy(
        update=dict(base_url=ORIGIN, login_path="", **overrides))
    return await ui.execute_profile_order_with_twin(
        profile, ORDER, vault=CredentialVault(master_key="test-adapter-offline-only"),
        skills_root=tmp_path, capture_screenshots=False, check_write=permit(tmp_path, profile, "SIM-A"),
    )


@pytest.mark.parametrize("case", ["control", "swap", "missing", "insert", "duplicate", "undeclared",
                                  "no-header", "spanned", "hidden", "expense-swap", "unknown-schema", "declared-swap"])
async def test_mapping_drift_must_never_submit(browser, tmp_path, case):
    columns, cells = GENERIC.copy(), CELLS.copy()
    overrides = dict(profile_id="custom", list_columns=GENERIC, submit_button_label="提交报销单")
    if case == "expense-swap":
        columns = EXPENSE.copy()
        cells.append(f'<a href="{DETAIL}">查看</a>')
        overrides = {}
    if case in ("swap", "expense-swap"):
        for seq in (columns, cells):
            seq[1], seq[2] = seq[2], seq[1]
    elif case == "missing":
        del columns[1]
        del cells[1]
    elif case == "insert":
        columns.insert(1, "Extra")
        cells.insert(1, "Other")
    elif case == "duplicate":
        columns[2] = columns[1]
    elif case == "undeclared":
        overrides["list_columns"] = []
    elif case == "declared-swap":
        columns[1], columns[2] = columns[2], columns[1]
        cells[1], cells[2] = cells[2], cells[1]
        overrides["list_columns"] = columns
    elif case == "unknown-schema":
        columns = ["ID", "Description", "Other", "Extra", "Count", "Date"]
        overrides["list_columns"] = columns
        cells[1], cells[2] = cells[2], cells[1]
    elif case == "no-header":
        columns = []
    html = table(columns, cells)
    if case in ("spanned", "hidden"):
        attr = "hidden" if case == "hidden" else 'colspan="2"'
        html = html.replace("<th>TicketNo", f"<th {attr}>TicketNo")
    trace = []

    async def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        trace.append((req.method, path))
        body = html if path == "/expense/ledger.html" else FORM
        if req.method == "POST":
            body = '<div id="submit-receipt" class="show">OK</div>'
        await route.fulfill(body=body, content_type="text/html; charset=utf-8")

    browser(serve)
    result = await execute(tmp_path, **overrides)
    assert trace == [("GET", "/expense/ledger.html")]
    assert result["status"] == ("REVIEW_REQUIRED" if case == "control" else "UNVERIFIED")
    assert result["reconcile_checks"]["submitted"] is False


OPEN = '<span class="badge-status badge-status4">Open</span>'
CLOSED = '<span class="badge-status badge-status5">Closed</span>'


@pytest.mark.parametrize("badges,status", [
    (OPEN, "POSTED"), (CLOSED, "VOIDED"),
    (CLOSED.replace("<span", "<span hidden") + OPEN, "UNKNOWN"),
    (OPEN.replace("<span", "<span hidden") + CLOSED, "UNKNOWN"),
    (OPEN + CLOSED, "UNKNOWN"), (OPEN + OPEN, "UNKNOWN"),
    (f'<div style="opacity:0">{OPEN}</div>', "UNKNOWN"),
    (f'<div aria-busy="true">{OPEN}</div>', "UNKNOWN"),
    (OPEN.replace("Open", "<i hidden>Open</i>"), "UNKNOWN"),
    (OPEN + '<div class="banner-object-name-alias">OTHER</div>', "UNKNOWN"),
])
async def test_only_one_visible_stable_card_status_authorizes_actions(browser, badges, status):
    trace = []

    async def serve(route):
        req = route.request
        trace.append((req.method, req.url))
        if "list.php" in req.url:
            body = """<table class="liste"><tr class="oddeven"><td>
                <a href="/societe/card.php?socid=7">Vendor-A</a></td></tr></table>
                <span class="paginationnext disabled"></span>"""
        else:
            body = f"""<div class="arearef"><span class="refid">Vendor-A</span></div>
                <div class="banner-object-name-alias">SIM-A</div><div class="statusref">{badges}</div>
                <table class="tableforfield"><tr><td>Capital</td><td>123.40</td></tr>
                <tr><td>Tax</td><td>T01</td></tr></table>
                <a class="butAction" href="/societe/card.php?socid=7&amp;action=edit">Edit</a>"""
        await route.fulfill(body=body, content_type="text/html")

    browser(serve)
    rows = await erp.query_dolibarr_records_via_ui(ORIGIN, "SIM-A", vault=None, secret_handle=None)
    assert len(rows) == 1 and rows[0]["status"] == status
    assert rows.complete is (status != "UNKNOWN")
    if status == "UNKNOWN":
        res = await erp.void_dolibarr_record_via_ui(
            ORIGIN, "SIM-A", vault=None, secret_handle=None, rowid="7", expected=ORDER)
        assert res["status"] == "UNVERIFIED" and res["action_sent"] is False
        assert res["affected"] is None
        assert all(method == "GET" and "action=edit" not in url for method, url in trace)


@pytest.mark.parametrize("case", ["control", "absent", "other-id", "other-title", "other-path", "other-origin",
                                  "duplicate-id", "leading-zero", "other-vendor", "other-form"])
async def test_expense_conflicting_detail_blocks_verified_post(browser, tmp_path, case):
    trace = []

    async def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        trace.append((req.method, path))
        if path == "/expense/ledger.html":
            cells = CELLS + [f'<a href="{DETAIL}">查看</a>'] if len(trace) > 1 else []
            body = table(EXPENSE, cells)
        elif req.method == "POST" or path == "/expense/detail.html":
            url = {"other-id": "/expense/detail.html?id=999", "other-path": "/other?id=7",
                   "duplicate-id": DETAIL + "&id=999", "leading-zero": "/expense/detail.html?id=07"}.get(case, DETAIL)
            body = f"""<script>history.replaceState(null,'','{url}')</script>
                <div id="expense-receipt" data-ticket-no="SIM-A" data-status="POSTED">
                <h2>报销单详情 #{999 if case == 'other-title' else 7}</h2>
                <span id="detail-ticket-no">SIM-A</span><span id="detail-status">POSTED</span>
                <span id="detail-vendor-name">{'other' if case == 'other-vendor' else 'Vendor-A'}</span>
                <span id="detail-expense-amount">123.40</span><span id="detail-cost-center">T01</span>
                <form method="post" action="/expense/void">
                <input name="id" type="hidden" value="{8 if case == 'other-form' else 7}"></form></div>"""
            if case == "absent":
                body = "<p>Accepted</p>"
        else:
            # Explicit form destination keeps the cross-origin navigation inside Playwright routing.
            body = FORM
            if case == "other-origin":
                body = FORM.replace('action="/expense/submit"', 'action="https://other.invalid/expense/submit"')
        await route.fulfill(body=body, content_type="text/html; charset=utf-8")

    browser(serve)
    result = await execute(tmp_path)
    if case == "other-origin":
        assert [method for method, _ in trace] == ["GET", "GET"]
        assert not result["reconcile_checks"]["submitted"]
    else:
        assert [method for method, _ in trace] == ["GET", "GET", "POST", "GET"]
    accepted = case in ("control", "absent")
    assert result["status"] == ("POSTED" if accepted else "REVIEW_REQUIRED")
    assert result["reconciliation_rate"] == (1.0 if accepted else None)
    assert result["reconcile_checks"]["submission_verified"] is accepted


@pytest.mark.parametrize("case", ["already-void", "lost-response"])
async def test_expense_void_observation_distinguishes_sent_from_no_post(browser, case, tmp_path):
    posts = []

    async def serve(route):
        if route.request.method == "POST":
            posts.append(route.request.url)
            return await route.abort("connectionreset")
        status = "VOIDED" if case == "already-void" else "POSTED"
        body = f"""<div id="expense-receipt" data-ticket-no="SIM-A" data-status="{status}">
            <span id="detail-ticket-no">SIM-A</span><span id="detail-status">{status}</span>
            <span id="detail-vendor-name">Vendor-A</span><span id="detail-expense-amount">123.40</span>
            <span id="detail-cost-center">T01</span>
            <form method="post" action="/expense/void"><input type="hidden" name="id" value="7">
            <button id="btn-void-expense">Void</button></form></div>"""
        await route.fulfill(body=body, content_type="text/html")

    browser(serve)
    profile = load_target_profile("legacy-expense-portal").model_copy(update={"login_path": ""})
    result = await ui.void_profile_record_via_ui(
        profile, ORIGIN, "SIM-A", None, None, detail_url=ORIGIN + DETAIL, rowid="7", expected=ORDER,
        check_write=permit(tmp_path, profile, "SIM-A", rowid="7"))
    assert result["affected"] is None
    if case == "already-void":
        assert not posts and result["action_sent"] is False
        assert result["status"] == "ALREADY_VOIDED" and result["observed_status"] == "VOIDED"
    else:
        assert posts == [ORIGIN + "/expense/void"] and result["action_sent"] is True
        assert result["status"] == "UNVERIFIED" and result["observed_status"] == "UNKNOWN"
