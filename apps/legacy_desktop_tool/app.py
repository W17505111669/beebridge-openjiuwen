"""Native 2000s Windows Engineering Simulator Target (LegacySim Studio 2004 — Pure Win32 GDI/CreateWindowExW)."""
from __future__ import annotations

import argparse
import ctypes
import json
import logging
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


def _rgb(r: int, g: int, b: int) -> int:
    return (b << 16) | (g << 8) | r


def _parse_geometry(spec: str) -> tuple[int, int, int, int]:
    m = re.match(r"^\s*(\d+)x(\d+)(?:\+(-?\d+)\+(-?\d+))?\s*$", spec or "")
    if not m:
        return 720, 460, 60, 60
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 60), int(m.group(4) or 60)


def run_workbench(
    *,
    chaos_drift: bool = False,
    ledger_path: Path = Path("apps/legacy_desktop_tool/.runtime/sim_ledger.jsonl"),
    geometry: str = "720x460+60+60",
) -> None:
    if sys.platform != "win32":
        raise RuntimeError("LegacySim Studio 2004 Win32 target requires Windows (win32)")

    from ctypes import wintypes

    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    kernel32 = ctypes.windll.kernel32

    LRESULT = ctypes.c_ssize_t
    WPARAM = ctypes.c_size_t
    LPARAM = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HANDLE),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HANDLE),
        ]

    class PAINTSTRUCT(ctypes.Structure):
        _fields_ = [
            ("hdc", wintypes.HDC),
            ("fErase", wintypes.BOOL),
            ("rcPaint", wintypes.RECT),
            ("fRestore", wintypes.BOOL),
            ("fIncUpdate", wintypes.BOOL),
            ("rgbReserved", ctypes.c_byte * 32),
        ]

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
    user32.BeginPaint.restype = wintypes.HDC
    user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
    user32.EndPaint.restype = wintypes.BOOL
    user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
    user32.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.RECT), wintypes.UINT]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
    user32.SendMessageW.restype = LRESULT
    user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    user32.LoadCursorW.restype = wintypes.HANDLE
    user32.AdjustWindowRectEx.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
    gdi32.CreatePen.restype = wintypes.HPEN
    gdi32.CreateFontW.restype = wintypes.HFONT
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
    gdi32.SetBkColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
    gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
    gdi32.Rectangle.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]

    hinst = kernel32.GetModuleHandleW(None)
    bg_brush = gdi32.CreateSolidBrush(_rgb(236, 233, 216))
    navy_brush = gdi32.CreateSolidBrush(_rgb(10, 36, 106))
    badge_brush = gdi32.CreateSolidBrush(_rgb(185, 28, 28) if chaos_drift else _rgb(21, 128, 61))
    canvas_brush = gdi32.CreateSolidBrush(_rgb(3, 105, 161))
    white_brush = gdi32.CreateSolidBrush(_rgb(255, 255, 255))
    dark_pen = gdi32.CreatePen(0, 2, _rgb(15, 23, 42))

    font_title = gdi32.CreateFontW(-18, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")
    font_badge = gdi32.CreateFontW(-12, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 5, 0, "Consolas")
    font_ui = gdi32.CreateFontW(-15, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")
    font_mono = gdi32.CreateFontW(-15, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Consolas")

    state: Dict[str, Any] = {"edits": {}, "status_hwnd": None}

    labels = (
        [
            ("sim_id", "Case Token ID (Ref)"),
            ("module_name", "DSP Block Topology"),
            ("carrier_freq_mhz", "RF Center Freq (MHz)"),
            ("snr_db", "Noise Floor SNR (dB)"),
        ]
        if chaos_drift
        else [
            ("sim_id", "Simulation ID"),
            ("module_name", "Signal Module"),
            ("carrier_freq_mhz", "Carrier Freq (MHz)"),
            ("snr_db", "SNR Threshold (dB)"),
        ]
    )
    defaults = {
        "sim_id": "SIM-2004-001",
        "module_name": "QPSK_Modem_v2",
        "carrier_freq_mhz": "2400.0",
        "snr_db": "18.5",
    }

    def _read_hwnd_text(hwnd: Any) -> str:
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, len(buf))
        return buf.value.strip()

    def _on_submit() -> None:
        edits: Dict[str, Any] = state["edits"]
        record = {
            "sim_id": _read_hwnd_text(edits["sim_id"]),
            "module_name": _read_hwnd_text(edits["module_name"]),
            "carrier_freq_mhz": _read_hwnd_text(edits["carrier_freq_mhz"]),
            "snr_db": _read_hwnd_text(edits["snr_db"]),
            "ui_mode": "chaos_canvas" if chaos_drift else "win32_button",
            "status": "POSTED",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        with ledger_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        msg = f"POSTED {record['sim_id']} | {record['module_name']} | {record['carrier_freq_mhz']} MHz | SNR={record['snr_db']}dB"
        shwnd = state["status_hwnd"]
        if shwnd:
            user32.SetWindowTextW(shwnd, msg)
            user32.InvalidateRect(shwnd, None, True)

    def _canvas_wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == 0x000F:  # WM_PAINT
            ps = PAINTSTRUCT()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            rc = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rc))
            old_b = gdi32.SelectObject(hdc, canvas_brush)
            old_p = gdi32.SelectObject(hdc, dark_pen)
            gdi32.Rectangle(hdc, rc.left, rc.top, rc.right, rc.bottom)
            gdi32.SelectObject(hdc, old_b)
            gdi32.SelectObject(hdc, old_p)
            gdi32.SetBkMode(hdc, 1)  # TRANSPARENT
            gdi32.SetTextColor(hdc, _rgb(255, 255, 255))
            old_f = gdi32.SelectObject(hdc, font_ui)
            user32.DrawTextW(hdc, "Execute Sim [GDI Canvas]", -1, ctypes.byref(rc), 0x25)  # DT_CENTER|DT_VCENTER|DT_SINGLELINE
            gdi32.SelectObject(hdc, old_f)
            user32.EndPaint(hwnd, ctypes.byref(ps))
            return 0
        if msg == 0x0201:  # WM_LBUTTONDOWN
            _on_submit()
            return 0
        return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def _main_wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == 0x000F:  # WM_PAINT
            ps = PAINTSTRUCT()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            rc = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rc))
            user32.FillRect(hdc, ctypes.byref(rc), bg_brush)

            # Top retro Win2k navy header
            hdr_rc = wintypes.RECT(0, 0, rc.right, 54)
            user32.FillRect(hdc, ctypes.byref(hdr_rc), navy_brush)
            gdi32.SetBkMode(hdc, 1)
            gdi32.SetTextColor(hdc, _rgb(255, 255, 255))
            old_f = gdi32.SelectObject(hdc, font_title)
            title_rc = wintypes.RECT(18, 0, rc.right - 220, 54)
            user32.DrawTextW(hdc, "LegacySim Studio 2004 | Win32 DSP Workbench", -1, ctypes.byref(title_rc), 0x24)

            # Mode badge (fits cleanly with wide margin)
            badge_rc = wintypes.RECT(rc.right - 210, 12, rc.right - 14, 42)
            user32.FillRect(hdc, ctypes.byref(badge_rc), badge_brush)
            gdi32.SelectObject(hdc, font_badge)
            badge_txt = "MODE: CANVAS DRIFT" if chaos_drift else "MODE: CLASSIC WIN32"
            user32.DrawTextW(hdc, badge_txt, -1, ctypes.byref(badge_rc), 0x25)
            gdi32.SelectObject(hdc, old_f)
            user32.EndPaint(hwnd, ctypes.byref(ps))
            return 0
        if msg == 0x0138:  # WM_CTLCOLORSTATIC
            hdc = wparam
            ctrl = lparam
            if state["status_hwnd"] and int(ctrl) == int(state["status_hwnd"]):
                gdi32.SetTextColor(hdc, _rgb(15, 23, 42))
                gdi32.SetBkColor(hdc, _rgb(255, 255, 255))
                return int(white_brush)
            gdi32.SetTextColor(hdc, _rgb(17, 24, 39))
            gdi32.SetBkColor(hdc, _rgb(236, 233, 216))
            return int(bg_brush)
        if msg == 0x0111:  # WM_COMMAND
            ctrl_id = wparam & 0xFFFF
            notify_code = (wparam >> 16) & 0xFFFF
            if ctrl_id == 201 and notify_code == 0:  # BN_CLICKED
                _on_submit()
                return 0
        if msg == 0x0002:  # WM_DESTROY
            user32.PostQuitMessage(0)
            return 0
        return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    canvas_proc_cb = WNDPROC(_canvas_wnd_proc)
    main_proc_cb = WNDPROC(_main_wnd_proc)
    keep_refs: List[Any] = [canvas_proc_cb, main_proc_cb]

    main_cls_name = f"BeeBridgeLegacySimMain_{'D' if chaos_drift else 'N'}"
    canvas_cls_name = "LegacyGdiCanvasBtn"
    arrow_cursor = user32.LoadCursorW(None, ctypes.c_void_p(32512))  # IDC_ARROW
    hand_cursor = user32.LoadCursorW(None, ctypes.c_void_p(32649))  # IDC_HAND

    wc_canvas = WNDCLASSEXW(
        cbSize=ctypes.sizeof(WNDCLASSEXW),
        style=0x0003,
        lpfnWndProc=canvas_proc_cb,
        hInstance=hinst,
        hCursor=hand_cursor or arrow_cursor,
        hbrBackground=canvas_brush,
        lpszClassName=canvas_cls_name,
    )
    user32.RegisterClassExW(ctypes.byref(wc_canvas))

    wc_main = WNDCLASSEXW(
        cbSize=ctypes.sizeof(WNDCLASSEXW),
        style=0x0003,
        lpfnWndProc=main_proc_cb,
        hInstance=hinst,
        hCursor=arrow_cursor,
        hbrBackground=bg_brush,
        lpszClassName=main_cls_name,
    )
    user32.RegisterClassExW(ctypes.byref(wc_main))
    keep_refs.extend([wc_canvas, wc_main])

    cw, ch, wx, wy = _parse_geometry(geometry)
    # Parent repaints must never erase the GDI button between two PrintWindow captures.
    WS_CLIPCHILDREN = 0x02000000
    style = 0x10C80000 | WS_CLIPCHILDREN
    adj = wintypes.RECT(0, 0, cw, ch)
    user32.AdjustWindowRectEx(ctypes.byref(adj), style, False, 0)
    win_w = adj.right - adj.left
    win_h = adj.bottom - adj.top

    title_suffix = "[GDI Canvas UI Drift]" if chaos_drift else "[Standard Win32 UI]"
    main_hwnd = user32.CreateWindowExW(
        0,
        main_cls_name,
        f"LegacySim Studio 2004 — DSP Parameter Workbench {title_suffix}",
        style,
        wx,
        wy,
        win_w,
        win_h,
        None,
        None,
        hinst,
        None,
    )

    WM_SETFONT = 0x0030
    WS_CHILD_VISIBLE = 0x50000000
    WS_EDIT = 0x50810080  # WS_CHILD | WS_VISIBLE | WS_BORDER | WS_TABSTOP | ES_AUTOHSCROLL
    WS_BTN = 0x50010000

    for idx, (fkey, label_txt) in enumerate(labels):
        y = 84 + idx * 52
        lbl = user32.CreateWindowExW(
            0,
            "STATIC",
            label_txt,
            WS_CHILD_VISIBLE,
            32,
            y + 5,
            195,
            26,
            main_hwnd,
            wintypes.HMENU(50 + idx),
            hinst,
            None,
        )
        user32.SendMessageW(lbl, WM_SETFONT, font_ui, 1)

        ehwnd = user32.CreateWindowExW(
            0x00000200,  # WS_EX_CLIENTEDGE
            "EDIT",
            defaults[fkey],
            WS_EDIT,
            240,
            y,
            430,
            32,
            main_hwnd,
            wintypes.HMENU(101 + idx),
            hinst,
            None,
        )
        user32.SendMessageW(ehwnd, WM_SETFONT, font_mono, 1)
        state["edits"][fkey] = ehwnd

    if chaos_drift:
        user32.CreateWindowExW(
            0,
            canvas_cls_name,
            "",
            WS_CHILD_VISIBLE,
            32,
            306,
            250,
            44,
            main_hwnd,
            wintypes.HMENU(202),
            hinst,
            None,
        )
    else:
        bhwnd = user32.CreateWindowExW(
            0,
            "BUTTON",
            "Run & Save Simulation",
            WS_BTN,
            32,
            306,
            220,
            44,
            main_hwnd,
            wintypes.HMENU(201),
            hinst,
            None,
        )
        user32.SendMessageW(bhwnd, WM_SETFONT, font_ui, 1)

    status_hwnd = user32.CreateWindowExW(
        0,
        "STATIC",
        "STATUS: READY — Awaiting parameters",
        WS_CHILD_VISIBLE | 0x00800200,  # WS_BORDER | SS_CENTERIMAGE
        24,
        396,
        672,
        40,
        main_hwnd,
        wintypes.HMENU(301),
        hinst,
        None,
    )
    user32.SendMessageW(status_hwnd, WM_SETFONT, font_mono, 1)
    state["status_hwnd"] = status_hwnd

    class MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("message", wintypes.UINT),
            ("wParam", WPARAM),
            ("lParam", LPARAM),
            ("time", wintypes.DWORD),
            ("pt", wintypes.POINT),
        ]

    msg_struct = MSG()
    while user32.GetMessageW(ctypes.byref(msg_struct), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg_struct))
        user32.DispatchMessageW(ctypes.byref(msg_struct))


def main() -> None:
    parser = argparse.ArgumentParser(description="LegacySim Studio 2004 Win32 Desktop Target")
    parser.add_argument("--chaos-drift", action="store_true", help="Enable D01/D02 owner-drawn GDI Canvas drift")
    parser.add_argument("--ledger-path", default="apps/legacy_desktop_tool/.runtime/sim_ledger.jsonl")
    parser.add_argument("--geometry", default="720x460+60+60")
    args = parser.parse_args()
    run_workbench(chaos_drift=args.chaos_drift, ledger_path=Path(args.ledger_path), geometry=args.geometry)


if __name__ == "__main__":
    main()
