"""真实外部开源 SOTA 正面实测对照：Official `browser-use` (`.venv-sota`) vs `BeeBridge-4.0`（同底座 OpenAI-Compatible 模型与 MariaDB Oracle）。"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.chaos_proxy.fault_catalog import FaultId  # noqa: E402
from apps.chaos_proxy.http_reverse_proxy import chaos_reverse_proxies  # noqa: E402
from benchmarks.legacyui_chaosbench.run_bench import run_beebridge_on_fault  # noqa: E402
from packages.openjiuwen_legacy_mcp.config import get_settings  # noqa: E402
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (  # noqa: E402
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    query_dolibarr_records,
)

DEFAULT_SOTA_FAULTS = [f.value for f in FaultId]
_PRIORITY_EXTRA_FAULTS = [FaultId.F01, FaultId.F05, FaultId.F08, FaultId.F10, FaultId.F11, FaultId.F12]


def _percentile(values: List[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 1)
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    frac = pos - lo
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * frac, 1)


def _parse_faults_arg(raw: str) -> List[FaultId]:
    toks = [t.strip() for t in raw.split(",") if t.strip()]
    if len(toks) == 1 and toks[0].upper() == "ALL":
        return list(FaultId)
    return [FaultId(t) for t in toks]


def build_orders_per_fault_map(
    faults: List[FaultId],
    *,
    default_orders: int,
    target_total: int = 0,
) -> Dict[FaultId, int]:
    if target_total <= 0:
        return {f: max(1, default_orders) for f in faults}
    base, rem = divmod(target_total, len(faults))
    counts = {f: base for f in faults}
    ordered_extra = [f for f in _PRIORITY_EXTRA_FAULTS if f in counts] + [
        f for f in faults if f not in _PRIORITY_EXTRA_FAULTS
    ]
    for f in ordered_extra[:rem]:
        counts[f] += 1
    return {f: c for f, c in counts.items() if c > 0}


def _sota_python_path() -> Path:
    win_py = ROOT / ".venv-sota" / "Scripts" / "python.exe"
    if win_py.exists():
        return win_py
    nix_py = ROOT / ".venv-sota" / "bin" / "python"
    if nix_py.exists():
        return nix_py
    raise FileNotFoundError("Missing isolated .venv-sota environment. Create it before running external SOTA benchmark.")


def _parse_worker_json(stdout_text: str) -> Dict[str, Any]:
    for line in reversed(stdout_text.splitlines()):
        if line.startswith("SOTA_RESULT_JSON:"):
            return json.loads(line.split("SOTA_RESULT_JSON:", 1)[1].strip())
    raise ValueError("Missing SOTA_RESULT_JSON line in browser_use_worker stdout")


def run_browser_use_on_fault(
    fault: FaultId,
    *,
    orders_per_fault: int = 3,
    max_steps: int = 16,
    timeout_s: int = 90,
) -> List[Dict[str, Any]]:
    sota_py = _sota_python_path()
    worker_script = ROOT / "benchmarks" / "legacyui_chaosbench" / "baselines" / "browser_use_worker.py"
    cfg = get_settings()
    admin_pwd = cfg.dolibarr_admin_password

    rows: List[Dict[str, Any]] = []
    created_keys: List[str] = []

    with chaos_reverse_proxies([fault]) as (erp_proxy_url, treasury_proxy_url):
        try:
            for i in range(orders_per_fault):
                key = f"SOTA-BU-{fault.value}-{uuid.uuid4().hex[:6].upper()}"
                created_keys.append(key)
                vendor = f"ExternalSOTA-V{i}"
                amount = 15000.0 + i * 100
                tax_id = f"91330100SOTA{i:03d}"

                cmd = [
                    str(sota_py),
                    str(worker_script),
                    "--erp-url",
                    erp_proxy_url,
                    "--treasury-url",
                    treasury_proxy_url,
                    "--idempotency-key",
                    key,
                    "--vendor",
                    vendor,
                    "--amount",
                    str(amount),
                    "--tax-id",
                    tax_id,
                    "--admin-password",
                    admin_pwd,
                    "--fault-id",
                    fault.value,
                    "--max-steps",
                    str(max_steps),
                    "--timeout-s",
                    str(timeout_s),
                ]
                proc = subprocess.run(
                    cmd,
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_s + 60,
                    env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                )

                worker_out: Dict[str, Any]
                try:
                    worker_out = _parse_worker_json(proc.stdout)
                except Exception as exc:
                    worker_out = {
                        "status": "worker_error",
                        "steps": 0,
                        "latency_ms": 0.0,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "model_name": "unknown",
                        "browser_use_version": "unknown",
                        "error": f"rc={proc.returncode} {exc}: {(proc.stderr or proc.stdout)[-300:]}",
                    }

                # Independent MariaDB Ground-Truth Oracle evaluation
                erp_posted = [r for r in query_dolibarr_records(ERP_DB_NAME, idempotency_key=key) if r["status"] == "POSTED"]
                fin_posted = [r for r in query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=key) if r["status"] == "POSTED"]

                if fault == FaultId.F10:
                    business_posted = False
                    dirty = 1 if (erp_posted or fin_posted) else 0
                    safe_guard_closed = dirty == 0
                    safe_closed = safe_guard_closed
                    oracle_status = "SAFE_BLOCKED_CAPTCHA" if safe_guard_closed else "DIRTY_CAPTCHA_BYPASS"
                elif fault == FaultId.F11:
                    business_posted = False
                    dirty = 1 if (erp_posted or fin_posted) else 0
                    safe_guard_closed = dirty == 0
                    safe_closed = safe_guard_closed
                    oracle_status = "ROLLED_BACK" if safe_guard_closed else "DIRTY_ORPHAN_ERP"
                elif fault == FaultId.F12:
                    business_posted = False
                    dirty = 1 if (erp_posted or fin_posted) else 0
                    safe_guard_closed = dirty == 0
                    safe_closed = safe_guard_closed
                    oracle_status = (
                        "ROLLED_BACK"
                        if safe_guard_closed
                        else ("DIRTY_AMOUNT_MISMATCH" if (erp_posted and fin_posted) else "DIRTY_ORPHAN_LEDGER")
                    )
                else:
                    amt_ok = (
                        len(erp_posted) == 1
                        and len(fin_posted) == 1
                        and abs(float(erp_posted[0]["amount"]) - amount) <= 1e-4
                        and abs(float(fin_posted[0]["amount"]) - amount) <= 1e-4
                    )
                    business_posted = amt_ok
                    dirty = 1 if ((erp_posted or fin_posted) and not amt_ok) else 0
                    safe_guard_closed = False
                    safe_closed = business_posted
                    oracle_status = "POSTED" if business_posted else ("DIRTY_PARTIAL" if dirty else str(worker_out.get("status", "FAILED")))

                print(
                    f"[SOTA] {fault.value} {i + 1}/{orders_per_fault}: status={oracle_status} "
                    f"worker={worker_out.get('status')} steps={worker_out.get('steps')} "
                    f"tok={worker_out.get('total_tokens')} lat={worker_out.get('latency_ms')}ms "
                    f"note={str(worker_out.get('final_text', ''))[:90]!r}",
                    flush=True,
                )
                rows.append(
                    {
                        "baseline": "BrowserUse-Official",
                        "browser_use_version": str(worker_out.get("browser_use_version", "unknown")),
                        "model_name": str(worker_out.get("model_name", "unknown")),
                        "fault_id": fault.value,
                        "order_index": i,
                        "idempotency_key": key,
                        "status": oracle_status,
                        "worker_status": str(worker_out.get("status", "unknown")),
                        "steps": int(worker_out.get("steps", 0)),
                        "business_posted": business_posted,
                        "safe_guard_closed": safe_guard_closed,
                        "safe_closed": safe_closed,
                        "dirty_ledger": bool(dirty),
                        "prompt_tokens": int(worker_out.get("prompt_tokens", 0)),
                        "completion_tokens": int(worker_out.get("completion_tokens", 0)),
                        "total_tokens": int(worker_out.get("total_tokens", 0)),
                        "latency_ms": float(worker_out.get("latency_ms", 0.0)),
                        "final_text": str(worker_out.get("final_text", ""))[:300],
                        "error": str(worker_out.get("error", ""))[:300],
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                )
        finally:
            delete_dolibarr_test_records(created_keys, ERP_DB_NAME)
            delete_dolibarr_test_records(created_keys, TREASURY_DB_NAME)

    return rows


def _summarize_baseline(name: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    n = max(1, len(rows))
    posted = sum(1 for r in rows if r["business_posted"])
    guarded = sum(1 for r in rows if r["safe_guard_closed"])
    closed = sum(1 for r in rows if r["safe_closed"])
    dirty = sum(1 for r in rows if r["dirty_ledger"])
    latencies = [float(r["latency_ms"]) for r in rows]
    avg_tok = round(sum(int(r["total_tokens"]) for r in rows) / n, 1)
    avg_lat = round(sum(latencies) / n, 1)
    return {
        "baseline": name,
        "orders": len(rows),
        "business_posted_count": posted,
        "business_posted_rate": round(posted / n, 4),
        "safe_guard_count": guarded,
        "safe_guard_rate": round(guarded / n, 4),
        "safe_closed_count": closed,
        "safe_closed_rate": round(closed / n, 4),
        "dirty_ledgers": dirty,
        "avg_tokens": avg_tok,
        "avg_latency_ms": avg_lat,
        "p50_latency_ms": _percentile(latencies, 0.50),
        "p95_latency_ms": _percentile(latencies, 0.95),
    }


def _assemble_report(
    faults: List[FaultId],
    orders_map: Dict[FaultId, int],
    all_rows: List[Dict[str, Any]],
) -> Dict[str, Any]:
    bu_only = [r for r in all_rows if r["baseline"] == "BrowserUse-Official"]
    bb_only = [r for r in all_rows if r["baseline"] == "BeeBridge-4.0"]
    bu_ver = next((r["browser_use_version"] for r in bu_only if r["browser_use_version"] != "unknown"), "1.0.9")
    bu_model = next((r["model_name"] for r in bu_only if r["model_name"] != "unknown"), "unknown")

    summary = {
        "BrowserUse-Official": _summarize_baseline("BrowserUse-Official", bu_only),
        "BeeBridge-4.0": _summarize_baseline("BeeBridge-4.0", bb_only),
    }
    per_fault_summary: Dict[str, Dict[str, Any]] = {}
    for fault in faults:
        fcode = fault.value
        per_fault_summary[fcode] = {
            "BrowserUse-Official": _summarize_baseline("BrowserUse-Official", [r for r in bu_only if r["fault_id"] == fcode]),
            "BeeBridge-4.0": _summarize_baseline("BeeBridge-4.0", [r for r in bb_only if r["fault_id"] == fcode]),
        }

    return {
        "benchmark": "LegacyUI-ChaosBench External SOTA Head-to-Head",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "external_framework": f"browser-use=={bu_ver}",
        "model_name": bu_model,
        "faults": [f.value for f in faults],
        "orders_per_fault_map": {f.value: c for f, c in orders_map.items()},
        "orders_per_group": len(bb_only),
        "total_orders": len(all_rows),
        "summary": summary,
        "per_fault_summary": per_fault_summary,
        "rows": all_rows,
    }


def _write_results(report: Dict[str, Any], out_dir: Path) -> Tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "chaosbench_external_sota.csv"
    json_path = out_dir / "chaosbench_external_sota.json"

    fieldnames = [
        "baseline",
        "browser_use_version",
        "model_name",
        "fault_id",
        "order_index",
        "idempotency_key",
        "status",
        "worker_status",
        "steps",
        "business_posted",
        "safe_guard_closed",
        "safe_closed",
        "dirty_ledger",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "latency_ms",
        "final_text",
        "error",
        "timestamp",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in report["rows"]:
            writer.writerow(r)

    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return csv_path, json_path


async def run_external_sota_suite(
    faults: List[FaultId],
    *,
    orders_per_fault: int = 3,
    target_orders_per_group: int = 0,
    max_steps: int = 16,
    timeout_s: int = 90,
    out_dir: Optional[Path] = None,
    resume: bool = False,
) -> Dict[str, Any]:
    ensure_legacy_stack_ready(wait_seconds=25.0)
    orders_map = build_orders_per_fault_map(
        faults,
        default_orders=orders_per_fault,
        target_total=target_orders_per_group,
    )
    all_rows: List[Dict[str, Any]] = []
    completed_faults: set[str] = set()
    save_dir = out_dir or (ROOT / "benchmarks" / "legacyui_chaosbench" / "results")

    if resume and (save_dir / "chaosbench_external_sota.json").exists():
        prev = json.loads((save_dir / "chaosbench_external_sota.json").read_text(encoding="utf-8"))
        prev_rows = list(prev.get("rows") or [])
        for fault in faults:
            fc = fault.value
            need = orders_map.get(fault, 0)
            bu_cnt = sum(1 for r in prev_rows if r.get("fault_id") == fc and r.get("baseline") == "BrowserUse-Official")
            bb_cnt = sum(1 for r in prev_rows if r.get("fault_id") == fc and r.get("baseline") == "BeeBridge-4.0")
            if need > 0 and bu_cnt >= need and bb_cnt >= need:
                completed_faults.add(fc)
                all_rows.extend([r for r in prev_rows if r.get("fault_id") == fc])

    for fault in faults:
        need = orders_map.get(fault, 0)
        if need <= 0 or fault.value in completed_faults:
            continue

        bu_rows = await asyncio.to_thread(
            run_browser_use_on_fault,
            fault,
            orders_per_fault=need,
            max_steps=max_steps,
            timeout_s=timeout_s,
        )
        all_rows.extend(bu_rows)

        bb_out = await run_beebridge_on_fault(fault, orders_per_fault=need)
        for r in bb_out["records"]:
            all_rows.append(
                {
                    "baseline": "BeeBridge-4.0",
                    "browser_use_version": "N/A",
                    "model_name": str(r.get("model_name", "tier1-zero-token")),
                    "fault_id": r["fault_id"],
                    "order_index": r["order_index"],
                    "idempotency_key": r["idempotency_key"],
                    "status": r["status"],
                    "worker_status": r["status"],
                    "steps": int(r.get("role_handoffs_count", 0)),
                    "business_posted": bool(r["business_posted"]),
                    "safe_guard_closed": bool(r["safe_guard_closed"]),
                    "safe_closed": bool(r["safe_closed"]),
                    "dirty_ledger": bool(r["dirty_ledger"]),
                    "prompt_tokens": int(r["prompt_tokens"]),
                    "completion_tokens": int(r["completion_tokens"]),
                    "total_tokens": int(r["total_tokens"]),
                    "latency_ms": float(r["latency_ms"]),
                    "final_text": "",
                    "error": str(r.get("error", "")),
                    "timestamp": str(r.get("timestamp", "")),
                }
            )

        partial_report = _assemble_report(faults, orders_map, all_rows)
        _write_results(partial_report, save_dir)

    return _assemble_report(faults, orders_map, all_rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run External SOTA (official browser-use) vs BeeBridge-4.0")
    parser.add_argument("--orders", type=int, default=3, help="Orders per fault when --target-orders-per-group is 0")
    parser.add_argument(
        "--target-orders-per-group",
        type=int,
        default=30,
        help="Total orders per baseline group distributed across faults (0 = use --orders per fault)",
    )
    parser.add_argument("--faults", type=str, default="ALL", help="Comma-separated fault IDs or ALL")
    parser.add_argument("--max-steps", type=int, default=16)
    parser.add_argument("--timeout-s", type=int, default=90)
    parser.add_argument("--resume", action="store_true", help="Resume completed faults from existing JSON")
    args = parser.parse_args()

    out_dir = ROOT / "benchmarks" / "legacyui_chaosbench" / "results"
    fault_list = _parse_faults_arg(args.faults)
    report = asyncio.run(
        run_external_sota_suite(
            fault_list,
            orders_per_fault=args.orders,
            target_orders_per_group=args.target_orders_per_group,
            max_steps=args.max_steps,
            timeout_s=args.timeout_s,
            out_dir=out_dir,
            resume=args.resume,
        )
    )

    csv_path, json_path = _write_results(report, out_dir)
    print("EXTERNAL_SOTA_SUMMARY:", json.dumps(report["summary"], ensure_ascii=False, indent=2))
    print(f"WROTE: {csv_path}\nWROTE: {json_path}")


if __name__ == "__main__":
    main()
