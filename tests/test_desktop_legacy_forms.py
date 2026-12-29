"""Native error dialogs and explicitly reviewed desktop field shapes."""
from dataclasses import replace
from types import SimpleNamespace
import pytest
from test_desktop_hold import agent as agent

from packages.openjiuwen_legacy_mcp import desktop_adapter as desktop, desktop_target
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node


def ctrl(cid,kind,label="",*,enabled=True,style=0,box=(0.1,0.1,0.3,0.05)):
    sid=str(cid)
    return Node("uia:"+sid if kind.startswith("UIA:") else sid,kind,label,box,native_id=sid,
                parent_id="71",enabled=enabled,win_style=style)


@pytest.mark.parametrize("caption,body",[
    ("AddressBook.exe - This application could not be started.",
     "This application requires one of the following versions of the .NET Framework:\nv2.0.50727"),
    ("Microsoft Visual C++ Runtime Library","Runtime Error!\nProgram: demo.exe"),
    ("Exception On WM_CREATE","DockingManager::init : SetWindowsHookEx() function return null"),
    ("Error","Program can not created your database file, or it is corrupt.\nTIP: check your directory"),
])
def test_failed_startup_is_not_a_registrable_application(caption,body):
    nodes=[ctrl(10,"Static",body),ctrl(1,"Button","OK")]
    be=SimpleNamespace(find_window=lambda p:(71,caption,(0,0,500,300)),inspect_controls=lambda h:nodes)
    with pytest.raises(desktop_target.WindowRefused) as exc:
        desktop.inspect_desktop_window_to_profile(".",backend=be,profile_id="demo")
    assert exc.value.status=="APP_STARTUP_BLOCKED" and "demo.exe" not in str(exc.value)


def test_error_word_or_customer_data_alone_does_not_classify_a_window():
    nodes=[ctrl(10,"Static","Error details:"),ctrl(1,"Edit","Runtime Error!")]
    be=SimpleNamespace(find_window=lambda p:(71,"Error",(0,0,500,300)),inspect_controls=lambda h:nodes)
    assert desktop.inspect_desktop_window_to_profile(".",backend=be,profile_id="demo").profile_id=="demo"


async def test_startup_failure_after_first_discovery_cannot_be_clicked(agent):
    be=agent.backend
    be.find_window=lambda _: (1,"Error",(0,0,500,300))
    first=iter([""])
    def sampling(_):
        value=next(first,"Program can not created your database file, or it is corrupt.")
        return [ctrl(10,"Static",value),ctrl(1,"Button","OK")]
    be.inspect_controls=sampling
    result=await agent.auto_run(profile_id="demo",title_regex=".",params={},goal="OK")
    assert not be.saved and result.status=="APP_STARTUP_BLOCKED"


async def test_field_only_report_preserves_unknown_business_outcome(agent):
    result=await agent.auto_run(profile_id="demo",title_regex="Demo",params={"Vendor":"BB-Test"},goal="")
    assert not agent.backend.saved and agent.backend.vendor=="BB-Test"
    assert result.readback_verified=={"Vendor": True}
    assert result.status=="UNVERIFIED" and result.audit["business_state"]=="UNVERIFIED"
    assert "字段已读回" in result.message and "未点击" in result.message
    assert "部分字段可能" not in result.message


async def test_partial_readback_never_claims_consistency(agent):
    agent.backend.read_only=True
    result=await agent.auto_run(profile_id="demo",title_regex="Demo",params={"Vendor":"BB-Test"},goal="")
    assert not agent.backend.saved and result.status!="COMPLETED" and "字段已读回" not in result.message


@pytest.mark.parametrize("key",["Vendor","business_ref","V\x00endor","goal"])
async def test_embedded_null_stops_before_any_native_effect(agent,key):
    goal="Save\x00x" if key=="goal" else ""
    params={"Vendor":"BB-Test"}
    if key!="goal":
        params[key]="prefix\x00suffix"
    result=await agent.auto_run(profile_id="demo",title_regex="Demo",params=params,goal=goal)
    assert not agent.backend.saved and agent.backend.vendor=="old"
    assert result.status=="INPUT_UNVERIFIED" and not result.fields_updated
    assert "空字符" in result.message and "suffix" not in result.message


def hourglass():
    return [ctrl("TitleTextBox","UIA:Edit"),ctrl("TimerTextBox","UIA:Edit"),
            ctrl("StartButton","UIA:Button","Start")]


@pytest.mark.parametrize("change",["none","pid","build","extra","title","repeated","name","type","disabled","readonly"])
def test_reviewed_uia_id_is_a_field_reference_not_an_accessible_name(change):
    from packages.openjiuwen_legacy_mcp import legacy_observation as legacy
    edits=hourglass()
    if change=="extra":
        edits.append(ctrl("PasswordTextBox","UIA:Edit"))
    if change=="repeated":
        edits.append(replace(edits[0]))
    if change=="pid":
        edits[1].parent_id="999"
    if change=="type":
        edits[1].class_name="UIA:Document"
    if change=="name":
        edits[1].text="Amount"
    if change=="disabled":
        edits[1].enabled=False
    if change=="readonly":
        edits[1].read_only=True
    legacy.annotate(edits,71,"Other" if change=="title" else "Hourglass",
                    "other" if change=="build" else legacy.HOURGLASS)
    label=desktop._pair_neighbor_label(edits[0],edits)
    assert label==("TitleTextBox" if change=="none" else "")
    assert edits[0].text==""
    if change=="none":
        assert legacy.permits(edits,"",{"TitleTextBox":"QA"})
        assert not legacy.permits(edits,"Start",{"TitleTextBox":"QA"})
        assert not legacy.permits(edits,"",{"Title":"QA"})
        assert not legacy.permits(edits,"",{"StartButton":"QA"})


def test_keyboard_help_is_not_a_native_input_label():
    box=ctrl(1012,"Edit",box=(.05,.15,.85,.04))
    help_text=ctrl(1065,"Static","Press F1 for help",box=(.01,.10,.25,.03))
    assert not desktop._pair_neighbor_label(box,[help_text,box])


def test_help_text_does_not_hide_a_valid_label():
    box=ctrl(10,"Edit",box=(.29,.15,.2,.04))
    label=ctrl(9,"Static","Search for:",box=(.02,.15,.25,.04))
    assert desktop._pair_neighbor_label(box,[label,box])=="Search for"


@pytest.mark.parametrize("mutation",["none","wrong_version","checkbox","missing","other_input","handle","label","not_issued","wrong_style"])
def test_only_reviewed_enablement_after_one_query_is_expected(mutation):
    from packages.openjiuwen_legacy_mcp import legacy_observation as legacy
    from dataclasses import asdict
    state={"1000":asdict(ctrl(1000,"Edit"))|{"evidence_role":"grep.query"}}
    for cid,caption in [(1049,"&Replace"),(1029,"Create backup files"),(1021,"Add to Presets"),(1050,"Include binary files")]:
        style=1342242819 if cid in (1029,1050) else 1342242816
        state[str(cid)]=asdict(ctrl(cid,"Button",caption,enabled=False,style=style|0x8000000))|{"evidence_role":"grep.link"}
    after={k:v|{"enabled":True,"win_style":v["win_style"]&~0x8000000} for k,v in state.items()}
    form=SimpleNamespace(shape=state,attempted={"1000"},approved={"1000":"QA"},original={"1000":""},
                         expected={"1000":"QA","1029":"false","1050":"false"},labels={"1000":"Search for"})
    values=dict(form.expected)
    if mutation=="wrong_version":
        after["1000"]["evidence_role"]=""
    if mutation=="checkbox":
        values["1029"]="true"
    if mutation=="missing":
        after.pop("1050")
    if mutation=="other_input":
        after["999"]=asdict(ctrl(999,"Edit"))
    if mutation=="handle":
        after["1049"]["control_id"]="6192"
    if mutation=="label":
        after["1021"]["text"]="Payment"
    if mutation=="not_issued":
        form.attempted.clear()
    if mutation=="wrong_style":
        after["1049"]["win_style"]^=1
    assert legacy.query_transition(form,(after,values,form.labels)) is (mutation=="none")
