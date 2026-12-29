"""Manual VLM fields must be confirmed against one live scan before becoming editable."""
from types import SimpleNamespace as NS
import time

from PIL import Image
import pytest

from packages.openjiuwen_legacy_mcp import desktop_context_click as picks
from packages.openjiuwen_legacy_mcp import desktop_cua_tools as tools
from packages.openjiuwen_legacy_mcp import desktop_named_inputs as named
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused
from packages.openjiuwen_legacy_mcp.desktop_scan_archive import png_data
from packages.openjiuwen_legacy_mcp.schemas import DesktopAppProfile,DesktopControlSpec
from packages.openjiuwen_legacy_mcp.storage_utils import atomic_write_json

SCAN="20270101-000000-000001-1234567890ab"


def profile():
    return DesktopAppProfile(profile_id="sample",display_name="example",window_title_regex="^example$",
        executable_name="example.exe",window_binding="single."+("a"*64+".")*3+"123",
        controls=[DesktopControlSpec(field_key="existing",control_name="名称",automation_id="1")],
        ai_enhancement={"scan_id":SCAN})


def test_name_scope_and_persistence(tmp_path):
    p=profile()
    item=dict(id="a"*32,scope=picks.scope(p),name=picks.title("  消息内容  "),region="V01",
              box=[.2,.3,.2,.1],confirmed=True,audit="sealed")
    field=picks.field_for(p,item)
    updated=picks.attach(p,field)
    assert field.control_type=="Edit" and field.action=="set_text" and field.control_name=="消息内容"
    assert named.input_specs(updated,{"消息内容":"viewer"})=={"消息内容":field}
    with pytest.raises(WindowRefused):
        picks.attach(p,field.model_copy(update={"control_name":"名 称"}))
    dest=picks.binding_path(tmp_path,item["id"])
    dest.parent.mkdir()
    atomic_write_json(dest,item)
    picks.validate_profile(tmp_path,updated)
    assert picks.retain(tmp_path,updated,p)==updated
    changed=field.model_copy(update={"rel_bbox":(.01,.01,.2,.1)})
    with pytest.raises(WindowRefused):
        picks.load_binding(tmp_path,updated,changed)
    with pytest.raises(WindowRefused):
        picks.load_binding(tmp_path,p.model_copy(update={"profile_id":"other"}),field)


@pytest.mark.parametrize("name",["", "  ", "goal","business_ref","__proto__","V03","A::B","K#2","a\nb"])
def test_invalid_name_rejected_before_action(name):
    with pytest.raises(WindowRefused):
        picks.title(name)


def test_point_uses_current_window_origin_not_previous_absolute_point():
    assert picks.point_for((-800,100,800,600),(.25,.2,.5,.4))==(-400,340)
    assert picks.point_for((10,40,800,600),(.25,.2,.5,.4))==(410,280)
    with pytest.raises(WindowRefused):
        picks.point_for((0,0,100,100),(.9,.5,.5,.3))


def test_area_changed_prevents_input():
    old=Image.new("RGB",(800,600),"white")
    other=old.copy()
    other.paste("black",(250,100,400,200))
    box=(.3,.15,.22,.22)
    assert picks.same_area(picks._sample(old,box),picks._sample(old,box))
    assert not picks.same_area(picks._sample(old,box),picks._sample(other,box))


def test_offers_expire_on_rescan_or_consumption():
    be=NS(_window_and_monitor_dpi=lambda _: (96,96))
    scan=NS(used=True,frame=png_data(Image.new("RGB",(320,200),"white")),
        metadata={"vlm_status":"ok","scan_id":SCAN},rect=(0,0,320,200),
        records={"regions":[dict(id="V01",box=[.1,.2,.5,.2],state="unbound",kind="input")]},
        lease=NS(hwnd=123,backend=be),check=lambda *a:None)
    first=picks.offer(scan,profile(),False)
    second=picks.offer(scan,profile(),False)
    with pytest.raises(WindowRefused):
        picks.get_offer(first["ticket"],SCAN,"V01")
    grant=picks.get_offer(second["ticket"],SCAN,"V01")
    with pytest.raises(WindowRefused):
        picks.get_offer(second["ticket"],SCAN,"V02")
    grant.used.add("V01")
    with pytest.raises(WindowRefused):
        picks.get_offer(second["ticket"],SCAN,"V01")


@pytest.mark.asyncio
async def test_execution_sdk_dispatches_one_left_click(monkeypatch):
    sdk=pytest.importorskip("openjiuwen.harness.tools.cua.desktop_tools")
    fn=sdk.CuaDesktopTool.invoke
    calls=[]
    async def track(tool,inputs,**kwargs):
        calls.append((tool.card.name,inputs))
        return await fn(tool,inputs,**kwargs)
    monkeypatch.setattr(sdk.CuaDesktopTool,"invoke",track)
    effects=[]
    lease=NS(hwnd=43,pid=22,check=lambda *a:None)
    await tools.left_click(lease,(-200,20,400,300),(-100,120),lambda closed:effects.append(not closed.is_set()))
    assert calls==[("click",dict(pid=22,window_id=43,x=100,y=100))]
    assert effects==[True]


def test_small_button_at_center_prevents_large_visual_box_from_clicking():
    p=profile()
    p.controls.append(DesktopControlSpec(field_key="button",control_name="操作",control_type="Button",
                                         action="click",rel_bbox=(.48,.48,.04,.04)))
    with pytest.raises(WindowRefused):
        picks.check_editor_point(p,(.1,.1,.8,.8))
    picks.check_editor_point(p,(.05,.1,.1,.1))


def test_registration_rejects_old_click_requests():
    from apps.ops_console.backend.routers.desktop import RegionInputRequest
    values=dict(ticket="a"*64,scan_id=SCAN,region="V01",name="备注")
    for key in ("confirm_right_click","confirm_left_click"):
        with pytest.raises(ValueError):
            RegionInputRequest(**values,**{key:True})
    assert RegionInputRequest(**values,confirm_registration=True).confirm_registration is True


@pytest.mark.asyncio
async def test_registration_persists_without_mouse_or_keyboard_even_on_replay(tmp_path,monkeypatch):
    from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
    p=profile()
    msg=[]
    be=NS(_window_rect=lambda _: (0,0,600,400),_post_message=lambda *a:msg.append(a) or True)
    lease=NS(hwnd=11,pid=23,backend=be,check=lambda *a,**k:None)
    grant=picks.Offer(lease,p,SCAN,(600,400),(96,96),{"V01":((.1,.1,.3,.2),None,True)},False,time.monotonic()+120)
    ticket="b"*64
    monkeypatch.setitem(picks._OFFERS,ticket,grant)
    monkeypatch.setattr(picks,"target_snapshot",lambda *a:((0,0,600,400),(150,80),(12,25,"Canvas",42)))
    monkeypatch.setattr(picks,"locate",lambda *_:(12,25,"Canvas",42))
    async def no_input(*args,**kwargs):
        pytest.fail("Registration must not invoke an input SDK")
    monkeypatch.setattr(tools,"left_click",no_input)
    monkeypatch.setattr(tools,"checked_input",no_input)
    req=NS(ticket=ticket,scan_id=SCAN,region="V01",name="备注",confirm_registration=True)
    directory=tmp_path/"desktop_profiles"
    ledger=AuditLedger(tmp_path/"audit_ledger.json")
    out=await picks.bind(tmp_path,directory,ledger,req)
    assert not msg and out["click_dispatched"] is False
    assert out["control"]["control_name"]=="备注" and "focus_observed" not in out
    assert out["status"]=="FIELD_REGISTERED" and out["control"]["control_type"]=="Edit"
    assert not directory.exists()
    picks.validate_profile(tmp_path,DesktopAppProfile.model_validate(out["profile"]))
    with pytest.raises(WindowRefused):
        await picks.bind(tmp_path,directory,ledger,req)
    assert not msg
