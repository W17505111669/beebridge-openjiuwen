"""Step 13：JIT 零 Token 技能回编译器与 openjiuwen EvolutionStore / WorkSwarm /evolve 热更新器。"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple
import weakref

from jiuwenswarm.server.runtime.agent_adapter.evolution_slash import (
    EvolutionSlashContext,
    handle_evolution_slash_command,
)
from openjiuwen.agent_evolving.checkpointing.evolution_store import EvolutionStore
from openjiuwen.agent_evolving.checkpointing.types import EvolutionPatch, EvolutionRecord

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

        pre_inserted = False
        for step in base_skill.steps[:-1]:
            if patch.added_steps and not pre_inserted and step.action not in {"goto", "login", "wait"}:
                for added in patch.added_steps:
                    a_copy = added.model_copy(deep=True)
                    a_copy.origin = "L2_healed"
                    a_copy.step_id = len(new_steps) + 1
                    new_steps.append(a_copy)
                    diff_lines.append(f"+ Step {a_copy.step_id} [L2_healed]: {a_copy.intent} ({a_copy.selector})")
                pre_inserted = True
            s_copy = step.model_copy(deep=True)
            s_copy.step_id = len(new_steps) + 1
            new_steps.append(s_copy)

        if patch.added_steps and not pre_inserted:
            for added in patch.added_steps:
                a_copy = added.model_copy(deep=True)
                a_copy.origin = "L2_healed"
                a_copy.step_id = len(new_steps) + 1
                new_steps.append(a_copy)
                diff_lines.append(f"+ Step {a_copy.step_id} [L2_healed]: {a_copy.intent} ({a_copy.selector})")

        final_step = base_skill.steps[-1].model_copy(deep=True)
        old_sel = final_step.selector
        final_step.step_id = len(new_steps) + 1
        if patch.updated_selector:
            if not final_step.fallback_selector and old_sel and old_sel != patch.updated_selector and "canvas" not in old_sel.lower():
                final_step.fallback_selector = old_sel
            final_step.selector = patch.updated_selector
        if patch.updated_frame_selector:
            final_step.frame_selector = patch.updated_frame_selector
        if patch.updated_action in {"click", "click_canvas", "confirm_dialog"}:
            final_step.action = patch.updated_action  # type: ignore[assignment]
        elif "canvas" in final_step.selector.lower():
            final_step.action = "click_canvas"
        if patch.visual_bbox is not None:
            final_step.visual_bbox = patch.visual_bbox
        if patch.updated_fingerprint:
            final_step.fingerprint = patch.updated_fingerprint
        final_step.origin = "L1_healed"
        new_steps.append(final_step)
        diff_lines.append(f"~ Step {final_step.step_id} [L1_healed]: {old_sel} -> {final_step.selector}")

        for post in getattr(patch, "post_steps", []):
            p_copy = post.model_copy(deep=True)
            p_copy.origin = "L2_healed"
            p_copy.step_id = len(new_steps) + 1
            new_steps.append(p_copy)
            diff_lines.append(f"+ Step {p_copy.step_id} [L2_healed]: {p_copy.intent} ({p_copy.selector})")

        evolved = CompiledSkillSpec(
            skill_id=base_skill.skill_id,
            version=new_version,
            target_url=base_skill.target_url,
            steps=new_steps,
            evolved_from=base_skill.version,
            zero_token_ready=True,
        )
        return evolved, diff_lines

    def compile_candidate(self, base: CompiledSkillSpec, patch: PlanPatch, stage, *, failed_step: int):
        """Compile only the specific locator that failed. Never infer a submission step."""
        indices = [i for i, step in enumerate(base.steps) if step.step_id == failed_step]
        if type(failed_step) is not int or len(indices) != 1:
            raise ValueError("Missing or ambiguous failed step")
        index = indices[0]
        old = base.steps[index]
        locator_only = (
            patch.level == "L1_locator" and not patch.added_steps and not patch.post_steps
            and patch.updated_action in {"", old.action} and old.action in {"click", "fill", "select", "check"}
            and not patch.updated_frame_selector and patch.visual_bbox is None and not patch.updated_fingerprint
            and bool(patch.updated_selector.strip()) and bool(old.selector) and old.selector != patch.updated_selector
        )
        candidate = base.model_copy(deep=True, update={
            "version": _bump_minor_version(base.version), "evolved_from": base.version,
        })
        if locator_only:
            candidate.steps[index] = old.model_copy(deep=True, update={
                "origin": "L1_healed", "selector": patch.updated_selector,
                "fallback_selector": old.fallback_selector or old.selector,
            })
        return candidate, stage.stage(base, candidate, locator_only and candidate.version != base.version)

    def render_playwright_code(self, skill: CompiledSkillSpec) -> str:
        """将编译后的确定性技能渲染为可独立审阅的 0 Token Python Playwright 指令代码。"""
        lines = [
            f"async def run_{skill.skill_id.replace('-', '_')}(page, payload, vault, secret_handle, base_url=None):",
            "    if base_url:",
            "        await page.goto(f'{base_url}/index.php', wait_until='domcontentloaded')",
            "        await page.fill('#username', 'admin')",
            "        await vault.safe_fill_secret(page, '#password', secret_handle)",
            "        await page.click(\"input[type='submit']\")",
            f"    await page.goto({skill.target_url!r}, wait_until='domcontentloaded')",
        ]
        for s in skill.steps:
            target = f"page.frame_locator({s.frame_selector!r})" if s.frame_selector else "page"
            if s.action == "fill":
                lines.append(f"    await {target}.locator({s.selector!r}).fill(str(payload[{s.value_key!r}]))")
            elif s.action == "fill_secret":
                lines.append(f"    await vault.safe_fill_secret({target}, {s.selector!r}, secret_handle)")
            elif s.action == "check":
                lines.append(f"    await {target}.locator({s.selector!r}).check()")
            elif s.action in {"click", "confirm_dialog"}:
                lines.append(f"    await {target}.locator({s.selector!r}).click()")
            elif s.action == "click_canvas":
                lines.append(f"    box = await {target}.locator({s.selector!r}).bounding_box()")
                lines.append("    await page.mouse.click(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)")
            elif s.action == "dismiss_modal":
                lines.append(f"    await {target}.locator({s.selector!r}).wait_for(state='visible')")
        return "\n".join(lines)


_SKILL_EVOLVE_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[str, asyncio.Lock]]" = (
    weakref.WeakKeyDictionary()
)


@asynccontextmanager
async def _acquire_skill_lock(skill_id: str) -> AsyncIterator[None]:
    loop = asyncio.get_running_loop()
    bucket = _SKILL_EVOLVE_LOCKS.setdefault(loop, {})
    lock = bucket.setdefault(skill_id, asyncio.Lock())
    async with lock:
        yield


class WorkSwarmSkillEvolver:
    """结合 openjiuwen EvolutionStore 与 WorkSwarm /evolve 将演进技能写回 SKILL.md、evolutions.json 与 .skill 分享包。"""

    def __init__(self, skills_root: Path) -> None:
        self.skills_root = skills_root
        self.skills_root.mkdir(parents=True, exist_ok=True)
        self.evolution_store = EvolutionStore(str(self.skills_root))

    def _write_skill_artifacts(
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
            prev = CompiledSkillSpec.model_validate_json(compiled_path.read_text(encoding="utf-8"))
            (history_dir / f"v{prev.version}.json").write_text(prev.model_dump_json(indent=2), encoding="utf-8")

        compiled_path.write_text(evolved.model_dump_json(indent=2), encoding="utf-8")

        compiled_code = JITSkillCompiler().render_playwright_code(evolved)
        md_lines = [
            "---",
            f"name: {evolved.skill_id}",
            f"description: Zero-token compiled Playwright skill for {evolved.skill_id} ({evolved.version})",
            f"version: {evolved.version}",
            f"evolved_from: {evolved.evolved_from or 'baseline'}",
            "zero_token_ready: true",
            "---",
            f"# {evolved.skill_id} (v{evolved.version})",
            "",
            "## 演进记录（openjiuwen EvolutionStore & WorkSwarm /evolve 自动生成）",
            *[f"- {line}" for line in diff_lines],
            "",
            "## 确定性步骤清单",
            *[f"{i}. `{s.action}` · {s.intent} (`{s.selector}`)" for i, s in enumerate(evolved.steps, start=1)],
            "",
            "## 编译产出的确定性 Playwright 指令 (0 Token)",
            "```python",
            compiled_code,
            "```",
        ]
        skill_md_path = skill_dir / "SKILL.md"
        skill_md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

        return {
            "skill_md": str(skill_md_path),
            "compiled_json": str(compiled_path),
            "version": evolved.version,
            "workswarm_cmd": f"/evolve_rebuild {evolved.skill_id} && /teamskills pack {evolved.skill_id}",
        }

    def publish_evolved_skill(
        self,
        evolved: CompiledSkillSpec,
        diff_lines: List[str],
        reconciliation_rate: float,
    ) -> Dict[str, str]:
        return self._write_skill_artifacts(evolved, diff_lines, reconciliation_rate)

    async def apublish_evolved_skill(
        self,
        evolved: CompiledSkillSpec,
        diff_lines: List[str],
        reconciliation_rate: float,
        *,
        fault_context: str = "ui_drift",
    ) -> Dict[str, Any]:
        """异步原生对接 openjiuwen EvolutionStore：归档旧版正文、写回演进记录并打包分享 .skill.zip。"""
        async with _acquire_skill_lock(evolved.skill_id):
            skill_dir = self.skills_root / evolved.skill_id
            if (skill_dir / "SKILL.md").exists():
                await self.evolution_store.archive_skill_body(evolved.skill_id)

            meta: Dict[str, Any] = dict(
                self._write_skill_artifacts(evolved, diff_lines, reconciliation_rate)
            )

            evo_patch = EvolutionPatch(
                section="Instructions",
                action="append",
                content="\n".join(diff_lines) or f"Evolved to {evolved.version}",
                summary=f"JIT compile v{evolved.version} after twin 3/3 verification ({fault_context})",
                keywords=[evolved.skill_id, fault_context, f"v{evolved.version}"],
            )
            evo_rec = EvolutionRecord.make(
                source="beebridge_twin_jit",
                context=fault_context,
                change=evo_patch,
                score=1.0,
                skill_version=evolved.version,
                summary=evo_patch.summary,
            )
            await self.evolution_store.append_record(evolved.skill_id, evo_rec)
            await self.evolution_store.mark_records_applied(evolved.skill_id, [evo_rec.id])
            await self.evolution_store.render_evolution_markdown(evolved.skill_id)

            pkg_bytes = await self.evolution_store.pack_skill_for_sharing(evolved.skill_id)
            pkg_path = skill_dir / "history" / f"{evolved.skill_id}_v{evolved.version}.skill.zip"
            pkg_path.write_bytes(pkg_bytes)

            meta["evolution_record_id"] = evo_rec.id
            meta["package_zip"] = str(pkg_path)
            meta["package_bytes"] = len(pkg_bytes)
            return meta

    async def run_workswarm_slash_command(
        self,
        query: str,
        *,
        session_id: str = "beebridge-evolve",
    ) -> Optional[Dict[str, Any]]:
        """调用 jiuwenswarm 原生斜杠命令处理器（支持 /evolve_list / /evolve_rollback 等）。"""
        ctx = EvolutionSlashContext(
            mode="agent.work.normal",
            session_id=session_id,
            skills_dir=str(self.skills_root),
            evolution_enabled=True,
            language="cn",
        )
        return await handle_evolution_slash_command(query, ctx)

    def rollback(self, skill_id: str, target_version: str) -> CompiledSkillSpec:
        hist_file = self.skills_root / skill_id / "history" / f"v{target_version}.json"
        if not hist_file.exists():
            raise FileNotFoundError(f"History snapshot not found: {hist_file}")
        restored = CompiledSkillSpec.model_validate_json(hist_file.read_text(encoding="utf-8"))
        (self.skills_root / skill_id / "compiled_skill.json").write_text(restored.model_dump_json(indent=2), encoding="utf-8")
        return restored
