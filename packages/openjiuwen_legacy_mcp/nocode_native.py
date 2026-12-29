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
from . import desktop_diagnostics as diagnostics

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
    if label is None:
        # UIA returns a null BSTR for optional AutomationId and HelpText.
        return False
    if not isinstance(label, str):
        return True
    compact = re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", label).casefold())
    return bool(re.search(
        r"delete|destroy|discard|reset|remove|erase|clear|wipe|truncate|cancel|purge|dropall|uninstall|"
        r"signout|logout|revoke|refund|transfer|checkout|pay|upload|download|export|import|print|"
        r"approv|authori[zs]|signin|login|salary|dispatch|email|"
        r"审批|授权|批准|登录|删除|抹除|移除|重置|清空|清除|撤销|作废|注销|退出|支付|付款|收款|"
        r"转账|退款|导入|导出|下载|上传|打印|发薪|工资",
        compact,
    ))


def _contact_caption(label):
    return isinstance(label,str) and bool(re.fullmatch(
        r"(?:(?:txt|lbl|textbox|label)[ _-]?)?e[- ]?mail(?:[ _]?address)?[ *:：]*",
        unicodedata.normalize("NFKC",label).strip(),re.I))


def _input_risk(label):
    # Plain contact columns are data. Buttons and HelpText remain action-checked.
    return not _contact_caption(label) and (_sensitive(label) or _dangerous(label))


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
    caption_rect: tuple[int, int, int, int] | None = None
    identifier: bool = False
    contact_only: bool = False

    def public(self):
        item = dict(id=self.id, kind=self.kind, label=self.label, value=self.value,
                    options=list(self.options), enabled=self.enabled)
        if self.box:
            item["box"] = list(self.box)
        if self.identifier and self.caption_rect:
            item["native_identifier"]=True
        if self.contact_only:
            item["contact_only"]=True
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
    diagnostics.record(visible_roots=len(roots), disabled_roots=sum(not w.enabled for w in roots),
                       owned_windows=len(windows) - len(roots))
    if len(roots) != 1:
        diagnostics.stopped("WINDOW_AMBIGUOUS" if roots else "NO_MAIN_WINDOW")
    _require(len(roots) == 1, "native_ambiguous_root")
    root = roots[0]
    if len(windows) == 1 and root.enabled:
        return root
    owned = [w for w in windows if w.owner == root.hwnd and w.enabled]
    # Standard message boxes, file and credential dialogs are never forms.
    allowed = not root.enabled and len(windows) == 2 and len(owned) == 1 and owned[0].klass != "#32770"
    if not allowed:
        diagnostics.stopped("WINDOW_BLOCKED")
        raise ValueError("native_unexpected_dialog")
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


def tabular_candidate(aid, style, text):
    """A list-like multiline edit is only ever an observation, even on parse failure."""
    return bool(style & 4 and "\t" in text and re.fullmatch(
        r"(?:txt|text|tb|edit)?[ _-]?(?:list|log|history|entries|ledger|register|records|journal|列表|台账|明细)\d*",
        aid or "", re.I))


def tabular_register(node, text, lines):
    _require(node.ControlTypeName == "EditControl" and not node.IsPassword and not node.IsOffscreen
             and tabular_candidate(node.AutomationId, 4, text))
    data = node.GetPattern(_VALUE)
    legacy = node.GetPattern(_LEGACY)
    _require(data and legacy and legacy.Role == 42)
    result = _tabular_text(text, data.Value, legacy.Value, lines)
    _require(text == data.Value == legacy.Value)
    return result


def _tabular_text(win32, uia, legacy, lines):
    """Recognize a tab-aligned register, without treating paragraphs as evidence."""
    from .field_binding import sensitive_label
    text=_text(win32)
    _require(text==uia==legacy and text.count("\n")+1==lines and "\t" in text)
    records=text.replace("\r\n","\n").removesuffix("\n").split("\n")
    _require(1<=len(records)<=_MAX_ROWS+1)
    matrix=[]
    for line in records:
        # Adjacent tab stops are alignment. A short record is never padded.
        row=re.split(r"\t+",line)
        _require(2<=len(row)<=_MAX_COLS and all(v.strip() and v.isprintable()
                 and not _sensitive(v) for v in row))
        _require(not matrix or len(row)==len(matrix[0]))
        matrix.append(row)
    head=matrix[0]
    _require(len(set(map(_caption,head)))==len(head) and
             all(len(v)<=64 and not _input_risk(v) and not sensitive_label(v)
                 and any(ch.isalpha() for ch in v) for v in head))
    return head,matrix[1:]


def _draft_echo(before,after,previous):
    """A single bound draft may mirror a prior field when that field loses focus."""
    if len(before)!=1 or len(after)!=1:
        return False
    a,b=before[0],after[0]
    if (a.get("source")!="business_columns" or not a["complete"] or dict(a,rows=b["rows"])!=b
            or len(a["rows"])!=1 or len(b["rows"])!=1 or len(a["rows"][0])!=len(a["headers"])
            or len(b["rows"][0])!=len(a["headers"])):
        return False
    shown=set()
    for old,new in zip(a["rows"][0],b["rows"][0],strict=True):
        if old not in ("","(null)") and old!=new:
            return False
        if new not in ("","(null)"):
            if previous.count(new)!=1 or new in shown:
                return False
            shown.add(new)
    # A complete matching row could already be persisted. A partial mirror
    # must retain at least one unfilled business cell until commit.
    return len(shown)<len(a["headers"])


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


_GRID_INSERTIONS = {"(Create New)": "Row ", "(新建)": "行 "}
_ROW_IDENTIFIERS = {"id", "record id", "row id"}
_LEDGER_CURRENCY = re.compile(r"[$€£¥₹]|人民币|\b(?:usd|eur|jpy|gbp|cny|rmb|cad|aud|inr|hkd)\b")


def review_columns(headers, rows, field_count):
    """Keep a single extra native identifier paired with the corresponding business row."""
    _require(0 < field_count <= len(headers) <= _MAX_COLS and all(len(r) == len(headers) for r in rows))
    if field_count == len(headers):
        return headers, rows, "", []
    keys = [i for i, name in enumerate(headers) if _caption(name) in _ROW_IDENTIFIERS]
    _require(len(headers) == field_count + 1 and len(keys) == 1)
    key, = keys
    business = [row[:key] + row[key + 1:] for row in rows]
    ids = [row[key] for row in rows]
    seen = set()
    for i, (row, value) in enumerate(zip(business, ids, strict=True)):
        if all(v in ("", "(null)") for v in row):
            _require(i == len(rows) - 1 and value in ("", "(null)"))
            continue
        identifier = _caption(_text(value))
        _require(identifier and identifier != "(null)" and identifier not in seen
                 and value.isprintable() and not _sensitive(value))
        seen.add(identifier)
    return headers[:key] + headers[key + 1:], business, headers[key], ids


@dataclass
class _LedgerView:
    row_headers: list
    layout: list
    shown: int = 0
    viewport: tuple = ()


def _page_viewport(lines, bounds):
    """Use native scroll-bar edges as limits. Never invoke the scroll provider."""
    bars = [_rect(line) for line in lines
            if line.ControlTypeName == "ScrollBarControl" and not line.IsOffscreen]
    vertical = [r for r in bars if r[2] - r[0] < r[3] - r[1]]
    if not vertical:
        return ()
    _require(len(vertical) == 1 and len(bars) <= 2 and all(_inside(b, bounds) for b in bars))
    right, _, edge, end = vertical[0]
    _require(edge >= bounds[2] - 3)
    bottom = bounds[3]
    if len(bars) == 2:
        bars.remove(vertical[0])
        left, bottom, stop, base = bars[0]
        _require(stop - left > base - bottom and abs(right - stop) <= 3 and base >= bounds[3] - 3)
    _require(abs(end - bottom) <= 3)
    return bounds[0], bounds[1], right, bottom


def _grid_new_row(control, pid, columns, heading, records, rows, marker, *, view=None, verify_owner=False):
    """Corroborate WinForms row identities, cell ownership and any insertion marker."""
    table = control.GetPattern(_LEGACY)
    _require(control.FrameworkId == "WinForm" and control.ClassName.startswith("WindowsForms10.")
             and control.ControlTypeName == "TableControl" and control.ProcessId == pid
             and control.NativeWindowHandle and table and table.Role == 24
             and heading and len(heading[1]) == len(columns) + 1, "native_grid_structure")
    header = heading[0].GetPattern(_LEGACY)
    area = _rect(heading[0])
    _require(header and header.Role == 28 and area[3] <= _rect(records[0][0])[1] + 1,
             "native_grid_structure")
    if view:
        _require(header.Name == header.Value == heading[0].Name and area[2] > _rect(columns[view.shown - 1])[0])
        # The row itself ends at the viewport, but a partially visible column
        # can report its full width. The table declaration fixes that width.
        area = area[0], area[1], max(area[2], _rect(columns[-1])[2]), area[3]
    corner, *titles = heading[1]
    mark = corner.GetPattern(_LEGACY)
    left, top, right, bottom = _rect(corner)
    _require(mark and mark.Role == 25 and mark.Value == "" and abs(right - _rect(columns[0])[0]) <= 1
             and _inside(_rect(corner), area) and (left, top, bottom) == (area[0], area[1], area[3]),
             "native_grid_column_header")
    for title, column in zip(titles, columns, strict=True):
        label = title.GetPattern(_LEGACY)
        declared = column.GetPattern(_LEGACY)
        rect = _rect(title)
        _require(label and declared and label.Role == declared.Role == 25
                 and title.Name == column.Name == label.Name == label.Value == declared.Name == declared.Value
                 and _inside(rect, area) and rect == _rect(column) and rect[1] == top and rect[3] == bottom,
                 "native_grid_column_header")
    prefix = _GRID_INSERTIONS.get(marker)
    if not prefix:
        prefix = next((p for p in _GRID_INSERTIONS.values() if records[0][0].Name == p + "0"), None)
        _require(prefix)
    for r, ((line, row_headers, cells), values) in enumerate(zip(records, rows, strict=True)):
        record = line.GetPattern(_LEGACY)
        name = prefix + str(r)
        expected = marker if marker and r == len(rows) - 1 else ";".join(values)
        _require(record and record.Role == 28 and record.Name == line.Name == name
                 and record.Value == expected and len(row_headers) == 1, "native_grid_row")
        title = row_headers[0]
        label = title.GetPattern(_LEGACY)
        row_left, y, _, end = _rect(line)
        _require(label and label.Role == 26 and label.Name == title.Name == name and label.Value == ""
                 and _rect(title) == (left, y, right, end), "native_grid_row_header")
        if view:
            declared = view.row_headers[r]
            _require(abs(row_left - left) <= 1 and declared.ProcessId == pid
                     and declared.IsOffscreen == line.IsOffscreen and not declared.IsPassword
                     and declared.ControlTypeName == title.ControlTypeName and not _sensitive(declared.AutomationId)
                     and not declared.GetFirstChildControl() and _rect(declared) == _rect(title),
                     "native_grid_row_header")
            proof = declared.GetPattern(_LEGACY)
            _require(proof and proof.Role == 26 and proof.Name == declared.Name == name
                     and proof.Value == "", "native_grid_row_header")
        for c, ((cell, index, pattern, legacy), value) in enumerate(zip(cells, values, strict=True)):
            owner = index.ContainingGrid
            _require(owner and owner.NativeWindowHandle == control.NativeWindowHandle and owner.ProcessId == pid
                     and not owner.IsPassword and not owner.IsOffscreen and owner.ControlTypeName == "TableControl"
                     and (not verify_owner or owner.AutomationId == control.AutomationId)
                     and owner.FrameworkId == control.FrameworkId and owner.ClassName == control.ClassName,
                     "native_grid_owner")
            owner_table = owner.GetPattern(_LEGACY)
            _require(owner_table and owner_table.Role == 24 and index.Row == r and index.Column == c
                     and index.RowSpan == index.ColumnSpan == 1
                     and pattern and legacy and legacy.Role == 29 and legacy.Name == cell.Name
                     and not _sensitive(getattr(legacy, "Description", ""))
                     and legacy.Value == pattern.Value == value,
                     "native_grid_cell")


def _clipped_ledger(control, pid, bounds, grid, table, columns, h, w, *, business=False, review_only=False, viewport=()):
    """Read a clipped WinForms table without scrolling or exposing editors."""
    from . import desktop_money as money

    identity = control.NativeWindowHandle, control.ClassName, control.AutomationId
    _require(control.FrameworkId == "WinForm" and control.ControlTypeName == "TableControl"
             and control.ClassName.startswith("WindowsForms10.") and type(identity[0]) is int and identity[0] > 0
             and _visible(control, pid, bounds) and _rect(control) == bounds
             and 0 < h <= _MAX_ROWS and 2 <= w == len(columns) <= _MAX_COLS and w * h <= 2048
             and (grid.RowCount, grid.ColumnCount) == (h, w), "native_grid_structure")
    # Query both axes before checking their properties. A header query can
    # change the current children, including columns absent from the tree.
    view = _LedgerView(table.GetRowHeaders(), [], viewport=viewport)
    right_edge = viewport[2] if viewport else bounds[2]
    _require(len(view.row_headers) == h and len(columns) == w)
    headers, positions, seen = [], [], set()
    shown = 0
    for column in columns:
        _require(column.ProcessId == pid and not column.IsPassword
                 and column.ControlTypeName in ("HeaderControl", "HeaderItemControl")
                 and not column.GetFirstChildControl(), "native_grid_column_header")
        title = _text(column.Name)
        key = _caption(title)
        legacy = column.GetPattern(_LEGACY)
        _require(key and key not in seen and legacy and legacy.Role == 25
                 and legacy.Name == legacy.Value == title, "native_grid_column_header")
        for text in (title, column.AutomationId or "", getattr(column, "HelpText", "") or "",
                     getattr(legacy, "Description", "") or ""):
            _, _, label = money._field(_text(text))
            _require(not _input_risk(text) and not _LEDGER_CURRENCY.search(_caption(text))
                     and not any(p.search(label) for p in (money._AMOUNT, money._PAYMENT, money._UNIT, money._SUMMARY))
                     and not re.search(r"currency|balance|price|税|币|余额", _caption(text)), "native_sensitive")
        left, top, right, bottom = rect = _rect(column)
        _require(bounds[0] <= left < right and bounds[1] <= top < bottom <= bounds[3]
                 and (not positions or (abs(left - positions[-1][2]) <= 1
                                        and (top, bottom) == (positions[-1][1], positions[-1][3]))))
        if column.IsOffscreen:
            _require(right > right_edge)
        else:
            _require(shown == len(headers) and left < right_edge)
            shown += 1
        seen.add(key)
        headers.append(title)
        positions.append(rect)
    # A hidden identifier can be absent from both the UIA row and its MSAA
    # aggregate. Never invent it. Offer a separate, explicitly labelled view
    # for the first sandbox record. Manual review also validates the whole
    # previous register against its sealed baseline and never exposes editors.
    view.shown = shown
    width = shown
    if review_only and shown < w:
        # A declared column alone doesn't demonstrate that its cells exist.
        # Require a second full header row plus all indexed child cells below.
        heading = next(_children(control, pid, _MAX_ROWS + 8), None)
        _require(heading and heading.ControlTypeName in ("CustomControl", "DataItemControl"))
        width = len(list(_children(heading, pid, _MAX_COLS + 1))) - 1
        _require(width in (shown, w))
    subset = (business and width >= 2 and width + 1 == w and _caption(headers[-1]) in
              _ROW_IDENTIFIERS and (h <= 2 or review_only))
    _require(shown and (width == w or (h == 1 and not review_only) or subset)
             and positions[0][2] <= right_edge and (viewport or right_edge < positions[-1][2]))
    rows, marker, _, complete = _grid_rows(
        control, pid, bounds, columns[:width], headers[:width], positions[:width], h, False, view=view,
        verify_owner=review_only,
    )
    # A marker identifies an insertion slot. Missing values in a real record
    # are never inferred from the semicolon-delimited MSAA row text.
    _require(complete and (width == w or marker)
             and (h, w) == (grid.RowCount, grid.ColumnCount)
             and identity == (control.NativeWindowHandle, control.ClassName, control.AutomationId), "native_grid_changed")
    return headers, rows[:-1] if marker else rows, (identity, positions, shown, marker, view.layout,subset)


def _legacy_register(control, pid, bounds):
    """A legacy WinForms provider can expose rows but neither Grid nor Table.

    Require every visible cell, a matching MSAA row aggregate and the final
    insertion marker. A truncated viewport or a partly supported grid cannot
    supply evidence. This view is exclusively for read-only manual review.
    """
    def part(node, kind, role):
        _require(node.ControlTypeName == kind and _visible(node, pid, bounds))
        legacy = node.GetPattern(_LEGACY)
        _require(legacy and legacy.Role == role and legacy.Name == node.Name)
        return _text(legacy.Value)

    _require(control.FrameworkId == "WinForm" and control.ClassName.startswith("WindowsForms10.")
             and control.NativeWindowHandle and _rect(control) == bounds)
    part(control, "TableControl", 24)
    nodes = list(_children(control, pid, _MAX_ROWS + 1))
    _require(len(nodes) >= 2)
    heading, *lines = nodes
    _require(part(heading, "CustomControl", 28) == heading.Name)
    titles = list(_children(heading, pid, _MAX_COLS + 1))
    _require(3 <= len(titles) and (len(titles)-1) * len(lines) <= 2048)
    left, top, right, last = _rect(heading)
    edges, headers = [], []
    for i, title in enumerate(titles):
        value = part(title, "HeaderControl", 25)
        x, y, end, bottom = _rect(title)
        _require(not title.GetFirstChildControl() and (y,bottom) == (top,last)
                 and x == (edges[-1][1] if edges else left) and end <= right)
        edges.append((x,end))
        if not i:
            _require(value == "")
            continue
        _require(value == title.Name and _caption(value) and len(value) <= 80
                 and not _input_risk(value) and not _input_risk(title.AutomationId))
        headers.append(value)
    _require(len(set(map(_caption, headers))) == len(headers))
    marker = part(lines[-1], "CustomControl", 28)
    prefix = _GRID_INSERTIONS.get(marker)
    _require(prefix)
    rows = []
    for index, line in enumerate(lines):
        aggregate = part(line, "CustomControl", 28)
        x, y, end, bottom = _rect(line)
        # UIA rounds scaled origins and heights separately, including at 150% DPI.
        _require(line.Name == prefix + str(index) and (x,end) == (left,right)
                 and abs(y - last) <= 1 and bottom > last)
        last = bottom
        cells = list(_children(line, pid, _MAX_COLS + 1))
        _require(len(cells) == len(edges))
        row = []
        for i, cell in enumerate(cells):
            start, stop = edges[i]
            _require(not cell.GetFirstChildControl() and _rect(cell) == (start,y,stop,bottom))
            if not i:
                _require(part(cell, "HeaderControl", 26) == "" and cell.Name == line.Name)
                continue
            text = part(cell, "DataItemControl", 29)
            value = cell.GetPattern(_VALUE)
            _require(value and text == value.Value and cell.Name == headers[i-1] + " " + line.Name
                     and not _sensitive(cell.AutomationId) and not _sensitive(text))
            row.append(text)
        if index == len(lines)-1:
            _require(aggregate == marker and all(v == "(null)" for v in row))
        else:
            _require(aggregate == ";".join(row))
            rows.append(row)
    return headers, rows


def _grid(control, pid, bounds, editors=None, *, excluded=None, review_only=False):
    """Read verified GridPattern cells. Only fully visible grids can expose editors."""
    _require(not review_only or (editors is None and excluded is not None))
    grid = control.GetPattern(_GRID)
    table = control.GetPattern(_TABLE)
    if review_only and not grid and not table:
        headers, rows = _legacy_register(control, pid, bounds)
        excluded.append("未公开的隐藏列")
        return headers, rows, True
    _require(grid and table)
    h, w = grid.RowCount, grid.ColumnCount
    _require(0 <= h and 0 <= w <= _MAX_COLS)
    columns = table.GetColumnHeaders()
    winforms = (columns and len(columns) == w and getattr(control, "FrameworkId", "") == "WinForm"
                and columns[-1].ProcessId == pid and not columns[-1].IsPassword)
    viewport = _page_viewport(_children(control, pid, _MAX_ROWS + 8), bounds) if review_only and winforms else ()
    if winforms and (viewport or _rect(columns[-1])[2] > bounds[2]):
        first = _clipped_ledger(control, pid, bounds, grid, table, columns, h, w,
                                business=excluded is not None, review_only=review_only, viewport=viewport)
        grid, table = control.GetPattern(_GRID), control.GetPattern(_TABLE)
        _require(grid and table and first == _clipped_ledger(
            control, pid, bounds, grid, table, table.GetColumnHeaders(), h, w,
            business=excluded is not None, review_only=review_only,
            viewport=_page_viewport(_children(control, pid, _MAX_ROWS + 8), bounds) if review_only else (),
        ), "native_grid_changed")
        headers, rows, proof = first
        if proof[-1]:
            excluded.append(headers[-1])
            headers=headers[:-1]
        return headers, rows, True
    headers = _headers(columns, pid, bounds)
    if not headers or w != len(headers) or h > _MAX_ROWS or w * h > 2048:
        return headers, [], False
    positions = [_rect(col) for col in columns]
    # A visible identifier can become a row key even in a read-only grid
    # without an insertion marker. Require the same native cell proof.
    keyed = review_only and h > 0 and any(_caption(name) in _ROW_IDENTIFIERS for name in headers)
    rows, marker, cells, complete = _grid_rows(control, pid, bounds, columns, headers, positions, h,
                                               editors is not None, verify_owner=keyed)
    if not complete:
        return headers, rows, False
    current = table.GetColumnHeaders()
    _require((h, w) == (grid.RowCount, grid.ColumnCount)
             and _headers(current, pid, bounds) == headers and [_rect(col) for col in current] == positions)
    if marker or keyed:
        # Fetch the current tree and its providers again. Even a header query
        # can replace children or turn a new-row placeholder into real data.
        observed, final_marker, _, complete = _grid_rows(control, pid, bounds, current, headers, positions, h,
                                                        False, verify_owner=keyed)
        _require(complete and final_marker == marker and observed == rows
                 and (h, w) == (grid.RowCount, grid.ColumnCount), "native_grid_changed")
        return headers, rows[:-1] if marker else rows, True
    if cells:
        editors.extend(cells)
    return headers, rows, True


def _grid_rows(control, pid, bounds, columns, headers, positions, h, editable, *, view=None, verify_owner=False):
    # Walk presented children. Some WinForms providers fail inside Grid.GetItem.
    w = len(headers)
    rows, cells = [], []
    heading, records, marker = None, [], None
    winforms = getattr(control, "FrameworkId", "") == "WinForm"
    pages = view and view.viewport
    edge = pages or bounds
    cell_bounds = (bounds[0], bounds[1], max(bounds[2], positions[-1][2]), bounds[3]) if view else bounds
    scroll_top = bounds[3]
    writable = (editable and 2 <= h <= 12 and 2 <= w and w * h <= 48
                and all(col.IsEnabled for col in columns))
    last = max(rect[3] for rect in positions)
    lines = _children(control, pid, _MAX_ROWS + 8)
    if pages:
        # A header query can also change the viewport between native calls.
        lines = list(lines)
        _require(_page_viewport(lines, bounds) == pages, "native_grid_changed")
    for line in lines:
        if line.ControlTypeName == "ScrollBarControl":
            if line.IsOffscreen:
                continue
            if view:
                left, y, right, end = _rect(line)
                if pages:
                    _require(_inside(_rect(line), bounds) and
                             (left == edge[2] or (edge[3] < bounds[3] and y == edge[3])))
                    view.layout.append((line.ControlTypeName, left, y, right, end))
                    continue
                _require(scroll_top == bounds[3] and _inside(_rect(line), bounds)
                         and right - left > end - y and y >= last and end >= bounds[3] - 3)
                view.layout.append((line.ControlTypeName, left, y, right, end))
                scroll_top = y
                continue
            return rows, None, [], False
        if line.ControlTypeName not in ("CustomControl", "DataItemControl"):
            return rows, None, [], False
        if pages and heading:
            # Only a contiguous suffix of the same grid may extend below the
            # viewport. Row headers, indices, owners and aggregates are checked
            # again by _grid_new_row, including on every offscreen row.
            left, y, right, end = _rect(line)
            _require(abs(y - last) <= 1 and y < end and edge[0] <= left < right <= edge[2] + 1
                     and line.IsOffscreen == (y >= edge[3]) and (rows or not line.IsOffscreen))
            cell_bounds = (*cell_bounds[:3], max(bounds[3], end))
        elif not _visible(line, pid, bounds):
            return rows, None, [], False
        _require(not _sensitive(line.Name) and not _sensitive(line.AutomationId))
        writable = writable and line.IsEnabled
        left, y, right, end = _rect(line)
        if view:
            # The native non-client border can consume up to three pixels.
            _require((pages or end <= scroll_top) and right >= edge[2] - 3 and right > positions[view.shown - 1][0]
                     and (not heading or abs(right - _rect(heading[0])[2]) <= 1))
            view.layout.append((line.ControlTypeName, line.Name, left, y, right, end))
        row, titles, providers = [], [], []
        first_cell_bounds = None
        for cell in _children(line, pid, _MAX_COLS + 1):
            title = cell.ControlTypeName in ("HeaderControl", "HeaderItemControl")
            column = len(titles) - 1 if title else len(row)
            if view and (view.shown <= column < w or (pages and line.IsOffscreen)):
                _require(cell.IsOffscreen and _inside(_rect(cell), cell_bounds)
                         and not _input_risk(getattr(cell, "HelpText", "")))
            elif title:
                _require(_visible(cell, pid, cell_bounds))
            elif not _visible(cell, pid, cell_bounds):
                return rows, None, [], False
            if title:
                _require(not row and not cell.GetFirstChildControl()
                         and not _sensitive(cell.AutomationId) and not _sensitive(cell.Name))
                titles.append(cell)
                continue
            index = cell.GetPattern(_ITEM)
            _require(index and index.Row == len(rows) and index.Column == len(row) < w
                     and index.RowSpan == index.ColumnSpan == 1 and len(titles) <= 1
                     and cell.ControlTypeName in ("EditControl", "TextControl")
                     and not _sensitive(cell.Name) and not _sensitive(cell.AutomationId)
                     and not cell.GetFirstChildControl())
            rect = _rect(cell)
            col = positions[len(row)]
            _require(abs(rect[0] - col[0]) <= 1 and abs(rect[2] - col[2]) <= 1 and rect[1] >= last - 1
                     and left - 1 <= rect[0] and (rect[2] <= right + 1 or (view and col[2] > edge[2]))
                     and abs(y - rect[1]) <= 1 and abs(end - rect[3]) <= 1)
            if first_cell_bounds is None:
                first_cell_bounds = rect
            else:
                _require(abs(first_cell_bounds[1] - rect[1]) <= 1 and abs(first_cell_bounds[3] - rect[3]) <= 1)
            legacy = cell.GetPattern(_LEGACY)
            pattern = cell.GetPattern(_VALUE)
            value = pattern or legacy
            _require(value)
            text = _text(value.Value)
            _require(not legacy or legacy.Value == text)
            if view:
                _require(not _sensitive(text) and not _LEDGER_CURRENCY.search(_caption(text)), "native_sensitive")
                view.layout.append((cell.Name, cell.AutomationId, rect))
            providers.append((cell, index, pattern, legacy))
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
            blank = all(v in ("", "(null)") for v in row)
            if winforms or blank:
                record = line.GetPattern(_LEGACY)
                _require(record and record.Role == 28, "native_grid_row")
                aggregate = record.Value
                # Real blank records have the same cells as the insertion row.
                # A literal marker in a one-column record is still real data.
                if aggregate != ";".join(row):
                    _require(len(rows) == h - 1 and aggregate in _GRID_INSERTIONS
                             and all(v == "(null)" for v in row), "native_grid_ambiguous_row")
                    marker = aggregate
                    writable = False
            records.append((line, titles, providers))
            rows.append(row)
            _require(first_cell_bounds is not None)
            last = first_cell_bounds[3]
        else:
            _require(not rows and not heading and len(titles) in (w, w + 1))
            heading = line, titles
    if marker or view or verify_owner:
        _require(len(rows) == h and records)
        _grid_new_row(control, pid, columns, heading, records, rows, marker, view=view, verify_owner=verify_owner)
    return rows, marker, cells if writable else [], len(rows) == h


def _check_frame_values(fields, tables):
    """Check structured content even when UIA does not expose the same child twice."""
    for field in fields.values():
        _require(not any(_sensitive(t) for t in (field.label, field.value, *field.options)), "native_sensitive")
    for table in tables:
        _require(not _sensitive(table["label"]) and not any(map(_sensitive, table["headers"]))
                 and not any(_sensitive(v) for row in table["rows"] for v in row), "native_sensitive")


def _blank_grid_node(ctrl, legacy, nodes, bounds, blank_cells):
    """WinForms exposes its row header's accessible name as a legacy value."""
    text=legacy.Value
    if not nodes:
        return text=="(null)" and _box(_rect(ctrl),bounds) in blank_cells
    if legacy.Role!=28:
        return False
    heads=[n for n in nodes if n.ControlTypeName in ("HeaderControl","HeaderItemControl")]
    if len(heads)==len(nodes):
        patterns=[n.GetPattern(_LEGACY) for n in heads]
        if not all(p and p.Role==25 for p in patterns):
            return False
        columns=[p.Value for p in patterns if p.Value]
        return bool(columns) and text in (ctrl.Name,";".join(columns))
    cells=[n for n in nodes if n not in heads]
    if not all(_box(_rect(c),bounds) in blank_cells for c in cells):
        return False
    parts=text.split(";")
    return len(parts)==len(cells) and all(v in ("","(null)") for v in parts)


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

    def __init__(self, launch, *, isolated_views=False):
        self._thread = get_ident()
        self.isolated_views=isolated_views
        self._launch = launch
        self._stack = None
        self._open()

    def _access(self, pid, handle):
        return _Windows(pid, handle)

    def _open(self):
        self._last = None
        with ExitStack() as stack:
            pid, handle = stack.enter_context(self._launch())
            try:
                _require(type(pid) is int and pid > 0 and handle)
                diagnostics.record(process_created=True)
                self._ui = self._access(pid, handle)
                if self.isolated_views:
                    self._ui.isolated_views=True
                self._stamp = self._ui.identity()
            except Exception:
                diagnostics.stopped("PROCESS_IDENTITY_UNVERIFIED")
                raise ValueError("native_launch_failed") from None
            self._stack = stack.pop_all()

    def _live(self):
        _require(get_ident() == self._thread and self._stack is not None, "native_session_closed")

    def _window(self):
        self._live()
        _require(self._ui.identity() == self._stamp, "native_process_changed")
        window = _active(self._ui.windows())
        if not window.title.strip() or _sensitive(window.title):
            diagnostics.stopped("WINDOW_BLOCKED")
            raise ValueError("native_unidentified_window")
        return window

    def _observe(self, tables):
        window = self._window()
        try:
            fields, lists = self._ui.inspect(window, tables)
        except Exception as exc:
            reason = diagnostics.control_failure_reason(exc)
            if reason == "UIA_TIMEOUT":
                diagnostics.record(uia_available=False)
            diagnostics.stopped(reason)
            raise
        diagnostics.record(readable_controls=len(fields))
        _require(window == self._window(), "native_window_changed")
        by_id = {field.id: field for field in fields}
        _require(len(fields) == len(by_id) and len({t["id"] for t in lists}) == len(lists),
                 "native_ambiguous")
        if window.owner or window.klass == "#32770":
            if not any(f.kind != "button" and f.enabled for f in fields):
                diagnostics.stopped("WINDOW_BLOCKED" if window.owner else "STARTUP_BLOCKED")
                raise ValueError("native_unexpected_dialog")
        return window, by_id, lists

    def scan(self):
        self._live()
        self._last = None
        try:
            window, fields, tables = self._observe(True)
            self._last = window, fields, deepcopy(tables)
            screen=dict(title=window.title, controls=[f.public() for f in fields.values()], tables=tables)
            if getattr(self._ui,"omitted",0):
                screen["omitted"]=self._ui.omitted
            return screen
        except ValueError:
            raise
        except Exception:
            raise ValueError("native_scan_failed") from None

    def button_capable(self,ident):
        self._live()
        field=self._last[1].get(ident) if self._last else None
        return bool(field and field.kind=="button" and field.enabled and not field.tool)

    def perform_button(self,ident,role,*,desktop,gate,stopped,trace):
        from .private_cua import press_button
        _require(self.button_capable(ident),"native_not_scanned")
        previous,self._last=self._last,None
        omitted=getattr(self._ui,"omitted",0)
        window,fields,tables=self._observe(True)
        _require(previous==(window,fields,tables) and omitted==getattr(self._ui,"omitted",0),"native_control_changed")
        def unchanged():
            return self._observe(True)==previous and omitted==getattr(self._ui,"omitted",0)
        press_button(self._ui,window,fields[ident],role,desktop=desktop,gate=gate,stopped=stopped,
                     trace=trace,recheck=unchanged)
        sleep(.3)

    def perform_cua(self,control_id,value,*,desktop,gate,stopped,trace):
        """Use a single gated tool pair, and never retry through a second channel."""
        from .private_cua import input_text
        self._live()
        previous,self._last=self._last,None
        _require(previous and control_id in previous[1],"native_not_scanned")
        _text(value)
        window,fields,tables=self._observe(True)
        _require(previous==(window,fields,tables),"native_control_changed")
        field=fields[control_id]
        input_text(self._ui,window,field,value,desktop=desktop,gate=gate,stopped=stopped,trace=trace)
        after,current,updated=self._observe(True)
        previous_text=[f.value for f in fields.values() if f.enabled and f.kind=="text" and f.value]
        stable=updated==tables or self.isolated_views and _draft_echo(tables,updated,previous_text)
        _require(after==window and stable and current.get(control_id)==replace(field,value=value),
                 "native_readback_failed")
        def other(group):
            return {k:v for k,v in group.items() if k!=control_id and v.kind!="button"}
        _require(other(current)==other(fields),"native_readback_failed")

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

    def observation_target(self):
        """Return a verified snapshot identity, never an externally chosen HWND."""
        window = self._window()
        _require(self._last and window == self._last[0], "native_window_changed")
        return self._ui.pid, window.hwnd, tuple(self._ui.gui.GetWindowRect(window.hwnd))

    def capture(self) -> bytes:
        """Explicit, read-only assistance. A frame is never an action target."""
        return self._capture()

    def capture_blank(self, *, empty_history=False) -> bytes:
        """Admission for the external review path, stricter than the local OCR path."""
        return self._capture(blank_only=True,empty_history=empty_history)

    def layout_captions(self):
        """Only same-container Static captions independently matched by Win32 and UIA."""
        _, _, bounds = self.observation_target()
        return {f.id:_box(f.caption_rect,bounds) for f in self._last[1].values()
                if f.caption_rect and f.enabled and f.value=="" and not f.cell}

    def _capture(self, *, blank_only=False,empty_history=False):
        self._live()
        previous, self._last = self._last, None
        try:
            _require(previous and self._observe(True) == previous, "native_not_scanned")
            window = previous[0]
            _check_frame_values(previous[1], previous[2])
            options = {"blank_fields":tuple(previous[1].values()),"empty_history":empty_history} if blank_only else {}
            try:
                scope = self._ui.capture_scope(window,**options)
            except (ValueError, PermissionError):
                diagnostics.stopped("IMAGE_SCOPE_DENIED")
                raise
            _capture_size(scope[0])
            _require(self._window() == window, "native_window_changed")
            png = self._ui.paint(window, scope[0])
            _require(self._window() == window and self._ui.capture_scope(window,**options) == scope
                     and self._observe(True) == previous, "native_window_changed")
            if blank_only and scope[3]:
                from math import ceil
                from PIL import Image
                with Image.open(BytesIO(png)) as source:
                    masked=source.convert("RGB")
                masked.paste("#c7cdd4",(0,0,masked.width,ceil(scope[3]*masked.height)))
                output=BytesIO()
                masked.save(output,format="PNG")
                png=output.getvalue()
            self._last = previous
            return png
        except ValueError as exc:
            reason = {"native_sensitive": "IMAGE_SCOPE_DENIED", "native_capture_unverified": "IMAGE_SCOPE_DENIED",
                      "native_capture_bounds": "IMAGE_SCOPE_DENIED", "native_capture_blank": "IMAGE_BLANK",
                      "native_capture_failed": "IMAGE_CAPTURE_FAILED"}.get(str(exc))
            if reason:
                diagnostics.stopped(reason)
            raise
        except Exception:
            diagnostics.stopped("IMAGE_CAPTURE_FAILED")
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


def _associate(controls, rects, labels, parents=None):
    """Confirm a neighbouring caption in the same container, for LTR and RTL.

    UIA's Name may come from the *tab* order. A caption can describe only
    one adjacent control. Geometry informs the label, never the action.
    """
    if not labels:
        return controls
    if parents is None:
        parents={f.hwnd:f.parent for f in controls}
    fields=[f for f in controls if f.kind in ("text","select") and not f.cell]
    if not fields:
        return controls
    from .nocode_grid import declared_units
    matches={f.hwnd:[] for f in fields}
    for parent,rect,raw in labels:
        left,top,right,bottom=rect
        h=bottom-top
        if h<=0 or right<=left:
            continue
        targets=[]
        for field in fields:
            if field.parent!=parent:
                continue
            x,y,x2,y2=rects[field.hwnd]
            gap=max(x-right,left-x2)
            if not (-2<=gap<=h*10 and y-h//3<=(top+bottom)//2<min(y2+h//3,y+2*h)):
                continue
            if min(bottom,y2)-max(top,y)<min(h,y2-y)*0.55:
                continue
            # A risky or unreadable caption remains disqualifying even
            # when a required-field glyph covers its trailing edge.
            if not raw.strip() or _input_risk(raw):
                matches[field.hwnd].append((rect,""))
                continue
            start,stop=(right,x) if right<=x else (x2,left)
            if any(start < rects[k][2] and rects[k][0] < stop and
                   max(top,y,rects[k][1]) < min(bottom,y2,rects[k][3])
                   for k,p in parents.items() if p==parent and k!=field.hwnd and k in rects):
                continue
            targets.append((gap,field.hwnd))
        targets.sort()
        if targets:
            closest=targets[0][0]
            nearby=[hwnd for gap,hwnd in targets if gap-closest<=max(2,h//2)]
            for hwnd in nearby:
                matches[hwnd].append((rect,raw if len(nearby)==1 else ""))
    result=[]
    for field in controls:
        candidates=matches.get(field.hwnd)
        if not candidates or field.cell or field.kind not in ("text","select"):
            result.append(field)
            continue
        if len(candidates)!=1:
            continue
        rect,raw=candidates[0]
        label=raw.replace("&","").strip().rstrip(":：").strip()
        # A visual caption cannot remove the original field's risk or units.
        if (not 0<len(label)<=100 or not label.isprintable() or not any(k.isalnum() for k in label)
                or _input_risk(label)
                or re.search(r"\bamount\b|金额|口令|授权",label,re.I)):
            continue
        if _caption(field.label)!=_caption(label):
            from .field_binding import sensitive_label
            if (declared_units(field.label) or sensitive_label(field.label) or _input_risk(field.label)
                    or re.search(r"price|amount|total|value|cost|qty|quantity|payment|salary|rate|balance|"
                                 r"unit|weight|fee|stock|count|currency|tax|volume|[$€£¥%]|金额|数量|件数|"
                                 r"单价|合计|余额|税|费|币|价|单元|单位|重量|千克|公斤|厘米|毫升|"
                                 r"\b(?:mg|kg|g|lb|lbs|oz|ml|cl|l|m|mm|km|cm|hr|usd|eur|jpy|gbp|cny|rmb|cad|aud|inr|hkd)\b",
                                 unicodedata.normalize("NFKC",field.label),re.I)):
                continue
        key=_id("caption-v1",field.id,field.label,_relative(rect,rects[field.hwnd]),label)
        result.append(replace(field,id=key,label=label,caption_rect=rect,
                              contact_only=field.contact_only or _contact_caption(label)))
    return result


def untitled_identity(node, hwnd, pid, klass):
    """Identify an unowned root without borrowing a caption from its children."""
    if (not node or node.NativeWindowHandle != hwnd or node.ProcessId != pid or not pid
            or node.ControlTypeName != "WindowControl" or node.IsOffscreen or node.IsPassword or node.Name):
        return ""
    aid = node.AutomationId or ""
    if (not aid.strip() or aid.isdecimal() or not aid.isprintable() or len(aid) > 100
            or any(_sensitive(t) or _dangerous(t) for t in (aid, getattr(node, "HelpText", "")))):
        return ""
    return "Untitled " + _id("root-v1", _class(klass), aid)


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
        _require(self.proc.GetProcessId(self.handle) == self.pid, "native_process_ended")
        wait = self.event.WaitForSingleObject(self.handle, 0)
        if wait == 0:
            diagnostics.record(process_alive=False)
            diagnostics.stopped("PROCESS_EXITED")
        _require(wait == 258, "native_process_ended")
        diagnostics.record(process_alive=True)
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
            started = monotonic()
            idle_timeout = self.event.WaitForInputIdle(self.handle, 4000) == 258
            diagnostics.record(input_idle_timeout=idle_timeout)
            deadline = monotonic() + 5
            while monotonic() < deadline:
                self.identity()
                g.EnumWindows(visit, None)
                if result:
                    sleep(0.15)
                    result.clear()
                    break
                sleep(0.05)
        else:
            started = None
        g.EnumWindows(visit, None)
        if started is not None:
            diagnostics.record(window_wait_ms=round((monotonic() - started) * 1000))
            if not result and idle_timeout:
                diagnostics.record(visible_roots=0, disabled_roots=0, owned_windows=0)
                diagnostics.stopped("WINDOW_WAIT_TIMEOUT")
        return [w if w.title.strip() else replace(w,title=self._untitled(w.hwnd,w.owner,w.klass))
                for w in result]

    def _untitled(self, hwnd, owner, klass):
        """Use a stable native identity for a single, process-owned untitled root."""
        if owner or klass=="#32770":
            return ""
        return untitled_identity(self.auto.ControlFromHandle(hwnd), hwnd, self.pid, klass)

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
        if klass=="edit" and role=="EditControl" and _contact_caption(aid) and _contact_caption(name):
            if _input_risk(getattr(ctrl,"HelpText","")):
                return None
        elif _sensitive(aid) or _sensitive(name) or _dangerous(aid) or _dangerous(name):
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
            except Exception as exc:
                if diagnostics.control_failure_reason(exc) == "UIA_TIMEOUT":
                    raise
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
                    excluded=[]
                    headers, rows, complete = _grid(ctrl, self.pid, rect, editors if eligible else None,
                        excluded=excluded if eligible and getattr(self,"isolated_views",False) else None)
                    if excluded:
                        return dict(id=_id("business-columns-v1",signature,headers,excluded),
                                    label=aid,headers=headers,rows=rows,complete=complete,
                                    source="business_columns",unread=excluded)
                    fields = self._details_fields(host, signature, aid, bounds, headers, rows, editors)
                    if fields is not None:
                        return fields
            except Exception as exc:
                # An unavailable provider, a sensitive header or an ambiguous
                # record is never evidence for an empty or complete list.
                draft = self._drafts.setdefault(hwnd, None)
                if draft:
                    draft.revoked = True
                if diagnostics.control_failure_reason(exc) == "UIA_TIMEOUT":
                    raise
                if draft:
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
                if tabular_candidate(aid, style, value):
                    if not tables:
                        return None
                    # Never expose this control as a writable field, even if parsing fails.
                    try:
                        headers,rows=tabular_register(ctrl,value,self._send(hwnd,0xBA))
                        _require(self._read(hwnd)==value)
                        complete=True
                    except ValueError:
                        headers,rows,complete=[],[],False
                    return dict(id=_id("tabular-v1",signature),label=aid,headers=headers,rows=rows,complete=complete,
                                source="tabular")
            else:
                kind = "select"
                value, options = self._combo(hwnd, style)
                if any(_sensitive(option) or _dangerous(option) for option in options):
                    return None
                enabled = enabled and bool(options) and len(set(options)) == len(options)
            # Do not use edit contents or the selected option as the locator.
            label = "" if name == value or name in options else name.strip().rstrip(":：").strip()
            label = label or aid or kind.capitalize()
            if (re.search(r"fee|charge|freight|tax|price|total|cost|currency|amount|balance|qty|quantity|payment",aid,re.I)
                    and not re.search(r"fee|charge|freight|tax|price|total|cost|currency|amount|balance|qty|quantity|payment|税|费|款|价|数量|金额|总计|合计",label,re.I)):
                return None
        else:
            return None
        identifier=bool(kind=="text" and getattr(self,"isolated_views",False) and
            re.fullmatch(r"(?:txt|tb|textbox|edit|input)[a-z_]{0,24}(?:id|code|number)",aid,re.I)
            and not re.search(r"sum|total|pay|charge|amount|cash|cost|price|fee|tax|qty|quantity|balance|rate",
                              aid+" "+name,re.I))
        return _Field(_id(signature, kind), hwnd, parent, style, kind,
                      _text(label), value, options, enabled, _box(rect, bounds),identifier=identifier,
                      contact_only=kind=="text" and (_contact_caption(aid) or _contact_caption(name)))

    def inspect(self, window, tables):
        with self.auto.UIAutomationInitializerInThread():
            controls, lists, _ = self._inspect(window, tables)
            return controls, lists

    def _inspect(self, window, tables):
        g = self.gui
        controls, lists, handles = [], [], []
        bounds = g.GetWindowRect(window.hwnd)
        g.EnumChildWindows(window.hwnd, lambda h, _: handles.append(h), None)
        diagnostics.record(win32_controls=len(handles))
        _require(len(handles) <= 1024, "native_too_many_controls")
        parents, rects = {}, {window.hwnd: bounds}
        for hwnd in handles:
            if g.IsWindowVisible(hwnd):
                self._guard(window.hwnd, hwnd)
                parents[hwnd] = g.GetParent(hwnd)
                rects[hwnd] = g.GetWindowRect(hwnd)
        diagnostics.record(hidden_controls=len(handles) - len(parents))
        root = self.auto.ControlFromHandle(window.hwnd)
        _require(root and root.NativeWindowHandle == window.hwnd and root.ProcessId == self.pid)
        diagnostics.record(uia_available=True)
        scope = (bool(window.owner), _class(window.klass), root.AutomationId or "")
        branches, providers = {}, {}
        table_handles=set()
        occluded = 0
        for hwnd, parent in parents.items():
            full = _class(g.GetClassName(hwnd)) in ("window", "listbox", "syslistview32", "toolbarwindow32")
            if not _clear(hwnd, window.hwnd, parents, rects, full=full):
                occluded += 1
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
                table_handles.add(hwnd)
        diagnostics.record(occluded_controls=occluded)
        if tables:
            visible = {f.hwnd for f in controls if f.cell}
            for hwnd, draft in self._drafts.items():
                if draft and hwnd not in visible:
                    draft.revoked = True
        statics={}
        for hwnd,parent in parents.items():
            if _class(g.GetClassName(hwnd))!="static":
                continue
            rect=rects[hwnd]
            statics[hwnd]=""
            if not _clear(hwnd,window.hwnd,parents,rects):
                continue
            node=self.auto.ControlFromHandle(hwnd)
            if (not node or node.ControlTypeName!="TextControl" or node.NativeWindowHandle!=hwnd
                    or node.ProcessId!=self.pid or node.IsOffscreen or node.IsPassword
                    or _input_risk(node.AutomationId)
                    or _sensitive(getattr(node,"HelpText","")) or _dangerous(getattr(node,"HelpText",""))
                    or any(abs(a-b)>1 for a,b in zip(_rect(node),rect, strict=False))):
                continue
            raw=self._read(hwnd)
            _require(g.GetParent(hwnd)==parent and g.GetWindowRect(hwnd)==rect and self._owned(hwnd),
                     "native_label_changed")
            same=_caption(raw.replace("&",""))==_caption((node.Name or "").replace("&",""))
            statics[hwnd]=raw if same else ""
        captions=[]
        edits={f.hwnd for f in controls if f.kind in ("text","select") and not f.cell}
        glyphs={h for h,raw in statics.items() if raw.strip() in ("*","＊")
                and rects[h][2]-rects[h][0]<=2*(rects[h][3]-rects[h][1])}
        for hwnd,raw in statics.items():
            if hwnd in glyphs:
                continue
            parent=parents[hwnd]
            rect=rects[hwnd]
            # Allow a verified required marker in the caption margin and
            # DPI-rounded editor edges, never an obstruction at its center.
            left,_,right,_=rect
            peers=parents.copy()
            for h in edits|glyphs:
                if parents.get(h)==parent:
                    overlap=min(right,rects[h][2])-max(left,rects[h][0])
                    if 0<overlap<=(max(2,(right-left)//4) if h in glyphs else 2):
                        peers.pop(h)
            if not _clear(hwnd,window.hwnd,peers,rects,full=True):
                raw=""
            captions.append((parent,rect,raw))
        controls=_associate(controls,rects,captions,parents)
        if tables:
            represented=table_handles|{f.hwnd for f in controls}
            self.omitted=sum(1 for h,p in parents.items() if h not in represented
                and _class(g.GetClassName(h)) in ("edit","combobox","sysdatetimepick32","richedit","richedit20w")
                and _class(g.GetClassName(p)) not in ("combobox","sysdatetimepick32")
                and getattr(g,"IsWindowEnabled",lambda _:True)(h))
        controls.sort(key=lambda f: f.box[1::-1])
        counts = Counter(f.label for f in controls)
        indexes = Counter()
        for i, field in enumerate(controls):
            if counts[field.label] > 1:
                indexes[field.label] += 1
                controls[i] = replace(field, label=f"{field.label} [{indexes[field.label]}]")
        return controls, lists, providers

    def capture_scope(self, window, *, blank_fields=None, empty_history=False):
        """Inspect even fields omitted from scan(), including non-HWND UIA nodes."""
        g, root = self.gui, window.hwnd
        bounds = g.GetWindowRect(root)
        counters = {f.hwnd for f in blank_fields or () if empty_history and f.kind=="text"
                    and not f.enabled and f.value=="0" and not f.cell}
        blank_cells = {tuple(f.box) for f in blank_fields or () if f.cell and f.box and not f.value}
        title_end=0.0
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
                nodes = list(_children(ctrl, self.pid, 2048 - count - len(todo)))
                if blank_fields is not None:
                    # RichEdit, hosted and windowless edits may have been excluded
                    # from the writable set. Inspect their values *before* paint.
                    role=ctrl.ControlTypeName
                    _require(role!="DocumentControl", "native_capture_unverified")
                    provider=ctrl.GetPattern(_VALUE)
                    if role=="TitleBarControl":
                        # A Windows title bar can expose the window caption as
                        # an editable ValuePattern. Never include that strip.
                        rect=_rect(ctrl)
                        _require(not provider or provider.Value in ("",window.title),"native_capture_unverified")
                        end=(rect[3]-bounds[1])/(bounds[3]-bounds[1])
                        _require(0<end<=.25,"native_capture_unverified")
                        title_end=max(title_end,end)
                    elif provider:
                        value=provider.Value
                        _require(value=="" or (hwnd in counters and value=="0")
                                 or (value=="(null)" and _box(_rect(ctrl),bounds) in blank_cells),
                                 "native_capture_unverified")
                    elif role in ("EditControl","ComboBoxControl"):
                        _require(hwnd in edits,"native_capture_unverified")
                    if role in ("CustomControl","DataItemControl","EditControl","ComboBoxControl"):
                        legacy=ctrl.GetPattern(_LEGACY)
                        text=getattr(legacy,"Value","") if legacy else ""
                        if text and not (hwnd in counters and text=="0"):
                            _require(_blank_grid_node(ctrl,legacy,nodes,bounds,blank_cells),"native_capture_unverified")
                if hwnd:
                    _require(hwnd in visible)
                    seen.add(hwnd)
                    if _class(g.GetClassName(hwnd))=="static":
                        raw=self._read(hwnd)
                        _require(not _sensitive(raw) and not _sensitive(getattr(ctrl,"HelpText",""))
                                 and _caption(raw.replace("&",""))==_caption((ctrl.Name or "").replace("&","")),
                                 "native_capture_unverified")
                        tree.append(_id("static",hwnd,raw))
                tree.append(_frame_node(ctrl, len(nodes)))
                todo.extend(nodes)
        _require(seen == visible.keys(), "native_capture_unverified")
        for hwnd in edits:
            self._guard(root, hwnd)
            _require(not g.GetWindowLong(hwnd, -16) & 0x20 and not self._send(hwnd, 0xD2), "native_sensitive")
            value = self._read(hwnd)
            if blank_fields is not None:
                _require(value=="" or hwnd in counters and value=="0","native_capture_unverified")
            _require(not _sensitive(value), "native_sensitive")
            tree.append(_id(hwnd, value))
        if blank_fields is not None:
            return bounds,visible,tuple(tree),title_end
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
