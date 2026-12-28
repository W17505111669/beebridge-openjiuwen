"""Exercise NativeDriver.scan/perform against a small in-memory UIA tree."""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import nocode_native as native


class Node:
    ProcessId = 101
    IsPassword = IsOffscreen = False
    IsEnabled = True
    next = None

    def __init__(self, role, name, rect, hwnd=0, aid=""):
        self.ControlTypeName, self.Name = role, name
        self.NativeWindowHandle, self.AutomationId = hwnd, aid
        x, y, right, bottom = rect
        self.BoundingRectangle = SimpleNamespace(left=x, top=y, right=right, bottom=bottom)
        self.children, self.patterns = [], {}

    def add(self, *children):
        for child in children:
            if self.children:
                self.children[-1].next = child
            self.children.append(child)

    def GetFirstChildControl(self):
        return next(iter(self.children), None)

    def GetNextSiblingControl(self):
        return self.next

    def GetPattern(self, kind):
        return self.patterns.get(kind)


class Value:
    IsReadOnly = False
    Role = 29
    Value = "(null)"

    def __init__(self, callback, index):
        self.callback, self.index = callback, index

    def SetValue(self, value, waitTime):
        return self.callback(self.index, value)


@pytest.fixture
def desk(monkeypatch):
    desktop = object.__new__(native._Windows)
    desktop.pid = 101
    desktop._drafts = {}
    rects = {1: (100, 50, 600, 450), 2: (110, 125, 500, 245), 3: (110, 60, 550, 100)}
    root = Node("WindowControl", "Example", rects[1], 1, "Form")
    grid = Node("TableControl", "DataGridView", rects[2], 2, "Details")
    tools = Node("ToolBarControl", "", rects[3], 3, "Actions")
    root.add(grid, tools)
    nodes = {1: root, 2: grid, 3: tools}
    state = SimpleNamespace(cells=[], clicks=[], grid=grid, tools=tools, native=True, echo=True)
    headers = [Node("HeaderControl", name, (150 + c * 100, 130, 250 + c * 100, 150))
               for c, name in enumerate(["Item", "Quantity"])]
    state.headers = headers
    pattern = SimpleNamespace(RowCount=2, ColumnCount=2, GetColumnHeaders=lambda: headers)
    grid.patterns = {native._GRID: pattern, native._TABLE: pattern}

    def set_cell(index, value):
        state.clicks.append((index, value))
        if state.echo:
            state.cells[index].patterns[native._VALUE].Value = value
        return True

    state.rows = []
    for r in range(2):
        top = 150 + r * 25
        line = Node("CustomControl", f"Row {r}", (120, top, 480, top + 25))
        line.patterns[native._LEGACY] = SimpleNamespace(Role=28, Value="(null);(null)")
        for c in range(2):
            left = 150 + c * 100
            cell = Node("EditControl", f"{headers[c].Name} Row {r}", (left, top, left + 100, top + 25))
            value = Value(set_cell, len(state.cells))
            cell.patterns = {native._ITEM: SimpleNamespace(Row=r, Column=c, RowSpan=1, ColumnSpan=1),
                             native._VALUE: value, native._LEGACY: value}
            line.add(cell)
            state.cells.append(cell)
        grid.add(line)
        state.rows.append(line)
    for i, name in enumerate(["Save", "Delete", "Preview"]):
        button = Node("ButtonControl", name, (120 + i * 100, 65, 210 + i * 100, 95))
        invoke = SimpleNamespace(Invoke=lambda waitTime, name=name: state.clicks.append(name) is None)
        button.patterns = {10000: invoke, native._LEGACY: SimpleNamespace(Role=43)}
        tools.add(button)
    root_window = native._Window(1, 0, True, "Frame", "Example")
    desktop.identity = lambda: 12
    desktop.windows = lambda: [root_window]
    desktop._owned = lambda h: h in nodes
    desktop._guard = lambda root, hwnd: None
    desktop.auto = SimpleNamespace(ControlFromHandle=nodes.get, UIAutomationInitializerInThread=nullcontext)
    desktop.gui = SimpleNamespace(
        EnumChildWindows=lambda h, cb, data: [cb(i, data) for i in (2, 3)],
        GetParent=lambda h: 1, GetWindowRect=rects.get, GetWindowLong=lambda h, n: 0,
        GetClassName=lambda h: "WindowsForms10.Window.8.app.0.host" if state.native else "Window",
        IsWindowEnabled=lambda h: True, IsWindowVisible=lambda h: True, GetDlgCtrlID=lambda h: h,
    )
    monkeypatch.setattr(native, "_Windows", lambda pid, h: desktop)
    state.driver = native.NativeDriver(lambda: nullcontext((101, object())))
    yield state
    state.driver.close()


def _fields(desk):
    return {f["label"]: f for f in desk.driver.scan()["controls"]}


@pytest.mark.parametrize("source",["rich","value","document"])
def test_external_capture_rejects_unlisted_prefilled_child_before_paint(desk,source):
    ui=desk.driver._ui
    root=ui.auto.ControlFromHandle(1)
    child=Node("DocumentControl" if source=="document" else "EditControl","Address",(130,300,460,330),
               4 if source=="rich" else 0,"extra")
    root.add(child)
    if source=="rich":
        original=ui.gui.GetWindowRect
        ui.gui.GetWindowRect=lambda h: (130,300,460,330) if h==4 else original(h)
        ui.gui.EnumChildWindows=lambda h,cb,data:[cb(i,data) for i in (2,3,4)]
        ui.gui.GetClassName=lambda h:"RichEdit20W" if h==4 else "WindowsForms10.Window.8.app.0.host"
        ui._send=lambda *args:0
        ui._read=lambda hwnd:"Example Road"
    if source=="value":
        child.patterns[native._VALUE]=SimpleNamespace(Value="Example Road")
    desk.driver.scan()
    ui.paint=lambda *args:pytest.fail("inadmissible content must stop before rendering")
    with pytest.raises(ValueError):
        desk.driver.capture_blank()


def test_nonempty_title_is_admitted_only_if_it_matches_and_is_masked(desk):
    from io import BytesIO
    from PIL import Image
    ui=desk.driver._ui
    bar=Node("TitleBarControl","",(100,50,600,90))
    ui.auto.ControlFromHandle(1).add(bar)
    bar.patterns[native._VALUE]=SimpleNamespace(Value="Example")
    def paint(*args):
        output=BytesIO()
        Image.new("RGB",(500,400),"blue").save(output,"PNG")
        return output.getvalue()
    ui.paint=paint
    desk.driver.scan()
    png=desk.driver.capture_blank()
    masked=Image.open(BytesIO(png))
    assert masked.getpixel((90,39))!=(0,0,255) and masked.getpixel((90,66))==(0,0,255)
    bar.patterns[native._VALUE].Value="Another target"
    with pytest.raises(ValueError):
        desk.driver.capture_blank()


def test_external_blank_grid_can_have_an_aggregate_header_but_not_a_data_value(desk):
    from test_win_register_grid import _register
    _register(desk)
    desk.rows[-1].patterns[native._LEGACY].Value="(null);(null)"
    top=desk.grid.children[0]
    top.patterns[native._LEGACY]=SimpleNamespace(Role=28,Value="Item;Quantity")
    desk.driver._ui.paint=lambda *args:b"verified synthetic image"
    desk.driver.scan()
    assert desk.driver.capture_blank()==b"verified synthetic image"
    top.patterns[native._LEGACY].Value=top.Name
    desk.driver.scan()
    assert desk.driver.capture_blank()==b"verified synthetic image"
    top.patterns[native._LEGACY].Value="Item;Hidden data"
    desk.driver.scan()
    with pytest.raises(ValueError):
        desk.driver.capture_blank()


def test_fixed_empty_details_are_independent_controls_with_cell_metadata_and_geometry(desk):
    screen = desk.driver.scan()
    assert not screen["tables"]
    fields = _fields(desk)
    assert list(fields) == ["Save", "Preview", "Details [1] Item", "Details [1] Quantity",
                            "Details [2] Item", "Details [2] Quantity"]
    entry = fields["Details [2] Item"]
    assert entry["cell"] == dict(row=2, column=1, header="Item")
    assert entry["kind"] == "text" and entry["value"] == "" and entry["enabled"]
    assert entry["box"] == pytest.approx([0.1, 0.3125, 0.2, 0.0625])
    assert fields["Save"]["box"] == pytest.approx([0.04, 0.0375, 0.18, 0.075])
    entry["cell"]["row"] = 1
    entry["box"][0] = 0.99
    desk.driver.perform(entry["id"], "苹果")
    desk.driver.perform(_fields(desk)["Details [1] Quantity"]["id"], "001")
    desk.driver.perform(_fields(desk)["Save"]["id"], "")
    assert desk.clicks == [(2, "苹果"), (1, "001"), "Save"]
    assert _fields(desk)["Details [2] Item"]["value"] == "苹果"
    assert not desk.driver.scan()["tables"]


@pytest.mark.parametrize("mode", [
    "existing", "readonly", "mixed", "hidden", "merged", "cell_button", "foreign", "password",
    "control_overlay", "wrong_column", "duplicate_header", "shifted_header", "new_row",
    "access_mismatch", "native", "disabled", "ambiguous_blank", "unknown_legacy", "sensitive_header",
    "sensitive_cell", "sensitive_id", "extra_header", "clipped_column",
    "disabled_row", "wrong_row_bounds", "button_header", "sensitive_row", "disabled_header",
])
def test_untrusted_or_occupied_grids_never_offer_fields(desk, mode):
    cell = desk.cells[-1]
    if mode == "existing":
        cell.patterns[native._VALUE].Value = "old"
    elif mode == "readonly":
        for item in desk.cells:
            item.patterns[native._VALUE].IsReadOnly = True
    elif mode == "mixed":
        cell.patterns[native._VALUE].IsReadOnly = True
    elif mode == "hidden":
        cell.IsOffscreen = True
    elif mode == "merged":
        cell.patterns[native._ITEM].RowSpan = 2
    elif mode == "cell_button":
        cell.ControlTypeName = "ButtonControl"
    elif mode == "foreign":
        cell.ProcessId = 77
    elif mode == "password":
        cell.IsPassword = True
    elif mode == "control_overlay":
        cell.add(Node("EditControl", "", (250, 175, 350, 200)))
    elif mode == "wrong_column":
        cell.patterns[native._ITEM].Column = 0
    elif mode == "duplicate_header":
        desk.headers[1].Name = "ITEM"
    elif mode == "shifted_header":
        desk.headers[1].BoundingRectangle.left += 40
    elif mode == "new_row":
        desk.rows[-1].patterns[native._LEGACY].Value = "(Create New)"
    elif mode == "access_mismatch":
        cell.patterns[native._LEGACY] = SimpleNamespace(Role=29, Value="old")
    elif mode == "native":
        desk.native = False
    elif mode == "disabled":
        cell.IsEnabled = False
    elif mode == "ambiguous_blank":
        cell.patterns[native._VALUE].Value = " "
    elif mode == "unknown_legacy":
        del cell.patterns[native._LEGACY]
    elif mode == "sensitive_header":
        desk.headers[1].Name = "Password"
    elif mode == "sensitive_cell":
        cell.Name = "Password"
    elif mode == "sensitive_id":
        cell.AutomationId = "txtPIN"
    elif mode == "extra_header":
        desk.headers.insert(0, Node("HeaderControl", "Extra", (125, 130, 149, 150)))
    elif mode == "clipped_column":
        desk.headers[1].BoundingRectangle.right = 580
    elif mode == "disabled_row":
        desk.rows[-1].IsEnabled = False
    elif mode == "wrong_row_bounds":
        desk.rows[-1].BoundingRectangle = desk.rows[0].BoundingRectangle
    elif mode == "button_header":
        desk.headers[-1].ControlTypeName = "ButtonControl"
    elif mode == "sensitive_row":
        desk.rows[0].Name = "PIN"
    elif mode == "disabled_header":
        desk.headers[0].IsEnabled = False
    screen = desk.driver.scan()
    assert not any(f.get("cell") for f in screen["controls"])
    if mode in ("existing", "readonly"):
        assert screen["tables"][0]["rows"]
    if mode in ("hidden", "merged", "cell_button", "foreign", "password", "control_overlay",
                "wrong_column", "duplicate_header", "shifted_header", "access_mismatch", "sensitive_header",
                "sensitive_cell", "sensitive_id", "extra_header", "clipped_column",
                "wrong_row_bounds", "button_header", "sensitive_row"):
        assert not screen["tables"][0]["complete"]


def test_existing_or_changed_grid_cannot_be_reclassified_in_same_session(desk):
    cell = desk.cells[0].patterns[native._VALUE]
    cell.Value = "prior"
    assert desk.driver.scan()["tables"]
    cell.Value = "(null)"
    assert all("cell" not in f for f in _fields(desk).values())


def test_draft_cannot_turn_into_ledger_or_reauthorize_after_drift(desk):
    entry = _fields(desk)["Details [1] Item"]
    desk.cells[-1].patterns[native._VALUE].Value = "external edit"
    with pytest.raises(ValueError):
        desk.driver.perform(entry["id"], "replacement")
    assert not desk.clicks
    assert not any(t["complete"] for t in desk.driver.scan()["tables"])
    desk.cells[-1].patterns[native._VALUE].Value = "(null)"
    assert all("cell" not in f for f in _fields(desk).values())


@pytest.mark.parametrize("change", ["cell_value", "legacy_value", "description", "help"])
def test_image_never_rendered_for_sensitive_uia_content(desk, change):
    if change == "cell_value":
        desk.cells[0].patterns[native._VALUE].Value = "Token: synthetic"
    elif change == "legacy_value":
        desk.rows[0].patterns[native._LEGACY].Value = "API key: synthetic"
    elif change == "description":
        desk.rows[0].patterns[native._LEGACY].Description = "信用卡号"
    else:
        desk.rows[0].HelpText = "Password"
    paint = []
    desk.driver._ui.paint = lambda *_: paint.append(True)
    desk.driver.scan()
    with pytest.raises(ValueError):
        desk.driver.capture()
    assert not paint


def test_sensitive_metadata_stops_capture_before_querying_text(desk):
    reads = []

    class Protected:
        @property
        def Value(self):
            reads.append(True)
            return "hidden"

    child = Node("EditControl", "Password", (10, 10, 30, 30))
    child.patterns[native._VALUE] = Protected()
    desk.tools.add(child)
    desk.driver.scan()
    with pytest.raises(ValueError):
        desk.driver.capture()
    assert not reads


@pytest.mark.parametrize("attribute", ["Name", "AutomationId", "HelpText", "IsEnabled", "BoundingRectangle"])
def test_capture_scope_detects_drift_in_non_hwnd_uia_nodes(desk, attribute):
    row = desk.rows[0]

    def paint(*_):
        if attribute == "BoundingRectangle":
            row.BoundingRectangle.right += 3
        elif attribute == "IsEnabled":
            row.IsEnabled = False
        else:
            setattr(row, attribute, "Other")
        return b"image"

    ui = desk.driver._ui
    ui.paint = lambda *_: b"stable"
    desk.driver.scan()
    assert desk.driver.capture() == b"stable"
    ui.paint = paint
    with pytest.raises(ValueError):
        desk.driver.capture()


def test_unconfirmed_grid_write_is_not_repeated(desk):
    entry = _fields(desk)["Details [1] Item"]
    desk.echo = False
    with pytest.raises(ValueError):
        desk.driver.perform(entry["id"], "unknown")
    assert desk.clicks == [(0, "unknown")]
    assert not any(f.get("cell") for f in _fields(desk).values())


def test_grid_cannot_rewrite_an_occupied_cell_or_write_a_blank_marker(desk):
    key = _fields(desk)["Details [1] Item"]["id"]
    for value in ("", " ", "(null)"):
        desk.driver.scan()
        with pytest.raises(ValueError):
            desk.driver.perform(key, value)
    desk.driver.scan()
    desk.driver.perform(key, "123")
    desk.driver.scan()
    with pytest.raises(ValueError):
        desk.driver.perform(key, "another")
    assert desk.clicks == [(0, "123")]


def test_toolbar_revalidates_all_fields_at_final_dispatch(desk, monkeypatch):
    entry = _fields(desk)["Save"]
    ui = desk.driver._ui
    inspect = ui._inspect
    calls = []

    def drift(window, tables):
        calls.append(1)
        if len(calls) == 2:
            desk.cells[0].patterns[native._VALUE].Value = "unexpected"
        return inspect(window, tables)

    monkeypatch.setattr(ui, "_inspect", drift)
    with pytest.raises(ValueError):
        desk.driver.perform(entry["id"], "")
    assert not desk.clicks


@pytest.fixture
def report():
    view = Node("ListControl", "Articles", (10, 15, 580, 210), 2)
    head = Node("HeaderControl", "", (14, 20, 578, 50), 3)
    head.add(Node("HeaderItemControl", "Part", (14, 20, 134, 45)),
             Node("HeaderItemControl", "Count", (134, 20, 254, 45)),
             Node("HeaderItemControl", "Unit", (254, 20, 374, 45)))
    view.add(head)
    for n, code in enumerate(["A01", "B02"]):
        item = Node("ListItemControl", code, (14, 45 + n * 20, 374, 65 + n * 20))
        item.patterns[native._LEGACY] = SimpleNamespace(Role=34, Description="Count: 01, Unit: box")
        view.add(item)
    case = SimpleNamespace(view=view, head=head, style=1, count=[2, 2], columns=[3, 3])
    desktop = object.__new__(native._Windows)
    desktop.pid = 101
    desktop._guard = lambda top, h: None
    desktop._send = lambda hwnd, msg: {0x1004: case.count, 0x1200: case.columns}[msg].pop(0)
    desktop.gui = SimpleNamespace(GetParent=lambda h: 2, GetAncestor=lambda h, n: 1,
                                  GetClassName=lambda h: "SysHeader32", GetWindowLong=lambda h, n: case.style)
    case.read = lambda: desktop._list(view, 2, "syslistview32", (10, 15, 580, 210))
    return case


def test_report_requires_visible_header_and_all_rows(report):
    assert report.read() == (["Part", "Count", "Unit"], [["A01", "01", "box"], ["B02", "01", "box"]], True)


@pytest.mark.parametrize("mode", ["hidden_header", "missing_header", "subcontrol", "overlap", "count",
                                  "columns", "wrong_role", "owner_data", "owner_draw", "icon_view"])
def test_no_complete_listview_for_virtual_ambiguous_or_changed_rows(report, mode):
    item = report.view.children[-1]
    if mode == "hidden_header":
        report.head.IsOffscreen = True
    elif mode == "missing_header":
        report.head.children[0].ControlTypeName = "ButtonControl"
    elif mode == "subcontrol":
        item.add(Node("ButtonControl", "Old", (15, 65, 80, 85)))
    elif mode == "overlap":
        item.BoundingRectangle.top -= 5
    elif mode == "count":
        report.count[-1] += 1
    elif mode == "columns":
        report.columns[-1] += 1
    elif mode == "wrong_role":
        item.patterns[native._LEGACY].Role = 43
    elif mode == "owner_data":
        report.style |= 0x1000
    elif mode == "owner_draw":
        report.style |= 0x400
    elif mode == "icon_view":
        report.style = 0
    try:
        _, _, complete = report.read()
    except ValueError:
        return
    assert not complete


@pytest.mark.parametrize("change", ["danger", "hidden", "disabled", "duplicate", "overlap",
                                     "toggle", "invoke", "role", "different_pid", "hwnd"])
def test_toolbar_buttons_must_keep_a_unique_visible_bound_invoke_target(desk, change):
    entry = _fields(desk)["Save"]
    button = desk.tools.children[0]
    if change == "danger":
        button.AutomationId = "btnPay"
    elif change == "hidden":
        button.IsOffscreen = True
    elif change == "disabled":
        button.IsEnabled = False
    elif change == "duplicate":
        desk.tools.children[-1].Name = "Save"
    elif change == "overlap":
        desk.tools.children[-1].BoundingRectangle = button.BoundingRectangle
    elif change == "toggle":
        button.patterns[native._TOGGLE] = object()
    elif change == "invoke":
        del button.patterns[10000]
    elif change == "role":
        button.patterns[native._LEGACY].Role = 12
    elif change == "different_pid":
        button.ProcessId = 77
    elif change == "hwnd":
        button.NativeWindowHandle = 1
    with pytest.raises(ValueError):
        desk.driver.perform(entry["id"], "")
    assert not desk.clicks
