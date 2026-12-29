"""Native tab scope and approval inputs, independent of any particular application."""
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import desktop_tabs as tabs
from packages.openjiuwen_legacy_mcp.desktop_money import risk_reason


@pytest.fixture
def pages():
    return {
        "签约": {"合同编号": "AC-42", "联系人": "甲", "公司": "A"},
        "配送": {"联系人": "乙", "到货日": "2026-03-11"},
        "财务": {"联系人": "丙", "总金额（元）": "63,000.00"},
    }


def test_hidden_charge_reaches_same_policy_before_any_action(pages):
    result = tabs._plan(pages, "签约", 3, {"合同编号": "AC-42", "联系人": "甲"}, "保存")
    assert not result.blocked
    assert result.page == "签约"
    assert result.policy_values == {"财务::总金额（元）": "63,000.00"}
    assert risk_reason(result.policy_values, 50000)


def test_omitted_visible_charge_cannot_escape_the_gate(pages):
    result = tabs._plan(pages, "财务", 3, {"财务::联系人": "丁"}, "确认提交")
    assert result.business_id == "AC-42"
    assert risk_reason(result.policy_values, 50000)


@pytest.mark.parametrize("key", ["联系人", "联系 人", "联系人#1", "签约::联系人", "未知::联系人"])
def test_cannot_replay_single_ambiguous_or_wrong_page_field(pages, key):
    result = tabs._plan(pages, "配送", 3, {key: "甲"}, "下一页")
    assert result.blocked
    assert not result.params


def test_new_business_id_and_current_page_are_verified_independently(pages):
    request = {"签约::合同编号": "AC-43", "签约::联系人": "丁"}
    result = tabs._plan(pages, "签约", 3, request, "下一页")
    assert not result.blocked
    assert result.business_id == "AC-43"
    assert result.params == {"合同编号": "AC-43", "联系人": "丁"}
    assert not result.policy_values


def test_matching_page_qualifier_allows_a_single_repeat(pages):
    result = tabs._plan(pages, "配送", 3, {"配送::联系人": "丁"}, "下一页")
    assert not result.blocked
    assert result.params == {"联系人": "丁"}
    assert result.business_id == "AC-42"


def test_lazy_pages_allow_navigation_but_cannot_bypass_approval(pages):
    del pages["财务"]
    scope = {"到货日": "2026-06-07", "联系人": "丁"}
    result = tabs._plan(pages, "配送", 3, scope, "下一页")
    assert not result.blocked
    assert result.params == scope
    assert tabs._plan(pages, "配送", 3, scope, "保存").blocked


def test_first_page_does_not_prove_single_field_is_unique(pages):
    first = {"签约": pages["签约"]}
    assert tabs._plan(first, "签约", 3, {"联系人": "丁"}, "下一页").blocked
    assert not tabs._plan(first, "签约", 3, {"联系人": "丁", "公司": "B"}, "下一页").blocked


def test_cross_page_request_requires_separate_verified_steps(pages):
    request = {"合同编号": "AC-43", "联系人": "丁", "到货日": "2026-06-07", "总金额（元）": 1}
    result = tabs._plan(pages, "签约", 3, request, "保存")
    assert "分步" in "".join(result.blocked)
    assert not result.params


def test_no_duplicate_counting_of_visible_replacement(pages):
    request = {"联系人": "丁", "总金额（元）": "30000.00"}
    result = tabs._plan(pages, "财务", 3, request, "保存")
    assert not result.blocked
    assert result.params == request
    assert not result.policy_values


def test_ambiguous_duplicate_keys_rejected_before_writing(pages):
    request = {"联系人": "丁", "配送::联系人": "戊", "到货日": "2026-06-07"}
    assert tabs._plan(pages, "配送", 3, request, "下一页").blocked


def test_secondary_tracking_number_does_not_obscure_the_primary_number(pages):
    pages["配送"]["运单号"] = "00000001"
    assert tabs._plan(pages, "财务", 3, {}, "保存").business_id == "AC-42"


def test_known_tab_cannot_fall_back_to_non_tabbed_plan_if_unreadable():
    controls = [SimpleNamespace(class_name="WindowsForms10.SysTabControl32.app.123")]
    assert tabs.plan(11, object(), controls, {}, "保存").blocked
    assert tabs.plan(11, object(), [], {}, "保存") is None


@pytest.fixture
def panel(monkeypatch):
    # Two rows in the same native panel. No screen pixels or visibility assumptions.
    rects = {1: (0, 0, 800, 200), 2: (5, 10, 90, 30), 3: (110, 10, 300, 30),
             4: (5, 60, 90, 30), 5: (110, 60, 300, 30)}
    texts = {2: "经办人", 3: "甲", 4: "待付金额", 5: "72001"}
    user = SimpleNamespace(GetWindowLongW=lambda *_: 0)
    backend = SimpleNamespace(_window_rect=rects.__getitem__, _user32=user)
    monkeypatch.setattr(tabs, "_text", lambda _, h: texts[h])
    return backend, {1: [(3, "edit"), (4, "static"), (2, "static"), (5, "richedit20w")]}


def test_rich_edit_amount_paired_by_geometry_independent_of_child_order(panel):
    backend, groups = panel
    assert tabs._read_page(backend, 1, groups) == {"经办人": "甲", "待付金额": "72001"}


def test_one_readable_input_does_not_prove_orphaned_amount_safe(panel):
    backend, groups = panel
    groups[1].pop()
    with pytest.raises(ValueError):
        tabs._read_page(backend, 1, groups)


def test_truncated_read_does_not_turn_amount_into_zero(monkeypatch):
    reads = iter([5, 0])
    monkeypatch.setattr(tabs, "_send", lambda *_: next(reads))
    with pytest.raises(ValueError):
        tabs._text(None, 11)
