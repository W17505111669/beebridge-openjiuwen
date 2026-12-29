"""Only a sealed, positive, still-live transfer proves same-document continuity."""
from dataclasses import replace

import pytest
from packages.openjiuwen_legacy_mcp import desktop_transition as step
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused

KEY = ("local","desktop:demo","EXECUTE","0001")
BASIC = {"合同编号":"0001","客户名称":"示例客户","联系人":"甲","交付方式":"送货上门"}
DELIVERY = {"联系人":"乙","交付日期":"2026-12-31","交付地址":"北区"}
BILL = {"联系人":"丙","结算方式":"月结30天","合同金额":"230.00"}
SHIP = {"发运单号":"0001","收货人":"甲","收货地":"北区"}
CARRIER = {"承运商":"合成物流","运单号":"000027"}


def view(kind, **overrides):
    state = dict(kind=kind, identity="original", owner="", shape="layout",
                 fields={}, previous={}, parent_fields={}, action="button", parent_shape="",
                 notice={"basic":"尚未保存","shipment":"承运信息已带回，等待保存",
                         "carrier":"等待录入","open":"等待录入"}.get(kind,"正在编辑，修改尚未保存"),
                 parent_notice="等待录入" if kind=="carrier" else "")
    if kind in ("delivery","settlement"):
        state["previous"] = {"基本信息": BASIC}
        if kind == "settlement":
            state["previous"]["交付"] = DELIVERY
        state["fields"] = dict.fromkeys(DELIVERY if kind=="delivery" else BILL,"")
    if kind == "carrier":
        state.update(identity="child", owner="original",parent_fields=SHIP | dict.fromkeys(CARRIER,""),
                     fields=dict.fromkeys(CARRIER,""),parent_shape="layout")
    if kind == "shipment":
        state["fields"] = SHIP | CARRIER
    return step.View(**(state | overrides))


@pytest.mark.parametrize("route,goal,params", [
    ("delivery","下一页",DELIVERY), ("settlement","保存",BILL),
    ("carrier","应用承运商",CARRIER), ("shipment","保存发运单",SHIP)])
def test_exact_next_step_only(route,goal,params):
    target = view(route)
    assert target.accepts(KEY,goal,params)
    assert not target.accepts(KEY,"其他动作",params)
    assert not target.accepts(KEY,goal,params | {"审批":"通过"})
    assert not target.accepts(KEY,goal,{})
    assert not target.accepts((*KEY[:3],"0002"),goal,params)
    proof = target.digest(KEY, "policy-v1")
    for attr in ("identity","owner","shape","action","parent_shape"):
        assert proof != replace(target,**{attr:"another"}).digest(KEY,"policy-v1")
    assert proof != target.digest(KEY,"policy-v2")
    assert proof != target.digest((*KEY[:3],"0002"),"policy-v1")


def test_complete_tab_state_is_pinned_including_prior_pages_and_defaults():
    target = view("settlement")
    proof = target.digest(KEY,"rules")
    assert proof != replace(target,previous=target.previous | {"基本信息":BASIC | {"联系人":"被改"}}).digest(KEY,"rules")
    assert proof != replace(target,fields=target.fields | {"合同金额":"90000"}).digest(KEY,"rules")
    assert not target.accepts(KEY,"保存",BILL | {"联系人":" "})
    assert not view("delivery").accepts(KEY,"下一页",{"联系人":"乙","交付日期":"2026-12-31"})
    pickup=view("delivery", previous={"基本信息":BASIC | {"交付方式":"客户自提"}})
    assert pickup.accepts(KEY,"下一页",{"联系人":"乙","交付日期":"2026-12-31"})
    assert not pickup.accepts(KEY,"下一页",DELIVERY)


def test_shipping_requires_return_to_original_parent_and_exact_backfill():
    child = view("carrier")
    parent = view("shipment")
    assert child.proves(parent,CARRIER)
    assert not child.proves(replace(parent,identity="peer"),CARRIER)
    assert not child.proves(replace(parent,shape="new layout"),CARRIER)
    assert not child.proves(replace(parent,fields=parent.fields | {"运单号":"27"}),CARRIER)
    assert not child.proves(replace(parent,fields=parent.fields | {"收货地":"另一处"}),CARRIER)
    assert not parent.accepts(KEY,"保存发运单",SHIP | {"收货人":"乙"})


def test_no_page_skips_or_mixed_contact_scopes():
    source = view("basic", fields=dict.fromkeys(BASIC,""))
    delivery = view("delivery")
    final = view("settlement")
    assert source.proves(delivery,BASIC)
    assert delivery.proves(final,DELIVERY)
    assert not source.proves(final,BASIC)
    assert not delivery.proves(replace(final,previous={"基本信息":BASIC,"交付":DELIVERY | {"联系人":"甲"}}),DELIVERY)
    assert not delivery.proves(replace(final,previous={"基本信息":BASIC | {"客户名称":"其他"},"交付":DELIVERY}),DELIVERY)
    assert not delivery.proves(replace(final,identity="replacement"),DELIVERY)
    assert not delivery.proves(replace(final,fields=final.fields | {"合同金额":"60000"}),DELIVERY)


@pytest.mark.parametrize("notice", ["已保存 #1  0001", "重复写入已拦截", "校验失败", "保存中", ""])
def test_result_message_cannot_be_ignored_after_handoff(notice):
    child = replace(view("carrier"),notice="等待录入",parent_notice="等待录入")
    parent = replace(view("shipment"),notice="承运信息已带回，等待保存")
    assert child.proves(parent,CARRIER)
    changed = replace(parent,notice=notice)
    assert parent.digest(KEY,"rules") != changed.digest(KEY,"rules")
    assert not child.proves(changed,CARRIER)
    assert not changed.accepts(KEY,"保存发运单",SHIP)
    assert not replace(child,parent_notice=notice).accepts(KEY,"应用承运商",CARRIER)


def test_delivery_cannot_overwrite_a_prefilled_unrelated_order():
    head = view("open", fields={"发运单号":"0099","收货人":"甲","收货地":"北区",
                               "承运商":"","运单号":""})
    assert not head.accepts(KEY,"登记承运商",SHIP)
    assert not view("settlement",fields=dict(BILL)).accepts(KEY,"保存",BILL)


def test_recheck_does_not_assume_an_edit_was_issued(monkeypatch):
    initial = view("settlement")
    transfer = step.Transfer(initial, KEY, "policy", None)
    active = replace(initial, fields=initial.fields | {"合同金额":"60000"})
    monkeypatch.setattr(step, "observe", lambda *_: active)
    with pytest.raises(WindowRefused):
        transfer.check(None, 1, initial.fields)
    transfer.check(None, 1, active.fields)


def test_intervening_notice_change_stops_even_with_matching_fields(monkeypatch):
    expected = view("shipment")
    transfer = step.Transfer(expected, KEY, "policy", None)
    monkeypatch.setattr(step, "observe", lambda *_: replace(expected, notice="已保存 #1 0001"))
    with pytest.raises(WindowRefused):
        transfer.check(None, 1, expected.fields)


def test_transfer_from_another_process_or_after_deadline_is_not_reused(monkeypatch):
    target = view("delivery")
    original = target.digest(KEY,"policy")
    monkeypatch.setattr(step, "_SESSION", "new-test-server")
    assert target.digest(KEY,"policy") != original
    transfer = step.Transfer(target, KEY, "policy", {"expires":0.0})
    monkeypatch.setattr(step, "observe", lambda *_: pytest.fail("expired transfer must not touch a window"))
    with pytest.raises(WindowRefused):
        transfer.check(None, 1, target.fields)
