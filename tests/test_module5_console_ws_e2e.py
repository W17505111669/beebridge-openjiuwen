"""Module 5 & BeeBridge 4.1 新版 React 工作台端到端集成测试（应用目录、接入向导、工作台、审批中心与交互教程）。"""
from __future__ import annotations

import asyncio
import contextlib
import shutil
import socket
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path

from playwright.async_api import async_playwright
import uvicorn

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


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextlib.contextmanager
def _live_console_server():
    ensure_legacy_stack_ready(wait_seconds=25.0)
    reset_chaos()

    orig_runtime = console_api.RUNTIME_DIR
    orig_cp = console_api.CHECKPOINTER
    orig_ledger = console_api.LEDGER
    orig_mem = console_api.MEMORY_STORE
    orig_skills = console_api.SKILLS_ROOT

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        skills_tmp = tmp / "skills"
        shutil.copytree(orig_skills, skills_tmp)
        console_api.RUNTIME_DIR = tmp / "runtime"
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
            console_api.RUNTIME_DIR = orig_runtime
            console_api.CHECKPOINTER = orig_cp
            console_api.LEDGER = orig_ledger
            console_api.MEMORY_STORE = orig_mem
            console_api.SKILLS_ROOT = orig_skills
            reset_chaos()


class Module5ConsoleWsE2ETests(unittest.TestCase):
    def test_new_react_console_catalog_workspace_tutorial_and_insights(self) -> None:
        key1 = f"M5-SPA-{uuid.uuid4().hex[:6].upper()}"
        created_keys = [key1]

        async def _run(base_url: str) -> None:
            console_errors: list[str] = []
            page_errors: list[str] = []

            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                context = await browser.new_context(viewport={"width": 1440, "height": 900})
                page = await context.new_page()
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda err: page_errors.append(str(err)))

                await page.goto(f"{base_url}?api_key={console_api._get_console_api_key()}", wait_until="networkidle")
                await page.wait_for_selector('[data-testid="nav-apps"]', timeout=10000)

                # Verify navigation across Apps -> Workspace -> Approvals -> Insights
                await page.click('[data-testid="nav-workspace"]')
                await page.fill('input[placeholder="AUTO BB-KEY"]', key1)
                await page.click('button:has-text("执行虚拟 MCP 任务")')
                await page.wait_for_function(
                    f"() => document.body.innerText.includes('{key1}')",
                    timeout=45000,
                )

                # Open tucked-away Guided Tutorial drawer
                await page.click('[data-testid="open-tutorial-btn"]')
                await page.wait_for_selector('text="交互教程 · 演练沙箱"', timeout=5000)
                await page.click('button:has-text("运行演练 A")')
                await page.wait_for_function(
                    "() => document.body.innerText.includes('SCN-A-')",
                    timeout=90000,
                )

                # Check Insights (Audit + Telemetry + ChaosBench)
                await page.click('[data-testid="nav-insights"]')
                await page.wait_for_function(
                    "() => document.body.innerText.includes('sha256:')",
                    timeout=10000,
                )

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
        finally:
            delete_dolibarr_test_records(created_keys, ERP_DB_NAME)
            delete_dolibarr_test_records(created_keys, TREASURY_DB_NAME)


if __name__ == "__main__":
    unittest.main()
