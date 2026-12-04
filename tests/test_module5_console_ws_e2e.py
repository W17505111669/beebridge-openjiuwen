"""Module 5 & BeeBridge Studio 4.0 全链路集成测试：1440×900 & 1366×768 零翻页 + 实机双视口非白非假图 + 移动 390px + 截图存证。"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import shutil
import socket
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path

from PIL import Image
import uvicorn
from playwright.async_api import Page, async_playwright

from apps.chaos_proxy.server import reset_chaos
from apps.ops_console.backend import api as console_api
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger, ExternalMemoryStore
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    query_dolibarr_records,
)
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer

REPO_ROOT = Path(__file__).resolve().parents[1]
SCREENSHOTS_DIR = REPO_ROOT / "docs" / "screenshots"


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _assert_real_non_white_png(test_case: unittest.TestCase, data_url: str, label: str) -> None:
    test_case.assertTrue(
        data_url.startswith("data:image/png;base64,"),
        f"{label} must be real data:image/png;base64, not SVG/empty: {data_url[:64]}",
    )
    b64_part = data_url.split(",", 1)[1]
    raw_png = base64.b64decode(b64_part)
    test_case.assertGreater(len(raw_png), 4096, f"{label} PNG bytes too small ({len(raw_png)})")
    with Image.open(io.BytesIO(raw_png)) as img:
        rgb = img.convert("RGB")
        test_case.assertGreater(rgb.width, 200, f"{label} width={rgb.width}")
        test_case.assertGreater(rgb.height, 150, f"{label} height={rgb.height}")
        thumb = rgb.resize((160, 100))
        raw = thumb.tobytes()
        total_px = len(raw) // 3
        non_white = sum(1 for i in range(0, len(raw), 3) if min(raw[i], raw[i + 1], raw[i + 2]) < 245)
        ratio = non_white / max(1, total_px)
        test_case.assertGreaterEqual(ratio, 0.02, f"{label} appears blank/white (non_white_ratio={ratio:.4f})")


async def _assert_zero_scroll_all_tabs(test_case: unittest.TestCase, page: Page, width: int, height: int) -> None:
    await page.set_viewport_size({"width": width, "height": height})
    await page.wait_for_timeout(150)

    for btn_sel in ("#tabBtnOverview", "#tabBtnBench", "#tabBtnAudit"):
        await page.click(btn_sel)
        await page.wait_for_timeout(150)
        metrics = await page.evaluate(
            """() => {
                const de = document.documentElement;
                const topbar = document.querySelector('.topbar')?.getBoundingClientRect();
                const tele = document.querySelector('.telemetry-strip')?.getBoundingClientRect();
                const pills = Array.from(document.querySelectorAll('#scrubberPills button')).map(b => ({
                    text: b.innerText,
                    sw: b.scrollWidth,
                    cw: b.clientWidth
                }));
                return {
                    scrollHeight: de.scrollHeight,
                    innerHeight: window.innerHeight,
                    scrollWidth: de.scrollWidth,
                    innerWidth: window.innerWidth,
                    topbarHeight: topbar ? topbar.height : 0,
                    teleHeight: tele ? tele.height : 0,
                    pills
                };
            }"""
        )
        test_case.assertLessEqual(
            metrics["scrollHeight"],
            metrics["innerHeight"],
            f"[{width}x{height}] {btn_sel} overflowed vertically: scrollHeight={metrics['scrollHeight']} > innerHeight={metrics['innerHeight']}",
        )
        test_case.assertLessEqual(
            metrics["scrollWidth"],
            metrics["innerWidth"],
            f"[{width}x{height}] {btn_sel} overflowed horizontally: scrollWidth={metrics['scrollWidth']} > innerWidth={metrics['innerWidth']}",
        )
        test_case.assertLessEqual(metrics["topbarHeight"], 50, f"[{width}x{height}] topbar wrapped: height={metrics['topbarHeight']}")
        test_case.assertLessEqual(metrics["teleHeight"], 38, f"[{width}x{height}] telemetry bar too tall: height={metrics['teleHeight']}")
        if btn_sel == "#tabBtnOverview":
            test_case.assertEqual(len(metrics["pills"]), 7)
            for pill in metrics["pills"]:
                test_case.assertLessEqual(
                    pill["sw"],
                    pill["cw"] + 1,
                    f"[{width}x{height}] Scrubber button truncated: {pill}",
                )

    await page.click("#tabBtnOverview")
    await page.wait_for_timeout(120)


@contextlib.contextmanager
def _live_console_server():
    ensure_legacy_stack_ready(wait_seconds=25.0)
    reset_chaos()

    orig_cp = console_api.CHECKPOINTER
    orig_ledger = console_api.LEDGER
    orig_mem = console_api.MEMORY_STORE
    orig_skills = console_api.SKILLS_ROOT

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        skills_tmp = tmp / "skills"
        shutil.copytree(orig_skills, skills_tmp)
        console_api.CHECKPOINTER = PersistentInterruptCheckpointer(tmp / "interrupts.json")
        console_api.LEDGER = AuditLedger(tmp / "audit_ledger.json")
        console_api.MEMORY_STORE = ExternalMemoryStore(store_path=tmp / "external_memory.json")
        console_api.SKILLS_ROOT = skills_tmp
        console_api.EVENT_BUS.reset_metrics()
        console_api.EVENT_BUS.latest_prod_screenshot_b64 = ""
        console_api.EVENT_BUS.latest_twin_som_screenshot_b64 = ""

        port = _find_free_port()
        config = uvicorn.Config(console_api.app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()

        deadline = time.perf_counter() + 10.0
        while not server.started and time.perf_counter() < deadline:
            time.sleep(0.05)

        try:
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=5.0)
            console_api.CHECKPOINTER = orig_cp
            console_api.LEDGER = orig_ledger
            console_api.MEMORY_STORE = orig_mem
            console_api.SKILLS_ROOT = orig_skills
            reset_chaos()


class Module5ConsoleWsE2ETests(unittest.TestCase):
    def test_ops_console_desktop_studio_bilingual_offline_and_scenarios(self) -> None:
        SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
        key1 = f"M5-DESK-{uuid.uuid4().hex[:6].upper()}"
        created_keys = [key1]

        async def _run(base_url: str) -> None:
            console_errors = []
            page_errors = []

            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                context = await browser.new_context(viewport={"width": 1440, "height": 900})
                page = await context.new_page()
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda err: page_errors.append(str(err)))

                await page.goto(base_url, wait_until="domcontentloaded")
                # 先在右侧抽屉完成 X-API-Key 鉴权，零死角鉴权模式下未鉴权不发起 /api/* 或 WS 请求
                await page.wait_for_selector("#inpConsoleApiKey", state="visible", timeout=5000)
                await page.fill("#inpConsoleApiKey", console_api._get_console_api_key())
                await page.click("#saveApiKeyBtn")
                await page.wait_for_function(
                    "() => (document.querySelector('#authStatusPill')?.className || '').includes('live')",
                    timeout=5000,
                )
                await page.click("#closeManualDrawerBtn")
                await page.wait_for_function(
                    "() => document.querySelector('#wsStatusBadge')?.dataset.wsMode === 'live'",
                    timeout=10000,
                )
                await page.wait_for_function(
                    "() => { const i = document.querySelector('#liveProdScreenshot'); return i && i.complete && i.naturalWidth > 200; }",
                    timeout=10000,
                )
                self.assertIn("蜂王调度", (await page.locator("#lbl-leader").text_content()) or "")

                # 硬断言 1：1440x900 与 1366x768 下 3 个 Tab 严格零翻页
                await _assert_zero_scroll_all_tabs(self, page, 1366, 768)
                await _assert_zero_scroll_all_tabs(self, page, 1440, 900)

                # 截图 1：1440x900 首屏待机态
                await page.screenshot(path=str(SCREENSHOTS_DIR / "01_studio_standby.png"))

                # 测试 7 帧 Time-Travel Scrubber 联动
                await page.click('#scrubberPills button[data-frame="3"]')
                self.assertIn("btn-compliance-confirm", await page.locator("#stepDiffList").inner_text())
                await page.click("#resumeLiveViewBtn")

                # 打开滑出抽屉并手工触发一笔真实 Dolibarr 双库交易
                await page.click("#openManualDrawerBtn")
                await page.fill("#inpIdemKey", key1)
                await page.fill("#inpVendor", "M5-Studio桌面测试")
                await page.fill("#inpAmount", "15800")
                await page.fill("#inpTaxId", "91330100MA28M5D01")
                await page.click("#triggerMcpBtn")

                await page.wait_for_function(
                    f"() => document.querySelector('#liveLedgerBody')?.innerText.includes('{key1}')",
                    timeout=45000,
                )
                await page.wait_for_function(
                    "() => { const img = document.querySelector('#liveProdScreenshot'); return img && img.src.startsWith('data:image/png;base64,') && img.naturalWidth > 200; }",
                    timeout=15000,
                )
                self.assertIn("已入账", await page.locator("#liveLedgerBody").inner_text())

                # 测试中英文实时切换与审计账本 Tab
                await page.click("#langToggleBtn")
                self.assertEqual((await page.locator("#lbl-leader").text_content()) or "", "Leader")
                self.assertIn("POSTED", await page.locator("#liveLedgerBody").inner_text())

                await page.click("#tabBtnAudit")
                await page.wait_for_function(
                    "() => document.querySelector('#auditBundlesList')?.innerText.includes('sha256:')",
                    timeout=8000,
                )
                self.assertIn("CHAIN VALID", await page.locator("#auditVerifyBadge").inner_text())

                # 切回中文 + 演练控制台 Tab，并一键触发剧本 A（F02+F08 断网孪生自愈）
                await page.click("#langToggleBtn")
                self.assertIn("哈希链完整", await page.locator("#auditVerifyBadge").inner_text())
                await page.click("#tabBtnOverview")
                await page.click("#btnScenarioA")
                await page.wait_for_function(
                    "() => { const t = document.querySelector('#triggerFeedback')?.innerText || ''; return t.includes('POSTED') && t.includes('SCN-A-'); }",
                    timeout=90000,
                )
                fb_a = await page.locator("#triggerFeedback").inner_text()
                for token in fb_a.split():
                    if token.startswith("SCN-A-"):
                        created_keys.append(token.rstrip(","))

                # 硬断言 2：跑完剧本 A 后，左右双视口必须均为真实非纯白 Base64 PNG（绝非 SVG 假图或白屏）
                await page.wait_for_function(
                    """() => {
                        const l = document.querySelector('#liveProdScreenshot');
                        const r = document.querySelector('#liveTwinSomScreenshot');
                        return l && r && l.src.startsWith('data:image/png;base64,') && r.src.startsWith('data:image/png;base64,') && l.naturalWidth > 200 && r.naturalWidth > 200;
                    }""",
                    timeout=15000,
                )
                left_src = await page.locator("#liveProdScreenshot").get_attribute("src") or ""
                right_src = await page.locator("#liveTwinSomScreenshot").get_attribute("src") or ""
                _assert_real_non_white_png(self, left_src, "Left liveProdScreenshot")
                _assert_real_non_white_png(self, right_src, "Right liveTwinSomScreenshot")

                # 硬断言 3：终态后左侧六角蜂巢严禁残留 RUNNING 节点
                running_cnt = await page.evaluate("() => document.querySelectorAll('.hex-node.RUNNING').length")
                self.assertEqual(running_cnt, 0, "Honeycomb must converge with 0 RUNNING nodes on POSTED")
                self.assertEqual(await page.locator("#sub-leader").get_attribute("data-status"), "COMPLETED")
                self.assertEqual((await page.locator("#sub-leader").text_content()) or "", "已完成")
                self.assertEqual(await page.locator("#sub-auditor").get_attribute("data-status"), "COMPLETED")
                self.assertEqual((await page.locator("#sub-auditor").text_content()) or "", "已完成")
                self.assertEqual(await page.locator("#sub-weaver").get_attribute("data-status"), "HEALED")
                self.assertEqual((await page.locator("#sub-weaver").text_content()) or "", "已自愈")

                # 再次验证 1440x900 & 1366x768 全 Tab 零翻页
                await _assert_zero_scroll_all_tabs(self, page, 1366, 768)
                await _assert_zero_scroll_all_tabs(self, page, 1440, 900)

                await page.screenshot(path=str(SCREENSHOTS_DIR / "02_scenario_a_healed.png"))

                # 截图 5：12 类混沌基准对比 Tab（0 翻页 + SOTA 条）
                await page.click("#tabBtnBench")
                await page.wait_for_timeout(300)
                self.assertTrue(await page.locator("#benchSotaStrip").is_visible())
                await page.screenshot(path=str(SCREENSHOTS_DIR / "05_chaosbench_tab.png"))

                # 测试 Profile 导入模态框与 3/3 孪生回归模态框零报错与 100vh 零翻页
                await page.click("#tabBtnAudit")
                await page.click("#subTabEcoTelemetry")
                await page.wait_for_function(
                    "() => (document.querySelector('#ecoTelemetryView')?.innerText || '').includes('TeamSpec')",
                    timeout=5000,
                )
                await _assert_zero_scroll_all_tabs(self, page, 1366, 768)
                await _assert_zero_scroll_all_tabs(self, page, 1440, 900)
                await page.click("#vpTwinBadge")
                await page.wait_for_selector("#twinVerifyModalBackdrop.open", timeout=3000)
                await page.click("#closeTwinModalBtn")
                await page.click("#openManualDrawerBtn")
                await page.click("#openProfileModalBtn")
                await page.wait_for_selector("#profileImportModalBackdrop.open", timeout=3000)
                await page.click("#closeProfileModalBtn")

                # 验证静态 file:// 离线 Demo Replay 模式零报错
                offline_page = await context.new_page()
                offline_page.on("console", lambda msg: console_errors.append(f"[file://] {msg.text}") if msg.type == "error" else None)
                offline_page.on("pageerror", lambda err: page_errors.append(f"[file://] {err}"))
                await offline_page.goto(console_api.FRONTEND_HTML.as_uri(), wait_until="domcontentloaded")
                await offline_page.wait_for_function(
                    "() => document.querySelector('#wsStatusBadge')?.dataset.wsMode === 'replay'",
                    timeout=8000,
                )
                await offline_page.click("#btnScenarioA")
                await offline_page.close()

                await context.close()
                await browser.close()

            self.assertEqual(console_errors, [], f"Unexpected browser console errors: {console_errors}")
            self.assertEqual(page_errors, [], f"Unexpected browser page errors: {page_errors}")

        try:
            with _live_console_server() as base_url:
                asyncio.run(_run(base_url))

            erp_rows = query_dolibarr_records(ERP_DB_NAME, idempotency_key=key1)
            fin_rows = query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=key1)
            self.assertEqual(len(erp_rows), 1)
            self.assertEqual(len(fin_rows), 1)
            self.assertEqual(erp_rows[0]["status"], "POSTED")
            self.assertEqual(fin_rows[0]["status"], "POSTED")
            self.assertAlmostEqual(float(erp_rows[0]["amount"]), 15800.0)
            self.assertAlmostEqual(float(fin_rows[0]["amount"]), 15800.0)
        finally:
            delete_dolibarr_test_records(created_keys, ERP_DB_NAME)
            delete_dolibarr_test_records(created_keys, TREASURY_DB_NAME)

    def test_ops_console_mobile_390px_hitl_approve_and_reject_saga(self) -> None:
        key_app = f"M5-MOB-APP-{uuid.uuid4().hex[:6].upper()}"
        key_rej = f"M5-MOB-REJ-{uuid.uuid4().hex[:6].upper()}"

        async def _run(base_url: str) -> None:
            console_errors = []
            page_errors = []

            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                context = await browser.new_context(
                    viewport={"width": 390, "height": 844},
                    has_touch=True,
                    is_mobile=True,
                )
                page = await context.new_page()
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda err: page_errors.append(str(err)))

                await page.goto(f"{base_url}?api_key={console_api._get_console_api_key()}", wait_until="domcontentloaded")
                await page.wait_for_function(
                    "() => document.querySelector('#wsStatusBadge')?.dataset.wsMode === 'live' && (document.querySelector('#authStatusPill')?.className || '').includes('live')",
                    timeout=10000,
                )

                scroll_width = await page.evaluate("() => document.documentElement.scrollWidth")
                self.assertLessEqual(scroll_width, 395, f"Mobile horizontal overflow detected: scrollWidth={scroll_width}")

                await page.click("#openManualDrawerBtn")
                self.assertTrue(await page.locator("#triggerMcpBtn").is_visible())
                await page.fill("#inpIdemKey", key_app)
                await page.fill("#inpVendor", "M5-移动端审批通过")
                await page.fill("#inpAmount", "68500")
                await page.fill("#inpTaxId", "91330100MA28M5M01")
                await page.click("#triggerMcpBtn")

                await page.wait_for_function(
                    "() => (document.querySelector('#hitlInterruptId')?.innerText || '').startsWith('INT-')",
                    timeout=12000,
                )
                self.assertEqual(query_dolibarr_records(ERP_DB_NAME, idempotency_key=key_app), [])
                self.assertEqual(query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=key_app), [])

                await page.click("#hitlApproveBtn")
                await page.wait_for_function(
                    f"() => document.querySelector('#hitlInterruptId')?.innerText === '无断点' && document.querySelector('#liveLedgerBody')?.innerText.includes('{key_app}')",
                    timeout=45000,
                )

                await page.click("#openManualDrawerBtn")
                await page.fill("#inpIdemKey", key_rej)
                await page.fill("#inpVendor", "M5-移动端审批驳回")
                await page.fill("#inpAmount", "72000")
                await page.fill("#inpTaxId", "91330100MA28M5M02")
                await page.click("#triggerMcpBtn")

                await page.wait_for_function(
                    "() => (document.querySelector('#hitlInterruptId')?.innerText || '').startsWith('INT-')",
                    timeout=12000,
                )
                await page.click("#hitlRejectBtn")
                await page.wait_for_function(
                    "() => document.querySelector('#hitlInterruptId')?.innerText === '无断点' && document.querySelector('#triggerFeedback')?.innerText.includes('REJECT')",
                    timeout=15000,
                )

                await page.click("#langToggleBtn")
                await page.wait_for_function(
                    "() => document.querySelector('#hitlInterruptId')?.innerText === 'NONE'",
                    timeout=5000,
                )
                scroll_width_en = await page.evaluate("() => document.documentElement.scrollWidth")
                self.assertLessEqual(scroll_width_en, 395, f"Mobile EN overflow: {scroll_width_en}")

                await context.close()
                await browser.close()

            self.assertEqual(console_errors, [], f"Unexpected mobile console errors: {console_errors}")
            self.assertEqual(page_errors, [], f"Unexpected mobile page errors: {page_errors}")

        try:
            with _live_console_server() as base_url:
                asyncio.run(_run(base_url))

            erp_app = query_dolibarr_records(ERP_DB_NAME, idempotency_key=key_app)
            fin_app = query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=key_app)
            self.assertEqual(len(erp_app), 1)
            self.assertEqual(len(fin_app), 1)
            self.assertEqual(erp_app[0]["status"], "POSTED")
            self.assertEqual(fin_app[0]["status"], "POSTED")
            self.assertAlmostEqual(float(erp_app[0]["amount"]), 68500.0)
            self.assertAlmostEqual(float(fin_app[0]["amount"]), 68500.0)

            erp_rej_posted = [r for r in query_dolibarr_records(ERP_DB_NAME, idempotency_key=key_rej) if r["status"] == "POSTED"]
            fin_rej_posted = [r for r in query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=key_rej) if r["status"] == "POSTED"]
            self.assertEqual(erp_rej_posted, [])
            self.assertEqual(fin_rej_posted, [])
        finally:
            delete_dolibarr_test_records([key_app, key_rej], ERP_DB_NAME)
            delete_dolibarr_test_records([key_app, key_rej], TREASURY_DB_NAME)


if __name__ == "__main__":
    unittest.main()
