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
    F05 = "F05"  # interstitial_security_modal (11 -> 14 steps)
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


FAULT_CATALOG: Dict[FaultId, FaultMeta] = {
    FaultId.F01: FaultMeta(fault_id=FaultId.F01, code="id_class_shuffle", category="dom", title="随机重写 ID/Class", description="动态重写提交按钮与输入框的 id/class 属性"),
    FaultId.F02: FaultMeta(fault_id=FaultId.F02, code="label_synonym_swap", category="dom", title="同义文案替换", description="将提交财务凭证替换为确认入账"),
    FaultId.F03: FaultMeta(fault_id=FaultId.F03, code="table_column_reorder", category="dom", title="表格列序调换", description="动态重排凭证列表页列顺序"),
    FaultId.F04: FaultMeta(fault_id=FaultId.F04, code="iframe_wrap", category="dom", title="嵌套 Iframe 包裹", description="将核心表单包裹进动态嵌套 iframe"),
    FaultId.F05: FaultMeta(fault_id=FaultId.F05, code="interstitial_security_modal", category="flow", title="插入安全提示弹窗", description="提交前插入周末财务安全合规提示（11->14步）"),
    FaultId.F06: FaultMeta(fault_id=FaultId.F06, code="double_confirm_dialog", category="flow", title="二次金额确认弹窗", description="提交后追加二次金额确认框"),
    FaultId.F07: FaultMeta(fault_id=FaultId.F07, code="ambiguous_dual_button", category="flow", title="双保存按钮歧义", description="注入与提交按钮高度相似的保存并新增按钮"),
    FaultId.F08: FaultMeta(fault_id=FaultId.F08, code="canvas_button_replace", category="nonstd", title="Canvas 图形按钮", description="将提交按钮替换为无 DOM 文本的 Canvas 绘制"),
    FaultId.F09: FaultMeta(fault_id=FaultId.F09, code="async_jitter_delay", category="nonstd", title="异步延迟与抖动", description="注入 1.5s-4s 随机延迟与分页抖动"),
    FaultId.F10: FaultMeta(fault_id=FaultId.F10, code="mock_captcha_gate", category="nonstd", title="图形验证码门控", description="注入图形验证码拦截弹窗触发 human_session"),
    FaultId.F11: FaultMeta(fault_id=FaultId.F11, code="downstream_500_partial_fail", category="biz", title="跨系统下游 500", description="ERP 成功但财务系统返回 500 触发 Saga 冲销"),
    FaultId.F12: FaultMeta(fault_id=FaultId.F12, code="silent_field_drop", category="biz", title="前端假成功丢字段", description="前端提示成功但后端载荷金额/税号被静默篡改"),
}

WEEKEND_UPGRADE_PRESET: List[FaultId] = [FaultId.F01, FaultId.F02, FaultId.F05, FaultId.F07]


class ChaosState(BaseModel):
    active_faults: List[FaultId] = Field(default_factory=list)
    seed: int = 2026
