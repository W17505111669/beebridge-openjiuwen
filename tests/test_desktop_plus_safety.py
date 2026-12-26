from types import SimpleNamespace as NS

import pytest

from packages.openjiuwen_legacy_mcp import desktop_fields as fields
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node


def test_business_identifier_in_other_document_types():
    from packages.openjiuwen_legacy_mcp.desktop_outcome import business_id
    assert business_id({"交接单号":"00013","1行单号":"77"})=="00013"
    assert business_id({"1行单号":"77"})==""


def test_previous_document_does_not_supply_choices_on_next_order(monkeypatch):
    key = Node("1","Edit","A",(.25,.20,.35,.06))
    choice = Node("2","ComboBox","西仓",(.25,.40,.35,.06))
    flag = Node("3","Button","是",(.25,.60,.35,.06),win_style=3)
    options = [(key,"交接单号",True), (choice,"交接点",True)]
    agent=NS(backend=NS(),_collect_input_candidates=lambda _:options)
    monkeypatch.setattr(fields,"checked",lambda *args:True)
    monkeypatch.setattr(fields,"_pair_neighbor_label",lambda *args:"加封")
    params={"交接单号":"B"}
    edits={"交接单号":fields.Binding("交接单号",key,"交接单号")}
    assert set(fields.carried_fields(agent,1,[key,choice,flag],params,edits))=={"交接点","加封"}
    edits["交接点"]=fields.Binding("交接点",choice,"交接点")
    edits["加封"]=fields.Binding("加封",flag,"加封","check")
    params.update({"交接点":"东仓","加封":False})
    assert not fields.carried_fields(agent,1,[key,choice,flag],params,edits)


def test_duplicate_label_guard_only_applies_to_ambiguous_requests():
    def profile(names):
        return NS(controls=[NS(control_name=name,control_type="Edit",automation_id=str(i)) for i,name in enumerate(names)])
    old=profile(["收件人","订单号","收件人","电话"])
    current=profile(["电话","收件人","订单号","收件人"])
    params={"收件人":"甲","收件人#2":"乙"}
    assert fields.changed_duplicates(old,current,params)==["收件人"]
    assert not fields.changed_duplicates(current,current,params)
    assert not fields.changed_duplicates(old,current,{"订单号":"A"})
    assert fields.changed_duplicates(old,profile(["收件人","订单号"]),params)


def test_numbered_amounts_are_not_overwritten():
    params={"1行金额":"25000","1行金额#2":"25000"}
    matches={key:NS(label="1行金额") for key in params}
    assert fields.risk_reason(fields.policy_values(matches,params),50000)
