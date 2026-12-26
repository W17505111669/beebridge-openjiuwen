"""Pure adapter tests. No window, system pointer, or external inventory file is touched."""

from types import SimpleNamespace

import pytest

from tests.manual.business import parts


SAMPLE = dict(parts.Parts.sample)
ROW = (
    "<Product><PartNumber>BB-PARTS-001</PartNumber><Price>12.50</Price>"
    "<ItemName>Test bearing</ItemName><SerialNumber>BB-SN-001</SerialNumber>"
    "<Location>RACK-A3</Location></Product>"
)


def _xml(row):
    return ("<NewDataSet>" + row + "</NewDataSet>").encode()


def test_exact_ledger_and_trial_price():
    assert parts._parse_inventory(b"<NewDataSet/>") == []
    assert parts._validate(SAMPLE) == 1250
    assert parts._validate(dict(SAMPLE, price="0.01")) == 1
    rows = parts._parse_inventory(b"\xef\xbb\xbf" + _xml(ROW * 2))
    assert [row["values"] for row in rows] == [SAMPLE] * 2
    assert rows[0]["id"] != rows[1]["id"]
    assert parts._parse_inventory(_xml(ROW)) == rows[:1]


@pytest.mark.parametrize("changes", [
    {"reference": "real"}, {"reference": "BB-PARTS-001\n"}, {"item": " Test bearing"},
    {"item": "<xml>"}, {"serial": "abc"}, {"location": "../"}, {"extra": "x"},
    {"price": "0.00"}, {"price": 0.1}, {"price": "1.1"}, {"price": "0.001"},
])
def test_reject_unexpected_values(changes):
    with pytest.raises(ValueError):
        parts._validate(dict(SAMPLE, **changes))


@pytest.mark.parametrize("raw", [
    b"<Inventory/>", b"<NewDataSet>", b"<NewDataSet><Other/></NewDataSet>",
    b"<!DOCTYPE NewDataSet><NewDataSet/>", b"<NewDataSet>\0</NewDataSet>",
    b"\xff\xfe", b"<NewDataSet/>" + b" " * 262145,
    _xml(ROW.replace("<Product>", '<Product id="2">')),
    _xml(ROW.replace("</Product>", "<Price>99.00</Price></Product>")),
    _xml(ROW.replace("</Product>", "<Description>Other</Description></Product>")),
    _xml(ROW.replace("<Price>12.50</Price>", "")),
    _xml(ROW.replace("RACK-A3", "")),
])
def test_incomplete_or_ambiguous_ledger_refused(raw):
    with pytest.raises(ValueError):
        parts._parse_inventory(raw)


class _Form(parts.Parts):
    def __init__(self):
        self.hwnd, self.pid = 44, 23
        self.instance, self.version = "test-isolated", "fixture"
        self.edits = dict.fromkeys(parts._EDITS, "")
        self.buttons = dict(parts._BUTTONS)
        self.handles = {key: i for i, key in enumerate([*self.edits, *self.buttons], 100)}
        self.stored = []
        self.events = []
        self.selected = None
        self.saves = 0

    def controls(self):
        return dict(self.handles)

    def read(self, aid):
        return self.buttons[aid] if aid in self.buttons else self.edits[aid]

    def window(self, title=None, owner=None):
        assert title == parts._TITLE
        return self.hwnd

    def shot(self, name):
        pass

    def _inventory(self):
        return list(self.stored)

    def click(self, aid, caption):
        assert self.buttons[aid] == caption
        if aid == "btnAdd":
            self.selected = True
        elif aid == "btnSave":
            assert self.selected
            self.saves += 1
            self.stored = parts._parse_inventory(_xml(ROW))
        else:
            raise AssertionError("unexpected button")

    def set(self, aid, value):
        assert self.selected
        self.edits[aid] = value

    def effect(self, action, fn, *, save=False):
        self.events.append((action, save))
        fn()


@pytest.fixture
def form(monkeypatch):
    app = _Form()
    active = None

    def focus(pid, window, edit, *, move):
        nonlocal active
        assert (pid, window) == (app.pid, app.hwnd)
        if move:
            active = edit
        assert edit == active

    monkeypatch.setattr(parts, "_edit_focus", focus)
    return app


def test_each_operator_action_guarded_and_saved_once(form):
    before = form.observe()
    assert before["records"] == [] and form.observe() == before
    assert not form.events
    form.enter(dict(SAMPLE), form.effect, "attempt-one")
    assert form.saves == 1
    assert [name for name, save in form.events if save] == ["parts-save"]
    assert form.events[0] == ("parts-add", False)
    assert form.events[-2] == ("parts-validate", False)
    assert {name for name, _ in form.events if name.startswith("parts-set-")} == {
        "parts-set-" + key for key in SAMPLE
    }
    row, = form.records()
    assert form.matches(row, SAMPLE)
    assert not form.matches(dict(row, id="forged"), SAMPLE)
    assert not form.matches(row, dict(SAMPLE, price="12.51"))
    assert form.key(dict(SAMPLE, price="12.51")) == SAMPLE["reference"]
    with pytest.raises(ValueError):
        form.enter(dict(SAMPLE), form.effect, "attempt-two")
    assert form.saves == 1


@pytest.mark.parametrize("change", ["input", "hwnd", "draft", "button", "ledger", "session", "skip"])
def test_approval_does_not_survive_drift(form, change):
    plan = dict(SAMPLE)

    def effect(action, fn, *, save=False):
        if save:
            if change == "input":
                plan["reference"] = "BB-PARTS-002"
            elif change == "hwnd":
                form.handles["tbPrice"] = 5001
            elif change == "draft":
                form.edits["tbSerialNumber"] = "WRONG"
            elif change == "button":
                form.buttons["btnSave"] = "Remove"
            elif change == "ledger":
                form.stored = parts._parse_inventory(_xml(ROW))
            elif change == "session":
                form.instance = "another-instance"
            else:
                return
        fn()

    with pytest.raises(ValueError):
        form.enter(plan, effect, "attempt-one")
    assert form.saves == 0


def test_no_second_dispatch_even_if_callback_replayed(form):
    def effect(action, fn, *, save=False):
        fn()
        if save:
            fn()

    with pytest.raises(ValueError, match="Repeated"):
        form.enter(dict(SAMPLE), effect, "attempt-one")
    assert form.saves == 1


def test_ui_and_storage_must_agree(form):
    form.stored = parts._parse_inventory(_xml(ROW))
    with pytest.raises(ValueError):
        form.records()
    form.stored = parts._parse_inventory(_xml(ROW * 2))
    with pytest.raises(ValueError):
        form.records()


def test_failed_focus_cannot_dispatch_a_write(form, monkeypatch):
    def reject_focus(*args, **kwargs):
        raise ValueError("Focus unavailable")

    monkeypatch.setattr(parts, "_edit_focus", reject_focus)
    with pytest.raises(ValueError, match="Focus unavailable"):
        form.enter(dict(SAMPLE), form.effect, "attempt-one")
    assert not any(form.edits.values())
    assert form.saves == 0


def test_dropped_binding_is_not_success(form, monkeypatch):
    def click(aid, caption):
        if aid == "btnAdd":
            form.selected = True
        else:
            form.saves += 1
            form.stored = parts._parse_inventory(_xml(ROW.replace("12.50", "11.50")))

    monkeypatch.setattr(form, "click", click)
    with pytest.raises(ValueError, match="does not match"):
        form.enter(dict(SAMPLE), form.effect, "attempt-one")
    assert form.saves == 1


def test_failed_set_stops_before_save(form, monkeypatch):
    monkeypatch.setattr(form, "set", lambda aid, value: None)
    with pytest.raises(ValueError, match="retain value"):
        form.enter(dict(SAMPLE), form.effect, "attempt-one")
    assert form.saves == 0


@pytest.mark.parametrize("notice,button,allowed", [
    (parts._NOTICE, "确定", True), (parts._NOTICE, "OK", True),
    (parts._NOTICE, "Continue", False), ("There are 1 expired items in the database", "OK", False),
])
def test_only_exact_zero_expiry_notice_can_be_acknowledged(notice, button, allowed):
    clicked = []
    dialog = SimpleNamespace(
        hwnd=123, controls=lambda: {"2": 100, "65535": 101}, window=lambda title: 123,
        read={"2": button, "65535": notice}.__getitem__,
        click=lambda aid, caption: clicked.append((aid, caption)),
    )
    if allowed:
        parts.Parts.ready(dialog)
        assert clicked == [("2", button)]
    else:
        with pytest.raises(ValueError):
            parts.Parts.ready(dialog)
        assert not clicked
