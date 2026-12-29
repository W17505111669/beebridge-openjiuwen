from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import desktop_auto_agent as desktop


def test_exact_control():
    values = {"id1": "旧值", "id2": "新值", "": ""}
    assert not desktop.verified_value("id1", "新值", values)
    assert not desktop.verified_value("missing", "", values)
    assert not desktop.verified_value("", "", values)
    assert desktop.verified_value("id2", "新值", values)


def test_uia_commit_check_reads_live_value_only_by_exact_id(monkeypatch):
    uia = desktop.desktop_uia
    pattern = SimpleNamespace(IsReadOnly=False)
    node = SimpleNamespace(AutomationId="A", Name="Label", Value="first",
                           IsEnabled=True, GetPattern=lambda *_: pattern)
    monkeypatch.setattr(uia, "is_uia_available", lambda: True)
    monkeypatch.setattr(uia, "auto", SimpleNamespace(
        UIAutomationInitializerInThread=nullcontext, ControlFromHandle=lambda hwnd: object(),
        PatternId=SimpleNamespace(ValuePattern=1),
    ))
    monkeypatch.setattr(uia, "_find_best_uia_control", lambda *args, **kwargs: node)
    monkeypatch.setattr(uia, "_read_uia_control_value", lambda control: control.Value)
    assert desktop._read_uia_values(1, {"uia:A", "uia:B"}) == {"uia:A": "first"}
    node.Value = ""
    assert desktop._read_uia_values(1, {"uia:A"}) == {"uia:A": ""}
    node.IsEnabled = False
    assert desktop._read_uia_values(1, {"uia:A"}) == {}
    node.IsEnabled = True
    pattern.IsReadOnly = True
    assert desktop._read_uia_values(1, {"uia:A"}) == {}


@pytest.mark.parametrize("uia_result", [None, False, True])
def test_selected_edit_must_confirm_its_own_value(monkeypatch, tmp_path, uia_result):
    target = SimpleNamespace(control_id="id1", text="old")
    other = SimpleNamespace(control_id="id2", text="new")
    backend = SimpleNamespace(inspect_controls=lambda hwnd: [target, other])
    agent = desktop.DesktopAutoAgent(backend=backend, skills_root=tmp_path / "skills")
    monkeypatch.setattr(agent, "_inspect_controls_for_hwnd", lambda *args: ([target, other], 0))
    monkeypatch.setattr(agent, "_collect_input_candidates", lambda controls: [(target, "Vendor", True)])
    monkeypatch.setattr(agent, "_set_node_text", lambda *args: uia_result)
    updated, verified = agent._fill_matching_edits(1, {"Vendor": "new"}, set())
    assert updated == {"Vendor": "new"}
    assert verified == {"Vendor": uia_result is True}
