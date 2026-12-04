"""Step 5–13 全量集成与单元测试：零明文安全、多信号歧义熔断、真实 Dolibarr 0 Token、影子孪生、不变量与 JIT 回编译。"""
from __future__ import annotations

import asyncio
import json
import socket
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request

from apps.chaos_proxy.fault_catalog import WEEKEND_UPGRADE_PRESET, FaultId
from apps.chaos_proxy.mutator import ChaosMutator
from apps.chaos_proxy.playwright_interceptor import PlaywrightChaosInterceptor
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    DOLIBARR_ADMIN_PASSWORD,
    DOLIBARR_ERP_URL,
    ERP_DB_NAME,
    build_dolibarr_baseline_skill,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    login_dolibarr_page,
    query_dolibarr_records,
)
from packages.openjiuwen_legacy_mcp.errors import (
    AmbiguityHaltError,
    InvariantViolationError,
    LocatorNotFoundError,
    SecretLeakError,
)
from packages.openjiuwen_legacy_mcp.fingerprint import extract_candidates_from_html, score_and_disambiguate
from packages.openjiuwen_legacy_mcp.jit_compiler import JITSkillCompiler, WorkSwarmSkillEvolver
from packages.openjiuwen_legacy_mcp.mcp_server import LegacyMCPServer, LegacyMCPSelfHealingRail
from packages.openjiuwen_legacy_mcp.sanitizer import sanitize_headers, sanitize_text, verify_no_secret_leak
from packages.openjiuwen_legacy_mcp.schemas import ElementFingerprint, HAREntry, SOPStep, VirtualMCPToolSpec
from packages.openjiuwen_legacy_mcp.som_annotator import annotate_page_with_som, extract_sanitized_a11y_tree
from packages.openjiuwen_legacy_mcp.tier1_compiled import (
    BrowserSessionManager,
    Tier0ProtocolExecutor,
    Tier1CompiledExecutor,
)
from packages.openjiuwen_legacy_mcp.tier2_multimodal import Tier2MultimodalHealer
from packages.twin_sandbox.snapshot_capture import capture_twin_snapshot
from packages.twin_sandbox.twin_runner import ShadowTwinSandbox


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _BgServer:
    def __init__(self, app: FastAPI, health_path: str = "/health") -> None:
        port = _free_port()
        self.url = f"http://127.0.0.1:{port}"
        self.health_path = health_path
        self._srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        self._thread = threading.Thread(target=self._srv.run, daemon=True)

    def __enter__(self) -> "_BgServer":
        self._thread.start()
        deadline = time.time() + 10.0
        while time.time() < deadline:
            try:
                if httpx.get(f"{self.url}{self.health_path}", timeout=1.0).status_code == 200:
                    return self
            except Exception:
                pass
            time.sleep(0.1)
        raise RuntimeError(f"Server failed to start at {self.url}")

    def __exit__(self, exc_type, exc, tb) -> None:
        self._srv.should_exit = True
        self._thread.join(timeout=5.0)


def _make_local_openai_stub() -> FastAPI:
    app = FastAPI()

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.post("/v1/chat/completions")
    async def chat_completions(req: Request) -> dict:
        await req.json()
        patch_json = {
            "patch_id": "patch_v1_2_0",
            "level": "L2_plan",
            "added_steps": [
                {"step_id": 11, "intent": "open_compliance_modal", "action": "dismiss_modal", "selector": "#compliance-gate-modal", "origin": "L2_healed"},
                {"step_id": 12, "intent": "check_compliance_consent", "action": "check", "selector": "#compliance-consent-check", "origin": "L2_healed"},
                {"step_id": 13, "intent": "confirm_and_return_form", "action": "click", "selector": "#btn-compliance-confirm", "origin": "L2_healed"},
            ],
            "updated_selector": "input[name='save']",
            "updated_action": "click",
            "updated_fingerprint": {
                "stable_attrs": {"name": "save", "type": "submit"},
                "text_label": "Save and Submit",
                "aria_role": "button",
                "business_intent": "submit_thirdparty",
            },
            "reasoning": "检测到 F05 合规弹窗，补齐 3 个前置通关步骤并锁定正式提交按钮 input[name='save']",
        }
        return {
            "id": "chatcmpl-local-stub",
            "model": "local-test-vlm",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(patch_json, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 1420, "completion_tokens": 185, "total_tokens": 1605},
        }

    return app


class TestStage2And3Pipeline(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._proc = ensure_legacy_stack_ready()

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._proc is not None:
            cls._proc.terminate()

    def setUp(self) -> None:
        self.vault = CredentialVault(master_key="unit_test_master_key_v4")
        self.secret_handle = self.vault.put_secret("doli_op_pwd", DOLIBARR_ADMIN_PASSWORD)
        self.created_keys: list[str] = []

    def tearDown(self) -> None:
        delete_dolibarr_test_records(self.created_keys, ERP_DB_NAME)

    async def test_security_vault_and_sanitizer(self) -> None:
        self.assertNotIn(DOLIBARR_ADMIN_PASSWORD, repr(self.secret_handle))
        sink = {}
        log_meta = await self.vault.safe_fill_secret(sink, "operator_secret", self.secret_handle)
        self.assertEqual(sink["operator_secret"], DOLIBARR_ADMIN_PASSWORD)
        self.assertNotIn(DOLIBARR_ADMIN_PASSWORD, str(log_meta))

        dirty = f"Bearer sk-1234567890abcdef phone 13812345678 pwd {DOLIBARR_ADMIN_PASSWORD}"
        clean = sanitize_text(dirty, registered_secrets=self.vault.registered_plaintexts())
        self.assertTrue(verify_no_secret_leak(clean, self.vault.registered_plaintexts()))
        self.assertNotIn("13812345678", clean)

        headers = sanitize_headers({"Cookie": "DOLSESSID_abc=xyz", "Authorization": "Bearer secret"})
        self.assertEqual(headers["Cookie"], "***HEADER_REDACTED***")

        with self.assertRaises(SecretLeakError):
            verify_no_secret_leak(f"leaked {DOLIBARR_ADMIN_PASSWORD}", self.vault.registered_plaintexts())

    async def test_fingerprint_disambiguation_and_ambiguity_halt(self) -> None:
        async with BrowserSessionManager(
            headless=True,
            dolibarr_login={"base_url": DOLIBARR_ERP_URL, "vault": self.vault, "secret_handle": self.secret_handle},
        ) as page:
            await page.goto(f"{DOLIBARR_ERP_URL}/societe/card.php?leftmenu=thirdparties&action=create", wait_until="domcontentloaded")
            base_html = await page.content()

        fp = build_dolibarr_baseline_skill(DOLIBARR_ERP_URL).steps[-1].fingerprint
        assert fp is not None
        mutated_ok = ChaosMutator([FaultId.F01, FaultId.F02]).mutate_html(base_html)
        res = score_and_disambiguate(fp, extract_candidates_from_html(mutated_ok))
        self.assertEqual(res.decision.value, "PROCEED")

        ambig_fp = ElementFingerprint(text_label="Save", aria_role="button", stable_attrs={})
        mutated_ambig = ChaosMutator([FaultId.F02, FaultId.F07]).mutate_html(base_html)
        with self.assertRaises(AmbiguityHaltError):
            score_and_disambiguate(ambig_fp, extract_candidates_from_html(mutated_ambig), min_score=0.45, min_margin=0.15)

    async def test_hot_path_zero_token_then_twin_heal_and_jit_recompile(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with _BgServer(_make_local_openai_stub()) as llm_srv:
                skill = build_dolibarr_baseline_skill(DOLIBARR_ERP_URL)
                executor = Tier1CompiledExecutor(vault=self.vault)

                # Run 1: 真实 Chromium + Dolibarr 基线热路径 -> 0 Token 直通
                k1 = f"UT-HOT-{uuid.uuid4().hex[:6]}"
                self.created_keys.append(k1)
                async with BrowserSessionManager(
                    headless=True,
                    dolibarr_login={"base_url": DOLIBARR_ERP_URL, "vault": self.vault, "secret_handle": self.secret_handle},
                ) as page1:
                    res1 = await executor.execute(
                        run_id="run_hot_1",
                        skill=skill,
                        page=page1,
                        payload={"idempotency_key": k1, "vendor": f"UnitCorp_{k1}", "amount": 12000.0, "tax_id": "91310000MA1K"},
                        secret_handle=self.secret_handle,
                    )
                self.assertEqual(res1["token_used"], 0)
                self.assertIn("POSTED:", res1["receipt_text"])
                self.assertEqual(len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=k1)), 1)

                # Tier 0 异步只读协议查询
                t0_res = await Tier0ProtocolExecutor().aexecute_query(f"{DOLIBARR_ERP_URL}/index.php")
                self.assertEqual(t0_res["token_used"], 0)

                # Run 2: 开启周末改版（F01+F02+F05+F07）-> 真实 Dolibarr Chromium 热路径精准熔断
                weekend_interceptor = PlaywrightChaosInterceptor(WEEKEND_UPGRADE_PRESET)
                k2 = f"UT-CHAOS-{uuid.uuid4().hex[:6]}"
                async with BrowserSessionManager(
                    headless=True,
                    interceptor=weekend_interceptor,
                    dolibarr_login={"base_url": DOLIBARR_ERP_URL, "vault": self.vault, "secret_handle": self.secret_handle},
                ) as page2:
                    with self.assertRaises(LocatorNotFoundError):
                        await executor.execute(
                            run_id="run_chaos_2",
                            skill=skill,
                            page=page2,
                            payload={"idempotency_key": k2, "vendor": f"UnitCorp_{k2}", "amount": 68500.0, "tax_id": "91310000MA1K"},
                            secret_handle=self.secret_handle,
                        )
                    raw_html = await page2.content()
                    a11y_tree = await extract_sanitized_a11y_tree(page2, self.vault.registered_plaintexts())
                    som_png, som_marks = await annotate_page_with_som(page2, registered_secrets=self.vault.registered_plaintexts())

                # Record-to-Twin 抓取脱敏快照 -> 离线自愈 -> 3/3 形式化回归 -> JIT 回编译
                snap = capture_twin_snapshot(
                    snapshot_id="snap_ut_002",
                    target_url=skill.target_url,
                    raw_html=raw_html,
                    failed_step_id=11,
                    error_code="BB_E002_LOCATOR_NOT_FOUND",
                    har_entries=[HAREntry(method="GET", url=skill.target_url, request_headers={"Cookie": "DOLSESSID=secret"})],
                    registered_secrets=self.vault.registered_plaintexts(),
                )
                snap.accessibility_tree = a11y_tree
                snap.som_marks = som_marks

                healer = Tier2MultimodalHealer(
                    llm_base_url=f"{llm_srv.url}/v1",
                    llm_api_key="local-test-key",
                    llm_model="local-test-vlm",
                    vlm_base_url=f"{llm_srv.url}/v1",
                    vlm_api_key="local-test-key",
                    vlm_model="local-test-vlm",
                )
                twin = ShadowTwinSandbox(healer=healer)
                patch = await twin.run_offline_healing(
                    snap,
                    skill,
                    som_screenshot_bytes=som_png,
                    registered_secrets=self.vault.registered_plaintexts(),
                )
                self.assertEqual(patch.level, "L2_plan")
                self.assertEqual(len(patch.added_steps), 3)
                self.assertEqual(patch.prompt_tokens, 1420)

                evolved_skill, diff_lines = JITSkillCompiler().compile(skill, patch)
                self.assertEqual(evolved_skill.version, "1.2.0")

                test_cases = [
                    {"idempotency_key": "T1", "vendor": "A", "amount": 12000.0, "tax_id": "TAX1"},
                    {"idempotency_key": "T2", "vendor": "B", "amount": 68500.0, "tax_id": "TAX2"},
                    {"idempotency_key": "T3", "vendor": "C", "amount": 9850.5, "tax_id": "TAX3"},
                ]
                report = await twin.verify_patch_in_twin(snap, evolved_skill, test_cases)
                self.assertEqual(report.status, "VERIFIED_READY_FOR_APPROVAL")
                self.assertEqual(report.outbound_prod_calls, 0)

                with self.assertRaises(InvariantViolationError):
                    await twin.verify_patch_in_twin(snap, evolved_skill, test_cases, simulate_tamper=True)

                evolver = WorkSwarmSkillEvolver(Path(tmpdir) / "skills")
                pub = evolver.publish_evolved_skill(evolved_skill, diff_lines, reconciliation_rate=1.0)
                self.assertTrue(Path(pub["skill_md"]).exists())

                # Run 3: 用演进后技能在周末改版真实 Dolibarr 页面上 0 Token 直通！
                k3 = f"UT-EVOLVED-{uuid.uuid4().hex[:6]}"
                self.created_keys.append(k3)
                async with BrowserSessionManager(
                    headless=True,
                    interceptor=weekend_interceptor,
                    dolibarr_login={"base_url": DOLIBARR_ERP_URL, "vault": self.vault, "secret_handle": self.secret_handle},
                ) as page3:
                    res3 = await executor.execute(
                        run_id="run_evolved_3",
                        skill=evolved_skill,
                        page=page3,
                        payload={"idempotency_key": k3, "vendor": f"UnitCorp_{k3}", "amount": 68500.0, "tax_id": "91310000MA1K"},
                        secret_handle=self.secret_handle,
                    )
                self.assertEqual(res3["token_used"], 0)
                self.assertEqual(res3["skill_version"], "1.2.0")
                self.assertIn("POSTED:", res3["receipt_text"])
                self.assertEqual(len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=k3)), 1)

    async def test_mcp_gateway_and_rail_idempotency(self) -> None:
        server = LegacyMCPServer()
        call_count = 0

        async def handler(args: dict) -> dict:
            nonlocal call_count
            call_count += 1
            return {"status": "POSTED", "idempotency_key": args["idempotency_key"]}

        server.register_tool(
            VirtualMCPToolSpec(
                tool_name="dolibarr.create_thirdparty",
                description="Create thirdparty record in Dolibarr ERP",
                skill_id="dolibarr-erp-sync",
                input_schema={"type": "object"},
                saga_compensate_tool="dolibarr.void_thirdparty",
            ),
            handler,
        )
        rail = LegacyMCPSelfHealingRail(server)
        reg = {}
        self.assertIn("dolibarr.create_thirdparty", rail.register_tools_to_agent(reg))
        r1 = await rail.invoke("dolibarr.create_thirdparty", {"idempotency_key": "IDEM-1"})
        r2 = await rail.invoke("dolibarr.create_thirdparty", {"idempotency_key": "IDEM-1"})
        self.assertEqual(call_count, 1)
        self.assertTrue(r2.get("idempotent_replay"))


if __name__ == "__main__":
    unittest.main()
