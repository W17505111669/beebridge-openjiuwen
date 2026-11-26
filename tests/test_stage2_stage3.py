import uuid
"""Step 5–13 全量单元测试：零明文安全、多信号歧义熔断、热路径 0 Token、影子孪生、不变量与 JIT 回编译。"""
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from apps.chaos_proxy.fault_catalog import WEEKEND_UPGRADE_PRESET, FaultId
from apps.chaos_proxy.mutator import ChaosMutator
from apps.legacy_targets.erp_app import erp_app, erp_voucher_form
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.errors import AmbiguityHaltError, InvariantViolationError, LocatorNotFoundError, SecretLeakError
from packages.openjiuwen_legacy_mcp.fingerprint import extract_candidates_from_html, score_and_disambiguate
from packages.openjiuwen_legacy_mcp.jit_compiler import JITSkillCompiler, WorkSwarmSkillEvolver
from packages.openjiuwen_legacy_mcp.mcp_server import LegacyMCPServer, LegacyMCPSelfHealingRail
from packages.openjiuwen_legacy_mcp.sanitizer import sanitize_headers, sanitize_text, verify_no_secret_leak
from packages.openjiuwen_legacy_mcp.schemas import CompiledSkillSpec, ElementFingerprint, HAREntry, SOPStep, VirtualMCPToolSpec
from packages.openjiuwen_legacy_mcp.tier1_compiled import Tier0ProtocolExecutor, Tier1CompiledExecutor
from packages.twin_sandbox.snapshot_capture import capture_twin_snapshot
from packages.twin_sandbox.twin_runner import ShadowTwinSandbox


def _make_baseline_skill() -> CompiledSkillSpec:
    fp = ElementFingerprint(
        stable_attrs={"name": "saveSubmit", "type": "submit"},
        text_label="提交财务凭证",
        aria_role="button",
        business_intent="submit_voucher",
    )
    return CompiledSkillSpec(
        skill_id="erp-voucher-entry",
        version="1.1.0",
        target_url="http://127.0.0.1:8101/voucher/new",
        steps=[
            SOPStep(step_id=1, intent="fill_voucher_no", action="fill", selector="#voucher-no", value_key="idempotency_key"),
            SOPStep(step_id=2, intent="fill_vendor", action="fill", selector="#vendor-name", value_key="vendor"),
            SOPStep(step_id=3, intent="fill_amount", action="fill", selector="#amount-input", value_key="amount"),
            SOPStep(step_id=4, intent="fill_tax_id", action="fill", selector="#tax-input", value_key="tax_id"),
            SOPStep(step_id=5, intent="fill_secret", action="fill_secret", selector="#op-secret", value_key="operator_secret"),
            SOPStep(step_id=11, intent="submit_voucher", action="click", selector="#btn-submit-voucher", fingerprint=fp),
        ],
    )


class TestStage2And3Pipeline(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.vault = CredentialVault(master_key="unit_test_master_key_v4")
        self.secret_handle = self.vault.put_secret("erp_op_pwd", "BeeBridge#2026!")
        self.erp_client = TestClient(erp_app)

    async def test_security_vault_and_sanitizer(self) -> None:
        self.assertNotIn("BeeBridge#2026!", repr(self.secret_handle))
        sink = {}
        log_meta = await self.vault.safe_fill_secret(sink, "operator_secret", self.secret_handle)
        self.assertEqual(sink["operator_secret"], "BeeBridge#2026!")
        self.assertNotIn("BeeBridge#2026!", str(log_meta))

        dirty = "Bearer sk-1234567890abcdef phone 13812345678 pwd BeeBridge#2026!"
        clean = sanitize_text(dirty, registered_secrets=self.vault.registered_plaintexts())
        self.assertTrue(verify_no_secret_leak(clean, self.vault.registered_plaintexts()))
        self.assertNotIn("13812345678", clean)

        headers = sanitize_headers({"Cookie": "LEGACY_SID=abc", "Authorization": "Bearer secret"})
        self.assertEqual(headers["Cookie"], "***HEADER_REDACTED***")

        with self.assertRaises(SecretLeakError):
            verify_no_secret_leak("leaked BeeBridge#2026!", self.vault.registered_plaintexts())

    def test_fingerprint_disambiguation_and_ambiguity_halt(self) -> None:
        base_html = erp_voucher_form()
        fp = _make_baseline_skill().steps[-1].fingerprint
        # F01 + F02: ID 变更 + 文案替换 -> 唯一消解成功
        mutated_ok = ChaosMutator([FaultId.F01, FaultId.F02]).mutate_html(base_html)
        res = score_and_disambiguate(fp, extract_candidates_from_html(mutated_ok))
        self.assertEqual(res.decision.value, "PROCEED")

        # F07 双相似按钮 -> 构造同等权重触发歧义熔断
        ambig_fp = ElementFingerprint(text_label="保存", aria_role="button", stable_attrs={})
        mutated_ambig = ChaosMutator([FaultId.F02, FaultId.F07]).mutate_html(base_html)
        with self.assertRaises(AmbiguityHaltError):
            score_and_disambiguate(ambig_fp, extract_candidates_from_html(mutated_ambig), min_score=0.45, min_margin=0.15)

    async def test_hot_path_zero_token_then_twin_heal_and_jit_recompile(self) -> None:
        skill = _make_baseline_skill()
        executor = Tier1CompiledExecutor(vault=self.vault)

        def submit_to_erp(data: dict) -> dict:
            r = self.erp_client.post("/voucher/submit", data=data)
            return r.json()

        # Run 1: 基线热路径 -> 0 Token 直通
        res1 = await executor.execute(
            run_id="run_hot_1",
            skill=skill,
            html_page=erp_voucher_form(),
            payload={"idempotency_key": f"VCH-UT-1-{uuid.uuid4().hex[:6]}", "vendor": "华东精密", "amount": 12000.0, "tax_id": "91310000MA1K"},
            submit_fn=submit_to_erp,
            secret_handle=self.secret_handle,
        )
        self.assertEqual(res1["token_used"], 0)
        self.assertEqual(res1["submit_result"]["status"], "POSTED")

        # Tier 0 协议查询
        t0_res = Tier0ProtocolExecutor().execute_query(self.erp_client, "/voucher/list")
        self.assertEqual(t0_res["token_used"], 0)

        # 开启周末改版（F01+F02+F05+F07）-> 热路径精准熔断
        weekend_html = ChaosMutator(WEEKEND_UPGRADE_PRESET).mutate_html(erp_voucher_form())
        with self.assertRaises(LocatorNotFoundError):
            await executor.execute(
                run_id="run_chaos_2",
                skill=skill,
                html_page=weekend_html,
                payload={"idempotency_key": f"VCH-UT-2-{uuid.uuid4().hex[:6]}", "vendor": "华东精密", "amount": 68500.0, "tax_id": "91310000MA1K"},
                submit_fn=submit_to_erp,
                secret_handle=self.secret_handle,
            )

        # Record-to-Twin 抓取脱敏快照 -> 离线自愈 -> 3/3 形式化不变量回归 -> JIT 回编译 -> /evolve
        snap = capture_twin_snapshot(
            snapshot_id="snap_ut_002",
            target_url=skill.target_url,
            raw_html=weekend_html,
            failed_step_id=11,
            error_code="BB_E002_LOCATOR_NOT_FOUND",
            har_entries=[HAREntry(method="GET", url=skill.target_url, request_headers={"Cookie": "SID=secret"})],
            registered_secrets=self.vault.registered_plaintexts(),
        )
        twin = ShadowTwinSandbox()
        patch = twin.run_offline_healing(snap, skill)
        self.assertEqual(patch.level, "L2_plan")
        self.assertEqual(len(patch.added_steps), 3)

        evolved_skill, diff_lines = JITSkillCompiler().compile(skill, patch)
        self.assertEqual(evolved_skill.version, "1.2.0")

        test_cases = [
            {"idempotency_key": "T1", "vendor": "A", "amount": 12000.0, "tax_id": "TAX1"},
            {"idempotency_key": "T2", "vendor": "B", "amount": 68500.0, "tax_id": "TAX2"},
            {"idempotency_key": "T3", "vendor": "C", "amount": 9850.5, "tax_id": "TAX3"},
        ]
        report = twin.verify_patch_in_twin(snap, evolved_skill, test_cases)
        self.assertEqual(report.status, "VERIFIED_READY_FOR_APPROVAL")
        self.assertEqual(report.outbound_prod_calls, 0)

        # 篡改载荷必须被不变量拦截
        with self.assertRaises(InvariantViolationError):
            twin.verify_patch_in_twin(snap, evolved_skill, test_cases, simulate_tamper=True)

        # 写回 WorkSwarm SKILL.md 并用新技能在周末改版页面上 0 Token 直通！
        with tempfile.TemporaryDirectory() as tmpdir:
            evolver = WorkSwarmSkillEvolver(Path(tmpdir))
            pub = evolver.publish_evolved_skill(evolved_skill, diff_lines, reconciliation_rate=1.0)
            self.assertTrue(Path(pub["skill_md"]).exists())

        res3 = await executor.execute(
            run_id="run_evolved_3",
            skill=evolved_skill,
            html_page=weekend_html,
            payload={"idempotency_key": f"VCH-UT-3-{uuid.uuid4().hex[:6]}", "vendor": "华东精密", "amount": 68500.0, "tax_id": "91310000MA1K"},
            submit_fn=submit_to_erp,
            secret_handle=self.secret_handle,
        )
        self.assertEqual(res3["token_used"], 0)
        self.assertEqual(res3["skill_version"], "1.2.0")

    async def test_mcp_gateway_and_rail_idempotency(self) -> None:
        server = LegacyMCPServer()
        call_count = 0

        async def handler(args: dict) -> dict:
            nonlocal call_count
            call_count += 1
            return {"status": "POSTED", "idempotency_key": args["idempotency_key"]}

        server.register_tool(
            VirtualMCPToolSpec(
                tool_name="erp.create_voucher",
                description="Create voucher",
                skill_id="erp-voucher-entry",
                input_schema={"type": "object"},
                saga_compensate_tool="erp.void_voucher",
            ),
            handler,
        )
        rail = LegacyMCPSelfHealingRail(server)
        reg = {}
        self.assertIn("erp.create_voucher", rail.register_tools_to_agent(reg))
        r1 = await rail.invoke("erp.create_voucher", {"idempotency_key": "IDEM-1"})
        r2 = await rail.invoke("erp.create_voucher", {"idempotency_key": "IDEM-1"})
        self.assertEqual(call_count, 1)
        self.assertTrue(r2.get("idempotent_replay"))


if __name__ == "__main__":
    unittest.main()
