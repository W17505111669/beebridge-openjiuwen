"""Native UI boundary tests. No live desktops or process discovery in unit tests."""
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import nocode_native as native


def test_window_must_be_one_main_or_its_enabled_modal():
    main = native._Window(1, 0, True, "Frame", "Main")
    popup = native._Window(2, 1, True, "Form", "Editor")
    disabled = replace(main, enabled=False)
    assert native._active([main]) == main
    assert native._active([popup, disabled]) == popup
    for unknown in (
        [], [disabled], [popup], [main, popup], [main, replace(popup, owner=0)],
        [disabled, replace(popup, owner=3)], [disabled, popup, replace(popup, hwnd=3)],
        [disabled, replace(popup, klass="#32770")],
    ):
        with pytest.raises(ValueError):
            native._active(unknown)


@pytest.mark.parametrize("label", ["ＰＡＳＳＷＯＲＤ", "txtPin", " API-Key", "验证码", "访问令牌", "银行卡号", "txtPwd"])
def test_sensitive_metadata_excluded_before_reading(label):
    assert native._sensitive(label)
    assert not native._sensitive("Shipping")


def test_listview_description_must_show_every_column_once_in_order():
    headers = ["Article", "Count", "Unit"]
    assert native._details(headers, "Pen", "Count: 04, Unit: box") == ["Pen", "04", "box"]
    for desc in ("", "Unit: box, Count: 04", "Count: 04", "Count: a, Unit: b, Unit: box"):
        with pytest.raises(ValueError):
            native._details(headers, "Pen", desc)


def test_grid_excludes_hidden_rows_and_retains_empty_headers():
    def cell(name, column, row=None, hidden=False, password=False):
        return SimpleNamespace(
            Name=name, AutomationId="", ControlTypeName="HeaderControl" if row is None else "EditControl",
            ProcessId=44, IsEnabled=True, IsPassword=password, IsOffscreen=hidden,
            BoundingRectangle=SimpleNamespace(left=column * 50, top=0 if row is None else 30,
                                              right=(column + 1) * 50, bottom=20 if row is None else 50),
            GetPattern=lambda token: SimpleNamespace(Row=row, Column=column, Value=name,
                                                     RowSpan=1, ColumnSpan=1),
            GetFirstChildControl=lambda: None,
        )
    titles = [cell("Item", 0), cell("Count", 1)]
    values = [cell("0001", 0, 0), cell("02", 1, 0)]
    values[0].GetNextSiblingControl = lambda: values[1]
    values[1].GetNextSiblingControl = lambda: None
    line = SimpleNamespace(ProcessId=44, IsPassword=False, IsOffscreen=False, ControlTypeName="CustomControl",
                           IsEnabled=True, Name="Row", AutomationId="",
                           BoundingRectangle=SimpleNamespace(left=0, top=30, right=100, bottom=50),
                           GetFirstChildControl=lambda: values[0], GetNextSiblingControl=lambda: None)
    pattern = SimpleNamespace(RowCount=0, ColumnCount=2,
                              GetColumnHeaders=lambda: titles)
    grid = SimpleNamespace(GetPattern=lambda token: pattern,
                           GetFirstChildControl=lambda: line if pattern.RowCount else None)

    def read():
        return native._grid(grid, 44, (0, 0, 100, 60))

    assert read() == (["Item", "Count"], [], True)
    pattern.RowCount = 1
    assert read() == (["Item", "Count"], [["0001", "02"]], True)
    values[1].IsOffscreen = True
    assert read() == (["Item", "Count"], [], False)
    values[1].IsOffscreen = False
    values[1].ProcessId = 99
    with pytest.raises(ValueError):
        read()
    values[1].ProcessId = 44
    titles[0].Name = "Password"
    with pytest.raises(ValueError):
        read()


@pytest.fixture
def subject(monkeypatch):
    state = SimpleNamespace(
        stamp=10, clicks=[], opens=0, closes=0, echo=True, frames=[], rect=(0, 0, 300, 240), dirty=False,
        windows=[native._Window(1, 0, True, "Frame", "Main")],
        tables=[dict(id="x", label="Entries", headers=["Item"], rows=[], complete=True)],
        fields=[
            native._Field("a", 2, 1, 0, "text", "Reference", "001"),
            native._Field("b", 3, 1, 0, "select", "Units", "kg", ("kg", "g")),
            native._Field("c", 4, 1, 3, "check", "Open", "false"),
            native._Field("d", 5, 1, 0, "button", "Append", ""),
        ],
    )

    @contextmanager
    def launch():
        state.opens += 1
        try:
            yield 101, object()
        finally:
            state.closes += 1

    class Desktop:
        def __init__(self, pid, handle):
            assert pid == 101

        def identity(self):
            return state.stamp

        def windows(self):
            return state.windows

        def inspect(self, window, tables):
            return list(state.fields), state.tables if tables else []

        def capture_scope(self, window):
            if state.dirty:
                raise ValueError("native_sensitive")
            return state.rect, (1, 2, 3)

        def paint(self, window, rect):
            state.frames.append((window.hwnd, rect))
            if hasattr(state, "change"):
                state.change()
            return b"synthetic PNG"

        def act(self, window, field, value):
            state.clicks.append((field.hwnd, value))
            if state.echo:
                state.fields[state.fields.index(field)] = replace(field, value=value)

    monkeypatch.setattr(native, "_Windows", Desktop)
    state.driver = native.NativeDriver(launch)
    yield state
    state.driver.close()


def test_restart_invalidates_previous_scan_and_closes_owned_launch_once(subject):
    d = subject.driver
    old = d.scan()
    d.restart()
    assert (subject.opens, subject.closes) == (2, 1)
    with pytest.raises(ValueError):
        d.perform("a", "new")
    assert old == d.scan()
    d.close()
    d.close()
    assert subject.closes == 2
    with pytest.raises(ValueError):
        d.scan()


@pytest.mark.parametrize("change", ["pid_reuse", "new_window", "new_hwnd", "duplicate", "renamed", "disabled", "value"])
def test_drift_prevents_any_dispatch(subject, change):
    d = subject.driver
    d.scan()
    field = subject.fields[0]
    if change == "pid_reuse":
        subject.stamp += 1
    elif change == "new_window":
        subject.windows[0] = replace(subject.windows[0], hwnd=555)
    elif change == "duplicate":
        subject.fields.append(replace(field, hwnd=333))
    else:
        mutation = {"new_hwnd": {"hwnd": 42}, "renamed": {"label": "Other"},
                    "disabled": {"enabled": False}, "value": {"value": "changed"}}
        subject.fields[0] = replace(field, **mutation[change])
    with pytest.raises(ValueError):
        d.perform("a", "02")
    assert not subject.clicks


def test_only_scanned_choices_are_actionable_and_values_exact(subject):
    d = subject.driver
    with pytest.raises(ValueError):
        d.perform("a", "02")
    for key, value in [("x", ""), ("b", "G"), ("c", "yes"), ("d", "save"), ("a", "x\0foo")]:
        d.scan()
        with pytest.raises(ValueError):
            d.perform(key, value)
    assert not subject.clicks
    for key, value in [("a", "002"), ("b", "g"), ("c", "true"), ("d", "")]:
        d.scan()
        d.perform(key, value)
    assert subject.clicks == [(2, "002"), (3, "g"), (4, "true"), (5, "")]
    assert [f["value"] for f in d.scan()["controls"]] == ["002", "g", "true", ""]


def test_unconfirmed_action_never_retried(subject):
    subject.echo = False
    subject.driver.scan()
    with pytest.raises(ValueError):
        subject.driver.perform("a", "01")
    assert subject.clicks == [(2, "01")]


@pytest.mark.parametrize("label", ["Delete", "Print", "支付", "＆Export…", "Re-fund", "重 置", "Upload"])
def test_destructive_or_external_actions_are_unavailable(label):
    assert native._dangerous(label)
    assert not native._dangerous("Create record")


def test_clipped_and_overlaid_fields_are_excluded_before_value_read():
    bounds = (0, 0, 500, 300)
    field = (10, 12, 110, 32)
    objects = {1: bounds, 2: field, 3: (15, 12, 115, 32), 4: (95, 5, 145, 50)}
    parents = {2: 1, 3: 1, 4: 1}
    assert not native._clear(2, 1, parents, objects)
    del parents[3]
    assert native._clear(2, 1, parents, objects)
    parents[2] = 4
    assert not native._clear(2, 1, parents, objects)


def test_mutating_the_payload_does_not_change_driver_authority(subject):
    d = subject.driver
    screen = d.scan()
    screen["controls"][1]["options"].append("unauthorized")
    with pytest.raises(ValueError):
        d.perform("b", "unauthorized")
    assert not subject.clicks


@pytest.mark.parametrize("change", ["other_field", "table", "added_button"])
def test_changes_elsewhere_in_the_form_invalidate_a_previously_scanned_button(subject, change):
    subject.driver.scan()
    if change == "other_field":
        subject.fields[0] = replace(subject.fields[0], value="002")
    elif change == "table":
        subject.tables[0]["rows"].append(["unexpected"])
    else:
        subject.fields.append(replace(subject.fields[3], id="z", hwnd=42))
    with pytest.raises(ValueError):
        subject.driver.perform("d", "")
    assert not subject.clicks


def test_invalid_handle_releases_the_launcher_resource(monkeypatch):
    released = []

    @contextmanager
    def bad_launch():
        try:
            yield 90, object()
        finally:
            released.append(True)

    class BrokenDesktop:
        def __init__(self, pid, handle):
            raise OSError("sensitive details from the provider")

    monkeypatch.setattr(native, "_Windows", BrokenDesktop)
    with pytest.raises(ValueError, match="native_launch_failed"):
        native.NativeDriver(bad_launch)
    assert released == [True]


def test_no_button_on_an_unknown_owned_window(subject):
    main = replace(subject.windows[0], enabled=False)
    popup = native._Window(50, main.hwnd, True, "Nonstandard", "Confirm")
    subject.windows = [main, popup]
    subject.fields = [subject.fields[-1]]
    with pytest.raises(ValueError):
        subject.driver.scan()
    assert not subject.clicks


def test_capture_requires_explicit_request_and_a_current_scan(subject):
    d = subject.driver
    with pytest.raises(ValueError):
        d.capture()
    d.scan()
    assert subject.frames == []
    assert d.capture() == b"synthetic PNG"
    assert subject.frames == [(1, (0, 0, 300, 240))]
    d.perform("a", "002")
    with pytest.raises(ValueError):
        d.capture()
    assert len(subject.frames) == 1


@pytest.mark.parametrize("source", ["field", "option", "table"])
def test_capture_rejects_sensitive_structured_values_even_if_provider_omits_them(subject, source):
    if source == "field":
        subject.fields[0] = replace(subject.fields[0], value="Account number")
    elif source == "option":
        subject.fields[1] = replace(subject.fields[1], options=("kg", "Token"))
    else:
        subject.tables[0]["rows"].append(["Token: example"])
    subject.driver.scan()
    with pytest.raises(ValueError, match="native_sensitive"):
        subject.driver.capture()
    assert not subject.frames


@pytest.mark.parametrize("condition", ["process", "dialog", "password", "huge", "empty"])
def test_no_render_for_unsafe_or_unbound_view(subject, condition):
    d = subject.driver
    d.scan()
    if condition == "process":
        subject.stamp += 1
    if condition == "dialog":
        subject.windows.append(native._Window(20, 1, True, "#32770", "Question"))
    if condition == "password":
        subject.dirty = True
    if condition == "huge":
        subject.rect = (0, 0, 30000, 16000)
    if condition == "empty":
        subject.rect = (100, 200, 100, 99)
    with pytest.raises(ValueError):
        d.capture()
    assert not subject.frames


@pytest.mark.parametrize("condition", ["process", "size", "sensitive", "field"])
def test_image_discarded_if_window_changes_during_render(subject, condition):
    d = subject.driver
    d.scan()

    def change():
        if condition == "process":
            subject.stamp += 1
        elif condition == "size":
            subject.rect = (0, 0, 300, 250)
        elif condition == "sensitive":
            subject.dirty = True
        else:
            subject.fields[0] = replace(subject.fields[0], value="drift")

    subject.change = change
    with pytest.raises(ValueError):
        d.capture()
    assert len(subject.frames) == 1
    with pytest.raises(ValueError):
        d.perform("d", "")
    assert not subject.clicks


def test_parent_scope_distinguishes_same_geometry_and_blocks_embedded_grid_editor():
    desktop = object.__new__(native._Windows)
    desktop.pid = 33
    parent = SimpleNamespace(ProcessId=33, NativeWindowHandle=10, IsPassword=False, IsEnabled=True,
                             ControlTypeName="PaneControl", AutomationId="section_one")
    desktop.gui = SimpleNamespace(GetParent=lambda h: 1, GetWindowRect=lambda h: (20, 20, 300, 260),
                                  GetClassName=lambda h: "WindowsForms10.Window.8.app.0.random",
                                  IsWindowEnabled=lambda h: True)
    desktop.auto = SimpleNamespace(ControlFromHandle=lambda h: parent)
    desktop._guard = lambda root, hwnd: None
    first = desktop._branch(1, 10, (0, 0, 800, 600))
    parent.AutomationId = "section_two"
    second = desktop._branch(1, 10, (0, 0, 800, 600))
    assert first[0] != second[0] and first[1] and second[1]
    parent.IsEnabled = False
    assert desktop._branch(1, 10, (0, 0, 800, 600))[1] is False
    parent.IsEnabled = True
    parent.ControlTypeName = "TableControl"
    assert desktop._branch(1, 10, (0, 0, 800, 600)) is None


def test_sensitive_account_field_does_not_suppress_an_accounting_app():
    assert native._sensitive("Account number")
    assert not native._sensitive("Accounting")


@pytest.mark.parametrize("label", ["UserName", "cc-name", "用户名", "cc_security_code"])
def test_credentials_are_not_field_candidates(label):
    assert native._sensitive(label)


@pytest.mark.parametrize("label", ["btnApprove", "Authorise", "Authorize", "Sign In", "Login", "审批", "授权", "批准", "Save and pay"])
def test_dangerous_metadata_is_blocked_even_if_caption_is_save(label):
    assert native._dangerous(label)


@pytest.mark.parametrize("kind,aid,option", [
    ("button", "btnApprove", ""),
    ("edit", "txtAuthorization", ""),
    ("combobox", "mode", "Clear all"),
    ("combobox", "mode", "重置"),
])
def test_action_metadata_and_all_options_checked_before_a_control_is_offered(kind, aid, option):
    desktop = object.__new__(native._Windows)
    desktop.pid = 33
    role = {"button": "ButtonControl", "edit": "EditControl", "combobox": "ComboBoxControl"}[kind]
    node = SimpleNamespace(ProcessId=33, NativeWindowHandle=2, IsPassword=False, IsEnabled=True,
                           IsOffscreen=False, ControlTypeName=role, AutomationId=aid, Name="Save")
    desktop.gui = SimpleNamespace(GetParent=lambda h: 1, GetWindowRect=lambda h: (20, 20, 300, 60),
                                  GetClassName=lambda h: kind if h == 2 else "Frame",
                                  IsWindowEnabled=lambda h: True, GetWindowLong=lambda h, n: 0,
                                  GetDlgCtrlID=lambda h: 42)
    desktop.auto = SimpleNamespace(ControlFromHandle=lambda h: node)
    desktop._guard = lambda root, hwnd: None
    desktop._owned = lambda hwnd: True
    desktop._send = lambda hwnd, msg: 0
    desktop._read = lambda hwnd: "Save"
    desktop._combo = lambda hwnd, style: ("Normal", ("Normal", option))
    root = native._Window(1, 0, True, "Frame", "Main")
    assert desktop._control(root, 2, (0, 0, 400, 240), "test", True, True) is None


def test_partial_overlay_on_first_row_blocks_table():
    parents = {2: 1, 3: 1}
    rects = {1: (0, 0, 400, 300), 2: (0, 0, 200, 200), 3: (10, 20, 180, 40)}
    assert not native._clear(2, 1, parents, rects, full=True)
    rects[3] = (201, 20, 320, 40)
    assert native._clear(2, 1, parents, rects, full=True)
