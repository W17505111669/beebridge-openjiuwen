"""Ordered desktop actions tied to the verified owning window and current tab."""
from __future__ import annotations

import re
from contextvars import ContextVar

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, field_validator
from typing import Literal

from .desktop_target import WindowLease, WindowRefused
from . import desktop_tabs


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: Literal["current","child","parent"] = "current"
    goal: str = Field(min_length=1, max_length=300)
    page: str = Field(default="", max_length=200)
    params: dict[str, StrictStr | StrictBool] = Field(default_factory=dict)

    @field_validator("goal")
    @classmethod
    def validate_goal(cls, value):
        if not value.strip():
            raise ValueError("请填写步骤目标")
        return value.strip()


def parse_steps(items):
    if not 1 <= len(items) <= 12:
        raise ValueError("请选择 1 到 12 步")
    steps = [Step.model_validate(v) for v in items]
    if steps[0].target != 'current':
        raise ValueError("首步必须从当前窗口开始")
    for step in steps:
        if step.page and any("::" in k for k in step.params):
            raise ValueError("页名与字段前缀只能选择一种")
        if any(not key.strip() for key in step.params):
            raise ValueError("请填写字段名称")
    return steps


bound_step: ContextVar[tuple[WindowLease,str] | None] = ContextVar("bound_step", default=None)


class Route:
    def __init__(self, first):
        self.stack = [first]

    def advance(self, step, response):
        status=response.get("status")
        current=self.stack[-1]
        name=response.get("next_window")
        if step.target=="current" and status=="NAVIGATED":
            current.check()
        elif step.target=="child" and status in {"WINDOW_OPENED","AWAITING_CONFIRMATION"} and name:
            child=WindowLease.capture(current.backend, "^"+re.escape(name)+"$")
            if child.pid!=current.pid or current.backend.owner_handle(child.hwnd)!=current.hwnd:
                raise WindowRefused("WINDOW_CHANGED","新窗口没有可核验的父子关系。")
            self.stack.append(child)
        elif step.target=="parent" and status=="BACKFILLED" and len(self.stack)>1:
            parent=self.stack[-2]
            parent.check()
            if parent.title!=name:
                raise WindowRefused("WINDOW_CHANGED","回填窗口与原父窗不符。")
            self.stack.pop()
        else:
            raise WindowRefused("WINDOW_CHANGED","上一动作未核实预期的转场，已停止后续步骤。")
        return self.stack[-1]

    def target(self, step):
        current=self.stack[-1]
        current.check()
        if step.page and desktop_tabs.current_page(current.hwnd)!=step.page:
            raise WindowRefused("WINDOW_CHANGED","当前页与步骤指定的页名不符，请重新核对。")
        return current
