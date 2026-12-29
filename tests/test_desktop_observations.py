"""Interrupted field actions must leave evidence, never replay or undo edits."""
import json
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import desktop_fields, desktop_grid
from test_desktop_hold import DesktopControlNode as Node, agent as agent, desktop


async def run(agent, params):
    return await agent.auto_run(profile_id="demo", title_regex="Demo", goal="Save", params=params)


@pytest.mark.parametrize("failure", ["drift", "exception", "closed", "new_handle", "unchanged"])
async def test_post_edit_failure_reports_only_proven_changes(agent, monkeypatch, failure):
    win = agent.backend
    original = win.inspect_controls
    calls = []

    def inspect(hwnd):
        if calls and failure == "closed":
            raise OSError("PRIVATE-TARGET")
        nodes = original(hwnd)
        if calls and failure == "new_handle":
            nodes[1].control_id = "66"
        if calls:
            nodes[3].text = "正在录入   ·   修改后需重新复核"
        return nodes + [Node("5", "Static", "用途", (.05, .38, .18, .07)),
                        Node("6", "Edit", "", (.25, .38, .35, .07))]

    def write(hwnd, x, y, value):
        calls.append(value)
        if failure != "unchanged":
            win.vendor = value
        if failure in {"exception", "closed"}:
            raise OSError("PRIVATE-TARGET")

    monkeypatch.setattr(win, "inspect_controls", inspect)
    monkeypatch.setattr(win, "set_control_text", write)
    result = await run(agent, {"Vendor": "PRIVATE-FIELD", "用途": "PRIVATE-NEXT"})
    assert result.status == "INPUT_UNVERIFIED" and not result.fields_updated
    assert not win.saved and calls == ["PRIVATE-FIELD"]
    assert "PRIVATE" not in json.dumps(result.to_dict())
    known = failure not in {"closed", "new_handle"}
    changed = (failure != "unchanged") if known else None
    rows = {row["field"]: row for row in result.to_dict()["field_observations"]}
    assert rows["Vendor"] == {"field": "Vendor", "attempted": True, "changed": changed, "verified": changed}
    assert not rows["用途"]["attempted"]
    if failure != "closed":
        await run(agent, {"Vendor": "PRIVATE-FIELD", "用途": "PRIVATE-NEXT"})
        assert not win.saved and calls == ["PRIVATE-FIELD"]


@pytest.mark.parametrize("fault", ["option_drift", "after_notify"])
async def test_choice_change_is_never_reversed_on_drift_or_exception(agent, monkeypatch, fault):
    win = agent.backend
    sent = []

    def inspect(_):
        return [Node("1", "Static", "交付方式", (.05, .2, .18, .07)),
                Node("2", "ComboBox", sent[-1] if sent else "", (.25, .2, .35, .07)),
                Node("3", "Button", "Save", (.45, .75, .18, .08)),
                Node("4", "Static", "正在编辑" if sent and fault == "option_drift" else "待填写",
                     (.05, .50, .20, .07))]

    def select(_, node, value):
        sent.append(value)
        if fault == "after_notify":
            raise OSError("lost acknowledgement")
        return True

    monkeypatch.setattr(win, "inspect_controls", inspect)
    monkeypatch.setattr(desktop_fields, "combo_index", lambda *_: 0)
    monkeypatch.setattr(desktop_fields, "set_combo", select)
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    result = await run(agent, {"交付方式": "送货上门"})
    assert result.status == "INPUT_UNVERIFIED" and sent == ["送货上门"] and not win.saved
    assert result.to_dict()["field_observations"] == [
        {"field": "交付方式", "attempted": True, "changed": True, "verified": True}]


@pytest.mark.parametrize("cell", [False, True], ids=["G09", "G03"])
async def test_grid_stop_keeps_header_and_committed_cell_observations(agent, monkeypatch, cell):
    win = agent.backend
    header, rows, reads = ["", ""], {1: "", 2: ""}, []

    def inspect(_):
        return [Node("1", "Static", "盘点单号", (.05, .2, .18, .07)),
                Node("2", "Edit", header[0], (.25, .2, .35, .07)),
                Node("3", "Static", "仓库", (.05, .36, .18, .07)),
                Node("4", "Edit", header[1], (.25, .36, .35, .07)),
                Node("5", "Button", "Save", (.45, .75, .18, .08)),
                Node("6", "WindowsForms10.Window.8.app.0", "盘点明细", (.05, .47, .8, .24))]

    def read(row):
        reads.append(row)
        return rows[row]

    panel = SimpleNamespace(count=2, key=(7, 1, 6), headers=lambda: tuple(header), status="待录入",
                            read=read, current=lambda: None, write=rows.__setitem__, originals={1: "48"})
    monkeypatch.setattr(win, "inspect_controls", inspect)
    monkeypatch.setattr(win, "set_control_text", lambda _, x, y, v: header.__setitem__(int(y > .33), v))
    monkeypatch.setattr(desktop_grid, "_NativeGrid", lambda *_: panel)
    monkeypatch.setattr(desktop_grid.Grid, "filter_controls", lambda _, controls: controls)
    params = {"盘点单号": "000013", "仓库": "测试仓"}
    if cell:
        params["1行实盘数"] = "46"
    result = await run(agent, params)
    assert result.status == "INPUT_UNVERIFIED" and not win.saved and header == ["000013", "测试仓"]
    assert reads == ([1, 2, 1] if cell else [1, 2])  # no fresh F2/Escape to recover evidence
    observations = result.to_dict()["field_observations"]
    assert {row["field"] for row in observations} == set(params)
    assert all(row["attempted"] and row["verified"] and row["changed"] for row in observations)
