"""Bound Win32 inventory grids with a transient editor and visible row/column status."""
from __future__ import annotations

import ctypes
from ctypes import wintypes as w
import re
import threading
import time

from .desktop_adapter import _pair_neighbor_label
from .desktop_fields import normalized
from .desktop_target import guard


_HEADERS = ("盘点单号", "仓库")
_CELL = re.compile(r"([0-9]{1,5})行实盘数")
_NUMBER = re.compile(r"0|[1-9][0-9]{0,5}")
_EDITING = re.compile(r"正在编辑第\s*(\d+)\s*行\s*[·•]\s*(.+?)\s*[·•]\s*实盘数")
_confirmed: dict[tuple, int] = {}
_lock = threading.Lock()


class _Unsafe(RuntimeError):
    pass


def _require(condition, message):
    if not condition:
        raise _Unsafe(message)


def _one(values):
    matches = list(values)
    _require(len(matches) == 1, "无法唯一定位盘点表格、表头或状态栏")
    return matches[0]


class _NativeGrid:
    """Only address live descendants of the exact window. Never send global input."""

    def __init__(self, hwnd, backend, surface, controls, check_write=None):
        self.check_write = check_write
        self.be = backend
        self.u = backend._user32
        self.u.GetParent.restype = w.HWND
        self.u.FindWindowExW.restype = w.HWND
        self.root = hwnd
        self.pid = self._pid(hwnd)
        self.surface = int(surface.control_id)
        self.key = self.pid, self.root, self.surface
        nodes = [n for n in controls if n.visible and n.control_id.isdecimal()]
        self.bar = _one(int(n.control_id) for n in nodes if "scrollbar" in n.class_name.lower()
                        and self.u.GetParent(w.HWND(int(n.control_id))) == self.surface)
        self.count = self._count()
        headers = [(int(n.control_id), normalized(_pair_neighbor_label(n, nodes)))
                   for n in nodes if n.class_name.lower() == "edit"
                   and n.rel_bbox[1] < surface.rel_bbox[1] and not n.read_only]
        self.fields = [_one(h for h, name in headers if name == key) for key in _HEADERS]
        self.indicator = _one(int(n.control_id) for n in nodes if n.class_name.lower() == "static"
                              and n.rel_bbox[1] > surface.rel_bbox[1] + surface.rel_bbox[3])
        self.status = self._status()
        self.items = {}
        self.originals = {}

    def _pid(self, hwnd):
        pid = w.DWORD()
        self.u.GetWindowThreadProcessId(w.HWND(hwnd), ctypes.byref(pid))
        return pid.value

    def _check(self, hwnd):
        target = w.HWND(hwnd)
        root = w.HWND(self.root)
        _require(self.pid and self._pid(self.root) == self.pid == self._pid(hwnd)
                 and self.u.IsChild(root, target) and self.u.IsWindowEnabled(root)
                 and self.u.IsWindowVisible(root) and self.u.IsWindowVisible(target)
                 and self.u.IsWindowEnabled(target), "盘点窗口已变化或禁用")
        return target

    def _count(self):
        info = (ctypes.c_int * 7)()  # SCROLLINFO, SIF_RANGE | SIF_PAGE
        info[0], info[1] = ctypes.sizeof(info), 3
        _require(self.u.GetScrollInfo(self._check(self.bar), 2, ctypes.byref(info))
                 and info[2] == 0 and 0 < info[4] <= info[3] + 1 <= 256,
                 "无法确认盘点明细行数")
        return info[3] + 1

    def headers(self):
        self._check(self.surface)
        _require(self.be._get_text(self.surface) == "盘点明细" and self._count() == self.count,
                 "盘点表格或行数已变化")
        for h in self.fields:
            self._check(h)
        return tuple(self.be._get_text(h) for h in self.fields)

    def _status(self):
        self._check(self.indicator)
        return self.be._get_text(self.indicator).strip()

    def _editor(self):
        surface = self._check(self.surface)
        h = self.u.FindWindowExW(surface, None, "Edit", None)
        if h:
            target = self._check(h)
            _require(not self.u.FindWindowExW(surface, target, "Edit", None)
                     and not self.u.GetWindowLongW(target, -16) & 0x800,
                     "盘点编辑器存在歧义或只读")
        return h

    def current(self):
        if not self._editor():
            return None
        match = _EDITING.fullmatch(self._status())
        _require(match, "请先确认当前正在编辑的行和列")
        row, item = int(match[1]), match[2]
        _require(self.items.setdefault(row, item) == item, "盘点明细物料已变化")
        return row

    def _key(self, hwnd, key):
        guard(self.be, self.root, hwnd)
        _require(self.be._post_message(self._check(hwnd), 0x100, key, 1), "表格按键未送达")

    def _wait(self, opening):
        deadline = time.monotonic() + 1.2
        while time.monotonic() < deadline:
            time.sleep(.025)
            # The child may exist for a moment without being visible during
            # creation or destruction. Only validate it after it has settled.
            h = self.u.FindWindowExW(self._check(self.surface), None, "Edit", None)
            if not opening and not h and not _EDITING.fullmatch(self._status()):
                return
            if opening and h and _EDITING.fullmatch(self._status()) and self._editor() == h:
                return h
        raise _Unsafe("无法确认编辑器状态")

    def _open(self, row):
        h = self._editor()
        if not h:
            from_end = self.count - row < row - 1
            self._key(self.surface, 0x23 if from_end else 0x24)  # End / Home
            for _ in range(self.count - row if from_end else row - 1):
                self._key(self.surface, 0x26 if from_end else 0x28)  # Up / Down
            self._key(self.surface, 0x71)  # F2
            h = self._wait(True)
        _require(self.current() == row and self._editor() == h, f"第 {row} 行或实盘数列无法核验")
        return h

    def read(self, row):
        _require(not self._editor(), "检测到未提交的编辑")
        h = self._open(row)
        value = self.be._get_text(h)
        self._key(h, 0x1B)  # Escape, no mutation
        self._wait(False)
        return value

    def write(self, row, value):
        h = self._open(row)
        text = ctypes.create_unicode_buffer(value)
        guard(self.be, self.root, h, rescan=True)
        if self.check_write:
            self.check_write()
        self.originals[row] = self.be._get_text(h)
        _require(self.be._send_message(self._check(h), 0xC, 0, ctypes.addressof(text))
                 and self.be._get_text(h) == value and self.current() == row
                 and self._editor() == h, f"第 {row} 行实盘数写入未确认")
        if self.check_write:
            self.check_write()
        self._key(h, 0x0D)  # Enter
        self._wait(False)


class Grid:
    def __init__(self, check_write=None):
        self.check_write = check_write
        self.params = {}
        self.blocked = []
        self.cells = {}
        self.snapshot = {}
        self.attempts = {}
        self.native = None
        self.verified = False

    def filter_controls(self, controls):
        if not self.native:
            return controls
        return [n for n in controls if not (
            n.class_name.lower() == "edit" and n.control_id.isdecimal()
            and self.native.u.GetParent(w.HWND(int(n.control_id))) == self.native.surface)]

    def prepare(self, native, params, *, draft=False):
        self.native = native
        self.before = native.headers()
        target = dict(zip(_HEADERS, self.before, strict=False))
        for key, value in params.items():
            name = normalized(key)
            cell = _CELL.fullmatch(name)
            if name in target:
                self.params[key] = value
                target[name] = str(value)
            elif (cell and 1 <= int(cell[1]) <= native.count and int(cell[1]) not in self.cells
                  and _NUMBER.fullmatch(str(value))):
                self.cells[int(cell[1])] = key, str(value)
            elif not draft:
                self.blocked.append(f"{key} 不可写、重复或数值无效")
        self.target = tuple(target.values())
        if draft:
            self.active = native.current()
            _require(not self.active or self.active in self.cells, "当前单元格正在编辑。")
            return
        with _lock:
            previous = _confirmed.get(native.key)
        changed = any(old and old != new for old, new in zip(self.before, self.target, strict=False))
        saved = re.fullmatch(r"已保存\s*#\d+\s*[·•]\s*(.+?)\s*[·•]\s*\d+\s*行盘点明细", native.status)
        receipt_mismatch = native.status.startswith("已保存") and (
            not saved or saved[1] != self.target[0] or not all(self.before)
        )
        if (changed or previous is not None and previous != hash(self.target)
                or receipt_mismatch):
            _require(len(self.cells) == native.count, "换单或换仓必须提供每一行实盘数，禁止沿用旧明细")
        self.active = native.current()
        _require(not self.active or self.active in self.cells, "请先确认未提交的实盘数")

    def apply(self):
        result = {key: False for key, value in self.cells.values()}
        if self.blocked:
            return result
        try:
            native = self.native
            _require(native.headers() == self.before and native.current() == self.active, "盘点单已变化")
            for row in sorted(self.cells, key=lambda r: r != self.active):
                key, value = self.cells[row]
                if self.check_write:
                    self.check_write()
                self.attempts[row] = None
                native.write(row, value)
                self.attempts[row] = native.read(row)
                _require(self.attempts[row] == value, f"第 {row} 行实盘数提交后读回不一致")
                self.snapshot[row] = value
                result[key] = True
            for row in range(1, native.count + 1):
                if row not in self.snapshot:
                    self.snapshot[row] = native.read(row)
            _require(native.headers() == self.before, "实盘数录入期间表头已变化")
        except (_Unsafe, OSError) as exc:
            self.blocked.append(str(exc))
        return result

    def verify(self):
        self.verified = False
        if self.blocked:
            return False
        try:
            native = self.native
            _require(native.headers() == self.target and len(self.snapshot) == native.count,
                     "盘点表头或明细未确认")
            for row, value in self.snapshot.items():
                if row in self.attempts:
                    self.attempts[row] = None
                actual = native.read(row) if _NUMBER.fullmatch(value) else None
                if row in self.attempts:
                    self.attempts[row] = actual
                _require(actual == value, f"第 {row} 行实盘数缺失、无效或发生变化")
            _require(native.headers() == self.target and not native.current(), "盘点表头或编辑状态变化")
            self.verified = True
        except (_Unsafe, OSError) as exc:
            self.blocked.append(str(exc))
        return self.verified

    def observations(self):
        """Never reopen an editor or send keys to reconstruct evidence after a stop."""
        before = getattr(self.native, "originals", {})
        for row, actual in self.attempts.items():
            key, expected = self.cells[row]
            yield dict(field=key, attempted=True,
                       changed=actual != before[row] if row in before and actual is not None else None,
                       verified=actual == expected if actual is not None else None)

    def committed(self):
        if self.verified:
            with _lock:
                _confirmed[self.native.key] = hash(self.target)
                if len(_confirmed) > 256:
                    _confirmed.pop(next(iter(_confirmed)))


def plan(hwnd, backend, controls, params: dict, goal: str, *, check_write=None, draft=False) -> Grid | None:
    surfaces = [n for n in controls if n.text == "盘点明细" and n.visible
                and n.class_name.lower().startswith("windowsforms10.window.")]
    if not surfaces:
        return None
    grid = Grid(check_write)
    try:
        surface = _one(surfaces)
        _require(surface.enabled and surface.control_id.isdecimal(), "盘点表格不可编辑")
        grid.prepare(_NativeGrid(hwnd, backend, surface, controls, check_write), params, draft=draft)
    except (_Unsafe, OSError) as exc:
        grid.blocked.append(str(exc))
    return grid
