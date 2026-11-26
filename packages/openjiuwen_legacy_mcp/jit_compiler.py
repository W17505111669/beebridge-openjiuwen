"""Step 13：JIT 零 Token 技能回编译器与 WorkSwarm /evolve SKILL.md 热更新器。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from packages.openjiuwen_legacy_mcp.schemas import CompiledSkillSpec, SOPStep
from packages.openjiuwen_legacy_mcp.tier2_multimodal import PlanPatch


def _bump_minor_version(version: str) -> str:
    parts = version.lstrip("v").split(".")
    if len(parts) != 3:
        return "1.2.0"
    major, minor, _ = int(parts[0]), int(parts[1]), int(parts[2])
    return f"{major}.{minor + 1}.0"


class JITSkillCompiler:
    """将影子孪生验证通过的冷路径修复轨迹回编译为确定性 0 Token Tier 1 技能。"""

    def compile(self, base_skill: CompiledSkillSpec, patch: PlanPatch) -> Tuple[CompiledSkillSpec, List[str]]:
        new_version = _bump_minor_version(base_skill.version)
        new_steps: List[SOPStep] = []
        diff_lines: List[str] = []

        # 将新增的 L2 前置步骤插入在最终点击提交之前
        for step in base_skill.steps[:-1]:
            new_steps.append(step.copy(deep=True))

        for added in patch.added_steps:
            new_steps.append(added.copy(deep=True))
            diff_lines.append(f"+ Step {added.step_id} [L2_healed]: {added.intent} ({added.selector})")

        final_step = base_skill.steps[-1].copy(deep=True)
        old_sel = final_step.selector
        final_step.step_id = len(new_steps) + 1
        if patch.updated_selector:
            final_step.selector = patch.updated_selector
        if patch.updated_fingerprint:
            final_step.fingerprint = patch.updated_fingerprint
        final_step.origin = "L1_healed"
        new_steps.append(final_step)
        diff_lines.append(f"~ Step {final_step.step_id} [L1_healed]: {old_sel} -> {final_step.selector}")

        evolved = CompiledSkillSpec(
            skill_id=base_skill.skill_id,
            version=new_version,
            target_url=base_skill.target_url,
            steps=new_steps,
            evolved_from=base_skill.version,
            zero_token_ready=True,
        )
        return evolved, diff_lines


class WorkSwarmSkillEvolver:
    """将演进后的技能写回 WorkSwarm SKILL.md 与 compiled_skill.json，支持一键回滚。"""

    def __init__(self, skills_root: Path) -> None:
        self.skills_root = skills_root
        self.skills_root.mkdir(parents=True, exist_ok=True)

    def publish_evolved_skill(
        self,
        evolved: CompiledSkillSpec,
        diff_lines: List[str],
        reconciliation_rate: float,
    ) -> Dict[str, str]:
        if reconciliation_rate < 1.0:
            raise ValueError("Refusing to evolve SKILL.md: reconciliation_rate must be 1.0")

        skill_dir = self.skills_root / evolved.skill_id
        history_dir = skill_dir / "history"
        history_dir.mkdir(parents=True, exist_ok=True)

        compiled_path = skill_dir / "compiled_skill.json"
        if compiled_path.exists():
            prev = CompiledSkillSpec.parse_raw(compiled_path.read_text(encoding="utf-8"))
            (history_dir / f"v{prev.version}.json").write_text(prev.json(indent=2), encoding="utf-8")

        compiled_path.write_text(evolved.json(indent=2), encoding="utf-8")

        md_lines = [
            "---",
            f"name: {evolved.skill_id}",
            f"version: {evolved.version}",
            f"evolved_from: {evolved.evolved_from or 'baseline'}",
            "zero_token_ready: true",
            "---",
            f"# {evolved.skill_id} (v{evolved.version})",
            "",
            "## 演进记录（WorkSwarm /evolve 自动生成）",
            *[f"- {line}" for line in diff_lines],
            "",
            "## 确定性步骤清单",
            *[f"{i}. `{s.action}` · {s.intent} (`{s.selector}`)" for i, s in enumerate(evolved.steps, start=1)],
        ]
        skill_md_path = skill_dir / "SKILL.md"
        skill_md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

        return {
            "skill_md": str(skill_md_path),
            "compiled_json": str(compiled_path),
            "version": evolved.version,
            "workswarm_cmd": f"/evolve_rebuild {evolved.skill_id} && /teamskills pack {evolved.skill_id}",
        }

    def rollback(self, skill_id: str, target_version: str) -> CompiledSkillSpec:
        hist_file = self.skills_root / skill_id / "history" / f"v{target_version}.json"
        if not hist_file.exists():
            raise FileNotFoundError(f"History snapshot not found: {hist_file}")
        restored = CompiledSkillSpec.parse_raw(hist_file.read_text(encoding="utf-8"))
        (self.skills_root / skill_id / "compiled_skill.json").write_text(restored.json(indent=2), encoding="utf-8")
        return restored
