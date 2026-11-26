"""Step 7：Tier 0（受控协议直连）与 Tier 1（编译型确定性 0 Token 执行器）。"""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional

from bs4 import BeautifulSoup

from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault, VaultHandle
from packages.openjiuwen_legacy_mcp.errors import AmbiguityHaltError, LocatorNotFoundError
from packages.openjiuwen_legacy_mcp.fingerprint import extract_candidates_from_html, score_and_disambiguate
from packages.openjiuwen_legacy_mcp.schemas import CompiledSkillSpec, ExecutionTier, ExecutionTraceEvent


class Tier0ProtocolExecutor:
    """对无前端动态签名的只读查询或受控接口走协议直连（0 Token、毫秒级）。"""

    def execute_query(self, client: Any, path: str) -> Dict[str, Any]:
        t0 = time.perf_counter()
        resp = client.get(path)
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        if resp.status_code != 200:
            raise RuntimeError(f"Tier0 degraded: status={resp.status_code}")
        return {"status": "OK", "data": resp.json(), "token_used": 0, "latency_ms": latency_ms, "tier": ExecutionTier.TIER0_PROTOCOL.value}


class Tier1CompiledExecutor:
    """确定性编译技能热路径执行器：严格保证常态 LLM Token 消耗恒为 0。"""

    def __init__(
        self,
        vault: CredentialVault,
        on_event: Optional[Callable[[ExecutionTraceEvent], None]] = None,
    ) -> None:
        self.vault = vault
        self.on_event = on_event

    def _emit(self, ev: ExecutionTraceEvent) -> None:
        if self.on_event:
            self.on_event(ev)

    async def execute(
        self,
        run_id: str,
        skill: CompiledSkillSpec,
        html_page: str,
        payload: Dict[str, Any],
        submit_fn: Callable[[Dict[str, Any]], Dict[str, Any]],
        secret_handle: Optional[VaultHandle] = None,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        soup = BeautifulSoup(html_page, "html.parser")
        form_state: Dict[str, Any] = {}
        trace: List[ExecutionTraceEvent] = []

        # 熔断检测 1：未预期阻断弹窗（F05）或验证码（F10）
        has_modal_step = any(s.action == "dismiss_modal" for s in skill.steps)
        if soup.find(id="weekend-security-modal") is not None and not has_modal_step:
            raise LocatorNotFoundError("Unexpected F05 security modal blocking flow", {"fault": "F05", "failed_step": 11})
        if soup.find(id="captcha-gate") is not None:
            raise LocatorNotFoundError("F10 captcha gate requires human_session", {"fault": "F10", "failed_step": 1})

        # 熔断检测 2：Canvas 替换导致无 DOM 按钮（F08）
        if soup.find(id="canvas-submit-btn") is not None and not any(s.origin == "L1_healed" for s in skill.steps):
            raise LocatorNotFoundError("F08 canvas button detected, requires VLM penetration in twin", {"fault": "F08", "failed_step": 11})

        candidates = extract_candidates_from_html(html_page)

        for idx, step in enumerate(skill.steps, start=1):
            step_t0 = time.perf_counter()
            if step.action == "dismiss_modal":
                # 已演进的 v1.2.0 技能显式处理安全弹窗
                form_state["security_modal_dismissed"] = True
            elif step.action == "fill":
                form_state[step.value_key] = payload.get(step.value_key, "")
            elif step.action == "fill_secret" and secret_handle is not None:
                await self.vault.safe_fill_secret(form_state, step.value_key, secret_handle)
            elif step.action == "click":
                exact_el = soup.select_one(step.selector) if step.selector else None
                rival_btn = soup.find(id="btn-save-draft")
                # 若存在 F07 干扰按钮且技能尚未经过人工确认的 L1 自愈，则强制走多信号消解检测歧义
                if exact_el is None or (rival_btn is not None and step.origin == "baseline"):
                    if step.fingerprint is None:
                        raise LocatorNotFoundError(f"Selector {step.selector} missing and no fingerprint", {"failed_step": step.step_id})
                    res = score_and_disambiguate(step.fingerprint, candidates, min_score=0.65, min_margin=0.12, raise_on_halt=True)
                    form_state["clicked_selector"] = res.top1.selector if res.top1 else step.selector
                else:
                    form_state["clicked_selector"] = step.selector

            ev = ExecutionTraceEvent(
                run_id=run_id,
                role="runner",
                tier=ExecutionTier.TIER1_COMPILED,
                step_index=idx,
                token_used=0,
                latency_ms=round((time.perf_counter() - step_t0) * 1000, 2),
                status="OK",
                evidence={"intent": step.intent, "action": step.action},
            )
            trace.append(ev)
            self._emit(ev)

        submit_res = submit_fn(
            {
                "idempotency_key": payload["idempotency_key"],
                "vendor": payload.get("vendor", ""),
                "amount": payload["amount"],
                "tax_id": payload.get("tax_id", ""),
                "operator_secret": form_state.get("operator_secret", ""),
            }
        )
        total_ms = round((time.perf_counter() - t0) * 1000, 2)
        return {
            "status": "COMPLETED",
            "tier": ExecutionTier.TIER1_COMPILED.value,
            "skill_version": skill.version,
            "token_used": 0,
            "latency_ms": total_ms,
            "submit_result": submit_res,
            "trace_count": len(trace),
        }
