"""Old Python runner and Canvas candidates cannot publish or bypass the write gate."""
import io

from PIL import Image
import pytest

from test_desktop_adapter import (_MockDesktopBackend, DesktopTaskRunner, load_desktop_profile,
                                  Tier2MultimodalHealer)
from test_desktop_hold import agent as agent, desktop


@pytest.mark.parametrize("drift", [True, False])
async def test_unbound_template_preview_never_writes(tmp_path, drift):
    profile = load_desktop_profile("legacy-desktop-engineering")
    backend = _MockDesktopBackend(drifted=drift)
    skills = tmp_path / "skills"
    active = skills / ("desktop-" + profile.profile_id) / "compiled_desktop_skill.json"
    active.parent.mkdir(parents=True)
    original = b'{"controls":{},"version":"1.0.0"}'
    active.write_bytes(original)
    for _ in range(2):
        runner = DesktopTaskRunner(backend, skills_root=skills, healer=Tier2MultimodalHealer(
            llm_base_url="", llm_api_key="", vlm_base_url="", vlm_api_key=""))
        out = await runner.execute_task(profile, dict(sim_id="SYN-0001", module_name="Radar",
                                                      carrier_freq_mhz="2400.0", snr_db="12.0"))
        assert not backend.clicks and not backend.texts
        assert out.status == "REVIEW_REQUIRED" and not out.evidence["attempted"]
        assert active.read_bytes() == original
        assert not runner.audit_ledger.list_bundles()


@pytest.mark.parametrize("change", [False, True])
async def test_canvas_trial_cannot_change_active_skill_or_submit_changed_control(agent, monkeypatch, change):
    win = agent.backend
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    active = agent.skills_root / "desktop-auto-demo" / "compiled_auto_workflow.json"
    active.parent.mkdir(parents=True)
    original = b'{"profile_id":"demo","canvas_bbox":[0.1,0.2,0.3,0.4]}'
    active.write_bytes(original)
    apply = win.set_control_text

    def edit(*args):
        apply(*args)
        if change:
            buf = io.BytesIO()
            Image.new("RGB", (320, 200), "red").save(buf, "PNG")
            win.image = buf.getvalue()

    monkeypatch.setattr(win, "set_control_text", edit)
    for _ in range(2):
        result = await agent.auto_run(title_regex="Demo", profile_id="demo", goal="Submit", params={"Vendor": "new"})
        assert not result.compiled_zero_token
        assert active.read_bytes() == original
        assert win.saved == ([] if change else [("click", "new")])
    assert result.status == "UNVERIFIED"


async def test_auto_run_must_not_replace_registered_profile(agent, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    profile = tmp_path / "packages" / "twin_sandbox" / "profiles" / "desktop" / "demo.json"
    profile.parent.mkdir(parents=True)
    profile.write_bytes(b'{"profile_id":"demo","display_name":"Demo","window_title_regex":"Demo"}')
    before = profile.read_bytes()
    out = await agent.auto_run(title_regex="Demo", profile_id="demo", goal="Save", params={}, save_profile=True)
    assert out.status == "UNVERIFIED"
    assert profile.read_bytes() == before


async def test_registered_native_target_does_not_authorize_an_arbitrary_color_patch(agent, monkeypatch, tmp_path):
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    monkeypatch.setattr(agent.backend, "_get_process_name", lambda _: "demo.exe", raising=False)
    monkeypatch.setattr(agent, "_window_pid", lambda _: 7)
    profile = tmp_path / "desktop_profiles" / "demo.json"
    profile.parent.mkdir()
    profile.write_bytes(b'{"profile_id":"demo","display_name":"Demo","window_title_regex":"Demo","executable_name":"demo.exe"}')
    await agent.auto_run(title_regex="Demo", profile_id="demo", goal="Submit", params={"Vendor": "new"})
    assert not agent.backend.saved and agent.backend.vendor == "old"


@pytest.mark.parametrize("name,aid", [("Delete", "save"), ("Save", "delete")])
def test_uia_invoke_cannot_fall_back_to_different_action(monkeypatch, name, aid):
    from contextlib import nullcontext
    from types import SimpleNamespace as NS

    uia = desktop.desktop_uia
    calls = []
    target = NS(Name=name, AutomationId=aid, IsEnabled=True, ControlTypeName="ButtonControl",
                GetPattern=lambda *_: NS(Invoke=lambda: calls.append(name)))
    monkeypatch.setattr(uia, "is_uia_available", lambda: True)
    monkeypatch.setattr(uia, "auto", NS(UIAutomationInitializerInThread=nullcontext, ControlFromHandle=lambda _: object(),
                                        PatternId=NS(InvokePattern=1)))
    monkeypatch.setattr(uia, "_find_best_uia_control", lambda *a, **kw: target)
    assert not uia.uia_invoke_control(1, "Save", automation_id="save")[0]
    assert calls == []
