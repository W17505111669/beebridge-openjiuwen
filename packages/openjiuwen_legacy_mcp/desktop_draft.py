"""Independent, repeatable desktop drafts. No menu, save, submit or API-create capability."""
from __future__ import annotations

import logging
import time
from collections import Counter

from packages.swarm_agents.runtime import WriteGate
from . import desktop_choices, desktop_fields as fields, desktop_form, desktop_grid, desktop_register
from . import desktop_target, desktop_tabs, intent
from .audit_facts import evidence, projection
from .desktop_recovery import Observation, repair_keys
from .schemas import AuditBundle

logger = logging.getLogger(__name__)


def requested(*, goal, auto_save, receipt, approval, workflow):
    return not goal.strip() and not (auto_save or receipt or approval or workflow)


def readable(node):
    return (not fields.protected(node) and getattr(node,"evidence_role","") not in
            {"environment", "unverified", "tabular", "passive_toolbar_button"}
            and bool(node.control_id))


def eligible(agent, nodes, params):
    """A bad entry is local to that field. Never guess between two controls."""
    resolved, _ = fields.resolve(agent, nodes, params)
    ids = Counter(n.control_id for n in nodes)
    return {k:b for k,b in resolved.items() if readable(b.node) and ids[b.node.control_id] == 1}


def inputs_on_page(values, page):
    result, skipped = {}, []
    for key, value in values.items():
        scope, sep, label = key.partition("::")
        label = label if sep else key
        if (not label or "\0" in key or (sep and (not page or scope.strip() != page))
                or label in result or not isinstance(value, (str, int, float, bool)) or "\0" in str(value)):
            skipped.append(key)
            continue
        result[label] = value
    return result, skipped


async def advise(agent, profile, nodes, params, lease, scan, preview, page, steps):
    """The model can request observations and suggest a spelling repair, never veto a draft."""
    team = getattr(agent, "team", None)
    if team is None:
        return
    try:
        observer = Observation(agent, profile, nodes, dict(params), lease, None, scan, aliases=True)
        if lease:
            from packages.swarm_agents.desktop_memory import scope_key
            await team.bind_memory(scope_key(profile, None, page, binding=getattr(profile,"window_binding","")))
        for attempt in range(2):
            reason = await team.prepare(dict(observer.describe(), mode="fill", preflight=preview,
                                              editable_only=True,field_map=observer.field_map(nodes)),observer)
            if (not reason or attempt or not team.reobserve or not observer.refresh
                    or scan()!=observer.refresh):
                break
            nodes=observer.refresh
            observer=Observation(agent,profile,nodes,dict(params),lease,None,scan,aliases=True)
        if reason:
            steps.append(dict(step="draft_advice", status="advisory",
                              detail="协作检查有未确认项，继续逐项匹配当前窗口，不提交。"))
    except desktop_target.WindowRefused:
        # A stale child observation isn't a veto. The next scan still validates the selected window.
        steps.append(dict(step="draft_advice",status="advisory",detail="辅助检查未完成，按现场控件填写。"))
    except Exception as exc:
        logger.warning("Draft advisor unavailable (%s)",type(exc).__name__)
        steps.append(dict(step="draft_advice",status="advisory",detail="协作暂不可用，按现场控件填写。"))


class Draft:
    def __init__(self, agent, hwnd, scan, params):
        self.agent, self.hwnd, self.scan, self.params = agent, hwnd, scan, params
        self.choices = desktop_choices.ChoiceDraft(agent, scan, params)
        self.before = {}
        self.tried = set()
        self.failed = set()
        self.original_ids = {}
        self.refs = {k:f"F{i}" for i,k in enumerate(params,1)}
        self.order = []
        self.deferred = set()

    def rank(self, key):
        priority=getattr(getattr(self.agent,"team",None),"priority",())
        ref=self.refs[key]
        return priority.index(ref) if ref in priority else len(priority)

    def resolve(self, nodes):
        mapping = eligible(self.agent, nodes, self.params)
        # Changing an unrelated control must not block the form. For repeated
        # labels retain the original ordinal's actual identity, not just its position.
        for key,b in list(mapping.items()):
            if "#" in key or key+"#2" in self.params:
                if self.original_ids.setdefault(key,b.node.control_id) != b.node.control_id:
                    del mapping[key]
        return mapping

    def target(self, key, b):
        wanted = self.params[key]
        if b.kind=="check":
            return str(fields.checkbox(wanted)).lower()
        return str(wanted).replace("\r\n","\n")

    def value(self, b, nodes):
        if b.node.control_id.lower().startswith("uia:"):
            from .desktop_auto_agent import _read_uia_values
            value = _read_uia_values(self.hwnd, {b.node.control_id}).get(b.node.control_id)
        else:
            value = self.choices.read(b, nodes)
        return value.replace("\r\n","\n") if isinstance(value,str) else value

    def attempt(self, key, b, nodes):
        wanted = self.target(key,b)
        try:
            old = self.before[key] = self.value(b,nodes)
            if old == wanted:
                return
            if fields.invalid_choices(self.agent.backend,{key:b},self.params):
                self.failed.add(key)
                return
            self.tried.add(key)
            if desktop_choices.is_choice(b):
                self.choices.journal.append((key,b.kind,old))
                if self.choices._transition(b,wanted,self.params) is None:
                    self.failed.add(key)
            elif self.agent._set_node_text(self.hwnd,b.node,wanted) is False:
                self.failed.add(key)
        except desktop_target.WindowRefused:
            # Distinguish a replaced child from loss of the top-level target.
            desktop_target.guard(self.agent.backend,self.hwnd,rescan=True)
            self.failed.add(key)
        except (ValueError, OSError, LookupError, TypeError) as exc:
            logger.info("Draft field unavailable (%s)", type(exc).__name__)
            self.failed.add(key)

    async def apply(self, initial):
        pending = set(self.params)
        before = self.resolve(initial)
        observed = False
        while pending:
            nodes = self.scan()
            mapping = self.resolve(nodes)
            choices = [k for k in mapping if k in pending and desktop_choices.is_choice(mapping[k])]
            if choices:
                key = min(choices,key=lambda k: (mapping[k].kind!="check",mapping[k].kind!="radio",self.rank(k)))
            else:
                added = mapping.keys()-before.keys()
                if added and self.choices.journal and not observed:
                    observed=True
                    await self.observe_change(nodes, mapping, added)
                    pending.difference_update(self.deferred)
                    continue
                key = min((k for k in mapping if k in pending),key=self.rank,default=None)
                if key is None:
                    break
            # Each field can be attempted at most once in this user request.
            pending.remove(key)
            self.order.append(self.refs[key])
            self.attempt(key,mapping[key],nodes)

    async def observe_change(self, nodes, mapping, added):
        delta = dict(kind="dependent_inputs",added=len(added),removed=0,changed=1,
                     inputs=len(added),passive=0,safe=True)
        self.agent.deltas.append(delta)
        team = getattr(self.agent, "team", None)
        if not team or not team.started or self.failed:
            return
        self.choices.bindings = mapping

        def inspect():
            progress = self.choices.progress(self.scan())
            return dict(progress,scope_verified=True,submit_attempted=False) if progress else None

        try:
            if inspect():
                from .desktop_recovery import Observation
                team.facts["field_map"]=Observation.field_map_for(self.agent,nodes,self.params)
                if not await team.transition(delta,inspect):
                    # Never restart a draft. A confirmed hold applies to newly revealed items only.
                    if (team.role_results.get("runner",{}).get("proposed_action")=="hold"
                            or not team.facts.get("progress",{}).get("scope_verified")):
                        self.deferred.update(added)
                        await team.note("runner","deferred_inputs",
                            f"联动复核尚有疑点，保留 {len(added)} 个新增项，继续核对其余独立项。",ok=False)
        except desktop_target.WindowRefused:
            desktop_target.guard(self.agent.backend,self.hwnd,rescan=True)
        except Exception as exc:
            logger.warning("Draft transition observation failed (%s)",type(exc).__name__)

    def observe(self, nodes):
        mapping = self.resolve(nodes)
        rows = []
        for key in self.params:
            b = mapping.get(key)
            now = None
            if b and key in self.before:
                try:
                    now = self.value(b,nodes)
                except (ValueError, OSError, LookupError, TypeError, desktop_target.WindowRefused):
                    now = None  # Keep the outcome unknown when the control cannot be read.
            attempted = key in self.tried
            match = bool(b and key not in self.failed and now is not None and now == self.target(key,b))
            changed = now != self.before.get(key) if now is not None else None
            row = dict(field=key,attempted=attempted,changed=changed,
                       verified=(match if now is not None else None) if attempted else None)
            if match and not attempted and changed is False:
                row["unchanged_verified"] = True
            rows.append(row)
        return rows


async def fill(agent, *, execution, profile, registered, hwnd, title, params, reference,
               preview, steps, started, discovery_ms, count, controls):
    from .desktop_auto_agent import AutoDesktopRunResult, _grid_plan, _read_uia_values, _write_gate
    lease = desktop_target.active.get()
    page = desktop_tabs.current_page(hwnd) if any(desktop_tabs._is_tab(n.class_name) for n in controls) else ""
    values, skipped = inputs_on_page(params,page)
    business = desktop_id(values,reference,profile.profile_id)
    result = AutoDesktopRunResult(
        run_id=execution.run_id,status="DRY_RUN" if preview else "INPUT_UNVERIFIED",
        profile_id=profile.profile_id,window_title=title,business_id=business,
        discovery_ms=discovery_ms,total_ms=0,controls_discovered=count,
        menus_discovered=len(profile.menu_commands),tier_used="Desktop_Draft",
        active_page=page or "",step_timeline=steps,discovered_profile=profile.model_dump())

    def guard():
        desktop_target.guard(agent.backend, hwnd, rescan=True)
        if page and desktop_tabs.current_page(hwnd)!=page:
            raise desktop_target.WindowRefused("WINDOW_CHANGED","当前页已切换，不能继续写入原页。")

    def scan():
        guard()
        return agent._inspect_controls_for_hwnd(hwnd)[0]

    from .desktop_named_inputs import NamedDraft, input_specs
    named_specs=input_specs(registered,values)
    if getattr(agent,"cua_request",None) is not None:
        if named_specs:
            raise desktop_target.WindowRefused("INPUT_UNVERIFIED","命名文字框可直接填写，请留空操作目标并选择仅填写。")
        try:
            from .desktop_cua_plan import run_draft
        except (ImportError,SyntaxError) as exc:
            logger.error("CUA planner load failed (%s, line %s)",type(exc).__name__,getattr(exc,"lineno",None))
            raise desktop_target.WindowRefused("INPUT_UNVERIFIED",
                "CUA 规划模块加载失败，本次没有点击或输入。请核对工作台版本。") from None
        return await run_draft(agent,execution,profile,registered,lease,params,values,skipped,guard,scan,
                               preview,result,started)

    named=NamedDraft(agent,registered,lease,execution,values,named_specs,steps)
    if named_specs:
        if agent._check_numeric_high_risk(values):
            raise desktop_target.WindowRefused("INPUT_UNVERIFIED","视觉输入资料需要风险核对，请使用原审批流程。")
        values={key:v for key,v in values.items() if key not in named_specs}
    grid = desktop_grid.plan(hwnd, agent.backend, controls, values, "", check_write=agent.check_write,
                             draft=True)
    if grid and grid.native:
        _grid_plan.set(grid)
        cells = {name for name,_ in grid.cells.values()}
        values = {k:v for k,v in values.items() if k not in cells}
        controls = grid.filter_controls(controls)
    if values or not named_specs:
        await advise(agent,profile,controls,values,lease,scan,preview,page,steps)
    nodes = scan()
    try:
        aliases = repair_keys(agent,nodes,values)
    except (ValueError, LookupError, TypeError, OSError, desktop_target.WindowRefused):
        aliases = {}
    plan_aliases=getattr(getattr(agent,"team",None),"alias_plan",None)
    if plan_aliases is not None:
        aliases={k:v for k,v in aliases.items() if plan_aliases.get(k)==v}
    if aliases:
        values = {aliases.get(k,k):v for k,v in values.items()}
        origin="模型建议经原生复查" if getattr(getattr(agent,"team",None),"rebound",False) else "本机标签规范化"
        steps.append(dict(step="agent_evidence",action="draft_binding",status="verified",
                          detail=f"{origin}，实际采用 {len(aliases)} 个唯一映射，原始值保持不变。"))
    draft = Draft(agent,hwnd,scan,values)
    mapping = draft.resolve(nodes)
    # A custom alias may only reveal its amount semantics after field binding.
    risk = agent._check_numeric_high_risk(fields.policy_values(mapping, values))
    if risk:
        raise desktop_target.WindowRefused("INPUT_UNVERIFIED", risk + "请按原字段名称重新预检并提交审批。")
    named.prepare(mapping)
    team=getattr(agent,"team",None)
    if team and team.priority:
        await team.note("runner","draft_priority","执行蜂拟定优先顺序 "+" → ".join(team.priority)+
                        "。本机先核实选择联动，预检不写入。")
    missing = [k for k in values if k not in mapping] + skipped
    missing.extend(k for k in named_specs if k not in named.ready)
    steps.append(dict(step="route", status="selected", write="Windows", review="fields"))
    if preview:
        result.suggestions = missing
        count_ready = len(mapping) + len(named.ready) + (len(grid.cells) if grid and not grid.blocked else 0)
        if named.pending:
            result.message=(f"仅预检，已核实 {count_ready-len(named.pending)} 个输入目标，"
                            f"另有 {len(named.pending)} 个登记区域画面一致，待验证焦点。"
                            "实际执行时先单击原区域，确认编辑器或文字光标后才会输入。本次未点击、未写入。")
        else:
            result.message = f"仅预检，当前可定位 {count_ready} 个字段。未写入、未提交。"
        replacements=[k for k in named.ready if named.diagnostics[k].get("replace_existing")]
        if replacements:
            result.message += " 实际执行时将覆盖以下文字框的原文："+"、".join(replacements)+"。"
        if missing and not named.errors:
            result.message += "未定位项会在填写时重新查找，不影响其他字段。"
        if named.errors:
            result.message+=" "+" ".join(named.errors)
            if not count_ready:
                result.status="INPUT_UNVERIFIED"
        if named.errors:
            result.suggestions=named.errors+[k for k in missing if k not in named_specs]
        steps.append(dict(step="preview",status="skipped",detail=result.message))
        result.total_ms = round((time.perf_counter()-started)*1000,2)
        return result

    # A register baseline is optional, never a prerequisite for editing.
    plan = None
    if lease and registered and mapping and not (grid or page or missing or named_specs):
        try:
            plan = desktop_register.candidate(lease,registered,mapping,values)
            if plan:
                form = desktop_form.Form(agent,hwnd,nodes,profile.menu_commands,None,_read_uia_values)
                form.project(mapping,values,None)
                form.review_profile = registered
                form.review_plan = plan
                desktop_form.active.set(form)
        except Exception as exc:
            logger.debug("Draft has no independent baseline (%s)",type(exc).__name__)
            plan = None

    # Domain-specific identity: drafts never own or supersede an EXECUTE reservation.
    key = intent.draft_identity(profile.profile_id,execution.action_id)
    digest = intent.digest([key,hwnd,page,params,named.approval] if named_specs else [key,hwnd,page,params])
    # Use the existing native writer capability; only the storage key distinguishes a draft.
    if execution.claim(key,"CREATE",digest):
        raise desktop_target.WindowRefused("INPUT_UNVERIFIED","本次草稿操作编号冲突，未派发。")
    execution.current.authorize({"draft":digest},execution.deadline)
    _write_gate.set(WriteGate(execution.current,guard))

    stopped = ""
    grid_rows = []
    try:
        if grid and grid.native and grid.cells and not grid.blocked:
            grid.apply()
            grid_rows = list(grid.observations())
        await draft.apply(nodes)
        if named_specs:
            await named.apply()
        if plan and draft.tried and hasattr(agent.backend,"focus_editor"):
            cid = next(iter(plan["ids"]),None)
            if cid and any(int(b.node.control_id)==cid for b in draft.resolve(scan()).values()
                           if b.node.control_id.isdecimal()):
                agent.check_write()
                agent.backend.focus_editor(hwnd,cid)
        if grid and grid_rows:
            grid.verify()
            grid_rows = list(grid.observations())
        final = scan()
    except (desktop_target.WindowRefused,OSError,ValueError) as exc:
        stopped = exc.status if isinstance(exc,desktop_target.WindowRefused) else "INPUT_UNVERIFIED"
        final = []
    if team and draft.order:
        await team.note("runner","draft_order","现场实际检查顺序 "+" → ".join(draft.order)+
                        "。原值相符的字段只读回，不重复填写。")
    rows = draft.observe(final) + grid_rows + named.observe()
    rows.extend(dict(field=k,attempted=False,changed=None,verified=None) for k in skipped)
    if grid and grid.native:
        keys = {r["field"] for r in grid_rows}
        rows.extend(dict(field=k,attempted=False,changed=None,verified=None)
                    for k,_ in grid.cells.values() if k not in keys)
    result.field_observations = rows
    result.readback_verified = {r["field"]: r["verified"] is True or r.get("unchanged_verified") is True
                                for r in rows}
    failed = [k for k,ok in result.readback_verified.items() if not ok]
    verified = sum(result.readback_verified.values())
    result.fields_updated = {k:str(v) for k,v in {**values,**named.values}.items() if result.readback_verified.get(k)}
    if grid:
        result.fields_updated.update({k:v for k,v in grid.cells.values() if result.readback_verified.get(k)})
    result.suggestions = failed
    complete = bool(rows and not stopped and not failed and verified==len(params))
    result.status = stopped or ("FILLED_ONLY" if complete else "INPUT_UNVERIFIED")
    result.message = f"仅填写，{verified}/{len(params)} 项回读一致，未点击保存或提交。"
    if stopped:
        result.message += "窗口或控件已不可用，请检查已有输入。"
    if failed:
        result.message += "未完成："+"、".join(failed)
        if named.errors:
            result.message+=" "+" ".join(named.errors)
            result.suggestions=named.errors+[k for k in failed if k not in named_specs]
    if not params:
        result.message = "没有提供可填写的字段，未操作目标。"
    refs = {"draft":True,"business_id":business}
    if named_specs:
        refs["visual_inputs"]=list(named.items[k]["id"] for k in named_specs)
    if plan and complete and draft.tried:
        # Reuse the existing two-phase manual reconciliation only when it is provable.
        result.status = "UNVERIFIED"
        refs["fill_review"]=plan
    steps.append(dict(step="fill_fields",status="ok" if complete else "incomplete",
                      fields=list(result.fields_updated),verified=dict(result.readback_verified)))
    bundle = agent.audit_ledger.seal(AuditBundle(
        run_id=execution.run_id,idempotency_key="DSK-"+execution.run_id,
        tool_name="desktop.auto."+profile.profile_id,tier_used=result.tier_used,twin_verified=False,
        evidence_v2={**evidence(execution.run_id,profile.profile_id,result.status,
                     level="DESKTOP_READBACK" if complete else "NONE",app_type="desktop",refs=refs),
                     "action_id":execution.action_id},
        outcome=result.status,reconciliation_rate=None,approver_signature="draft_only"))
    result.audit = projection(bundle)
    result.audit_sha256 = bundle.bundle_sha256
    steps.append(dict(step="audit_complete" if bundle.bundle_sha256 else "audit_pending",
                      status="ok" if bundle.bundle_sha256 else "pending"))
    result.total_ms=round((time.perf_counter()-started)*1000,2)
    return result


def desktop_id(values, reference, profile):
    from .desktop_outcome import business_id
    explicit = reference.strip() if isinstance(reference,str) else ""
    return (business_id(values).strip() or explicit
            or "AUTO-"+intent.digest([profile.casefold(),sorted(values.items())])[:24].upper())
