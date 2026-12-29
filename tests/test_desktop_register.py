"""Offline test doubles for generic manual review via the normal desktop runner."""
from types import SimpleNamespace as NS

import pytest
from test_desktop_hold import agent as agent, desktop
from packages.openjiuwen_legacy_mcp import desktop_review as review
from packages.openjiuwen_legacy_mcp.desktop_fields import Binding


def test_baseline_orders_by_unique_normalized_header_and_blocks_ambiguity(monkeypatch):
    from packages.openjiuwen_legacy_mcp import desktop_register as reg
    view=review.Snapshot("process","grid",("MemberNumber","Name"),(),("",""),True)
    monkeypatch.setattr(reg,"observe",lambda *args:view)
    fields={"a":Binding("a",NS(control_id="9"),"Full Name"),"b":Binding("b",NS(control_id="7"),"Member Number")}
    plan=reg.baseline(None,None,fields,{"a":"Alice","b":"A0002"})
    assert plan==review.prepare(view,["A0002","Alice"],[7,9])
    for label in ("Project","Full Name","Name",""):
        with pytest.raises(review.Refused):
            reg.baseline(None,None,{**fields,"b":Binding("b",NS(control_id="7"),label)},{"a":"Alice","b":"A0002"})


@pytest.mark.parametrize("partial",[False,True])
async def test_agent_only_offers_action_for_complete_without_any_button(agent,monkeypatch,partial):
    from packages.openjiuwen_legacy_mcp import desktop_register as reg
    plan=review.prepare(review.Snapshot("same","one",("Vendor",),(),("",),True),["new"],[2])
    monkeypatch.setattr(reg,"baseline",lambda *args:plan)
    agent.standalone_steps=True
    agent.backend.vendor=""
    agent.backend.read_only=partial
    out=await agent.auto_run(profile_id="demo",title_regex="Demo",goal="",params={"Vendor":"new"})
    assert not agent.backend.saved
    if partial:
        assert out.status=="INPUT_UNVERIFIED" and not out.review_action_id
        return
    assert out.status=="AWAITING_SAVE" and out.review_action_id==out.action_id, (out.status,out.message)
    assert agent.backend.vendor=="new" and out.field_observations[0]["verified"]
    again=await agent.auto_run(profile_id="demo",title_regex="Demo",goal="",params={"Vendor":"new"})
    assert again.status=="REVIEW_REQUIRED" and again.review_action_id==out.action_id


def test_review_http_body_has_no_client_evidence_or_target():
    from apps.ops_console.backend import api  # load router registrations via the normal entry point
    from apps.ops_console.backend.routers.desktop import DesktopReviewRequest, router
    assert api.app and any(r.path == "/api/desktop/review" for r in router.routes)
    base=dict(action_id="e"*32,decision="check")
    assert DesktopReviewRequest(**base).token is None
    for change in (dict(decision="unlock"),dict(action_id="../"),dict(token="1"),dict(rows=[]),dict(pid=4)):
        with pytest.raises(ValueError):
            DesktopReviewRequest(**{**base,**change})


def test_bound_multiline_gets_real_edit_notification_and_normalized_crlf(monkeypatch):
    import ctypes
    from packages.openjiuwen_legacy_mcp import desktop_form
    from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode
    log=[]
    def send(handle,code,wparam,lparam):
        log.append((handle.value, code, ctypes.wstring_at(lparam)))
        return 1
    backend=NS(_send_message=send,focus_editor=lambda root,cid:log.append(("focus",root,cid)))
    mock=NS(check_write=lambda:log.append("guard"),backend=backend)
    node=DesktopControlNode("12","Edit","",(0,0,1,1),win_style=4)
    form=NS(review_plan={"ids":[12]},edit=lambda *args:log.append("edit"),original={"12":""})
    token=desktop_form.active.set(form)
    try:
        desktop.DesktopAutoAgent._set_node_text(mock,1,node,"X\nY")
    finally:
        desktop_form.active.reset(token)
    assert log==["guard",("focus",1,12),"guard","edit",(12,0xC2,"X\r\nY")]


@pytest.mark.parametrize("container",[list,tuple])
def test_bound_edit_can_validate_in_an_inactive_window_without_global_input(monkeypatch,container):
    import sys
    from contextlib import nullcontext
    from packages.openjiuwen_legacy_mcp.desktop_adapter import Win32DesktopBackend
    edit=NS(ProcessId=121,NativeWindowHandle=32,ControlTypeName="EditControl",
            IsPassword=False,IsEnabled=True,IsOffscreen=False,SetFocus=lambda:True)
    monkeypatch.setitem(sys.modules,"uiautomation",NS(UIAutomationInitializerInThread=nullcontext,
                                                       ControlFromHandle=lambda hwnd:edit))
    monkeypatch.setitem(sys.modules,"win32process",NS(GetWindowThreadProcessId=lambda hwnd:container((11,121))))
    user=NS(GetForegroundWindow=lambda:99,GetGUIThreadInfo=lambda *args:1)
    backend=NS(_user32=user,window_process_id=lambda hwnd:121)
    Win32DesktopBackend.focus_editor(backend,20,32)
    def replaced():
        sys.modules["win32process"].GetWindowThreadProcessId=lambda hwnd:container((11,122))
        return True
    edit.SetFocus=replaced
    with pytest.raises(desktop.desktop_target.WindowRefused):
        Win32DesktopBackend.focus_editor(backend,20,32)
    edit.NativeWindowHandle=244
    with pytest.raises(desktop.desktop_target.WindowRefused):
        Win32DesktopBackend.focus_editor(backend,20,32)
