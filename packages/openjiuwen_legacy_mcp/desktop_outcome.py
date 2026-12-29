"""Read-only evidence of a desktop submission. A click alone proves nothing."""
from __future__ import annotations

import ctypes
import io
import logging
import re
import time
from collections import deque
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Mapping

from . import desktop_uia
from .desktop_adapter import Win32DesktopBackend, _native_field_label
from .windows_ocr import extract_ocr_words_from_png

logger = logging.getLogger(__name__)


def business_id(params: Mapping[str, Any]) -> str:
    """Keep the supplied text, including leading zeroes. Never infer from row codes."""
    values = {}
    for key, value in params.items():
        name = re.sub(r"[\s_:\-：*]", "", str(key).casefold())
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            values[name] = str(value)
    for name in ("businessid", "业务单号", "业务编号", "申请单号", "报销单号", "采购单号", "订单号", "订单编号",
                 "合同编号", "付款单号", "发运单号", "盘点单号", "合同号",
                 "单据编号", "申请编号", "单据号", "单号", "发票号码", "发票号", "ordernumber", "orderno", "orderid",
                 "documentno", "documentid", "invoiceid", "invoiceno", "员工编号", "employeeid", "employeeno",
                 "number", "code", "casetoken"):
        if name in values:
            return values[name]
    documents = [v for k, v in values.items() if k.endswith("单号") and k != "运单号" and not re.search(r"\d+行", k)]
    if len(documents) == 1:
        return documents[0]
    return ""


@dataclass(frozen=True)
class Window:
    hwnd: int
    pid: int
    title: str
    owner: int
    enabled: bool

    def same_as(self, other):
        return other and (self.hwnd, self.pid, self.title, self.owner) == (
            other.hwnd, other.pid, other.title, other.owner)


@dataclass(frozen=True)
class Observation:
    labels: frozenset[str] = frozenset()
    footer: frozenset[str] = frozenset()
    modal: int = 0
    valid: bool = True
    window: Window | None = None
    owners: tuple[Observation, ...] = ()
    owned: frozenset[Window] = frozenset()
    page: str = ""
    fields: tuple[tuple[str, str], ...] = ()
    number: str = ""


def _window(hwnd, backend):
    if not isinstance(backend, Win32DesktopBackend):
        return None
    user = backend._user32
    handle = wintypes.HWND(hwnd)
    pid = backend.window_process_id(hwnd)
    if not pid or not user.IsWindowVisible(handle):
        return None
    user.GetWindow.restype = wintypes.HWND
    # Top-level captions are available without sending messages to another process.
    title = ctypes.create_unicode_buffer(user.GetWindowTextLengthW(handle) + 2)
    user.GetWindowTextW(handle, title, len(title))
    return Window(hwnd, pid, title.value, user.GetWindow(handle, 4) or 0,
                  bool(user.IsWindowEnabled(handle)))


def _owned(window, backend):
    """Read only directly owned top-level windows in the target process."""
    user = backend._user32
    found = []
    enum = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def collect(hwnd, _):
        if (backend.window_process_id(hwnd) == window.pid and
                user.GetWindow(wintypes.HWND(hwnd), 4) == window.hwnd):
            found.append(hwnd)
        return True
    if not user.EnumWindows(enum(collect), 0):
        raise OSError("Could not enumerate owned windows")
    return frozenset(w for h in found if (w := _window(h, backend)) and w.title
                     and w.pid == window.pid and w.owner == window.hwnd)


def _page(hwnd, backend):
    if isinstance(backend, Win32DesktopBackend):
        from .desktop_tabs import current_page
        return current_page(hwnd)
    return ""


def _inputs(nodes):
    fields = []
    for node in nodes:
        if node.visible and re.search(r"^(?:windowsforms\d+\.)?(?:edit|textbox|combobox)\b", node.class_name, re.I):
            label = _native_field_label(node, nodes)
            if label:
                fields.append((label, node.text.strip()))
    return tuple(sorted(fields))


def _document(fields):
    # A blank or ambiguous document field is still a boundary. A modeless
    # document can itself be owned by a different document in the same PID.
    candidates = [value for key, value in fields if business_id({key: "x"})]
    if not candidates:
        return None
    return candidates[0] if len(candidates) == 1 else ""


def _chain(hwnd, backend):
    window = _window(hwnd, backend)
    if window is None and isinstance(backend, Win32DesktopBackend):
        raise ValueError("Window disappeared")
    seen = set()
    while hwnd not in seen and len(seen) < 10:
        seen.add(hwnd)
        nodes = backend.inspect_controls(hwnd)
        fields = _inputs(nodes)
        yield window, nodes, fields
        if not window or not window.owner or _document(fields) is not None:
            break
        if len(seen) > 1 and window.enabled:
            break
        owner = _window(window.owner, backend)
        if not owner or owner.pid != window.pid:
            break
        hwnd, window = owner.hwnd, owner


def context_business_id(hwnd, backend) -> str:
    try:
        for _, _, fields in _chain(hwnd, backend):
            if number := _document(fields):
                return number
    except Exception:
        logger.debug("Document number unavailable", exc_info=True)
    return ""


def _uia_labels(hwnd: int) -> set[str]:
    """The normal input scanner intentionally skips UIA status bars and labels."""
    auto = desktop_uia.auto
    if auto is None:
        return set()
    labels = set()
    try:
        deadline = time.monotonic() + .4
        with auto.UIAutomationInitializerInThread():
            queue = deque([auto.ControlFromHandle(hwnd)])
            for index in range(120):
                if not queue or time.monotonic() >= deadline:
                    break
                item = queue.popleft()
                kind = desktop_uia._safe_control_type(item)
                if item.IsOffscreen or (index and kind == "WindowControl"):
                    continue
                if kind in {"TextControl", "StatusBarControl"}:
                    name = desktop_uia._safe_control_name(item)
                    if name:
                        labels.add(name)
                if kind in {"WindowControl", "PaneControl", "GroupControl", "StatusBarControl", "CustomControl"}:
                    queue.extend(item.GetChildren())
    except Exception:
        logger.debug("UIA receipt unavailable", exc_info=True)
    return labels


def _footer(hwnd, backend, nodes):
    """Read owner-drawn status text locally, excluding input and action surfaces."""
    from PIL import Image, ImageDraw

    png, _ = backend.capture_window_png(hwnd)
    image = Image.open(io.BytesIO(png)).convert("RGB")
    w, h = image.size
    draw = ImageDraw.Draw(image)
    for node in nodes:
        if re.search("edit|combo|button|textbox|listbox", node.class_name, re.I):
            x, y, width, height = node.rel_bbox
            draw.rectangle((x*w, y*h, (x+width)*w, (y+height)*h), fill="white")
    # Small Chinese glyphs can split into separate OCR tokens next to long IDs.
    # Enlarge the masked strip before recognition, keeping the receipt rules exact.
    strip = image.crop((0, int(.88*h), w, h))
    scale = min(2, 4000 / max(strip.size))
    if scale > 1:
        strip = strip.resize((round(w * scale), round(strip.height * scale)), Image.Resampling.BICUBIC)
    data = io.BytesIO()
    strip.save(data, "PNG")
    words = extract_ocr_words_from_png(data.getvalue(), timeout_s=2)
    # OCR may interleave words from two lines. Cluster using glyph centres.
    lines = []
    for word in words:
        x, y, width, height = word["rel_bbox"]
        center = y + height / 2
        for anchor, row in lines:
            if abs(center - anchor) < .09:
                break
        else:
            row = []
            lines.append((center, row))
        row.append((x, width, word["text"]))
    parts = set()
    for _, row in lines:
        previous, text = 0, ""
        for x, width, token in sorted(row):
            if x - previous > .045 and text:
                parts.add(text)
                text = ""
            text += token
            previous = x + width
        parts.add(text)
    return frozenset(parts)


def _read(hwnd, backend, window, nodes, fields, *, owners=(), native_only=False):
    labels = frozenset(n.text.strip() for n in nodes if n.visible and n.text and
                       re.search(r"^(?:windowsforms\d+\.)?(?:static|label|statusbar|msctls_statusbar32|uia:(?:text|statusbar))\b",
                                 n.class_name, re.I))
    owned = _owned(window, backend) if window and not native_only else frozenset()
    modal = next((w.hwnd for w in owned if w.enabled), 0) if window and not window.enabled else 0
    footer = frozenset()
    if isinstance(backend, Win32DesktopBackend) and not native_only and not modal:
        labels |= _uia_labels(hwnd)
        try:
            footer = _footer(hwnd, backend, nodes)
        except Exception:
            logger.debug("No readable footer", exc_info=True)
    number = _document(fields) or next((o.number for o in owners if o.number), "")
    return Observation(labels, footer, modal, window=window, owners=owners, owned=owned,
                       page=_page(hwnd, backend), fields=fields, number=number)


def observe(hwnd: int, backend: Any) -> Observation:
    try:
        current, *parents = _chain(hwnd, backend)
        owners = tuple(_read(w.hwnd, backend, w, nodes, fields, native_only=True)
                       for w, nodes, fields in parents)
        return _read(hwnd, backend, *current, owners=owners)
    except Exception:
        logger.debug("Desktop receipt unavailable", exc_info=True)
        return Observation(valid=False)


_DUPLICATE = re.compile("重复(?:写入|提交|保存|单号)|已拦截|duplicate")
_FAILURE = re.compile("拒绝|拒收|驳回|校验失败|验证失败|未通过|保存失败|提交失败|未写入|不能为空|"
                      "rejected|validationfailed|savefailed|notsaved|submissionfailed")
_CONFIRM = re.compile("确认(?:提交|保存|写入)|是否(?:提交|保存)|confirm(?:save|submission)|areyousure")
_PENDING = re.compile("提交中|保存中|正在提交|正在处理|等待|待审核|待处理|已取消|已返回|pending|saving|[?？]")
_RECEIPT = re.compile(r"^已保存\s*#\s*([1-9]\d*)\b(?:\s*[·•|]\s*([\w.-]+)\s*(?:[·•|]|$))?")
_POSTED = re.compile(r"^POSTED\s+([\w.-]+)\s*\|\s*\S", re.I)
_SUCCESS = re.compile(r"^(?:已保存#[1-9]\d*|(?:保存成功|提交成功|写入成功|已保存|已提交)[。！!]?$|"
                      r"(?:saved|savedsuccessfully|submitsuccessful|submittedsuccessfully|successfullysaved)[.!]?$)")


def _classify(before: Observation, after: Observation, expected_number=""):
    changed = after.labels - before.labels
    # Missing baseline OCR cannot establish freshness of a pre-existing receipt.
    if before.footer:
        changed |= after.footer - before.footer
    # Check every new receipt before accepting any generic success or page transition.
    # The operation may be bound to a UIA value or an explicit business reference even
    # when this read-only observer cannot see a native document field.
    expected = expected_number or before.number or after.number
    if expected:
        if any(number and number != expected for number in (before.number, after.number)):
            return "UNVERIFIED", "目标窗口单号与登记单号不一致，请核对原动作。"
        for line in changed:
            posted = _POSTED.match(line.strip())
            saved = _RECEIPT.match(line.strip())
            if ((posted and posted[1] != expected)
                    or (saved and saved[2] and saved[2] != expected)):
                return "UNVERIFIED", "回执单号与登记单号不一致，已暂停此目标。"
    texts = [re.sub(r"\s+", "", line.casefold()) for line in changed]
    if any(_DUPLICATE.search(t) for t in texts):
        return "FAILED", "目标提示重复提交或写入已拦截，请核对原单。"
    if any(_FAILURE.search(t) for t in texts):
        return "FAILED", "目标提示校验失败、拒绝或未写入。"
    if after.modal or any(_CONFIRM.search(t) for t in texts):
        return "AWAITING_CONFIRMATION", "目标正在等待人工确认，未操作弹窗。"
    if any(_PENDING.search(t) for t in texts):
        return None
    serials = {m[1] for line in before.labels if (m := _RECEIPT.match(line))}
    for line in after.labels - before.labels:
        receipt = _RECEIPT.match(line)
        if receipt and receipt[1] in serials:
            return None
    old_ids = {m[1] for line in before.labels if (m := _POSTED.match(line))}
    for line in sorted(after.labels - before.labels):
        posted = _POSTED.match(line)
        if posted and posted[1] not in old_ids:
            return "COMPLETED", line
    for text in sorted(texts):
        if _SUCCESS.match(text):
            return "COMPLETED", text
    return None


def _after(hwnd, backend, baseline):
    if not baseline.window:
        return baseline, observe(hwnd, backend)
    for before in (baseline, *baseline.owners):
        original = before.window
        current = _window(original.hwnd, backend)
        if not current:
            continue
        if not original.same_as(current):
            break
        if before is baseline:
            after = observe(hwnd, backend)
            if original.same_as(after.window):
                return before, after
        elif current.enabled:
            nodes = backend.inspect_controls(current.hwnd)
            after = _read(current.hwnd, backend, current, nodes, _inputs(nodes), native_only=True)
            if after.number == before.number:
                return before, after
        break
    return baseline, Observation(valid=False)


def _returned_fields(source, before, after):
    """Require a change and an exact read-back for every shared input label."""
    original, previous, current = dict(source.fields), dict(before.fields), dict(after.fields)
    if any(len(dict(item.fields)) != len(item.fields) for item in (source, before, after)):
        return False
    common = original.keys() & previous.keys()
    return (any(original[key] != previous[key] for key in common)
            and all(original[key] == current.get(key) for key in common))


def _step(before, after, baseline, goal, details, expected_number=""):
    returned = before is not baseline
    if returned:
        details["next_window"] = before.window.title
    if after.page:
        details["active_page"] = after.page
    old_handles = {w.hwnd for w in before.owned}
    fresh = [w for w in after.owned if w.enabled and w.hwnd not in old_handles]
    if len(fresh) == 1:
        details["next_window"] = fresh[0].title
    if result := _classify(before, after, expected_number):
        return result
    if returned:
        changes = after.labels - before.labels
        if any(re.search("已带回|已回填", t) for t in changes) and _returned_fields(baseline, before, after):
            details["_destination"] = after.window
            return "BACKFILLED", "已核实信息回填至原窗口，尚未核实保存。"
        if re.match(r"取消|返回|cancel|back", goal.strip(), re.I) and before.fields == after.fields:
            if not changes or any(re.search("已取消|已返回", t) for t in changes):
                return "CANCELLED", "已核实子窗口关闭并返回原窗口，未检测到提交回执。"
    elif len(fresh) == 1:
        details["_destination"] = fresh[0]
        return "WINDOW_OPENED", "已核实目标打开了新的非模态窗口。"
    elif (before.page and after.page and after.page != before.page and
          re.search(r"[上下]一?页|[上下]一步|next|previous|back", goal, re.I)):
        details["_destination"] = after.window
        return "NAVIGATED", "已核实当前页面切换。"


def verify_action(hwnd: int, backend: Any, baseline: Observation, goal: str,
                  expected_number: str = "") -> tuple[str, str, dict]:
    """Require two matching observations on the original window or surviving owner."""
    deadline = time.monotonic() + 6
    previous = None
    details = {}
    while baseline.valid and time.monotonic() < deadline:
        details = {"business_id": baseline.number} if baseline.number else {}
        try:
            before, current = _after(hwnd, backend, baseline)
            result = _step(before, current, baseline, goal, details, expected_number) if current.valid else None
            if result and result[0] == "UNVERIFIED":
                # A later success message cannot erase an explicit contradiction.
                return result[0], result[1], details
            evidence = (result, details, current.window, current.owned)
        except Exception:
            logger.debug("Desktop transition unavailable", exc_info=True)
            result = evidence = None
        if result and evidence == previous:
            if result[0] == "COMPLETED":
                return "COMPLETED", "已核实目标窗口新增的成功回执。", details
            return result[0], result[1], details
        previous = evidence
        time.sleep(.15)
    return "UNVERIFIED", "已发出操作，未能核实新的保存回执。请先核对目标记录，避免重复提交。", details


def verify(hwnd: int, backend: Any, baseline: Observation) -> tuple[str, str]:
    return verify_action(hwnd, backend, baseline, "")[:2]
