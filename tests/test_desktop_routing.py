import pytest
from test_desktop_hold import agent as agent, desktop
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node


def test_vision_enhancement_is_not_automatic():
    from apps.ops_console.backend import api
    from apps.ops_console.backend.routers.desktop import DesktopDiscoverRequest
    assert api.app and DesktopDiscoverRequest(title_regex="example").enable_ai_enhance is False


async def test_no_picture_does_not_prevent_native_with_an_explicit_goal(agent,monkeypatch):
    def no_capture(_):
        raise RuntimeError("capture unavailable")
    monkeypatch.setattr(agent.backend,"capture_window_png",no_capture)
    monkeypatch.setattr(desktop.desktop_outcome,"observe",lambda *_:desktop.desktop_outcome.Observation(valid=False))
    result=await agent.auto_run(profile_id="demo",title_regex="Demo",goal="Save",params={"Vendor":"new"})
    assert agent.backend.saved==[("click","new")] and result.status=="UNVERIFIED"


async def test_grounded_model_suggestion_precedes_visual_fallback(agent,monkeypatch):
    agent.backend.plan=[{"action":"click","target":"Save","value":""}]
    monkeypatch.setattr(desktop,"_detect_canvas_regions",lambda *_:pytest.fail("unexpected visual route"))
    monkeypatch.setattr(desktop.desktop_outcome,"observe",lambda *_:desktop.desktop_outcome.Observation(valid=False))
    out=await agent.auto_run(profile_id="demo",title_regex="Demo",goal="Submit",params={"Vendor":"new"})
    assert out.button_clicked=="Save" and agent.backend.saved==[("click","new")]


def test_duplicate_caption_cannot_be_a_model_locator(agent):
    nodes=agent.backend.inspect_controls(1)+[Node("6","Button","Save",(.1,.8,.2,.05))]
    assert not agent._validate_llm_plan([{"action":"click","target":"Save","value":""}],nodes,{})


def test_missing_receipt_target_does_not_fall_back_to_another_button(agent):
    from packages.openjiuwen_legacy_mcp.desktop_actions import receipt_target
    from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused
    with pytest.raises(WindowRefused):
        receipt_target(None,agent.backend.inspect_controls(1),"Save")


async def test_no_ledger_preflight_names_the_blocker_when_all_fields_supplied(agent,monkeypatch):
    agent.standalone_steps=agent.auto_save=True
    agent.backend.vendor=""
    raw=agent.backend.inspect_controls
    extra=Node("6","ComboBox","Current",(.3,.7,.2,.06),read_only=True,evidence_role="environment")
    monkeypatch.setattr(agent.backend,"inspect_controls",lambda h:raw(h)+[extra])
    out=await agent.auto_run(profile_id="demo",title_regex="Demo",goal="",params={"Vendor":"record"},
                             dry_run_dialog_cancel=True)
    assert out.status=="INPUT_UNVERIFIED" and "独立台账" in out.message
    assert not agent.backend.saved and not agent.backend.vendor


async def test_assistant_cannot_invent_data_for_desktop_form(agent):
    agent.standalone_steps=True
    agent.backend.plan=[{"action":"set_text","target":"Vendor","value":"invented"},
                        {"action":"click","target":"Save","value":""}]
    out=await agent.auto_run(profile_id="demo",title_regex="Demo",goal="qwx",params={})
    assert out.status=="INPUT_UNVERIFIED" and not agent.backend.saved and agent.backend.vendor=="old"
