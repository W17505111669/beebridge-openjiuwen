"""Verify upstream PR / Issue and Agentic Hub asset links and optionally sync into docs/ecosystem_report.md."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

import httpx

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LINKS = ROOT / "submission_links.json"
ECO_REPORT = ROOT / "docs" / "ecosystem_report.md"

EXPECTED_HUB_ASSETS = (
    "openjiuwen-connector-legacy-mcp",
    "openjiuwen-plugin-redis-checkpointer",
    "openjiuwen-plugin-conch-shadow-twin",
    "openjiuwen-swarmskill-self-healing-ops",
)
EXPECTED_PR_KEYS = (
    "01_bugfix_pr_mcp_stdio_stdout_pollution",
    "02_feature_pr_redis_base_kv_store",
    "03_feature_rfc_shadow_sandbox_rail",
)


def _is_valid_external_url(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    u = val.strip()
    if not (u.startswith("http://") or u.startswith("https://")):
        return False
    return not any(tok in u.lower() for tok in ("todo:", "your_org", "example.com", "pending"))


def _probe_http(url: str) -> Tuple[bool, str]:
    try:
        resp = httpx.get(url, follow_redirects=True, timeout=10.0)
        return resp.status_code < 400, f"HTTP {resp.status_code}"
    except Exception as exc:
        return False, f"ERR: {exc}"


def inspect_links(links_path: Path, *, check_http: bool = False) -> Dict[str, Any]:
    data: Dict[str, Any] = {}
    if links_path.exists():
        raw = json.loads(links_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data = raw

    hub_map = data.get("agentic_hub_assets") or {}
    pr_map = data.get("community_prs") or {}

    hub_rows: List[Dict[str, Any]] = []
    for name in EXPECTED_HUB_ASSETS:
        url = str(hub_map.get(name) or "").strip()
        valid = _is_valid_external_url(url)
        http_status = "SKIP"
        if valid and check_http:
            _, http_status = _probe_http(url)
        is_hub_domain = valid and ("agentichub" in url.lower() or "openjiuwen.com" in url.lower() or ("openjiuwen.cn" in url.lower() and "/hub/" in url.lower()))
        hub_rows.append(
            {
                "asset": name,
                "url": url,
                "configured": valid,
                "is_hub_url": is_hub_domain,
                "http_status": http_status,
            }
        )

    pr_rows: List[Dict[str, Any]] = []
    for key in EXPECTED_PR_KEYS:
        url = str(pr_map.get(key) or "").strip()
        valid = _is_valid_external_url(url)
        http_status = "SKIP"
        if valid and check_http:
            _, http_status = _probe_http(url)
        is_pr = valid and ("/pull/" in url or "/pulls/" in url)
        pr_rows.append(
            {
                "slug": key,
                "url": url,
                "configured": valid,
                "is_pull_request": is_pr,
                "http_status": http_status,
            }
        )

    return {
        "repo_url": str(data.get("repo_url") or "").strip(),
        "demo_url": str(data.get("demo_url") or "").strip(),
        "agentic_hub_assets": hub_rows,
        "community_prs": pr_rows,
    }


def sync_ecosystem_report(report_path: Path, summary: Dict[str, Any]) -> bool:
    if not report_path.exists():
        return False
    text = report_path.read_text(encoding="utf-8")
    updated = text
    for item in summary["community_prs"]:
        if item["configured"] and item["is_pull_request"]:
            tag = "#3358" if "01_" in item["slug"] else ("#3359" if "02_" in item["slug"] else "#14405")
            url = item["url"]
            updated = re.sub(
                rf"(\|\s*\*\*{re.escape(tag)}\*\*\s*\|[^|\n]+\|[^|\n]+\|[^|\n]+\|)\s*[^|\n]+\s*(\|)",
                rf"\1 Open PR 已提交：[{url}]({url}) \2",
                updated,
            )
    for item in summary["agentic_hub_assets"]:
        if item["configured"]:
            name = item["asset"]
            url = item["url"]
            updated = re.sub(
                rf"(\|\s*`{re.escape(name)}`\s*\|[^|\n]+\|[^|\n]+\|)\s*[^|\n]+\s*(\|)",
                rf"\1 已上架：[{url}]({url}) \2",
                updated,
            )
    if updated != text:
        report_path.write_text(updated, encoding="utf-8")
        return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect and sync openJiuwen upstream PR & Agentic Hub URLs.")
    parser.add_argument("--links", default=str(DEFAULT_LINKS), help="Path to submission_links.json")
    parser.add_argument("--check-http", action="store_true", help="Probe configured HTTP(S) URLs")
    parser.add_argument("--sync-report", action="store_true", help="Write verified PR/Hub URLs into docs/ecosystem_report.md")
    args = parser.parse_args()

    summary = inspect_links(Path(args.links), check_http=args.check_http)
    if args.sync_report:
        changed = sync_ecosystem_report(ECO_REPORT, summary)
        summary["report_synced"] = changed
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
