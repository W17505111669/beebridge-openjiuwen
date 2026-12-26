"""Process-bound Win32/UI Automation driver for the isolated recorder.

The launcher owns the process, desktop and application identity. This module
knows no executables, paths or target profiles.
"""
from __future__ import annotations

import ctypes
from collections import Counter
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, replace
from hashlib import sha256
from io import BytesIO
import json
import re
import struct
from threading import get_ident
from time import monotonic, sleep
import unicodedata

# UIA pattern IDs. Keep Windows imports local so plans can be inspected offline.
_VALUE, _GRID, _ITEM, _TABLE, _TOGGLE, _LEGACY = 10002, 10006, 10007, 10012, 10015, 10018
_INVOKE, _EXPAND = 10000, 10005
_MAX_ROWS, _MAX_COLS, _MAX_TEXT = 256, 64, 4096


def _require(ok, reason="native_unsafe"):
    if not ok:
        raise ValueError(reason)


def _sensitive(text):
    normal = unicodedata.normalize("NFKC", text or "")
    words = re.sub(r"([a-z])([A-Z])", r"\1 \2", normal).casefold()
    compact = re.sub(r"[\W_]", "", words)
    return bool(re.search(
        r"password|passcode|passwd|passphrase|secret|credential|apikey|privatekey|accesskey|token|"
        r"username|userid|creditcard|cardnumber|ccnumber|ccname|ccexp|cccsc|ccsecuritycode|"
        r"bank|account(?!ing)|cvv|cvc|pwd|onetimecode|"
        r"用户名|密码|口令|密钥|令牌|验证码|银行|信用卡|身份证|账号|账户",
        compact,
    ) or re.search(r"(?:^|[\W_]|txt|input)(?:pin(?:code)?|otp|ssn)\d*(?:$|[\W_])", words))


def _dangerous(label):
    compact = re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", label).casefold())
    return bool(re.search(
        r"delete|destroy|discard|reset|remove|erase|clear|wipe|truncate|cancel|purge|dropall|uninstall|"
        r"signout|logout|revoke|refund|transfer|checkout|pay|upload|download|export|import|print|"
        r"approv|authori[zs]|signin|login|salary|dispatch|email|"
        r"审批|授权|批准|登录|删除|抹除|移除|重置|清空|清除|撤销|作废|注销|退出|支付|付款|收款|"
        r"转账|退款|导入|导出|下载|上传|打印|发薪|工资",
        compact,
    ))


def _id(*parts):
    payload = json.dumps(parts, ensure_ascii=True, separators=(",", ":"))
    return "n" + sha256(payload.encode("ascii")).hexdigest()[:32]


@dataclass(frozen=True)
class _Window:
    hwnd: int
    owner: int
    enabled: bool
    klass: str
    title: str


@dataclass(frozen=True)
class _Field:
    id: str
    hwnd: int
    parent: int
    style: int
    kind: str
    label: str
    value: str
    options: tuple[str, ...] = ()
    enabled: bool = True
    box: tuple[float, float, float, float] | None = None
    cell: tuple[int, int, str] | None = None
    tool: bool = False

    def public(self):
        item = dict(id=self.id, kind=self.kind, label=self.label, value=self.value,
                    options=list(self.options), enabled=self.enabled)
        if self.box:
            item["box"] = list(self.box)
        if self.cell:
            row, column, header = self.cell
            item["cell"] = dict(row=row, column=column, header=header)
        return item


@dataclass
class _Draft:
    """Expected values belong to a single initially blank grid in this process."""
    values: dict[str, str]
    revoked: bool = False


def _active(windows):
    roots = [w for w in windows if not w.owner]
    _require(len(roots) == 1, "native_ambiguous_root")
    root = roots[0]
    if len(windows) == 1 and root.enabled:
        return root
    owned = [w for w in windows if w.owner == root.hwnd and w.enabled]
    # Standard message boxes, file and credential dialogs are never forms.
    _require(not root.enabled and len(windows) == 2 and len(owned) == 1
             and owned[0].klass != "#32770", "native_unexpected_dialog")
    return owned[0]


def _inside(box, outer):
    x, y, right, bottom = box
    return outer[0] <= x < right <= outer[2] and outer[1] <= y < bottom <= outer[3]


def _capture_size(rect):
    left, top, right, bottom = rect
    width, height = right - left, bottom - top
    _require(1 < width <= 8192 and 1 < height <= 8192 and width * height <= 16_777_216,
             "native_capture_bounds")
    return width, height


def _clear(hwnd, root, parents, rects, *, full=False):
    """Reject clipping, an obscured center, or a broken ancestor chain."""
    box = rects[hwnd]
    x, y = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
    current = hwnd
    for _ in range(32):
        parent = parents.get(current)
        if parent not in rects or not _inside(box, rects[parent]):
            return False
        for sibling, container in parents.items():
            if sibling != current and container == parent:
                left, top, right, bottom = rects[sibling]
                if full and max(left, box[0]) < min(right, box[2]) and max(top, box[1]) < min(bottom, box[3]):
                    return False
                if left <= x < right and top <= y < bottom:
                    return False
        if parent == root:
            return True
        current = parent
    return False


def _visible(item, pid, bounds):
    _require(item and item.ProcessId == pid and not item.IsPassword)
    if item.IsOffscreen:
        return False
    return _inside(_rect(item), bounds)


def _rect(item):
    box = item.BoundingRectangle
    return box.left, box.top, box.right, box.bottom


def _box(rect, window):
    """Normalized window coordinates for annotation only. Never used for input."""
    _require(_inside(rect, window))
    x, y, w, h = _relative(rect, window)
    width, height = window[2] - window[0], window[3] - window[1]
    return x / width, y / height, w / width, h / height


def _caption(value):
    return unicodedata.normalize("NFKC", value).strip().casefold()


def _text(value):
    _require(isinstance(value, str) and len(value) <= _MAX_TEXT and "\0" not in value)
    return value


def _headers(items, pid, bounds):
    _require(len(items) <= _MAX_COLS)
    titles, seen = [], set()
    last = bounds[0]
    for item in items:
        _require(_visible(item, pid, bounds) and item.ControlTypeName in ("HeaderControl", "HeaderItemControl")
                 and not _sensitive(item.AutomationId))
        title = _text(item.Name)
        key = _caption(title)
        left, _, right, _ = _rect(item)
        _require(key and not _sensitive(title) and key not in seen and left >= last - 1 and right > last)
        last = right
        seen.add(key)
        titles.append(title)
    return titles


def _grid(control, pid, bounds, editors=None):
    """Only actual GridPattern cells with matching coordinates and visible headers."""
    grid = control.GetPattern(_GRID)
    table = control.GetPattern(_TABLE)
    _require(grid and table)
    h, w = grid.RowCount, grid.ColumnCount
    _require(0 <= h and 0 <= w <= _MAX_COLS)
    columns = table.GetColumnHeaders()
    headers = _headers(columns, pid, bounds)
    if not headers or w != len(headers) or h > _MAX_ROWS or w * h > 2048:
        return headers, [], False
    # Walk presented children. Some WinForms providers fail inside Grid.GetItem.
    rows, cells = [], []
    writable = (editors is not None and 2 <= h <= 12 and 2 <= w and w * h <= 48
                and all(col.IsEnabled for col in columns))
    last = max(_rect(col)[3] for col in columns)
    for line in _children(control, pid, _MAX_ROWS + 8):
        if line.ControlTypeName == "ScrollBarControl":
            if line.IsOffscreen:
                continue
            return headers, rows, False
        if line.ControlTypeName not in ("CustomControl", "DataItemControl") or not _visible(line, pid, bounds):
            return headers, rows, False
        _require(not _sensitive(line.Name) and not _sensitive(line.AutomationId))
        writable = writable and line.IsEnabled
        left, y, right, end = _rect(line)
        row, titles = [], 0
        for cell in _children(line, pid, _MAX_COLS + 1):
            if cell.ControlTypeName in ("HeaderControl", "HeaderItemControl"):
                _require(not row and _visible(cell, pid, bounds))
                titles += 1
                continue
            if not _visible(cell, pid, bounds):
                return headers, rows, False
            index = cell.GetPattern(_ITEM)
            _require(index and index.Row == len(rows) and index.Column == len(row) < w
                     and index.RowSpan == index.ColumnSpan == 1 and titles <= 1
                     and cell.ControlTypeName in ("EditControl", "TextControl")
                     and not _sensitive(cell.Name) and not _sensitive(cell.AutomationId)
                     and not cell.GetFirstChildControl())
            rect = _rect(cell)
            col = _rect(columns[len(row)])
            _require(abs(rect[0] - col[0]) <= 1 and abs(rect[2] - col[2]) <= 1 and rect[1] >= last - 1
                     and left - 1 <= rect[0] and rect[2] <= right + 1
                     and abs(y - rect[1]) <= 1 and abs(end - rect[3]) <= 1)
            if row:
                _require(abs(top - rect[1]) <= 1 and abs(bottom - rect[3]) <= 1)
            else:
                top, bottom = rect[1], rect[3]
            legacy = cell.GetPattern(_LEGACY)
            pattern = cell.GetPattern(_VALUE)
            value = pattern or legacy
            _require(value)
            text = _text(value.Value)
            _require(not legacy or legacy.Value == text)
            if writable:
                writable = bool(pattern and not pattern.IsReadOnly and legacy and legacy.Role == 29
                                and cell.ControlTypeName == "EditControl" and cell.IsEnabled
                                and not cell.NativeWindowHandle
                                and not any(_dangerous(t) for t in
                                            (cell.Name or "", cell.AutomationId or "", headers[len(row)])))
                cells.append((len(rows), len(row), rect, pattern))
            row.append(text)
        if row:
            _require(len(row) == w and len(rows) < h)
            if writable and all(v in ("", "(null)") for v in row):
                # A provider's special "Create New" row is not a fixed draft.
                record = line.GetPattern(_LEGACY)
                writable = bool(record and record.Role == 28 and record.Value == ";".join(row))
            rows.append(row)
            last = bottom
        else:
            _require(not rows and titles in (w, w + 1))
    _require((h, w) == (grid.RowCount, grid.ColumnCount)
             and _headers(table.GetColumnHeaders(), pid, bounds) == headers)
    if writable and len(rows) == h:
        editors.extend(cells)
    return headers, rows, len(rows) == h


def _check_frame_values(fields, tables):
    """Check structured content even when UIA does not expose the same child twice."""
    for field in fields.values():
        _require(not any(_sensitive(t) for t in (field.label, field.value, *field.options)), "native_sensitive")
    for table in tables:
        _require(not _sensitive(table["label"]) and not any(map(_sensitive, table["headers"]))
                 and not any(_sensitive(v) for row in table["rows"] for v in row), "native_sensitive")


def _frame_node(ctrl, count):
    """Bind all visible UIA metadata and accessible values to one render, without retaining text."""
    _require(not ctrl.IsPassword, "native_sensitive")
    labels = ctrl.Name, ctrl.AutomationId, getattr(ctrl, "HelpText", "")
    _require(not any(_sensitive(_text(t or "")) for t in labels), "native_sensitive")
    value = ctrl.GetPattern(_VALUE)
    legacy = ctrl.GetPattern(_LEGACY)
    texts = (value.Value if value else "", getattr(legacy, "Value", ""), getattr(legacy, "Description", ""))
    _require(not any(_sensitive(_text(t or "")) for t in texts), "native_sensitive")
    return _id(count, ctrl.NativeWindowHandle, ctrl.ControlTypeName, ctrl.IsEnabled, _rect(ctrl), labels, texts)


def _details(headers, name, desc):
    """Strict MSAA report-view representation. No guessing missing cells."""
    row = [_text(name)]
    if len(headers) > 1:
        parts = _text(desc).split(", ")
        _require(len(parts) == len(headers) - 1)
        for title, part in zip(headers[1:], parts, strict=True):
            prefix = title + ": "
            _require(part.startswith(prefix))
            row.append(part[len(prefix):])
    return row


def _children(control, pid, maximum):
    child = control.GetFirstChildControl()
    while child:
        _require(maximum > 0 and child.ProcessId == pid and not child.IsPassword)
        yield child
        maximum -= 1
        child = child.GetNextSiblingControl()


class NativeDriver:
    """One trusted launcher and one thread per driver. No automatic redispatch."""

    def __init__(self, launch):
        self._thread = get_ident()
        self._launch = launch
        self._stack = None
        self._open()

    def _open(self):
        self._last = None
        with ExitStack() as stack:
            pid, handle = stack.enter_context(self._launch())
            try:
                _require(type(pid) is int and pid > 0 and handle)
                self._ui = _Windows(pid, handle)
                self._stamp = self._ui.identity()
            except Exception:
                raise ValueError("native_launch_failed") from None
            self._stack = stack.pop_all()

    def _live(self):
        _require(get_ident() == self._thread and self._stack is not None, "native_session_closed")

    def _window(self):
        self._live()
        _require(self._ui.identity() == self._stamp, "native_process_changed")
        window = _active(self._ui.windows())
        _require(window.title.strip() and not _sensitive(window.title), "native_unidentified_window")
        return window

    def _observe(self, tables):
        window = self._window()
        fields, lists = self._ui.inspect(window, tables)
        _require(window == self._window(), "native_window_changed")
        by_id = {field.id: field for field in fields}
        _require(len(fields) == len(by_id) and len({t["id"] for t in lists}) == len(lists),
                 "native_ambiguous")
        if window.owner or window.klass == "#32770":
            _require(any(f.kind != "button" and f.enabled for f in fields), "native_unexpected_dialog")
        return window, by_id, lists

    def scan(self):
        self._live()
        self._last = None
        try:
            window, fields, tables = self._observe(True)
            self._last = window, fields, deepcopy(tables)
            return dict(title=window.title, controls=[f.public() for f in fields.values()], tables=tables)
        except ValueError:
            raise
        except Exception:
            raise ValueError("native_scan_failed") from None

    def perform(self, control_id, value):
        self._live()
        previous, self._last = self._last, None
        try:
            _require(previous and isinstance(control_id, str) and control_id in previous[1], "native_not_scanned")
            _text(value)
            window, fields, tables = self._observe(True)
            field = fields.get(control_id)
            _require((window, fields, tables) == previous and field and field.enabled,
                     "native_control_changed")
            if field.kind == "button":
                _require(value == "")
            elif field.kind == "select":
                _require(field.options.count(value) == 1)
            elif field.kind == "check":
                _require(value in ("true", "false"))
            else:
                _require(field.kind == "text")
                if field.cell:
                    _require(value.strip() and value != "(null)" and field.value in ("", value),
                             "native_cell_occupied")
            if field.kind != "button" and field.value == value:
                return
            if field.cell or field.tool:
                self._ui.act(window, field, value, snapshot=(fields, tables))
            else:
                self._ui.act(window, field, value)
            if field.kind != "button":
                after, current, updated = self._observe(bool(field.cell))
                expected = replace(field, value=value)
                if field.cell:
                    _require(after == window and current == {**fields, control_id: expected}
                             and updated == tables, "native_readback_failed")
                else:
                    _require(after == window and current.get(control_id) == expected,
                             "native_readback_failed")
        except ValueError:
            raise
        except Exception:
            raise ValueError("native_action_failed") from None

    def capture(self) -> bytes:
        """Explicit, read-only assistance. A frame is never an action target."""
        self._live()
        previous, self._last = self._last, None
        try:
            _require(previous and self._observe(True) == previous, "native_not_scanned")
            window = previous[0]
            _check_frame_values(previous[1], previous[2])
            scope = self._ui.capture_scope(window)
            _capture_size(scope[0])
            _require(self._window() == window, "native_window_changed")
            png = self._ui.paint(window, scope[0])
            _require(self._window() == window and self._ui.capture_scope(window) == scope
                     and self._observe(True) == previous, "native_window_changed")
            self._last = previous
            return png
        except ValueError:
            raise
        except Exception:
            raise ValueError("native_capture_failed") from None

    def restart(self):
        self._live()
        self.close()
        self._open()

    def close(self):
        _require(get_ident() == self._thread, "native_wrong_thread")
        stack, self._stack, self._last = self._stack, None, None
        if stack is not None:
            stack.close()


def _class(klass):
    # Windows Forms appends process-specific class registration suffixes.
    parts = klass.casefold().split(".")
    return parts[1] if parts[0] == "windowsforms10" and len(parts) > 1 else klass.casefold()


def _relative(rect, outer):
    x, y, right, bottom = rect
    return x - outer[0], y - outer[1], right - x, bottom - y


class _Windows:
    """Use only HWNDs in the launcher's live process on the calling desktop."""

    def __init__(self, pid, handle):
        import uiautomation as auto
        import win32event
        import win32gui
        import win32process

        self.auto, self.gui = auto, win32gui
        self.proc, self.event = win32process, win32event
        self.pid, self.handle = pid, handle
        self._drafts = {}
        self.identity()
        self._starting = True

    def identity(self):
        _require(self.proc.GetProcessId(self.handle) == self.pid
                 and self.event.WaitForSingleObject(self.handle, 0) == 258, "native_process_ended")
        return self.proc.GetProcessTimes(self.handle)["CreationTime"]

    def _owned(self, hwnd):
        return self.proc.GetWindowThreadProcessId(hwnd)[1] == self.pid

    def windows(self):
        g = self.gui
        result = []

        def visit(hwnd, _):
            if self._owned(hwnd) and g.IsWindowVisible(hwnd):
                _require(not g.IsIconic(hwnd))
                result.append(_Window(hwnd, g.GetWindow(hwnd, 4), bool(g.IsWindowEnabled(hwnd)),
                                      g.GetClassName(hwnd), g.GetWindowText(hwnd)))

        if self._starting:
            self._starting = False
            self.event.WaitForInputIdle(self.handle, 4000)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                self.identity()
                g.EnumWindows(visit, None)
                if result:
                    sleep(0.15)
                    result.clear()
                    break
                sleep(0.05)
        g.EnumWindows(visit, None)
        return result

    def _guard(self, top, hwnd):
        g = self.gui
        _require(self._owned(hwnd) and g.IsWindowVisible(hwnd)
                 and g.IsChild(top, hwnd) and g.GetAncestor(hwnd, 2) == top)

    def _send(self, hwnd, message, wparam=0, lparam=0):
        _require(self._owned(hwnd))
        # Abort on hang or destruction, with no fallback gesture on timeout.
        ok, result = self.gui.SendMessageTimeout(hwnd, message, wparam, lparam, 0x22, 1000)
        _require(ok, "native_message_timeout")
        return ctypes.c_ssize_t(result).value

    def _read(self, hwnd):
        buf = ctypes.create_unicode_buffer(_MAX_TEXT + 2)
        count = self._send(hwnd, 0xD, len(buf), ctypes.addressof(buf))  # WM_GETTEXT
        _require(0 <= count <= _MAX_TEXT)
        return _text(buf.value)

    def _combo(self, hwnd, style):
        # Owner-drawn combo boxes without CBS_HASSTRINGS return item data.
        _require(not (style & 0x30) or style & 0x200)
        count = self._send(hwnd, 0x146)  # CB_GETCOUNT
        _require(0 <= count <= _MAX_ROWS)
        options = []
        for i in range(count):
            length = self._send(hwnd, 0x149, i)  # CB_GETLBTEXTLEN
            _require(0 <= length <= _MAX_TEXT)
            buf = ctypes.create_unicode_buffer(_MAX_TEXT + 1)
            _require(self._send(hwnd, 0x148, i, ctypes.addressof(buf)) == length)
            options.append(_text(buf.value))
        pos = self._send(hwnd, 0x147)  # CB_GETCURSEL
        _require(self._send(hwnd, 0x146) == count and -1 <= pos < count)
        value = self._read(hwnd)
        _require(pos < 0 or options[pos] == value)
        return value, tuple(options)

    def _check(self, ctrl, hwnd, style):
        pattern = ctrl.GetPattern(_TOGGLE)
        if pattern:
            state = pattern.ToggleState
        else:
            _require(style & 15 in (2, 3))
            state = self._send(hwnd, 0xF0)  # BM_GETCHECK
        _require(state in (0, 1))
        return "true" if state else "false"

    def _list(self, ctrl, hwnd, klass, bounds):
        # Cross-check the provider against the native count. Never scroll.
        report = klass == "syslistview32"
        style = self.gui.GetWindowLong(hwnd, -16)
        if report:
            # LVS_REPORT, no hidden header, owner draw or virtual backing.
            _require(style & 3 == 1 and not style & (0x4000 | 0x400 | 0x1000))
        else:
            # LBS_NODATA, LBS_MULTICOLUMN, LBS_OWNERDRAWFIXED / VARIABLE.
            _require(not style & (0x2000 | 0x200 | 0x30))
        count_msg = 0x1004 if report else 0x18B
        count = self._send(hwnd, count_msg)
        _require(count >= 0)
        headers, rows = [], []
        done = True
        bottom = bounds[1]
        for item in _children(ctrl, self.pid, _MAX_ROWS + 8):
            if item.ControlTypeName == "HeaderControl":
                _require(report and _visible(item, self.pid, bounds))
                header = item.NativeWindowHandle
                self._guard(self.gui.GetAncestor(hwnd, 2), header)
                _require(not headers and not rows and self.gui.GetParent(header) == hwnd
                         and _class(self.gui.GetClassName(header)) == "sysheader32")
                cells = list(_children(item, self.pid, _MAX_COLS))
                _require(cells and len(cells) == self._send(header, 0x1200)
                         and all(cell.ControlTypeName == "HeaderItemControl" for cell in cells))
                headers = _headers(cells, self.pid, bounds)
                bottom = max(_rect(cell)[3] for cell in cells)
            elif item.ControlTypeName == "ListItemControl":
                if not _visible(item, self.pid, bounds) or len(rows) >= _MAX_ROWS:
                    done = False
                    break
                _require((not report or headers) and _rect(item)[1] >= bottom - 1 and not item.GetFirstChildControl())
                bottom = _rect(item)[3]
                desc = None
                if report:
                    legacy = item.GetPattern(_LEGACY)
                    _require(legacy and legacy.Role == 34)
                    desc = legacy.Description
                rows.append(_details(headers, item.Name, desc))
            elif item.ControlTypeName == "ScrollBarControl":
                if not item.IsOffscreen:
                    done = False
            else:
                done = False
        if not headers:
            _require(klass == "listbox")
            headers = ["Item"]
        elif self._send(header, 0x1200) != len(headers):  # HDM_GETITEMCOUNT
            done = False
        return headers, rows, (done and count == len(rows) and self._send(hwnd, count_msg) == count
                               and self.gui.GetWindowLong(hwnd, -16) == style)

    def _branch(self, root, parent, bounds):
        """Bind nested fields to their section. Grid editors are never standalone inputs."""
        g, path, enabled = self.gui, [], True
        while parent != root:
            _require(len(path) < 32)
            self._guard(root, parent)
            ctrl = self.auto.ControlFromHandle(parent)
            _require(ctrl and ctrl.ProcessId == self.pid and ctrl.NativeWindowHandle == parent)
            role, aid = ctrl.ControlTypeName, ctrl.AutomationId or ""
            if (role in ("ComboBoxControl", "TableControl", "DataGridControl", "ListControl", "ToolBarControl")
                    or ctrl.IsPassword or _sensitive(aid) or _dangerous(aid)):
                return None
            enabled = enabled and bool(g.IsWindowEnabled(parent) and ctrl.IsEnabled)
            path.append((_class(g.GetClassName(parent)), role, "" if aid == str(parent) else aid,
                         _relative(g.GetWindowRect(parent), bounds)))
            parent = g.GetParent(parent)
        return tuple(path), enabled

    def _toolbar(self, ctrl, host, signature, rect, bounds):
        """Only direct UIA push buttons on the named toolbar, never menus or title bars."""
        children = [item for item in _children(ctrl, self.pid, 128) if not item.IsOffscreen]
        labels = Counter(_caption(item.Name or "") for item in children)
        rects = [_rect(item) for item in children]
        for i, a in enumerate(rects):
            _require(_inside(a, rect))
            for b in rects[:i]:
                # Adjacent DPI-rounded edges can share a single pixel.
                _require(min(a[2], b[2]) - max(a[0], b[0]) <= 1
                         or min(a[3], b[3]) - max(a[1], b[1]) <= 1)
        tools = []
        for index, (item, box) in enumerate(zip(children, rects, strict=True)):
            if (item.ControlTypeName != "ButtonControl" or item.NativeWindowHandle
                    or not item.IsEnabled or item.GetFirstChildControl()):
                continue
            aid = item.AutomationId or ""
            title = _text(item.Name or "").strip()
            if (not title or labels[_caption(title)] != 1 or _sensitive(title) or _sensitive(aid)
                    or _dangerous(title) or _dangerous(aid)):
                continue
            legacy = item.GetPattern(_LEGACY)
            invoke = item.GetPattern(_INVOKE)
            if (not invoke or not legacy or legacy.Role != 43 or item.GetPattern(_TOGGLE)
                    or item.GetPattern(_EXPAND)):
                continue
            identity = _id("tool", signature, index, aid, title, _relative(box, bounds))
            tools.append((_Field(identity, *host, "button", title, "", box=_box(box, bounds), tool=True),
                          invoke))
        return tools

    def _details_fields(self, host, signature, label, bounds, headers, rows, editors):
        """Classify once. A ledger can never become a draft or vice versa."""
        hwnd = host[0]
        if hwnd not in self._drafts:
            blank = {v for row in rows for v in row}
            if not editors or blank not in ({""}, {"(null)"}):
                self._drafts[hwnd] = None
        if self._drafts.get(hwnd, False) is None:
            return None
        fields, observed = [], {}
        for r, c, rect, pattern in editors:
            text = rows[r][c]
            key = _id("cell", signature, len(rows), headers, r, c, _relative(rect, bounds))
            observed[key] = text
            cell = r + 1, c + 1, headers[c]
            title = _text(f"{label} [{r + 1}] {headers[c]}")
            item = _Field(key, *host, "text", title, "" if text == "(null)" else text,
                          box=_box(rect, bounds), cell=cell)
            fields.append((item, pattern))
        draft = self._drafts.setdefault(hwnd, _Draft(observed))
        if draft.revoked or draft.values != observed:
            draft.revoked = True
            return []
        return fields

    def _control(self, window, hwnd, bounds, scope, tables, parent_enabled):
        g = self.gui
        self._guard(window.hwnd, hwnd)
        klass = _class(g.GetClassName(hwnd))
        if klass not in ("window", "button", "edit", "combobox", "listbox", "syslistview32", "toolbarwindow32"):
            return None
        rect = g.GetWindowRect(hwnd)
        if not _inside(rect, bounds):
            return None
        parent = g.GetParent(hwnd)
        _require(self._owned(parent))
        parent_class = _class(g.GetClassName(parent))
        if parent_class in ("combobox", "syslistview32", "listbox", "toolbarwindow32"):
            return None
        style = g.GetWindowLong(hwnd, -16)
        if klass == "edit" and style & 0x20:  # ES_PASSWORD
            return None
        ctrl = self.auto.ControlFromHandle(hwnd)
        _require(ctrl and ctrl.NativeWindowHandle == hwnd and ctrl.ProcessId == self.pid)
        if ctrl.IsOffscreen or ctrl.IsPassword:
            return None
        role = ctrl.ControlTypeName
        aid, name = ctrl.AutomationId or "", ctrl.Name or ""
        if _sensitive(aid) or _sensitive(name) or _dangerous(aid) or _dangerous(name):
            return None
        if aid == str(hwnd) or (aid.isdecimal() and g.GetClassName(hwnd).startswith("WindowsForms10.")):
            aid = ""
        native_id = g.GetDlgCtrlID(hwnd)
        if native_id in (hwnd, -1, 0):
            native_id = None
        signature = (scope, klass, role, aid, native_id, _relative(rect, bounds))
        enabled = bool(parent_enabled and g.IsWindowEnabled(hwnd) and ctrl.IsEnabled)
        host = hwnd, parent, style
        if role == "ToolBarControl" and klass in ("window", "toolbarwindow32"):
            if not enabled:
                return None
            try:
                return self._toolbar(ctrl, host, signature, rect, bounds)
            except Exception:
                return None
        if role in ("TableControl", "DataGridControl") or klass in ("listbox", "syslistview32"):
            if not tables:
                return None
            try:
                if klass in ("listbox", "syslistview32"):
                    headers, rows, complete = self._list(ctrl, hwnd, klass, rect)
                else:
                    editors = []
                    eligible = enabled and aid and g.GetClassName(hwnd).startswith("WindowsForms10.")
                    headers, rows, complete = _grid(ctrl, self.pid, rect, editors if eligible else None)
                    fields = self._details_fields(host, signature, aid, bounds, headers, rows, editors)
                    if fields is not None:
                        return fields
            except Exception:
                # An unavailable provider, a sensitive header or an ambiguous
                # record is never evidence for an empty or complete list.
                draft = self._drafts.setdefault(hwnd, None)
                if draft:
                    draft.revoked = True
                    return None
                headers, rows, complete = [], [], False
            return dict(id=_id("table", signature), label=aid or "Table",
                        headers=headers, rows=rows, complete=complete)
        options = ()
        if klass == "button":
            label = self._read(hwnd).replace("&", "").strip()
            if not label or _sensitive(label) or _dangerous(label):
                return None
            if role == "CheckBoxControl" or style & 15 in (2, 3):
                kind, value = "check", self._check(ctrl, hwnd, style)
            elif role == "ButtonControl" and style & 15 in (0, 1, 11):
                kind, value = "button", ""
            else:
                return None
        elif (klass, role) in (("edit", "EditControl"), ("combobox", "ComboBoxControl")):
            if klass == "edit":
                if self._send(hwnd, 0xD2):  # EM_GETPASSWORDCHAR
                    return None
                kind, value = "text", self._read(hwnd)
                enabled = enabled and not style & 0x800
            else:
                kind = "select"
                value, options = self._combo(hwnd, style)
                if any(_sensitive(option) or _dangerous(option) for option in options):
                    return None
                enabled = enabled and bool(options) and len(set(options)) == len(options)
            # Do not use edit contents or the selected option as the locator.
            label = "" if name == value or name in options else name.strip().rstrip(":：").strip()
            label = label or aid or kind.capitalize()
        else:
            return None
        return _Field(_id(signature, kind), hwnd, parent, style, kind,
                      _text(label), value, options, enabled, _box(rect, bounds))

    def inspect(self, window, tables):
        with self.auto.UIAutomationInitializerInThread():
            controls, lists, _ = self._inspect(window, tables)
            return controls, lists

    def _inspect(self, window, tables):
        g = self.gui
        controls, lists, handles = [], [], []
        bounds = g.GetWindowRect(window.hwnd)
        g.EnumChildWindows(window.hwnd, lambda h, _: handles.append(h), None)
        _require(len(handles) <= 1024, "native_too_many_controls")
        parents, rects = {}, {window.hwnd: bounds}
        for hwnd in handles:
            if g.IsWindowVisible(hwnd):
                self._guard(window.hwnd, hwnd)
                parents[hwnd] = g.GetParent(hwnd)
                rects[hwnd] = g.GetWindowRect(hwnd)
        root = self.auto.ControlFromHandle(window.hwnd)
        _require(root and root.NativeWindowHandle == window.hwnd and root.ProcessId == self.pid)
        scope = (bool(window.owner), _class(window.klass), root.AutomationId or "")
        branches, providers = {}, {}
        for hwnd, parent in parents.items():
            full = _class(g.GetClassName(hwnd)) in ("window", "listbox", "syslistview32", "toolbarwindow32")
            if not _clear(hwnd, window.hwnd, parents, rects, full=full):
                continue
            if parent not in branches:
                branches[parent] = self._branch(window.hwnd, parent, bounds)
            if branches[parent] is None:
                continue
            path, enabled = branches[parent]
            entry = self._control(window, hwnd, bounds, (scope, path), tables, enabled)
            if isinstance(entry, _Field):
                controls.append(entry)
            elif isinstance(entry, list):
                for field, provider in entry:
                    _require(field.id not in providers, "native_ambiguous")
                    controls.append(field)
                    providers[field.id] = provider
            elif entry:
                lists.append(entry)
        if tables:
            visible = {f.hwnd for f in controls if f.cell}
            for hwnd, draft in self._drafts.items():
                if draft and hwnd not in visible:
                    draft.revoked = True
        controls.sort(key=lambda f: f.box[1::-1])
        counts = Counter(f.label for f in controls)
        indexes = Counter()
        for i, field in enumerate(controls):
            if counts[field.label] > 1:
                indexes[field.label] += 1
                controls[i] = replace(field, label=f"{field.label} [{indexes[field.label]}]")
        return controls, lists, providers

    def capture_scope(self, window):
        """Inspect even fields omitted from scan(), including non-HWND UIA nodes."""
        g, root = self.gui, window.hwnd
        bounds = g.GetWindowRect(root)
        children = []
        g.EnumChildWindows(root, lambda h, _: children.append(h), None)
        _require(len(children) <= 1024)
        visible, tree, edits = {root: bounds}, [], []
        for hwnd in children:
            if not g.IsWindowVisible(hwnd):
                continue
            self._guard(root, hwnd)
            klass = _class(g.GetClassName(hwnd))
            if klass == "edit" or klass.startswith("richedit"):
                _require(not g.GetWindowLong(hwnd, -16) & 0x20
                         and not self._send(hwnd, 0xD2), "native_sensitive")
                edits.append(hwnd)
            visible[hwnd] = g.GetWindowRect(hwnd)
        seen, count = set(), 0
        with self.auto.UIAutomationInitializerInThread():
            first = self.auto.ControlFromHandle(root)
            _require(first and first.NativeWindowHandle == root)
            todo = [first]
            while todo:
                ctrl = todo.pop()
                count += 1
                _require(count <= 2048 and ctrl.ProcessId == self.pid)
                if ctrl.IsOffscreen:
                    continue
                _require(not ctrl.IsPassword, "native_sensitive")
                hwnd = ctrl.NativeWindowHandle
                if hwnd:
                    _require(hwnd in visible)
                    seen.add(hwnd)
                nodes = list(_children(ctrl, self.pid, 2048 - count - len(todo)))
                tree.append(_frame_node(ctrl, len(nodes)))
                todo.extend(nodes)
        _require(seen == visible.keys(), "native_capture_unverified")
        for hwnd in edits:
            self._guard(root, hwnd)
            _require(not g.GetWindowLong(hwnd, -16) & 0x20 and not self._send(hwnd, 0xD2), "native_sensitive")
            value = self._read(hwnd)
            _require(not _sensitive(value), "native_sensitive")
            tree.append(_id(hwnd, value))
        return bounds, visible, tuple(tree)

    def paint(self, window, rect):
        """Render one HWND directly into an in-memory top-down DIB."""
        from ctypes import wintypes as wt

        from PIL import Image

        g, hwnd = self.gui, window.hwnd
        user, gdi = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
        gdi.CreateDIBSection.restype = wt.HBITMAP
        gdi.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT,
                                        ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
        user.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
        # A DPI-unaware application paints at its own logical dimensions.
        # Measure on the caller only, restoring its context before any UIA work.
        user.GetWindowDpiAwarenessContext.argtypes = [wt.HWND]
        user.GetWindowDpiAwarenessContext.restype = wt.HANDLE
        user.SetThreadDpiAwarenessContext.argtypes = [wt.HANDLE]
        user.SetThreadDpiAwarenessContext.restype = wt.HANDLE
        target = user.GetWindowDpiAwarenessContext(hwnd)
        _require(target)
        original = user.SetThreadDpiAwarenessContext(target)
        _require(original)
        try:
            width, height = _capture_size(g.GetWindowRect(hwnd))
        finally:
            _require(user.SetThreadDpiAwarenessContext(original))
        info = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        pixels = ctypes.c_void_p()
        self._send(hwnd, 0)  # Reject an unresponsive target before PrintWindow.
        with ExitStack() as stack:
            _require(hwnd and self._owned(hwnd) and g.GetWindowRect(hwnd) == rect)
            dc = g.GetWindowDC(hwnd)
            _require(dc)
            stack.callback(g.ReleaseDC, hwnd, dc)
            memory = g.CreateCompatibleDC(dc)
            _require(memory)
            stack.callback(g.DeleteDC, memory)
            bitmap = gdi.CreateDIBSection(dc, info, 0, ctypes.byref(pixels), None, 0)
            _require(bitmap)
            stack.callback(g.DeleteObject, bitmap)
            _require(pixels.value)
            ctypes.memset(pixels, 0, width * height * 4)
            old = g.SelectObject(memory, bitmap)
            _require(old)
            stack.callback(g.SelectObject, memory, old)
            self.identity()
            _require(_active(self.windows()) == window and self._owned(hwnd))
            _require(user.PrintWindow(hwnd, memory, 2) and gdi.GdiFlush(), "native_capture_failed")
            raw = ctypes.string_at(pixels, width * height * 4)
        image = Image.frombytes("RGB", (width, height), raw, "raw", "BGRX")
        _require(any(lo < hi for lo, hi in image.getextrema()), "native_capture_blank")
        out = BytesIO()
        image.save(out, format="PNG")
        return out.getvalue()

    def act(self, window, field, value, *, snapshot=None):
        g, hwnd = self.gui, field.hwnd

        def validate():
            self.identity()
            _require(_active(self.windows()) == window)
            self._guard(window.hwnd, hwnd)
            _require(g.IsWindowEnabled(hwnd) and g.GetParent(hwnd) == field.parent
                     and g.GetWindowLong(hwnd, -16) == field.style and self._owned(field.parent))

        validate()
        if field.tool or field.cell:
            with self.auto.UIAutomationInitializerInThread():
                current, tables, providers = self._inspect(window, True)
                by_id = {item.id: item for item in current}
                _require(len(by_id) == len(current) and snapshot == (by_id, tables)
                         and by_id.get(field.id) == field and field.id in providers, "native_control_changed")
                provider = providers[field.id]
                validate()
                if field.tool:
                    _require(provider.Invoke(waitTime=0.12), "native_action_failed")
                else:
                    draft = self._drafts[hwnd]
                    _require(draft and not draft.revoked and not field.value and not provider.IsReadOnly
                             and provider.Value == draft.values[field.id], "native_control_changed")
                    try:
                        _require(provider.SetValue(value, waitTime=0), "native_action_failed")
                        draft.values[field.id] = value
                    except Exception:
                        draft.revoked = True
                        raise
        elif field.kind == "text":
            buf = ctypes.create_unicode_buffer(value)
            _require(self._send(hwnd, 0xC, 0, ctypes.addressof(buf)))  # WM_SETTEXT
        elif field.kind == "select":
            index = field.options.index(value)
            _require(self._send(hwnd, 0x14E, index) == index)  # CB_SETCURSEL
            validate()
            _require(self._combo(hwnd, field.style) == (value, field.options))
            # CB_SETCURSEL alone does not notify a form's selection handler.
            self._send(field.parent, 0x111, 0x10000 | (g.GetDlgCtrlID(hwnd) & 0xFFFF), hwnd)
        else:
            # A synchronous BM_CLICK could wait on the modal it just opened.
            # Post once to this HWND only. Never send a second gesture.
            g.PostMessage(hwnd, 0xF5, 0, 0)
            sleep(0.12)
