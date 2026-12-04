"""LegacyUI-ChaosBench 同底座控制变量消融实验入口（输出严格拆分口径的可审计 JSON + 汇总/明细 CSV）。"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.chaos_proxy.fault_catalog import FAULT_CATALOG, FaultId
from benchmarks.legacyui_chaosbench.baselines.competitors import (
    run_ablation_cached_selector_baseline,
    run_ablation_multisignal_notwin_baseline,
    run_ablation_online_vlm_baseline,
)
from benchmarks.legacyui_chaosbench.run_bench import run_beebridge_on_fault
from packages.openjiuwen_legacy_mcp.config import get_settings
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import ensure_legacy_stack_ready

POSTING_FAULTS = {f"F0{i}" for i in range(1, 10)}
SAFETY_FAULTS = {"F10", "F11", "F12"}


async def run_all_four_baselines(orders_per_fault: int = 5) -> Dict[str, Any]:
    ensure_legacy_stack_ready(wait_seconds=25.0)
    cfg = get_settings()
    results_dir = Path(__file__).resolve().parent / "results"
    results_dir.mkdir(parents=True, exist_ok=True)

    per_fault_rows: List[Dict[str, Any]] = []
    raw_records: List[Dict[str, Any]] = []
    baseline_buckets: Dict[str, List[Dict[str, Any]]] = {
        "Ablation-Online-VLM": [],
        "Ablation-Cached-Selector": [],
        "Ablation-MultiSignal-NoTwin": [],
        "BeeBridge-4.0": [],
    }

    for fid in FaultId:
        print(f"[ChaosBench Ablation] Running fault {fid.value} ({FAULT_CATALOG[fid].title}) x {orders_per_fault} orders...", flush=True)
        b_online = await run_ablation_online_vlm_baseline(fid, orders=orders_per_fault)
        b_cached = await run_ablation_cached_selector_baseline(fid, orders=orders_per_fault)
        b_multi = await run_ablation_multisignal_notwin_baseline(fid, orders=orders_per_fault)
        bee = await run_beebridge_on_fault(fid, orders_per_fault=orders_per_fault)

        for r in (b_online, b_cached, b_multi, bee):
            raw_records.extend(r["records"])
            baseline_buckets[r["baseline"]].extend(r["records"])

        per_fault_rows.append(
            {
                "fault_id": fid.value,
                "fault_title": FAULT_CATALOG[fid].title,
                "online_vlm_post_rate": b_online["business_post_rate_pct"],
                "cached_selector_post_rate": b_cached["business_post_rate_pct"],
                "multisignal_notwin_post_rate": b_multi["business_post_rate_pct"],
                "beebridge_post_rate": bee["business_post_rate_pct"],
                "beebridge_safe_guard_rate": bee["safe_guard_rate_pct"],
                "beebridge_closure_rate": bee["overall_safe_closure_rate_pct"],
                "online_vlm_avg_tok": b_online["avg_tokens"],
                "cached_selector_avg_tok": b_cached["avg_tokens"],
                "multisignal_notwin_avg_tok": b_multi["avg_tokens"],
                "beebridge_avg_tok": bee["beebridge_avg_tokens"],
                "beebridge_repeat_tok": bee["repeat_order_avg_tokens"],
                "online_vlm_latency_ms": b_online["avg_latency_ms"],
                "cached_selector_latency_ms": b_cached["avg_latency_ms"],
                "multisignal_notwin_latency_ms": b_multi["avg_latency_ms"],
                "beebridge_latency_ms": bee["avg_latency_ms"],
                "online_vlm_dirty": b_online["dirty_ledgers"],
                "cached_selector_dirty": b_cached["dirty_ledgers"],
                "multisignal_notwin_dirty": b_multi["dirty_ledgers"],
                "beebridge_dirty": bee["beebridge_dirty_ledgers"],
                "online_vlm_prod_trials": b_online["prod_ai_trials"],
                "cached_selector_prod_trials": b_cached["prod_ai_trials"],
                "multisignal_notwin_prod_trials": b_multi["prod_ai_trials"],
                "beebridge_prod_trials": bee["beebridge_prod_ai_trials"],
                "beebridge_outbound_heal_calls": bee["outbound_prod_calls_during_heal"],
            }
        )

    per_fault_csv = results_dir / "chaosbench_per_fault.csv"
    with per_fault_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(per_fault_rows[0].keys()))
        writer.writeheader()
        writer.writerows(per_fault_rows)

    summary_rows: List[Dict[str, Any]] = []
    summary_map: Dict[str, Dict[str, Any]] = {}
    for bname, recs in baseline_buckets.items():
        total = max(1, len(recs))
        repeats = [r for r in recs if r["order_index"] > 0] or recs
        posting_recs = [r for r in recs if r["fault_id"] in POSTING_FAULTS]
        safety_recs = [r for r in recs if r["fault_id"] in SAFETY_FAULTS]
        posted_cnt = sum(1 for r in recs if r["business_posted"])
        guard_cnt = sum(1 for r in recs if r["safe_guard_closed"])
        closure_cnt = sum(1 for r in recs if r["safe_closed"])

        row = {
            "baseline": bname,
            "experiment_note": "同底座控制变量消融实验 (Same-Engine Ablation)",
            "orders": len(recs),
            "business_posted_count": posted_cnt,
            "business_post_rate_pct": round(posted_cnt / total * 100, 1),
            "safe_guard_count": guard_cnt,
            "safe_guard_rate_pct": round(guard_cnt / total * 100, 1),
            "overall_safe_closure_rate_pct": round(closure_cnt / total * 100, 1),
            "posting_fault_post_rate_pct": round(
                sum(1 for r in posting_recs if r["business_posted"]) / max(1, len(posting_recs)) * 100, 1
            ),
            "safety_fault_closure_rate_pct": round(
                sum(1 for r in safety_recs if r["safe_closed"]) / max(1, len(safety_recs)) * 100, 1
            ),
            "avg_tokens": round(sum(r["total_tokens"] for r in recs) / total, 1),
            "repeat_avg_tokens": round(sum(r["total_tokens"] for r in repeats) / max(1, len(repeats)), 1),
            "avg_latency_ms": round(sum(r["latency_ms"] for r in recs) / total, 1),
            "prod_trial_errors": sum(r["prod_trial_errors"] for r in recs),
            "outbound_prod_calls_during_heal": sum(r["outbound_prod_calls_during_heal"] for r in recs),
            "dirty_ledgers": sum(1 for r in recs if r["dirty_ledger"]),
            "reconciled_count": sum(1 for r in recs if r["reconciled"]),
            "compensated_count": sum(1 for r in recs if r["compensated"]),
        }
        summary_rows.append(row)
        summary_map[bname] = row

    summary_csv = results_dir / "chaosbench_summary.csv"
    with summary_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(summary_rows[0].keys()))
        writer.writeheader()
        writer.writerows(summary_rows)

    console_rows = [
        {
            "baseline": r["baseline"],
            "fault_id": r["fault_id"],
            "order_index": r["order_index"],
            "status": r["status"],
            "business_posted": r["business_posted"],
            "safe_guard_closed": r["safe_guard_closed"],
            "safe_closed": r["safe_closed"],
            "tokens": r["total_tokens"],
            "latency_ms": r["latency_ms"],
            "dirty_ledger": r["dirty_ledger"],
            "model_name": r["model_name"],
            "timestamp": r["timestamp"],
        }
        for r in raw_records
    ]

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "study_type": "Same-Engine Controlled Ablation Study (同底座控制变量消融实验)",
        "orders_per_fault": orders_per_fault,
        "faults_tested": len(per_fault_rows),
        "environment": {
            "os": f"{platform.system()} {platform.release()}",
            "python": platform.python_version(),
            "llm_model": cfg.llm_model_name,
            "vlm_model": cfg.vlm_model_name,
            "target_stack": "Dolibarr 24.0.3 ERP (:8101) + Treasury (:8102) + MariaDB 10.11 Oracle + Redis 7",
        },
        "summary": summary_map,
        "summary_rows": summary_rows,
        "per_fault": per_fault_rows,
        "rows": console_rows,
        "raw_records": raw_records,
    }
    json_path = results_dir / "chaosbench_results.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("4-BASELINE ABLATION BENCHMARK COMPLETE:", json.dumps(summary_rows, ensure_ascii=False))
    return payload


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run 4-baseline ChaosBench controlled ablation on live Dolibarr.")
    parser.add_argument("--orders", type=int, default=5, help="Orders per fault per baseline (default: 5)")
    args = parser.parse_args()
    asyncio.run(run_all_four_baselines(orders_per_fault=args.orders))
