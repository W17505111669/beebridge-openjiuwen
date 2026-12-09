"""Step 3：12 类老系统改版故障目录（F01–F12）。"""
from __future__ import annotations

from enum import Enum
from typing import Dict, List

from pydantic import BaseModel, Field


class FaultId(str, Enum):
    F01 = "F01"  # id_class_shuffle
    F02 = "F02"  # label_synonym_swap
    F03 = "F03"  # table_column_reorder
    F04 = "F04"  # iframe_wrap
    F05 = "F05"  # interstitial_security_modal
    F06 = "F06"  # double_confirm_dialog
    F07 = "F07"  # ambiguous_dual_button
    F08 = "F08"  # canvas_button_replace
    F09 = "F09"  # async_jitter_delay
    F10 = "F10"  # mock_captcha_gate
    F11 = "F11"  # downstream_500_partial_fail
    F12 = "F12"  # silent_field_drop


class FaultMeta(BaseModel):
    fault_id: FaultId
    code: str
    category: str
    title: str
    description: str
    injection_layer: str = "dom"
    expected_tier2_mode: str = "L1_locator"


FAULT_CATALOG: Dict[FaultId, FaultMeta] = {
    FaultId.F01: FaultMeta(
        fault_id=FaultId.F01,
        code="id_class_shuffle",
        category="dom",
        title="随机重写 ID/Class",
        description="动态重写提交按钮与输入框的 id/class 属性",
        injection_layer="runtime_js",
        expected_tier2_mode="L1_locator",
    ),
    FaultId.F02: FaultMeta(
        fault_id=FaultId.F02,
        code="label_synonym_swap",
        category="dom",
        title="同义文案替换",
        description="将 Create third party 替换为 Save and Submit，字段标签同义漂移",
        injection_layer="runtime_js",
        expected_tier2_mode="L1_locator",
    ),
    FaultId.F03: FaultMeta(
        fault_id=FaultId.F03,
        code="table_column_reorder",
        category="dom",
        title="表格列序调换",
        description="动态重排 Dolibarr 往来主数据列表 table.tagtable 列顺序",
        injection_layer="runtime_js",
        expected_tier2_mode="L1_locator",
    ),
    FaultId.F04: FaultMeta(
        fault_id=FaultId.F04,
        code="iframe_wrap",
        category="dom",
        title="嵌套 Iframe 包裹",
        description="在代理层将核心表单真实包裹进动态嵌套 iframe",
        injection_layer="network",
        expected_tier2_mode="L1_locator",
    ),
    FaultId.F05: FaultMeta(
        fault_id=FaultId.F05,
        code="interstitial_security_modal",
        category="flow",
        title="插入安全提示弹窗",
        description="提交前插入全屏阻断式合规审计拦截弹窗",
        injection_layer="runtime_js",
        expected_tier2_mode="L2_plan",
    ),
    FaultId.F06: FaultMeta(
        fault_id=FaultId.F06,
        code="double_confirm_dialog",
        category="flow",
        title="二次金额确认弹窗",
        description="提交时拦截表单并弹出二次金额确认模态框",
        injection_layer="runtime_js",
        expected_tier2_mode="L2_plan",
    ),
    FaultId.F07: FaultMeta(
        fault_id=FaultId.F07,
        code="ambiguous_dual_button",
        category="flow",
        title="双保存按钮歧义",
        description="注入与提交按钮外观高度相似的 Save as Draft 干扰按钮",
        injection_layer="runtime_js",
        expected_tier2_mode="L1_locator",
    ),
    FaultId.F08: FaultMeta(
        fault_id=FaultId.F08,
        code="canvas_button_replace",
        category="nonstd",
        title="Canvas 图形按钮",
        description="将提交按钮替换为真实 Canvas 2D 绘制的无 DOM 文本图形按钮",
        injection_layer="runtime_js",
        expected_tier2_mode="VLM_SoM",
    ),
    FaultId.F09: FaultMeta(
        fault_id=FaultId.F09,
        code="async_jitter_delay",
        category="nonstd",
        title="异步延迟与抖动",
        description="在网络路由层真实注入 1.5s-2.5s 异步延迟阻塞就绪态",
        injection_layer="network",
        expected_tier2_mode="L1_locator",
    ),
    FaultId.F10: FaultMeta(
        fault_id=FaultId.F10,
        code="mock_captcha_gate",
        category="nonstd",
        title="图形验证码门控",
        description="注入 Canvas 图形验证码并在提交接口拦截返回 403 触发 human_session",
        injection_layer="network",
        expected_tier2_mode="HITL_captcha",
    ),
    FaultId.F11: FaultMeta(
        fault_id=FaultId.F11,
        code="downstream_500_partial_fail",
        category="biz",
        title="跨系统下游 500",
        description="Dolibarr ERP 建单后下游 Dolibarr Treasury 接口返回 HTTP 500 触发 Saga 冲销",
        injection_layer="network",
        expected_tier2_mode="Saga_Reconcile",
    ),
    FaultId.F12: FaultMeta(
        fault_id=FaultId.F12,
        code="silent_field_drop",
        category="biz",
        title="前端假成功丢字段",
        description="真实拦截出站写载荷将金额篡改为 0.9x，但向浏览器返回伪造原金额回执",
        injection_layer="payload",
        expected_tier2_mode="Saga_Reconcile",
    ),
}

WEEKEND_UPGRADE_PRESET: List[FaultId] = [FaultId.F01, FaultId.F02, FaultId.F05, FaultId.F07]


class ChaosState(BaseModel):
    active_faults: List[FaultId] = Field(default_factory=list)
    seed: int = 2026
