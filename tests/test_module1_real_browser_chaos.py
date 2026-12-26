"""Module 1 真实集成测试：WSL2 Redis 7 (AOF) + 双 Dockerized Dolibarr + MariaDB + Playwright F01–F12 全量实测。"""
from __future__ import annotations

import os
import time
import uuid
from typing import Any, Dict, Generator, List

import pytest
import redis.asyncio as aioredis
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright

from apps.chaos_proxy.fault_catalog import FaultId
from apps.chaos_proxy.playwright_interceptor import PlaywrightChaosInterceptor
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    DOLIBARR_ADMIN_PASSWORD,
    DOLIBARR_ERP_URL,
    DOLIBARR_TREASURY_URL,
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    login_dolibarr_page,
    query_dolibarr_records,
    void_dolibarr_record,
)


@pytest.fixture(scope="module")
def dolibarr_targets() -> Generator[Dict[str, str], None, None]:
    proc = ensure_legacy_stack_ready()
    created_erp: List[str] = []
    created_treasury: List[str] = []
    try:
        yield {
            "erp": DOLIBARR_ERP_URL,
            "treasury": DOLIBARR_TREASURY_URL,
            "_track_erp": created_erp,  # type: ignore[dict-item]
            "_track_treasury": created_treasury,  # type: ignore[dict-item]
        }
    finally:
        delete_dolibarr_test_records(created_erp, ERP_DB_NAME)
        delete_dolibarr_test_records(created_treasury, TREASURY_DB_NAME)
        if proc is not None:
            proc.terminate()


async def _fill_dolibarr_thirdparty(
    target: Any,
    key: str,
    vendor: str = "EastPrecision",
    amount: str = "10000",
    tax_id: str = "91310000MA1K",
) -> None:
    more = target.locator("#morefieldslnk")
    cap_inp = target.locator("input[name='capital']")
    if await more.count() > 0 and not await cap_inp.first.is_visible():
        await more.first.click()
        await cap_inp.first.wait_for(state="visible", timeout=4000)
    await target.locator("input[name='name']").fill(f"{vendor}_{key}")
    await target.locator("input[name='name_alias']").fill(key)
    await target.locator("input[name='idprof1']").fill(tax_id)
    await target.locator("input[name='capital']").fill(amount)


@pytest.mark.asyncio
async def test_redis7_aof_live(dolibarr_targets: Dict[str, str]) -> None:
    redis_url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    client = aioredis.from_url(redis_url, decode_responses=True)
    try:
        assert await client.ping() is True
        info = await client.info("server")
        assert str(info.get("redis_version", "")).startswith("7."), f"Unexpected Redis version: {info.get('redis_version')}"
        aof_cfg = await client.config_get("appendonly")
        assert aof_cfg.get("appendonly") == "yes"

        test_key = f"beebridge:m1:{uuid.uuid4().hex[:8]}"
        await client.set(test_key, "ok_v4", ex=30)
        assert await client.get(test_key) == "ok_v4"
        await client.delete(test_key)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_dual_dolibarr_real_browser_flow(dolibarr_targets: Dict[str, str]) -> None:
    erp_url = dolibarr_targets["erp"]
    treasury_url = dolibarr_targets["treasury"]
    vault = CredentialVault(master_key="m1_dolibarr_flow")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)
    key = f"M1-BASE-{uuid.uuid4().hex[:6]}"
    dolibarr_targets["_track_erp"].append(key)  # type: ignore[attr-defined]
    dolibarr_targets["_track_treasury"].append(key)  # type: ignore[attr-defined]

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(viewport={"width": 1280, "height": 900})
        page = await context.new_page()

        # 1. Dolibarr ERP 登录并验证真实 DOLSESSID Cookie
        await login_dolibarr_page(page, erp_url, vault, secret)
        erp_cookies = await context.cookies(erp_url)
        assert any(c["name"].startswith("DOLSESSID_") for c in erp_cookies)

        # 2. Dolibarr ERP 创建往来单位与核定额度 -> 验证真实 MariaDB (doli_erp.llx_societe) -> 作废 status=0
        await page.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        await _fill_dolibarr_thirdparty(page, key, amount="12500")
        await page.locator("input[name='save']").click()
        await page.wait_for_url("**/societe/card.php?*socid=*")
        erp_rows = query_dolibarr_records(ERP_DB_NAME, idempotency_key=key)
        assert len(erp_rows) == 1 and erp_rows[0]["amount"] == pytest.approx(12500.0) and erp_rows[0]["status"] == "POSTED"

        await page.goto(f"{erp_url}/societe/list.php", wait_until="domcontentloaded")
        assert key in await page.locator("table.tagtable").first.inner_text()

        void_res = void_dolibarr_record(ERP_DB_NAME, key, reason="M1 smoke test void",
                                    rowid=str(erp_rows[0]["rowid"]), expected=erp_rows[0])
        assert void_res["status"] == "VOIDED"
        assert query_dolibarr_records(ERP_DB_NAME, idempotency_key=key)[0]["status"] == "VOIDED"

        # 3. Dolibarr Treasury (:8102) 登录 -> 建单 -> 验证真实 MariaDB (doli_treasury.llx_societe) -> 作废
        await login_dolibarr_page(page, treasury_url, vault, secret)
        await page.goto(f"{treasury_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        await _fill_dolibarr_thirdparty(page, key, amount="12500")
        await page.locator("input[name='save']").click()
        await page.wait_for_url("**/societe/card.php?*socid=*")
        fin_rows = query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=key)
        assert len(fin_rows) == 1 and fin_rows[0]["amount"] == pytest.approx(12500.0)

        void_dolibarr_record(TREASURY_DB_NAME, key, reason="M1 smoke test void",
                                    rowid=str(fin_rows[0]["rowid"]), expected=fin_rows[0])
        assert query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=key)[0]["status"] == "VOIDED"

        await context.close()
        await browser.close()


@pytest.mark.asyncio
async def test_chaos_f01_f02_f03_f04_real_chromium(dolibarr_targets: Dict[str, str]) -> None:
    erp_url = dolibarr_targets["erp"]
    vault = CredentialVault(master_key="m1_f1_4")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)

        # F01: ID/Class 重写，保留 name='save'
        ctx1 = await browser.new_context(viewport={"width": 1280, "height": 900})
        page1 = await ctx1.new_page()
        await PlaywrightChaosInterceptor([FaultId.F01]).attach(page1)
        await login_dolibarr_page(page1, erp_url, vault, secret)
        await page1.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        assert await page1.locator("#btn-x92a-mutated").count() == 1
        assert await page1.locator('input[name="save"]').get_attribute("name") == "save"
        await ctx1.close()

        # F02: 同义文案替换
        ctx2 = await browser.new_context(viewport={"width": 1280, "height": 900})
        page2 = await ctx2.new_page()
        await PlaywrightChaosInterceptor([FaultId.F02]).attach(page2)
        await login_dolibarr_page(page2, erp_url, vault, secret)
        await page2.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        assert await page2.locator('input[name="save"]').get_attribute("value") == "Save and Submit"
        await ctx2.close()

        # F03: 表格列序调换 (/societe/list.php)
        ctx3 = await browser.new_context(viewport={"width": 1280, "height": 900})
        page3 = await ctx3.new_page()
        await login_dolibarr_page(page3, erp_url, vault, secret)
        await page3.goto(f"{erp_url}/societe/list.php", wait_until="domcontentloaded")
        orig_headers = [h.strip() for h in await page3.locator("table.tagtable tr.liste_titre th").all_inner_texts()]
        await PlaywrightChaosInterceptor([FaultId.F03]).attach(page3)
        await page3.goto(f"{erp_url}/societe/list.php", wait_until="domcontentloaded")
        assert await page3.locator("table.tagtable").get_attribute("data-chaos-reordered") == "F03"
        new_headers = [h.strip() for h in await page3.locator("table.tagtable tr.liste_titre th").all_inner_texts()]
        assert new_headers[:4] == [orig_headers[0], orig_headers[3], orig_headers[2], orig_headers[1]]
        await ctx3.close()

        # F04: 网络层嵌套 Iframe 包裹（表单仍在子 Frame 内可真实提交落库 MariaDB）
        ctx4 = await browser.new_context(viewport={"width": 1280, "height": 900})
        page4 = await ctx4.new_page()
        await PlaywrightChaosInterceptor([FaultId.F04]).attach(page4)
        await login_dolibarr_page(page4, erp_url, vault, secret)
        await page4.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        assert len(page4.frames) >= 2
        assert await page4.locator("form[name='formsoc']").count() == 0
        frame_loc = page4.frame_locator("#legacy-nested-frame")
        key4 = f"M1-F04-{uuid.uuid4().hex[:6]}"
        dolibarr_targets["_track_erp"].append(key4)  # type: ignore[attr-defined]
        await _fill_dolibarr_thirdparty(frame_loc, key4, amount="8800")
        await frame_loc.locator("input[name='save']").click()
        await page4.wait_for_timeout(1200)
        rows4 = query_dolibarr_records(ERP_DB_NAME, idempotency_key=key4)
        assert len(rows4) == 1 and rows4[0]["amount"] == pytest.approx(8800.0)
        await ctx4.close()

        await browser.close()


@pytest.mark.asyncio
async def test_chaos_f05_f06_f07_f08_real_chromium(dolibarr_targets: Dict[str, str]) -> None:
    erp_url = dolibarr_targets["erp"]
    vault = CredentialVault(master_key="m1_f5_8")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)

        # F05: 全屏安全合规弹窗真实遮挡拦截 -> 勾选确认后可继续提交
        ctx5 = await browser.new_context(viewport={"width": 1280, "height": 900})
        page5 = await ctx5.new_page()
        await PlaywrightChaosInterceptor([FaultId.F05]).attach(page5)
        await login_dolibarr_page(page5, erp_url, vault, secret)
        await page5.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        assert await page5.locator("#compliance-gate-modal").is_visible()
        with pytest.raises(PlaywrightTimeoutError):
            await page5.locator("input[name='save']").click(timeout=600)
        assert await page5.locator("#btn-compliance-confirm").is_disabled()
        await page5.check("#compliance-consent-check")
        assert await page5.locator("#btn-compliance-confirm").is_enabled()
        await page5.click("#btn-compliance-confirm")
        assert await page5.locator("#compliance-gate-modal").count() == 0
        key5 = f"M1-F05-{uuid.uuid4().hex[:6]}"
        dolibarr_targets["_track_erp"].append(key5)  # type: ignore[attr-defined]
        await _fill_dolibarr_thirdparty(page5, key5, amount="14200")
        await page5.click("input[name='save']")
        await page5.wait_for_url("**/societe/card.php?*socid=*")
        assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=key5)) == 1
        await ctx5.close()

        # F06: 二次金额确认弹窗
        ctx6 = await browser.new_context(viewport={"width": 1280, "height": 900})
        page6 = await ctx6.new_page()
        await PlaywrightChaosInterceptor([FaultId.F06]).attach(page6)
        await login_dolibarr_page(page6, erp_url, vault, secret)
        await page6.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        key6 = f"M1-F06-{uuid.uuid4().hex[:6]}"
        dolibarr_targets["_track_erp"].append(key6)  # type: ignore[attr-defined]
        await _fill_dolibarr_thirdparty(page6, key6, amount="22000")
        await page6.click("input[name='save']")
        await page6.wait_for_selector("#double-confirm-dialog")
        assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=key6)) == 0
        await page6.click("#btn-double-confirm")
        await page6.wait_for_url("**/societe/card.php?*socid=*")
        assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=key6)) == 1
        await ctx6.close()

        # F07: 双相似保存按钮歧义（误点 Save as Draft 不落库）
        ctx7 = await browser.new_context(viewport={"width": 1280, "height": 900})
        page7 = await ctx7.new_page()
        await PlaywrightChaosInterceptor([FaultId.F07]).attach(page7)
        await login_dolibarr_page(page7, erp_url, vault, secret)
        await page7.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        assert await page7.locator("#btn-save-draft").is_visible()
        assert await page7.locator("input[name='save']").is_visible()
        key7 = f"M1-F07-{uuid.uuid4().hex[:6]}"
        await _fill_dolibarr_thirdparty(page7, key7, amount="33000")
        await page7.click("#btn-save-draft")
        await page7.wait_for_selector("#dolibarr-draft-banner")
        assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=key7)) == 0
        await ctx7.close()

        # F08: 真实 Canvas 2D 绘制提交按钮，无 input[name='save']，真实鼠标点击提交落库 MariaDB
        ctx8 = await browser.new_context(viewport={"width": 1280, "height": 900})
        page8 = await ctx8.new_page()
        await PlaywrightChaosInterceptor([FaultId.F08]).attach(page8)
        await login_dolibarr_page(page8, erp_url, vault, secret)
        await page8.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        assert await page8.locator("input[name='save']").count() == 0
        canvas = page8.locator("canvas#canvas-submit-btn")
        assert await canvas.is_visible()
        data_url = await canvas.evaluate("el => el.toDataURL('image/png')")
        assert len(data_url) > 1000
        key8 = f"M1-F08-{uuid.uuid4().hex[:6]}"
        dolibarr_targets["_track_erp"].append(key8)  # type: ignore[attr-defined]
        await _fill_dolibarr_thirdparty(page8, key8, amount="19500")
        await canvas.scroll_into_view_if_needed()
        box = await canvas.bounding_box()
        assert box is not None
        await page8.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        await page8.wait_for_url("**/societe/card.php?*socid=*")
        assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=key8)) == 1
        await ctx8.close()

        await browser.close()


@pytest.mark.asyncio
async def test_chaos_f09_f10_f11_f12_real_chromium(dolibarr_targets: Dict[str, str]) -> None:
    erp_url = dolibarr_targets["erp"]
    treasury_url = dolibarr_targets["treasury"]
    vault = CredentialVault(master_key="m1_f9_12")
    secret = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)

        # F09: 真实网络延迟 >= 1.5s
        ctx9 = await browser.new_context(viewport={"width": 1280, "height": 900})
        page9 = await ctx9.new_page()
        await PlaywrightChaosInterceptor([FaultId.F09], f09_delay_range=(1.5, 1.8)).attach(page9)
        await login_dolibarr_page(page9, erp_url, vault, secret)
        t0 = time.perf_counter()
        await page9.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        elapsed = time.perf_counter() - t0
        assert elapsed >= 1.45, f"Expected F09 delay >= 1.45s, got {elapsed:.2f}s"
        await ctx9.close()

        # F10: 图形验证码门控 + 真实 HTTP 403 拦截
        ctx10 = await browser.new_context(viewport={"width": 1280, "height": 900})
        page10 = await ctx10.new_page()
        await PlaywrightChaosInterceptor([FaultId.F10]).attach(page10)
        await login_dolibarr_page(page10, erp_url, vault, secret)
        await page10.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        assert await page10.locator("#captcha-gate").is_visible()
        assert await page10.locator("#captcha-canvas").is_visible()
        key10 = f"M1-F10-{uuid.uuid4().hex[:6]}"
        await _fill_dolibarr_thirdparty(page10, key10, amount="9900")
        await page10.click("input[name='save']")
        await page10.wait_for_selector("#chaos-http-error")
        assert "403" in await page10.inner_text("#chaos-http-error")
        assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=key10)) == 0
        await ctx10.close()

        # F11: 跨系统写一半下游 Dolibarr Treasury (:8102) 真实返回 HTTP 500
        ctx11 = await browser.new_context(viewport={"width": 1280, "height": 900})
        page11 = await ctx11.new_page()
        await PlaywrightChaosInterceptor([FaultId.F11]).attach(page11)
        await login_dolibarr_page(page11, erp_url, vault, secret)
        await page11.goto(f"{erp_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        key11 = f"M1-F11-{uuid.uuid4().hex[:6]}"
        dolibarr_targets["_track_erp"].append(key11)  # type: ignore[attr-defined]
        await _fill_dolibarr_thirdparty(page11, key11, amount="52000")
        await page11.click("input[name='save']")
        await page11.wait_for_url("**/societe/card.php?*socid=*")
        assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=key11)) == 1

        await login_dolibarr_page(page11, treasury_url, vault, secret)
        await page11.goto(f"{treasury_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        await _fill_dolibarr_thirdparty(page11, key11, amount="52000")
        await page11.click("input[name='save']")
        await page11.wait_for_selector("#chaos-http-error")
        assert "500" in await page11.inner_text("#chaos-http-error")
        assert len(query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=key11)) == 0
        await ctx11.close()

        # F12: 下游 Dolibarr Treasury (:8102) 页面展示假成功 10,000.00，真实 MariaDB llx_societe.capital 被代理层篡改为 9000.00
        ctx12 = await browser.new_context(viewport={"width": 1280, "height": 900})
        page12 = await ctx12.new_page()
        await PlaywrightChaosInterceptor([FaultId.F12]).attach(page12)
        await login_dolibarr_page(page12, treasury_url, vault, secret)
        await page12.goto(f"{treasury_url}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        key12 = f"M1-F12-{uuid.uuid4().hex[:6]}"
        dolibarr_targets["_track_treasury"].append(key12)  # type: ignore[attr-defined]
        await _fill_dolibarr_thirdparty(page12, key12, amount="10000")
        await page12.click("input[name='save']")
        await page12.wait_for_url("**/societe/card.php?*socid=*")
        fiche_text = await page12.locator(".fiche").first.inner_text()
        assert "10,000.00" in fiche_text
        db_row = query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=key12)[0]
        assert db_row["amount"] == pytest.approx(9000.0)
        await ctx12.close()

        await browser.close()
