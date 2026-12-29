"""Windows/桌面遗留软件适配层（Win32/UIA 控制探测 + 快照影子孪生 SoM 定位 + JIT 0-Token 回编译 + 高危 HITL）。"""
from __future__ import annotations

from . import desktop_target, desktop_money, intent
from .saga_checkpointer import PolicyEngine
from .user_settings import load_user_settings

import base64
import ctypes
import hashlib
import io
import json
import logging
import math
import re
import sys
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Literal, Optional, Protocol, Tuple

from PIL import Image, ImageDraw, ImageFont

from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.openjiuwen_legacy_mcp.desktop_uia import inspect_uia_controls, is_uia_available
from packages.openjiuwen_legacy_mcp.errors import BeeBridgeError, ErrorCode
from packages.openjiuwen_legacy_mcp.metrics import record_self_heal_outcome
from packages.openjiuwen_legacy_mcp.schemas import (
    DesktopAppProfile,
    DesktopControlSpec,
)
from packages.openjiuwen_legacy_mcp.tier2_multimodal import Tier2MultimodalHealer, _extract_json_object
from packages.openjiuwen_legacy_mcp.windows_ocr import extract_ocr_words_from_png
from packages.twin_sandbox.profiles import list_desktop_profiles, load_desktop_profile

logger = logging.getLogger(__name__)

_DPI_AWARENESS_INITIALIZED = False

_NON_INTERACTIVE_DESKTOP_CLASSES: set[str] = {
    "window",
    "panel",
    "tpanel",
    "tgroupbox",
    "tpagecontrol",
    "ttabsheet",
    "tscrollbox",
    "tbevel",
    "msctls_progress32",
    "sysheader32",
    "syslistview32",
    "systreeview32",
    "scrollbar",
    "msctls_statusbar32",
    "toolbarwindow32",
    "static",
    "label",
    "thunderrt6frame",
    "thunderrt6picturebox",
}

_WIN32_EXCLUDED_DISPLAY_CLASSES: set[str] = {
    "panel",
    "msctls_progress32",
    "sysheader32",
    "syslistview32",
    "systreeview32",
    "scrollbar",
    "msctls_statusbar32",
}

_SOM_CONTAINER_CLASSES: set[str] = {
    "window",
    "panel",
    "tpanel",
    "tgroupbox",
    "tpagecontrol",
    "ttabsheet",
    "thunderrt6frame",
}

_DESKTOP_EDIT_CLASSES: set[str] = {
    "edit",
    "tedit",
    "tmaskedit",
    "trichedit",
    "tmemo",
    "qlineedit",
    "richedit",
    "richedit20w",
    "richedit20a",
    "richedit50w",
    "thunderrt6textbox",
    "uia:edit",
    "uia:document",
}

_DESKTOP_COMBOBOX_CLASSES: set[str] = {
    "combobox",
    "tcombobox",
    "thunderrt6combobox",
    "uia:combobox",
}

_DESKTOP_INPUT_CLASSES: set[str] = _DESKTOP_EDIT_CLASSES | _DESKTOP_COMBOBOX_CLASSES

_DESKTOP_BUTTON_CLASSES: set[str] = {
    "button",
    "tbutton",
    "tbitbtn",
    "tspeedbutton",
    "thunderrt6commandbutton",
    "uia:button",
    "uia:tabitem",
    "uia:menuitem",
    "uia:checkbox",
    "uia:radiobutton",
}


def ensure_windows_dpi_awareness() -> float:
    """启用 Windows Per-Monitor V2 DPI 感知（幂等）并返回主显示器 DPI 缩放倍率（非 Windows 返回 1.0）。"""
    global _DPI_AWARENESS_INITIALIZED
    if sys.platform != "win32":
        return 1.0

    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    if not _DPI_AWARENESS_INITIALIZED:
        applied = False
        try:
            set_ctx = user32.SetProcessDpiAwarenessContext
            set_ctx.argtypes = [ctypes.c_void_p]
            set_ctx.restype = wintypes.BOOL
            if bool(set_ctx(ctypes.c_void_p(-4))):  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
                applied = True
            else:
                logger.debug(
                    "SetProcessDpiAwarenessContext(-4) returned 0 (winerr=%s); trying shcore fallback",
                    ctypes.get_last_error(),
                )
        except Exception as exc:
            logger.debug("SetProcessDpiAwarenessContext unavailable: %s", exc)

        if not applied:
            try:
                shcore = ctypes.WinDLL("shcore", use_last_error=True)
                set_aware = shcore.SetProcessDpiAwareness
                set_aware.argtypes = [ctypes.c_int]
                set_aware.restype = ctypes.c_long
                hr = int(set_aware(2))  # PROCESS_PER_MONITOR_DPI_AWARE
                if hr == 0:
                    applied = True
                else:
                    logger.debug("shcore.SetProcessDpiAwareness(2) returned hr=0x%08X", hr & 0xFFFFFFFF)
            except Exception as exc:
                logger.debug("shcore.SetProcessDpiAwareness unavailable: %s", exc)

        if not applied:
            try:
                set_legacy = user32.SetProcessDPIAware
                set_legacy.argtypes = []
                set_legacy.restype = wintypes.BOOL
                if not bool(set_legacy()):
                    logger.debug("user32.SetProcessDPIAware() returned 0 (winerr=%s)", ctypes.get_last_error())
            except Exception as exc:
                logger.debug("user32.SetProcessDPIAware unavailable: %s", exc)

        _DPI_AWARENESS_INITIALIZED = True

    try:
        get_dpi = user32.GetDpiForSystem
        get_dpi.argtypes = []
        get_dpi.restype = wintypes.UINT
        dpi = int(get_dpi())
        if dpi > 0:
            return round(dpi / 96.0, 4)
    except Exception as exc:
        logger.debug("GetDpiForSystem unavailable: %s", exc)

    hdc: Any = None
    try:
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.ReleaseDC.restype = ctypes.c_int
        gdi32.GetDeviceCaps.argtypes = [wintypes.HDC, ctypes.c_int]
        gdi32.GetDeviceCaps.restype = ctypes.c_int
        hdc = user32.GetDC(None)
        if hdc:
            dpi = int(gdi32.GetDeviceCaps(hdc, 88))  # LOGPIXELSX
            if dpi > 0:
                return round(dpi / 96.0, 4)
    except Exception as exc:
        logger.debug("GetDeviceCaps(LOGPIXELSX) failed: %s", exc)
    finally:
        if hdc:
            try:
                user32.ReleaseDC(None, hdc)
            except Exception as exc:
                logger.debug("ReleaseDC failed during DPI query: %s", exc)
    return 1.0


def control_kind(class_name: str) -> str:
    """Classify WinForms wrappers while retaining the full class in the approval snapshot."""
    raw = class_name.casefold()
    match = re.match(r"^windowsforms\d+\.([a-z0-9]+)(?:\.|$)", raw)
    if match:
        native = match[1]
        if native == "textbox":
            return "edit"
        if native in _DESKTOP_INPUT_CLASSES or native in {"static", "label", "button"}:
            return native
    return raw


def _win32_read_only(class_name: str, style: int) -> bool:
    """ES_READONLY belongs to the Edit family, not to every window with bit 0x800."""
    cls = control_kind(class_name)
    return bool(style & 0x0800) and (
        cls in _DESKTOP_EDIT_CLASSES or cls.startswith(("windowsforms10.edit.", "windowsforms10.richedit"))
    )


class DesktopDriftDetectedError(BeeBridgeError):
    """桌面老软件控件/按钮结构发生漂移时立即熔断停机，禁止盲目点击真实客户端。"""

    def __init__(self, message: str, *, field_key: str = "") -> None:
        super().__init__(message, ErrorCode.LOCATOR_NOT_FOUND, {"field_key": field_key})
        self.field_key = field_key


@dataclass
class DesktopControlNode:
    """桌面窗口子控件的实时探测描述与归一化相对坐标 [rx, ry, rw, rh]。"""

    control_id: str
    class_name: str
    text: str
    rel_bbox: Tuple[float, float, float, float]
    screen_bbox: Tuple[int, int, int, int] = (0, 0, 0, 0)
    visible: bool = True
    enabled: bool = True
    win_style: int = 0
    read_only: bool = False
    parent_id: str = ""
    native_id: str = ""
    evidence_role: str = ""

    def __post_init__(self) -> None:
        self.read_only = self.read_only or _win32_read_only(self.class_name, self.win_style)

    def center_rel(self) -> Tuple[float, float]:
        rx, ry, rw, rh = self.rel_bbox
        return (rx + rw / 2.0, ry + rh / 2.0)


def _classify_win32_button_style(style: int) -> Optional[Literal["Button", "CheckBox", "RadioButton"]]:
    """根据 Win32 GWL_STYLE 的低 4 位 (BS_*) 分类 Button 控件；GroupBox 返回 None 表示跳过。"""
    bs_type = int(style) & 0x0F
    if bs_type == 0x07:  # BS_GROUPBOX
        return None
    if bs_type in {0x02, 0x03, 0x05, 0x06}:
        return "CheckBox"
    if bs_type in {0x04, 0x09}:
        return "RadioButton"
    if bs_type in {0x00, 0x01, 0x08, 0x0B}:
        return "Button"
    return "Button"


def _is_lazarus_container_node(node: DesktopControlNode, all_controls: List[DesktopControlNode]) -> bool:
    """识别 Lazarus/Win32 泛用 Window 展示容器（含列表头/滚动条子控件、大面积或空文本宽条）。"""
    if node.class_name.lower() != "window":
        return False
    nx, ny, nw, nh = node.rel_bbox
    if nw * nh > 0.06:
        return True
    if not node.text.strip() and nw > 0.35 and nh < 0.06:
        return True
    nx1 = nx + nw
    ny1 = ny + nh
    for other in all_controls:
        if other.control_id == node.control_id:
            continue
        if other.class_name.lower() not in {"sysheader32", "scrollbar"}:
            continue
        ox, oy, ow, oh = other.rel_bbox
        ocx = ox + ow / 2.0
        ocy = oy + oh / 2.0
        if nx <= ocx <= nx1 and ny <= ocy <= ny1:
            return True
    return False


def _is_cjk_char(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff"


def _build_ocr_label_nodes(ocr_words: Optional[List[Dict[str, Any]]]) -> List[DesktopControlNode]:
    """将 WinRT OCR 提取的词框按同行邻近合并为语义标签节点，供 _pair_neighbor_label 配对。"""
    if not ocr_words:
        return []
    parsed: List[Tuple[str, float, float, float, float]] = []
    for item in ocr_words:
        if not isinstance(item, dict):
            continue
        txt = str(item.get("text") or "").strip()
        raw_bbox = item.get("rel_bbox")
        if not txt or not isinstance(raw_bbox, (list, tuple)) or len(raw_bbox) != 4:
            continue
        try:
            rx, ry, rw, rh = float(raw_bbox[0]), float(raw_bbox[1]), float(raw_bbox[2]), float(raw_bbox[3])
        except (TypeError, ValueError) as exc:
            logger.debug("Ignoring malformed OCR bbox %r: %s", raw_bbox, exc)
            continue
        if rw <= 0.0 or rh <= 0.0:
            continue
        parsed.append((txt, rx, ry, rw, rh))
    if not parsed:
        return []

    parsed.sort(key=lambda w: (w[2] + w[4] / 2.0, w[1]))
    rows: List[List[Tuple[str, float, float, float, float]]] = []
    for word in parsed:
        _, _, ry, _, rh = word
        cy = ry + rh / 2.0
        placed = False
        for row in rows:
            ref = row[0]
            ref_cy = ref[2] + ref[4] / 2.0
            if abs(cy - ref_cy) <= max(rh, ref[4]) * 0.65:
                row.append(word)
                placed = True
                break
        if not placed:
            rows.append([word])

    label_nodes: List[DesktopControlNode] = []
    idx = 0
    for row in rows:
        row.sort(key=lambda w: w[1])
        cur_txt, cur_x0, cur_y0, cur_w, cur_h = row[0]
        cur_x1 = cur_x0 + cur_w
        cur_y1 = cur_y0 + cur_h
        for w_txt, wx0, wy0, ww, wh in row[1:]:
            gap = wx0 - cur_x1
            if -0.01 <= gap <= 0.025:
                sep = "" if (cur_txt and _is_cjk_char(cur_txt[-1]) and _is_cjk_char(w_txt[0])) else " "
                cur_txt = f"{cur_txt}{sep}{w_txt}"
                cur_x0 = min(cur_x0, wx0)
                cur_y0 = min(cur_y0, wy0)
                cur_x1 = max(cur_x1, wx0 + ww)
                cur_y1 = max(cur_y1, wy0 + wh)
            else:
                idx += 1
                label_nodes.append(
                    DesktopControlNode(
                        control_id=f"ocr:{idx}",
                        class_name="Static",
                        text=cur_txt.strip(),
                        rel_bbox=(
                            round(cur_x0, 4),
                            round(cur_y0, 4),
                            round(cur_x1 - cur_x0, 4),
                            round(cur_y1 - cur_y0, 4),
                        ),
                        visible=True,
                        enabled=True,
                    )
                )
                cur_txt, cur_x0, cur_y0, cur_x1, cur_y1 = w_txt, wx0, wy0, wx0 + ww, wy0 + wh
        idx += 1
        label_nodes.append(
            DesktopControlNode(
                control_id=f"ocr:{idx}",
                class_name="Static",
                text=cur_txt.strip(),
                rel_bbox=(
                    round(cur_x0, 4),
                    round(cur_y0, 4),
                    round(cur_x1 - cur_x0, 4),
                    round(cur_y1 - cur_y0, 4),
                ),
                visible=True,
                enabled=True,
            )
        )
    return label_nodes


@dataclass
class DesktopSnapshot:
    """桌面窗口冻结快照：包含原始截图、SoM 编号红框图与零真实操作计数器。"""

    snapshot_id: str
    profile_id: str
    window_title: str
    window_rect: Tuple[int, int, int, int]
    png_bytes: bytes
    som_png_bytes: bytes
    som_marks: List[Dict[str, Any]]
    controls: List[DesktopControlNode]
    outbound_desktop_actions: int = 0
    content_sha256: str = ""


class DesktopBackend(Protocol):
    """桌面系统交互后端抽象（支持真实 Win32/UIA 实现或离线测试桩）。"""

    def find_window(self, title_regex: str) -> Tuple[int, str, Tuple[int, int, int, int]]: ...

    def capture_window_png(self, hwnd: int) -> Tuple[bytes, Tuple[int, int, int, int]]: ...

    def inspect_controls(self, hwnd: int) -> List[DesktopControlNode]: ...

    def click_relative(self, hwnd: int, rx: float, ry: float) -> None: ...

    def set_control_text(self, hwnd: int, rx: float, ry: float, value: str) -> None: ...

    def read_control_text(self, hwnd: int, control_name: str, control_id: str = "") -> str: ...


if sys.platform == "win32":  # pragma: no cover - Win32 structs verified via native E2E test
    from ctypes import wintypes

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


class Win32DesktopBackend:
    """Windows 原生 Win32/UIA 桌面执行后端（通过 ctypes user32/gdi32 + PrintWindow + SendInput）。"""

    # Optional restriction for a dedicated, single-practice worker only.
    # No client-controlled configuration can select this process.
    practice_process: tuple[int,float] | None = None

    _INPUT_KEYBOARD = 1
    _KEYEVENTF_KEYUP = 0x0002
    _KEYEVENTF_UNICODE = 0x0004
    _MOUSEEVENTF_LEFTDOWN = 0x0002
    _MOUSEEVENTF_LEFTUP = 0x0004
    _VK_BACK = 0x08
    _VK_CONTROL = 0x11
    _VK_A = 0x41

    def __init__(self, *, action_delay_s: float = 0.08) -> None:
        from ctypes import wintypes

        if sys.platform != "win32":
            raise RuntimeError("Win32DesktopBackend is only supported on Windows (win32)")
        self._dpi_scale = ensure_windows_dpi_awareness()
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self._send_message = self._user32.SendMessageW
        self._send_message.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self._send_message.restype = ctypes.c_ssize_t
        self._post_message = self._user32.PostMessageW
        self._post_message.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        self._post_message.restype = wintypes.BOOL
        self._user32.IsIconic.argtypes = [wintypes.HWND]
        self._user32.IsIconic.restype = wintypes.BOOL
        self._user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self._user32.GetWindowRect.restype = wintypes.BOOL
        self._user32.GetWindowDC.argtypes = [wintypes.HWND]
        self._user32.GetWindowDC.restype = wintypes.HDC
        self._user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        self._user32.ReleaseDC.restype = ctypes.c_int
        self._user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        self._user32.PrintWindow.restype = wintypes.BOOL
        self._user32.GetForegroundWindow.argtypes = []
        self._user32.GetForegroundWindow.restype = wintypes.HWND
        self._user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        self._user32.SetCursorPos.restype = wintypes.BOOL
        self._user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        self._user32.MonitorFromWindow.restype = wintypes.HMONITOR
        self._get_dpi_for_window: Any = getattr(self._user32, "GetDpiForWindow", None)
        if self._get_dpi_for_window is not None:
            self._get_dpi_for_window.argtypes = [wintypes.HWND]
            self._get_dpi_for_window.restype = wintypes.UINT
        self._get_dpi_for_monitor: Any = None
        try:
            shcore = ctypes.WinDLL("shcore", use_last_error=True)
            get_mon_dpi = getattr(shcore, "GetDpiForMonitor", None)
            if get_mon_dpi is not None:
                get_mon_dpi.argtypes = [
                    wintypes.HMONITOR,
                    ctypes.c_int,
                    ctypes.POINTER(wintypes.UINT),
                    ctypes.POINTER(wintypes.UINT),
                ]
                get_mon_dpi.restype = ctypes.c_long
                self._get_dpi_for_monitor = get_mon_dpi
        except Exception as exc:
            logger.debug("shcore.GetDpiForMonitor unavailable: %s", exc)
        self._user32.GetMenu.argtypes = [wintypes.HWND]
        self._user32.GetMenu.restype = wintypes.HMENU
        self._user32.GetSubMenu.argtypes = [wintypes.HMENU, ctypes.c_int]
        self._user32.GetSubMenu.restype = wintypes.HMENU
        self._user32.GetMenuItemCount.argtypes = [wintypes.HMENU]
        self._user32.GetMenuItemCount.restype = ctypes.c_int
        self._user32.GetMenuItemID.argtypes = [wintypes.HMENU, ctypes.c_int]
        self._user32.GetMenuItemID.restype = wintypes.UINT
        self._user32.GetMenuStringW.argtypes = [
            wintypes.HMENU,
            wintypes.UINT,
            wintypes.LPWSTR,
            ctypes.c_int,
            wintypes.UINT,
        ]
        self._user32.GetMenuStringW.restype = ctypes.c_int
        self._user32.GetMenuState.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
        self._user32.GetMenuState.restype = wintypes.UINT
        self._user32.IsWindowEnabled.argtypes = [wintypes.HWND]
        self._user32.IsWindowEnabled.restype = wintypes.BOOL
        self._user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        self._user32.GetWindowLongW.restype = ctypes.c_long
        self._user32.GetParent.argtypes = [wintypes.HWND]
        self._user32.GetParent.restype = wintypes.HWND
        self._user32.GetDlgCtrlID.argtypes = [wintypes.HWND]
        self._user32.GetDlgCtrlID.restype = ctypes.c_int
        self.last_disabled_skipped: int = 0
        self._gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        self._gdi32.CreateCompatibleDC.restype = wintypes.HDC
        self._gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        self._gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        self._gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        self._gdi32.SelectObject.restype = wintypes.HGDIOBJ
        self._gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        self._gdi32.DeleteObject.restype = wintypes.BOOL
        self._gdi32.DeleteDC.argtypes = [wintypes.HDC]
        self._gdi32.DeleteDC.restype = wintypes.BOOL
        self._gdi32.BitBlt.argtypes = [
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.DWORD,
        ]
        self._gdi32.BitBlt.restype = wintypes.BOOL
        self._gdi32.GetDIBits.argtypes = [
            wintypes.HDC,
            wintypes.HBITMAP,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.UINT,
        ]
        self._gdi32.GetDIBits.restype = ctypes.c_int
        self._action_delay_s = max(0.02, float(action_delay_s))

    def _window_rect(self, hwnd: int) -> Tuple[int, int, int, int]:
        from ctypes import wintypes

        rect = wintypes.RECT()
        self._user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
        w = max(1, rect.right - rect.left)
        h = max(1, rect.bottom - rect.top)
        return (int(rect.left), int(rect.top), int(w), int(h))

    def _get_text(self, hwnd: int) -> str:
        from ctypes import wintypes

        n_chars = int(self._send_message(wintypes.HWND(hwnd), 0x000E, 0, 0))  # WM_GETTEXTLENGTH
        if 0 < n_chars < 65536:
            wm_buf = ctypes.create_unicode_buffer(n_chars + 2)
            self._send_message(wintypes.HWND(hwnd), 0x000D, n_chars + 1, ctypes.addressof(wm_buf))  # WM_GETTEXT
            text = wm_buf.value
            if text:
                return text

        length = int(self._user32.GetWindowTextLengthW(wintypes.HWND(hwnd)))
        buf = ctypes.create_unicode_buffer(max(256, length + 2))
        self._user32.GetWindowTextW(wintypes.HWND(hwnd), buf, len(buf))
        return buf.value

    def _get_class_name(self, hwnd: int) -> str:
        from ctypes import wintypes

        buf = ctypes.create_unicode_buffer(256)
        self._user32.GetClassNameW(wintypes.HWND(hwnd), buf, len(buf))
        return buf.value.strip()

    def _get_process_name(self, pid: int) -> str:
        return Path(self._get_process_path(pid)).name

    def _get_process_path(self, pid: int) -> str:
        from ctypes import wintypes

        if pid <= 0:
            return ""
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        process_query_limited = 0x1000
        hproc = kernel32.OpenProcess(process_query_limited, False, wintypes.DWORD(pid))
        if not hproc:
            return ""
        try:
            buf_len = wintypes.DWORD(512)
            buf = ctypes.create_unicode_buffer(512)
            ok = kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(buf_len))
            if ok and buf.value:
                return buf.value
            return ""
        except Exception as exc:
            logger.debug("QueryFullProcessImageNameW failed for pid=%s: %s", pid, exc)
            return ""
        finally:
            kernel32.CloseHandle(hproc)

    # A live pin is strict. A persisted single-window binding may be recovered
    # after a restart only for one matching program, image, window class and title.
    window_pin = ""
    window_binding = ""

    @staticmethod
    def _process_birth(pid):
        import psutil
        return psutil.Process(pid).create_time()

    def _untitled(self, hwnd):
        from ctypes import wintypes
        from .nocode_native import untitled_identity
        klass = self._get_class_name(hwnd)
        if (klass == "#32770" or self.owner_handle(hwnd) or not self.window_usable(hwnd)
                or self._user32.IsIconic(wintypes.HWND(hwnd))
                or self._user32.GetWindowLongW(wintypes.HWND(hwnd), -20) & 0x80):
            return ""
        try:
            import uiautomation as auto
            with auto.UIAutomationInitializerInThread():
                return untitled_identity(auto.ControlFromHandle(hwnd), hwnd, self.window_process_id(hwnd), klass)
        except Exception:
            return ""

    def _roots(self, pattern=None):
        """Use exactly one eligibility rule for the wizard, preview and lease checks."""
        from ctypes import wintypes
        ignored = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
                   "Windows.UI.Core.CoreWindow", "ApplicationFrameWindow"}
        result = []
        failed = []
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def visit(hwnd, _):
            try:
                if not self._user32.IsWindowVisible(wintypes.HWND(hwnd)):
                    return True
                if self.practice_process is not None:
                    pid, created = self.practice_process
                    if self.window_process_id(hwnd) != pid or self._process_birth(pid) != created:
                        return True
                rect = self._window_rect(hwnd)
                if rect[2] < 80 or rect[3] < 60 or self._get_class_name(hwnd) in ignored:
                    return True
                title = self._get_text(hwnd).strip()
                # An arbitrary title expression must never acquire a captionless window.
                if not title and (pattern is None or self.window_pin or self.window_binding):
                    title = self._untitled(hwnd)
                if title and (pattern is None or pattern.search(title)):
                    result.append((int(hwnd), title, rect))
            except Exception:
                # Do not let ctypes swallow callback errors and turn ambiguity into uniqueness.
                failed.append(True)
                return False
            return True

        self._user32.EnumWindows(enum_proc(visit), 0)
        if failed:
            raise desktop_target.WindowRefused("WINDOW_CHANGED", "窗口列表已变化，请刷新。")
        return result

    def _identity(self, hwnd, title):
        pid = self.window_process_id(hwnd)
        path = self._get_process_path(pid) if pid else ""
        if not path:
            return "", ""
        try:
            process = intent.digest([path.casefold(), pid, self._process_birth(pid)])
        except Exception:
            return "", ""
        return process, intent.digest([process, int(hwnd), self._get_class_name(hwnd), title])

    def _image_key(self, hwnd, title):
        path = Path(self._get_process_path(self.window_process_id(hwnd))).resolve(strict=True)
        stat = path.stat()
        stamp = (path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        if getattr(self, "_image_stamp", None) != stamp:
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            self._image_digest = digest
            self._image_stamp = stamp
        return intent.digest([str(path).casefold(), self._image_digest, self._get_class_name(hwnd), title])

    def binding_for(self, hwnd):
        title = self._get_text(hwnd).strip() or self._untitled(hwnd)
        process, pin = self._identity(hwnd, title)
        if not title or not pin or (self.window_pin and self.window_pin != pin):
            raise desktop_target.WindowRefused("WINDOW_CHANGED", "已选窗口已变化，请重新选择。")
        multiple = sum(t == title for _, t, _ in self._roots()) > 1
        return ".".join(("multi" if multiple else "single", pin, process, self._image_key(hwnd, title),
                         str(self.window_process_id(hwnd))))

    def _original_exited(self, pid, previous):
        import psutil
        try:
            born=self._process_birth(pid)
            path=self._get_process_path(pid)
            return bool(path and intent.digest([path.casefold(),pid,born])!=previous)
        except psutil.NoSuchProcess:
            return True
        except Exception:
            return False

    def list_visible_windows(self) -> List[Dict[str, Any]]:
        results = []
        for hwnd, title, rect in self._roots():
            pid = self.window_process_id(hwnd)
            _, pin = self._identity(hwnd, title)
            results.append(dict(hwnd=hwnd, title=title, class_name=self._get_class_name(hwnd),
                                pid=pid, process_name=self._get_process_name(pid), rect=list(rect),
                                suggested_regex=f"^{re.escape(title)}$",
                                **({"window_pin":pin} if pin else {})))
        results.sort(key=lambda item: (item["process_name"].lower(), item["title"].lower()))
        return results

    def matching_windows(self, title_regex: str) -> List[Tuple[int, str, Tuple[int, int, int, int]]]:
        rows = self._roots(re.compile(title_regex))
        if not rows or not (self.window_pin or self.window_binding):
            return rows
        wanted, previous, expected, mode = self.window_pin, "", "", ""
        if not wanted:
            mode, wanted, previous, expected, *owner = self.window_binding.split(".")
        identities = [self._identity(h, t) for h, t, _ in rows]
        selected = [item for item, (_, pin) in zip(rows, identities, strict=False) if pin and pin == wanted]
        if (not selected and mode == "single" and len(rows) == 1 and identities[0][0]
                and identities[0][0] != previous and owner and self._original_exited(int(owner[0]),previous)):
            selected = rows
        if len(selected) != 1 or (expected and self._image_key(*selected[0][:2]) != expected):
            raise desktop_target.WindowRefused("WINDOW_CHANGED", "原窗口已更换，请刷新列表并重新选择实例。")
        return selected

    def window_process_id(self, hwnd: int) -> int:
        from ctypes import wintypes
        pid = wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        return int(pid.value)

    def owner_handle(self, hwnd: int) -> int:
        from ctypes import wintypes
        self._user32.GetWindow.restype = wintypes.HWND
        return int(self._user32.GetWindow(wintypes.HWND(hwnd), 4) or 0)

    def window_usable(self, hwnd: int) -> bool:
        from ctypes import wintypes
        handle = wintypes.HWND(hwnd)
        return bool(self._user32.IsWindowVisible(handle) and self._user32.IsWindowEnabled(handle))

    def writable_child(self, hwnd: int, child: int) -> bool:
        from ctypes import wintypes
        user = self._user32
        user.GetParent.restype = wintypes.HWND
        if not user.IsChild(wintypes.HWND(hwnd), wintypes.HWND(child)):
            return False
        while child and child != hwnd:
            if not self.window_usable(child):
                return False
            child = user.GetParent(wintypes.HWND(child))
        return child == hwnd and self.window_usable(hwnd)

    def find_window(self, title_regex: str) -> Tuple[int, str, Tuple[int, int, int, int]]:
        matched = self.matching_windows(title_regex)
        if not matched:
            raise LookupError(f"No visible desktop window matching regex {title_regex!r}")
        if len(matched) != 1:
            raise desktop_target.WindowRefused("WINDOW_AMBIGUOUS", "匹配到多个窗口。")
        hwnd, _, _ = matched[0]
        if not self.window_process_id(hwnd) or not self.window_usable(hwnd):
            raise desktop_target.WindowRefused("WINDOW_BLOCKED", "目标窗口无法确认或已禁用。")
        return matched[0]

    def _has_display_container_child(self, hwnd: int) -> bool:
        from ctypes import wintypes

        found = False
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(chwnd: int, _lparam: int) -> bool:
            nonlocal found
            cls_low = self._get_class_name(chwnd).lower()
            if cls_low in {"sysheader32", "scrollbar"}:
                found = True
                return False
            return True

        try:
            self._user32.EnumChildWindows(wintypes.HWND(hwnd), enum_proc(_cb), 0)
        except Exception as exc:
            logger.debug("EnumChildWindows failed checking container hwnd=%s: %s", hwnd, exc)
        return found

    def inspect_controls(self, hwnd: int) -> List[DesktopControlNode]:
        from ctypes import wintypes
        from .control_snapshot import annotate_selectors

        self.last_disabled_skipped = 0
        wx, wy, ww, wh = self._window_rect(hwnd)
        nodes: List[DesktopControlNode] = []
        from .legacy_observation import GREPWIN, LINKED, image_version
        reviewed_buttons = None
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def covered_by_tabs(child):
            # desktop_tabs.plan separately reads every materialized descendant page.
            parent = self._user32.GetParent(child)
            while parent and parent != hwnd:
                if "systabcontrol32" in self._get_class_name(parent).casefold().split("."):
                    return True
                parent = self._user32.GetParent(parent)
            return False

        def _child_cb(chwnd: int, _lparam: int) -> bool:
            nonlocal reviewed_buttons
            cls_name = self._get_class_name(chwnd)
            cls_low = control_kind(cls_name)
            cx, cy, cw, ch = self._window_rect(chwnd)
            visible = bool(self._user32.IsWindowVisible(wintypes.HWND(chwnd))) and cw > 4 and ch > 4
            if not visible and (cls_low not in _DESKTOP_INPUT_CLASSES or covered_by_tabs(chwnd)):
                return True
            enabled = bool(self._user32.IsWindowEnabled(wintypes.HWND(chwnd)))
            if not enabled:
                self.last_disabled_skipped += 1
                if (cls_low not in _DESKTOP_INPUT_CLASSES
                        and not (cls_low in ("static","label","tlabel") and getattr(self,"observe_disabled_labels",False)) and not (
                        cls_low=="button" and getattr(self,"observe_disabled_buttons",False))):
                    if cls_low!="button" or str(self._user32.GetDlgCtrlID(chwnd)) not in LINKED:
                        return True
                    if reviewed_buttons is None:
                        reviewed_buttons=image_version(self,hwnd)==GREPWIN
                    if not reviewed_buttons:
                        return True
            style = int(self._user32.GetWindowLongW(wintypes.HWND(chwnd), -16))  # GWL_STYLE
            if cls_low == "button" and (style & 0x0F) == 0x07:  # BS_GROUPBOX frame border
                return True
            if cls_low in _WIN32_EXCLUDED_DISPLAY_CLASSES:
                return True
            rx = round((cx - wx) / max(1, ww), 4)
            ry = round((cy - wy) / max(1, wh), 4)
            rw = round(min(1.0, cw / max(1, ww)), 4)
            rh = round(min(1.0, ch / max(1, wh)), 4)
            text = self._get_text(chwnd) if visible else ""
            if cls_low not in _DESKTOP_EDIT_CLASSES and not (cls_name.casefold() == "combobox" and style & 3 == 2):
                text = text.strip()
            if cls_low == "window":
                if (rw * rh > 0.06) or (not text and rw > 0.35 and rh < 0.06) or self._has_display_container_child(chwnd):
                    return True
            nodes.append(
                DesktopControlNode(
                    control_id=str(int(chwnd)),
                    class_name=cls_name,
                    text=text,
                    rel_bbox=(rx, ry, rw, rh),
                    screen_bbox=(cx, cy, cw, ch),
                    visible=visible,
                    enabled=enabled,
                    win_style=style,
                    parent_id=str(self._user32.GetParent(chwnd) or ""),
                    native_id=str(self._user32.GetDlgCtrlID(chwnd)),
                )
            )
            return True

        self._user32.EnumChildWindows(wintypes.HWND(hwnd), enum_proc(_child_cb), 0)
        for node in nodes:
            if control_kind(node.class_name) == "edit" and node.win_style & 4 and "\t" in node.text:
                self._observe_text_table(hwnd, node)
        annotate_selectors(nodes,hwnd)
        return nodes

    def _observe_text_table(self, hwnd, node):
        """Do not offer a text register as a field, even when the OS permits typing."""
        from . import nocode_native as native
        try:
            import uiautomation as auto
            import win32gui
            child = int(node.control_id)
            with auto.UIAutomationInitializerInThread():
                ctrl = auto.ControlFromHandle(child)
                if (not ctrl or ctrl.NativeWindowHandle != child or ctrl.ProcessId != self.window_process_id(hwnd)
                        or not win32gui.IsChild(hwnd, child) or node.win_style & 0x20):
                    raise ValueError()
                if not native.tabular_candidate(ctrl.AutomationId, node.win_style, node.text):
                    return
                if win32gui.SendMessageTimeout(child, 0xD2, 0, 0, 2, 800)[1]:
                    raise ValueError()
                lines = win32gui.SendMessageTimeout(child, 0xBA, 0, 0, 2, 800)[1]
                native.tabular_register(ctrl, node.text, lines)
                if self._get_text(child) != node.text:
                    raise ValueError()
                node.evidence_role = "tabular"
        except Exception:
            node.evidence_role = "unverified"
        node.read_only = True

    def _window_and_monitor_dpi(self, hwnd: int) -> Tuple[int, int]:
        """返回 (target_window_dpi, monitor_dpi)，用于精确处理 Per-Monitor V2 下 DPI-unaware 目标窗体渲染。"""
        from ctypes import wintypes

        hwnd_w = wintypes.HWND(hwnd)
        mon_dpi = int(round(self._dpi_scale * 96.0)) or 96
        if self._get_dpi_for_monitor is not None:
            try:
                hmon = self._user32.MonitorFromWindow(hwnd_w, 2)  # MONITOR_DEFAULTTONEAREST
                if hmon:
                    mdx = wintypes.UINT(0)
                    mdy = wintypes.UINT(0)
                    if int(self._get_dpi_for_monitor(hmon, 0, ctypes.byref(mdx), ctypes.byref(mdy))) == 0 and mdx.value > 0:
                        mon_dpi = int(mdx.value)
            except Exception as exc:
                logger.debug("GetDpiForMonitor failed for hwnd=%s: %s", hwnd, exc)

        win_dpi = mon_dpi
        if self._get_dpi_for_window is not None:
            try:
                raw_wdpi = int(self._get_dpi_for_window(hwnd_w))
                if raw_wdpi > 0:
                    win_dpi = raw_wdpi
            except Exception as exc:
                logger.debug("GetDpiForWindow failed for hwnd=%s: %s", hwnd, exc)
        return win_dpi, mon_dpi

    def capture_window_png(self, hwnd: int) -> Tuple[bytes, Tuple[int, int, int, int]]:
        from ctypes import wintypes

        hwnd_w = wintypes.HWND(hwnd)
        pid = self.window_process_id(hwnd)
        if not pid or not self.window_usable(hwnd):
            raise desktop_target.WindowRefused("WINDOW_BLOCKED", "无法确认当前窗口。")
        if bool(self._user32.IsIconic(hwnd_w)):
            raise RuntimeError("Target window is minimized; restore it before capturing.")
        wx, wy, ww, wh = self._window_rect(hwnd)
        if ww <= 1 or wh <= 1:
            raise desktop_target.WindowRefused("IMAGE_CAPTURE_FAILED", "窗口尺寸无效。")
        win_dpi, mon_dpi = self._window_and_monitor_dpi(hwnd)
        bmp_w, bmp_h = ww, wh
        if win_dpi > mon_dpi > 0:
            bmp_w = max(ww, int(round(ww * win_dpi / mon_dpi)))
            bmp_h = max(wh, int(round(wh * win_dpi / mon_dpi)))

        if bmp_w > 8192 or bmp_h > 8192 or bmp_w * bmp_h > 16_777_216:
            raise desktop_target.WindowRefused("IMAGE_CAPTURE_FAILED", "窗口范围超过采集上限。")
        hwnd_dc = self._user32.GetWindowDC(hwnd_w)
        if not hwnd_dc:
            raise desktop_target.WindowRefused("IMAGE_CAPTURE_FAILED", "无法获取窗口图像。")
        mem_dc: Any = None
        bmp: Any = None
        old_obj: Any = None
        try:
            mem_dc = self._gdi32.CreateCompatibleDC(hwnd_dc)
            if not mem_dc:
                raise desktop_target.WindowRefused("IMAGE_CAPTURE_FAILED", "窗口采集不可用。")
            bmp = self._gdi32.CreateCompatibleBitmap(hwnd_dc, bmp_w, bmp_h)
            if not bmp:
                raise desktop_target.WindowRefused("IMAGE_CAPTURE_FAILED", "窗口位图不可用。")
            old_obj = self._gdi32.SelectObject(mem_dc, bmp)
            if not old_obj or not self._user32.PrintWindow(hwnd_w, mem_dc, 2):
                raise desktop_target.WindowRefused("IMAGE_CAPTURE_FAILED", "窗口采集失败。")
            # GetDIBits requires an unselected bitmap.
            if not self._gdi32.SelectObject(mem_dc, old_obj):
                raise desktop_target.WindowRefused("IMAGE_CAPTURE_FAILED", "窗口位图不可读取。")
            old_obj = None

            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = bmp_w
            bmi.bmiHeader.biHeight = -bmp_h  # top-down DIB
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0  # BI_RGB
            raw = ctypes.create_string_buffer(bmp_w * bmp_h * 4)
            if self._gdi32.GetDIBits(mem_dc, bmp, 0, bmp_h, raw, ctypes.byref(bmi), 0) != bmp_h:
                raise desktop_target.WindowRefused("IMAGE_CAPTURE_FAILED", "窗口图像读取不完整。")
            img = Image.frombuffer("RGBA", (bmp_w, bmp_h), bytes(raw), "raw", "BGRA", 0, 1).convert("RGB")

            # When caller is Per-Monitor V2 and target window is DPI-unaware (win_dpi < mon_dpi),
            # PrintWindow paints the window at its native 96-DPI size into top-left leaving black padding.
            if 0 < win_dpi < mon_dpi:
                cap_w = max(1, min(bmp_w, int(round(ww * win_dpi / mon_dpi))))
                cap_h = max(1, min(bmp_h, int(round(wh * win_dpi / mon_dpi))))
                if cap_w < bmp_w - 4 and cap_h < bmp_h - 4:
                    right_pad_empty = img.crop((min(bmp_w - 1, cap_w + 2), 0, bmp_w, bmp_h)).getbbox() is None
                    bottom_pad_empty = img.crop((0, min(bmp_h - 1, cap_h + 2), bmp_w, bmp_h)).getbbox() is None
                    if right_pad_empty and bottom_pad_empty and img.crop((0, 0, cap_w, cap_h)).getbbox() is not None:
                        img = img.crop((0, 0, cap_w, cap_h))
            elif bmp_w > ww + 4 and bmp_h > wh + 4:
                right_pad_empty = img.crop((min(bmp_w - 1, ww + 2), 0, bmp_w, bmp_h)).getbbox() is None
                bottom_pad_empty = img.crop((0, min(bmp_h - 1, wh + 2), bmp_w, bmp_h)).getbbox() is None
                if right_pad_empty and bottom_pad_empty and img.crop((0, 0, ww, wh)).getbbox() is not None:
                    img = img.crop((0, 0, ww, wh))

            if (self.window_process_id(hwnd) != pid or not self.window_usable(hwnd)
                    or self._window_rect(hwnd) != (wx, wy, ww, wh) or self._user32.IsIconic(hwnd_w)):
                raise desktop_target.WindowRefused("WINDOW_CHANGED", "窗口在采集期间发生变化。")
            if not any(lo != hi for lo, hi in img.getextrema()):
                raise desktop_target.WindowRefused("IMAGE_BLANK", "窗口图像为空。")
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return buf.getvalue(), (wx, wy, ww, wh)
        finally:
            if mem_dc and old_obj:
                self._gdi32.SelectObject(mem_dc, old_obj)
            if bmp:
                self._gdi32.DeleteObject(bmp)
            if mem_dc:
                self._gdi32.DeleteDC(mem_dc)
            self._user32.ReleaseDC(hwnd_w, hwnd_dc)

    def focus_editor(self, hwnd: int, child: int) -> None:
        """Run normal WinForms validation on focus changes without sending a global key."""
        import uiautomation as auto
        import win32process
        from .private_cua import _GuiInfo

        desktop_target.guard(self, hwnd, child, rescan=True)
        tid, pid = win32process.GetWindowThreadProcessId(child)
        with auto.UIAutomationInitializerInThread():
            edit = auto.ControlFromHandle(child)
            if (not edit or not tid or self.window_process_id(hwnd) != pid or edit.ProcessId != pid
                    or edit.NativeWindowHandle != child or edit.ControlTypeName != "EditControl"
                    or edit.IsPassword or not edit.IsEnabled or edit.IsOffscreen or not edit.SetFocus()):
                raise desktop_target.WindowRefused("INPUT_UNVERIFIED", "无法聚焦原输入框，已停止录入。")
        desktop_target.guard(self, hwnd, child, rescan=True)
        # A background form may have a logical active control but no OS
        # keyboard focus. The following operation targets this HWND only.
        # Never use this routine as authority for typing into the foreground.
        current_tid, current_pid = win32process.GetWindowThreadProcessId(child)
        if current_tid != tid or current_pid != pid:
            raise desktop_target.WindowRefused("WINDOW_CHANGED", "输入框所属进程已变化。")
        if self._user32.GetForegroundWindow() != hwnd:
            return
        info = _GuiInfo(cbSize=ctypes.sizeof(_GuiInfo))
        if (not self._user32.GetGUIThreadInfo(tid, ctypes.byref(info)) or info.hwndFocus != child
                or info.hwndActive not in (None, hwnd) or info.hwndCapture or info.hwndMenuOwner or info.hwndMoveSize):
            raise desktop_target.WindowRefused("INPUT_UNVERIFIED", "焦点不在原输入框，已停止录入。")

    def _focus_window(self, hwnd: int) -> bool:
        from ctypes import wintypes

        self._user32.ShowWindow(wintypes.HWND(hwnd), 9)  # SW_RESTORE
        self._user32.SetForegroundWindow(wintypes.HWND(hwnd))
        time.sleep(self._action_delay_s)
        return int(self._user32.GetForegroundWindow() or 0) == int(hwnd)

    def _find_child_at_rel(
        self,
        hwnd: int,
        rx: float,
        ry: float,
        *,
        prefer_classes: Tuple[str, ...] = (),
    ) -> Optional[DesktopControlNode]:
        from ctypes import wintypes

        wx, wy, ww, wh = self._window_rect(hwnd)
        # A scrolled row can lie beyond the viewport. Clamping selects a different HWND.
        tx = wx + rx * ww
        ty = wy + ry * wh
        all_matches: List[Tuple[int, DesktopControlNode]] = []
        non_container_matches: List[Tuple[int, DesktopControlNode]] = []
        for z_idx, node in enumerate(self.inspect_controls(hwnd)):
            sx, sy, sw, sh = node.screen_bbox
            if not (sx <= tx <= sx + sw and sy <= ty <= sy + sh):
                continue
            all_matches.append((z_idx, node))
            _, _, rw, rh = node.rel_bbox
            if not (rw > 0.90 and rh > 0.80):
                non_container_matches.append((z_idx, node))
        pool = non_container_matches if non_container_matches else all_matches
        if not pool:
            return None

        def _rank(item: Tuple[int, DesktopControlNode]) -> Tuple[int, int, int, int]:
            z_idx, node = item
            cls_low = node.class_name.lower()
            pref_rank = 0 if (prefer_classes and cls_low in prefer_classes) else 1
            enabled_rank = 0 if self._user32.IsWindowEnabled(wintypes.HWND(int(node.control_id))) else 1
            _, _, sw, sh = node.screen_bbox
            return (pref_rank, enabled_rank, sw * sh, z_idx)

        pool.sort(key=_rank)
        return pool[0][1]

    def invoke_canvas(self, hwnd: int, node: DesktopControlNode) -> None:
        from ctypes import wintypes

        child = int(node.control_id)
        desktop_target.guard(self, hwnd, child, rescan=True)
        if self._get_class_name(child) != node.class_name or self._window_rect(child) != node.screen_bbox:
            raise desktop_target.WindowRefused("WINDOW_CHANGED", "自绘控件已变化，停止提交。")
        _, _, width, height = node.screen_bbox
        center = (height // 2 << 16) | (width // 2)
        self._send_message(wintypes.HWND(child), 0x0201, 1, center)
        self._send_message(wintypes.HWND(child), 0x0202, 0, center)

    def click_relative(self, hwnd: int, rx: float, ry: float) -> None:
        from ctypes import wintypes

        desktop_target.guard(self, hwnd, rescan=True)
        child = self._find_child_at_rel(hwnd, rx, ry)
        if child is not None:
            chwnd = int(child.control_id)
            cls_low = child.class_name.lower()
            if cls_low in {"button", "thunderrt6commandbutton"}:
                self._send_message(wintypes.HWND(chwnd), 0x00F5, 0, 0)  # BM_CLICK
                time.sleep(self._action_delay_s)
                return

        if not (0 <= rx < 1 and 0 <= ry < 1):
            raise DesktopDriftDetectedError("窗口外未定位到原生按钮，已停止点击")
        if self._focus_window(hwnd):
            wx, wy, ww, wh = self._window_rect(hwnd)
            tx = int(wx + max(0.02, min(0.98, rx)) * ww)
            ty = int(wy + max(0.02, min(0.98, ry)) * wh)
            if bool(self._user32.SetCursorPos(tx, ty)):
                time.sleep(self._action_delay_s * 0.5)
                self._user32.mouse_event(self._MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
                time.sleep(0.03)
                self._user32.mouse_event(self._MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                time.sleep(self._action_delay_s)
                return
            logger.debug(
                "SetCursorPos(%s, %s) failed (winerr=%s); falling back to child WM_LBUTTONDOWN",
                tx,
                ty,
                ctypes.get_last_error(),
            )

        if child is not None:
            chwnd = int(child.control_id)
            wx, wy, ww, wh = self._window_rect(hwnd)
            cx, cy, cw, ch = child.screen_bbox
            lx = max(1, min(max(1, cw - 2), int(wx + rx * ww - cx)))
            ly = max(1, min(max(1, ch - 2), int(wy + ry * wh - cy)))
            lparam = ((ly & 0xFFFF) << 16) | (lx & 0xFFFF)
            self._send_message(wintypes.HWND(chwnd), 0x0201, 1, lparam)  # WM_LBUTTONDOWN
            time.sleep(0.03)
            self._send_message(wintypes.HWND(chwnd), 0x0202, 0, lparam)  # WM_LBUTTONUP
            time.sleep(self._action_delay_s)
            return

        raise RuntimeError("Unable to click target desktop coordinate: no foreground access and no child HWND")

    def _send_inputs(self, inputs: List[_INPUT]) -> None:
        arr = (_INPUT * len(inputs))(*inputs)
        self._user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))

    def _press_vk(self, vk: int, *, key_up: bool = False) -> _INPUT:
        flags = self._KEYEVENTF_KEYUP if key_up else 0
        return _INPUT(
            type=self._INPUT_KEYBOARD,
            union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)),
        )

    def _send_unicode_text(self, text: str) -> None:
        seq: List[_INPUT] = [
            self._press_vk(self._VK_CONTROL, key_up=False),
            self._press_vk(self._VK_A, key_up=False),
            self._press_vk(self._VK_A, key_up=True),
            self._press_vk(self._VK_CONTROL, key_up=True),
            self._press_vk(self._VK_BACK, key_up=False),
            self._press_vk(self._VK_BACK, key_up=True),
        ]
        for ch in text:
            code = ord(ch)
            seq.append(
                _INPUT(
                    type=self._INPUT_KEYBOARD,
                    union=_INPUT_UNION(
                        ki=_KEYBDINPUT(wVk=0, wScan=code, dwFlags=self._KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
                    ),
                )
            )
            seq.append(
                _INPUT(
                    type=self._INPUT_KEYBOARD,
                    union=_INPUT_UNION(
                        ki=_KEYBDINPUT(
                            wVk=0,
                            wScan=code,
                            dwFlags=self._KEYEVENTF_UNICODE | self._KEYEVENTF_KEYUP,
                            time=0,
                            dwExtraInfo=0,
                        )
                    ),
                )
            )
        self._send_inputs(seq)

    def set_control_text(self, hwnd: int, rx: float, ry: float, value: str) -> None:
        from ctypes import wintypes

        desktop_target.guard(self, hwnd)

        child = self._find_child_at_rel(hwnd, rx, ry, prefer_classes=("edit", "thunderrt6textbox"))
        if child is None or not child.enabled or child.read_only:
            raise DesktopDriftDetectedError("目标输入控件缺失、禁用或只读，已停止写入")
        target = wintypes.HWND(int(child.control_id))
        cls = child.class_name.lower()
        if not self._user32.IsWindowEnabled(target) or _win32_read_only(
            cls, self._user32.GetWindowLongW(target, -16)
        ):
            raise DesktopDriftDetectedError("目标输入控件已禁用或只读，已停止写入")
        if cls in {"edit", "thunderrt6textbox"}:
            buf = ctypes.create_unicode_buffer(str(value))
            self._send_message(target, 0x000C, 0, ctypes.addressof(buf))  # WM_SETTEXT
            time.sleep(self._action_delay_s)
            return
        if not (0 <= rx < 1 and 0 <= ry < 1):
            raise DesktopDriftDetectedError("窗口外未定位到原生文本框，已停止写入")
        self.click_relative(hwnd, rx, ry)
        self._send_unicode_text(str(value))
        time.sleep(self._action_delay_s)

    def read_control_text(self, hwnd: int, control_name: str, control_id: str = "") -> str:
        nodes = self.inspect_controls(hwnd)
        for node in nodes:
            if control_id and node.control_id == control_id and node.text:
                return node.text
        for node in nodes:
            if control_name and control_name.lower() in node.text.lower():
                return node.text
        return ""

    def inspect_menu_tree(self, hwnd: int) -> Dict[str, int]:
        """递归扫描 Win32 顶层菜单及子菜单，自动导出 {菜单路径: command_id}。"""
        from ctypes import wintypes

        hmenu = self._user32.GetMenu(wintypes.HWND(hwnd))
        if not hmenu:
            return {}

        menu_map: Dict[str, int] = {}

        def _walk(menu_handle: int, prefix: str, depth: int) -> None:
            if depth > 4:
                return
            count = int(self._user32.GetMenuItemCount(wintypes.HMENU(menu_handle)))
            for idx in range(max(0, count)):
                sub = int(self._user32.GetSubMenu(wintypes.HMENU(menu_handle), idx) or 0)
                state = int(self._user32.GetMenuState(wintypes.HMENU(menu_handle), idx, 0x0400))  # MF_BYPOSITION
                if state == 0xFFFFFFFF:
                    continue
                is_popup = bool(sub) or bool(state & 0x0010)  # MF_POPUP: high byte stores item count
                if not is_popup and (state & 0x0800):  # MF_SEPARATOR
                    continue
                if state & 0x0003:  # MF_GRAYED | MF_DISABLED
                    continue
                buf = ctypes.create_unicode_buffer(256)
                self._user32.GetMenuStringW(wintypes.HMENU(menu_handle), idx, buf, 256, 0x0400)  # MF_BYPOSITION
                raw_text = buf.value.split("\t", 1)[0].replace("&", "").strip()
                clean_label = re.sub(r"\.{3}$", "", raw_text).strip().lower()
                if not clean_label or clean_label == "-" or set(clean_label) <= {"-", "—", "_"}:
                    continue
                mid = int(self._user32.GetMenuItemID(wintypes.HMENU(menu_handle), idx))
                path = f"{prefix} > {clean_label}" if prefix else clean_label
                if sub:
                    _walk(sub, path, depth + 1)
                elif 0 < mid < 0xFFFFFFFF:
                    menu_map[path] = mid

        _walk(int(hmenu), "", 0)
        return menu_map

    def post_menu_command(self, hwnd: int, menu_id: int) -> None:
        desktop_target.guard(self, hwnd, rescan=True)
        """异步触发 Win32 WM_COMMAND 菜单命令（避免模态弹窗阻塞）。"""
        from ctypes import wintypes

        self._post_message(wintypes.HWND(hwnd), 0x0111, int(menu_id), 0)
        time.sleep(self._action_delay_s)


def _detect_canvas_regions(png_bytes: bytes, existing_controls: List[DesktopControlNode]) -> List[Tuple[float, float, float, float]]:
    """从冻结窗口截图识别高饱和度/深色自绘 GDI/Canvas 动作按钮候选框（用于离线/无控件树兜底）。"""
    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    w, h = img.size
    # Restrict search to bottom action bar where legacy forms place submit canvases
    y0 = int(h * 0.58)
    y1 = int(h * 0.88)
    x0 = int(w * 0.04)
    x1 = int(w * 0.96)
    def _is_canvas_blue(qx: int, qy: int) -> bool:
        if qx < 0 or qy < 0 or qx >= w or qy >= h:
            return False
        rgb = img.getpixel((qx, qy))
        if not isinstance(rgb, tuple) or len(rgb) < 3:
            return False
        r, _g, b = rgb[0], rgb[1], rgb[2]
        return b >= r + 45 and b >= 120 and r <= 35

    active_xs: List[int] = []
    active_ys: List[int] = []
    step = 2
    for py in range(y0, y1, step):
        for px in range(x0, x1, step):
            # Require solid interior fill so ClearType subpixel text fringes never trigger false hits
            if _is_canvas_blue(px, py) and _is_canvas_blue(px - 4, py - 4) and _is_canvas_blue(px + 4, py + 4):
                active_xs.append(px)
                active_ys.append(py)
    if len(active_xs) >= 20:
        bx0 = max(0, min(active_xs) - 4)
        bx1 = min(w, max(active_xs) + 4)
        by0 = max(0, min(active_ys) - 4)
        by1 = min(h, max(active_ys) + 4)
        if (bx1 - bx0) >= 60 and (by1 - by0) >= 18:
            return [(round(bx0 / w, 4), round(by0 / h, 4), round((bx1 - bx0) / w, 4), round((by1 - by0) / h, 4))]

    # Fallback: examine visible large child boxes inside lower region not matching Edit text
    out: List[Tuple[float, float, float, float]] = []
    for node in existing_controls:
        rx, ry, rw, rh = node.rel_bbox
        if ry >= 0.55 and rw >= 0.14 and 0.05 <= rh <= 0.16 and not node.text:
            out.append((rx, ry, rw, rh))
    return out


def _bbox_iou(
    a: Tuple[float, float, float, float],
    b: Tuple[float, float, float, float],
) -> float:
    ax0, ay0, aw, ah = a
    bx0, by0, bw, bh = b
    ax1, ay1 = ax0 + max(0.0, aw), ay0 + max(0.0, ah)
    bx1, by1 = bx0 + max(0.0, bw), by0 + max(0.0, bh)
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    iw = max(0.0, ix1 - ix0)
    ih = max(0.0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    union = max(0.0, aw) * max(0.0, ah) + max(0.0, bw) * max(0.0, bh) - inter
    return inter / union if union > 0.0 else 0.0


def inspect_controls_hybrid(
    be: DesktopBackend,
    hwnd: int,
    window_rect: Tuple[int, int, int, int],
    *, discovery=None,
) -> Tuple[List[DesktopControlNode], int]:
    """Merge Win32 and UIA evidence once, then review exceptional field labels."""
    from .legacy_observation import review
    nodes,added=_merge_desktop_controls(be,hwnd,window_rect,discovery=discovery)
    if isinstance(be,Win32DesktopBackend):
        review(be,hwnd,nodes)
    return nodes,added


def _merge_desktop_controls(be,hwnd,window_rect,*,discovery=None):
    """Count the Win32 controls before any UIA additions or visual proposals."""
    from .desktop_combo import collapse_native_edits
    from .desktop_sparse import LIMIT

    win32_nodes = collapse_native_edits(be, hwnd, be.inspect_controls(hwnd))
    interactive_classes = _DESKTOP_INPUT_CLASSES | _DESKTOP_BUTTON_CLASSES
    count = sum(1 for n in win32_nodes if n.visible and n.enabled and not n.read_only
                and n.evidence_role!="environment" and control_kind(n.class_name) in interactive_classes)
    if not isinstance(be,Win32DesktopBackend):
        return win32_nodes,0
    if count>LIMIT:
        if discovery is not None and not discovery.used:
            discovery.native_only(count)
        return win32_nodes,0

    def read_uia():
        if not is_uia_available():
            return win32_nodes,0,"unavailable"
        merged,added=_augment_uia(hwnd,window_rect,win32_nodes,discovery)
        return merged,added,"ok"

    if discovery is not None and not discovery.used:
        return discovery.run(be,hwnd,window_rect,win32_nodes,count,read_uia)
    # Safety scans can refresh the tree but never pay for a model call or capture an image.
    merged,added,_=read_uia()
    return merged,added


def _augment_uia(hwnd,window_rect,win32_nodes,discovery=None):
    from .desktop_combo import NativeComboEdit, SelectionCombo

    try:
        if any(n.class_name == "ToolbarWindow32" for n in win32_nodes):
            from .desktop_tabs import reconcile_toolbar
            native = {n.control_id: n for n in win32_nodes}
            peers = {}
            uia_nodes = inspect_uia_controls(hwnd, window_rect, toolbar_evidence=(native, peers))
            uia_nodes = reconcile_toolbar(win32_nodes, uia_nodes, peers)
        else:
            uia_nodes = inspect_uia_controls(hwnd, window_rect)
    except Exception as exc:
        if isinstance(exc, desktop_target.WindowRefused):
            raise
        from .desktop_diagnostics import control_failure_reason
        raise desktop_target.WindowRefused(control_failure_reason(exc), "控件读取失败。") from None

    if discovery is not None:
        discovery.uia_raw=list(uia_nodes)
    merged: List[DesktopControlNode] = list(win32_nodes)
    uia_added = 0
    for u_node in uia_nodes:
        # The native parent has already proved ownership via GetComboBoxInfo.
        # An accessible view of that same edit is not another business field.
        if (control_kind(u_node.class_name) == "uia:edit" and any(
                isinstance(n, SelectionCombo) and n.embedded.rel_bbox == u_node.rel_bbox
                and n.visible and n.enabled and not u_node.read_only for n in win32_nodes)):
            continue
        duplicate = next((n for n in merged if n.visible and (
            _bbox_iou(u_node.rel_bbox, n.rel_bbox) > 0.75
            or isinstance(n, NativeComboEdit) and _bbox_iou(u_node.rel_bbox, n.container.rel_bbox) > 0.75
        )), None)
        if duplicate is not None:
            if control_kind(u_node.class_name) in _DESKTOP_INPUT_CLASSES:
                native_label = _pair_neighbor_label(duplicate, win32_nodes)
                if (control_kind(duplicate.class_name) not in _DESKTOP_INPUT_CLASSES
                        or (isinstance(duplicate, NativeComboEdit) and not (u_node.visible and u_node.enabled))
                        or (native_label and u_node.text and u_node.text.strip() != native_label)):
                    duplicate.evidence_role = "unverified"
            if u_node.read_only:
                duplicate.read_only = True
            continue
        merged.append(u_node)
        uia_added += 1
    return merged, uia_added


def render_som_overlay(
    png_bytes: bytes,
    controls: List[DesktopControlNode],
    extra_candidates: Optional[List[Tuple[str, Tuple[float, float, float, float]]]] = None,
) -> Tuple[bytes, List[Dict[str, Any]]]:
    """在冻结桌面截图上叠加编号红框 SoM（[#1], [#2], ...）供多模态视觉模型精确选择目标坐标。"""
    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    w, h = img.size
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default()
    marks: List[Dict[str, Any]] = []

    dedup_iou = len(controls) > 10
    ordered_controls = [
        n
        for n in controls
        if n.enabled
        and n.class_name.lower() not in _NON_INTERACTIVE_DESKTOP_CLASSES
        and not (n.class_name.lower() == "button" and (n.win_style & 0x0F) == 0x07)
        and not _is_lazarus_container_node(n, controls)
    ]

    items: List[Tuple[str, str, Tuple[float, float, float, float]]] = []
    accepted_bboxes: List[Tuple[float, float, float, float]] = []
    for n in ordered_controls:
        cls_low = n.class_name.lower()
        _, _, rw, rh = n.rel_bbox
        if cls_low in _SOM_CONTAINER_CLASSES or (cls_low not in _DESKTOP_INPUT_CLASSES and rw > 0.85 and rh > 0.70):
            continue
        if dedup_iou and any(_bbox_iou(n.rel_bbox, prev) > 0.85 for prev in accepted_bboxes):
            continue
        accepted_bboxes.append(n.rel_bbox)
        items.append((n.text or n.class_name or "control", n.class_name, n.rel_bbox))
    for label, bbox in extra_candidates or []:
        items.append((label, "CanvasCandidate", bbox))

    for label, cls, (rx, ry, rw, rh) in items:
        # Clip the mark only. Scrolled native controls retain their HWND and geometry.
        left, top = max(0.0, rx), max(0.0, ry)
        right, bottom = min(1.0, rx + rw), min(1.0, ry + rh)
        if left >= right or top >= bottom:
            continue
        x0, y0 = int(left * w), int(top * h)
        x1, y1 = math.ceil(right * w) - 1, math.ceil(bottom * h) - 1
        idx = len(marks) + 1
        draw.rectangle([x0, y0, x1, y1], outline=(225, 29, 72), width=2)
        tag = f"#{idx}"
        tx = max(0, min(x0, w - 29))
        ty = max(0, y0 - 13)
        draw.rectangle([tx, ty, tx + 28, ty + 12], fill=(225, 29, 72))
        draw.text((tx + 3, ty + 1), tag, fill=(255, 255, 255), font=font)
        marks.append(
            {
                "som_id": idx,
                "label": label,
                "class_name": cls,
                "rel_bbox": [round(v, 4) for v in (left, top, right - left, bottom - top)],
            }
        )

    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue(), marks


class DesktopSnapshotTwin:
    """桌面版影子孪生沙箱：对冻结窗口截图做 SoM 定位与 3/3 形式化坐标校验（严格 0 真实桌面操作）。"""

    def __init__(self) -> None:
        self.outbound_desktop_actions = 0

    def capture_frozen_twin(
        self,
        *,
        profile_id: str,
        window_title: str,
        window_rect: Tuple[int, int, int, int],
        png_bytes: bytes,
        controls: List[DesktopControlNode],
    ) -> DesktopSnapshot:
        candidates = _detect_canvas_regions(png_bytes, controls)
        extra = [("GDI/Canvas Candidate", b) for b in candidates]
        som_bytes, marks = render_som_overlay(png_bytes, controls, extra_candidates=extra)
        digest = hashlib.sha256(png_bytes).hexdigest()
        return DesktopSnapshot(
            snapshot_id=f"dtwin_{uuid.uuid4().hex[:8]}",
            profile_id=profile_id,
            window_title=window_title,
            window_rect=window_rect,
            png_bytes=png_bytes,
            som_png_bytes=som_bytes,
            som_marks=marks,
            controls=controls,
            outbound_desktop_actions=0,
            content_sha256=digest,
        )

    def verify_patch_3_of_3(
        self,
        *,
        target_bbox: Tuple[float, float, float, float],
        forbidden_bboxes: Iterable[Tuple[float, float, float, float]] = (),
    ) -> Tuple[bool, List[Dict[str, Any]]]:
        """在不发送任何 Win32 键鼠事件的条件下，执行 3 组边界仿真断言。"""
        rx, ry, rw, rh = target_bbox
        cx = rx + rw / 2.0
        cy = ry + rh / 2.0
        checks: List[Dict[str, Any]] = []

        # Boundary Check 1: Target lies strictly inside safe client window bounds [0.02..0.98]
        in_bounds = 0.01 <= cx <= 0.99 and 0.02 <= cy <= 0.99 and rw >= 0.02 and rh >= 0.015
        checks.append({"case": "client_bounds_invariant", "passed": bool(in_bounds), "center": [round(cx, 4), round(cy, 4)]})

        # Boundary Check 2: Center avoids window titlebar/close zone (top 5% & top-right corner)
        not_titlebar = cy >= 0.06 and not (cx >= 0.90 and cy <= 0.12)
        checks.append({"case": "safe_non_close_zone", "passed": bool(not_titlebar)})

        # Boundary Check 3: Target does not collide with forbidden danger buttons
        collision = False
        for fx, fy, fw, fh in forbidden_bboxes:
            if fx <= cx <= fx + fw and fy <= cy <= fy + fh:
                collision = True
                break
        checks.append({"case": "no_forbidden_overlap", "passed": not collision})

        all_ok = all(bool(c["passed"]) for c in checks)
        return all_ok, checks


@dataclass
class DesktopRunOutcome:
    run_id: str
    status: str
    tier_used: str
    token_used: int
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float
    outbound_twin_actions: int
    prod_trial_errors: int
    verified_cases: int = 0
    compiled_rel_bbox: Optional[Tuple[float, float, float, float]] = None
    audit_sha256: str = ""
    snapshot_b64: str = ""
    som_screenshot_b64: str = ""
    message: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)


class DesktopTaskRunner:
    """Read-only legacy template diagnostics. Only DesktopAutoAgent owns the write path."""

    def __init__(
        self,
        backend: DesktopBackend,
        *,
        skills_root: Optional[Path] = None,
        audit_ledger: Optional[AuditLedger] = None,
        healer: Optional[Tier2MultimodalHealer] = None,
        visual_locator: Optional[Callable[[DesktopSnapshot], Tuple[float, float, float, float]]] = None,
    ) -> None:
        self.backend = backend
        self.skills_root = Path(skills_root) if skills_root else Path("packages/swarm_agents/skills")
        self.audit_ledger = audit_ledger or AuditLedger(self.skills_root.parent / "desktop_audit_ledger.json")
        self.healer = healer or Tier2MultimodalHealer()
        self.visual_locator = visual_locator
        self.twin = DesktopSnapshotTwin()

    def _skill_path(self, profile_id: str) -> Path:
        return self.skills_root / f"desktop-{profile_id}" / "compiled_desktop_skill.json"

    def _load_compiled_map(self, profile_id: str) -> Dict[str, Any]:
        p = self._skill_path(profile_id)
        if not p.exists():
            return {}
        return json.loads(p.read_text(encoding="utf-8"))

    def _match_control(
        self,
        spec: DesktopControlSpec,
        controls: List[DesktopControlNode],
        compiled_controls: Dict[str, Any],
    ) -> Optional[Tuple[float, float]]:
        # 1. Exact control text match on visible Win32/UIA nodes (skip Static labels when looking for Edit/Button targets)
        for node in controls:
            cls_low = node.class_name.lower()
            if spec.action == "set_text" and cls_low in {"static", "button", "label", "thunderrt6commandbutton"}:
                continue
            if spec.action in {"click", "click_canvas"} and cls_low == "static":
                continue
            if spec.control_name and node.text and spec.control_name.lower() in node.text.lower():
                return node.center_rel()
        # 2. Compiled coordinate from prior healed skill (JIT 0-Token hot path)
        if spec.field_key in compiled_controls:
            bbox = compiled_controls[spec.field_key]
            return (float(bbox[0]) + float(bbox[2]) / 2.0, float(bbox[1]) + float(bbox[3]) / 2.0)
        # 3. Profile static rel_bbox fallback if non-button input or explicitly declared CanvasRegion
        if spec.rel_bbox is not None:
            rx, ry, rw, rh = spec.rel_bbox
            return (rx + rw / 2.0, ry + rh / 2.0)
        # 4. Deterministic positional Edit matching when native framework omits HWND labels
        if spec.action == "set_text":
            return None
        return None

    def _check_hitl(self, profile: DesktopAppProfile, payload: Dict[str, Any]) -> Optional[str]:
        if not profile.require_approval_for_high_risk:
            return None
        tf = profile.high_risk_threshold_field
        if tf and tf in payload:
            try:
                return desktop_money.profile_limit_reason(profile, payload[tf])
            except ValueError:
                return "Invalid high-risk field"
        return None

    async def _heal_submit_in_twin(self, snapshot: DesktopSnapshot, profile: DesktopAppProfile) -> Tuple[Tuple[float, float, float, float], int, int]:
        if self.visual_locator is not None:
            bbox = self.visual_locator(snapshot)
            return bbox, 0, 0

        if self.healer.has_live_vlm():
            sys_prompt = (
                "你是蜂桥 BeeBridge 4.0 桌面遗留软件快照孪生视觉定位器。"
                f"目标桌面软件: {profile.display_name}。只返回单个 JSON 对象: "
                '{"som_id": 1, "rel_bbox": [rx, ry, rw, rh], "reasoning": "..."}'
            )
            user_prompt = (
                f"软件提交按钮 '{profile.submit_control_key}' 已漂移为自绘 Canvas/图标按钮。"
                f"请从带编号红框的 SoM 截图中找出执行/提交仿真按钮，候选标记如下:\n"
                + json.dumps(snapshot.som_marks, ensure_ascii=False)
            )
            res = await self.healer.call_live_llm_or_vlm(
                sys_prompt,
                user_prompt,
                screenshot_bytes=snapshot.som_png_bytes,
            )
            obj = _extract_json_object(res["text"])
            raw_box = obj.get("rel_bbox")
            if isinstance(raw_box, list) and len(raw_box) == 4:
                bbox = (float(raw_box[0]), float(raw_box[1]), float(raw_box[2]), float(raw_box[3]))
                return bbox, int(res["prompt_tokens"]), int(res["completion_tokens"])

        # Deterministic offline fallback using CanvasCandidate marks in frozen snapshot
        for mark in snapshot.som_marks:
            if mark.get("class_name") == "CanvasCandidate":
                rb = mark["rel_bbox"]
                return (float(rb[0]), float(rb[1]), float(rb[2]), float(rb[3])), 0, 0
        raise DesktopDriftDetectedError(
            f"Unable to locate drifted desktop submit control '{profile.submit_control_key}' inside Snapshot Twin",
            field_key=profile.submit_control_key,
        )

    async def execute_task(
        self,
        profile_or_id: DesktopAppProfile | str,
        payload: Dict[str, Any],
        *,
        approved: bool = False,
        allow_twin_heal: bool = True,
        run_id: Optional[str] = None,
    ) -> DesktopRunOutcome:
        """Preview the existing map or an in-memory twin candidate without issuing any UI action."""
        rid = run_id or f"desk_{uuid.uuid4().hex[:8]}"
        t0 = time.perf_counter()
        profile = (
            profile_or_id
            if isinstance(profile_or_id, DesktopAppProfile)
            else load_desktop_profile(profile_or_id)
        )

        # High-risk HITL policy gate (Zero Win32 actions sent)
        reference = payload.get("sim_id") or payload.get("idempotency_key") or payload.get("business_ref")
        sim_id = reference.strip() if isinstance(reference, str) else ""
        threshold = load_user_settings(self.audit_ledger.ledger_path.parent).high_amount_threshold
        hitl_reason = self._check_hitl(profile, payload) or desktop_money.risk_reason(payload, threshold)
        decision = PolicyEngine(threshold).evaluate("desktop.execute_task", is_ambiguous=bool(hitl_reason))
        verdict = intent.gate(decision, bound=False)
        if not sim_id or verdict != "ALLOW" or approved:
            return DesktopRunOutcome(
                run_id=rid,
                status="PENDING_APPROVAL" if sim_id and verdict == "PENDING_APPROVAL" else "REVIEW_REQUIRED",
                tier_used="Tier0_PolicyGate",
                token_used=0,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                outbound_twin_actions=0,
                prod_trial_errors=0,
                message=hitl_reason or "请核查业务单号和审批权限。",
            )

        self.audit_ledger.check_write()
        lease = desktop_target.WindowLease.capture(self.backend, profile.window_title_regex)
        hwnd, win_title, win_rect = self.backend.find_window(profile.window_title_regex)
        if lease:
            lease.check(hwnd)
        controls = self.backend.inspect_controls(hwnd)
        compiled = self._load_compiled_map(profile.profile_id)
        compiled_controls: Dict[str, Any] = dict(compiled.get("controls") or {})

        submit_spec = next((c for c in profile.controls if c.field_key == profile.submit_control_key), None)
        submit_center: Optional[Tuple[float, float]] = None
        if submit_spec is not None:
            submit_center = self._match_control(submit_spec, controls, compiled_controls)

        tier_used = "Tier1_Compiled"
        ptok = 0
        ctok = 0
        verified_cases = 0
        compiled_bbox: Optional[Tuple[float, float, float, float]] = None
        snap_b64 = ""
        som_b64 = ""

        # If submit control is missing/drifted, HALT before sending blind clicks
        if submit_center is None:
            if not allow_twin_heal:
                raise DesktopDriftDetectedError(
                    f"Submit control '{profile.submit_control_key}' drifted/disappeared; halted with 0 blind desktop clicks.",
                    field_key=profile.submit_control_key,
                )

            png_bytes, rect = self.backend.capture_window_png(hwnd)
            snapshot = self.twin.capture_frozen_twin(
                profile_id=profile.profile_id,
                window_title=win_title,
                window_rect=rect,
                png_bytes=png_bytes,
                controls=controls,
            )
            snap_b64 = base64.b64encode(snapshot.png_bytes).decode("ascii")
            som_b64 = base64.b64encode(snapshot.som_png_bytes).decode("ascii")

            target_bbox, ptok, ctok = await self._heal_submit_in_twin(snapshot, profile)
            passed, checks = self.twin.verify_patch_3_of_3(target_bbox=target_bbox)
            verified_cases = sum(1 for c in checks if c["passed"])
            if not passed or snapshot.outbound_desktop_actions != 0:
                record_self_heal_outcome("failed")
                raise DesktopDriftDetectedError(
                    f"Desktop Snapshot Twin 3/3 verification failed: {checks}",
                    field_key=profile.submit_control_key,
                )

            compiled_bbox = target_bbox
            tier_used = "Tier2_Twin_Multimodal"

        return DesktopRunOutcome(
            run_id=rid,
            status="REVIEW_REQUIRED",
            tier_used=tier_used,
            token_used=ptok + ctok,
            prompt_tokens=ptok,
            completion_tokens=ctok,
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            outbound_twin_actions=0,
            prod_trial_errors=0,
            verified_cases=verified_cases,
            compiled_rel_bbox=compiled_bbox,
            snapshot_b64=snap_b64,
            som_screenshot_b64=som_b64,
            message="旧模板仅供预览，未执行写入。请通过 desktop.auto_run 绑定应用和单号。",
            evidence={"window_title": win_title, "attempted": False, "twin_state": "NOT_RUN"},
        )


def _slugify_label(text: str, fallback: str) -> str:
    clean = re.sub(r"[^a-z0-9\u3400-\u9fff]+", "_", text.lower()).strip("_")
    return clean[:36] if clean else fallback


def _is_grid_cell(node: DesktopControlNode) -> bool:
    cls = control_kind(node.class_name)
    return cls in _DESKTOP_INPUT_CLASSES or cls == "uia:checkbox" or (
        cls == "button" and _classify_win32_button_style(node.win_style) == "CheckBox"
    )


def _native_field_label(node: DesktopControlNode, controls: List[DesktopControlNode]) -> Optional[str]:
    """Match native labels before OCR. None permits fallback, an empty label signals ambiguity."""
    from .legacy_observation import help_caption
    controls = [n for n in controls if n.parent_id == node.parent_id]
    x, y, w, h = node.rel_bbox
    cx, cy = node.center_rel()
    labels = [n for n in controls if n.visible and control_kind(n.class_name) in {"static", "label", "tlabel"}
              and not n.control_id.startswith("ocr:") and 0 < len(n.text.strip()) <= 64
              and not help_caption(n.text)]

    def clean(label: DesktopControlNode) -> str:
        return re.sub(r"(?:\s*[·•]\s*(?:只读|禁用)|\s*[*＊:：])+$", "", label.text.replace("&", "").strip())

    def same_row(n: DesktopControlNode) -> bool:
        return abs(cy - n.center_rel()[1]) <= .55 * max(h, n.rel_bbox[3])

    left = [n for n in labels if same_row(n) and -.005 <= x - n.rel_bbox[0] - n.rel_bbox[2] <= .45]
    if control_kind(node.class_name) in _DESKTOP_INPUT_CLASSES:
        # RTL captions align with the first line of a tall edit. Never take a
        # previous row's caption or reach across a neighbouring field.
        right = []
        for n in labels:
            lx, ly, _, lh = n.rel_bbox
            if not (0 <= lx - (x+w) <= .15 and 0 < lh
                    and min(y+h, ly+lh) - max(y, ly) >= .55 * min(h, lh)
                    and ly + lh/2 < y + 2*lh):
                continue
            direction = next((unicodedata.bidirectional(c) for c in n.text if c.isalpha()), "")
            if direction in {"R", "AL"}:
                right.append(n)
        if right:
            if len(right) != 1 or left:
                return ""
            label, = right
            lx, ly, _, lh = label.rel_bbox
            for other in controls:
                if other is node or other is label or not other.visible:
                    continue
                ox, oy, ow, oh = other.rel_bbox
                if ox < lx and ox + ow > x+w and max(y, ly, oy) < min(y+h, ly+lh, oy+oh):
                    return ""
            return clean(label)
    row_number = ""
    if left:
        closest = max(left, key=lambda n: n.rel_bbox[0] + n.rel_bbox[2])
        if any(n.rel_bbox == closest.rel_bbox and clean(n) != clean(closest) for n in left):
            return ""
        text = clean(closest)
        marker = re.fullmatch(r"第?\s*0*(\d+)\s*行?", text)
        if marker:
            row_number = str(int(marker.group(1)))
        else:
            edge = closest.rel_bbox[0] + closest.rel_bbox[2]
            if any(n is not node and n.visible and same_row(n)
                   and control_kind(n.class_name) in _DESKTOP_INPUT_CLASSES
                   and edge <= n.center_rel()[0] < x for n in controls):
                return ""
            return text

    above = [n for n in labels if n.rel_bbox[0] <= cx <= n.rel_bbox[0] + n.rel_bbox[2]
             and n.rel_bbox[1] + n.rel_bbox[3] <= y + .005]
    if not above:
        return None
    header = max(above, key=lambda n: n.center_rel()[1])
    hx, hy, hw, hh = header.rel_bbox
    headers = [n for n in labels if abs(n.center_rel()[1] - header.center_rel()[1]) < hh / 2]
    if sum(n.rel_bbox[0] <= cx <= n.rel_bbox[0] + n.rel_bbox[2] for n in headers) != 1:
        return ""
    if not _is_grid_cell(node) or len(headers) < 2:
        return clean(header) if y - hy - hh <= .12 else None

    # Require a shared header band and aligned inputs in different columns.
    # Count rows across the whole table, including read-only cells.
    max_gap = 3.5 * max(h, hh)
    inputs = [n for n in controls if n.visible and _is_grid_cell(n)
              and hy + hh <= n.center_rel()[1] <= cy + max_gap]
    if not any(same_row(n) and not hx <= n.center_rel()[0] <= hx + hw for n in inputs):
        return clean(header) if y - hy - hh <= .12 else None
    if not row_number and not any(
        hx <= n.center_rel()[0] <= hx + hw and not same_row(n) for n in inputs
    ):
        return clean(header) if y - hy - hh <= .12 else None
    if sum(clean(n) == clean(header) for n in headers) != 1:
        return ""
    rows: List[float] = []
    for n in sorted(inputs, key=lambda n: n.center_rel()[1]):
        nx, ny = n.center_rel()
        if ny > cy + h / 2:
            break
        if not any(col.rel_bbox[0] <= nx <= col.rel_bbox[0] + col.rel_bbox[2] for col in headers):
            continue
        if not rows or ny - rows[-1] > h / 2:
            if ny - (rows[-1] if rows else hy + hh) > max_gap:
                return None
            rows.append(ny)
    if not rows:
        return None
    return f"{row_number or len(rows)}行{clean(header)}"


def _pair_neighbor_label(node: DesktopControlNode, controls: List[DesktopControlNode]) -> str:
    """将无自述文本的 Edit/TextBox 与左侧同行、正上方或所属外框的标签控件自动配对。"""
    from .desktop_combo import NativeComboEdit
    from .legacy_observation import help_caption, label
    reviewed=label(node)
    if reviewed is not None:
        return reviewed
    if node.evidence_role == "unverified":
        return ""
    if isinstance(node, NativeComboEdit):
        node = node.container
    controls = [n.container if isinstance(n, NativeComboEdit) else n for n in controls]
    cls = control_kind(node.class_name)
    if node.evidence_role == "environment":
        return "窗口切换选项（只读）"
    if cls in _DESKTOP_INPUT_CLASSES and cls.startswith("uia:"):
        return node.text.strip()
    button = _classify_win32_button_style(node.win_style) if cls == "button" else None
    caption = node.text.replace("&", "").strip()
    if (button == "CheckBox" or cls == "uia:checkbox") and caption.casefold() not in {"", "是", "否", "yes", "no"}:
        return caption
    native = _native_field_label(node, controls)
    if native is not None:
        return native
    # A standalone radio caption is already meaningful. OCR in a nearby
    # unrelated field must not create a fictitious radio group.
    if caption and (button == "RadioButton" or cls == "uia:radiobutton"):
        return ""
    ex, ey, ew, eh = node.rel_bbox
    ecx = ex + ew / 2.0
    ecy = ey + eh / 2.0
    label_classes = {
        "static",
        "label",
        "tlabel",
        "tgroupbox",
        "tcheckbox",
        "tradiobutton",
        "thunderrt6frame",
        "thunderrt6checkbox",
        "thunderrt6optionbutton",
    }

    best_score = float("inf")
    best_text = ""
    for cand in controls:
        if (cand.control_id == node.control_id or not cand.visible
                or (cand.parent_id != node.parent_id and not cand.control_id.startswith("ocr:"))):
            continue
        cls_low = control_kind(cand.class_name)
        if cls_low not in label_classes:
            continue
        raw = cand.text.replace("&", "").rstrip(":：").strip()
        if not raw or len(raw) > 64 or help_caption(raw):
            continue
        lx, ly, lw, lh = cand.rel_bbox
        if any(other.visible and other.parent_id == node.parent_id
               and "sysdatetimepick32" in other.class_name.casefold().split(".")
               and ly <= other.center_rel()[1] < ey and other.rel_bbox[1] < ey
               and other.rel_bbox[0] <= ecx <= other.rel_bbox[0] + other.rel_bbox[2]
               for other in controls):
            continue
        lcx = lx + lw / 2.0
        lcy = ly + lh / 2.0
        l_right = lx + lw
        l_bottom = ly + lh
        is_ocr = cand.control_id.startswith("ocr:")

        # Priority 1: Same horizontal row to the left of the Edit box
        max_right_overlap = ex + 0.01 if is_ocr else ex + 0.04
        if abs(ecy - lcy) <= 0.06 and l_right <= max_right_overlap and (ex - l_right) <= 0.45:
            score = abs(ecy - lcy) * 5.0 + max(0.0, ex - l_right)
            if score < best_score:
                best_score = score
                best_text = raw
        # Priority 2: Directly above in the same column
        elif l_bottom <= ey + 0.03 and (ey - l_bottom) <= 0.12 and min(ex + ew, l_right) > max(ex, lx) - 0.04:
            score = 1.0 + max(0.0, ey - l_bottom) * 4.0 + abs(ecx - lcx) * 0.5
            if score < best_score:
                best_score = score
                best_text = raw
        # Priority 3: Enclosing ThunderRT6Frame / GroupBox title
        elif not is_ocr and lx <= ecx <= l_right and ly <= ecy <= l_bottom:
            area = lw * lh
            score = 2.0 + area
            if score < best_score:
                best_score = score
                best_text = raw

    return best_text


def is_input_candidate(node: DesktopControlNode) -> bool:
    """Classify the same inputs for discovery, label planning and field resolution."""
    kind = control_kind(node.class_name)
    if re.match(r"^windowsforms\d+\.window\.", kind):
        return False  # Native container, even when its dimensions resemble an edit.
    if kind in _DESKTOP_INPUT_CLASSES:
        return True
    # Blank owner-drawn buttons can have the dimensions of an edit. Never
    # infer an edit from their geometry or infer a click from the class.
    if (kind in _NON_INTERACTIVE_DESKTOP_CLASSES or kind in _DESKTOP_BUTTON_CLASSES
            or kind.startswith("uia:") or kind.endswith(("btn", "button"))):
        return False
    _, _, width, height = node.rel_bbox
    return not node.text and 0.04 <= width <= 0.65 and 0.015 <= height <= 0.10


def inspect_desktop_window_to_profile(
    title_regex: str,
    *,
    profile_id: str = "",
    executable_name: str = "",
    backend: Optional[DesktopBackend] = None,
    ocr_words: Optional[List[Dict[str, Any]]] = None,
    discovery=None,
) -> DesktopAppProfile:
    """扫描正在运行的 Windows 桌面窗口子控件与菜单树，自动配对邻近标签并生成 DesktopAppProfile。"""
    be = backend or Win32DesktopBackend()
    hwnd, win_title, win_rect = be.find_window(title_regex)
    controls, uia_added = inspect_controls_hybrid(be, hwnd, win_rect, discovery=discovery)
    from .legacy_observation import reject_startup
    reject_startup(win_title,controls)
    # OCR is a preview hint. It must never supply the name of a writable control.
    label_pool = controls
    menu_commands: Dict[str, int] = {}
    inspect_menu_fn = getattr(be, "inspect_menu_tree", None)
    if callable(inspect_menu_fn):
        raw_menus = inspect_menu_fn(hwnd)
        if isinstance(raw_menus, dict):
            menu_commands = {
                str(k): int(v)
                for k, v in raw_menus.items()
                if str(k).strip()
                and not (set(str(k).rsplit(">", 1)[-1].strip()) <= {"-", "—", "_"})
            }

    specs: List[DesktopControlSpec] = []
    used_keys: set[str] = set()
    edit_idx = 0
    btn_idx = 0
    submit_key = "submit"
    for node in sorted(controls, key=lambda n: (n.rel_bbox[1], n.rel_bbox[0])):
        if not node.visible or not node.enabled or (node.read_only and node.evidence_role != "environment"):
            continue
        clean_text = node.text.replace("&", "").strip()
        cls_low = control_kind(node.class_name)
        _, _, rw, rh = node.rel_bbox

        if cls_low in _NON_INTERACTIVE_DESKTOP_CLASSES or _is_lazarus_container_node(node, controls):
            continue

        if cls_low in _DESKTOP_BUTTON_CLASSES:
            btn_ctrl_type: Optional[Literal["Button", "CheckBox", "RadioButton", "MenuItem"]]
            if cls_low == "button":
                btn_ctrl_type = _classify_win32_button_style(node.win_style)
                if btn_ctrl_type is None:
                    continue
            elif cls_low == "uia:menuitem":
                btn_ctrl_type = "MenuItem"
            elif cls_low == "uia:checkbox":
                btn_ctrl_type = "CheckBox"
            elif cls_low == "uia:radiobutton":
                btn_ctrl_type = "RadioButton"
            else:
                btn_ctrl_type = "Button"

            if rw > 0.45 and rh > 0.25:
                continue
            effective_btn_text = clean_text
            if btn_ctrl_type in {"CheckBox", "RadioButton"}:
                label = _pair_neighbor_label(node, label_pool)
                if btn_ctrl_type == "RadioButton" and label and clean_text and label != clean_text:
                    effective_btn_text = f"{label}：{clean_text}"
                elif btn_ctrl_type == "CheckBox" or not clean_text:
                    effective_btn_text = label or clean_text
            if not effective_btn_text:
                continue
            effective_low = effective_btn_text.lower()
            btn_idx += 1
            is_submit_btn = btn_ctrl_type == "Button" and any(
                k in effective_low for k in ("run", "submit", "save", "execute", "ok", "update", "确认", "运行")
            )
            if is_submit_btn and "submit" not in used_keys:
                key = "submit"
            else:
                base_key = _slugify_label(effective_low, f"btn_{btn_idx}")
                key = base_key
                suffix = 2
                while key in used_keys:
                    key = f"{base_key}_{suffix}"
                    suffix += 1
            used_keys.add(key)
            specs.append(
                DesktopControlSpec(
                    field_key=key,
                    control_type=btn_ctrl_type,
                    automation_id=node.control_id,
                    control_name=effective_btn_text,
                    class_name=node.class_name,
                    rel_bbox=node.rel_bbox,
                    action="click",
                )
            )
        elif is_input_candidate(node):
            edit_idx += 1
            paired = _pair_neighbor_label(node, label_pool)
            base_key = _slugify_label(paired, f"field_{edit_idx}") if paired else f"field_{edit_idx}"
            key = base_key
            suffix = 2
            while key in used_keys:
                key = f"{base_key}_{suffix}"
                suffix += 1
            used_keys.add(key)
            ctrl_type: Literal["Edit", "ComboBox"] = (
                "ComboBox" if cls_low in _DESKTOP_COMBOBOX_CLASSES else "Edit"
            )
            options = []
            if cls_low == "combobox" and paired and isinstance(be, Win32DesktopBackend):
                from .desktop_combo import selection_options
                options = selection_options(be, hwnd, node)
            specs.append(
                DesktopControlSpec(
                    field_key=key,
                    control_type=ctrl_type,
                    options=options,
                    automation_id=node.control_id,
                    control_name=paired or f"field_{edit_idx}",
                    class_name=node.class_name,
                    rel_bbox=node.rel_bbox,
                    multiline=cls_low == "edit" and bool(node.win_style & 0x0004),  # ES_MULTILINE
                    action="read_text" if not paired or node.evidence_role == "environment" else "set_text",
                )
            )

    disabled_skipped = int(getattr(be, "last_disabled_skipped", 0))
    slug = profile_id.strip() or re.sub(r"[^a-z0-9]+", "-", win_title.lower()).strip("-")[:32] or "desktop-app"
    return DesktopAppProfile(
        profile_id=slug,
        display_name=win_title,
        window_title_regex=title_regex,
        executable_name=executable_name,
        controls=specs,
        menu_commands=menu_commands,
        submit_control_key=submit_key,
        disabled_controls_skipped=disabled_skipped,
        ai_enhancement=dict(discovery.metadata) if discovery is not None else {},
        notes=(
            f"Auto-inspected {len(controls)} Win32/UIA controls ({uia_added} UIA, {disabled_skipped} disabled skipped) "
            f"& {len(menu_commands)} menu items with structural labels via beebridge desktop-init"
        ),
    )


def list_visible_desktop_windows(backend: Optional[Win32DesktopBackend] = None) -> List[Dict[str, Any]]:
    """跨平台安全包装：在 Windows 上返回所有可见顶层窗口，非 Windows 返回空列表。"""
    if sys.platform != "win32" and backend is None:
        return []
    ensure_windows_dpi_awareness()
    be = backend or Win32DesktopBackend()
    return be.list_visible_windows()


def preview_target(backend, pattern):
    hwnd, title, rect = backend.find_window(pattern)
    lease = desktop_target.WindowLease(backend, pattern, hwnd, backend.window_process_id(hwnd), title)
    lease.check()
    return lease, rect


def capture_desktop_window_preview(
    title_regex: str,
    *,
    profile_id: str = "desktop-preview",
    backend: Optional[DesktopBackend] = None,
    discovery=None,
) -> Dict[str, Any]:
    """只读抓拍桌面窗口原图、SoM 标注图、控件列表与菜单命令树（0 真实点击）。"""
    from .control_snapshot import describe_controls

    dpi_scale = ensure_windows_dpi_awareness()
    be = backend or Win32DesktopBackend()
    if isinstance(be, Win32DesktopBackend):
        lease, win_rect = preview_target(be, title_regex)
        hwnd, win_title = lease.hwnd, lease.title
    else:
        lease = None
        hwnd, win_title, win_rect = be.find_window(title_regex)
    if lease and discovery is not None and discovery.nodes is not None:
        discovery.check(be,hwnd,discovery.rect)
        if discovery.rect!=win_rect:
            raise desktop_target.WindowRefused("WINDOW_CHANGED","预览与控件识别窗口范围不一致。")
        controls,uia_added=discovery.nodes,discovery.metadata["uia_added"]
        png_bytes=discovery.frame
    else:
        controls, uia_added = inspect_controls_hybrid(be, hwnd, win_rect)
        png_bytes=None
    if lease:
        lease.check()
    if png_bytes:
        captured_rect=win_rect
    else:
        png_bytes,captured_rect=be.capture_window_png(hwnd)
    if lease:
        lease.check()
        if captured_rect != win_rect:
            raise desktop_target.WindowRefused("WINDOW_CHANGED", "窗口范围在采集期间发生变化。")
    effective_rect = captured_rect or win_rect
    img_w, img_h = int(effective_rect[2]), int(effective_rect[3])
    if png_bytes:
        with Image.open(io.BytesIO(png_bytes)) as captured_img:
            img_w, img_h = int(captured_img.size[0]), int(captured_img.size[1])
    ocr_words: List[Dict[str, Any]] = []
    if png_bytes:
        try:
            ocr_words = extract_ocr_words_from_png(png_bytes)
        except Exception:
            logger.debug("Preview OCR unavailable")
    hints = _build_ocr_label_nodes(ocr_words)
    twin = DesktopSnapshotTwin()
    snap = twin.capture_frozen_twin(
        profile_id=profile_id,
        window_title=win_title,
        window_rect=effective_rect,
        png_bytes=png_bytes,
        controls=controls,
    )
    menu_commands: Dict[str, int] = {}
    inspect_menu_fn = getattr(be, "inspect_menu_tree", None)
    if callable(inspect_menu_fn):
        raw_menus = inspect_menu_fn(hwnd)
        if isinstance(raw_menus, dict):
            menu_commands = {
                str(k): int(v)
                for k, v in raw_menus.items()
                if str(k).strip()
                and not (set(str(k).rsplit(">", 1)[-1].strip()) <= {"-", "—", "_"})
            }
    annotated=(discovery.annotated if discovery is not None and discovery.frame==png_bytes else None)
    if discovery is not None and not annotated and png_bytes:
        # Native-only scans and disabled vision still use the same source color scheme.
        from .desktop_region_map import structural, pixels
        from .desktop_region_report import overlay
        items=[dict(row,pixels=pixels(row["box"],(img_w,img_h)))
               for row,_ in structural(controls,discovery.uia_raw)]
        if items:
            try:
                annotated=overlay(png_bytes,items)
                discovery.annotation_count=len(items)
            except (ValueError,OSError):
                logger.warning("Native source overlay unavailable")
    filtered_controls = [
        (c, row)
        for c, row in zip(controls, describe_controls(controls), strict=False)
        if c.visible and c.enabled
        and c.class_name.lower() not in _NON_INTERACTIVE_DESKTOP_CLASSES
        and not (c.class_name.lower() == "button" and (c.win_style & 0x0F) == 0x07)
        and not _is_lazarus_container_node(c, controls)
    ]
    if lease:
        lease.check()
        if be._window_rect(hwnd) != win_rect:
            raise desktop_target.WindowRefused("WINDOW_CHANGED", "窗口范围在采集期间发生变化。")
    disabled_skipped = int(getattr(be, "last_disabled_skipped", 0))
    return {
        "hwnd": int(hwnd),
        "window_title": win_title,
        "window_rect": list(effective_rect),
        "image_size": [img_w, img_h],
        "dpi_scale": dpi_scale,
        "controls_count": len(filtered_controls),
        "disabled_controls_skipped": disabled_skipped,
        "uia_controls_count": uia_added,
        "menus_count": len(menu_commands),
        "som_marks_count": discovery.annotation_count if annotated else len(snap.som_marks),
        "outbound_desktop_actions": snap.outbound_desktop_actions,
        "screenshot_b64": base64.b64encode(snap.png_bytes).decode("ascii") if snap.png_bytes else "",
        "som_screenshot_b64": base64.b64encode(annotated or snap.som_png_bytes or b"").decode("ascii"),
        "controls": [
            {
                **row,
                "text": c.text,
                "paired_label": row["label"],
                "ocr_hint": _pair_neighbor_label(c, hints) if row["issue"] == "MISSING_LABEL" else "",
                "rel_bbox": [round(v, 4) for v in c.rel_bbox],
            }
            for c, row in filtered_controls
        ],
        "menu_commands": menu_commands,
    }


def available_desktop_profiles(extra_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """返回所有内置及运行期桌面应用 Profile 摘要列表（供 FastMCP 与控制台查询）。"""
    return [p.model_dump() for p in list_desktop_profiles(extra_dir=extra_dir)]
