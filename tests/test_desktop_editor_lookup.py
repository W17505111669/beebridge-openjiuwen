"""UIA containers, user-named editors and preflight/focus separation. No real mouse or keys."""
from types import SimpleNamespace as NS
from threading import Event

import pytest

from packages.openjiuwen_legacy_mcp import desktop_editor_lookup as lookup
from packages.openjiuwen_legacy_mcp import desktop_named_inputs as named
from packages.openjiuwen_legacy_mcp import desktop_help
from packages.openjiuwen_legacy_mcp.desktop_cua_targets import Halt
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused


BOX=(200,400,500,80)
POINT=(450,440)
ROOT=NS(hwnd=11,pid=22)
AUTO=NS(PatternId=NS(ValuePattern=1,TextPattern=2))


def element(kind,rect,rid,**changes):
    left_px,t,w,h=rect
    fields=dict(ControlTypeName=kind,ProcessId=22,NativeWindowHandle=11,
                IsEnabled=True,IsOffscreen=False,IsPassword=False,IsKeyboardFocusable=True,
                AutomationId="item",Name="Note",GetRuntimeId=lambda:[rid],
                GetPattern=lambda _:NS(IsReadOnly=False),
                BoundingRectangle=NS(left=left_px,top=t,right=left_px+w,bottom=t+h))
    return NS(**(fields|changes))


def fetch(monkeypatch,controls,diagnostic):
    monkeypatch.setattr(lookup,"_nodes",lambda *_:((c,"tree") for c in controls))
    return lookup.find(AUTO,ROOT,POINT,BOX,44,diagnostic=diagnostic)


def test_enclosing_document_is_not_a_write_target(monkeypatch):
    large=element("DocumentControl",(0,0,1400,900),1)
    stats={}
    with pytest.raises(lookup.NoEditor,match="外层文档"):
        fetch(monkeypatch,[large],stats)
    assert stats["containers"]==1 and stats["editors"]==0


def test_small_edit_inside_padded_region_beats_document_in_either_order(monkeypatch):
    large=element("DocumentControl",(0,0,1400,900),1)
    line=element("EditControl",(220,430,380,16),2)
    for tree in ([large,line],[line,large],[line,line,large]):
        stats={}
        assert fetch(monkeypatch,tree,stats) is line
        assert stats["editors"]==1 and stats["overlap"]<.20


@pytest.mark.parametrize("bad",[
    {"IsPassword":True},{"IsEnabled":False},{"IsKeyboardFocusable":False},
    {"ProcessId":99},{"GetPattern":lambda _:NS(IsReadOnly=True)},
    {"ControlTypeName":"ButtonControl"},
])
def test_untrusted_target_does_not_qualify_for_focus_fallback(monkeypatch,bad):
    ctrl=element("EditControl",BOX,12,**bad)
    with pytest.raises(Halt) as ex:
        fetch(monkeypatch,[ctrl],{})
    assert not isinstance(ex.value,lookup.NoEditor)


def test_two_matching_inputs_are_ambiguous(monkeypatch):
    with pytest.raises(Halt,match="多个候选"):
        fetch(monkeypatch,[element("EditControl",BOX,k) for k in (12,13)],{})


@pytest.mark.parametrize("source,parent,related,accepted,reason",[
    ("tree",44,True,True,"renderer_host"),
    ("host_tree",0,True,True,"renderer_tree"),
    ("point",0,True,False,"ancestry_incomplete"),
    ("host_tree",88,True,False,"different_window"),
    ("host_tree",44,False,False,"unrelated_process"),
])
def test_renderer_must_belong_to_both_process_and_window(monkeypatch,source,parent,related,accepted,reason):
    backend=NS(window_process_id=lambda h:22 if h==44 else 0,
               writable_child=lambda root,child:(root,child)==(11,44))
    lease=NS(hwnd=11,pid=22,backend=backend)
    host=NS(NativeWindowHandle=parent,ProcessId=22,GetParentControl=lambda:None)
    editor=element("EditControl",BOX,7,ProcessId=99,NativeWindowHandle=0,GetParentControl=lambda:host)
    monkeypatch.setattr(lookup.probe,"_renderer_process",lambda pid,root:related and (pid,root)==(99,22))
    monkeypatch.setattr(lookup,"_nodes",lambda *_:iter([(editor,source)]))
    stats={}
    if accepted:
        assert lookup.find(AUTO,lease,POINT,BOX,44,diagnostic=stats) is editor
    else:
        with pytest.raises(Halt) as exc:
            lookup.find(AUTO,lease,POINT,BOX,44,diagnostic=stats)
        assert not isinstance(exc.value,lookup.NoEditor)
        assert desktop_help.reason_code(str(exc.value))=="VISUAL_OWNER"
    assert stats["ownership_checks"]==[dict(source=source,same_pid=False,route=reason,accepted=accepted)]


def pending(monkeypatch):
    reg=NS(window_binding="bound",high_risk_threshold_field="",controls=[])
    draft=object.__new__(named.NamedDraft)
    draft.items={"field":dict(box=(.2,.3,.4,.1),region="V04",custom_editor=True,button="left")}
    draft.values={"field":"sample"}
    draft.registered=reg
    draft.runtime=None
    draft.agent=NS(_check_numeric_high_risk=lambda _:None,backend=None,check_write=lambda:None)
    draft.rows,draft.diagnostics,draft.ready,draft.readers={},{},{},{}
    draft.pending,draft.errors,draft.steps=[],[],[]
    draft.check=lambda:None
    draft.lease=NS(pid=22,hwnd=11,title="bound",backend=NS(_user32=NS(GetForegroundWindow=lambda:11)))
    current=((0,0,1400,900),POINT,(31,42,"Renderer",73))
    draft.used=set()
    monkeypatch.setattr(named.desktop_session,"application",lambda *_:None)
    monkeypatch.setattr(named,"_current",lambda *_:current)
    monkeypatch.setattr(named,"_anchor",lambda *_:current[0])
    def no_editor(*_):
        raise lookup.NoEditor("只识别到外层文档。")
    def no_caret(*_):
        raise Halt("未确认区域内的文字光标。")
    monkeypatch.setattr(named,"_target",no_editor)
    monkeypatch.setattr(named,"_caret",no_caret)
    return draft


@pytest.mark.asyncio
async def test_preflight_no_click_and_no_text_if_focus_not_proven(monkeypatch):
    draft=pending(monkeypatch)
    effects=[]
    draft.lease.backend._post_message=lambda hwnd,op,*args:effects.append(op) or True
    async def sdk(_lease,_rect,op,_point,text,effect):
        assert op=="click" and text is None
        effect(Event())
    monkeypatch.setattr(named.sdk,"checked_input",sdk)
    draft.prepare({})
    assert draft.pending==["field"] and not effects and not draft.rows["field"]["attempted"]
    await draft.apply()
    assert effects==[0x201,0x202]
    assert not draft.rows["field"]["attempted"] and draft.errors


@pytest.mark.asyncio
@pytest.mark.parametrize("prior,after_click,operations,ok",[
    ("","",["click","type_text"],True),
    ("sample","sample",[],True),
    ("other text","other text",["click","type_text"],True),
    ("placeholder","",["click","type_text"],True),
    ("original","new edit during execution",["click"],False),
])
async def test_readable_field_click_is_execution_only_and_never_replays(monkeypatch,prior,after_click,operations,ok):
    draft=pending(monkeypatch)
    draft.items["field"].update(focus_on_execute=True)
    draft.items["field"].pop("button")
    target=named.targets.Target("field","V04","V04","field",(0,0,1400,900),BOX,"UIA",31)
    events=[]
    mouse=[]
    def access(lease,t,op="read",value=None,closed=None,*,expected_text="",on_write=None):
        assert t.identity in ("","stable")
        if op=="read":
            current=after_click if mouse else prior
            return "stable",("sample" if "type_text" in events else current),mouse==[0x201,0x202]
        assert op=="type_text" and value=="sample" and mouse==[0x201,0x202]
        assert expected_text==after_click and not closed.is_set()
        on_write()
    async def dispatch(lease,rect,op,point,text,effect):
        assert point==POINT and rect==target.rect
        effect(Event())
        events.append(op)
    draft.lease.backend._post_message=lambda hwnd,op,*args:mouse.append(op) or True
    monkeypatch.setattr(named,"_access",access)
    monkeypatch.setattr(named,"_target",lambda *_:target)
    monkeypatch.setattr(named.sdk,"checked_input",dispatch)
    draft.prepare({})
    assert not events and not mouse and not draft.used
    assert draft.diagnostics["field"]["replace_existing"] is bool(prior and prior!="sample")
    if prior and prior!="sample":
        assert prior not in str(draft.steps) and "替换" in draft.steps[0]["detail"]
    await draft.apply()
    row=draft.observe()[0]
    assert events==operations and mouse==([0x201,0x202] if operations else [])
    assert row["attempted"] is ("type_text" in operations)
    assert bool(row["verified"] or row.get("unchanged_verified")) is ok
    if "type_text" in operations:
        assert [s["action"] for s in draft.steps]==["plan","click","focus","type_text","verify"]
        assert row["changed"] is True
    elif not ok:
        assert desktop_help.reason_code(draft.errors[0])=="VISUAL_CHANGED"
        assert "type_text" not in events


@pytest.mark.parametrize("selected",["original","orig","",None])
def test_full_document_selection_is_required_to_replace_rich_text(selected):
    events=[]
    document=NS(GetText=lambda n:"original",Select=lambda:events.append("select") or True)
    pattern=NS(DocumentRange=document,
               GetSelection=lambda:[] if selected is None else [NS(GetText=lambda n:selected)])
    if selected=="original":
        named._select_existing_text(pattern,"original")
    else:
        with pytest.raises(Halt,match="全部原文"):
            named._select_existing_text(pattern,"original")
    assert events==["select"]


def test_ui_automation_replaces_once_and_rejects_stale_original(monkeypatch):
    from contextlib import nullcontext
    from dataclasses import replace
    backend=NS(_window_rect=lambda hwnd:(0,0,1400,900))
    lease=NS(hwnd=11,pid=22,check=lambda *a,**k:None,backend=backend)
    target=named.targets.Target("field","V04","V04","field",backend._window_rect(11),BOX,"UIA",31)
    events=[]
    def set_value(value):
        events.append(value)
        pattern.Value=value
    pattern=NS(Value="prior",IsReadOnly=False,SetValue=set_value)
    ctrl=element("EditControl",BOX,12,HasKeyboardFocus=True,GetPattern=lambda _:pattern)
    auto=NS(UIAutomationInitializerInThread=nullcontext,PatternId=AUTO.PatternId)
    monkeypatch.setattr(named.desktop_uia,"auto",auto)
    monkeypatch.setattr(named,"find_editor",lambda *a,**k:ctrl)
    monkeypatch.setattr(named.probe,"editor_scope",lambda *a,**k:(True,"window"))
    identity,prior,focused=named._access(lease,target)
    assert prior=="prior" and focused and not events
    bound=replace(target,identity=identity)
    named._access(lease,bound,"type_text","new",Event(),expected_text=prior)
    assert named._access(lease,bound)[1]=="new" and events==["new"]
    with pytest.raises(Halt,match="原文发生变化"):
        named._access(lease,bound,"type_text","stale",Event(),expected_text=prior)
    with pytest.raises(Halt):
        named.targets.access(lease,bound,"type_text","unauthorized",Event(),expected_text="new")
    assert events==["new"]


def test_anchor_change_blocks_focus(monkeypatch):
    draft=pending(monkeypatch)
    def changed(*_):
        raise WindowRefused("WINDOW_CHANGED","视觉输入位置的内容已变化")
    monkeypatch.setattr(named,"_anchor",changed)
    draft.prepare({})
    assert draft.errors and not draft.ready


def test_legacy_binding_error_is_not_generic_coverage():
    reason=desktop_help.reason_code("对话框 · 控件位置与登记的视觉输入框不一致。")
    assert reason=="VISUAL_EDITOR"
    assert desktop_help.reason_code("另有 1 个登记区域画面一致，待验证焦点。")=="VISUAL_FOCUS"
