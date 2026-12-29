"""Window lists, discovery and dispatch must agree about eligible instances."""
from types import SimpleNamespace as NS
import pytest

from packages.openjiuwen_legacy_mcp import desktop_target as target
from packages.openjiuwen_legacy_mcp.desktop_adapter import Win32DesktopBackend
from packages.openjiuwen_legacy_mcp.schemas import DesktopAppProfile


def fake_backend(monkeypatch):
    import ctypes
    monkeypatch.setattr(ctypes,"WINFUNCTYPE",lambda *a:lambda f:f,raising=False)
    sizes={31:(1,1),32:(800,600)}
    be=object.__new__(Win32DesktopBackend)
    be._user32=NS(EnumWindows=lambda cb,_:[cb(i,0) for i in sizes],IsWindowVisible=lambda h:True)
    be._get_text=lambda h:"Example * [Test]"
    be._window_rect=lambda h:(0,0,*sizes[h])
    be._get_class_name=lambda h:"Frame"
    be.window_process_id=lambda h:110
    be._get_process_name=lambda pid:"demo.exe"
    be._get_process_path=lambda pid:__file__
    be.window_usable=lambda h:True
    be._process_birth=lambda pid:137.
    return be,sizes


def test_helper_not_matched_and_multiple_real_windows_require_selection(monkeypatch):
    be,sizes=fake_backend(monkeypatch)
    assert be.find_window("Example")[0]==32
    chosen,=be.list_visible_windows()
    assert chosen["hwnd"]==32 and chosen["pid"]==110
    sizes[33]=(820,600)
    with pytest.raises(target.WindowRefused,match="多个"):
        be.find_window("Example")
    be.window_pin=chosen["window_pin"]
    assert be.find_window(chosen["suggested_regex"])[0]==32
    binding=be.binding_for(32)
    be.window_pin=""
    be.window_binding=binding
    lease=target.WindowLease.capture(be,"Example")
    lease.check()
    sizes[32]=(1,1)
    with pytest.raises(target.WindowRefused):
        lease.check()
    with pytest.raises(target.WindowRefused):
        be.find_window("Example")


def test_same_handle_recycled_or_wrong_title_never_falls_back(monkeypatch):
    be,sizes=fake_backend(monkeypatch)
    record,=be.list_visible_windows()
    be.window_pin=record["window_pin"]
    be._process_birth=lambda p:999.
    with pytest.raises(target.WindowRefused):
        be.find_window("Example")
    be._process_birth=lambda p:137.
    be._get_text=lambda h:"Example - different window"
    with pytest.raises(target.WindowRefused):
        be.find_window("Example")


def test_saved_unique_profile_allows_unique_reopened_image_only(monkeypatch):
    be,sizes=fake_backend(monkeypatch)
    old=be.binding_for(32)
    profile=DesktopAppProfile(profile_id="demo",display_name="Demo",window_title_regex="Example",
                              executable_name="demo.exe",window_binding=old)
    be.window_binding=profile.window_binding
    sizes[36]=sizes.pop(32)
    be._process_birth=lambda p:999.
    assert be.find_window("Example")[0]==36
    be._get_process_path=lambda pid:target.__file__
    with pytest.raises(target.WindowRefused):
        be.find_window("Example")


def test_claimed_binding_does_not_expand_a_manual_title_filter(monkeypatch):
    be,_=fake_backend(monkeypatch)
    be.window_pin=be.list_visible_windows()[0]["window_pin"]
    with pytest.raises((target.WindowRefused,LookupError)):
        be.find_window("^Other$")
    assert "window_binding" not in DesktopAppProfile(profile_id="x",display_name="x",window_title_regex="x").model_dump()


def test_hidden_original_does_not_allow_unrelated_process_takeover(monkeypatch):
    be,sizes=fake_backend(monkeypatch)
    be.window_binding=be.binding_for(32)
    sizes[32]=(1,1)
    sizes[36]=(800,600)
    be.window_process_id=lambda h:220 if h==36 else 110
    with pytest.raises(target.WindowRefused):
        be.find_window("Example")


def test_rediscover_keeps_user_policy(monkeypatch,tmp_path):
    from packages.twin_sandbox.profiles import register_desktop_profile
    from apps.ops_console.backend import api
    from apps.ops_console.backend.routers import desktop
    old=DesktopAppProfile(profile_id="normal",display_name="Old",window_title_regex="Demo",
                          executable_name="demo.exe",high_risk_actions=["Save"],
                          high_risk_threshold_field="Price",high_risk_threshold_value=12)
    register_desktop_profile(old,persist_dir=tmp_path)
    new=DesktopAppProfile(profile_id="normal",display_name="New",window_title_regex="Demo",executable_name="demo.exe")
    assert api.app
    desktop.retain_desktop_policy(tmp_path,new)
    assert new.high_risk_actions==["Save"] and new.high_risk_threshold_field=="Price" and new.high_risk_threshold_value==12
