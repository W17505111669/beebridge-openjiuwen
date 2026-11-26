"""Step 14：WorkSwarm SwarmFlow 六角色原生编排入口。"""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Dict

import yaml

TEMPLATE_PATH = Path(__file__).resolve().parent / "agent_templates.yaml"


def load_swarm_topology() -> Dict[str, Any]:
    return yaml.safe_load(TEMPLATE_PATH.read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="BeeBridge 4.0 WorkSwarm SwarmFlow Entrypoint")
    parser.add_argument("--dry-run", action="store_true", help="Print 6-role SwarmFlow topology and budget")
    args = parser.parse_args()
    topo = load_swarm_topology()
    if args.dry_run:
        roles = list(topo["roles"].keys())
        print(f"SWARM_TEAM={topo['team_name']} BUDGET={topo['token_budget']} ROLES={','.join(roles)}")


if __name__ == "__main__":
    main()
