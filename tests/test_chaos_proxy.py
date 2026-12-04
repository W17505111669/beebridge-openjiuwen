"""Step 3 单元测试：验证 12 类改版故障目录、真实 Dolibarr HTML DOM 变异、载荷篡改与 FastAPI 混沌控制接口。"""
import asyncio
import unittest

from fastapi.testclient import TestClient

from apps.chaos_proxy.fault_catalog import FAULT_CATALOG, WEEKEND_UPGRADE_PRESET, FaultId
from apps.chaos_proxy.mutator import ChaosMutator
from apps.chaos_proxy.server import app as chaos_app
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    DOLIBARR_ADMIN_PASSWORD,
    DOLIBARR_ERP_URL,
    ensure_legacy_stack_ready,
    login_dolibarr_page,
)
from packages.openjiuwen_legacy_mcp.tier1_compiled import BrowserSessionManager


async def _fetch_real_dolibarr_create_html() -> str:
    vault = CredentialVault(master_key="chaos_unit_key")
    sec = vault.put_secret("doli_pwd", DOLIBARR_ADMIN_PASSWORD)
    async with BrowserSessionManager(headless=True) as page:
        await login_dolibarr_page(page, DOLIBARR_ERP_URL, vault, sec)
        await page.goto(f"{DOLIBARR_ERP_URL}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
        return await page.content()


class TestChaosProxy(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._proc = ensure_legacy_stack_ready()

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._proc is not None:
            cls._proc.terminate()

    def setUp(self) -> None:
        self.client = TestClient(chaos_app)
        self.client.post("/chaos/reset")

    def test_catalog_has_all_12_faults(self) -> None:
        self.assertEqual(len(FAULT_CATALOG), 12)
        for idx in range(1, 13):
            self.assertIn(FaultId(f"F{idx:02d}"), FAULT_CATALOG)

    def test_weekend_upgrade_preset_api(self) -> None:
        resp = self.client.post("/chaos/preset/weekend_upgrade")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["active_faults"], [f.value for f in WEEKEND_UPGRADE_PRESET])

        status = self.client.get("/chaos/status").json()
        self.assertIn("F05", status["active_faults"])
        self.assertIn("__BEEBRIDGE_CHAOS_FAULTS__", status["init_script"])

    def test_real_dolibarr_html_mutations_and_canvas(self) -> None:
        base_html = asyncio.run(_fetch_real_dolibarr_create_html())
        mutated = ChaosMutator(WEEKEND_UPGRADE_PRESET).mutate_html(base_html)
        self.assertIn("btn-x92a-mutated", mutated)
        self.assertIn("Save and Submit", mutated)
        self.assertIn("Save as Draft", mutated)
        self.assertIn("compliance-gate-modal", mutated)

        canvas_html = ChaosMutator([FaultId.F08]).mutate_html(base_html)
        self.assertIn("canvas-submit-btn", canvas_html)

    def test_silent_field_drop_mutation(self) -> None:
        mutator = ChaosMutator([FaultId.F12])
        payload = {"idempotency_key": "DOLI-001", "capital": 1000.0}
        tampered = mutator.mutate_payload(payload)
        self.assertNotEqual(tampered["capital"], payload["capital"])


if __name__ == "__main__":
    unittest.main()
