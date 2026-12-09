"""Standalone wrapper for `beebridge profile-init` (DOM auto-discovery & TargetSystemProfile generator)."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from packages.openjiuwen_legacy_mcp.cli import main as cli_main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(cli_main(["profile-init", *sys.argv[1:]]))
