"""任务 2 ChaosBench 评测诚信化与口径拆分契约测试。"""
from __future__ import annotations

import inspect
from pathlib import Path

from benchmarks.legacyui_chaosbench import run_4_baselines, run_bench
from benchmarks.legacyui_chaosbench.baselines import competitors

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_chaosbench_no_fake_external_names_or_f10_special_case() -> None:
    for mod in (competitors, run_4_baselines, run_bench):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        for forbidden in ("Pure-ReAct", "Stagehand-Cache", "UFO2-GUI"):
            assert forbidden not in src, f"Misleading external baseline name {forbidden!r} found in {mod.__name__}"
        assert "FaultId.F10" not in src or mod is not competitors, f"Found F10 special-case in {mod.__name__}"

    comp_src = inspect.getsource(competitors._run_single_agent_order)
    assert "fault != FaultId.F10" not in comp_src
    assert inspect.signature(run_4_baselines.run_all_four_baselines).parameters["orders_per_fault"].default == 5
    assert inspect.signature(run_bench.run_beebridge_on_fault).parameters["orders_per_fault"].default == 5
