"""Isolated Bits 'N' Pieces 1.0 trial. Only the original form writes Inventory.xml."""

import ctypes as ct
import hashlib
import json
import re
import stat
import xml.etree.ElementTree as ET
from ctypes import wintypes as wt

from .native import Desktop


_TITLE = "BNPPartsCatalog"
_NOTICE = "There are 0 expired items in the database"
_FIELDS = {
    "reference": ("tbPartNumber", "PartNumber"),
    "item": ("tbName", "ItemName"),
    "serial": ("tbSerialNumber", "SerialNumber"),
    "location": ("tbLocation", "Location"),
    "price": ("tbPrice", "Price"),
}
_OPTIONAL = {
    "tbMake": "Make", "tbModel": "Model", "tbManufacturer": "Manufacturer",
    "tbManufacturerID": "ManufacturerID", "tbType": "ItemType", "tbCondition": "Condition",
    "rtbDescription": "Description",
}
_EDITS = tuple(aid for aid, _ in _FIELDS.values()) + tuple(_OPTIONAL) + ("tbSearch",)
_BUTTONS = {"btnAdd": "Add", "btnSave": "Save", "btnSearch": "Search"}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _validate(values):
    _require(type(values) is dict and values.keys() == _FIELDS.keys(), "Invalid part fields")
    _require(all(type(v) is str for v in values.values()), "Expected text fields")
    _require(re.fullmatch(r"BB-PARTS-[A-Z0-9]{1,16}", values["reference"]), "Invalid part number")
    for key in ("serial", "location"):
        _require(re.fullmatch(r"[A-Z0-9][A-Z0-9-]{0,23}", values[key]), "Invalid " + key)
    _require(re.fullmatch(r"[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9 \u4e00-\u9fff-]{0,39}", values["item"])
             and values["item"] == values["item"].strip(), "Invalid item")
    _require(re.fullmatch(r"(?:0|[1-9][0-9]{0,4})\.[0-9]{2}", values["price"]), "Invalid part price")
    amount = int(values["price"].replace(".", ""))
    _require(amount > 0, "Invalid part price")
    return amount


def _record(values, ordinal):
    # There is no generated database ID in this application.
    canonical = json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return {"id": f"parts-{ordinal}-{hashlib.sha256(canonical).hexdigest()}", "values": values}


def _parse_inventory(raw):
    try:
        text = raw.decode("utf-8-sig")
        _require(len(raw) <= 262144 and "<!" not in text and "\x00" not in text, "Unsafe inventory XML")
        root = ET.fromstring(text)
    except (UnicodeError, ET.ParseError) as exc:
        raise ValueError("Unreadable inventory XML") from exc
    _require(root.tag == "NewDataSet" and not root.attrib and not (root.text or "").strip(),
             "Unexpected inventory schema")
    result = []
    known = {column for _, column in _FIELDS.values()}
    blanks = set(_OPTIONAL.values()) | {"ExpirationDate"}
    for ordinal, row in enumerate(root, 1):
        _require(row.tag == "Product" and not row.attrib and not (row.text or "").strip()
                 and not (row.tail or "").strip(), "Unexpected inventory row")
        cells = {}
        for cell in row:
            _require(cell.tag not in cells and not cell.attrib and not len(cell) and not (cell.tail or "").strip(),
                     "Ambiguous inventory column")
            cells[cell.tag] = cell.text or ""
        _require(known <= cells.keys() <= known | blanks and not any(cells.get(k) for k in blanks),
                 "Unexpected inventory columns")
        values = {key: cells[column] for key, (_, column) in _FIELDS.items()}
        _validate(values)
        result.append(_record(values, ordinal))
    return result


class _GuiThreadInfo(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("flags", wt.DWORD)] + [
        (key, wt.HWND) for key in ("active", "focus", "capture", "menu", "move", "caret")
    ] + [("caret_rect", wt.RECT)]


def _edit_focus(pid, window, edit, *, move):
    """Verify the target's thread-local focus. Never operate on the global pointer."""
    user = ct.WinDLL("user32", use_last_error=True)
    user.GetWindowThreadProcessId.argtypes = [wt.HWND, ct.POINTER(wt.DWORD)]
    user.GetWindowThreadProcessId.restype = wt.DWORD
    user.GetGUIThreadInfo.argtypes = [wt.DWORD, ct.POINTER(_GuiThreadInfo)]
    user.IsChild.argtypes = [wt.HWND, wt.HWND]
    user.IsWindowVisible.argtypes = user.IsWindowEnabled.argtypes = [wt.HWND]
    user.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ct.c_int]
    user.GetClientRect.argtypes = [wt.HWND, ct.POINTER(wt.RECT)]
    user.SendMessageTimeoutW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT,
                                         ct.POINTER(ct.c_size_t)]
    user.SendMessageTimeoutW.restype = ct.c_ssize_t

    def thread(handle):
        owner = wt.DWORD()
        tid = user.GetWindowThreadProcessId(handle, ct.byref(owner))
        _require(tid and owner.value == pid, "Parts window changed process")
        return tid

    tid = thread(window)

    def check():
        name = ct.create_unicode_buffer(256)
        _require(thread(window) == thread(edit) == tid and user.IsChild(window, edit)
                 and user.IsWindowEnabled(window) and user.IsWindowEnabled(edit) and user.IsWindowVisible(edit)
                 and user.GetClassNameW(edit, name, len(name))
                 and name.value.lower().startswith("windowsforms10.edit."), "Unexpected part edit control")

    def focused():
        info = _GuiThreadInfo()
        info.size = ct.sizeof(info)
        _require(user.GetGUIThreadInfo(tid, ct.byref(info)), "Cannot verify parts focus")
        return info.focus == edit

    def send(handle, message, wparam, lparam):
        check()
        result = ct.c_size_t()
        _require(user.SendMessageTimeoutW(handle, message, wparam, lparam, 0x22, 1200, ct.byref(result)),
                 "Parts focus message failed")

    check()
    if move and not focused():
        send(window, 0x0028, edit, 1)  # WM_NEXTDLGCTL, explicitly addressed child
        if not focused():
            # Some WinForms forms do not implement dialog navigation. Request focus
            # through the edit's own client area. Never click screen coordinates.
            rect = wt.RECT()
            _require(user.GetClientRect(edit, ct.byref(rect)) and 8 < rect.right < 4096
                     and 6 < rect.bottom < 512, "Unexpected edit dimensions")
            point = (rect.bottom // 2 << 16) | (rect.right // 2)
            send(edit, 0x0201, 1, point)  # WM_LBUTTONDOWN
            send(edit, 0x0202, 0, point)  # WM_LBUTTONUP
    check()
    _require(focused(), "Parts input focus could not be verified")


class Parts(Desktop):
    sample = {"reference": "BB-PARTS-001", "item": "Test bearing", "serial": "BB-SN-001",
              "location": "RACK-A3", "price": "12.50"}

    def validate(self, values):
        return _validate(values)

    def key(self, values):
        self.validate(values)
        return values["reference"]

    def matches(self, record, values):
        self.validate(values)
        return record == _record(values, 1)

    def ready(self):
        handles = self.controls()
        if "btnAdd" not in handles:
            dialog = self.hwnd
            _require(self.window("") == dialog and set(handles) == {"2", "65535"}
                     and self.read("65535") == _NOTICE, "Unexpected parts startup dialog")
            caption = self.read("2")
            _require(caption in ("确定", "OK") and self.controls() == handles
                     and self.read("65535") == _NOTICE, "Unrecognized parts notice")
            self.click("2", caption)
        self.window(_TITLE)

    def _inventory(self):
        path = self.work.parent / "Inventory.xml"
        try:
            _require(path == self.bin / "data" / "Inventory.xml" and path.resolve(strict=True) == path
                     and self.bin.parent == self.folder, "Unexpected parts file location")
            before = path.stat()
            _require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_size <= 262144,
                     "Unexpected parts file")
            with path.open("rb") as stream:
                raw = stream.read(262145)
            after = path.stat()
            _require((before.st_ino, before.st_mtime_ns, before.st_size) ==
                     (after.st_ino, after.st_mtime_ns, len(raw)) and after.st_size == len(raw),
                     "Parts file changed during verification")
        except OSError as exc:
            raise ValueError("Parts inventory unavailable") from exc
        return _parse_inventory(raw)

    def _surface(self):
        window = self.hwnd
        _require(self.window(_TITLE) == window, "Parts window changed")
        controls = self.controls()
        ids = (*_EDITS, *_BUTTONS)
        _require(all(controls.get(aid) for aid in ids)
                 and len({controls[aid] for aid in ids}) == len(ids), "Parts controls missing or ambiguous")
        _require(all(self.read(aid) == label for aid, label in _BUTTONS.items()), "Parts actions changed")
        fields = {aid: self.read(aid) for aid in _EDITS}
        _require(not any(fields[aid] for aid in (*_OPTIONAL, "tbSearch")), "Unexpected parts form data")
        return {"instance": self.instance, "version": self.version, "page": _TITLE, "pid": self.pid,
                "window": window, "controls": {aid: controls[aid] for aid in ids}}, fields

    def _snapshot(self):
        identity, fields = self._surface()
        rows = self._inventory()
        _require(len(rows) <= 1, "Expected at most one isolated part")
        displayed = {key: fields[aid] for key, (aid, _) in _FIELDS.items()}
        _require(displayed == (rows[0]["values"] if rows else dict.fromkeys(_FIELDS, "")),
                 "Parts form does not match the saved inventory")
        return dict(identity, fields=fields, records=rows)

    def observe(self):
        return self._snapshot()

    def records(self):
        return self._snapshot()["records"]

    def enter(self, values, effect, ticket):
        self.validate(values)
        plan = dict(values)
        baseline = self._snapshot()
        _require(not baseline.pop("records") and not getattr(self, "_parts_attempted", False),
                 "Parts trial already has a row or an attempted operation")
        self._parts_attempted = True
        draft = baseline.pop("fields")
        self.shot("parts-before")

        def check():
            identity, actual = self._surface()
            _require(identity == baseline and plan == values and actual == draft and not self._inventory(),
                     "Parts form, identity, input or ledger changed")

        def step(action, fn, *, save=False):
            called = False

            def perform():
                nonlocal called
                _require(not called, "Repeated parts action")
                called = True
                check()
                fn()

            effect(action, perform, save=save)
            _require(called, "Parts action not dispatched")

        def focus(aid, move):
            _edit_focus(self.pid, self.hwnd, baseline["controls"][aid], move=move)

        step("parts-add", lambda: self.click("btnAdd", "Add"))
        for key, (aid, _) in _FIELDS.items():
            step("parts-focus-" + key, lambda: focus(aid, True))

            def write():
                focus(aid, False)
                self.set(aid, plan[key])
                _require(self.read(aid) == plan[key], "Parts edit did not retain value")
                draft[aid] = plan[key]

            step("parts-set-" + key, write)
        # WinForms Binding("Text", ..., true) updates the row on validation.
        # Move away from the final edit before the only permitted save.
        step("parts-validate", lambda: focus("tbSearch", True))
        self.shot("parts-before-save")

        def save():
            focus("tbSearch", False)
            self.click("btnSave", "Save")

        step("parts-save", save, save=True)
        _require(self.records() == [_record(plan, 1)], "Saved part could not be verified")
        self.shot("parts-saved")
