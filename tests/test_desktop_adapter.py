"""Windows 原生遗留桌面软件适配器单元测试与实机 Win32 E2E 闭环验证。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Tuple

import pytest
from PIL import Image, ImageDraw

from packages.openjiuwen_legacy_mcp.desktop_adapter import (
    DesktopControlNode,
    DesktopDriftDetectedError,
    DesktopSnapshotTwin,
    DesktopTaskRunner,
    Win32DesktopBackend,
    inspect_desktop_window_to_profile,
)
from packages.openjiuwen_legacy_mcp.schemas import DesktopAppProfile
from packages.openjiuwen_legacy_mcp.tier2_multimodal import Tier2MultimodalHealer
from packages.twin_sandbox.profiles import list_desktop_profiles, load_desktop_profile

ROOT = Path(__file__).resolve().parents[1]


class _MockDesktopBackend:
    """跨平台离线测试桩，用于验证 0-外发快照孪生、SoM 标注与 3/3 边界门禁。"""

    def __init__(self, *, drifted: bool = False) -> None:
        self.drifted = drifted
        self.clicks: List[Tuple[float, float]] = []
        self.texts: List[Tuple[float, float, str]] = []
        self._png = self._render_mock_png()

    @staticmethod
    def _render_mock_png() -> bytes:
        import io

        img = Image.new("RGB", (720, 460), (236, 233, 216))
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, 720, 54], fill=(10, 36, 106))
        d.rectangle([28, 300, 276, 344], fill=(3, 105, 161))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def find_window(self, title_regex: str) -> Tuple[int, str, Tuple[int, int, int, int]]:
        return 1001, "SystemView Classic DSP Simulator", (0, 0, 720, 460)

    def capture_window_png(self, hwnd: int) -> Tuple[bytes, Tuple[int, int, int, int]]:
        return self._png, (0, 0, 720, 460)

    def inspect_controls(self, hwnd: int) -> List[DesktopControlNode]:
        nodes = [
            DesktopControlNode("11", "Edit", "", (0.35, 0.16, 0.45, 0.06)),
            DesktopControlNode("12", "Edit", "", (0.35, 0.25, 0.45, 0.06)),
            DesktopControlNode("13", "Edit", "", (0.35, 0.34, 0.45, 0.06)),
            DesktopControlNode("14", "Edit", "", (0.35, 0.43, 0.45, 0.06)),
        ]
        if not self.drifted:
            nodes.append(DesktopControlNode("15", "Button", "Run & Save Simulation", (0.04, 0.65, 0.34, 0.09)))
        return nodes

    def click_relative(self, hwnd: int, rx: float, ry: float) -> None:
        self.clicks.append((round(rx, 4), round(ry, 4)))

    def set_control_text(self, hwnd: int, rx: float, ry: float, value: str) -> None:
        self.texts.append((round(rx, 4), round(ry, 4), value))

    def read_control_text(self, hwnd: int, control_name: str, control_id: str = "") -> str:
        return "POSTED MOCK-SIM"


def test_desktop_profile_validation_and_templates() -> None:
    profiles = list_desktop_profiles()
    ids = {p.profile_id for p in profiles}
    assert {"legacy-desktop-engineering", "systemview-dsp-template"}.issubset(ids)

    sysview = load_desktop_profile("systemview-dsp-template")
    assert sysview.executable_name == "SysVu_32.exe"

    with pytest.raises(ValueError, match="forbidden shell"):
        DesktopAppProfile(
            profile_id="bad-exe",
            display_name="Bad",
            window_title_regex=".*",
            executable_name="calc.exe && rm -rf /",
        )

    with pytest.raises(ValueError, match="Invalid window_title_regex"):
        DesktopAppProfile(
            profile_id="bad-regex",
            display_name="Bad",
            window_title_regex="[unclosed(",
        )


@pytest.mark.asyncio
async def test_desktop_snapshot_twin_zero_outbound_and_hitl(tmp_path: Path) -> None:
    profile = load_desktop_profile("legacy-desktop-engineering")
    twin = DesktopSnapshotTwin()
    backend = _MockDesktopBackend(drifted=True)
    snap = twin.capture_frozen_twin(
        profile_id=profile.profile_id,
        window_title="Mock",
        window_rect=(0, 0, 720, 460),
        png_bytes=backend._png,
        controls=backend.inspect_controls(1001),
    )
    assert snap.outbound_desktop_actions == 0
    assert any(m["class_name"] == "CanvasCandidate" for m in snap.som_marks)

    ok_3, checks = twin.verify_patch_3_of_3(target_bbox=(0.04, 0.65, 0.34, 0.09))
    assert ok_3 and len(checks) == 3

    runner = DesktopTaskRunner(
        backend,
        skills_root=tmp_path / "skills",
        healer=Tier2MultimodalHealer(llm_base_url="", llm_api_key="", vlm_base_url="", vlm_api_key=""),
    )
    # High-risk parameter triggers HITL pause with zero clicks sent
    pending = await runner.execute_task(
        profile,
        {"sim_id": "HITL-1", "module_name": "Radar", "carrier_freq_mhz": "24000.0", "snr_db": "12.0"},
        approved=False,
    )
    assert pending.status == "PENDING_APPROVAL"
    assert len(backend.clicks) == 0

    # Normal approval heals via Snapshot Twin + JIT compiles, then repeat hits 0-Token Tier-1
    healed = await runner.execute_task(
        profile,
        {"sim_id": "SIM-H1", "module_name": "Radar", "carrier_freq_mhz": "24000.0", "snr_db": "12.0"},
        approved=True,
    )
    assert healed.status == "EXECUTED"
    assert healed.tier_used == "Tier2_Twin_Multimodal"
    assert healed.outbound_twin_actions == 0
    assert healed.verified_cases == 3
    assert len(backend.clicks) == 1
    assert runner.audit_ledger.verify_audit_chain()

    repeat = await runner.execute_task(
        profile,
        {"sim_id": "SIM-H2", "module_name": "QAM64", "carrier_freq_mhz": "2400.0", "snr_db": "20.0"},
    )
    assert repeat.status == "EXECUTED"
    assert repeat.tier_used == "Tier1_Compiled"
    assert repeat.token_used == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Live Win32 GUI test runs on Windows")
@pytest.mark.asyncio
async def test_desktop_live_native_win32_e2e(tmp_path: Path) -> None:
    profile = load_desktop_profile("legacy-desktop-engineering")
    ledger = tmp_path / "sim_ledger.jsonl"
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}

    def _spawn(drift: bool) -> subprocess.Popen[str]:
        cmd = [
            sys.executable,
            str(ROOT / "apps" / "legacy_desktop_tool" / "app.py"),
            "--ledger-path",
            str(ledger),
            "--geometry",
            "720x460+60+60",
        ]
        if drift:
            cmd.append("--chaos-drift")
        return subprocess.Popen(cmd, cwd=str(ROOT), env=env)

    backend = Win32DesktopBackend(action_delay_s=0.06)

    # Phase 1: Classic Win32 UI -> Tier-1 0-Token execution + desktop-init inspection
    proc1 = _spawn(drift=False)
    try:
        deadline = time.time() + 12.0
        while time.time() < deadline:
            try:
                backend.find_window(profile.window_title_regex)
                break
            except LookupError:
                time.sleep(0.2)
        else:
            pytest.fail("LegacySim Studio 2004 baseline window did not appear")
        time.sleep(0.35)

        inspected = inspect_desktop_window_to_profile(profile.window_title_regex, profile_id="auto-desk", backend=backend)
        assert len(inspected.controls) >= 4

        runner = DesktopTaskRunner(
            backend,
            skills_root=tmp_path / "skills",
            healer=Tier2MultimodalHealer(llm_base_url="", llm_api_key="", vlm_base_url="", vlm_api_key=""),
        )
        res1 = await runner.execute_task(
            profile,
            {"sim_id": "DESK-WIN-01", "module_name": "BPSK_Link", "carrier_freq_mhz": "915.0", "snr_db": "14.5"},
        )
        assert res1.status == "EXECUTED"
        assert res1.tier_used == "Tier1_Compiled"
        assert res1.token_used == 0
        time.sleep(0.2)
    finally:
        proc1.terminate()
        proc1.wait(timeout=5)

    # Phase 2: D01/D02 GDI Canvas UI Drift -> Safe Halt (0 blind clicks) -> Snapshot Shadow Twin heal -> JIT 0-Token repeat
    proc2 = _spawn(drift=True)
    try:
        deadline = time.time() + 12.0
        while time.time() < deadline:
            try:
                backend.find_window(profile.window_title_regex)
                break
            except LookupError:
                time.sleep(0.2)
        else:
            pytest.fail("LegacySim Studio 2004 drifted window did not appear")
        time.sleep(0.35)

        runner2 = DesktopTaskRunner(
            backend,
            skills_root=tmp_path / "skills_drift",
            healer=Tier2MultimodalHealer(llm_base_url="", llm_api_key="", vlm_base_url="", vlm_api_key=""),
        )
        with pytest.raises(DesktopDriftDetectedError):
            await runner2.execute_task(
                profile,
                {"sim_id": "DESK-ABORT", "module_name": "OFDM", "carrier_freq_mhz": "5800.0", "snr_db": "21.0"},
                allow_twin_heal=False,
            )

        healed = await runner2.execute_task(
            profile,
            {"sim_id": "DESK-WIN-02", "module_name": "OFDM_64", "carrier_freq_mhz": "5800.0", "snr_db": "21.0"},
            allow_twin_heal=True,
        )
        assert healed.status == "EXECUTED"
        assert healed.tier_used == "Tier2_Twin_Multimodal"
        assert healed.outbound_twin_actions == 0
        assert healed.verified_cases == 3

        repeat = await runner2.execute_task(
            profile,
            {"sim_id": "DESK-WIN-03", "module_name": "QAM256", "carrier_freq_mhz": "3500.0", "snr_db": "28.0"},
        )
        assert repeat.status == "EXECUTED"
        assert repeat.tier_used == "Tier1_Compiled"
        assert repeat.token_used == 0
        time.sleep(0.25)
    finally:
        proc2.terminate()
        proc2.wait(timeout=5)

    rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
    sim_ids = [r["sim_id"] for r in rows]
    assert "DESK-ABORT" not in sim_ids
    assert {"DESK-WIN-01", "DESK-WIN-02", "DESK-WIN-03"}.issubset(set(sim_ids))


@pytest.mark.asyncio
async def test_systemview_controller_cli_and_mcp_registration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from packages.openjiuwen_legacy_mcp.cli import build_parser
    from packages.openjiuwen_legacy_mcp.mcp_server import create_official_mcp_server
    from packages.openjiuwen_legacy_mcp.systemview_controller import SystemViewController

    parser = build_parser()
    args_run = parser.parse_args(["systemview-run", "--sample-rate", "120", "--amplitude", "2.0"])
    assert args_run.command == "systemview-run"
    assert args_run.sample_rate == "120"

    args_build = parser.parse_args(["systemview-build", "--frequency", "60", "--keep-open"])
    assert args_build.command == "systemview-build"
    assert args_build.frequency == "60"
    assert args_build.keep_open is True

    ctrl = SystemViewController(skills_root=tmp_path / "skills")
    monkeypatch.setattr(ctrl._user32, "GetCursorPos", lambda _pt: 0)
    monkeypatch.setattr(ctrl._user32, "GetForegroundWindow", lambda: 0)
    build_res = ctrl.build_circuit_interactive(out_dir=tmp_path / "out")
    assert build_res["status"] == "REQUIRES_INTERACTIVE_DESKTOP"
    assert "systemview-build" in build_res["command"]

    mcp = create_official_mcp_server()
    tools = await mcp.list_tools()
    tool_names = {t.name for t in tools}
    assert {
        "desktop.list_profiles",
        "desktop.execute_task",
        "desktop.systemview_workflow",
        "desktop.auto_discover",
        "desktop.auto_run",
    }.issubset(tool_names)


def test_neighbor_label_pairing_semantic_scorer_and_destructive_guardrail() -> None:
    from packages.openjiuwen_legacy_mcp.desktop_adapter import _pair_neighbor_label
    from packages.openjiuwen_legacy_mcp.desktop_auto_agent import _is_destructive_action, _semantic_match_score

    nodes = [
        DesktopControlNode("10", "Static", "Sample Rate (Hz):", (0.10, 0.20, 0.22, 0.06)),
        DesktopControlNode("11", "ThunderRT6TextBox", "50", (0.35, 0.20, 0.15, 0.06)),
        DesktopControlNode("12", "ThunderRT6CheckBox", "Fi&x Random Seed:", (0.10, 0.35, 0.20, 0.06)),
        DesktopControlNode("13", "ThunderRT6TextBox", "12345", (0.32, 0.35, 0.15, 0.06)),
    ]
    assert _pair_neighbor_label(nodes[1], nodes) == "Sample Rate (Hz)"
    assert _pair_neighbor_label(nodes[3], nodes) == "Fix Random Seed"
    assert _semantic_match_score("运行仿真并自动出图", "system > run system and auto plot") >= 0.45
    assert _semantic_match_score("random_seed", "Fix Random Seed") >= 0.50
    assert _is_destructive_action("preferences > reset all defaults")
    assert _is_destructive_action("重置全部默认设置")


@pytest.mark.asyncio
async def test_zero_touch_desktop_auto_live_and_rest_api(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from apps.ops_console.backend import api as ops_api
    from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
    from packages.openjiuwen_legacy_mcp.config import get_settings
    from packages.openjiuwen_legacy_mcp.desktop_auto_agent import DesktopAutoAgent

    # 1. REST API auth & HITL checks (zero live desktop mutation needed)
    client = TestClient(ops_api.app)
    r_prof = client.get("/api/desktop/profiles")
    assert r_prof.status_code in (200, 401)

    r_no_auth = client.post("/api/desktop/discover", json={"title_regex": ".*NonExistent.*"})
    assert r_no_auth.status_code == 401

    console_key = get_settings().ops_console_api_key
    headers = {"X-API-Key": console_key}
    r_prof_auth = client.get("/api/desktop/profiles", headers=headers)
    assert r_prof_auth.status_code == 200
    assert r_prof_auth.json()["count"] >= 2

    # 2. Live zero-touch execution against LegacySim Studio 2004 (NO pre-written profile!)
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "apps" / "legacy_desktop_tool" / "app.py")],
        cwd=str(ROOT),
    )
    try:
        agent = DesktopAutoAgent(
            skills_root=tmp_path / "skills_auto",
            audit_ledger=AuditLedger(tmp_path / "auto_audit.json"),
        )
        deadline = time.time() + 12.0
        while time.time() < deadline:
            try:
                agent.backend.find_window(".*LegacySim Studio 2004.*")
                break
            except LookupError:
                time.sleep(0.2)
        else:
            pytest.fail("LegacySim Studio 2004 window did not appear")
        time.sleep(0.35)

        # High-risk parameter must block BEFORE sending any Win32 action
        hitl_res = await agent.auto_run(
            title_regex=".*LegacySim Studio 2004.*",
            goal="运行仿真",
            params={"carrier_freq": "25000000"},
            approved=False,
        )
        assert hitl_res.status == "PENDING_APPROVAL"
        assert hitl_res.outbound_twin_actions == 0

        # Also verify REST /api/desktop/auto-run enforces HITL cleanly
        r_hitl = client.post(
            "/api/desktop/auto-run",
            headers=headers,
            json={
                "title_regex": ".*LegacySim Studio 2004.*",
                "goal": "运行仿真",
                "params": {"carrier_freq": "25000000"},
                "approved": False,
            },
        )
        assert r_hitl.status_code == 200
        assert r_hitl.json()["status"] == "PENDING_APPROVAL"

        # Normal zero-touch auto-run with no prior config
        ok_res = await agent.auto_run(
            title_regex=".*LegacySim Studio 2004.*",
            goal="运行仿真",
            params={"case_token": "AUTO-ZERO-01", "carrier_freq": "3800.0", "snr": "26.0"},
        )
        assert ok_res.status == "COMPLETED"
        assert ok_res.discovery_ms < 3000.0
        assert ok_res.fields_updated.get("case_token") == "AUTO-ZERO-01"
        assert all(ok_res.readback_verified.values())
        assert ok_res.outbound_twin_actions == 0
        assert ok_res.audit_sha256.startswith("sha256:")
        hwnd, _, _ = agent.backend.find_window(".*LegacySim Studio 2004.*")
        assert "POSTED AUTO-ZERO-01" in agent.backend.read_control_text(hwnd, "POSTED")
    finally:
        proc.terminate()
        proc.wait(timeout=5)
