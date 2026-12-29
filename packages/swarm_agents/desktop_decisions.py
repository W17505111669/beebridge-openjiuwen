"""Validate public role replies. Neither model text nor exception messages enter failure logs."""
from __future__ import annotations

import json

from packages.openjiuwen_legacy_mcp.desktop_models import InvalidToolRequest, ToolCall
from .desktop_briefs import ROLES
from .desktop_reasoning import public_note, unbox

HINTS = {
    "json":"需要单个 JSON 对象，不能有重复键或额外说明。",
    "schema":"请只给 problem、evidence 和 proposed_action 三项。",
    "action":"动作不属于当前阶段。请从 allowed 中原样选择一项。",
    "evidence":"引用了缺失、无效或重复的证据。请从 evidence_keys 中选取不重复的原名。",
    "order":"排序只接受当前可用的字段编号，不能新增或重复。不能确定时省略 field_order。",
    "handoff":"交接对象或审批建议格式有误。请省略 next_agent 和 requires_approval。",
    "memory":"未提供这条经验。请省略 memory_ref 并依据现场重新判断。",
    "explanation":"结论或方案过长、含敏感信息或格式不符。请仅用简短中文说明可核实的事实。",
    "tools":"工具请求不在本轮范围、参数不为空或工具重复。请用已有证据决策。",
    "budget":"查询超出剩余额度。请直接依据已有结果决策。",
    "response":"模型未返回完整可读的决策。请仅给出简短的 JSON 结论。",
}


class Rejected(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code=code


def failure_code(exc):
    if isinstance(exc,Rejected):
        return exc.code
    if isinstance(exc,InvalidToolRequest):
        return "tools"
    return "response"


def _unique(pairs):
    out={}
    for k,v in pairs:
        if k in out:
            raise Rejected("json")
        out[k]=v
    return out


def _citation(ref, sources, namespaces):
    if not isinstance(ref,str):
        raise Rejected("evidence")
    ref=ref.strip()
    if ref in sources:
        return ref
    # Resolve only a real path in this decision's packet. Never use a prefix match alone.
    for scope,values in namespaces.items():
        prefix=scope+"." if scope else ""
        if not ref.startswith(prefix):
            continue
        path=ref[len(prefix):].split(".")
        if path[0] not in sources or len(path)>6:
            continue
        current=values
        for part in path:
            if isinstance(current,dict) and part in current:
                current=current[part]
            elif (isinstance(current,(tuple,list)) and part.isascii() and part.isdigit()
                  and len(part)<=3 and int(part)<len(current)):
                current=current[int(part)]
            else:
                break
        else:
            return path[0]
    raise Rejected("evidence")


def decode(answer, options, offered, sources=(), memories=(), *, namespaces=None):
    if isinstance(answer,tuple):
        if not answer or any(not isinstance(t,ToolCall) or t.name not in offered for t in answer):
            raise Rejected("tools")
        return answer
    try:
        obj=json.loads(unbox(answer),object_pairs_hook=_unique)
    except (json.JSONDecodeError,TypeError,RecursionError):
        raise Rejected("json") from None
    if not isinstance(obj,dict):
        raise Rejected("json")
    if set(obj) in ({"tool"},{"tools"}):
        names=obj.get("tools",[obj.get("tool")])
        if (not isinstance(names,list) or not 1<=len(names)<=len(offered)
                or any(not isinstance(n,str) or n not in offered for n in names) or len(set(names))!=len(names)):
            raise Rejected("tools")
        return tuple(ToolCall(n) for n in names)
    required={"problem","evidence","proposed_action"}
    optional={"next_agent","requires_approval","memory_ref","plan","handoff","field_order"}
    if not required<=obj.keys() or obj.keys()-required-optional:
        raise Rejected("schema")
    action=obj["proposed_action"]
    if not isinstance(action,str) or action.strip() not in options:
        raise Rejected("action")
    obj["proposed_action"]=action.strip()
    for k in ("next_agent","requires_approval","memory_ref"):
        obj.setdefault(k,None)
    if (obj["next_agent"] not in (*ROLES,"done",None)
            or (obj["requires_approval"] is not None and type(obj["requires_approval"]) is not bool)):
        raise Rejected("handoff")
    ref=obj["memory_ref"]
    if ref is not None and (not isinstance(ref,str) or ref not in memories):
        raise Rejected("memory")
    refs=obj["evidence"]
    if (not isinstance(refs,list) or not 1<=len(refs)<=64
            or not all(isinstance(r,str) and 0<len(r)<=160 for r in refs)
            or len(set(r.strip() for r in refs))!=len(refs)):
        raise Rejected("evidence")
    # Two distinct checked attributes can refer to the same public evidence item.
    obj["evidence"]=list(dict.fromkeys(_citation(r,sources,namespaces or {}) for r in refs))
    for key in ("handoff","plan","field_order"):
        if obj.get(key) is None or obj.get(key)=="":
            obj.pop(key,None)
    try:
        obj["problem"]=public_note(obj["problem"])
        if "handoff" in obj:
            obj["handoff"]=public_note(obj["handoff"],600)
        if "plan" in obj:
            if not isinstance(obj["plan"],list) or len(obj["plan"])>12:
                raise ValueError
            obj["plan"]=[public_note(item,400) for item in obj["plan"]]
    except ValueError:
        raise Rejected("explanation") from None
    return obj
