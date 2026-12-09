"""BeeBridge 4.0 CLI entrypoint (`beebridge profile-init ...`)."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import List, Optional

from packages.openjiuwen_legacy_mcp.profile_generator import generate_profile_from_url


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="beebridge", description="BeeBridge 4.0 CLI utilities")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser(
        "profile-init",
        help="Auto-inspect interactive DOM/ARIA signals via Playwright and emit a validated TargetSystemProfile JSON draft.",
    )
    p_init.add_argument("--url", required=True, help="Target form entry URL (e.g. http://127.0.0.1:8104/expense/submit.html)")
    p_init.add_argument("--purpose", default="voucher_entry", help="Business form purpose description")
    p_init.add_argument("--profile-id", default="", help="Optional explicit profile_id")
    p_init.add_argument("--display-name", default="", help="Optional display name")
    p_init.add_argument("--login-url", default="", help="Optional login page URL if authentication is required")
    p_init.add_argument("--username", default="", help="Optional login username")
    p_init.add_argument("--password", default="", help="Optional login password")
    p_init.add_argument("--list-path", default="", help="Optional list/ledger path")
    p_init.add_argument("--out", default="", help="Optional file path to write TargetSystemProfile JSON")
    p_init.add_argument("--print-elements", action="store_true", help="Also print discovered interactive elements")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "profile-init":
        profile, elements = asyncio.run(
            generate_profile_from_url(
                args.url,
                purpose=args.purpose,
                profile_id=args.profile_id,
                display_name=args.display_name,
                login_url=args.login_url,
                username=args.username,
                password=args.password,
                list_path=args.list_path,
            )
        )
        profile_json = json.dumps(profile.model_dump(), ensure_ascii=False, indent=2)
        if args.out:
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(profile_json + "\n", encoding="utf-8")
            print(f"WROTE_PROFILE: {out_path}")
        if args.print_elements:
            print("DISCOVERED_ELEMENTS:", json.dumps(elements, ensure_ascii=False, indent=2))
        print(profile_json)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
