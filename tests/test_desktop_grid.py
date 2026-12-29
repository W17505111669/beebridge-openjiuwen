"""The inventory grid must prove cell identity and commit before saving a document."""
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import desktop_grid as grid


class Inventory:
    def __init__(self):
        self.count = 4
        self.key = (42, 10, 11)
        self.header = ("", "")
        self.rows = {1: "", 2: "3", 3: "0", 4: ""}
        self.calls = []
        self.active = None
        self.status = "待录入"

    def headers(self):
        return self.header

    def current(self):
        return self.active

    def read(self, row):
        self.calls.append(("read", row))
        return self.rows[row]

    def write(self, row, value):
        self.calls.append(("write", row))
        if self.active:
            assert self.active == row
            self.active = None
        self.rows[row] = value


HEAD = {"盘点单号": "PD-1", "仓库": "东仓"}
CELLS = {"第 1 行实盘数": "6", "4行实盘数": "0"}


@pytest.fixture
def inventory(monkeypatch):
    panel = Inventory()
    monkeypatch.setattr(grid, "_NativeGrid", lambda *args: panel)
    monkeypatch.setattr(grid, "_confirmed", {})
    return panel


def make(params):
    surface = SimpleNamespace(class_name="WindowsForms10.Window.8.app.1", text="盘点明细",
                              control_id="11", visible=True, enabled=True)
    return grid.plan(10, None, [surface], params, "保存盘点")


def test_unrelated_window_ignored():
    assert grid.plan(10, None, [], HEAD, "保存") is None


@pytest.mark.parametrize("bad", [{"5行实盘数": "2"}, {"2行实盘数": "-1"}, {"1行账面数": "6"},
                                  {"1行实盘数": "7"}, {"2行实盘数": "1000000"}, {"48": "4"}])
def test_invalid_inputs_and_duplicate_coordinates_never_touch_grid(inventory, bad):
    task = make({**HEAD, **CELLS, **bad})
    assert task.blocked
    assert not task.verify()
    assert not inventory.calls


def test_use_open_editor_and_confirm_all_values_before_save(inventory):
    inventory.active = 4
    task = make({**HEAD, **CELLS})
    assert task.params == HEAD and not task.blocked and not inventory.calls
    assert task.apply() == dict.fromkeys(CELLS, True)
    assert inventory.calls[0] == ("write", 4)
    inventory.header = tuple(HEAD.values())
    assert task.verify()
    inventory.rows[2] = "9"
    assert not task.verify()


def test_first_prefilled_grid_allowed_but_switch_requires_every_row(inventory):
    inventory.rows.update({1: "1", 4: "4"})
    task = make(HEAD)
    assert not task.blocked
    task.apply()
    inventory.header = tuple(HEAD.values())
    assert task.verify()
    task.committed()
    inventory.calls.clear()
    for key in HEAD:
        changed = {**HEAD, key: "另一张单或仓库"}
        assert make(changed).blocked
        assert make({**changed, **CELLS}).blocked
        assert not make({**changed, **CELLS, "2行实盘数": 3, "3行实盘数": 0}).blocked
    inventory.header = ("", "")
    assert make({**HEAD, "仓库": "另一仓"}).blocked
    assert not inventory.calls


def test_switch_blocked_from_live_headers_without_session_memory(inventory):
    inventory.header = ("OLD", "东仓")
    assert make(HEAD).blocked
    inventory.header = ("PD-1", "另一仓")
    assert make(HEAD).blocked
    assert not inventory.calls


def test_conflicting_save_receipt_requires_full_grid_even_after_restart(inventory):
    inventory.header = tuple(HEAD.values())
    inventory.status = "已保存 #1   ·   OLD   ·   4 行盘点明细"
    assert make(HEAD).blocked
    assert not inventory.calls


def test_unsafe_editor_or_row_drift_prevents_writing(inventory):
    inventory.active = 1
    task = make({**HEAD, **CELLS})
    inventory.active = 4
    assert not any(task.apply().values())
    assert task.blocked and not inventory.calls


def test_disabled_surface_never_prompts_normal_field_fallback(inventory):
    surface = SimpleNamespace(class_name="WindowsForms10.Window.8.app.1", text="盘点明细",
                              control_id="11", visible=True, enabled=False)
    task = grid.plan(10, None, [surface], HEAD, "保存盘点")
    assert task.blocked
    assert not inventory.calls


def test_missing_row_invalidates_save(inventory):
    task = make(HEAD)
    task.apply()
    inventory.header = tuple(HEAD.values())
    assert not task.verify()
    assert task.blocked


def test_pending_unrequested_editor_cannot_be_lost(inventory):
    inventory.active = 2
    assert make({**HEAD, **CELLS}).blocked
    assert not inventory.calls


def test_failed_commit_never_counts_as_readback(inventory):
    inventory.write = lambda *_: None
    task = make({**HEAD, **CELLS})
    assert not all(task.apply().values())
    assert task.blocked and not task.verify()
