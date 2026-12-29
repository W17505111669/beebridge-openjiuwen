"""Task-level planning and specialist consultation. No desktop mutation or approval callbacks."""
from __future__ import annotations

import json
import time

import httpx

from .desktop_briefs import ROLES, observation_for, CONTROLS_GUIDE
from .desktop_reasoning import IMPERATIVE, investigate, public_note
from .desktop_tools import classify, describe, safe_events


def _public(value, limit=700):
    text=public_note(value,limit)
    if IMPERATIVE.search(text):
        raise ValueError("unsafe action in advice")
    return text


def agent_notes(events):
    """Reconstruct only public decisions. Don't forward arbitrary log strings or user inputs."""
    notes=[]
    for e in events:
        if not isinstance(e,dict) or e.get("step")!="desktop_agent" or e.get("status")!="LLM":
            continue
        role=e.get("role")
        if not isinstance(role,str) or role not in ROLES or e.get("action") not in ROLES[role].actions:
            continue
        d=e.get("decision_data")
        if not isinstance(d,dict):
            continue
        try:
            conclusion=public_note(d.get("problem"),1000)
        except ValueError:
            continue
        keys=d.get("evidence")
        if not isinstance(keys,list):
            continue
        notes.append(dict(role=role,action=e["action"],conclusion=conclusion,
                          evidence=[k for k in keys if isinstance(k,str) and k.isascii()
                                    and k.isidentifier() and len(k)<48][:16],
                          cited_memory=bool(d.get("memory_ref"))))
    return notes[-18:]


def specialist_names(exclude=None):
    return {"consult_"+k:"请"+r.name+"独立核实并提出建议。"+{
        "leader":"协调检查顺序和方案取舍。","scout":"窗口、控件与候选列表。",
        "weaver":"字段绑定、关联缺项与重复字段。","runner":"剩余步骤及安全的恢复路径。",
        "guardian":"风险、权限、重复和停止条件。","auditor":"读回、回执、台账和历史记录。"
    }[k] for k,r in ROLES.items() if k!=exclude}


async def consult(config, role, brief, task, data, tools, invoke, *, transport=None,
                  meter=None, deadline=None):
    """One-level consultation. A specialist may inspect evidence but cannot delegate recursively."""
    system=(f"你是{ROLES[role].name}，受邀只读会诊。以下是职责和工具说明。\n"
            +brief.instructions+"\n"+brief.books["TOOLS"]+"\n"+brief.books["RECOVERY"]+
            "\n"+"\n".join(brief.shared.values())+"\n"+CONTROLS_GUIDE+
            "\n本次是会诊而非执行。只用本次提供的工具。根据证据说明发现、尚不能确定的地方，以及最值得做的下一步。"
            "使用已交接的事实，仅对具体缺口发起查询。用简短中文回答同事的问题，不复述整张表或手册。"
            "不需要动作代码。不建议重发或更改授权。")
    raw=await investigate(config,system,dict(task=task,role=role,observation=data),
                          tools,invoke,transport=transport,on_reply=meter,
                          rounds=2,limit=min(4,len(tools)),deadline=deadline,max_tokens=1100)
    return _public(raw,1000)


class Director:
    def __init__(self, team):
        self.team=team
        self.jobs={}
        self.consulted=set()
        self.summary=""
        self.objective=""
        self.ran=False

    async def event(self, action, detail, *, role="director", status="verified", **more):
        await self.team.record(dict(step="agent_evidence",role=role,action=action,status=status,
            intent="主助手" if role=="director" else ROLES[role].name,detail=detail,**more))

    def meter(self, role, stage):
        async def record(names,tokens,ms):
            await self.event(stage,("请求查询 "+"、".join(names) if names else "收到模型回复")+
                 f" · {ms} ms · {tokens if tokens is not None else '未知'} tokens",
                 role=role, model=self.team.config[1],ms=ms,tokens=tokens,origin="model",queries=names)
        return record

    async def _query(self, role, key, origin):
        t=self.team
        if key not in t.tools.available(role):
            raise ValueError("role check unavailable")
        inherited=t.tools.inherited(role)
        if key in inherited and key not in t.tools.additional(role,t.facts):
            await self.event(key,f"本阶段已有 {key} 结果，直接复用。",role=role,status="reused",
                             origin=t.tools.collected[key][0])
            return inherited[key]
        if not t.budget.spend(role):
            raise ValueError("role check unavailable")
        from .desktop_turn import _summary
        try:
            value=await t.tools.query(role,key,t.facts,origin)
        except PermissionError:
            raise
        except OSError:
            await self.event(key,"查询失败，未作为有效证据。",role=role,status="blocked",origin=origin)
            return {"unavailable":True}
        await self.event(key,describe(key)+" · "+_summary(value),role=role,status="tool",
                         origin=origin,budget=t.budget.summary(role))
        return value

    async def colleague(self, sender, target, issue):
        t=self.team
        if target not in ROLES or target==sender or (sender,target) in self.consulted:
            raise ValueError("invalid consultation")
        if len(self.consulted)>=6:
            return {"role":target,"unavailable":True,"reason":"consultation_limit"}
        self.consulted.add((sender,target))
        choices={k:describe(k) for k in t.tools.additional(target,t.facts,consult=True)
                 if t.budget.remaining(target)}
        observation=observation_for(target,t.facts)
        observation.update(context=t.tools.common(t.facts),previous_checks=t.tools.inherited(target))
        async def invoke(name):
            return await self._query(target,name,"consultation")
        try:
            opinion=await consult(t.config,target,t.briefs[target],
                dict(sender=sender,issue=issue,objective=self.objective),
                observation,choices,invoke,transport=t.transport,
                meter=self.meter(target,"consult_reply"),deadline=time.monotonic()+23)
            await self.event("consulted",f"应{ROLES[sender].name}请求，会诊意见为 {opinion}",role=target)
            return dict(role=target,advice=opinion)
        except (ValueError,TimeoutError,httpx.HTTPError,TypeError,KeyError,IndexError):
            await self.event("consulted","未取得有效会诊意见，保留已有证据。",role=target,status="unconfirmed")
            return {"role":target,"unavailable":True}

    async def start(self):
        t=self.team
        self.jobs.clear()
        self.consulted.clear()
        self.objective=""
        if not t.config:
            return
        self.ran=True
        t.tools.case=classify(t.facts)
        t.tools.preflight=t.facts.get("preflight") is True
        rights={r:list(t.tools.additional(r,t.facts)) for r in ROLES}
        rights["auditor"].append("check_coverage")
        # A plan may assign evidence collection but never invent a callable, data or action.
        who={"inspect_route":"leader","read_choices":"scout","check_bindings":"weaver"}
        tools={k:describe(k) for k,v in who.items() if k in rights[v]}
        async def invoke(name):
            return await self._query(who[name],name,"director")
        prompt=("你是桌面任务的主规划助手。依据本次用户模式、现场和已知历史规划一次真实可执行的协作。"
                "决定需要先取得的证据、交给谁、何时改用其他检查。助手不能扩大本次授权。"
                "inspect_route 已含绑定检查，无冲突时无需另查 check_bindings。"
                "给蜂王和执行同事明确的任务。预检不写；仅填写不保存；不安排已完成项或重复查询。"
                "最终返回 JSON 对象，objective 是中文任务目标，jobs 是按优先顺序的任务数组。"
                "每项含 role（grants 中的角色名）、goal（需要解决的具体问题）、checks（该角色在 grants 中的只读工具名数组，可空）。"
                "每角色至多一项，每项只指派必要检查（至多四个），其他工具由角色自行决定。任务的检查会在该角色开始前真实执行。"
                "团队已获得任务、事件、工具说明、共享知识和进度，不要再指派这些阅读任务。"
                "不确定时只指派需要解决的问题，checks 留空。无需逐一列出固定安全手续。"+CONTROLS_GUIDE)
        packet=dict(task=t.tools.snapshot(t.facts)["TASK"],screen=t.tools.snapshot(t.facts)["SOFTWARE"],
                    fields=t.facts.get("fields",[])[:40],grants=rights,
                    prior=safe_events(t.events)[-8:],knowledge=t.tools.knowledge,
                    recognition=t.facts.get("recognition",{}),cua_task=t.facts.get("cua_task",""))
        try:
            raw=await investigate(t.config,prompt,packet,tools,invoke,transport=t.transport,
                on_reply=self.meter("director","planning"),rounds=3,limit=5,structured=True,
                deadline=time.monotonic()+32,max_tokens=1800)
            obj=json.loads(raw)
            objective=_public(obj["objective"])
            jobs={}
            if not isinstance(obj["jobs"],list) or not 1<=len(obj["jobs"])<=len(ROLES):
                raise ValueError("invalid assignments")
            for j in obj["jobs"]:
                r=j["role"]
                checks=j.get("checks",[])
                if (r not in rights or r in jobs or not isinstance(checks,list) or len(checks)>4
                      or len(set(checks))!=len(checks) or any(k not in rights[r] for k in checks)):
                    raise ValueError("invalid checks")
                jobs[r]=dict(goal=_public(j["goal"]),checks=checks)
            self.objective,self.jobs=objective,jobs
            t.facts["mission"]=dict(objective=objective,priorities=list(jobs))
            await self.event("task_plan",objective+" · "+" → ".join(ROLES[r].name for r in jobs),
                             assignments=jobs,origin="model")
        except (ValueError,KeyError,TypeError,IndexError,httpx.HTTPError,TimeoutError):
            await self.event("task_plan","未取得可核验的主计划，使用原角色流程。",status="unconfirmed")

    async def brief(self, role):
        job=self.jobs.pop(role,None)
        t=self.team
        if not job:
            return {}
        out={}
        await self.event("assignment","主助手分派："+job["goal"],role=role)
        for key in job["checks"]:
            shared=t.tools.inherited(role)
            if key in shared and key not in t.tools.additional(role,t.facts):
                await self.event(key,f"已交接 {key} 的本轮结果，无需再次查询。",role=role,status="reused",
                                 origin=t.tools.collected[key][0])
            elif key in t.tools.additional(role,t.facts) and t.budget.remaining(role)>1:
                out[key]=await self._query(role,key,"plan")
        return dict(task=job["goal"],checks=out)

    async def finish(self):
        t=self.team
        if not t.config or not self.ran:
            return
        packet=dict(objective=self.objective,result=t.facts["result"],progress=t.facts["progress"],
                    reports=agent_notes(t.events),events=safe_events(t.events),changes=t.facts.get("changes",[]))
        packet["auditor_checks"]=t.tools.inherited("auditor")
        packet["planning_evidence"]=t.facts.get("planning_evidence",{})
        packet["recognition"]=t.facts.get("recognition",{})
        packet["cua_receipts"]=t.facts.get("cua_receipts",[])
        tools={k:describe(k) for k in ("verify_readback","classify_outcome","check_coverage")
               if k in t.tools.additional("auditor",t.facts) and t.budget.remaining("auditor")}
        async def invoke(name):
            return await self._query("auditor",name,"director")
        prompt=("根据本轮六角色公开结论和最终系统证据为用户总结。先回答用户的任务做到了哪一步，"
                "解释关键判断和实际动作、待确认处及下一步。具体说明有无写入或保存，区分原值相符、预检、回执和独立台账。"
                "planning_evidence 是执行前的观察，最终结果和实际回读优先。"
                "结果状态优先于建议。没有成功凭据不能宣称成功，不建议再次提交。只输出自然、清晰的中文。"
                +CONTROLS_GUIDE)
        try:
            text=await investigate(t.config,prompt,packet,tools,invoke,transport=t.transport,
                on_reply=self.meter("director","synthesis"),rounds=2,limit=3,
                deadline=time.monotonic()+30,deliberate=bool(packet["result"].get("cause")))
            self.summary=_public(text,1600)
            await self.event("task_summary","模型复盘 · "+self.summary,origin="model")
        except (ValueError,KeyError,TypeError,IndexError,AttributeError,RecursionError,OSError,httpx.HTTPError,TimeoutError):
            await self.event("task_summary","复盘不可用，请查看实际操作和回读证据。",status="unconfirmed")
