"""Stage 1 并发锁、Playwright 信号量零泄漏与公网限流体验模式自动化测试。"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import shutil
import tempfile
import time
import unittest
import uuid

from fastapi.testclient import TestClient

from apps.chaos_proxy.fault_catalog import FaultId
from apps.ops_console.backend import api as console_api
from packages.openjiuwen_legacy_mcp.config import get_settings
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    query_dolibarr_records,
)
from packages.openjiuwen_legacy_mcp.tier1_compiled import (
    BrowserSessionManager,
    get_active_browser_count,
    get_peak_browser_count,
    managed_playwright_browser,
    reset_browser_metrics,
)
from packages.openjiuwen_legacy_mcp.workflow_engine import (
    acquire_idempotency_lock,
    active_idempotency_locks_count,
)
from packages.swarm_agents.swarmflow_entry import BeeBridgeSwarmOrchestrator


class TestConcurrencyAndCleanup(unittest.TestCase):
    def test_same_idempotency_key_serializes_and_gc_locks(self) -> None:
        async def _run() -> list[tuple[int, float, float]]:
            events: list[tuple[int, float, float]] = []

            async def _worker(idx: int) -> None:
                async with acquire_idempotency_lock("CONC-SAME-KEY-001"):
                    t0 = time.perf_counter()
                    await asyncio.sleep(0.06)
                    t1 = time.perf_counter()
                    events.append((idx, t0, t1))

            await asyncio.gather(*(_worker(i) for i in range(3)))
            self.assertEqual(active_idempotency_locks_count(), 0)
            return events

        timeline = asyncio.run(_run())
        self.assertEqual(len(timeline), 3)
        timeline.sort(key=lambda x: x[1])
        for i in range(len(timeline) - 1):
            self.assertLessEqual(
                timeline[i][2],
                timeline[i + 1][1] + 0.005,
                f"Same idempotency_key overlapped: {timeline}",
            )

    def test_different_idempotency_keys_run_concurrently(self) -> None:
        async def _run() -> float:
            t0 = time.perf_counter()

            async def _worker(key: str) -> None:
                async with acquire_idempotency_lock(key):
                    await asyncio.sleep(0.08)

            await asyncio.gather(_worker("CONC-DIFF-A"), _worker("CONC-DIFF-B"), _worker("CONC-DIFF-C"))
            elapsed = time.perf_counter() - t0
            self.assertEqual(active_idempotency_locks_count(), 0)
            return elapsed

        elapsed = asyncio.run(_run())
        self.assertLess(elapsed, 0.20, f"Different keys should execute concurrently, took {elapsed:.3f}s")

    def test_browser_semaphore_limits_concurrency_and_zero_leak_on_exception(self) -> None:
        prev_max = os.environ.get("MAX_CONCURRENT_BROWSERS")
        os.environ["MAX_CONCURRENT_BROWSERS"] = "2"
        reset_browser_metrics()

        async def _run() -> None:
            async def _ok_task(idx: int) -> None:
                async with BrowserSessionManager(headless=True) as page:
                    await page.set_content(f"<html><body><h1>Worker {idx}</h1></body></html>")
                    await page.wait_for_timeout(80)

            async def _failing_task(idx: int) -> None:
                async with managed_playwright_browser(headless=True, kind="live") as (_, _, page):
                    await page.set_content(f"<html><body><h1>Fail {idx}</h1></body></html>")
                    raise RuntimeError(f"Simulated mid-flight failure {idx}")

            results = await asyncio.gather(
                _ok_task(1),
                _failing_task(2),
                _ok_task(3),
                _failing_task(4),
                return_exceptions=True,
            )
            errs = [r for r in results if isinstance(r, Exception)]
            self.assertEqual(len(errs), 2)
            self.assertLessEqual(get_peak_browser_count("live"), 2)
            self.assertEqual(get_active_browser_count(), 0)

        try:
            asyncio.run(_run())
        finally:
            if prev_max is None:
                os.environ.pop("MAX_CONCURRENT_BROWSERS", None)
            else:
                os.environ["MAX_CONCURRENT_BROWSERS"] = prev_max
            reset_browser_metrics()

    def test_public_demo_mode_rate_limit_and_reset_endpoint(self) -> None:
        prev_pub = os.environ.get("PUBLIC_DEMO_MODE")
        prev_lim = os.environ.get("DEMO_RATE_LIMIT_PER_MIN")
        os.environ["PUBLIC_DEMO_MODE"] = "true"
        os.environ["DEMO_RATE_LIMIT_PER_MIN"] = "3"
        get_settings(reload=True)
        console_api.DEMO_RATE_LIMITER.reset()

        try:
            client = TestClient(console_api.app)
            h = client.get("/api/health")
            self.assertEqual(h.status_code, 200)
            self.assertTrue(h.json()["public_demo_mode"])
            self.assertFalse(h.json()["auth_required"])

            # 只读查询在公网体验模式下放行
            self.assertEqual(client.get("/api/overview").status_code, 200)

            # 受控 POST 在限流阈值 3 次内放行，第 4 次返回 429
            for i in range(3):
                r = client.post("/api/chaos/reset", headers={"X-Forwarded-For": "203.0.113.88"})
                self.assertEqual(r.status_code, 200, f"Call {i + 1} failed: {r.text}")

            r4 = client.post("/api/chaos/reset", headers={"X-Forwarded-For": "203.0.113.88"})
            self.assertEqual(r4.status_code, 429)
            self.assertEqual(r4.json()["error_code"], "RATE_LIMIT_EXCEEDED")

            # 管理接口 /api/demo/reset 必须仍然受 X-API-Key 严格保护
            unauth_reset = client.post("/api/demo/reset")
            self.assertEqual(unauth_reset.status_code, 401)

            api_key = console_api._get_console_api_key()
            auth_reset = client.post("/api/demo/reset", headers={"X-API-Key": api_key})
            self.assertEqual(auth_reset.status_code, 200)
            body = auth_reset.json()
            self.assertEqual(body["status"], "reset")
            self.assertTrue(body["cleanup"]["dual_db_posted_balanced"])
        finally:
            console_api.DEMO_RATE_LIMITER.reset()
            if prev_pub is None:
                os.environ.pop("PUBLIC_DEMO_MODE", None)
            else:
                os.environ["PUBLIC_DEMO_MODE"] = prev_pub
            if prev_lim is None:
                os.environ.pop("DEMO_RATE_LIMIT_PER_MIN", None)
            else:
                os.environ["DEMO_RATE_LIMIT_PER_MIN"] = prev_lim
            get_settings(reload=True)

    def test_concurrent_orchestrator_messager_isolation(self) -> None:
        ensure_legacy_stack_ready(wait_seconds=25.0)
        k1 = f"CONC-ORC1-{uuid.uuid4().hex[:6].upper()}"
        k2 = f"CONC-ORC2-{uuid.uuid4().hex[:6].upper()}"

        async def _run() -> tuple[dict, dict]:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                sk = base / "skills"
                if (Path(__file__).resolve().parents[1] / "packages" / "swarm_agents" / "skills").exists():
                    shutil.copytree(
                        Path(__file__).resolve().parents[1] / "packages" / "swarm_agents" / "skills",
                        sk,
                    )
                o1 = BeeBridgeSwarmOrchestrator(runtime_dir=base / "r1", skills_root=sk, redis_url="")
                o2 = BeeBridgeSwarmOrchestrator(runtime_dir=base / "r2", skills_root=sk, redis_url="")
                res1, res2 = await asyncio.wait_for(
                    asyncio.gather(
                        o1.execute_order(
                            {"idempotency_key": k1, "vendor": "Conc-Heal", "amount": 15800.0, "tax_id": "TAX1"},
                            chaos_faults=[FaultId.F02, FaultId.F08],
                        ),
                        o2.execute_order(
                            {"idempotency_key": k2, "vendor": "Conc-Saga", "amount": 19200.0, "tax_id": "TAX2"},
                            chaos_faults=[FaultId.F12],
                        ),
                    ),
                    timeout=90.0,
                )
                return res1, res2

        try:
            r1, r2 = asyncio.run(_run())
            self.assertEqual(r1["status"], "POSTED")
            # F12 changes a business field, which rules out automatic compensation.
            self.assertEqual(r2["status"], "REVIEW_REQUIRED")
            self.assertEqual(r2["rollback_steps"], [])
            for name, db, amount in [("erp", ERP_DB_NAME, 19200.0), ("treasury", TREASURY_DB_NAME, 17280.0)]:
                rows = query_dolibarr_records(db, k2)
                self.assertEqual(len(rows), 1)
                self.assertEqual(len(r2[name + "_rows"]), 1)
                self.assertEqual(rows[0]["rowid"], r2[name + "_rows"][0]["rowid"])
                self.assertEqual(rows[0]["status"], "POSTED")
                self.assertEqual(rows[0]["amount"], amount)
            self.assertEqual(get_active_browser_count(), 0)
        finally:
            delete_dolibarr_test_records([k1, k2], ERP_DB_NAME)
            delete_dolibarr_test_records([k1, k2], TREASURY_DB_NAME)


if __name__ == "__main__":
    unittest.main()
