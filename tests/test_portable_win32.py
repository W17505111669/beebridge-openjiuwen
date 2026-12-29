"""Geometry of the packaged LegacySim window, including the custom-drawn action."""
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode, inspect_desktop_window_to_profile


@pytest.mark.parametrize("second, expected", [("LegacyGdiCanvasBtn", 1), ("EDIT", 2)])
def test_canvas_action_is_not_an_edit_but_actual_duplicates_are_retained(second, expected, tmp_path):
    def node(id_, kind, text, x, y, w, h):
        return DesktopControlNode(str(id_), kind, text, (x/720, y/460, w/720, h/460))

    label = "Noise Floor SNR (dB)"
    controls = [node(53, "STATIC", label, 32, 245, 195, 26),
                node(104, "EDIT", "", 240, 240, 430, 32),
                node(202, second, "", 32, 306, 250, 44)]
    backend = SimpleNamespace(find_window=lambda _: (420, "LegacySim Studio 2004", (0, 0, 720, 460)),
                              inspect_controls=lambda hwnd: controls)
    profile = inspect_desktop_window_to_profile("LegacySim.*", profile_id="legacy-sim", backend=backend)
    assert [c.control_name for c in profile.controls if c.control_type == "Edit"] == [label] * expected
    assert not any(c.action in ("click", "click_canvas") for c in profile.controls)
    from packages.openjiuwen_legacy_mcp.desktop_auto_agent import DesktopAutoAgent
    from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
    agent = DesktopAutoAgent(backend=backend, skills_root=tmp_path / "skills",
                             audit_ledger=AuditLedger(tmp_path / "audit.json"))
    assert [name for _, name, _ in agent._collect_input_candidates(controls)] == [label] * expected
