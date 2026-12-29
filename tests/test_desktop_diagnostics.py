"""Local, synthetic targets exercise the production open, scan and cleanup paths."""
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
import re

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from apps.ops_console.backend.routers import nocode
from packages.openjiuwen_legacy_mcp import nocode_native as native
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.swarm_agents.nocode import Studio
from tests.test_nocode import Provider


PRIVATE = "private-document-7249"


@pytest.fixture
def surface(tmp_path, monkeypatch):
    """Only the Win32/UIA APIs and launcher are replaced. No HWNDs or pixels exist."""
    state = SimpleNamespace(scenario="", opens=0, closes=0, writes=0, paints=0, clock=0.0)
    real_windows = native._Windows
    monkeypatch.setattr(native, "monotonic", lambda: state.clock)
    monkeypatch.setattr(native, "sleep", lambda delta: setattr(state, "clock", state.clock + delta))

    @contextmanager
    def launch():
        state.opens += 1
        try:
            yield 42, 421
        finally:
            state.closes += 1

    def create_windows(pid, handle):
        windows = object.__new__(real_windows)
        windows.pid, windows.handle, windows._starting = pid, handle, True
        windows.proc = SimpleNamespace(GetProcessId=lambda h: pid,
            GetProcessTimes=lambda h: {"CreationTime": 1}, GetWindowThreadProcessId=lambda h: (0, pid))
        windows.event = SimpleNamespace(WaitForSingleObject=lambda h, t: 0 if state.scenario == "exit" else 258,
                                        WaitForInputIdle=lambda h, t: 258 if state.scenario == "slow" else 0)

        def enum(visit, arg):
            if state.scenario in {"slow", "no_root"}:
                return
            visit(1, arg)
            if state.scenario in {"duplicate", "modal"}:
                visit(2, arg)

        windows.gui = SimpleNamespace(EnumWindows=enum, IsWindowVisible=lambda h: True, IsIconic=lambda h: False,
            GetWindow=lambda h, flag: int(state.scenario == "modal" and h == 2),
            IsWindowEnabled=lambda h: state.scenario != "modal" or h == 2,
            GetClassName=lambda h: "#32770" if h == 2 and state.scenario == "modal" else "Frame",
            GetWindowText=lambda h: PRIVATE, GetWindowRect=lambda h: (0, 0, 300, 200),
            EnumChildWindows=lambda *args: None)

        def control_from_handle(h):
            if state.scenario == "uia":
                raise TimeoutError(PRIVATE)
            if state.scenario == "uia_com":
                error = OSError(PRIVATE)
                error.hresult = -2146233083  # UIA_E_TIMEOUT, as returned by COM.
                raise error
            return SimpleNamespace(NativeWindowHandle=h, ProcessId=pid, AutomationId="")

        windows.auto = SimpleNamespace(UIAutomationInitializerInThread=nullcontext, ControlFromHandle=control_from_handle)
        windows._drafts = {}
        def scope(w):
            raise ValueError("native_sensitive")
        def paint(*args):
            state.paints += 1
        def write(*args):
            state.writes += 1
        windows.capture_scope, windows.paint, windows.act = scope, paint, write
        windows.identity()
        return windows

    monkeypatch.setattr(native, "_Windows", create_windows)
    provider = Provider()
    provider.create = lambda app, path: native.NativeDriver(launch)
    api = SimpleNamespace(require_console_auth=lambda: None, _is_public_demo_mode=lambda: False,
                          _is_local_desktop_mode=lambda: False)
    with nocode.Owner(lambda: Studio(tmp_path, provider, AuditLedger(tmp_path / "audit.json"), lambda: 0)) as owner:
        app = FastAPI()
        app.include_router(nocode.create_router(api, owner))
        with TestClient(app) as client:
            state.send = lambda **kw: client.post("/api/nocode/command", json=kw)
            yield state
    assert state.writes == state.paints == 0


def check(payload, mode, stage, reason):
    assert payload["mode"] == mode
    assert payload["stage"] == stage
    assert payload["reason"] == reason
    assert payload["next_step"].strip()
    assert re.fullmatch(r"[0-9a-f]{16}", payload["correlation_id"])
    assert PRIVATE not in str(payload)
    return payload["evidence"]


@pytest.mark.parametrize("scenario,stage,reason,expected", [
    ("slow", "window", "WINDOW_WAIT_TIMEOUT", {"input_idle_timeout": True, "visible_roots": 0}),
    ("no_root", "window", "NO_MAIN_WINDOW", {"input_idle_timeout": False, "visible_roots": 0}),
    ("exit", "process", "PROCESS_EXITED", {"process_created": True, "process_alive": False}),
    ("duplicate", "window", "WINDOW_AMBIGUOUS", {"visible_roots": 2, "owned_windows": 0}),
    ("modal", "window", "WINDOW_BLOCKED", {"disabled_roots": 1, "owned_windows": 1}),
    ("uia", "controls", "UIA_TIMEOUT", {"win32_controls": 0, "uia_available": False}),
    ("uia_com", "controls", "UIA_TIMEOUT", {"win32_controls": 0, "uia_available": False}),
])
def test_native_open_fails_once_before_cleanup(surface, scenario, stage, reason, expected):
    surface.scenario = scenario
    response = surface.send(action="open", app="f" * 64, confirmed=True)
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["error_code"] == "REVIEW_REQUIRED"
    diagnostic = detail["diagnostic"]
    assert diagnostic["action_dispatched"] is False
    evidence = check(diagnostic, "A", stage, reason)
    assert expected.items() <= evidence.items()
    assert (surface.opens, surface.closes) == (1, 1)
    # An unrelated 409 must never inherit evidence from the last request.
    other = surface.send(action="scan", rev="unknown")
    assert "diagnostic" not in other.json()["detail"]


def test_denied_frame_reaches_assist_without_pixels_or_new_launch(surface):
    opened = surface.send(action="open", app="f" * 64, confirmed=True)
    revision = opened.json()["state"]["rev"]
    response = surface.send(action="assist", mode="locate", rev=revision, confirmed=True)
    assist = response.json()["assist"]
    assert assist["source"] == "unavailable" and not assist["image"] and not assist["modelCalled"]
    check(assist["diagnostic"], "A", "image", "IMAGE_SCOPE_DENIED")
    assert surface.opens == 1 and surface.paints == 0


@pytest.mark.asyncio
async def test_attached_discovery_preserves_known_code_and_redacts_error(monkeypatch):
    from apps.ops_console.backend import api as api  # Initialize the router registry in application order.
    from apps.ops_console.backend.routers import desktop
    calls = []
    class Bound:
        def __init__(self, **kw):
            pass

        def auto_discover(self, *args, **kwargs):
            calls.append(args)
            raise desktop.desktop_target.WindowRefused("APP_STARTUP_BLOCKED", PRIVATE, (PRIVATE,))
    monkeypatch.setattr(desktop, "_api", lambda: SimpleNamespace(
        get_desktop_profiles_dir=lambda: None, SKILLS_ROOT=None, LEDGER=None))
    monkeypatch.setattr(desktop, "DesktopAutoAgent", Bound)
    with pytest.raises(HTTPException) as err:
        await desktop.discover_desktop_app_api(desktop.DesktopDiscoverRequest(title_regex=PRIVATE))
    assert err.value.status_code == 409 and err.value.detail["error_code"] == "APP_STARTUP_BLOCKED"
    assert PRIVATE not in str(err.value.detail)
    check(err.value.detail["diagnostic"], "B", "window", "STARTUP_BLOCKED")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_unknown_lookup_does_not_prove_a_missing_window(monkeypatch):
    from apps.ops_console.backend import api as api  # Initialize the router registry in application order.
    from apps.ops_console.backend.routers import desktop
    def failed(*args, **kwargs):
        raise KeyError(PRIVATE)
    monkeypatch.setattr(desktop, "capture_desktop_window_preview", failed)
    with pytest.raises(HTTPException) as err:
        await desktop.snapshot_desktop_window_api(desktop.DesktopSnapshotRequest(title_regex=PRIVATE))
    assert err.value.status_code == 404 and err.value.detail["error_code"] == "WINDOW_NOT_FOUND"
    assert "diagnostic" not in err.value.detail and PRIVATE not in str(err.value.detail)


@pytest.mark.asyncio
@pytest.mark.parametrize("enhancement_requested", [True, False])
@pytest.mark.parametrize("drift", [True, False])
async def test_b_discovery_stops_before_enhancement_when_requested_frame_fails(monkeypatch, enhancement_requested, drift):
    from apps.ops_console.backend import api as api
    from apps.ops_console.backend.routers import desktop
    calls = []
    class Bound:
        def __init__(self, **kw):
            self.backend = object.__new__(desktop.Win32DesktopBackend)

        def auto_discover(self, *args, **kwargs):
            calls.append("discover")
            return SimpleNamespace(profile_id="example", model_dump=lambda: {}, menu_commands={},
                                   ai_enhancement={}, disabled_controls_skipped=0), 0, 1

    def denied(*args, **kwargs):
        calls.append("preview")
        if drift:
            return dict(hwnd=2, window_rect=[0, 0, 20, 20], screenshot_b64=PRIVATE)
        raise RuntimeError("Target window is minimized; restore it before capturing.")

    async def enhance(*args, **kwargs):
        calls.append("model")
        pytest.fail("Model must not run after requested capture fails")

    monkeypatch.setattr(desktop, "_api", lambda: SimpleNamespace(
        get_desktop_profiles_dir=lambda: None, SKILLS_ROOT=None, LEDGER=None,
        RUNTIME_DIR=None, get_profile_vault=lambda: None))
    monkeypatch.setattr(desktop, "DesktopAutoAgent", Bound)
    monkeypatch.setattr(desktop, "preview_target", lambda *args: (
        SimpleNamespace(check=lambda: None, hwnd=1), (0, 0, 20, 20)))
    monkeypatch.setattr(desktop, "capture_desktop_window_preview", denied)
    monkeypatch.setattr(desktop, "enhance_desktop_profile_with_vlm", enhance)
    monkeypatch.setattr(desktop, "generate_desktop_mcp_tool_schema", lambda profile: {})
    monkeypatch.setattr(desktop, "ensure_windows_dpi_awareness", lambda: 1)
    req = desktop.DesktopDiscoverRequest(title_regex=PRIVATE, enable_ai_enhance=enhancement_requested)
    if enhancement_requested:
        with pytest.raises(HTTPException) as err:
            await desktop.discover_desktop_app_api(req)
        expected = (502, "DESKTOP_SNAPSHOT_ERROR") if drift else (422, "WINDOW_MINIMIZED")
        assert (err.value.status_code, err.value.detail["error_code"]) == expected
        diagnostic = err.value.detail["diagnostic"]
    else:
        result = await desktop.discover_desktop_app_api(req)
        assert result["status"] == "DISCOVERED" and not result["screenshot_b64"]
        diagnostic = result["preview_diagnostic"]
    check(diagnostic, "B", "window" if drift else "image", "WINDOW_CHANGED" if drift else "IMAGE_SCOPE_DENIED")
    assert calls == ["discover", "preview"]


def test_launcher_reports_only_verified_program_digest_on_admission_failure(tmp_path, monkeypatch):
    from hashlib import sha256
    windows = pytest.importorskip("packages.openjiuwen_legacy_mcp.nocode_windows")
    from packages.openjiuwen_legacy_mcp.desktop_diagnostics import Observation
    exe = tmp_path / (PRIVATE + ".exe")
    exe.write_bytes(b"synthetic nonexecutable fixture")
    version = sha256(exe.read_bytes()).hexdigest()
    calls = []
    def reject(*args):
        calls.append(True)
        return 1
    monkeypatch.setattr(windows, "envlib", SimpleNamespace(CreateAppContainerProfile=reject))
    def attempt():
        with windows.launch(tmp_path, "test", "BeeStudio_" + "f" * 32, exe, version):
            pytest.fail("Program must not be created")
    obs = Observation()
    with pytest.raises(OSError):
        obs.run(attempt)
    assert check(obs.payload("A", open_only=True), "A", "admission", "ADMISSION_FAILED") == {
        "program_version_sha256": version}
    assert calls == [True]


def test_same_title_is_refused_before_capture():
    from packages.openjiuwen_legacy_mcp import desktop_adapter as adapter, desktop_target
    backend = object.__new__(adapter.Win32DesktopBackend)
    backend.matching_windows = lambda _: [(1, PRIVATE, (0, 0, 30, 30)), (2, PRIVATE, (0, 0, 30, 30))]
    with pytest.raises(desktop_target.WindowRefused) as failure:
        backend.find_window(PRIVATE)
    assert failure.value.status == "WINDOW_AMBIGUOUS"


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["open", "vision_frame"])
async def test_owner_preserves_observed_failure_in_blocked_open_and_frame(action):
    from packages.openjiuwen_legacy_mcp.desktop_diagnostics import stopped
    def run():
        stopped("IMAGE_SCOPE_DENIED")
        if action == "open":
            return {"state": {"stage": "blocked", "note": "PENDING"}}
        raise ValueError("POLICY")
    with nocode.Owner(lambda: SimpleNamespace(close=lambda: None)) as owner:
        if action == "open":
            result = await owner.call(run, observation_action=action)
            diagnostic = result["state"]["diagnostic"]
        else:
            with pytest.raises(HTTPException) as err:
                await owner.call(run, observation_action=action)
            diagnostic = err.value.detail["diagnostic"]
    check(diagnostic, "A", "image", "IMAGE_SCOPE_DENIED")


def test_returned_timeout_after_root_lookup(monkeypatch):
    from packages.openjiuwen_legacy_mcp.desktop_diagnostics import Observation
    driver = object.__new__(native.NativeDriver)
    driver._window = lambda: SimpleNamespace(owner=0)
    def failed(*args):
        raise TimeoutError(PRIVATE)
    driver._ui = SimpleNamespace(inspect=failed)
    obs = Observation()
    with pytest.raises(TimeoutError):
        obs.run(driver._observe, True)
    check(obs.payload("A"), "A", "controls", "UIA_TIMEOUT")


def test_native_pixels_require_success_stability_and_nonblank(monkeypatch):
    from packages.openjiuwen_legacy_mcp import desktop_adapter as adapter, desktop_target
    backend = object.__new__(adapter.Win32DesktopBackend)
    backend._window_rect = lambda hwnd: (0, 0, 4, 4)
    backend.window_process_id = lambda hwnd: 9
    backend.window_usable = lambda hwnd: True
    backend._window_and_monitor_dpi = lambda hwnd: (96, 96)
    backend._user32 = SimpleNamespace(IsIconic=lambda *_: False, GetWindowDC=lambda *_: 1,
                                      PrintWindow=lambda *_: 1, ReleaseDC=lambda *_: 1)
    backend._gdi32 = SimpleNamespace(CreateCompatibleDC=lambda *_: 2, CreateCompatibleBitmap=lambda *_: 3,
        SelectObject=lambda *_: 4, DeleteDC=lambda *_: 1, DeleteObject=lambda *_: 1, GetDIBits=lambda *_: 0)
    for rows, reason in [(0, "IMAGE_CAPTURE_FAILED"), (4, "IMAGE_BLANK")]:
        backend._gdi32.GetDIBits = lambda *_, value=rows: value
        with pytest.raises(desktop_target.WindowRefused) as err:
            backend.capture_window_png(12)
        assert err.value.status == reason


def test_profile_discovery_does_not_capture_unused_ocr(monkeypatch):
    from packages.openjiuwen_legacy_mcp import desktop_auto_agent as auto
    calls = []
    agent = object.__new__(auto.DesktopAutoAgent)
    agent.backend = SimpleNamespace(find_window=lambda _: (1, PRIVATE, (0, 0, 10, 10)),
                                    capture_window_png=lambda *_: calls.append("capture"))
    monkeypatch.setattr(auto, "inspect_desktop_window_to_profile", lambda *a, **kw:
                        SimpleNamespace(controls=[], disabled_controls_skipped=0))
    agent.auto_discover(PRIVATE)
    assert calls == []


def test_b_uia_descendant_timeout_discards_partial_controls(monkeypatch, caplog):
    from packages.openjiuwen_legacy_mcp import desktop_target, desktop_uia as uia
    class Root:
        ControlTypeName = "WindowControl"
        AutomationId = ""
        def GetChildren(self):
            raise TimeoutError(PRIVATE)
    monkeypatch.setattr(uia, "is_uia_available", lambda: True)
    monkeypatch.setattr(uia, "auto", SimpleNamespace(UIAutomationInitializerInThread=nullcontext,
                                                    ControlFromHandle=lambda _: Root()))
    with pytest.raises(desktop_target.WindowRefused) as failure:
        uia.inspect_uia_controls(12345, (0, 0, 80, 80))
    assert failure.value.status == "UIA_TIMEOUT"
    assert PRIVATE not in caplog.text


def test_native_frame_refuses_same_handle_rebound_to_other_pid():
    from packages.openjiuwen_legacy_mcp import desktop_adapter as adapter, desktop_target
    import ctypes
    backend = object.__new__(adapter.Win32DesktopBackend)
    pids = iter([9, 10])
    backend.window_process_id = lambda hwnd: next(pids)
    backend.window_usable = lambda hwnd: True
    backend._window_rect = lambda hwnd: (0, 0, 4, 4)
    backend._window_and_monitor_dpi = lambda hwnd: (96, 96)
    backend._user32 = SimpleNamespace(IsIconic=lambda *_: False, GetWindowDC=lambda *_: 1,
                                      PrintWindow=lambda *_: 1, ReleaseDC=lambda *_: 1)
    def read(dc, bitmap, start, height, raw, info, flags):
        ctypes.memset(raw, 0, 64)
        raw[0] = b"x"
        return height
    backend._gdi32 = SimpleNamespace(CreateCompatibleDC=lambda *_: 2, CreateCompatibleBitmap=lambda *_: 3,
        SelectObject=lambda *_: 4, DeleteDC=lambda *_: 1, DeleteObject=lambda *_: 1, GetDIBits=read)
    with pytest.raises(desktop_target.WindowRefused) as failure:
        backend.capture_window_png(12)
    assert failure.value.status == "WINDOW_CHANGED"


@pytest.mark.asyncio
@pytest.mark.parametrize("profile_id,derived,lab", [("invalid?name", "valid", False), ("", "bad?derived", False),
                                                    ("", "valid", True)])
async def test_discovery_validates_names_and_lab_only_observes_structure(monkeypatch, tmp_path, profile_id, derived, lab):
    from apps.ops_console.backend import api as api
    from apps.ops_console.backend.routers import desktop
    calls = []
    profile = SimpleNamespace(profile_id=derived, menu_commands={}, model_dump=lambda: {},
                              ai_enhancement={}, disabled_controls_skipped=0)
    class Agent:
        def __init__(self, **kwargs):
            pass
        def auto_discover(self, *args, **kwargs):
            calls.append("structured")
            return profile, 0, 0
    def unexpected(*args, **kwargs):
        pytest.fail("No preview, cache or VLM call should occur")
    monkeypatch.setenv("BEEBRIDGE_WINDOWS_VISION", "1" if lab else "0")
    monkeypatch.setattr(desktop, "_api", lambda: SimpleNamespace(get_desktop_profiles_dir=lambda: tmp_path,
        SKILLS_ROOT=None, LEDGER=None, EVENT_BUS=SimpleNamespace(set_profile_screenshots=unexpected)))
    monkeypatch.setattr(desktop, "DesktopAutoAgent", Agent)
    monkeypatch.setattr(desktop, "generate_desktop_mcp_tool_schema", lambda p: {})
    monkeypatch.setattr(desktop, "ensure_windows_dpi_awareness", lambda: 1.0)
    monkeypatch.setattr(desktop, "capture_desktop_window_preview", unexpected)
    monkeypatch.setattr(desktop, "enhance_desktop_profile_with_vlm", unexpected)
    request = desktop.DesktopDiscoverRequest(title_regex="example", profile_id=profile_id)
    if lab:
        result = await desktop.discover_desktop_app_api(request)
        assert result["status"] == "DISCOVERED" and not result["screenshot_b64"]
        assert calls == ["structured"]
    else:
        with pytest.raises(HTTPException) as err:
            await desktop.discover_desktop_app_api(request)
        assert err.value.status_code == 422 and calls == ([] if profile_id else ["structured"])


def test_failed_profile_persistence_does_not_publish_cache(tmp_path, monkeypatch):
    from packages.twin_sandbox import profiles
    cache = {}
    monkeypatch.setattr(profiles, "_DESKTOP_CACHE", cache)
    profile = profiles.load_desktop_profile("legacy-desktop-engineering").model_copy(update={"profile_id":"valid-copy"})
    destination = tmp_path / "already-file"
    destination.write_text("existing")
    with pytest.raises(OSError):
        profiles.register_desktop_profile(profile, persist_dir=destination)
    assert profile.profile_id not in cache


@pytest.mark.parametrize("role,klass", [("ToolBarControl", "toolbarwindow32"), ("ListControl", "listbox"),
                                        ("DataGridControl", "window")])
def test_child_provider_timeout_reaches_native_observer(monkeypatch, role, klass):
    from packages.openjiuwen_legacy_mcp.desktop_diagnostics import Observation
    be = object.__new__(native._Windows)
    be.pid, be._drafts = 33, {}
    node = SimpleNamespace(ProcessId=33, NativeWindowHandle=2, IsPassword=False, IsEnabled=True,
        IsOffscreen=False, ControlTypeName=role, AutomationId="example", Name="Example")
    be.gui = SimpleNamespace(GetParent=lambda h: 1, GetWindowRect=lambda h: (20, 20, 300, 60),
        GetClassName=lambda h: klass if h == 2 else "Frame", IsWindowEnabled=lambda h: True,
        GetWindowLong=lambda h, n: 0, GetDlgCtrlID=lambda h: 42)
    be.auto = SimpleNamespace(ControlFromHandle=lambda h: node)
    be._guard, be._owned = lambda *a: None, lambda h: True
    def timeout(*args, **kwargs):
        # Native grid inspection can now request a separate business-column
        # view. The mocked provider must still be reached with that keyword.
        assert set(kwargs)<= {"excluded"}
        raise TimeoutError(PRIVATE)
    be._toolbar = be._list = timeout
    monkeypatch.setattr(native, "_grid", timeout)
    root = native._Window(1, 0, True, "Frame", "Main")
    driver = object.__new__(native.NativeDriver)
    driver._window = lambda: root
    def inspect(*args):
        be._control(root, 2, (0, 0, 400, 240), "test", True, True)
        return [], []
    driver._ui = SimpleNamespace(inspect=inspect)
    obs = Observation()
    with pytest.raises(TimeoutError):
        obs.run(driver._observe, True)
    check(obs.payload("A"), "A", "controls", "UIA_TIMEOUT")


@pytest.mark.asyncio
async def test_lab_refuses_legacy_snapshot_before_pixels(monkeypatch):
    from apps.ops_console.backend import api as api
    from apps.ops_console.backend.routers import desktop
    monkeypatch.setenv("BEEBRIDGE_WINDOWS_VISION", "1")
    monkeypatch.setattr(desktop, "capture_desktop_window_preview", lambda *a, **kw: pytest.fail("raw preview"))
    with pytest.raises(HTTPException) as err:
        await desktop.snapshot_desktop_window_api(desktop.DesktopSnapshotRequest(title_regex="example"))
    assert err.value.status_code == 403 and err.value.detail["error_code"] == "FRAME_REVIEW_REQUIRED"


def test_valid_profile_is_persisted_before_cache(tmp_path, monkeypatch):
    from packages.twin_sandbox import profiles
    cache = {}
    source = profiles.load_desktop_profile("legacy-desktop-engineering")
    monkeypatch.setattr(profiles, "_DESKTOP_CACHE", cache)
    profile = source.model_copy(update={"profile_id": "Example-收货"})
    assert profiles.register_desktop_profile(profile, persist_dir=tmp_path) is profile
    assert cache == {profile.profile_id: profile}
    assert profiles.DesktopAppProfile.model_validate_json((tmp_path / "Example_收货.json").read_bytes()) == profile
    bad = source.model_copy(update={"profile_id": "CON"})
    with pytest.raises(ValueError):
        profiles.register_desktop_profile(bad, persist_dir=tmp_path)
    assert cache == {profile.profile_id: profile}


def test_profile_destination_must_resolve_to_requested_file(tmp_path, monkeypatch):
    from pathlib import Path
    from packages.twin_sandbox import profiles
    source = profiles.load_desktop_profile("legacy-desktop-engineering")
    profile = source.model_copy(update={"profile_id": "redirected"})
    cache = {}
    monkeypatch.setattr(profiles, "_DESKTOP_CACHE", cache)
    resolve = Path.resolve
    dest = tmp_path / "profiles" / "redirected.json"
    monkeypatch.setattr(Path, "resolve", lambda path, *a, **kw:
                        tmp_path / "other.json" if path == dest else resolve(path, *a, **kw))
    with pytest.raises(ValueError, match="destination"):
        profiles.register_desktop_profile(profile, persist_dir=dest.parent)
    assert not cache and not dest.exists() and not (tmp_path / "other.json").exists()


def test_fallback_lookup_does_not_register_a_different_legacy_profile(tmp_path,monkeypatch):
    from packages.twin_sandbox import profiles
    source=profiles.load_desktop_profile("legacy-desktop-engineering")
    cache={}
    monkeypatch.setattr(profiles,"_DESKTOP_CACHE",cache)
    for filename,ident in (("a","CON"),("b","scope-match")):
        (tmp_path/(filename+".json")).write_text(source.model_copy(update={"profile_id":ident}).model_dump_json(),encoding="utf8")
    assert profiles.load_desktop_profile("scope-match",extra_dir=tmp_path).profile_id=="scope-match"
    assert list(cache)==["scope-match"]
