import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import async_playwright
from web_permits import permit

from packages.openjiuwen_legacy_mcp import ui_profile_adapter as adapter
from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.tier1_compiled import Tier1CompiledExecutor
from packages.twin_sandbox.profiles import load_target_profile


@pytest.mark.asyncio
async def test_expense_receipt_is_seen():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            page = await browser.new_page()
            await page.set_content('<div id="expense-receipt" data-ticket-no="T" data-status="POSTED">T</div>')
            obj = object.__new__(Tier1CompiledExecutor)
            skill = SimpleNamespace(skill_id="legacy-expense-portal", steps=[])
            result = await asyncio.wait_for(obj._wait_post_submit_outcome(page, "r", skill, False), 2)
            assert "T" in result
            await page.evaluate("""() => setTimeout(() => {
                const el = document.getElementById("expense-receipt");
                el.dataset.ticketNo = "NEXT";
                el.textContent = "NEXT";
            }, 200)""")
            result = await asyncio.wait_for(
                obj._wait_post_submit_outcome(page, "r", skill, False, expected_ticket="NEXT"), 2,
            )
            assert result == "NEXT"
        finally:
            await browser.close()


async def test_missing_expense_receipt_waits_once_and_checks_empty_ledger(tmp_path, monkeypatch):
    profile = load_target_profile("legacy-expense-portal")
    outcome = AsyncMock(return_value="")
    ledger = AsyncMock(side_effect=[EvidenceRows(complete=True), EvidenceRows(complete=True)])
    monkeypatch.setattr(Tier1CompiledExecutor, "_wait_post_submit_outcome", outcome)
    monkeypatch.setattr(adapter, "query_profile_records_via_ui", ledger)
    monkeypatch.setattr(Tier1CompiledExecutor, "_wait_for_page_ready", AsyncMock())
    monkeypatch.setattr(Tier1CompiledExecutor, "_detect_blocking_gates", AsyncMock())

    @asynccontextmanager
    async def browser(**kwargs):
        async with adapter.managed_playwright_browser(headless=True) as (_, _, page):
            from test_a_review_adapters import FORM
            await page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8",
                             body=FORM if route.request.method == "GET" else "<p>Submitted</p>"))
            yield page

    monkeypatch.setattr(adapter, "BrowserSessionManager", browser)
    skill = adapter.build_profile_baseline_skill(profile)
    result = await adapter.execute_profile_order_with_twin(
        profile, {"idempotency_key": "ONE", "vendor": "QA", "amount": 1, "tax_id": "CC"},
        vault=CredentialVault(master_key="test-expense-vault-key-2026"),
        skills_root=tmp_path, capture_screenshots=False, skill=skill, check_write=permit(tmp_path, profile, "ONE"),
    )
    outcome.assert_awaited_once()
    assert ledger.await_count == 2
    assert result["status"] == "UNVERIFIED"
    assert result["reconciliation_rate"] is None


@pytest.mark.parametrize("initial,after,status,clicks", [
    ("ONE", "ONE", "VOIDED", 1),
    ("ONE", "OTHER", "UNVERIFIED", 1),
    ("ONE", "", "UNVERIFIED", 1),
    ("OTHER", "ONE", "UNVERIFIED", 0),
    ("", "", "UNVERIFIED", 0),
])
async def test_void_requires_same_ticket_before_and_after(monkeypatch, initial, after, status, clicks, tmp_path):
    profile = load_target_profile("legacy-expense-portal")
    writes = []

    async def respond(route):
        posted = route.request.method == "POST"
        if posted:
            writes.append(route.request.url)
        key = after if posted else initial
        state = "VOIDED" if posted else "POSTED"
        html = f"""
            <script>history.replaceState(null,'','/expense/detail.html?id=7')</script>
            <div id="expense-receipt" data-ticket-no="{key}" data-status="{state}">
              <span id="detail-ticket-no">{key}</span><span id="detail-status">{state}</span>
              <span id="detail-vendor-name">QA</span><span id="detail-expense-amount">1.00</span>
              <span id="detail-cost-center">CC</span>
              <form method="post" action="/expense/void"><input type="hidden" name="id" value="7">
              <button id="btn-void-expense">Void</button></form>
            </div>""" if key else '<form method="post"><button id="btn-void-expense">Void</button></form>'
        await route.fulfill(content_type="text/html", body=html)

    managed = adapter.managed_playwright_browser

    @asynccontextmanager
    async def browser(**kwargs):
        async with managed(headless=True) as session:
            await session[2].route("**/*", respond)
            session[2].set_default_timeout(1500)
            yield session

    monkeypatch.setattr(adapter, "managed_playwright_browser", browser)
    result = await adapter.void_profile_record_via_ui(
        profile, profile.base_url, "ONE", CredentialVault(master_key="test-expense-vault-key-2026"),
        None, detail_url=profile.base_url + "/expense/detail.html?id=7", rowid="7",
        expected=dict(idempotency_key="ONE", vendor="QA", amount=1, tax_id="CC"),
        check_write=permit(tmp_path, profile, "ONE", rowid="7"),
    )
    assert len(writes) == clicks
    assert result["status"] == status
    # A browser can observe the outgoing POST, even when the response cannot be verified.
    assert result["action_sent"] is bool(clicks)
    assert result["affected"] is None
    if status == "VOIDED":
        assert result["observed_status"] == "VOIDED"
