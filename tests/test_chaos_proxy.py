"""Step 3 单元测试：验证 12 类改版故障目录、DOM 变异、载荷篡改与 FastAPI 混沌控制接口。"""
import unittest

from fastapi.testclient import TestClient

from apps.chaos_proxy.fault_catalog import FAULT_CATALOG, WEEKEND_UPGRADE_PRESET, FaultId
from apps.chaos_proxy.mutator import ChaosMutator
from apps.chaos_proxy.server import app as chaos_app
from apps.legacy_targets.erp_app import erp_voucher_form


class TestChaosProxy(unittest.TestCase):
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

    def test_html_mutations_weekend_upgrade_and_canvas(self) -> None:
        base_html = erp_voucher_form()
        mutator = ChaosMutator(WEEKEND_UPGRADE_PRESET)
        mutated = mutator.mutate_html(base_html)
        self.assertIn("btn-x92a-mutated", mutated)
        self.assertIn("保存并提交", mutated)
        self.assertIn("保存并新增", mutated)
        self.assertIn("weekend-security-modal", mutated)

        canvas_html = ChaosMutator([FaultId.F08]).mutate_html(base_html)
        self.assertIn("canvas-submit-btn", canvas_html)

    def test_silent_field_drop_mutation(self) -> None:
        mutator = ChaosMutator([FaultId.F12])
        payload = {"idempotency_key": "VCH-001", "amount": 1000.0}
        tampered = mutator.mutate_payload(payload)
        self.assertNotEqual(tampered["amount"], payload["amount"])


if __name__ == "__main__":
    unittest.main()
