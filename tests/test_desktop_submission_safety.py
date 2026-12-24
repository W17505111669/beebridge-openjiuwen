"""Functional desktop policy checks. No external windows, network or user data."""
import pytest
from packages.openjiuwen_legacy_mcp import desktop_auto_agent as desktop
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node
from test_desktop_hold import agent


@pytest.mark.parametrize("values", [
    {"1行金额":"63000"}, {"1行单价":"25000","1行数量":"2"},
    {"1行amount":"49999.99", "2行amount":"0.01"},
    {"金额":"50,000.00"}, {"费用合计":"50000"}, {"总价":"５００００"},
    {"Price":"50000"}, {"amount":"50000"},
])
def test_high_amount(agent, values):
    agent.high_amount_threshold=50000
    assert agent._check_numeric_high_risk(values)


def test_configurable_threshold_and_no_double_count(agent):
    agent.high_amount_threshold=60000
    assert not agent._check_numeric_high_risk({"1行金额":"34000","总额":"34000"})
    assert agent._check_numeric_high_risk({"1行金额":"34000","2行金额":"26000"})
    assert not agent._check_numeric_high_risk({"订单编号":"000000123456789"})


def test_same_names_follow_visible_order(agent,monkeypatch):
    from packages.openjiuwen_legacy_mcp.desktop_fields import resolve
    left=Node("5","Edit","",(.12,.15,.24,.1))
    right=Node("7","Edit","",(.56,.15,.24,.1))
    monkeypatch.setattr(agent,"_collect_input_candidates",lambda controls:[(right,"Buyer",True),(left,"Buyer",True)])
    plan,reject=resolve(agent,[right,left],{"Buyer":"A","Buyer#2":"B"})
    assert not reject
    assert plan["Buyer"].node is left and plan["Buyer#2"].node is right


async def test_planned_lines_share_the_request_threshold(agent,monkeypatch):
    boxes=[Node("1","Static","1行金额",(.05,.2,.18,.07)),
           Node("2","Edit","",(.25,.2,.35,.07)),
           Node("3","Button","Save",(.45,.75,.18,.08)),
           Node("4","Static","2行金额",(.05,.5,.18,.07)),
           Node("5","Edit","",(.25,.5,.35,.07))]
    monkeypatch.setattr(agent.backend,"inspect_controls",lambda hwnd:boxes)
    agent.backend.plan=[{"action":"set_text","target":"2行金额","value":"30000"},
                        {"action":"click","target":"Save","value":""}]
    agent.high_amount_threshold=50000
    result=await agent.auto_run(profile_id="demo", title_regex="Demo",goal="qwx",params={"1行金额":"30000"})
    assert result.status=="PENDING_APPROVAL"
    assert agent.backend.vendor=="old" and not agent.backend.saved


async def test_combo_options_checked_before_other_writes(agent,monkeypatch):
    original=agent.backend.inspect_controls
    def controls(hwnd):
        return original(hwnd)[:3]+[
            Node("4","Static","City",(.05,.50,.18,.07)),Node("5","ComboBox","",(.25,.50,.35,.07))]
    monkeypatch.setattr(agent.backend,"inspect_controls",controls)
    report=await agent.auto_run(profile_id="demo", title_regex="Demo",goal="Save",params={"Vendor":"new","City":"not-an-option"})
    assert report.status=="INPUT_UNVERIFIED" and agent.backend.vendor=="old"
    assert not agent.backend.saved


@pytest.mark.parametrize("goal", ["Save","File > Export","Submit"])
async def test_preview_never_mutates(agent,goal):
    result=await agent.auto_run(profile_id="demo", title_regex="Demo",goal=goal,params={"Vendor":"new"},dry_run_dialog_cancel=True)
    assert not agent.backend.saved
    assert agent.backend.vendor=="old"
    assert result.status=="DRY_RUN"


async def test_partial_plan_stops_before_first_write(agent):
    result=await agent.auto_run(profile_id="demo", title_regex="Demo",goal="Save",params={"Vendor":"new","Missing":"oops"})
    assert result.status=="INPUT_UNVERIFIED"
    assert agent.backend.vendor=="old" and not agent.backend.saved


async def test_new_document_prevents_old_data_carryover(agent,monkeypatch):
    old=agent.backend.inspect_controls
    def inspect(hwnd):
        return old(hwnd)[:3]+[
            Node("9","Static","Code",(.05,.5,.18,.07)),
            Node("10","Edit","DOC-1",(.25,.5,.35,.07))]
    monkeypatch.setattr(agent.backend,"inspect_controls",inspect)
    result=await agent.auto_run(profile_id="demo", title_regex="Demo",goal="Save",params={"Code":"DOC-2"})
    assert result.status=="INPUT_UNVERIFIED" and "Vendor" in result.suggestions
    assert agent.backend.vendor=="old" and not agent.backend.saved


async def test_readonly_target_never_written(agent,monkeypatch):
    old=agent.backend.inspect_controls
    def inspect(hwnd):
        nodes=old(hwnd)
        nodes[1].win_style=0x0800
        return nodes
    monkeypatch.setattr(agent.backend,"inspect_controls",inspect)
    result=await agent.auto_run(profile_id="demo", title_regex="Demo",goal="Save",params={"Vendor":"new"})
    assert result.status=="INPUT_UNVERIFIED"
    assert agent.backend.vendor=="old" and not agent.backend.saved
