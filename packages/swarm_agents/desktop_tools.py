"""Explicit desktop capabilities. A model selects a name, never a path, HWND or business value."""
from __future__ import annotations

from collections import Counter
from typing import Any, Awaitable, Callable

from .desktop_briefs import ROLES, observation_for
from .desktop_memory import MODES, outcome

Observer = Callable[[str], Awaitable[dict]]

BOOKS = {
    "read_tools": ("TOOLS", "查阅当前角色的工具使用规则"),
    "read_recovery": ("RECOVERY", "查阅当前角色的故障处理和停止条件"),
    "recall_memory": ("MEMORY", "查阅本角色处理相似问题的记录，不含业务值"),
    "read_task": ("TASK", "核对任务方式、阶段与上一阶段结果"),
    "read_software": ("SOFTWARE", "核对本角色可见的软件结构和变化"),
    "read_events": ("EVENTS", "回看本次角色决定和复查状态"),
    "read_knowledge": ("KNOWLEDGE", "查阅共享核验规则与同一表单的结果分类统计"),
}
DESCRIPTIONS = {
    "inspect_route":"重新核对原窗口稳定性和当前绑定数量",
    "review_progress":"核对任务阶段、上一步结果与已完成的检查",
    "scan_controls":"只读重扫窗口并比较控件变化",
    "wait_for_window":"等待窗口稳定并对照原始快照",
    "read_choices":"重读授权枚举与控件候选项，仅返回数量和完整性",
    "check_bindings":"检查绑定、缺项、选择类控件与无效选项数量",
    "preview_rebind":"只读估算可唯一重绑的标签数量，不修改资料",
    "verify_change":"核对联动后的整单授权范围",
    "check_plan":"复查窗口、字段绑定和候选冲突",
    "review_risk":"依据当前证据列出需要复核的风险，不能签发授权",
    "verify_scope":"重新读取窗口与选择项冲突，保留所有风控限制",
    "verify_readback":"核对实际回读覆盖情况，不产生任何业务写入",
    "classify_outcome":"区分预检、回执、未核实和独立核账",
    "diagnose_fields":"扫描当前窗口并逐项区分缺失、无效选项与已绑定项，仅返回脱敏字段标识和类型",
    "compare_controls":"连续观察同一个窗口，对比标签、位置及新增控件，区分移动与内容变化",
    "check_coverage":"对照已申请、已尝试、原值相符、未匹配及独立保存凭据，检查覆盖缺口",
}
GRANTS = {
    "leader": ("inspect_route","review_progress","compare_controls"),
    "scout": ("scan_controls","wait_for_window","read_choices","compare_controls"),
    "weaver": ("check_bindings","preview_rebind","verify_change","diagnose_fields"),
    "runner": ("check_plan","review_progress","verify_change","diagnose_fields"),
    "guardian": ("review_risk","verify_scope","compare_controls"),
    "auditor": ("verify_readback","classify_outcome","review_progress","check_coverage"),
}
LIVE = {"inspect_route","scan_controls","wait_for_window","read_choices",
        "check_bindings","preview_rebind","check_plan","verify_scope","diagnose_fields","compare_controls"}
COUNTS = ("controls","requested","read_only","choice_count","separate_selectors")


def describe(name: str) -> str:
    if name.startswith("consult_"):
        from .desktop_director import specialist_names
        return specialist_names()[name]
    return BOOKS[name][1] if name in BOOKS else DESCRIPTIONS[name]


def tools_schema(names: tuple[str,...]) -> list[dict]:
    return [dict(type="function",function=dict(name=n,description=describe(n),
        parameters={"type":"object","properties":{},"additionalProperties":False})) for n in names]


def classify(facts: dict) -> str:
    result=facts.get("result",{})
    if result.get("mismatch_count") or result.get("unread_count"):
        return "readback"
    if result.get("cause")=="MODEL":
        return "model"
    if result.get("status") in {"PENDING_APPROVAL","APPROVAL_REQUIRED"}:
        return "approval"
    if result and outcome(result) in {"blocked","unverified"}:
        return "unverified"
    if facts.get("change"):
        return "transition"
    if facts.get("window",{}).get("stable") is False:
        return "window"
    bindings=facts.get("weaver",{})
    if bindings.get("invalid") or facts.get("extra_check",{}).get("invalid"):
        return "conflict"
    if facts.get("conditional") or (bindings.get("missing") and bindings.get("switches")):
        return "conditional"
    if bindings.get("missing") or bindings.get("repaired"):
        return "binding"
    if facts.get("choice_count"):
        return "choices"
    return "normal"


def _counts(facts: dict) -> dict:
    return {key: facts[key] for key in COUNTS if type(facts.get(key)) is int}


def safe_events(events: list[dict]) -> list[dict]:
    result=[]
    for item in events:
        if not isinstance(item,dict):
            continue
        role=item.get("role")
        if not isinstance(role,str) or role not in ROLES:
            continue
        action=item.get("action")
        status=item.get("status")
        if action not in (*ROLES[role].actions,*GRANTS[role],*BOOKS,"reconcile","readback",
                           "assignment","consulted","received","planning_evidence","draft_priority","draft_order","draft_binding","proposed_plan",
                           *("consult_"+target for target in ROLES if target!=role)):
            action="decision"
        if isinstance(status,str) and status in {"LLM","loaded","invalid","disabled","unavailable","auth","quota",
                                                 "verified","blocked","tool","reused","unconfirmed"}:
            row=dict(role=role,action=action,status=status)
            if status=="invalid":
                from .desktop_decisions import HINTS
                code=item.get("validation_error")
                if isinstance(code,str) and code in HINTS:
                    row["validation_error"]=code
                    row["correction"]=HINTS[code]
            if item.get("origin") in ("director","plan","consultation","model","recovery","driver"):
                row["origin"]=item["origin"]
            result.append(row)
    return result[-32:]


class Toolbox:
    """One per desktop step. Live callbacks exist only while the corresponding lease is held."""

    def __init__(self, briefs, events: list, previous_steps=()):
        self.briefs=briefs
        self.events=events
        self.previous_steps=tuple(s for s in previous_steps if s in
            ("WINDOW_OPENED","BACKFILLED","NAVIGATED","AWAITING_CONFIRMATION"))[-4:]
        self.observe: Observer | None=None
        self.verify=None
        self.histories={}
        self.knowledge={}
        self.case="normal"
        self.preflight=False
        self.result_ready=False
        self.reset_evidence()

    def reset_evidence(self):
        """Per attempt, per observation phase. Not consulted by the write gate or driver."""
        self.collected={}

    def remember_result(self, name, value, origin):
        if not isinstance(value,dict) or value.get("unavailable"):
            return
        # Never cache the lease, authority, stability or progress. Share only findings.
        if name in {"inspect_route","check_plan","verify_scope"}:
            window=value.get("window",{})
            if window.get("stable") is not True:
                self.reset_evidence()
            elif "bindings" in value:
                self.remember_result("check_bindings",value["bindings"],origin)
                if name=="inspect_route":
                    self.collected[name]=(origin,dict(bindings=dict(value["bindings"]),prior_observation=True))
            return
        if value.get("stable") is False or value.get("unstable"):
            self.reset_evidence()
            return
        if name in {"read_choices","check_bindings","diagnose_fields","check_coverage",
                    "verify_readback","classify_outcome"}:
            self.collected[name]=(origin,dict(value))

    def inherited(self,role):
        return {name:result for name,(origin,result) in self.collected.items()
                if name in GRANTS[role] and name in self.available(role)}

    def common(self,facts):
        snap=self.snapshot(facts)
        findings={}
        for name,keys in (("read_choices",("dropdowns","incomplete","counts")),
                          ("check_bindings",("matched","missing","switches","invalid"))):
            if name in self.collected:
                origin,data=self.collected[name]
                findings[name]=dict(origin=origin,**{k:data[k] for k in keys if k in data})
        return dict(task=snap["TASK"],events=snap["EVENTS"],knowledge=self.knowledge,
                    previous_steps=self.previous_steps,checks=findings)

    def additional(self,role,facts,*,recovery=False,consult=False):
        """Capabilities with evidence not already delivered in this model's briefing."""
        included={"read_tools","read_task","read_events","read_software","read_knowledge","review_progress"}
        if recovery or consult:
            included.add("read_recovery")
        memories=self.recall(role,classify(facts),facts.get("mode"))
        if len(memories)<(1 if consult else 2):
            included.add("recall_memory")
        for name,value in self.inherited(role).items():
            if name=="read_choices" and value.get("incomplete",1):
                continue
            if name in {"check_bindings","diagnose_fields"} and (value.get("invalid") or value.get("missing")):
                continue
            included.add(name)
        if not facts.get("choice_count") and facts.get("choice_count") is not None:
            included.add("read_choices")
        if consult and not self.result_ready:
            included.update(("verify_readback","classify_outcome"))
        return tuple(name for name in self.available(role) if name not in included)

    async def query(self,role,name,facts,origin):
        value=await self.invoke(role,name,facts)
        self.remember_result(name,value,origin)
        return value

    def available(self, role: str) -> tuple[str,...]:
        return (*BOOKS, *(tool for tool in GRANTS[role]
                         if (tool not in LIVE or self.observe is not None)
                         and (tool!="verify_change" or self.verify is not None)
                         and (tool!="check_coverage" or self.result_ready)))

    def candidates(self,role: str,case: str,mode: str) -> list:
        rows=[r for r in self.histories.get(role,[])
              if r["mode"]==mode and r["preflight"] is self.preflight]
        def rank(row):
            strength={"ledger":4,"receipt":3,"readback":2,"preview":2,"handoff":1}.get(row["result"],0)
            return (row["case"]==case, strength>0, strength+min(2,row.get("support",0))-2*row.get("conflicts",0))
        return sorted(reversed(rows),key=rank,reverse=True)[:3]

    def recall(self, role: str, case: str, mode: str) -> list:
        return [dict({key:v for key,v in row.items() if key!="_local_ref"},ref=f"M{idx}")
                for idx,row in enumerate(self.candidates(role,case,mode),1)]

    def snapshot(self, facts: dict) -> dict:
        mode=facts.get("mode")
        task=dict(mode=mode if mode in MODES else "unknown",preflight=facts.get("preflight") is True,
                  stage="result" if "result" in facts else "transition" if "change" in facts else "planning",
                  outcome=outcome(facts["result"]) if "result" in facts else "pending")
        return dict(TASK=task,SOFTWARE=_counts(facts),EVENTS=safe_events(self.events))

    def read(self, role: str, name: str, facts: dict) -> dict:
        doc=BOOKS[name][0]
        brief=self.briefs[role]
        if doc in brief.books:
            result=dict(document=role+"/"+doc+".md",instructions=brief.books[doc])
            if doc=="MEMORY":
                result["observations"]=self.recall(role,self.case,facts.get("mode"))
            return result
        shared=self.snapshot(facts)
        values={
            "TASK":dict(shared["TASK"],previous_steps=self.previous_steps),
            "SOFTWARE":observation_for(role, facts),
            "EVENTS":shared["EVENTS"],
            "KNOWLEDGE":self.knowledge,
        }
        return dict(document="shared/"+doc+".md",instructions=brief.shared[doc],data=values[doc])

    async def invoke(self, role: str, name: str, facts: dict) -> dict[str,Any]:
        if name not in self.available(role):
            raise ValueError("unavailable role tool")
        if name in BOOKS:
            return self.read(role,name,facts)
        if name=="review_progress":
            return dict(task=self.snapshot(facts)["TASK"],progress=facts.get("progress",{}),previous_steps=self.previous_steps,
                        checks=dict(Counter(row["status"] for row in safe_events(self.events))))
        if name=="review_risk":
            return dict(stable=facts.get("window",{}).get("stable"),
                        conflicts=facts.get("weaver",{}).get("invalid"),
                        pending=facts.get("conditional",0),dispatched=facts.get("dispatched_in_this_run"),
                        permit=False)
        if name=="verify_change":
            return dict(verified=bool(self.verify()),progress=facts.get("progress",{}).copy())
        if name=="check_coverage":
            result=facts.get("result",{})
            return dict(requested=facts.get("requested"),matched=result.get("matched"),
                        attempted_fields=result.get("attempted_fields"),unchanged_fields=result.get("unchanged_fields"),
                        unread_fields=result.get("unread_fields",[]),mismatches=result.get("mismatches",[]),
                        submitted=result.get("submit_attempted"),outcome=outcome(result))
        if name=="verify_readback":
            result=facts.get("result",{})
            size,matched=result.get("fields_checked",0),result.get("matched",0)
            return dict(checked=size,matched=matched,all_match=size>0 and matched==size,
                        mismatches=result.get("mismatches",[]),unread_fields=result.get("unread_fields",[]),
                        mismatch_count=result.get("mismatch_count",0),unread_count=result.get("unread_count",0))
        if name=="classify_outcome":
            result=facts.get("result",{})
            return dict(level=outcome(result),attempted=result.get("attempted") is True,
                        verified_ledger=result.get("ledger_verified") is True)
        if not self.observe:
            raise ValueError("observation not available")
        if name in {"inspect_route","check_plan","verify_scope"}:
            check=await self.observe("rescan")
            if check.get("stable") is not True:
                return dict(window=check)
            return dict(window=check,bindings=await self.observe("selections"))
        tool={"scan_controls":"rescan","wait_for_window":"wait_stable","read_choices":"enumerate",
              "compare_controls":"wait_stable","diagnose_fields":"diagnose_fields",
              "check_bindings":"bindings","preview_rebind":"preview_rebind"}[name]
        return await self.observe(tool)
