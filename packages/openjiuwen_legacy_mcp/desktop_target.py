"""Bind each action to one enabled top-level window for its entire lifetime."""
from __future__ import annotations

from dataclasses import dataclass
from contextvars import ContextVar
from typing import Any


class WindowRefused(RuntimeError):
    def __init__(self, status: str, detail: str, titles: tuple[str, ...] = ()):
        super().__init__(detail)
        self.status = status
        self.titles = titles


@dataclass(frozen=True)
class WindowLease:
    backend: Any
    pattern: str
    hwnd: int
    pid: int
    title: str

    @classmethod
    def capture(cls, backend, pattern):
        if not hasattr(backend, "matching_windows"):
            return None
        items = backend.matching_windows(pattern)
        if not items:
            raise WindowRefused("WINDOW_CHANGED", "未找到指定窗口，请重新选择目标。")
        if len(items) != 1:
            raise WindowRefused("WINDOW_AMBIGUOUS", "匹配到多个窗口，请使用唯一的完整标题；同名时请先关闭多余窗口。",
                                tuple(x[1] for x in items[:10]))
        hwnd, title, _ = items[0]
        current = cls(backend, pattern, hwnd, backend.window_process_id(hwnd), title)
        current.check(hwnd, rescan=False)
        return current

    def check(self, hwnd=None, *, rescan=True):
        if ((hwnd is not None and self.hwnd != hwnd) or not self.pid
                or self.backend.window_process_id(self.hwnd) != self.pid):
            raise WindowRefused("WINDOW_CHANGED", "窗口或进程已更换，请重新识别。")
        if not self.backend.window_usable(self.hwnd):
            raise WindowRefused("WINDOW_BLOCKED", "目标窗口已禁用或被弹窗阻塞，请先处理活动弹窗。")
        if rescan:
            items = self.backend.matching_windows(self.pattern)
            if len(items) > 1:
                raise WindowRefused("WINDOW_AMBIGUOUS", "出现多个匹配窗口，已停止操作。", tuple(x[1] for x in items[:10]))
            if not items or items[0][0] != self.hwnd or items[0][1] != self.title:
                raise WindowRefused("WINDOW_CHANGED", "目标窗口已切换，已停止操作。")


active: ContextVar[WindowLease | None] = ContextVar("desktop_target", default=None)


def guard(backend, hwnd=None, child=None, *, rescan=False):
    bound = active.get()
    if bound is not None and bound.backend is backend:
        bound.check(hwnd, rescan=rescan)
        hwnd = bound.hwnd
    if hwnd and hasattr(backend, "window_usable") and not backend.window_usable(hwnd):
        raise WindowRefused("WINDOW_BLOCKED", "窗口不可操作，请先处理活动弹窗。")
    if hwnd and child and hasattr(backend, "writable_child") and not backend.writable_child(hwnd, child):
        raise WindowRefused("WINDOW_CHANGED", "控件已失效、被禁用或不属于当前窗口，请重新识别。")
