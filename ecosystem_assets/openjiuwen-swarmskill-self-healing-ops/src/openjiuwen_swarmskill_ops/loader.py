"""Loader and .skill.zip bundler for openjiuwen-swarmskill-self-healing-ops."""
from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml
from openjiuwen.agent_teams import TeamMemberSpec, TeamRole, TeamSpec
from openjiuwen.agent_teams.workflow.concurrency import ConcurrencyGovernor, ConcurrencyLimits
from openjiuwen.agent_teams.workflow.engine.budget import BudgetLedger
from openjiuwen.agent_teams.workflow.swarmflow_infra import SwarmflowInfra

PACKAGE_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class SwarmSkillDefinition:
    manifest: Dict[str, Any]
    team_yaml: Dict[str, Any]
    handoff_protocol: Dict[str, Any]
    budget_policy: Dict[str, Any]
    skill_md: str


def load_swarmskill_definition(asset_root: Optional[Path] = None) -> SwarmSkillDefinition:
    root = asset_root or PACKAGE_ROOT
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    team_yaml = yaml.safe_load((root / "team_spec.yaml").read_text(encoding="utf-8"))
    handoff_protocol = json.loads((root / "handoff_protocol.json").read_text(encoding="utf-8"))
    budget_policy = yaml.safe_load((root / "budget_policy.yaml").read_text(encoding="utf-8"))
    skill_md = (root / "SKILL.md").read_text(encoding="utf-8")
    return SwarmSkillDefinition(
        manifest=manifest,
        team_yaml=team_yaml,
        handoff_protocol=handoff_protocol,
        budget_policy=budget_policy,
        skill_md=skill_md,
    )


def build_team_spec_from_definition(
    defn: Optional[SwarmSkillDefinition] = None,
    *,
    budget_tokens: Optional[int] = None,
    llm_model: str = "qwen-plus",
    vlm_model: str = "qwen3-vl-plus",
) -> Tuple[TeamSpec, Dict[str, TeamMemberSpec]]:
    skill_def = defn or load_swarmskill_definition()
    ty = skill_def.team_yaml
    default_budget = int(
        budget_tokens
        if budget_tokens is not None
        else skill_def.budget_policy.get("token_budget", {}).get("default_limit", ty.get("token_budget", 50000))
    )
    team_spec = TeamSpec(
        team_name=str(ty["team_name"]),
        display_name=str(ty.get("display_name", "Self-Healing Ops SwarmSkill")),
        conversation_mode="team",
        leader_member_name="leader",
        language="en",
        dispatch_mode="swarmflow",
        enable_member_messaging=True,
        evolution_enabled=True,
        metadata={
            "token_budget": default_budget,
            "progressive_tool_exposure": bool(ty.get("progressive_tool_exposure", True)),
            "skill_version": str(ty.get("version", "1.0.0")),
        },
    )

    members: Dict[str, TeamMemberSpec] = {}
    for entry in ty.get("members", []):
        role = str(entry["role"])
        role_enum = TeamRole.LEADER if role == "leader" else TeamRole.TEAMMATE
        model_name = (
            vlm_model
            if role == "weaver"
            else (llm_model if role in {"leader", "scout", "guardian"} else "deterministic-zero-token")
        )
        members[role] = TeamMemberSpec(
            member_name=role,
            display_name=str(entry.get("persona", role.capitalize())),
            desc=str(entry["responsibility"]),
            prompt=(
                f"role={role}; scope={entry.get('scope', role)}; "
                f"allowed_tools={entry.get('allowed_tools', [])}"
            ),
            model_name=model_name,
            role_type=role_enum,
        )
    return team_spec, members


def build_swarmflow_infra(
    defn: Optional[SwarmSkillDefinition] = None,
    *,
    budget_tokens: Optional[int] = None,
    max_workflows: int = 8,
    max_agents_total: int = 48,
) -> Tuple[TeamSpec, Dict[str, TeamMemberSpec], SwarmflowInfra]:
    team_spec, members = build_team_spec_from_definition(defn, budget_tokens=budget_tokens)
    eff_budget = int(team_spec.metadata["token_budget"])
    limits = ConcurrencyLimits(
        max_workflows=max_workflows,
        agents_per_run=len(members),
        max_agents_total=max_agents_total,
    )
    governor = ConcurrencyGovernor(limits, agents_per_run_cap=len(members))
    ledger = BudgetLedger(total=eff_budget)
    infra = SwarmflowInfra(
        model_resolver=lambda r: members[r].model_name if r in members else "qwen-plus",
        worker_base_spec=members["runner"],
        human_base_spec=members["guardian"],
        concurrency_governor=governor,
        budget=ledger,
        external_cli_agents=(),
        expert_specs=members,
    )
    return team_spec, members, infra


def build_skill_bundle(output_path: Optional[Path] = None, asset_root: Optional[Path] = None) -> Path:
    root = asset_root or PACKAGE_ROOT
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    target = output_path or (root / manifest["entrypoints"]["skill_archive"])
    target.parent.mkdir(parents=True, exist_ok=True)
    files: List[str] = [
        "manifest.json",
        "SKILL.md",
        "team_spec.yaml",
        "handoff_protocol.json",
        "budget_policy.yaml",
        "README.md",
    ]
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in files:
            src = root / rel
            if src.exists():
                zf.write(src, arcname=rel)
    return target
