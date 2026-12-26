"""Dependent option edits must be planned, rescanned and restored on a rejected draft."""
from types import SimpleNamespace as NS
import pytest

from packages.openjiuwen_legacy_mcp import desktop_fields as f
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node
from packages.openjiuwen_legacy_mcp.desktop_choices import ChoiceDraft
from test_desktop_hold import agent
from packages.swarm_agents.runtime import Run, WriteGate
from packages.openjiuwen_legacy_mcp import desktop_auto_agent, operation_store, intent


def edited(label,value,seq):
    return Node(str(seq),"Edit",value,(.4,.5,.3,.1))


@pytest.mark.parametrize("missing", ["新字段","未知字段",None])
def test_selection_rebinds_handles_and_reverts_incomplete_plan(agent,monkeypatch,missing):
    db = agent.audit_ledger.ledger_path.parent / "web_requests.db"
    key = intent.identity("local", "desktop:demo", "EXECUTE", "000013")
    run = Run(db, "option-draft")
    assert run.claim(key, "CREATE", "draft") is None
    run.current.authorize("channel", run.deadline)
    token = desktop_auto_agent._write_gate.set(WriteGate(run.current, agent.audit_ledger.check_write))
    state={"渠道":"线下"}
    def scan():
        combo=Node("21" if state["渠道"]=="线下" else "31","ComboBox",state["渠道"],(.4,.3,.3,.1))
        return [combo]+([edited("新字段","",32)] if state["渠道"]=="银行" else [])
    monkeypatch.setattr(agent,"_collect_input_candidates",lambda rows:[(n,"渠道" if i==0 else "新字段",True) for i,n in enumerate(rows)])
    monkeypatch.setattr(f,"combo_index",lambda *args:1)
    def apply(be,node,val):
        assert operation_store.inspect_operation(db, key)["state"] == "SENDING"
        state["渠道"]=val
        return True
    monkeypatch.setattr(f,"set_combo",apply)
    params={"渠道":"银行"}
    if missing:params[missing]="123"
    d=ChoiceDraft(agent,scan,params)
    try:
        rejected=d.prepare(scan())
        if missing=="新字段":
            assert not rejected and state["渠道"]=="银行"
            assert d.bindings["新字段"].node.control_id=="32"
        else:
            assert rejected and d.restore()
            assert state["渠道"]=="线下"
    finally:
        desktop_auto_agent._write_gate.reset(token)
        run.finish({"status": "UNVERIFIED"})


def test_validates_radio_and_checkbox_before_writing(agent,monkeypatch):
    controls=[Node("1","Button","是",(.3,.1,.1,.1),win_style=3),
              Node("2","Button","企业",(.3,.4,.1,.1),win_style=4)]
    monkeypatch.setattr(f,"_pair_neighbor_label",lambda n,c:"开关" if n.control_id=="1" else "类别")
    monkeypatch.setattr(agent,"_collect_input_candidates",lambda c:[])
    monkeypatch.setattr(f,"checked",lambda *args:False)
    monkeypatch.setattr(f,"activate",lambda *args:pytest.fail("unexpected change"))
    d=ChoiceDraft(agent,lambda:controls,{"开关":True,"类别":"错误选项"})
    assert "类别" in d.prepare(controls)


def test_edit_preserves_spaces_and_compares_line_endings():
    from packages.openjiuwen_legacy_mcp.desktop_auto_agent import verified_value
    assert verified_value("A","甲\n乙",{"A":"甲\r\n乙"})
    assert not verified_value("A"," 0098 ",{"A":"0098"})
    assert not verified_value("A","甲\n乙",{"A":"甲 乙"})
