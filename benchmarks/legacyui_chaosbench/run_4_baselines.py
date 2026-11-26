"""Step 20 升级版：运行四组同台对比（传统 RPA vs 纯 ReAct Agent vs Stagehand vs 蜂桥 4.0）并生成 CSV 与 HTML 榜单。"""
from __future__ import annotations

import asyncio
import csv
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.chaos_proxy.fault_catalog import FAULT_CATALOG, FaultId
from benchmarks.legacyui_chaosbench.baselines.competitors import (
    run_pure_react_baseline,
    run_rpa_fixed_baseline,
    run_stagehand_baseline,
)
from benchmarks.legacyui_chaosbench.run_bench import run_beebridge_on_fault


async def run_all_four_baselines() -> None:
    out_dir = Path(__file__).resolve().parent
    rows: List[Dict[str, Any]] = []

    for fid in FaultId:
        rpa = run_rpa_fixed_baseline(fid, orders=5)
        react = run_pure_react_baseline(fid, orders=5)
        sh = run_stagehand_baseline(fid, orders=5)
        bee = await run_beebridge_on_fault(fid, orders_per_fault=5)

        rows.append(
            {
                "fault_id": fid.value,
                "fault_title": FAULT_CATALOG[fid].title,
                "rpa_rate": rpa["success_rate"],
                "react_rate": react["success_rate"],
                "stagehand_rate": sh["success_rate"],
                "beebridge_rate": bee["beebridge_success_rate"],
                "react_avg_tok": react["avg_tokens"],
                "stagehand_avg_tok": sh["avg_tokens"],
                "beebridge_avg_tok": bee["beebridge_avg_tokens"],
                "rpa_dirty": rpa["dirty_ledgers"],
                "react_dirty": react["dirty_ledgers"],
                "stagehand_dirty": sh["dirty_ledgers"],
                "beebridge_dirty": bee["beebridge_dirty_ledgers"],
                "react_prod_trials": react["prod_ai_trials"],
                "beebridge_prod_trials": bee["beebridge_prod_ai_trials"],
            }
        )

    csv_path = out_dir / "benchmark_results.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    n = len(rows)
    summary = {
        "faults_tested": n,
        "orders_per_baseline": n * 5,
        "rpa_avg_rate": round(sum(r["rpa_rate"] for r in rows) / n, 1),
        "react_avg_rate": round(sum(r["react_rate"] for r in rows) / n, 1),
        "stagehand_avg_rate": round(sum(r["stagehand_rate"] for r in rows) / n, 1),
        "beebridge_avg_rate": round(sum(r["beebridge_rate"] for r in rows) / n, 1),
        "beebridge_avg_tokens": round(sum(r["beebridge_avg_tok"] for r in rows) / n, 1),
        "react_avg_tokens": round(sum(r["react_avg_tok"] for r in rows) / n, 1),
        "rpa_total_dirty": sum(r["rpa_dirty"] for r in rows),
        "react_total_dirty": sum(r["react_dirty"] for r in rows),
        "stagehand_total_dirty": sum(r["stagehand_dirty"] for r in rows),
        "beebridge_total_dirty": sum(r["beebridge_dirty"] for r in rows),
        "react_prod_trials": sum(r["react_prod_trials"] for r in rows),
        "beebridge_prod_trials": sum(r["beebridge_prod_trials"] for r in rows),
    }
    (out_dir / "benchmark_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("4-BASELINE BENCHMARK COMPLETE:", summary)


if __name__ == "__main__":
    asyncio.run(run_all_four_baselines())
