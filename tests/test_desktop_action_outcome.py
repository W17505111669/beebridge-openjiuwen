"""A dialog may close before the parent publishes its result."""
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import desktop_outcome as outcome
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node


@pytest.fixture
def desktop(monkeypatch):
    handles = {1: ("Order", 0, True, 7)}
    controls = {}
    def window(hwnd, backend):
        if hwnd in handles:
            name, owner, enabled, pid = handles[hwnd]
            return outcome.Window(hwnd, pid, name, owner, enabled)
    monkeypatch.setattr(outcome, "_window", window)
    monkeypatch.setattr(outcome, "_owned", lambda win, backend: frozenset(
        window(h, backend) for h, (_, parent, _, pid) in handles.items()
        if parent == win.hwnd and pid == win.pid))
    ticks = iter(range(1000))
    monkeypatch.setattr(outcome, "time", SimpleNamespace(monotonic=lambda: next(ticks)/10, sleep=lambda _: None))
    backend = SimpleNamespace(inspect_controls=lambda h: controls.get(h, []))
    return handles, controls, backend


def field(name, value, y=.2):
    return [Node(name, "Static", name, (.1,y,.18,.04)), Node(name+"-value", "Edit", value, (.3,y,.4,.04))]


def status(text):
    return Node("status", "Static", text, (.1,.85,.6,.05))


def test_tracking_number_is_not_the_document():
    assert outcome.business_id({"合同编号": "0004"}) == "0004"
    assert not outcome.business_id({"运单号": "0003"})


@pytest.mark.parametrize("receipt,expected", [
    ("已保存 #12 · 0001 · 终审通过", "COMPLETED"),
    ("校验失败 · 终审驳回", "FAILED"),
    ("已保存 #10 · 0001", "UNVERIFIED"),
    ("已保存 #10 · 0001 · 旧回执", "UNVERIFIED"),
    ("已保存 #11 · 0002 · 终审通过", "UNVERIFIED"),
    ("已保存 #11 · 0001 · 已取消", "UNVERIFIED"),
    ("", "UNVERIFIED"),
])
def test_closed_nested_dialog_needs_fresh_receipt_on_original_owner(desktop, receipt, expected):
    handles, controls, backend = desktop
    handles.update({1: ("Order", 0, False, 7), 2: ("Review", 1, False, 7), 3: ("Final", 2, True, 7)})
    controls[1] = field("付款单号", "0001") + [status("已保存 #10 · 0001")]
    assert outcome.context_business_id(3, backend) == "0001"
    before = outcome.observe(3, backend)
    handles.clear()
    handles[1] = ("Order", 0, True, 7)
    controls[1][-1] = status(receipt)
    state, _, details = outcome.verify_action(3, backend, before, "确认")
    assert state == expected
    assert details["business_id"] == "0001"
    assert details["next_window"] == "Order"


@pytest.mark.parametrize("pid,number", [(8,"0001"), (7,"0002")])
def test_reused_owner_or_different_order_cannot_confirm(desktop, pid, number):
    handles, controls, backend = desktop
    handles[2] = ("Final", 1, True, 7)
    controls[1] = field("付款单号", "0001")
    before = outcome.observe(2, backend)
    del handles[2]
    handles[1] = ("Order", 0, True, pid)
    controls[1] = field("付款单号", number) + [status("保存成功")]
    assert outcome.verify_action(2, backend, before, "确认")[0] == "UNVERIFIED"


def test_modeless_dock_returns_only_to_nearest_order(desktop):
    handles, controls, backend = desktop
    handles[2] = ("Second", 1, True, 7)
    controls[1] = field("发运单号", "A")
    controls[2] = field("发运单号", "") + field("运单号", "", .4)
    assert not outcome.context_business_id(2, backend)
    controls[2][1].text = "B"
    before = outcome.observe(2, backend)
    handles[3] = ("Dock", 2, True, 7)
    result, _, details = outcome.verify_action(2, backend, before, "登记")
    assert result == "WINDOW_OPENED" and details["next_window"] == "Dock"
    controls[3] = field("运单号", "008")
    assert outcome.context_business_id(3, backend) == "B"
    before = outcome.observe(3, backend)
    del handles[3]
    controls[1].append(status("保存成功"))
    controls[2][3].text = "008"
    controls[2].append(status("信息已带回，等待保存"))
    result, _, details = outcome.verify_action(3, backend, before, "应用")
    assert result == "BACKFILLED" and details["business_id"] == "B"


@pytest.mark.parametrize("goal,notice,want", [
    ("取消登记", "", "CANCELLED"), ("返回修改", "已返回复核 · 草稿已保留", "CANCELLED"),
    ("取消复核", "已取消复核 · 草稿已保留", "CANCELLED"), ("确认", "", "UNVERIFIED"),
])
def test_close_by_itself_never_proves_submission(desktop, goal, notice, want):
    handles, controls, backend = desktop
    handles[2] = ("Child", 1, True, 7)
    before = outcome.observe(2, backend)
    del handles[2]
    if notice:
        controls[1] = [status(notice)]
    assert outcome.verify_action(2, backend, before, goal)[0] == want


def test_page_change_and_modal_are_separate_from_save(desktop, monkeypatch):
    handles, _, backend = desktop
    monkeypatch.setattr(outcome, "_page", lambda *_: "Start")
    before = outcome.observe(1, backend)
    monkeypatch.setattr(outcome, "_page", lambda *_: "Next")
    result, _, details = outcome.verify_action(1, backend, before, "下一页")
    assert result == "NAVIGATED" and details["active_page"] == "Next"
    assert outcome.verify_action(1, backend, before, "保存")[0] == "UNVERIFIED"
    handles[1] = ("Order", 0, False, 7)
    handles[2] = ("Confirm", 1, True, 7)
    result, _, details = outcome.verify_action(1, backend, before, "提交")
    assert result == "AWAITING_CONFIRMATION" and details["next_window"] == "Confirm"


def test_partially_returned_fields_are_not_verified(desktop):
    handles, controls, backend = desktop
    handles[2] = ("Child", 1, True, 7)
    controls[1] = field("收件人", "") + field("地址", "", .4)
    controls[2] = field("收件人", "甲") + field("地址", "东区", .4)
    before = outcome.observe(2, backend)
    del handles[2]
    controls[1][1].text = "甲"
    controls[1].append(status("信息已回填"))
    assert outcome.verify_action(2, backend, before, "应用")[0] == "UNVERIFIED"


def test_existing_owned_window_renamed_does_not_count_as_new(desktop):
    handles, _, backend = desktop
    handles[2] = ("Before", 1, True, 7)
    before = outcome.observe(1, backend)
    handles[2] = ("After", 1, True, 7)
    assert outcome.verify_action(1, backend, before, "打开")[0] == "UNVERIFIED"


def test_external_process_owner_is_not_part_of_the_chain(desktop):
    handles, controls, backend = desktop
    handles[2] = ("Child", 1, True, 8)
    controls[1] = field("付款单号", "0001")
    assert not outcome.context_business_id(2, backend)
    before = outcome.observe(2, backend)
    del handles[2]
    controls[1].append(status("保存成功"))
    assert outcome.verify_action(2, backend, before, "确认")[0] == "UNVERIFIED"


def test_changed_document_cannot_confirm_even_on_same_window(desktop):
    _, controls, backend = desktop
    controls[1] = field("订单号", "A")
    before = outcome.observe(1, backend)
    controls[1] = field("订单号", "B") + [status("保存成功")]
    assert outcome.verify_action(1, backend, before, "保存")[0] == "UNVERIFIED"
