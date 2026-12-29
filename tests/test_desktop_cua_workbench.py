"""CUA workbench contract: real SDK with in-memory callbacks, never a system input backend."""
import io
import json
import threading
from types import SimpleNamespace

import pytest
from PIL import Image

from packages.openjiuwen_legacy_mcp import desktop_cua_plan as flow, desktop_cua_tools as sdk
from packages.openjiuwen_legacy_mcp import desktop_cua_targets as targets
from packages.openjiuwen_legacy_mcp.desktop_region_report import report_html
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused
from packages.swarm_agents.runtime import Run


def test_cua_command_is_explicit():
    assert flow.instruction("CUA：先填名称，再填备注")=="先填名称，再填备注"
    assert flow.instruction(" cua: zoom V03 ")=="zoom V03"
    assert flow.instruction("保存单据") is None
    assert flow.instruction("打开 CUA") is None


def test_entire_step_list_checked_before_a_callback():
    a=dict(field="F1",target="W01",tools=["click","type_text","verify"])
    b=dict(field="F2",target="U01",tools=["verify"])
    assert flow.validate_plan(json.dumps(dict(steps=[b,a])),[a,b])==[b,a]
    for attack in ([a,a],[a],[a,b|{"value":"fake"}],[a,b|{"target":"U02"}],
                   [b,a|{"tools":["type_text"]}],[b,a|{"tools":["click","hotkey"]}],
                   [a,b|{"x":2,"y":11}],[a,b|{"tools":a["tools"]}]):
        with pytest.raises(flow.Halt):
            flow.validate_plan(json.dumps(dict(steps=attack)),[a,b])
    with pytest.raises(flow.Halt):
        flow.validate_plan('{"steps":[],"steps":[]}',[])


@pytest.mark.asyncio
async def test_zoom_invokes_sdk_and_verifies_original_pixel_geometry(monkeypatch):
    api=pytest.importorskip("openjiuwen.harness.tools.cua.desktop_tools")
    original=api.CuaDesktopTool.invoke
    called=[]
    async def invoke(tool,inputs,**kw):
        called.append(tool.card.name)
        return await original(tool,inputs,**kw)
    monkeypatch.setattr(api.CuaDesktopTool,"invoke",invoke)
    lease=SimpleNamespace(pid=112,hwnd=41)
    image=Image.new("RGB",(900,400),"white")
    image.putpixel((100,50),(20,30,40))
    raw,box=await sdk.zoom(lease,image,(100,50,200,100))
    assert called==["zoom"] and box==(60,30,280,140)
    with Image.open(io.BytesIO(raw)) as cropped:
        assert cropped.size==(280,140) and cropped.getpixel((40,20))==(20,30,40)
    with pytest.raises(sdk.CuaRefused):
        await sdk.zoom(lease,image,(850,300,80,30))
    assert called==["zoom"]


@pytest.mark.asyncio
async def test_only_addressed_callbacks_run_on_owning_thread():
    pytest.importorskip("openjiuwen.harness.tools.cua.desktop_tools")
    lease=SimpleNamespace(pid=8,hwnd=77,check=lambda h:None)
    before=threading.get_ident()
    invoked=[]
    def effect(closed):
        assert not closed.is_set() and threading.get_ident()==before
        invoked.append(closed)
    for name in ("click","type_text"):
        await sdk.checked_input(lease,(-500,25,400,120),name,(-215,100),"示例",effect)
    assert len(invoked)==2 and all(e.is_set() for e in invoked)
    for name in ("launch_app","hotkey","press_key","kill_app"):
        with pytest.raises(sdk.CuaRefused):
            await sdk.checked_input(lease,(-500,25,400,120),name,(-215,100),"示例",effect)
    assert len(invoked)==2


def test_visual_registration_must_still_match():
    registered=SimpleNamespace(ai_enhancement={"region_details":[
        dict(id="V03",kind="input",bounds=[100,100,200,100],state="unbound")]},controls=[],high_risk_threshold_field="")
    row=dict(id="V03",kind="input",box=[.1,.1,.2,.1],state="unbound")
    scan=SimpleNamespace(metadata={"vlm_status":"ok"},records={"regions":[row]})
    agent=SimpleNamespace(discovery=scan)
    def choose():
        return targets.visual_target(agent,registered,(50,100,800,600),"V03","F1")
    assert choose().box==(130,160,160,60)
    for delta in ({"id":"V02"},{"kind":"action"},{"state":"conflict"},{"box":[.4,.4,.1,.15]}):
        scan.records["regions"]=[row|delta]
        with pytest.raises(flow.Halt):
            choose()
    scan.records["regions"]=[row,dict(row)]
    with pytest.raises(flow.Halt):
        choose()


def test_model_proposal_never_counts_as_verified_sdk_input():
    timeline=[dict(step="desktop_cua",action="plan",status="verified",plan=["type_text"]),
              dict(step="desktop_cua",action="click",status="requested",target_ref="W01"),
              dict(step="desktop_cua",action="click",status="unconfirmed",raw="NEVER_LOG"),
              dict(step="desktop_agent",action="type_text",status="verified")]
    rows=flow.public_receipts(timeline)
    assert not any(x["tool"]=="type_text" for x in rows)
    assert "NEVER_LOG" not in str(rows)
    page=report_html(dict(files=[],calls=[],profile="basic",scan_id="scan",created="now",
                          status="INPUT_UNVERIFIED",mode="cua_input",receipts=rows))
    assert "未核实" in page and "NEVER_LOG" not in page


@pytest.mark.asyncio
@pytest.mark.parametrize("change",["none","focus","unconfirmed","replaced"])
async def test_one_permit_no_replay_when_the_callback_is_uncertain(tmp_path,monkeypatch,change):
    from packages.openjiuwen_legacy_mcp import desktop_auto_agent
    item=targets.Target("备注","F1","W02","备注",(0,0,500,500),(10,10,50,50),"Win32",5,identity="a")
    data={"value":"","focus":False}
    calls=[]
    def access(lease,t,op="read",value=None,closed=None):
        if op=="read":
            return "a",data["value"],data["focus"]
        calls.append(op)
        if op=="click":
            data["focus"]=change!="focus"
        else:
            data["value"]=value
            if change=="unconfirmed":
                raise OSError
    async def checked(lease,rect,op,point,text,effect):
        if change=="replaced" and op=="type_text":
            raise WindowRefused("WINDOW_CHANGED","changed")
        effect(threading.Event())
    agent=SimpleNamespace(cua_request="填写备注",check_write=lambda:desktop_auto_agent._write_gate.get()())
    execution=Run(tmp_path/"ops.db","run-test")
    session=flow.Session(agent,SimpleNamespace(profile_id="safe",window_binding="bound"),None,
        SimpleNamespace(pid=4,hwnd=6),{"备注":"example"},None,None,execution,False,[])
    session.rect=item.rect
    session.check=lambda:None
    session.layout=lambda:session.confirm()
    session.bound=[item]
    session.before={"备注":""}
    session.plan=[dict(field="F1",target="W02",tools=["click","type_text","verify"])]
    monkeypatch.setattr(targets,"access",access)
    monkeypatch.setattr(sdk,"checked_input",checked)
    token=desktop_auto_agent._write_gate.set(None)
    try:
        if change=="none":
            await session.execute()
            assert session.readback()[0]["verified"] is True
        else:
            with pytest.raises((flow.Halt,WindowRefused,OSError)):
                await session.execute()
            assert session.readback()[0]["verified"] is not True
        assert calls==(["click","type_text"] if change in {"none","unconfirmed"} else ["click"])
        with pytest.raises(flow.Halt):
            session.effect(item,"click",threading.Event())
    finally:
        desktop_auto_agent._write_gate.reset(token)
