"""Step 4 单元测试：验证 Pydantic 强类型契约序列化与统一错误码异常层级。"""
import unittest

from packages.openjiuwen_legacy_mcp.errors import (
    AmbiguityHaltError,
    ErrorCode,
    HighRiskApprovalRequiredError,
    ReconciliationFailedError,
)
from packages.openjiuwen_legacy_mcp.schemas import (
    AuditBundle,
    CompiledSkillSpec,
    DisambiguationDecision,
    DisambiguationResult,
    ElementFingerprint,
    ExecutionTier,
    ExecutionTraceEvent,
    SOPStep,
    TwinSnapshot,
    VirtualMCPToolSpec,
)


class TestSchemasAndErrors(unittest.TestCase):
    def test_fingerprint_and_skill_roundtrip(self) -> None:
        fp = ElementFingerprint(
            stable_attrs={"name": "saveSubmit"},
            text_label="提交财务凭证",
            aria_role="button",
            business_intent="submit_voucher",
        )
        skill = CompiledSkillSpec(
            skill_id="erp-voucher-entry",
            version="1.1.0",
            target_url="http://127.0.0.1:8101/voucher/new",
            steps=[SOPStep(step_id=1, intent="submit", action="click", selector="#btn-submit-voucher", fingerprint=fp)],
        )
        raw = skill.json()
        restored = CompiledSkillSpec.parse_raw(raw)
        self.assertEqual(restored.skill_id, "erp-voucher-entry")
        self.assertEqual(restored.steps[0].fingerprint.stable_attrs["name"], "saveSubmit")

    def test_audit_and_trace_models(self) -> None:
        ev = ExecutionTraceEvent(
            run_id="run_001",
            role="runner",
            tier=ExecutionTier.TIER1_COMPILED,
            step_index=1,
            token_used=0,
            latency_ms=120.5,
            status="OK",
        )
        bundle = AuditBundle(
            run_id="run_001",
            idempotency_key="VCH-001",
            tool_name="erp.create_voucher",
            tier_used="Tier1_Compiled",
            twin_verified=True,
            reconciliation_rate=1.0,
        )
        tool = VirtualMCPToolSpec(
            tool_name="erp.create_voucher",
            description="Create ERP voucher",
            skill_id="erp-voucher-entry",
            input_schema={"type": "object"},
            saga_compensate_tool="erp.void_voucher",
        )
        snap = TwinSnapshot(
            snapshot_id="snap_001",
            target_url="http://127.0.0.1:8101/voucher/new",
            failed_step_id=11,
            error_code=ErrorCode.AMBIGUITY_HALT.value,
            sanitized_html="<html></html>",
        )
        res = DisambiguationResult(decision=DisambiguationDecision.HALT_AMBIGUOUS, uniqueness_margin=0.06)
        self.assertEqual(ev.token_used, 0)
        self.assertEqual(bundle.reconciliation_rate, 1.0)
        self.assertEqual(tool.saga_compensate_tool, "erp.void_voucher")
        self.assertEqual(snap.failed_step_id, 11)
        self.assertEqual(res.decision, DisambiguationDecision.HALT_AMBIGUOUS)

    def test_error_codes(self) -> None:
        e1 = AmbiguityHaltError("margin too low", {"margin": 0.06})
        e2 = HighRiskApprovalRequiredError("amount > 50k", interrupt_id="INT-001")
        e3 = ReconciliationFailedError("amount mismatch")
        self.assertEqual(e1.code, ErrorCode.AMBIGUITY_HALT)
        self.assertEqual(e2.interrupt_id, "INT-001")
        self.assertEqual(e3.code, ErrorCode.RECONCILIATION_FAILED)


if __name__ == "__main__":
    unittest.main()
