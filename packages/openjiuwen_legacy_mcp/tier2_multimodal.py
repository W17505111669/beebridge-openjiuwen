"""Module 2：真实 OpenAI-Compatible LLM/VLM 多模态自愈引擎（SoM 视觉穿透 + L1/L2 结构化补丁）。"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import asyncio
import base64
import json
import logging
import random

import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Literal, Optional, Tuple

import httpx
from dotenv import load_dotenv
from pydantic import BaseModel, Field, ValidationError

from packages.openjiuwen_legacy_mcp.config import is_local_only
from packages.openjiuwen_legacy_mcp.errors import ConfigurationError, ModelOutputInvalidError
from packages.openjiuwen_legacy_mcp.sanitizer import sanitize_html, sanitize_text, verify_no_secret_leak
from packages.openjiuwen_legacy_mcp.schemas import ElementFingerprint, SOPStep

_ENV_PATH = Path(__file__).resolve().parents[2] / ".env"
load_dotenv(_ENV_PATH, override=False)

_PLACEHOLDER_KEYS = {"", "your_api_key_here", "your_vlm_api_key_here"}


logger = logging.getLogger(__name__)


class RetryBudgetExhausted(RuntimeError):
    """No more model requests for this run. Audit and settlement stay available."""


_budget = ContextVar("healing_budget", default=None)


@contextmanager
def meter_replies(ledger):
    token = _budget.set(ledger)
    try:
        yield
    finally:
        _budget.reset(token)


class SiteNode(BaseModel):
    node_id: str
    url_pattern: str
    title: str
    blocking_modal: bool = False


class PlanPatch(BaseModel):
    patch_id: str
    level: Literal["L1_locator", "L2_plan"]
    added_steps: List[SOPStep] = Field(default_factory=list)
    post_steps: List[SOPStep] = Field(default_factory=list)
    updated_selector: str = ""
    updated_frame_selector: str = ""
    updated_action: str = ""
    visual_bbox: Optional[Tuple[float, float, float, float]] = None
    updated_fingerprint: Optional[ElementFingerprint] = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    model_name: str = ""
    reasoning: str = ""


class SiteGraph:
    """建模无接口老系统的页面节点与边，记录自愈发现的新阻塞节点与绕行路径。"""

    def __init__(self) -> None:
        self.nodes: Dict[str, SiteNode] = {}
        self.edges: List[Tuple[str, str, str]] = []

    def add_node(self, node: SiteNode) -> None:
        self.nodes[node.node_id] = node

    def add_edge(self, src: str, dst: str, action: str) -> None:
        self.edges.append((src, dst, action))

    def record_patch(self, source_node: str, patch: PlanPatch) -> None:
        for step in [*patch.added_steps, *patch.post_steps]:
            node_id = f"{step.action}:{step.intent}"
            self.add_node(
                SiteNode(
                    node_id=node_id,
                    url_pattern=step.selector or source_node,
                    title=step.intent,
                    blocking_modal=(step.action in {"dismiss_modal", "confirm_dialog"}),
                )
            )
            self.add_edge(source_node, node_id, step.action)


def _extract_json_object(raw_text: str) -> Dict[str, Any]:
    cleaned = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        brace = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if brace:
            cleaned = brace.group(0)
    return json.loads(cleaned)


class Tier2MultimodalHealer:
    """多模态自愈引擎：真实调用 .env 配置的 OpenAI-Compatible LLM / VLM，严禁任何模拟规则或假 Token。"""

    def __init__(
        self,
        site_graph: Optional[SiteGraph] = None,
        *,
        llm_base_url: Optional[str] = None,
        llm_api_key: Optional[str] = None,
        llm_model: Optional[str] = None,
        vlm_base_url: Optional[str] = None,
        vlm_api_key: Optional[str] = None,
        vlm_model: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
    ) -> None:
        load_dotenv(_ENV_PATH, override=False)
        self.site_graph = site_graph or SiteGraph()
        self.llm_base_url = (llm_base_url if llm_base_url is not None else os.getenv("LLM_BASE_URL", "")).rstrip("/")
        self.llm_api_key = llm_api_key if llm_api_key is not None else os.getenv("LLM_API_KEY", "")
        self.llm_model = llm_model if llm_model is not None else os.getenv("LLM_MODEL_NAME", "deepseek-chat")

        default_vlm_url = self.llm_base_url
        self.vlm_base_url = (
            vlm_base_url if vlm_base_url is not None else (os.getenv("VLM_BASE_URL", "") or default_vlm_url)
        ).rstrip("/")
        env_vlm_key = os.getenv("VLM_API_KEY", "")
        self.vlm_api_key = vlm_api_key if vlm_api_key is not None else (env_vlm_key or self.llm_api_key)
        self.vlm_model = vlm_model if vlm_model is not None else (os.getenv("VLM_MODEL_NAME", "") or self.llm_model)
        self.timeout_seconds = float(timeout_seconds if timeout_seconds is not None else os.getenv("LLM_TIMEOUT_SECONDS", "60"))

    def has_live_llm(self) -> bool:
        return not is_local_only() and bool(self.llm_base_url and self.llm_api_key not in _PLACEHOLDER_KEYS)

    def has_live_vlm(self) -> bool:
        return not is_local_only() and bool(self.vlm_base_url and self.vlm_api_key not in _PLACEHOLDER_KEYS)

    async def call_live_llm_or_vlm(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        screenshot_bytes: Optional[bytes] = None,
        registered_secrets: Iterable[str] = (),
    ) -> Dict[str, Any]:
        """发送脱敏文本 / SoM 视觉截图至真实 OpenAI-Compatible Chat Completions 端点。"""
        verify_no_secret_leak(f"{system_prompt}\n{user_prompt}", registered_secrets)

        use_vlm = screenshot_bytes is not None
        if use_vlm and not self.has_live_vlm():
            raise ConfigurationError("VLM endpoint or VLM_API_KEY is not configured in .env")
        if not use_vlm and not self.has_live_llm():
            raise ConfigurationError("LLM endpoint or LLM_API_KEY is not configured in .env")

        base_url = self.vlm_base_url if use_vlm else self.llm_base_url
        api_key = self.vlm_api_key if use_vlm else self.llm_api_key
        model = self.vlm_model if use_vlm else self.llm_model

        user_content: Any = user_prompt
        if screenshot_bytes is not None:
            b64 = base64.b64encode(screenshot_bytes).decode("ascii")
            user_content = [
                {"type": "text", "text": user_prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ]

        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.1,
        }
        t0 = time.perf_counter()
        data: Dict[str, Any] = {}
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            for attempt in range(4):
                budget = _budget.get()
                if budget is not None and budget.exhausted:
                    raise RetryBudgetExhausted
                try:
                    resp = await client.post(
                        f"{base_url}/chat/completions",
                        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                        json=payload,
                    )
                    # Even a retryable HTTP failure can report billable work. Successful
                    # replies are charged by heal_in_twin before parsing the model output.
                    if resp.is_error and budget is not None:
                        try:
                            error_data = resp.json()
                        except ValueError:
                            error_data = None
                        if isinstance(error_data, dict):
                            usage = error_data.get("usage") or {}
                            cost = sum(max(0, int(usage.get(k, 0))) for k in ("prompt_tokens", "completion_tokens"))
                            budget.add(cost)
                            budget.add_phase("weaver", cost)
                            if budget.exhausted:
                                raise RetryBudgetExhausted
                    if resp.status_code in {429, 502, 503, 504} and attempt < 3:
                        delay = random.uniform(0.5, min(15.0, 1.0 * (2**attempt)))
                        logger.warning(
                            "LLM/VLM HTTP %s on attempt %d; retrying in %.2fs (exponential backoff + jitter)",
                            resp.status_code,
                            attempt + 1,
                            delay,
                        )
                        await asyncio.sleep(delay)
                        continue
                    resp.raise_for_status()
                    data = resp.json()
                    break
                except (httpx.ConnectError, httpx.ReadTimeout, httpx.ConnectTimeout, httpx.RemoteProtocolError) as exc:
                    if attempt == 3:
                        raise
                    delay = random.uniform(0.5, min(15.0, 1.0 * (2**attempt)))
                    logger.warning(
                        "LLM/VLM transport error (%s) on attempt %d; retrying in %.2fs",
                        type(exc).__name__,
                        attempt + 1,
                        delay,
                    )
                    await asyncio.sleep(delay)
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        usage = data.get("usage") or {}
        return {
            "text": data["choices"][0]["message"]["content"],
            "prompt_tokens": int(usage.get("prompt_tokens", 0)),
            "completion_tokens": int(usage.get("completion_tokens", 0)),
            "latency_ms": latency_ms,
            "model_name": str(data.get("model") or model),
        }

    @staticmethod
    def _build_prompts(
        *,
        sanitized_html: str,
        failed_step: SOPStep,
        accessibility_tree: Optional[List[Dict[str, Any]]],
        som_marks: Optional[List[Dict[str, Any]]],
        error_message: str,
    ) -> Tuple[str, str]:
        system_prompt = (
            "你是蜂桥 BeeBridge 4.0 影子数字孪生多模态自愈专家。"
            "目标系统为真实开源企业级 Dolibarr ERP/Treasury Web 表单（form[name='formsoc']）。"
            "只许返回单个合法 JSON 对象（不要任何多余说明），必须严格匹配 PlanPatch Schema：\n"
            "{\n"
            '  "patch_id": "patch_xxx",\n'
            '  "level": "L1_locator" | "L2_plan",\n'
            '  "added_steps": [{"step_id": 11, "intent": "...", "action": "dismiss_modal|check|click", "selector": "#...", "frame_selector": "", "origin": "L2_healed"}],\n'
            '  "post_steps": [{"step_id": 15, "intent": "...", "action": "confirm_dialog|click", "selector": "#...", "frame_selector": "", "origin": "L2_healed"}],\n'
            '  "updated_selector": "#..." | "input[name=\'save\']",\n'
            '  "updated_frame_selector": "",\n'
            '  "updated_action": "" | "click" | "click_canvas",\n'
            '  "visual_bbox": [x, y, w, h] | null,\n'
            '  "updated_fingerprint": {"stable_attrs": {...}, "text_label": "...", "aria_role": "...", "business_intent": "..."} | null,\n'
            '  "reasoning": "..."\n'
            "}\n"
            "规则：\n"
            "1. 若存在阻断弹窗（例如 #compliance-gate-modal），设 level='L2_plan'，在 added_steps 补齐前置通关步骤（例如 check #compliance-consent-check -> click #btn-compliance-confirm）；若提交后存在二次确认弹窗（#double-confirm-dialog），放入 post_steps（confirm_dialog #btn-double-confirm）。\n"
            "2. 若提交按钮被替换为无 DOM 文本的 <canvas>（如 #canvas-submit-btn），结合 SoM 截图编号设置 level='L1_locator'、updated_action='click_canvas'、updated_selector='#canvas-submit-btn' 与 visual_bbox=[x,y,w,h]。\n"
            "3. 若存在双保存按钮歧义（如干扰按钮 #btn-save-draft / Save as Draft 与正式按钮 input[name='save'] / Save and Submit），必须排除 saveDraft/Cancel 按钮并锁定正式提交按钮 input[name='save']。"
        )
        html_excerpt = sanitized_html[:12000]
        user_payload = {
            "failed_step": failed_step.model_dump(),
            "error_message": error_message,
            "accessibility_tree": (accessibility_tree or [])[:80],
            "som_marks": (som_marks or [])[:80],
            "sanitized_html_excerpt": html_excerpt,
        }
        user_prompt = json.dumps(user_payload, ensure_ascii=False, indent=2)
        return system_prompt, user_prompt

    async def heal_in_twin(
        self,
        *,
        sanitized_html: str,
        failed_step: SOPStep,
        accessibility_tree: Optional[List[Dict[str, Any]]] = None,
        som_marks: Optional[List[Dict[str, Any]]] = None,
        som_screenshot_bytes: Optional[bytes] = None,
        error_message: str = "",
        registered_secrets: Iterable[str] = (),
        max_retries: int = 1,
    ) -> PlanPatch:
        secrets_list = list(registered_secrets)
        # 在拼接 Prompt 前再次对 HTML 进行强制脱敏；error_message 保留原样交由 verify_no_secret_leak 拦截潜在泄露
        clean_html = sanitize_html(sanitized_html, registered_secrets=secrets_list)

        system_prompt, user_prompt = self._build_prompts(
            sanitized_html=clean_html,
            failed_step=failed_step,
            accessibility_tree=accessibility_tree,
            som_marks=som_marks,
            error_message=error_message,
        )

        total_prompt_tokens = 0
        total_completion_tokens = 0
        total_latency_ms = 0.0
        last_model = ""
        current_user_prompt = user_prompt
        last_error = ""

        for attempt in range(max_retries + 1):
            budget = _budget.get()
            if budget is not None and budget.exhausted:
                raise RetryBudgetExhausted
            resp = await self.call_live_llm_or_vlm(
                system_prompt,
                current_user_prompt,
                screenshot_bytes=som_screenshot_bytes,
                registered_secrets=secrets_list,
            )
            if budget is not None:
                charged = int(resp["prompt_tokens"]) + int(resp["completion_tokens"])
                budget.add(charged)
                budget.add_phase("weaver", charged)
            total_prompt_tokens += resp["prompt_tokens"]
            total_completion_tokens += resp["completion_tokens"]
            total_latency_ms += resp["latency_ms"]
            last_model = resp["model_name"]

            try:
                raw_obj = _extract_json_object(resp["text"])
                patch = PlanPatch.model_validate(raw_obj)
                patch.prompt_tokens = total_prompt_tokens
                patch.completion_tokens = total_completion_tokens
                patch.latency_ms = round(total_latency_ms, 2)
                patch.model_name = last_model
                if patch.added_steps or patch.post_steps:
                    self.site_graph.record_patch("dolibarr_thirdparty_form", patch)
                return patch
            except (json.JSONDecodeError, ValidationError, TypeError) as exc:
                last_error = str(exc)
                if attempt < max_retries:
                    current_user_prompt = (
                        f"{user_prompt}\n\n[上一次输出格式校验失败：{sanitize_text(last_error, secrets_list)}。"
                        "请仅返回合法 JSON 对象。]"
                    )

        raise ModelOutputInvalidError(
            f"LLM/VLM failed to produce valid PlanPatch after {max_retries + 1} attempt(s): {last_error}",
            {"model_name": last_model, "prompt_tokens": total_prompt_tokens, "completion_tokens": total_completion_tokens},
        )
