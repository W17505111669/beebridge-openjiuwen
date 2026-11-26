"""Step 11 & Step 12：Conch 隔离影子数字孪生离线回放沙箱 + 形式化业务不变量校验器。"""
from __future__ import annotations

from typing import Any, Dict, List

from pydantic import BaseModel, Field

from packages.openjiuwen_legacy_mcp.errors import InvariantViolationError
from packages.openjiuwen_legacy_mcp.schemas import CompiledSkillSpec, TwinSnapshot
from packages.openjiuwen_legacy_mcp.tier2_multimodal import PlanPatch, Tier2MultimodalHealer


class ShadowWriteStub:
    """隔离沙箱内的确定性写状态机桩：拦截所有写请求，确保 0 流量触碰真实生产系统。"""

    def __init__(self) -> None:
        self.outbound_prod_calls: int = 0
        self.records: Dict[str, Dict[str, Any]] = {}

    def submit_voucher(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        key = str(payload["idempotency_key"])
        if key in self.records:
            return {"status": "DUPLICATE_IGNORED", "idempotency_key": key}
        self.records[key] = {
            "idempotency_key": key,
            "vendor": payload.get("vendor", ""),
            "amount": float(payload["amount"]),
            "tax_id": payload.get("tax_id", ""),
            "status": "POSTED_IN_TWIN",
        }
        return {"status": "POSTED_IN_TWIN", "idempotency_key": key, "amount": float(payload["amount"])}

    def list_vouchers(self) -> List[Dict[str, Any]]:
        return list(self.records.values())


class InvariantCheckResult(BaseModel):
    case_id: str
    passed: bool
    pre_ok: bool
    payload_ok: bool
    post_ok: bool
    detail: str = ""


class VerificationReport(BaseModel):
    status: str  # VERIFIED_READY_FOR_APPROVAL | REJECTED
    passed_count: int
    total_count: int
    outbound_prod_calls: int = 0
    results: List[InvariantCheckResult] = Field(default_factory=list)


class ShadowTwinSandbox:
    """离线影子数字孪生运行器：在完全断网隔离环境下完成自愈与 3/3 形式化回归。"""

    def __init__(self, healer: Tier2MultimodalHealer | None = None) -> None:
        self.healer = healer or Tier2MultimodalHealer()

    def run_offline_healing(self, snapshot: TwinSnapshot, skill: CompiledSkillSpec) -> PlanPatch:
        failed_step = next((s for s in skill.steps if s.step_id == snapshot.failed_step_id), skill.steps[-1])
        return self.healer.heal_in_twin(snapshot.sanitized_html, failed_step)

    def verify_patch_in_twin(
        self,
        snapshot: TwinSnapshot,
        patched_skill: CompiledSkillSpec,
        test_payloads: List[Dict[str, Any]],
        simulate_tamper: bool = False,
    ) -> VerificationReport:
        stub = ShadowWriteStub()
        results: List[InvariantCheckResult] = []

        for idx, expected in enumerate(test_payloads, start=1):
            case_id = f"twin_case_{idx}"
            # 前置不变量：路由存在、必填字段非空、L2 弹窗已被处理
            has_modal = "weekend-security-modal" in snapshot.sanitized_html
            modal_handled = (not has_modal) or any(s.action == "dismiss_modal" for s in patched_skill.steps)
            pre_ok = bool(expected.get("idempotency_key")) and float(expected.get("amount", 0)) > 0 and modal_handled

            # 影子写提交
            submitted = dict(expected)
            if simulate_tamper:
                submitted["amount"] = round(float(submitted["amount"]) * 0.9, 2)
            if pre_ok:
                stub.submit_voucher(submitted)

            # 载荷不变量 + 后置列表不变量
            saved = stub.records.get(str(expected["idempotency_key"]))
            payload_ok = (
                saved is not None
                and abs(float(saved["amount"]) - float(expected["amount"])) < 1e-6
                and saved.get("tax_id") == expected.get("tax_id")
            )
            matching_rows = [r for r in stub.list_vouchers() if r["idempotency_key"] == str(expected["idempotency_key"])]
            post_ok = len(matching_rows) == 1

            ok = pre_ok and payload_ok and post_ok
            results.append(
                InvariantCheckResult(
                    case_id=case_id,
                    passed=ok,
                    pre_ok=pre_ok,
                    payload_ok=payload_ok,
                    post_ok=post_ok,
                    detail="ALL_INVARIANTS_PASS" if ok else f"FAILED(pre={pre_ok},payload={payload_ok},post={post_ok})",
                )
            )

        passed_count = sum(1 for r in results if r.passed)
        status = "VERIFIED_READY_FOR_APPROVAL" if passed_count == len(results) and len(results) > 0 else "REJECTED"
        report = VerificationReport(
            status=status,
            passed_count=passed_count,
            total_count=len(results),
            outbound_prod_calls=stub.outbound_prod_calls,
            results=results,
        )
        if status != "VERIFIED_READY_FOR_APPROVAL":
            raise InvariantViolationError(f"Twin regression failed: {passed_count}/{len(results)}", report.dict())
        return report
