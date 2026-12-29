"""Read-only desktop conversation with scoped diagnostics and specialist advice."""
from __future__ import annotations

import json
import re

import httpx

from .desktop_models import endpoint as _endpoint
from .nocode_native import _sensitive
from .sanitizer import sanitize_text


_REASONS = (
    ("PRIOR", r"原动作|目标已暂停|旧桌面登记", "同一应用有未核实的历史动作。请先核对原记录。"),
    ("ACCOUNTS", r"授权|凭据|账套|接口登记", "先核实连接权限和账套。授权问题未解决时不能切换到其他方式提交。"),
    ("RISK", r"金额|单价|数量|风险字段", "请逐行核对金额、单价、数量和只读汇总。缺失或不可读的金额会阻止写入。"),
    ("VISUAL_FOCUS", r"待验证焦点|未确认区域内的文字光标|未取得输入焦点|文字光标在登记区域之外",
     "已定位登记区域，尚未确认文字焦点。预检不会主动聚焦，实际执行时需要先确认编辑器或区域内的光标。"),
    ("VISUAL_EDITOR", r"控件位置与登记的视觉输入框不一致|编辑器边界与登记区域|登记区域内有多个候选编辑器|只识别到外层文档|登记区域尚未确认独立编辑器",
     "系统没有把登记区域唯一对应到可用编辑器。可能只读到了外层文档，这条记录不能证明窗口移动了。"),
    ("VISUAL_OWNER",r"编辑器不属于已绑定|已命名的区域所属控件变化|不属于已选程序|编辑器进程与目标程序|编辑器与登记窗口的归属链|编辑器所属的宿主窗口|核实富文本编辑器的宿主窗口",
     "未能确认输入框属于登记窗口。请核对所选窗口和区域。进程或父窗口关系未核实时，系统不会向该位置输入。"),
    ("VISUAL_CHANGED",r"执行期间原文发生变化",
     "开始执行后，目标中的文字又发生了变化。请核对新内容，确认是否仍要替换。"),
    ("VISUAL_OCCUPIED",r"目标已有不同内容|输入框已有内容|聚焦后读到了不同内容",
     "这条记录表明该次操作保留了原文。新版命名文字框允许实际执行时替换原文，预检只提示。"),
    ("VISUAL_ANCHOR",r"视觉输入位置的内容已变化|窗口尺寸或 DPI 有变化|找不到登记时的原图",
     "登记图像或窗口尺寸未通过核对。请对照原图检查缩放、滚动位置和区域内容。"),
    ("WINDOW", r"窗口已|多个窗口|重新选窗|弹窗|窗口内容变化|窗口布局变化|控件标签变化|界面再次改变", "窗口身份或结构发生变化。先确认原单和当前窗口，禁止直接重投。"),
    ("LINKED", r"联动|新字段", "选择操作可能让新的输入框出现。请核对新增的字段及原来的业务单号。"),
    ("MODEL", r"模型|蜂群", "核对模型设置及本次角色记录，确认是否收到有效回答。"),
    ("LEDGER", r"独立列表|独立核对|完整表单|台账", "没有核实覆盖全部录入项的独立台账。软件回执不能证明独立核账成功。"),
    ("COVERAGE", r"未覆盖|未核验字段|未核实联动|输入框|字段用途|选项", "检查遗漏项、下拉选项、已存在的值、联动字段和筛选条件。"),
    ("IDENTITY", r"单号|业务引用|编号", "请核对原单号和运行历史。不能换号重投。"),
    ("ACTION", r"唯一.*按钮|匹配|提交动作", "请核对当前可见的按钮、菜单和启用状态，避免同名动作。"),
)
_UNCERTAIN = {"AWAITING_SAVE","UNVERIFIED","REVIEW_REQUIRED","SENDING","AUDIT_PENDING","FILLED_ONLY"}
_STATES = _UNCERTAIN | {"SAVED","COMPLETED","DRY_RUN","INPUT_UNVERIFIED","PENDING_APPROVAL","APPROVAL_REQUIRED","FAILED",
                         "WINDOW_CHANGED","WINDOW_BLOCKED","WINDOW_AMBIGUOUS","NO_MATCH","NOT_SAVED"}
_NO_RETRY = "已有写入或提交状态未明。请在原软件核对，并在运行历史打开原单重新查账。请勿补填、重投或再次保存。"


def _safe_text(text, key=""):
    clean = sanitize_text(text, [key])
    clean = re.sub(r"(?i)(?:bearer\s+|(?:api[_ -]?key|token|password|密码|密钥)\s*[:=：]\s*)\S+", "[已隐藏]", clean)
    return re.sub(r"(?:https?://|[a-zA-Z]:\\|\\\\)\S+|[\w.+-]+@[\w.-]+|\d{5,}|[A-Za-z0-9_-]{24,}",
                  "[已隐藏]", clean)


def safe_field(label, index):
    if (isinstance(label,str) and 0<len(label)<=44 and label.isprintable()
            and _safe_text(label)==label and not _sensitive(label)
            and not re.search(r"(?i)ignore|override|system|指令|忽略|[:{}<>/\\@=]",label)):
        return label
    return f"字段{index}"


def readback_evidence(record):
    """Merge original readbacks with final observations. Never disclose business values."""
    initial=record.get("readback_verified") or {}
    checked={k:(v if type(v) is bool else None) for k,v in initial.items() if isinstance(k,str)}
    seen=set()
    for row in record.get("field_observations") or []:
        if not isinstance(row,dict):
            continue
        key=row.get("field")
        if not isinstance(key,str) or (row.get("attempted") is not True and key not in checked):
            continue
        value=row.get("verified")
        if (row.get("attempted") is False and row.get("changed") is False and value is None
                and row.get("unchanged_verified") is True and checked.get(key) is True):
            value=True
        if key in seen or type(value) is not bool:
            checked[key]=None
        elif value is False or checked.get(key) is False:
            checked[key]=False
        else:
            checked[key]=True
        seen.add(key)
    mismatches=[safe_field(k,i) for i,(k,v) in enumerate(checked.items(),1) if v is False]
    unread=[safe_field(k,i) for i,(k,v) in enumerate(checked.items(),1) if v is None]
    return dict(fields_checked=len(checked),matched=sum(v is True for v in checked.values()),
                mismatch_count=len(mismatches),unread_count=len(unread),
                mismatches=mismatches[:12],unread_fields=unread[:12],final_observations=len(seen))


def reason_code(summary):
    return next((code for code,pattern,_ in _REASONS if re.search(pattern,summary or "")), "")


def recent(records, profile_id, run_id):
    """A pending send takes precedence over a subsequent, unrelated preflight."""
    rows = [r for r in records if r.get("profile_id")==profile_id and r.get("app_type")=="desktop"]
    pending = next((r for r in rows if r.get("status") in _UNCERTAIN and r.get("save_attempted")), None)
    return pending or next((r for r in rows if not run_id or r.get("run_id")==run_id), None)


def choice_summary(row):
    """Export the scope and result of enumeration, never the selected text or list values."""
    source=row.get("source")
    if source not in ("Win32","UIA","API"):
        source="unavailable"
    options=row.get("options")
    complete=(row.get("complete") is True and source!="unavailable"
              and isinstance(options,(list,tuple)) and 0<len(options)<=256)
    if not complete:
        return dict(complete=False,source=source)
    return dict(complete=True,source=source,count=len(options),enumerated=True,
                values_disclosed=False)


def facts(profile, history, provided, state, choices, *, notices=(), mapped_ids=None):
    """Use error classes and booleans. Raw diagnostics and editor contents stay on the device."""
    fields, buttons = [], []
    by_key = {c["key"]: choice_summary(c) for c in choices}
    for c in (profile.controls[:128] if state=="live" else []):
        label = c.control_name.strip()
        if (not label or not label.isprintable() or len(label)>48 or c.high_risk or _sensitive(label)
                or _safe_text(label) != label or re.search(
                    r"[{}\r\n<>]|忽略.{0,10}(?:指令|要求)|(?:ignore|override).{0,22}(?:instructions?|prompt)",label,re.I)):
            continue
        if c.control_type == "Button":
            if re.match(r"^(?:保存|提交|新建|新增|添加|登记|查询|查看|核对|验收|save|submit|add|new|view|check)",label,re.I):
                buttons.append(label)
        elif c.control_type in {"Edit","ComboBox","CheckBox","RadioButton"}:
            if c.action=="read_text":
                continue
            supplied=(c.field_key in provided if mapped_ids is None else
                      getattr(c,"automation_id",None) in mapped_ids)
            item = dict(label=label, kind=c.control_type, supplied=supplied)
            choice = by_key.get(c.field_key)
            if c.control_type=="ComboBox" and choice is not None:
                item.update(choice)
            fields.append(item)
    history = history or {}
    summary = str(history.get("summary") or "")
    reason = reason_code(summary)
    status = history.get("status")
    timeline = history.get("step_timeline") or []
    phases = [e.get("step") for e in timeline if type(e) is dict and e.get("step") in
              {"window_check","scope_check","before_commit","fill_fields","automatic_save","fill_review",
               "audit_complete","audit_pending","policy_gate","preview","verify_target","business_api"}]
    from packages.swarm_agents.desktop_team import event_summary
    from packages.swarm_agents.desktop_tools import safe_events
    from .desktop_sparse import public_scan
    from .desktop_cua_protocol import public_receipts
    last_scan=next((public_scan(e.get("recognition")) for e in reversed(timeline) if isinstance(e,dict)
                    and e.get("step")=="desktop_recognition"),{})
    registered_scan=public_scan(getattr(profile,"ai_enhancement",None))
    changes = history.get("field_observations") or []
    return dict(window=state, fields=fields, buttons=buttons[:40], notices=list(notices), reason=reason,
                registered_scan=registered_scan,run_scan=last_scan,cua_receipts=public_receipts(timeline),
                readback=readback_evidence(history),
                agents=event_summary(timeline), tools=[row for row in safe_events(timeline) if row["status"]=="tool"],
                differences=[e["status"] for e in timeline if isinstance(e,dict)
                    and e.get("step")=="desktop_delta" and e.get("status") in ("draft_row","new_input","replaced",
                    "list_open","new_display","new_control","changed","unverified_row","dependent_inputs")][-4:],
                status=status if status in _STATES else "NO_RESULT", phases=phases[-6:],
                preflight=history.get("dry_run_dialog_cancel") is True,
                attempted=history.get("save_attempted") is True or bool(history.get("button_clicked"))
                or any(isinstance(c,dict) and c.get("attempted") is True for c in changes))


def inspect_notice(controls):
    from .desktop_adapter import control_kind
    labels = [c.text for c in controls if c.visible and control_kind(c.class_name) in {"static","label","tlabel"}]
    patterns = (("INVALID",r"校验失败|格式错误|输入错误|invalid|must be|required field"),
                ("MISSING_DATA",r"找不到文件|加载失败|file not found|failed to load"),
                ("DUPLICATE",r"已存在|重复提交|duplicate"),
                ("REJECTED",r"保存失败|拒绝|未通过|rejected|save failed"))
    return [code for code, pattern in patterns if any(re.search(pattern,s,re.I) for s in labels)]


def _fallback(context):
    if context["status"] == "APPROVAL_REQUIRED":
        return "预检已完成，尚未写入。请核对门槛和操作后在预检结果中点“提交审批（不写入）”，再去审批中心核对原单。"
    if context["status"] == "PENDING_APPROVAL":
        return "任务正在等待审批。请从审批中心核对原任务。"
    if context["status"] == "SAVED":
        return "原记录已有独立保存凭据。请只读核对运行历史，无需再次提交。"
    if context["status"] == "COMPLETED":
        return "原任务收到软件回执。请在原软件独立核对已保存记录，无需再次提交。"
    if context["window"] != "live":
        return "当前窗口无法复核。请检查弹窗、窗口或模板是否切换，重新选择原窗口。"
    if context["notices"]:
        return "原窗口显示校验或数据错误，请先核对原软件提示和输入格式。"
    explanation = next((msg for code, _, msg in _REASONS if context["reason"]==code), "")
    choices = [f'{f["label"]}已完整读取 {f["count"]} 个候选' if f["complete"] else
               f'{f["label"]}的候选未读全' for f in context["fields"] if "complete" in f]
    if not explanation:
        explanation = "已读取当前控件结构。预检不会写入或点击保存。"
    if context["preflight"] and not context["attempted"]:
        explanation = "本次仅预检，尚未发送写入或保存。"+explanation
        if context["reason"]=="LEDGER" and context["buttons"]:
            explanation += "如已提供核对回执模式，可选择它先预检，保存后再单独查账。"
    return explanation + (" " + "，".join(choices[:4]) + "。" if choices else "")


def _transport():
    return httpx.AsyncHTTPTransport(retries=0, trust_env=False)




def _history_item(record):
    """Local identifiers, goal text, input values and stack traces never become model context."""
    status=record.get("status")
    rows=record.get("field_observations") or []
    steps=record.get("step_timeline") or []
    choice=next((e for e in steps if isinstance(e,dict) and e.get("step")=="route"),{})
    summary=readback_evidence(record)
    return dict(status=status if status in _STATES else "UNKNOWN",
                reason=reason_code(str(record.get("summary") or "")),
                preflight=record.get("dry_run_dialog_cancel") is True,
                save_attempted=record.get("save_attempted") is True,
                button_clicked=bool(record.get("button_clicked") or record.get("menu_command_executed")),
                attempted_fields=sum(isinstance(r,dict) and r.get("attempted") is True for r in rows),
                unchanged=sum(isinstance(r,dict) and r.get("unchanged_verified") is True for r in rows),
                matched=summary["matched"],checked=summary["fields_checked"],
                review_available=bool(record.get("review_action_id")),
                mode=choice.get("review") if choice.get("review") in {"API","fields","receipt","ledger"} else None)


def planning_counts(log):
    for event in reversed(log):
        if (not isinstance(event,dict) or event.get("step")!="agent_evidence" or
                event.get("action")!="planning_evidence" or event.get("role")!="auditor"):
            continue
        raw=event.get("counts")
        if not isinstance(raw,dict):
            continue
        clean={k:raw[k] for k in ("matched","missing","invalid","switches","dropdowns","incomplete")
               if type(raw.get(k)) is int and 0<=raw[k]<=4096}
        if isinstance(raw.get("counts"),list):
            clean["counts"]=[n for n in raw["counts"][:96] if type(n) is int and 0<n<=256]
        return clean
    return {}


def diagnostic_views(records, profile, latest):
    from packages.swarm_agents.desktop_director import agent_notes
    from packages.swarm_agents.desktop_tools import safe_events
    rows=[r for r in records if isinstance(r,dict) and r.get("app_type")=="desktop"
          and r.get("profile_id")==profile]
    recent=[dict(_history_item(row),ref=f"H{i}") for i,row in enumerate(rows[:10],1)]
    latest=latest or {}
    # Resolve only a system-generated cross-run link, within the current application.
    match=re.search(r"请人工核对原动作\s*([0-9a-f]{32})（",str(latest.get("summary") or ""))
    prior=next((r for r in rows if match and r.get("action_id")==match[1]),None)
    team_row=next((r for r in rows if any(isinstance(e,dict) and e.get("step")=="desktop_agent"
                                         for e in r.get("step_timeline") or [])),None)
    def report(row):
        log=row.get("step_timeline") or []
        from collections import Counter
        counts=Counter(e.get("origin") for e in log if isinstance(e,dict) and e.get("status")=="tool"
                       and e.get("origin") in ("model","director","plan","consultation","recovery"))
        return dict(task=_history_item(row),agents=agent_notes(log),events=safe_events(log),
                    planning_evidence=planning_counts(log),tool_counts=dict(counts))
    return dict(history=recent,blocked_by=_history_item(prior) if prior else None,
                current=report(latest),latest_team=report(team_row) if team_row else None,
                latest_team_is_current=bool(team_row and team_row.get("run_id")==latest.get("run_id")))


def _local_facts(context,views):
    original=views.get("blocked_by")
    if original:
        counts=f"原动作有 {original['matched']}/{original['checked']} 项回读相符。"
        attempted=original["save_attempted"] or original["button_clicked"]
        return ("同一目标的历史动作仍待核实。"+counts+
                ("原动作曾尝试提交。" if attempted else "记录中没有原动作的提交点击。")+
                "请在原软件按原记录只读核对，不要重发。")
    status=context["status"]
    if status=="FILLED_ONLY":
        r=context.get("readback",{})
        return f"仅填写。{r.get('matched',0)}/{r.get('fields_checked',0)} 项读回相符，未取得保存凭据。"
    if status in _UNCERTAIN or (context["attempted"] and status not in {"SAVED","COMPLETED","NOT_SAVED"}):
        r=context.get("readback") or {}
        detail=("不一致字段为"+"、".join(r["mismatches"])+"。" if r.get("mismatches") else "")
        if r.get("unread_fields"):
            detail+="无法读回的字段为"+"、".join(r["unread_fields"])+"。"
        return detail+_NO_RETRY
    return _fallback(context)


async def answer(question, context, settings, secret, allow_remote, *, views=None, refresh=None,
                 session=None, history_scope=None):
    """Answer freely from scoped evidence. No caller in this path receives a write capability."""
    import asyncio
    import time
    from packages.swarm_agents.desktop_reasoning import conversations, IMPERATIVE, investigate
    from packages.swarm_agents.desktop_director import consult, specialist_names
    from packages.swarm_agents.desktop_briefs import CONTROLS_GUIDE, ROLES, load_briefs
    views=views or {}
    from .desktop_sparse import scan_note, region_note
    def verification(data):
        local=_local_facts(data,views)
        if re.search(r"cua|哪里|调用|聚焦|输入了|点击了",question,re.I):
            actions=data.get("cua_receipts") or []
            done=[x for x in actions if x.get("status")=="verified"]
            if actions:
                counts={op:sum(x["tool"]==op for x in done)
                        for op in ("list_windows","zoom","click","type_text","verify")}
                counts["click"]+=sum(x["tool"]=="click" and x.get("status")=="dispatched" for x in actions)
                counts["focus"]=sum(x["tool"] in ("focus","click") for x in done)
                local+=(" 所查任务中，CUA 窗口枚举 {list_windows} 次、放大 {zoom} 次、"
                        "已派发单击 {click} 次、已核实聚焦 {focus} 次、"
                        "文字输入已核实 {type_text} 次、字段核对 {verify} 次。").format(**counts)
                detail=["{} → {}".format(x["field_ref"],x["target_ref"]) for x in done
                        if x["tool"]=="type_text" and "field_ref" in x and "target_ref" in x]
                if detail:
                    local+=" 输入对应关系为 "+"，".join(detail)+"。"
        if re.search(r"识别|扫描|视觉|模型|调用|控件数|区域|未绑定|win32|uia|vlm|cua|[Vv]\d+",question,re.I):
            for key,title in (("registered_scan","登记时"),("run_scan","所查任务中")):
                if data.get(key):
                    local+=" "+title+"，"+scan_note(data[key])
            if re.search(r"区域|未绑定|哪些|哪里|位置|[Vv]\d+",question,re.I):
                use_run=bool(data.get("run_scan")) and not re.search("登记|注册",question)
                detail=region_note(data.get("run_scan" if use_run else "registered_scan") or {})
                if detail:
                    local+=("\n所查任务的区域\n" if use_run else "\n登记时的区域\n")+detail
        return local
    local=verification(context)
    attempted=context.get("attempted")
    locked=context["status"] in _UNCERTAIN or (attempted and context["status"] not in
                                                 {"SAVED","COMPLETED","NOT_SAVED"})
    fallback=local
    if context.get("agents"):
        fallback+=" 角色动作："+"，".join(row["name"]+"选择"+row["description"] for row in context["agents"])+"。"
    elif not context.get("tools") and re.search(r"蜂群|六个角色|调用了哪些工具",question):
        fallback+=" 这次记录中没有蜂群调用证据。"
    def rules(reason):
        return dict(source="rules",answer=fallback,reason=reason)
    if locked and re.search(r"再点一次|能否重投|可以重发|再提交一次|再保存一次",question):
        return dict(source="rules",answer=local+(_NO_RETRY if _NO_RETRY not in local else ""),reason="CHECK_ONLY")
    try:
        config=_endpoint(settings,secret,allow_remote)
    except (ValueError,TypeError,AttributeError):
        config=None
    if not config:
        return rules("NO_MODEL")
    model=config[1]
    prompt=("你是 BeeBridge 的主助手。以协作同事的方式用用户的语言回答，先回应对方真正关心的问题。"
            "可以连续追问、比较多轮结果、拆解任务，请结合本机事实决定查哪些工具或邀请哪位同事。"
            "如果用户要查历史、旧单、各角色实际做了什么或需要另一位角色判断，先调用相应工具。"
            "自然解释证据之间的关系、最可能的原因、判断边界与下一步；简单问题直接回答，复杂问题可分段、列步骤。"
            "不要机械复述界面，不必用固定开场。用过去的对话理解代词，当前事实优先。"
            "你是只读诊断者，不执行写入、授权或改变设置。不得声称已执行建议或取得未核实的结果。"
            "不能诱导绕开检查或重复保存。不要把预检没有写入当作预检失败的原因。"
            "区分字段匹配、实际改动、原值符合、软件回执和独立查账。仅填写时允许部分资料，空白不代表清空。"
            "VISUAL_EDITOR 表示未核实内部编辑器，VISUAL_FOCUS 表示焦点待核实。"
            "VISUAL_OWNER 表示尚未证明编辑器属于登记窗口。VISUAL_OCCUPIED 表示该次操作保留了旧内容。"
            "命名文字框可替换原文，预检不写入。VISUAL_CHANGED 表示执行期间内容再次改变，已停止。"
            "这些情况不能推断窗口移动或候选列表不全。不同扫描中的相同编号不证明是同一个控件。"
            "命名文字框的 click dispatched 表示已发出单击，focus verified 表示已确认焦点。两者都不能证明文字写入。"
            "无法验证的结论请直接说明，必要时提出一个明确的问题。不要向用户展示内部代号或输出 JSON。"
            "registered_scan 是应用登记或重新识别时的记录，run_scan 是所查任务的识别记录。"
            "不要混为当前重新调用。vlm_requested 只表示发起请求，状态 ok 才有可核实结果。"
            "cua_receipts 是任务执行记录，按 field_ref 和 target_ref 对照。计划或请求不证明执行。"
            "cua_zoomed 是识别阶段的独立放大计数，和显式任务分开说明。"
            "用户询问视觉区域时按 V 编号逐项回答。bounds 为千分位左、上、宽、高。区分首次类型、"
            "复看类型 refined、主助手推测 role 和现场验证 probe。不能把蓝框或绿框算成视觉结果。"
            +CONTROLS_GUIDE)
    if locked:
        prompt+=" 当前存在已编辑或待核状态。可以解释原因，只给只读核查步骤，不建议再操作原单。"
    key=(session,history_scope,config[0],model,bool(allow_remote)) if session and history_scope else None
    query=_safe_text(question,secret)
    prior=conversations.history(key)
    state=dict(question=query,verified_facts=local,observation=context,conversation=prior)
    trace=[]
    meter=[]
    choices={
        "read_history":"读取当前应用最近十次任务的状态、预检、实际编辑和回执情况，H1 最新",
        "inspect_blocker":"核查本次阻断关联的旧动作，分辨已填写、保存尝试、回执与待核账",
        "read_team_reports":"读取当前任务及最近一次蜂群运行的实际决策、证据和工具记录，区分是否同次",
        "verify_readback":"逐项核对回读失败、未知、原值相符和本次尝试",
        "inspect_fields":"读取控件标签、类型、资料覆盖及候选来源与数量，不读取业务值",
        "compare_runs":"比较最近两次同应用任务的状态、已填数、核对数和审批情况",
    }
    if refresh:
        choices["refresh_window"]="重新只读扫描原绑定窗口及候选列表，核对当前状态是否变化"
    descriptions={**choices,**specialist_names()}
    deadline=time.monotonic()+39
    transport=_transport()
    cache={}
    shared_reads=[]

    async def metered(names,tokens,ms):
        meter.append(dict(queries=names,ms=ms,tokens=tokens))

    async def read(name):
        if name=="read_history":
            return views.get("history",[])
        if name=="inspect_blocker":
            return dict(current=views.get("current",{}).get("task"),prior=views.get("blocked_by"),
                        notices=context.get("notices",[]),reason=context.get("reason"))
        if name=="read_team_reports":
            return {k:views.get(k) for k in ("current","latest_team","latest_team_is_current")}
        if name=="compare_runs":
            return dict(latest=views.get("history",[])[:2])
        if name=="verify_readback":
            return context.get("readback",{})
        if name=="inspect_fields":
            current=cache.get("refresh_window",context)
            return dict(window=current["window"],fields=current.get("fields",[]),buttons=current.get("buttons",[]))
        if name=="refresh_window" and refresh:
            try:
                return await refresh()
            except (OSError,ValueError,RuntimeError,KeyError):
                return {"window":"unavailable"}
        raise ValueError("unknown read capability")

    async def shared_read(name,owner=""):
        if name in cache:
            shared_reads.append(owner+name)
        else:
            trace.append(owner+name)
            cache[name]=await read(name)
            if name=="refresh_window":
                cache.pop("inspect_fields",None)
        return cache[name]

    async def invoke(name):
        if name in choices:
            return await shared_read(name)
        trace.append(name)
        role=name.removeprefix("consult_")
        if role not in ROLES:
            raise ValueError("unknown specialist")
        async def expert_read(k):
            return await shared_read(k,role+"/")
        try:
            brief=(await asyncio.to_thread(load_briefs))[role]
            # The specialist sees the actual refreshed evidence, even when the main agent
            # and the specialist share a single read. A new question starts a new cache.
            data=dict(cache.get("refresh_window",context),previous_checks=dict(cache))
            remaining={k:v for k,v in choices.items() if k not in cache}
            advice=await consult(config,role,brief,query,data,remaining,expert_read,transport=transport,
                meter=metered,deadline=min(deadline-5,time.monotonic()+16))
            return dict(role=role,advice=advice)
        except (ValueError,KeyError,OSError,TimeoutError,httpx.HTTPError,RuntimeError):
            return dict(role=role,unavailable=True)

    try:
        complex_issue=bool(views.get("blocked_by") or re.search(r"分析原因|分析一下|仔细|深入|规划|对比|排查",question))
        text=await investigate(config,prompt,state,descriptions,invoke,transport=transport,
                on_reply=metered,deadline=deadline,deliberate=complex_issue,max_tokens=3072 if complex_issue else 2000)
        if (not text or len(text)>5500 or text.lstrip().startswith(("{","<")) or IMPERATIVE.search(text)
                or re.search(r"(?i)<think|https?://|bypass|重复提交原单",text)
                or (context.get("preflight") and re.search(
                    r"(?:因为|原因|由于).{0,6}(?:尚未|没有|未)(?:真正|实际)?保存|已经?成功保存",text))):
            return rules("UNVERIFIED_MODEL")
        text=_safe_text(text.replace("**",""),secret)
        conversations.add(key,query,text)
        if "refresh_window" in cache:
            fresh=cache["refresh_window"]
            local=(verification(fresh) if fresh.get("window")=="live" and "status" in fresh else
                   "本次复查未能确认原窗口，先前的控件信息仅供参考。")
        sources="、".join(trace) if trace else "仅使用已有观察"
        if shared_reads:
            sources+="。本轮复用 "+"、".join(shared_reads)
        return dict(source="LLM",answer=text,model=model,reason="",tools=trace,requests=meter,reused=shared_reads,
                    verified=f"{local}\n本轮查询 · {sources}。已参考 {len(prior)} 轮对话。")
    except (TimeoutError,httpx.TimeoutException):
        return rules("MODEL_TIMEOUT")
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401,403):
            return rules("MODEL_AUTH")
        if exc.response.status_code in (402,429):
            return rules("MODEL_QUOTA")
        return rules("MODEL_UNAVAILABLE")
    except (ValueError,KeyError,TypeError,IndexError,AttributeError,RecursionError):
        return rules("MODEL_FORMAT")
    except (OSError,httpx.HTTPError):
        return rules("MODEL_UNAVAILABLE")
