"""BeeBridge 4.0 CLI entrypoint (`beebridge profile-init ...`)."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import List, Optional

from packages.openjiuwen_legacy_mcp.desktop_adapter import inspect_desktop_window_to_profile
from packages.openjiuwen_legacy_mcp.desktop_auto_agent import DesktopAutoAgent
from packages.openjiuwen_legacy_mcp.profile_generator import generate_profile_from_url
from packages.openjiuwen_legacy_mcp.systemview_controller import (
    DEFAULT_SYSTEMVIEW_EXE,
    DEFAULT_SYSTEMVIEW_SAMPLE_SVU,
    SystemViewController,
)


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

    p_desk = sub.add_parser(
        "desktop-init",
        help="Auto-inspect a running Windows desktop application window via Win32/UIA and emit DesktopAppProfile JSON.",
    )
    p_desk.add_argument("--title-regex", required=True, help="Window title regex (e.g. '.*SystemView.*')")
    p_desk.add_argument("--profile-id", default="", help="Optional explicit desktop profile_id")
    p_desk.add_argument("--exe", default="", help="Optional executable filename (e.g. SysView.exe)")
    p_desk.add_argument("--out", default="", help="Optional output path for DesktopAppProfile JSON")

    p_sv_run = sub.add_parser(
        "systemview-run",
        help="Execute 6-stage real SystemView 5.0 workflow on an isolated .svu copy with HITL & before/after QAM plots.",
    )
    p_sv_run.add_argument("--exe", default=str(DEFAULT_SYSTEMVIEW_EXE), help="Path to SysVu_32.exe")
    p_sv_run.add_argument("--svu", default=str(DEFAULT_SYSTEMVIEW_SAMPLE_SVU), help="Path to source .svu project")
    p_sv_run.add_argument("--sample-rate", default="100", help="Target Sample Rate (Hz)")
    p_sv_run.add_argument("--amplitude", default="1.5", help="Target Sinusoid Token 0 Amplitude (V)")
    p_sv_run.add_argument("--frequency", default="12", help="Target Sinusoid Token 0 Frequency (Hz)")
    p_sv_run.add_argument("--out-dir", default="runtime_systemview_sandbox", help="Isolated sandbox working directory")
    p_sv_run.add_argument(
        "--comparison-out",
        default="docs/screenshots/09_systemview_live_e2e.png",
        help="Output path for 6-stage comparison panel PNG",
    )

    p_sv_build = sub.add_parser(
        "systemview-build",
        help="Interactive foreground builder: drag Source -> Sink onto blank SystemView canvas, wire, configure, and run.",
    )
    p_sv_build.add_argument("--exe", default=str(DEFAULT_SYSTEMVIEW_EXE), help="Path to SysVu_32.exe")
    p_sv_build.add_argument("--sample-rate", default="1000", help="Sample Rate (Hz)")
    p_sv_build.add_argument("--amplitude", default="2.0", help="Amplitude (V)")
    p_sv_build.add_argument("--frequency", default="50", help="Frequency (Hz)")
    p_sv_build.add_argument("--out-dir", default="runtime_systemview_build", help="Output working directory")
    p_sv_build.add_argument("--keep-open", action="store_true", help="Keep SystemView window open briefly after plotting")

    p_d_auto = sub.add_parser(
        "desktop-auto",
        help="Zero-touch autonomous discovery & execution on any running Windows desktop app (no manual config).",
    )
    p_d_auto.add_argument("--title-regex", required=True, help="Window title regex (e.g. '.*LegacySim.*' or '.*SystemView.*')")
    p_d_auto.add_argument("--goal", default="", help="Natural language goal in Chinese or English (e.g. '运行仿真')")
    p_d_auto.add_argument("--params", default="{}", help="JSON object of parameter key-values to fill semantically")
    p_d_auto.add_argument("--approved", action="store_true", help="Approve high-risk / destructive actions")
    p_d_auto.add_argument("--dry-run-cancel", action="store_true", help="Click Cancel after verifying dialog parameter readback")
    p_d_auto.add_argument("--save-profile", action="store_true", help="Persist auto-discovered DesktopAppProfile JSON")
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
    if args.command == "desktop-init":
        d_profile = inspect_desktop_window_to_profile(
            args.title_regex,
            profile_id=args.profile_id,
            executable_name=args.exe,
        )
        d_json = json.dumps(d_profile.model_dump(), ensure_ascii=False, indent=2)
        if args.out:
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(d_json + "\n", encoding="utf-8")
            print(f"WROTE_DESKTOP_PROFILE: {out_path}")
        print(d_json)
        return 0
    if args.command == "systemview-run":
        ctrl = SystemViewController()
        res = ctrl.run_full_qam_workflow(
            sv_exe=Path(args.exe),
            src_svu=Path(args.svu),
            work_dir=Path(args.out_dir),
            comparison_out=Path(args.comparison_out),
            sample_rate_hz=str(args.sample_rate),
            amplitude_v=str(args.amplitude),
            frequency_hz=str(args.frequency),
        )
        print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "systemview-build":
        ctrl = SystemViewController()
        build_res = ctrl.build_circuit_interactive(
            sv_exe=Path(args.exe),
            out_dir=Path(args.out_dir),
            sample_rate_hz=str(args.sample_rate),
            amplitude_v=str(args.amplitude),
            frequency_hz=str(args.frequency),
            keep_open=bool(args.keep_open),
        )
        print(json.dumps(build_res, ensure_ascii=False, indent=2))
        return 0
    if args.command == "desktop-auto":
        parsed_params = json.loads(args.params) if args.params else {}
        agent = DesktopAutoAgent()
        auto_res = asyncio.run(
            agent.auto_run(
                title_regex=args.title_regex,
                goal=args.goal,
                params=parsed_params,
                approved=bool(args.approved),
                dry_run_dialog_cancel=bool(args.dry_run_cancel),
                save_profile=bool(args.save_profile),
            )
        )
        print(json.dumps(auto_res.to_dict(), ensure_ascii=False, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
