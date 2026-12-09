"""一键采全 7 张 1440×900 官方验收高清实机截图并执行零翻页 + 0 Console Error 校验。"""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from typing import Optional

import httpx
from playwright.async_api import Page, async_playwright

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from packages.openjiuwen_legacy_mcp.config import get_settings
from scripts.cleanup_dirty_records import cleanup_dirty_records, cleanup_expense_portal_records

SCREENSHOTS_DIR = ROOT / "docs" / "screenshots"


async def _assert_zero_scroll(page: Page, width: int, height: int, label: str) -> None:
    await page.set_viewport_size({"width": width, "height": height})
    await page.wait_for_timeout(180)
    m = await page.evaluate(
        """() => ({
            sh: document.documentElement.scrollHeight,
            ih: window.innerHeight,
            sw: document.documentElement.scrollWidth,
            iw: window.innerWidth,
            th: document.querySelector('.topbar')?.getBoundingClientRect().height || 0
        })"""
    )
    assert m["sh"] <= m["ih"], f"[{label} {width}x{height}] vertical overflow: {m['sh']} > {m['ih']}"
    assert m["sw"] <= m["iw"], f"[{label} {width}x{height}] horizontal overflow: {m['sw']} > {m['iw']}"
    assert m["th"] <= 50, f"[{label} {width}x{height}] topbar wrapped: {m['th']}"


async def main(only_ids: Optional[set[str]] = None) -> None:
    def _want(prefix: str) -> bool:
        return only_ids is None or prefix in only_ids

    cfg = get_settings()
    base_url = f"http://127.0.0.1:{cfg.ops_console_port}"
    api_key = cfg.ops_console_api_key
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    stale = SCREENSHOTS_DIR / "03_chaosbench_tab.png"
    if stale.exists():
        stale.unlink()

    async with httpx.AsyncClient(timeout=30.0) as cli:
        r = await cli.post(f"{base_url}/api/demo/reset", headers={"X-API-Key": api_key})
        r.raise_for_status()

    console_errors = []
    page_errors = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(viewport={"width": 1440, "height": 900})
        page = await context.new_page()
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        await page.goto(f"{base_url}?api_key={api_key}", wait_until="domcontentloaded")
        await page.wait_for_function(
            "() => document.querySelector('#wsStatusBadge')?.dataset.wsMode === 'live' && document.querySelector('#liveProdScreenshot')?.naturalWidth > 200",
            timeout=15000,
        )

        # 1. Standby (1440x900 + check 1366x768)
        if _want("01"):
            await _assert_zero_scroll(page, 1366, 768, "standby")
            await _assert_zero_scroll(page, 1440, 900, "standby")
            await page.screenshot(path=str(SCREENSHOTS_DIR / "01_studio_standby.png"))
            print("[OK] Captured 01_studio_standby.png", flush=True)

        # 2. Scenario A (Dolibarr self-healing F02+F08 — also primes live telemetry budget/handoffs for 07)
        if _want("02") or _want("07"):
            await page.click("#btnScenarioA")
            await page.wait_for_function(
                "() => { const t = document.querySelector('#triggerFeedback')?.innerText || ''; return t.includes('POSTED') && t.includes('SCN-A-'); }",
                timeout=90000,
            )
            await page.wait_for_timeout(400)
            if _want("02"):
                await _assert_zero_scroll(page, 1440, 900, "scenario_A")
                await page.screenshot(path=str(SCREENSHOTS_DIR / "02_scenario_a_healed.png"))
                print("[OK] Captured 02_scenario_a_healed.png", flush=True)

                # Validate interactive Twin 3/3 modal opens/closes cleanly without breaking scroll
                await page.click("#vpTwinBadge")
                await page.wait_for_selector("#twinVerifyModalBackdrop.open", timeout=3000)
                await page.click("#closeTwinModalBtn")

        # 3. Scenario B (HITL >= 50,000 -> Redis GraphInterrupt suspended)
        if _want("03") or _want("07"):
            await page.click("#btnScenarioB")
            await page.wait_for_function(
                "() => (document.querySelector('#hitlInterruptId')?.innerText || '').startsWith('INT-')",
                timeout=25000,
            )
            await page.wait_for_timeout(300)
            if _want("03"):
                await _assert_zero_scroll(page, 1366, 768, "scenario_B")
                await _assert_zero_scroll(page, 1440, 900, "scenario_B")
                await page.screenshot(path=str(SCREENSHOTS_DIR / "03_scenario_b_hitl.png"))
                print("[OK] Captured 03_scenario_b_hitl.png", flush=True)

            # Approve to clear HITL cleanly
            await page.click("#hitlApproveBtn")
            await page.wait_for_function(
                "() => document.querySelector('#hitlInterruptId')?.innerText === '无断点'",
                timeout=60000,
            )

        # 4. Scenario C (F12 cross-DB tamper -> Saga Rollback)
        if _want("04"):
            await page.click("#btnScenarioC")
            await page.wait_for_function(
                "() => (document.querySelector('#triggerFeedback')?.innerText || '').includes('ROLLED_BACK')",
                timeout=90000,
            )
            await page.wait_for_timeout(400)
            await _assert_zero_scroll(page, 1440, 900, "scenario_C")
            await page.screenshot(path=str(SCREENSHOTS_DIR / "04_scenario_c_saga.png"))
            print("[OK] Captured 04_scenario_c_saga.png", flush=True)

        # 5. ChaosBench Tab (4-variant ablation + external SOTA + 10k savings strip)
        if _want("05"):
            await page.click("#tabBtnBench")
            await page.wait_for_function(
                "() => document.querySelectorAll('#benchMatrixBody tr').length >= 12",
                timeout=15000,
            )
            await page.wait_for_timeout(350)
            await _assert_zero_scroll(page, 1366, 768, "chaosbench")
            await _assert_zero_scroll(page, 1440, 900, "chaosbench")
            await page.screenshot(path=str(SCREENSHOTS_DIR / "05_chaosbench_tab.png"))
            print("[OK] Captured 05_chaosbench_tab.png", flush=True)

        # 7. Audit -> openJiuwen Ecosystem Telemetry View
        if _want("07"):
            await page.click("#tabBtnAudit")
            await page.click("#subTabEcoTelemetry")
            await page.wait_for_function(
                "() => (document.querySelector('#ecoTelemetryView')?.innerText || '').includes('InProcessMessager')",
                timeout=8000,
            )
            await page.wait_for_timeout(300)
            await _assert_zero_scroll(page, 1366, 768, "ecosystem")
            await _assert_zero_scroll(page, 1440, 900, "ecosystem")
            await page.screenshot(path=str(SCREENSHOTS_DIR / "07_ecosystem_telemetry.png"))
            print("[OK] Captured 07_ecosystem_telemetry.png", flush=True)

        # 6. Switch to 2nd Heterogeneous System (Legacy Expense Portal :8104) & run live heal
        if _want("06"):
            await page.click("#tabBtnOverview")
            await page.select_option("#targetProfileSelect", "legacy-expense-portal")
            await page.wait_for_timeout(400)
            await page.click("#btnScenarioA")
            await page.wait_for_function(
                "() => { const t = document.querySelector('#triggerFeedback')?.innerText || ''; return t.includes('POSTED') && t.includes('EXP-A-'); }",
                timeout=90000,
            )
            await page.wait_for_function(
                "() => { const body = document.querySelector('#liveLedgerBody')?.innerText || ''; return body.includes('EXP-A-'); }",
                timeout=15000,
            )
            await page.wait_for_timeout(350)
            await _assert_zero_scroll(page, 1440, 900, "expense_portal")
            await page.screenshot(path=str(SCREENSHOTS_DIR / "06_heterogeneous_portal.png"))
            print("[OK] Captured 06_heterogeneous_portal.png", flush=True)

            # Verify Profile Import Modal hot-registration works via UI
            await page.click("#openManualDrawerBtn")
            await page.click("#openProfileModalBtn")
            await page.wait_for_selector("#profileImportModalBackdrop.open", timeout=3000)
            await page.click("#btnSubmitProfileImport")
            await page.wait_for_function(
                "() => (document.querySelector('#profileImportStatus')?.className || '').includes('live')",
                timeout=8000,
            )
            await page.click("#closeProfileModalBtn")

        await context.close()
        await browser.close()

    assert console_errors == [], f"Console errors: {console_errors}"
    assert page_errors == [], f"Page errors: {page_errors}"

    cleanup_dirty_records()
    cleanup_expense_portal_records()
    async with httpx.AsyncClient(timeout=30.0) as cli:
        await cli.post(f"{base_url}/api/demo/reset", headers={"X-API-Key": api_key})

    print("SCREENSHOTS CAPTURED & ZERO-SCROLL VERIFIED!", sorted(only_ids) if only_ids else "ALL 7")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Capture BeeBridge Studio 1440x900 screenshots")
    parser.add_argument("--only", default="", help="Comma-separated IDs to capture, e.g. 03,07")
    args = parser.parse_args()
    only = {s.strip().zfill(2) for s in args.only.split(",") if s.strip()} if args.only.strip() else None
    asyncio.run(main(only_ids=only))
