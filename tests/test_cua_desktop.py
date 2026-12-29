"""Only the SDK and local permit store are real. No desktop or model is needed."""

import asyncio
import threading
import time
from dataclasses import replace

import pytest

from packages.openjiuwen_legacy_mcp import cua_desktop as cua, operation_store
from packages.swarm_agents.runtime import Run, WriteGate


BOUNDS = (-500, 50, -100, 450)


@pytest.fixture
def calls(monkeypatch):
    sdk = pytest.importorskip("openjiuwen.harness.tools.cua.desktop_tools")
    invoke = sdk.CuaDesktopTool.invoke
    seen = []

    async def track(tool, inputs, **kwargs):
        seen.append((tool.card.name, inputs, tool._desktop.backend))
        return await invoke(tool, inputs, **kwargs)

    monkeypatch.setattr(sdk.CuaDesktopTool, "invoke", track)
    return seen


async def test_sdk_sees_one_anonymous_window_without_activation_or_input(calls):
    assert await cua.observe_bound_window(33, 44, BOUNDS) == {
        "source": "openjiuwen.cua", "tool": "list_windows", "scope": "bound_snapshot", "windows": 1,
    }
    [(name, inputs, backend)] = calls
    assert (name, inputs) == ("list_windows", {"pid": 33})
    [window] = backend.list_windows()
    assert (window.pid, window.window_id, window.title, window.app_name) == (33, 44, "", "")
    assert window.to_dict()["bounds"] == {"x": -500, "y": 50, "width": 400, "height": 400}
    assert not any(hasattr(backend, method) for method in
                   ("activate", "screenshot", "click", "type_text", "launch", "kill"))


@pytest.mark.parametrize("args", [
    (True, 2, BOUNDS), (0, 2, BOUNDS), (1, "2", BOUNDS), (1, 2, list(BOUNDS)),
    (1, 2, (0, 1, 20, 1)), (1, 2, (0, 1, True, 4)), (1, 2, (0, 1, 2**40, 4)),
])
async def test_invalid_snapshot_rejected(args):
    with pytest.raises(cua.CuaRefused):
        await cua.observe_bound_window(*args)


@pytest.mark.parametrize("reply", ["", "✅ OK\n{}", "✅ OK\n{\"windows\":[{\"pid\":1}]}", "private data"])
async def test_invalid_sdk_output_rejected_and_sanitized(monkeypatch, calls, reply):
    from openjiuwen.harness.tools.cua import desktop_tools as sdk

    async def unexpected(*args):
        return sdk.ToolOutput(success=True, data={"content": reply})

    monkeypatch.setattr(sdk.CuaDesktopTool, "invoke", unexpected)
    with pytest.raises(cua.CuaRefused) as failure:
        await cua.observe_bound_window(33, 44, BOUNDS)
    assert "private" not in str(failure.value)


class TestWindow:
    """A local test field that must be focused before literal text can reach it."""

    def read(self):
        assert threading.get_ident() == self.owner
        return replace(self.state, observed_at=time.monotonic())

    def focus_at(self, x, y, *, stopped):
        assert not stopped.is_set()
        assert threading.get_ident() == self.owner and self.gate.started
        self.effects.append(("focus", x, y))
        self.state = replace(self.state, focus_id=55)
        self.after_focus()

    def type_literal(self, value, *, stopped):
        assert not stopped.is_set()
        assert threading.get_ident() == self.owner and self.gate.started
        assert self.state.focus_id == 55 and self.state.value == ""
        self.effects.append(("literal", value))
        self.state = replace(self.state, value=value)
        self.after_input()

    def change(self, **kwargs):
        self.state = replace(self.state, **kwargs)


@pytest.fixture
def host():
    window = TestWindow()
    window.owner = threading.get_ident()
    window.state = cua.ForegroundState(
        session="test-1", exe_sha256="a"*64, process_created=42, pid=33, hwnd=44,
        bounds=BOUNDS, dpi=120, control_id=55, control_bounds=(-460, 80, -360, 102),
        focus_id=66, value="", neighbors_sha256="b"*64, frame_sha256="e"*64,
        ready=True, observed_at=time.monotonic(),
    )
    window.effects = []
    window.after_focus = window.after_input = lambda: None
    return window


def permit(path, host, fill, check=lambda: None):
    run = Run(path / "operations.db", "test")
    assert run.claim(("test", "desktop:test", "FILL", "synthetic"), "CREATE", "sample") is None
    run.current.authorize(fill.binding(), time.time() + 60)
    host.gate = WriteGate(run.current, check)
    return host.gate


async def test_sdk_click_then_type_with_real_gate_and_readback(calls, host, tmp_path):
    checks = []
    fill = cua.ForegroundFill(host, host.read(), "合成", dedicated=True)
    gate = permit(tmp_path, host, fill, lambda: checks.append(threading.get_ident()))
    assert await fill.run(gate) == {
        "source": "openjiuwen.cua", "tools": ["click", "type_text"], "readback": True,
    }
    assert [name for name, _, _ in calls] == ["click", "type_text"]
    assert calls[0][1] == {"pid": 33, "window_id": 44, "x": 90, "y": 41}
    assert calls[1][1] == {"pid": 33, "window_id": 44, "text": "合成"}
    assert host.effects == [("focus", -410, 91), ("literal", "合成")]
    assert checks == [host.owner, host.owner]
    with pytest.raises(cua.CuaRefused):
        await fill.run(gate)
    assert len(host.effects) == 2


@pytest.mark.parametrize("drift", [
    {"session": "other"}, {"process_created": 77}, {"exe_sha256": "f"*64}, {"pid": 17},
    {"hwnd": 90}, {"dpi": 96}, {"bounds": (-490, 50, -90, 450)}, {"value": "existing"},
    {"focus_id": 66}, {"control_id": 88}, {"neighbors_sha256": "f"*64}, {"ready": False},
    {"frame_sha256": "f"*64},
])
async def test_change_during_focus_blocks_text(calls, tmp_path, host, drift):
    fill = cua.ForegroundFill(host, host.read(), "合成", dedicated=True)
    host.after_focus = lambda: host.change(**drift)
    with pytest.raises(cua.CuaRefused):
        await fill.run(permit(tmp_path, host, fill))
    assert host.effects == [("focus", -410, 91)]


@pytest.mark.parametrize("when", ["before", "permit", "focus", "input_permit"])
async def test_takeover_latches_across_policy_checks(calls, tmp_path, host, when):
    fill = cua.ForegroundFill(host, host.read(), "合成", dedicated=True)
    if when == "before":
        fill.stop()
    if when == "focus":
        host.after_focus = fill.stop

    def policy():
        if when == ("input_permit" if host.effects else "permit"):
            fill.stop()

    gate = permit(tmp_path, host, fill, policy)
    for _ in range(2):
        with pytest.raises(cua.CuaRefused):
            await fill.run(gate)
    assert host.effects == ([] if when in {"before", "permit"} else [("focus", -410, 91)])


@pytest.mark.parametrize("drift", [{"neighbors_sha256": "f"*64}, {"value": "wrong"}, {"ready": False}])
async def test_uncertain_result_never_repeats(calls, tmp_path, host, drift):
    fill = cua.ForegroundFill(host, host.read(), "合成", dedicated=True)
    host.after_input = lambda: host.change(**drift)
    gate = permit(tmp_path, host, fill)
    for _ in range(2):
        with pytest.raises(cua.CuaRefused):
            await fill.run(gate)
    assert host.effects == [("focus", -410, 91), ("literal", "合成")]


@pytest.mark.parametrize(("value", "changes"), [
    ("\t", {}), ("a\rb", {}), ("", {}), ("a", {"observed_at": 0.0}),
    ("a", {"control_bounds": (-505, 80, -360, 102)}), ("a", {"ready": False}),
])
def test_unsafe_preview(host, value, changes):
    with pytest.raises(cua.CuaRefused):
        cua.ForegroundFill(host, replace(host.read(), **changes), value, dedicated=True)
    assert not host.effects


async def test_requires_opt_in_fresh_state_and_exact_permit(calls, host, tmp_path):
    preview = host.read()
    with pytest.raises(cua.CuaRefused):
        cua.ForegroundFill(host, preview, "a")
    fill = cua.ForegroundFill(host, preview, "a", dedicated=True)
    gate = permit(tmp_path, host, fill)
    with pytest.raises(cua.CuaRefused):
        await cua.ForegroundFill(host, preview, "b", dedicated=True).run(gate)
    with pytest.raises(cua.CuaRefused):
        await asyncio.to_thread(asyncio.run, fill.run(gate))
    # A new adapter cannot resume the old authorization, even with identical inputs.
    with pytest.raises(cua.CuaRefused):
        await cua.ForegroundFill(host, preview, "a", dedicated=True).run(gate)
    host.change(frame_sha256="f"*64)
    with pytest.raises(cua.CuaRefused):
        await fill.run(gate)
    assert not gate.started and not host.effects


async def test_revoked_before_focus(calls, host, tmp_path):
    fill = cua.ForegroundFill(host, host.read(), "合成", dedicated=True)
    gate = permit(tmp_path, host, fill)
    operation_store.revoke(gate.action.db, gate.action.key, gate.action_id)
    with pytest.raises(cua.CuaRefused):
        await fill.run(gate)
    assert not gate.started and not host.effects


async def test_stop_during_literal_ends_stream_without_last_character(calls, host, tmp_path):
    fill = cua.ForegroundFill(host, host.read(), "分步", dedicated=True)
    def interruptible(text, *, stopped=None):
        for char in text:
            if stopped is not None and stopped.is_set():
                return
            host.effects.append(("char",char))
            fill.stop()
    host.type_literal=interruptible
    with pytest.raises(cua.CuaRefused):
        await fill.run(permit(tmp_path, host, fill))
    assert host.effects==[("focus",-410,91),("char","分")]


async def test_changed_frame_during_second_policy_check(calls, host, tmp_path):
    fill = cua.ForegroundFill(host, host.read(), "合成", dedicated=True)

    def policy():
        if host.effects:
            host.change(frame_sha256="f"*64)

    with pytest.raises(cua.CuaRefused):
        await fill.run(permit(tmp_path, host, fill, policy))
    assert host.effects == [("focus", -410, 91)]


async def test_cancel_disarms_pending_sdk_worker(calls, host, tmp_path, monkeypatch):
    fill = cua.ForegroundFill(host, host.read(), "合成", dedicated=True)
    gate = permit(tmp_path, host, fill)
    loop = asyncio.get_running_loop()
    waiting, finished = asyncio.Event(), asyncio.Event()
    resume = threading.Event()
    original = cua._Step.click

    def delayed(self, *args):
        loop.call_soon_threadsafe(waiting.set)
        try:
            assert resume.wait(3)
            original(self, *args)
        finally:
            loop.call_soon_threadsafe(finished.set)

    monkeypatch.setattr(cua._Step, "click", delayed)
    job = asyncio.create_task(fill.run(gate))
    try:
        await asyncio.wait_for(waiting.wait(), timeout=3)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
    finally:
        resume.set()
    await asyncio.wait_for(finished.wait(), timeout=3)
    assert not gate.started and not host.effects
