"""Per-execution desktop team. Decisions select bounded tools, never grant a write permit."""
from __future__ import annotations
import logging

import asyncio
from .desktop_briefs import ROLES, VISION, load_briefs
from .desktop_memory import Memory, outcome
from .desktop_tools import Toolbox, GRANTS, classify
from .desktop_turn import Turn, RoleBudget

_ROLES = {**ROLES, "vision": VISION}
_LABELS = dict(structure="先核对窗口结构",mapping="先核对资料映射",rescan="重新扫描窗口",choices="核对候选列表",
               bindings="检查字段绑定",selections="检查绑定和选项",dispatch="采用原任务",recheck="执行前再观察",
               policy="进入审批与防重检查",verify="加查窗口和选项后进入风控",pause="暂停并核实目标",report="查看执行报告",ledger="另查独立台账",
               inspect="检查异常与原单",list="可能是选项列表",row="可能是新增行",input="可能是输入框",unknown="无法区分")
_LABELS.update(investigate="调度二次观察",stop="保留原单",wait_stable="等待并比对两次快照",
               enumerate="再次枚举候选列表",rebind="按唯一标签重新绑定",defer="等联动后核实",
               resume="按原授权继续",hold="保留现状")


def event_summary(events):
    """A second allowlist protects the assistant from persisted free text."""
    return [dict(role=e["role"],decision=e["action"],name=_ROLES[e["role"]].name,
                 description=_LABELS[e["action"]]) for e in events if isinstance(e,dict)
            and e.get("step")=="desktop_agent" and e.get("status")=="LLM"
            and isinstance(e.get("role"),str) and e["role"] in _ROLES
            and e.get("action") in _ROLES[e["role"]].actions][-16:]


class DesktopTeam:
    def __init__(self, config, *, transport=None, publish=None, vision=None, briefs=None,
                 runtime=None, run_id="", previous_steps=(), directed=False):
        self.briefs = load_briefs() if briefs is None else briefs
        self.introduced = set()
        self.config, self.transport = config, transport
        self.vision, self.publish = vision, publish
        self.events = []
        self.tools = Toolbox(self.briefs,self.events,previous_steps)
        from .desktop_director import Director
        self.director=Director(self) if directed else None
        self.priority=[]
        self.recognition={}
        self.rebound=False
        self.recovery_seen=set()
        self.runtime,self.run_id=runtime,run_id
        self.memory=None
        self.budget=RoleBudget()
        self.cases={}
        self.references={}
        self.feedback={}
        self.role_results={}
        self.retries=set()
        self.timeline = [dict(step="role_documents", status="loaded",
                              detail="已校验六个角色的职责、工具、记忆、恢复说明和四份共享文档，本次任务固定使用这些版本。",
                              versions={key: brief.version for key,brief in self.briefs.items()})]
        self.facts = {}
        self.started = False
        self.dispatched = False
        self.next_check = ""
        self.reobserve = False
        self.refresh_count = 0
        self.stop_reason = ""

    def continue_report(self, steps):
        """Some stop paths return a new list. Retain the observations before the stop."""
        returned = list(steps)
        if not any(row.get("step")=="role_documents" for row in returned):
            returned = self.timeline + returned
        self.timeline = returned
        return returned

    async def record(self,event):
        self.events.append(event)
        self.timeline.append(event)
        if self.publish:
            try:
                await self.publish(event)
            except Exception:
                logging.getLogger(__name__).debug("Desktop team telemetry unavailable during local execution")

    async def note(self,role,tool,detail,*,ok=True):
        await self.record(dict(step="agent_evidence",role=role,intent=_ROLES[role].name,
                               action=tool,status="verified" if ok else "blocked",detail=detail))

    async def decide(self, role, image=None, *, allowed=None, issue=""):
        spec = _ROLES[role]
        choices = spec.actions
        options = choices if allowed is None else tuple(allowed)
        if not options or not set(options)<=set(choices):
            raise ValueError("unsupported action")
        if image is not None and role != "vision":
            raise ValueError("only the visual helper accepts a layout image")
        return await Turn(self,role,options,issue,image).run(event_summary(self.events),_LABELS)

    async def bind_memory(self, key):
        if not self.runtime or not self.run_id or self.memory or not self.config:
            return
        try:
            memory=Memory(self.runtime,key,self.run_id)
            histories,knowledge=await asyncio.to_thread(memory.snapshot)
            self.tools.histories,self.tools.knowledge=histories,knowledge
            self.memory=memory
            for role in sorted(memory.unavailable):
                if role=="shared":
                    await self.note("leader","memory","共享经验不可用，本轮仍可查询各角色自己的有效经验。",ok=False)
                else:
                    await self.note(role,"memory","当前角色的经验文件未通过校验，已隔离。保留原文件，仅使用现场证据。",ok=False)
        except (OSError, ValueError, TypeError, RecursionError, RuntimeError):
            await self.note("leader","memory","本机经验记录不可用。本轮仅依据当前观察，不覆盖原记忆。",ok=False)

    async def assess(self,evidence):
        """A claimed precedent, a matching method, and an observed result are separate facts."""
        result=outcome(evidence)
        for role,refs in self.references.items():
            for ref in refs:
                evaluation="unconfirmed"
                if ref["same_method"]:
                    if evidence.get("mismatch_count") or evidence.get("unread_count"):
                        evaluation="contradicted"
                    elif (result in {"preview","ledger","receipt","readback","handoff"}
                          and not evidence.get("replay") and not self.facts.get("weaver",{}).get("invalid")):
                        evaluation="consistent"
                reason={"unconfirmed":"现场证据不足，未提升经验权重",
                        "consistent":"方法一致，当前阶段核对通过，未推断因果关系",
                        "contradicted":"回读有差异或不可读，降低参考权重"}[evaluation]
                if ref["same_method"]:
                    self.feedback[role]=(ref["source"],evaluation)
                await self.record(dict(step="agent_evidence",role=role,intent=ROLES[role].name,
                    action="memory_check",status="verified" if evaluation=="consistent" else "unconfirmed",
                    ref=ref["ref"],evaluation=evaluation,method=ref["action"],stage=result,
                    detail=f"引用 {ref['ref']} · {reason}。"))

    async def remember(self, evidence):
        if not self.memory or evidence.get("replay"):
            return
        decisions={}
        checks={}
        trace={}
        for row in self.events:
            role=row.get("role")
            if role not in ROLES:
                continue
            if row.get("step")=="desktop_agent" and role not in self.memory.unavailable:
                if row["status"]=="LLM":
                    decisions[role]=row["action"]
                    trace.setdefault(role,[]).append(row["action"])
                elif row["status"] in {"invalid","unavailable","auth","quota"}:
                    decisions[role]="no_decision"
                    self.cases[role]="model"
            if row.get("status")=="tool" and row["action"] in GRANTS[role]:
                checks.setdefault(role,set()).add(row["action"])
        if not decisions:
            return
        try:
            await asyncio.to_thread(self.memory.save,mode=self.facts["mode"],case=classify(self.facts),
                                    result=outcome(evidence),decisions=decisions,retries=self.retries,
                                    snapshot=self.tools.snapshot(self.facts),cases=self.cases,checks=checks,trace=trace,
                                    feedback=self.feedback)
        except (OSError,ValueError,TypeError,KeyError,RecursionError,RuntimeError):
            # A memory write can never change the disposition of a business action.
            await self.note("auditor","memory","本次经验未完整写入，请以原审计结果为准，不要重投。",ok=False)
        else:
            await self.note("auditor","memory",f"本次已记录 {len(decisions)} 个角色的处理经验，未记录业务值。")

    async def stable(self,inspect):
        state = await inspect("rescan")
        self.facts["window"]=state
        if state.get("stable") is False:
            self.tools.reset_evidence()
            choice=await self.decide("scout",allowed=("wait_stable","rescan"),
                                     issue="快照变化。检查窗口是否恢复为原结构，禁止切换单据。")
            if not choice:
                return False
            state=await inspect(choice)
            self.facts["window"]=state
            if state.get("stable") is not True:
                delta=state.get("difference",{})
                kind=delta.get("kind")
                if kind=="layout" and not self.refresh_count and not self.dispatched:
                    action=await self.decide("leader",allowed=("investigate","stop"),
                        issue="仅布局变化，原窗口、数据、标签、身份一致。investigate 重新识别一次，stop 停止。无写入。")
                    if action=="investigate":
                        self.reobserve=True
                        self.refresh_count+=1
                        await self.note("scout",choice,"窗口布局变化，保留原资料，重新识别后从头检查。")
                        return False
                self.stop_reason = {
                    "layout":"布局再次改变，不能确定控件的稳定位置。",
                    "unstable":"多次读取仍在变化，请等待界面加载完成。",
                    "label":"控件标签变化，无法保持字段与资料的原有对应关系。",
                    "identity":"存在重复或缺失的控件标识。",
                    "material":f"新增 {delta.get('added',0)}，消失 {delta.get('removed',0)}，值变化 "
                               f"{delta.get('value_changes',0)}，属性改变 {delta.get('changed',0)}。需核对原窗口。",
                }.get(kind,"两次观察不一致，禁止使用旧目标。")
                await self.note("scout",choice,self.stop_reason,ok=False)
                return False
            await self.note("scout",choice,"临时变化已消失，重新核实原窗口。")
        return True

    async def prepare(self, facts, inspect):
        self.tools.reset_evidence()
        self.tools.observe=inspect
        try:
            return await self._prepare(facts,inspect)
        finally:
            self.tools.observe=None
            self.tools.reset_evidence()

    async def _prepare(self, facts, inspect):
        self.started=True
        self.reobserve=False
        self.facts=dict(facts)
        if self.recognition:
            self.facts.setdefault("recognition",self.recognition)
        self.facts["dispatched_in_this_run"]=False
        self.facts["progress"]=dict(stage="planning",requested=facts.get("requested",0),
                                    submit_attempted=False)
        self.role_results.clear()
        self.tools.result_ready=False
        self.rebound=False
        self.alias_plan=None
        self.priority=[]
        if self.director:
            await self.director.start()
        order=await self.decide("leader",allowed=("structure","mapping"))
        if not order:
            return self.events[-1]["detail"]+"。请在模型设置核对连接和推理能力。"
        for role in (("weaver","scout") if order=="mapping" else ("scout","weaver")):
            actions=("bindings","selections") if role=="weaver" else ("rescan","choices")
            tool=await self.decide(role,allowed=actions)
            if not tool:
                return _ROLES[role].name+"未获得可核实的模型决策。"
            # Driver observations stay independent of model reads. The latest driver
            # result becomes the evidence for the next role, including consultations.
            current=await inspect(tool)
            self.facts[role]=current
            if role=="weaver":
                self.tools.remember_result("check_bindings",current,"driver")
            elif "incomplete" in current:
                self.set_catalog(current)
            elif facts.get("choice_count") and current.get("stable") is True:
                self.set_catalog(await inspect("choices"))
        if not await self.stable(inspect):
            return "观察期间窗口内容变化，无法再次确认原单据。"
        if facts.get("choice_count"):
            choices=self.facts["scout"]
            if "incomplete" not in choices:
                choices=await inspect("choices")
                self.set_catalog(choices)
            if choices.get("incomplete"):
                action=await self.decide("scout",allowed=("enumerate","rescan"),
                                         issue="列表可能仍在加载。enumerate 重读列表，rescan 先核实窗口。")
                if not action:
                    return "未能确认下拉选项状态。"
                if action=="rescan" and not await self.stable(inspect):
                    return "重新读取列表时控件已变更。"
                choices=await inspect("enumerate")
                self.set_catalog(choices)
            await self.note("scout","choices",f"识别 {choices.get('dropdowns',0)} 个列表，"
                            f"完整候选数 {choices.get('counts',[])}，未读全 {choices.get('incomplete',0)} 个。")
        proof=self.facts["weaver"]
        if self.director and hasattr(inspect,"field_map") and (proof.get("missing") or proof.get("invalid")):
            proof=await self.repair_plan(proof,inspect)
        self.facts["progress"].update(stage="mapping",matched=proof.get("matched"),missing=proof.get("missing"))
        editing=self.facts.get("editable_only") is True
        if proof.get("missing") and (not editing or proof.get("switches")):
            options=await inspect("preview_rebind")
            self.facts["repair_options"]=options
            if options.get("stable") is False:
                return "字段复查时原窗口已改变，请重新观察。"
            actions=["hold"]
            if proof.get("switches"):
                actions.insert(0,"defer")
            if options.get("candidates") and "binding" not in self.recovery_seen:
                actions.insert(0,"rebind")
            action=await self.decide("weaver",allowed=actions,
                issue="有未绑定项。rebind 仅用于唯一格式候选。有开关且无可重绑候选时可 defer 让驱动验证联动，明确冲突则 hold。")
            if (not action or action=="hold") and not editing:
                return "未绑定字段不能唯一重绑或确认为联动，保留原资料，未写入。"
            if action=="rebind":
                self.tools.reset_evidence()
                proof=await inspect(action)
                self.facts["weaver"]=proof
                if proof.get("repaired"):
                    await self.note("weaver",action,f"已唯一重绑 {proof['repaired']} 个字段，未修改任何业务值。")
            if proof.get("missing") and not proof.get("switches"):
                return "复查后仍有字段无法唯一绑定，且未发现可验证的联动开关，未写入。"
            if proof.get("missing") and proof.get("switches") and (not editing or action=="defer"):
                if action!="defer":
                    action=await self.decide("weaver",allowed=("defer","hold"),
                        issue="重绑后仍有缺项。确认等待选择后验证联动，或保持原状。")
                if action!="defer":
                    return "联动字段未确认，保留原资料。"
                self.facts["conditional"]=proof["missing"]
                await self.note("weaver","defer",f"另有 {proof['missing']} 个字段需验证是否为联动，未授予写入权。")
        self.tools.remember_result("check_bindings",proof,"driver")
        await self.note("weaver","bindings",f"已绑定 {proof.get('matched',0)} 项，未绑定 {proof.get('missing',0)} 项，"
                        f"选项冲突 {proof.get('invalid',0)} 项。")
        self.facts["progress"].update(stage="before_dispatch",matched=proof.get("matched"),
            missing=proof.get("missing"),pending_dependency=self.facts.get("conditional",0))
        strategy=await self.decide("runner",allowed=("dispatch","recheck"))
        if not strategy:
            return "执行蜂未取得可核对的操作计划。"
        if self.facts.get("field_map"):
            self.priority=list(self.role_results["runner"].get("field_order",[]))
        if strategy=="recheck":
            follow=self.role_results["runner"].get("next_agent")
            if follow=="scout" and facts.get("choice_count"):
                self.set_catalog(await inspect("enumerate"))
                await self.note("scout","enumerate","按执行蜂建议复查了列表，仍须核对目标值。")
            self.facts["recheck"]=await inspect("selections")
            self.tools.remember_result("check_bindings",self.facts["recheck"],"driver")
            if self.facts["recheck"].get("invalid") and not editing:
                return "执行前复查发现选项已变化，请核对当前列表。"
        if not await self.stable(inspect):
            return "执行前复核发现目标变化，已停止。"
        guard=await self.decide("guardian")
        if not guard:
            return "守卫蜂未完成风控检查。"
        if guard in ("pause","verify") or proof.get("invalid"):
            self.facts["extra_check"]=extra=await inspect("selections")
            self.tools.remember_result("check_bindings",extra,"driver")
            conflict=bool((extra.get("invalid") and not editing) or not await self.stable(inspect))
            if conflict:
                await self.note("guardian","verify","复查确认选项冲突或窗口变化，已停止。",ok=False)
                return "复查发现下拉选项或窗口冲突，请核对原表单。"
            if guard=="pause":
                await self.note("guardian","verify","两次窗口核对一致，无选项冲突，尚未派发。请求守卫蜂复判。")
                guard=await self.decide("guardian",allowed=("policy","pause"),
                    issue="再次观察已完成。没有可核实的冲突时交原生审批与防重检查。")
                if guard!="policy":
                    return "守卫蜂复核后仍未确认，原任务未派发。"
        if not await self.stable(inspect):
            return "原窗口未恢复，禁止继续写入。"
        self.dispatched=True
        return ""

    def set_catalog(self,choices):
        self.facts["catalog"]=choices
        self.facts["scout"]=choices
        self.tools.remember_result("read_choices",choices,"driver")

    def planning_evidence(self):
        # Persist only counts, never a raw form, control handle, selected value or arbitrary log.
        summary={}
        for key in ("weaver","recheck","extra_check"):
            binding=self.facts.get(key,{})
            for name in ("matched","missing","invalid","switches"):
                if type(binding.get(name)) is int:
                    summary[name]=binding[name]
        catalog=self.facts.get("catalog",{})
        for k in ("dropdowns","incomplete"):
            if type(catalog.get(k)) is int:
                summary[k]=catalog[k]
        if "counts" in catalog:
            summary["counts"]=[v for v in catalog["counts"] if type(v) is int][:96]
        return summary

    async def repair_plan(self, proof, inspect):
        """Replan an unresolved observation. No edit has been sent at this point."""
        if not self.config or "binding" in self.recovery_seen:
            return proof
        self.recovery_seen.add("binding")
        self.facts["gap"]=dict(missing=proof.get("missing",0),invalid=proof.get("invalid",0))
        if proof.get("invalid") and self.facts.get("choice_count"):
            action=await self.decide("scout",allowed=("enumerate","wait_stable","rescan"),
                issue="已发现实际候选冲突。独立确认是候选未加载还是资料不在列表。不能猜测替代值。")
            if action:
                if action!="enumerate":
                    check=await inspect(action)
                    if check.get("stable") is not True:
                        return proof
                self.set_catalog(await inspect("enumerate"))
                await self.note("scout",action,"根据侦察蜂建议，重新读取候选并核对原始选择。")
        if proof.get("missing"):
            preview=await inspect("preview_rebind")
            self.facts["repair_options"]=preview
            if preview.get("stable") and preview.get("candidates"):
                action=await self.decide("weaver",allowed=("rebind","hold"),
                    issue="发现可唯一匹配的格式差异，请先核对事实，选择修正标签对应关系或保持现状。")
                if action=="hold":
                    self.alias_plan={}
                if action=="rebind":
                    self.tools.reset_evidence()
                    old=tuple(inspect.params)
                    repaired=await inspect("rebind")
                    self.alias_plan={k:v for k,v in zip(old,inspect.params, strict=False) if k!=v}
                    self.rebound=bool(repaired.get("repaired"))
                    if repaired.get("repaired"):
                        await self.note("weaver","rebind",f"采用织网蜂的重绑方案，已复核 {repaired['repaired']} 个字段。")
        updated=await inspect("selections")
        self.facts["weaver"]=updated
        if self.facts.get("editable_only"):
            self.facts["field_map"]=inspect.field_map(inspect.nodes)
        return updated

    async def transition(self, delta, inspect):
        """Read a fresh scope after the selection pass. No replay, rerouting or new authorization."""
        self.stop_reason="联动后的原单、选项或授权范围未能再次核实，已停止。请只读核对原单。"
        if (not delta.get("safe") or delta.get("kind")!="dependent_inputs"
                or self.facts.get("preflight") or self.facts.get("result")):
            return False
        first=inspect()
        if not isinstance(first,dict):
            return False
        keys=("requested","changed_choices","unchanged_choices","pending_inputs")
        if (any(type(first.get(k)) is not int or first[k]<0 for k in keys)
                or first["requested"]!=self.facts.get("requested") or not first["changed_choices"]
                or first["requested"]!=sum(first[k] for k in keys[1:])
                or first.get("scope_verified") is not True or first.get("submit_attempted") is not False):
            return False
        baseline={k:first[k] for k in (*keys,"scope_verified","submit_attempted")}
        bindings=dict(matched=baseline["requested"],missing=0,invalid=0,
                      switches=baseline["changed_choices"]+baseline["unchanged_choices"])
        progress=dict(baseline,stage="choices_verified",pending_dependency=0)
        self.tools.reset_evidence()
        self.facts["planning_evidence"]=self.planning_evidence()
        for key in ("repair_options","extra_check","catalog","scout","fields","gap","recognition"):
            self.facts.pop(key,None)
        self.facts.update(change=delta,window={"stable":True},weaver=bindings,recheck=bindings,
                          progress=progress,conditional=0,dispatched_in_this_run=True)
        # Pre-transition referrals are historical only. A fresh read must never repair a lost lease.
        self.role_results.clear()
        def verify():
            if progress["scope_verified"]:
                progress["scope_verified"]=inspect()==baseline
            return progress["scope_verified"]

        await self.record(dict(step="agent_evidence",role="weaver",intent=ROLES["weaver"].name,
            action="handoff",status="verified",progress=progress.copy(),
            detail=f"联动后绑定 {baseline['requested']} 项。改选并读回 {baseline['changed_choices']} 项，"
                   f"原值已符合 {baseline['unchanged_choices']} 项，待填 {baseline['pending_inputs']} 项。尚未提交。"))
        self.tools.verify=verify
        try:
            tool=await self.decide("weaver",allowed=("bindings","selections"),
                issue="联动后按 progress 核对现有绑定，早先缺项已重新计数。交执行蜂核实余项，不再点击选择器。")
            if not tool or not verify():
                return False
            progress["mapping_verified"]=True
            await self.note("weaver",tool,f"复查新增的 {delta['added']} 个字段，映射、选项和原单仍一致。")
            action=await self.decide("runner",allowed=("resume","hold"),
                issue="仅完成选择操作，非提交。对照 progress 与 verify_change 核实剩余操作。若现场一致，"
                      "resume 仅继续原计划剩余步骤，禁止重做选择。存在明确冲突则 hold。")
            if action=="hold" and verify():
                # A hold permits one more read and a new decision, never an implicit resume.
                progress["rechecked_after_hold"]=True
                await self.note("runner","verify_change","执行蜂暂缓后已再次核对原单、已选项和未填项。只复判一次。")
                action=await self.decide("runner",allowed=("resume","hold"),
                    issue="暂缓后原生复查仍一致，progress 已更新。根据证据复判一次。若仍存疑则 hold，不能重启任务。")
            if action!="resume":
                if progress["scope_verified"]:
                    self.stop_reason="执行蜂未确认继续，已保留已核对的选择，尚未提交。请核对未填项，勿重投。"
                return False
            if not verify():
                return False
            self.stop_reason=""
            order=self.role_results["runner"].get("field_order")
            if order:
                self.priority=list(order)
            await self.note("runner","resume","执行前复查一致，仅继续未执行项，不重复已核实的选择。")
            return True
        finally:
            self.tools.verify=None

    async def finish(self, evidence, deltas, picture=None):
        self.tools.reset_evidence()
        self.tools.result_ready=True
        prior=self.facts.get("planning_evidence") or self.planning_evidence()
        if prior:
            self.facts["planning_evidence"]=prior
            await self.record(dict(step="agent_evidence",role="auditor",intent=ROLES["auditor"].name,
                action="planning_evidence",status="verified",counts=prior,
                detail=f"操作前匹配 {prior.get('matched','未知')} 项，未匹配 {prior.get('missing','未知')} 项。"
                       "此处只统计绑定情况，实际写入以回读为准。"))
        self.facts["result"]=evidence
        self.facts["progress"]=dict(stage="result",requested=self.facts.get("requested",0),
            status=evidence.get("status"),submit_attempted=evidence.get("submit_attempted"),
            checked=evidence.get("fields_checked",0),matched=evidence.get("matched",0),
            attempted_fields=evidence.get("attempted_fields"),unchanged_fields=evidence.get("unchanged_fields"))
        self.facts["changes"]=deltas[-3:]
        if picture is not None and self.vision and deltas:
            await self.decide("vision",picture)
        self.next_check=await self.decide("auditor")
        if evidence.get("fields_checked"):
            diff = ("不一致字段为"+"、".join(evidence["mismatches"])+"。" if evidence.get("mismatches") else "")
            if evidence.get("unread_fields"):
                diff+="无法回读的字段为"+"、".join(evidence["unread_fields"])+"。"
            await self.note("auditor","readback",
                f"回读 {evidence['matched']}/{evidence['fields_checked']} 项一致。"+diff
                +("回读不能代替独立核账。" if evidence["status"]!="SAVED" else ""),
                ok=evidence["matched"]==evidence["fields_checked"])
        if evidence["status"]=="SAVED":
            detail="系统已取得独立核账结果。"
        elif evidence["status"]=="FILLED_ONLY":
            detail="仅填写已完成，未派发保存。可继续编辑草稿。"
        elif evidence["status"]=="COMPLETED":
            detail="仅有软件回执，仍需独立查账，不能再次提交。"
        elif evidence["status"]=="APPROVAL_REQUIRED":
            detail="只完成预检，尚未创建审批待办。"
        elif evidence["status"]=="PENDING_APPROVAL":
            detail="本单已进入审批中心，等待人工决定。"
        elif evidence["status"]=="DRY_RUN":
            detail="本次仅预检，未派发写入。"
        elif evidence.get("attempted"):
            detail="已有操作，保留原任务。仅可只读复核，不得重发。"
        else:
            detail="未获保存凭据。请查看停止原因。"
        if self.next_check=="inspect" and evidence.get("cause"):
            from packages.openjiuwen_legacy_mcp.desktop_help import _REASONS
            detail += next((hint for code,_,hint in _REASONS if code==evidence["cause"]),"")
        if evidence.get("preflight") and not evidence.get("attempted") and evidence["status"] not in {"DRY_RUN","APPROVAL_REQUIRED"}:
            detail="预检已停止，未派发业务写入。"+detail
        await self.note("auditor","reconcile",detail)
        if self.director:
            await self.director.finish()
        calls = [e for e in self.events if e.get("status")=="tool"]
        if self.director or calls:
            from collections import Counter
            counts=Counter(e.get("origin") for e in calls)
            await self.note("auditor","tool_summary",f"实际工具查询 {len(calls)} 次。"
                f"角色自主 {counts['model']} 次，主助手 {counts['director']} 次，"
                f"分派检查 {counts['plan']} 次，会诊取证 {counts['consultation']} 次，"
                f"恢复复查 {counts['recovery']} 次。交接复用不计入查询。")
        self.timeline.append(dict(step="role_budgets",status="recorded",
            roles={role:self.budget.summary(role) for role in ROLES},
            detail="每个角色每步独立计算主动查询与恢复复查，程序安全检查不占用额度。"))
        await self.assess(evidence)
        await self.remember(evidence)
        return self.next_check
