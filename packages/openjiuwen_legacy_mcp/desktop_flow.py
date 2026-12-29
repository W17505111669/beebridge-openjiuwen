"""Ordered desktop actions tied to the verified owning window and current tab."""
from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
from pathlib import Path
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
bound_plan: ContextVar[dict | None] = ContextVar("desktop_plan",default=None)
_owners: ContextVar[tuple[WindowLease, ...]] = ContextVar("desktop_owners", default=())


@contextmanager
def verified_owners(route):
    """Keep the route built by observed transitions, never a path supplied by the client."""
    token = _owners.set(tuple(route.stack))
    try:
        yield
    finally:
        _owners.reset(token)


def parent_risk_values():
    """Read an owned, disabled editor only. The caller still checks the policy threshold."""
    from . import desktop_outcome, desktop_money
    chain = _owners.get()
    if len(chain)<2 or not bound_step.get() or bound_step.get()[0]!=chain[-1]:
        return None
    leaf = chain[-1]
    leaf.check()
    for owner, child in zip(chain,chain[1:], strict=False):
        parent = desktop_outcome._window(owner.hwnd,owner.backend)
        if (not parent or parent.enabled or parent.pid!=leaf.pid or parent.title!=owner.title
                or child.backend.owner_handle(child.hwnd)!=owner.hwnd):
            _block("原单已切换或父窗口关系变化。")
    root = chain[0]
    pairs = desktop_outcome._inputs(root.backend.inspect_controls(root.hwnd))
    number = desktop_outcome._document(pairs)
    if not number or number!=desktop_outcome.context_business_id(leaf.hwnd,leaf.backend):
        _block("无法从父单独立核对单号。")
    values = {}
    for label,value in pairs:
        if desktop_tabs._risk_field(label):
            name=desktop_money._field(label)[2]
            if not name or name in values or desktop_money.amount(value) is None:
                _block("原单金额或数量无法唯一核实。")
            values[name]=value
    return number,values


def registered_root(backend, pid, title, declaration):
    """A modal can disable its owner. Check owner identity without granting it write access."""
    chain = _owners.get()
    if len(chain) < 2:
        return title
    expected = bound_step.get()
    leaf = chain[-1]
    if (not declaration or not expected or expected[0] != leaf or leaf.title != title
            or leaf.pid != pid or backend.window_process_id(leaf.hwnd) != pid
            or getattr(chain[0].backend, "window_binding", "") != declaration.window_binding):
        _block("无法核实子窗口对应的原应用。")
    leaf.check()
    for owner, child in zip(chain, chain[1:], strict=False):
        # The registered pattern covers the whole workflow, including its child.
        # Resolve the already-bound owner by its exact title within that scope.
        matches = [item for item in owner.backend.matching_windows(owner.pattern)
                   if item[1] == owner.title]
        if (owner.pid != pid or len(matches) != 1 or matches[0][:2] != (owner.hwnd, owner.title)
                or backend.window_process_id(owner.hwnd) != pid
                or backend.owner_handle(child.hwnd) != owner.hwnd):
            _block("窗口归属已变化，请核对原任务。")
    return chain[0].title


@contextmanager
def plan_fence(root, ref):
    if ref is None:
        yield
        return
    from packages.swarm_agents.plan_library import fence, PlanError
    from filelock import Timeout
    try:
        with fence(root, ref):
            yield
    except (Timeout, OSError, PlanError, ValueError, KeyError) as exc:
        raise WindowRefused("REVIEW_REQUIRED","执行版本无法确认，已阻止后续动作。") from exc


def plan_button(ref, controls, goal, button, menu_score):
    """No fuzzy, menu, model or coordinate fallback in a published workflow."""
    expected = {"ship_open":("901","登记承运商"), "ship_apply":("900","应用承运商"),
                "ship_save":("900","保存发运单"), "contract_base":("902","下一页"),
                "contract_delivery":("902","下一页"), "contract_save":("900","保存"),
                "stock_save":("900","保存盘点")}.get(ref.get("action"))
    matches = [n for n in controls if n.visible and n.enabled and n.class_name.casefold()=="button"
               and n.text == goal]
    return (len(matches)==1 and (matches[0].native_id, goal)==expected
            and matches[0].control_id.isdigit() and int(matches[0].control_id)>0
            and button[1] is matches[0] and button[0]>=.35 and menu_score<button[0])


def plan_outcome(status, message):
    if status=="COMPLETED":
        return "UNVERIFIED", "已收到目标窗口回执，尚未独立核账。请按原单号只读核对，勿重复执行。"
    return status, message


def _block(message):
    raise WindowRefused("REVIEW_REQUIRED",message)


def _program(target):
    import psutil
    from .control_snapshot import _REVIEWED_BUILD
    target.check()
    process=psutil.Process(target.pid)
    path=Path(process.exe()).resolve(strict=True)
    if path.name.casefold()!="formlabpro.exe":
        _block("该流程仅支持已核验的隔离测试程序。")
    with path.open("rb") as f:
        if hashlib.file_digest(f,"sha256").hexdigest()!=_REVIEWED_BUILD:
            _block("程序版本与已审核的能力不符。")
    return [target.pid,process.create_time(),str(path),target.title,target.hwnd]


def window_stamp(target,template):
    """Read-only initial identity, including current content and all materialized tabs."""
    from . import desktop_form, intent
    identity=_program(target)
    be,h=target.backend,target.hwnd
    nodes=be.inspect_controls(h)
    grid=None
    if template=="inventory":
        surfaces=[n for n in nodes if n.visible and n.text=="盘点明细"]
        if len(surfaces)!=1:
            _block("不能确认盘点明细表。")
        png,_=be.capture_window_png(h)
        grid=desktop_form.canvas_signature(png,surfaces[0].rel_bbox)
    pages=desktop_tabs.read_pages(be,h)
    target.check()
    return intent.digest([identity,pages,grid,[asdict(n) for n in nodes],be.inspect_menu_tree(h)])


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
            backend=current.backend
            if getattr(backend,"window_pin","") or getattr(backend,"window_binding",""):
                from copy import copy
                backend=copy(backend)
                backend.window_pin=backend.window_binding=""
            child=WindowLease.capture(backend, "^"+re.escape(name)+"$")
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
