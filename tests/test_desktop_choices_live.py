"""Reading a combo is independent of the sample that will later be entered."""
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from packages.openjiuwen_legacy_mcp import desktop_combo as combo
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused


@pytest.fixture
def picker():
    label = Node("3", "Static", "Condition", (.1, .2, .15, .06))
    node = Node("4", "ComboBox", "Green", (.3, .2, .3, .06), win_style=3)
    be = NS(inspect_controls=lambda _: [label,node], writable_child=lambda *_:True)
    lease = NS(hwnd=10,pid=123,backend=be,check=lambda: None)
    spec = NS(control_type="ComboBox", field_key="condition", control_name=label.text,
              automation_id="4",action="set_text",high_risk=False)
    return NS(lease=lease, node=node, label=label, spec=spec, profile=NS(controls=[spec]))


def test_ordinary_list_never_persists_or_selects_a_default(picker,monkeypatch):
    rows=("Amber","Green","Blue")
    calls=[]
    def native(lease,node):
        calls.append(node.control_id)
        return ("Green",rows)
    monkeypatch.setattr(combo,"native_options",native)
    assert combo.read_choices(picker.lease,picker.profile,None)==[
        dict(key="condition",source="Win32",complete=True,current="Green",options=list(rows))]
    assert calls==["4","4"] and picker.node.text=="Green" and not hasattr(picker.spec,"options")
    assert not combo.public_options(rows)


def test_declared_choices_take_priority(picker,monkeypatch):
    monkeypatch.setattr(combo,"native_options",lambda *_:pytest.fail("API already supplied the options"))
    api=NS(options=lambda label:("Amber","Green","Blue"))
    assert combo.read_choices(picker.lease,picker.profile,api)[0]["source"]=="API"


@pytest.mark.parametrize("fault",["duplicate","drift","different","half","label","risk","protected","identity"])
def test_no_silent_truncation_or_stale_or_private_values(picker,monkeypatch,fault):
    p=picker
    replies=[("Green",("Blue","Green"))]*2
    if fault=="duplicate":replies=[("Green",("Green","green"))]*2
    if fault=="drift":replies[1]=("Green",("Z","Green"))
    if fault=="different":replies=[("Blue",("Blue","Green"))]*2
    if fault=="half":replies=[("Green",("Blue",))]*2
    if fault=="label":p.label.text="Account"
    if fault=="risk":p.spec.high_risk=True
    if fault=="protected":p.node.read_only=True
    if fault=="identity":p.spec.automation_id="8"
    monkeypatch.setattr(combo,"native_options",lambda *_:replies.pop(0))
    result=combo.read_choices(p.lease,p.profile,None)
    assert not any(row["complete"] or row["options"] or row.get("current") for row in result)


def test_uia_declared_count_and_position_must_be_complete():
    def item(pos, name):
        return NS(ProcessId=17,Name=name,ControlTypeName="ListItemControl",IsPassword=False,
                  GetPropertyValue={30152:pos,30153:2}.get,
                  GetPattern=lambda _:NS(IsSelected=pos==1))
    items=[item(1,"Monday"),item(2,"Friday")]
    ctrl=NS(GetChildren=lambda:items,ProcessId=17,ControlTypeName="ComboBoxControl",
            IsPassword=False,IsOffscreen=False,IsEnabled=True)
    assert combo.uia_options(ctrl,17)==("Monday",("Monday","Friday"))
    items.pop()
    assert combo.uia_options(ctrl,17) is None


def test_opaque_profile_and_no_client_selectors_or_urls():
    from apps.ops_console.backend import api
    from apps.ops_console.backend.routers.desktop import LiveChoicesRequest
    assert api.app
    with pytest.raises(ValueError):
        LiveChoicesRequest(profile_id="demo",window_binding="bogus",url="http://localhost",hwnd=3)


def test_case_insensitive_lookup_cannot_choose_between_duplicate_options(picker):
    from packages.openjiuwen_legacy_mcp.desktop_fields import combo_index
    be = NS(_user32=NS(), _send_message=lambda h,msg,start,ptr: 0 if start == -1 else 1)
    assert combo_index(be,picker.node,"Green")==-1


def test_saved_specs_must_not_contain_business_lists():
    from packages.openjiuwen_legacy_mcp.schemas import DesktopControlSpec
    spec = DesktopControlSpec(field_key="location", control_type="ComboBox", options=["Harbor", "Hill"])
    assert "options" not in spec.model_dump()
    assert DesktopControlSpec(field_key="ok",control_type="ComboBox",options=["Yes","No"]).options==["Yes","No"]
