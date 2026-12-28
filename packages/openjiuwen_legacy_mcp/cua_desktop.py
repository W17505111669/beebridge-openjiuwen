"""Local Runner adapter for openJiuwen 0.1.21. Never expose the SDK to a model."""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Protocol
from uuid import uuid4

from packages.swarm_agents.runtime import WriteGate

from . import intent

if TYPE_CHECKING:
    from openjiuwen.harness.tools.cua.backend import WindowInfo

Bounds = tuple[int, int, int, int]


class CuaRefused(RuntimeError):
    """Stop this operation. A consumed permit may already have had an effect."""


def _require(ok: bool) -> None:
    if not ok:
        raise CuaRefused("cua_guard_refused")


def _check_bounds(bounds: Bounds) -> None:
    _require(type(bounds) is tuple and len(bounds) == 4
             and all(type(n) is int and -(2**31) <= n < 2**31 for n in bounds))
    left, top, right, bottom = bounds
    _require(left < right and top < bottom)


def _window(pid: int, hwnd: int, bounds: Bounds) -> WindowInfo:
    _require(type(pid) is int and 0 < pid < 2**32 and type(hwnd) is int and 0 < hwnd < 2**64)
    _check_bounds(bounds)
    from openjiuwen.harness.tools.cua.backend import WindowInfo

    left, top, right, bottom = bounds
    return WindowInfo(window_id=hwnd, pid=pid, app_name="", title="", x=left, y=top,
                      width=right - left, height=bottom - top, is_on_screen=True, minimized=False, z_index=0)


@dataclass(frozen=True)
class _Snapshot:
    window: WindowInfo

    def list_windows(self) -> list[WindowInfo]:
        return [self.window]


async def _invoke(backend: _Snapshot, name: str, inputs: dict) -> str:
    from openjiuwen.harness.tools.cua.desktop_tools import CuaDesktop, build_cua_desktop_tools

    desktop = CuaDesktop(backend_factory=lambda: backend)
    [tool] = build_cua_desktop_tools(desktop=desktop, names=(name,))
    _require(tool.card.name == name)
    result = await tool.invoke(inputs)
    _require(result.success is True and result.error is None
             and type(result.data) is dict and set(result.data) == {"content"})
    content = result.data["content"]
    _require(type(content) is str and content.startswith("✅ "))
    return content


async def observe_bound_window(pid: int, hwnd: int, bounds: Bounds) -> dict:
    """Project one freshly verified native window. No live driver crosses threads."""
    try:
        window = _window(pid, hwnd, bounds)
        content = await _invoke(_Snapshot(window), "list_windows", {"pid": pid})
        # The pinned SDK serializes a single JSON object after the summary.
        expected = json.dumps({"windows": [window.to_dict()]}, ensure_ascii=False)
        _require(content.partition("\n")[2] == expected)
    except Exception:
        raise CuaRefused("cua_observation_unverified") from None
    return {"source": "openjiuwen.cua", "tool": "list_windows", "scope": "bound_snapshot", "windows": 1}


@dataclass(frozen=True, slots=True)
class ForegroundState:
    """One trusted local sample. Both rectangles are physical screen coordinates.

    session binds desktop, account, instance and session version. ready requires
    a connected dedicated desktop, the unobscured foreground window, ownership
    of the approved, safe edit and its hit point, and an armed takeover monitor.
    Unavailable evidence must fail closed. Fingerprint all adjacent controls.
    """

    session: str
    exe_sha256: str
    process_created: int
    pid: int
    hwnd: int
    bounds: Bounds
    dpi: int
    control_id: int
    control_bounds: Bounds
    focus_id: int
    value: str = field(repr=False)
    neighbors_sha256: str
    frame_sha256: str  # Stable pixel digest outside the approved focus and field rectangles.
    ready: bool
    observed_at: float  # time.monotonic()

    def check(self) -> None:
        _require(self.ready is True and type(self.session) is str and self.session.strip() != "")
        _require(all(type(n) is int and n > 0 for n in (
            self.pid, self.hwnd, self.process_created, self.dpi, self.control_id, self.focus_id,
        )))
        _require(type(self.value) is str and type(self.observed_at) is float
                 and 0 <= time.monotonic() - self.observed_at <= 5)
        for digest in (self.exe_sha256, self.neighbors_sha256, self.frame_sha256):
            _require(type(digest) is str and re.fullmatch("[a-f0-9]{64}", digest) is not None)
        _check_bounds(self.bounds)
        _check_bounds(self.control_bounds)
        left, top, right, bottom = self.bounds
        x1, y1, x2, y2 = self.control_bounds
        _require(left <= x1 < x2 <= right and top <= y1 < y2 <= bottom)

    @property
    def center(self) -> tuple[int, int]:
        left, top, right, bottom = self.control_bounds
        return (left + right) // 2, (top + bottom) // 2


class ForegroundDriver(Protocol):
    """Trusted owner-thread port for one bound test field. No default host backend.

    Implementations must stop on takeover, including during literal input, and
    notify ForegroundFill.stop. Do not interpret text as keys or use a clipboard.
    """

    def read(self) -> ForegroundState: ...
    def focus_at(self, x: int, y: int, *, stopped: threading.Event) -> None: ...
    def type_literal(self, value: str, *, stopped: threading.Event) -> None: ...


class ForegroundFill:
    """Bind one approved local value to one empty test edit. One attempt only."""

    def __init__(self, driver: ForegroundDriver, preview: ForegroundState, approved_text: str,
                 *, dedicated: bool = False):
        _require(dedicated is True and type(preview) is ForegroundState)
        preview.check()
        _require(preview.value == "" and type(approved_text) is str
                 and 0 < len(approved_text) <= 1024 and approved_text.isprintable())
        self._driver = driver
        self._preview = preview
        self._text = approved_text
        self._owner = threading.current_thread()
        self._stopped = threading.Event()
        self._used = False
        self._attempt = uuid4().hex

    def binding(self) -> str:
        """The Guardian authorizes this exact preview and value via Action.authorize."""
        return intent.digest(["cua.fill", self._attempt, asdict(self._preview), self._text])

    def stop(self) -> None:
        self._stopped.set()

    def _live(self):
        _require(threading.current_thread() is self._owner and not self._stopped.is_set())
        self._preview.check()

    def _read(self, expected: ForegroundState) -> ForegroundState:
        self._live()
        current = self._driver.read()
        _require(type(current) is ForegroundState)
        current.check()
        # A focus change must not authorize an unexpected redraw elsewhere.
        _require(current.observed_at >= expected.observed_at
                 and current == replace(expected, observed_at=current.observed_at))
        self._live()
        return current

    async def run(self, gate: WriteGate) -> dict:
        self._live()
        _require(not self._used)
        self._used = True
        try:
            _require(isinstance(gate, WriteGate) and not gate.started and gate.action.phase == "AUTHORIZED")
            _require(gate.action.scope == intent.digest([gate.action.kind, self.binding()]))
            preview = self._preview
            window = _window(preview.pid, preview.hwnd, preview.bounds)
            target = {"pid": window.pid, "window_id": window.window_id}
            x, y = preview.center
            click = _Step(window, self, gate, preview, "click")
            await _invoke(click, "click", dict(target, x=x - window.x, y=y - window.y))
            _require(click.done)
            focused = self._read(replace(preview, focus_id=preview.control_id))
            literal = _Step(window, self, gate, focused, "type_text")
            await _invoke(literal, "type_text", dict(target, text=self._text))
            _require(literal.done)
            self._read(replace(focused, value=self._text))
            return {"source": "openjiuwen.cua", "tools": ["click", "type_text"], "readback": True}
        except Exception:
            raise CuaRefused("cua_input_unverified") from None
        finally:
            self.stop()  # Also disarm worker callbacks after cancellation.


class _Step(_Snapshot):
    """The SDK runs in asyncio.to_thread. Only immutable geometry lives there."""

    def __init__(self, window: WindowInfo, fill: ForegroundFill, gate: WriteGate,
                 expected: ForegroundState, tool: str):
        super().__init__(window)
        self.loop = asyncio.get_running_loop()
        self.fill, self.gate, self.expected, self.tool = fill, gate, expected, tool
        self.activated = self.done = False

    def _on_owner(self, name: str, *args) -> None:
        _require(threading.current_thread() is not self.fill._owner)
        pending = asyncio.run_coroutine_threadsafe(self._apply(name, args), self.loop)
        try:
            pending.result(timeout=5)
        except Exception:
            self.fill.stop()
            pending.cancel()
            raise CuaRefused("cua_step_refused") from None

    async def _apply(self, name: str, args: tuple) -> None:
        self.fill._read(self.expected)
        if name == "activate":
            # Verify existing foreground ownership. Never raise a background window.
            _require(args == (self.expected.hwnd,) and not self.activated)
            self.activated = True
            return
        _require(self.activated and not self.done and self.tool == name)
        if name == "click":
            _require(args == (*self.expected.center, "left", 1))
        else:
            _require(name == "type_text" and args == (self.fill._text,))
        self.gate()
        _require(self.gate.started and self.gate.action.phase == "SENDING"
                 and self.gate.action.scope == intent.digest([self.gate.action.kind, self.fill.binding()]))
        self.fill._read(self.expected)  # Policy and durable consumption can take time.
        if name == "click":
            self.fill._driver.focus_at(*self.expected.center, stopped=self.fill._stopped)
        else:
            self.fill._driver.type_literal(self.fill._text, stopped=self.fill._stopped)
        self.done = True

    def activate(self, window_id: int) -> bool:
        self._on_owner("activate", window_id)
        return True

    def click(self, x: int, y: int, button: str, count: int) -> None:
        self._on_owner("click", x, y, button, count)

    def type_text(self, text: str) -> None:
        self._on_owner("type_text", text)
