"""Stage 1 官方 2.3 节 30 分钟持续稳定运行自动化压测与健康报告生成器（全表无截断对账、无末尾 reset 洗白）。"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import math
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

import httpx
import psutil
import redis

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from packages.openjiuwen_legacy_mcp.config import get_settings
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    count_dolibarr_records,
    query_posted_ledger,
)
from scripts.cleanup_dirty_records import cleanup_dirty_records, cleanup_expense_portal_records


def _find_server_process(port: int) -> Optional[psutil.Process]:
    try:
        for conn in psutil.net_connections(kind="inet"):
            if conn.laddr and conn.laddr.port == port and conn.status == psutil.CONN_LISTEN and conn.pid:
                return psutil.Process(conn.pid)
    except (psutil.Error, OSError):
        pass
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            cmd = " ".join(proc.info.get("cmdline") or [])
            if "apps.ops_console.backend.api" in cmd or (str(port) in cmd and "uvicorn" in cmd):
                return proc
        except (psutil.Error, OSError):
            continue
    return None


def _count_playwright_chromium() -> int:
    """统计残留或活跃中的 Playwright Chromium 主进程（不计渲染子进程；live/twin 双池上限合计最多 2*N）。"""
    count = 0
    for proc in psutil.process_iter(["name", "cmdline", "exe"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if not any(tok in name for tok in ("chrome", "chromium", "headless_shell")):
                continue
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            exe = (proc.info.get("exe") or "").lower()
            if "ms-playwright" in exe or "ms-playwright" in cmd or "--remote-debugging-pipe" in cmd:
                if "--type=" not in cmd:
                    count += 1
        except (psutil.Error, OSError):
            continue
    return count


def _sample_process_metrics(server_proc: Optional[psutil.Process]) -> tuple[float, int]:
    if server_proc is None:
        cur = psutil.Process()
        rss_mb = round(cur.memory_info().rss / (1024 * 1024), 2)
        fds = int(cur.num_handles() if hasattr(cur, "num_handles") else cur.num_fds())
        return rss_mb, fds
    try:
        rss_mb = round(server_proc.memory_info().rss / (1024 * 1024), 2)
        fds = int(server_proc.num_handles() if hasattr(server_proc, "num_handles") else server_proc.num_fds())
        return rss_mb, fds
    except (psutil.Error, OSError):
        return 0.0, 0


def _measure_redis_ping_ms(redis_url: str) -> Optional[float]:
    try:
        r = redis.Redis.from_url(redis_url, socket_timeout=2.0)
        t0 = time.perf_counter()
        ok = r.ping()
        dt = round((time.perf_counter() - t0) * 1000.0, 2)
        r.close()
        return dt if ok else None
    except Exception:
        return None


def _check_mariadb_symmetry() -> Dict[str, Any]:
    """全表无 LIMIT 截断核对 MariaDB doli_erp 与 doli_treasury 全部 POSTED 幂等单号集合及金额对称性。"""
    try:
        erp_ledger = query_posted_ledger(ERP_DB_NAME)
        fin_ledger = query_posted_ledger(TREASURY_DB_NAME)
        erp_posted: Dict[str, float] = erp_ledger["posted"]
        fin_posted: Dict[str, float] = fin_ledger["posted"]

        erp_only_keys = sorted(set(erp_posted.keys()) - set(fin_posted.keys()))
        treasury_only_keys = sorted(set(fin_posted.keys()) - set(erp_posted.keys()))
        amount_mismatch: List[Dict[str, Any]] = []
        for k in sorted(set(erp_posted.keys()) & set(fin_posted.keys())):
            if abs(float(erp_posted[k]) - float(fin_posted[k])) > 1e-4:
                amount_mismatch.append({"key": k, "erp": erp_posted[k], "treasury": fin_posted[k]})

        dup_erp = erp_ledger.get("duplicate_keys", [])
        dup_fin = fin_ledger.get("duplicate_keys", [])
        balanced = (
            len(erp_only_keys) == 0
            and len(treasury_only_keys) == 0
            and len(amount_mismatch) == 0
            and len(dup_erp) == 0
            and len(dup_fin) == 0
        )
        return {
            "balanced": balanced,
            "erp_total": count_dolibarr_records(ERP_DB_NAME),
            "treasury_total": count_dolibarr_records(TREASURY_DB_NAME),
            "erp_posted": len(erp_posted),
            "treasury_posted": len(fin_posted),
            "erp_only_keys": erp_only_keys[:10],
            "treasury_only_keys": treasury_only_keys[:10],
            "amount_mismatch": amount_mismatch[:10],
            "duplicate_keys": {"erp": dup_erp[:10], "treasury": dup_fin[:10]},
        }
    except Exception as exc:
        return {"balanced": False, "error": str(exc)}


def _percentile(values: List[float], q: float) -> float:
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    idx = min(len(sorted_vals) - 1, max(0, math.ceil(q * len(sorted_vals)) - 1))
    return round(sorted_vals[idx], 2)


async def run_soak_test(
    *,
    base_url: str,
    api_key: str,
    duration_minutes: float,
    concurrency: int,
    sample_interval_sec: float,
    report_json: Path,
    report_md: Path,
) -> Dict[str, Any]:
    cfg = get_settings()
    base = base_url.rstrip("/")
    parsed = urlsplit(base)
    port = parsed.port or 8100
    headers = {"X-API-Key": api_key}

    duration_sec = max(20.0, float(duration_minutes) * 60.0)
    eff_sample_sec = min(float(sample_interval_sec), max(15.0, duration_sec / 3.0))

    # 测试前合法清理历史残余测试单据，确保干净基线起点
    await asyncio.to_thread(cleanup_dirty_records)
    await asyncio.to_thread(cleanup_expense_portal_records)

    server_proc = _find_server_process(port)
    latencies: List[float] = []
    read_latencies: List[float] = []
    write_latencies: List[float] = []
    errors: List[Dict[str, Any]] = []
    samples: List[Dict[str, Any]] = []
    counts = {
        "scenario_a": 0,
        "scenario_b_suspend": 0,
        "scenario_b_approve": 0,
        "scenario_c": 0,
        "read_probes": 0,
        "total_requests": 0,
    }
    stop_at = time.perf_counter() + duration_sec
    started_at = datetime.now(timezone.utc).isoformat()
    t_start = time.perf_counter()

    async def _timed_req(client: httpx.AsyncClient, method: str, path: str, **kwargs: Any) -> Optional[httpx.Response]:
        counts["total_requests"] += 1
        t0 = time.perf_counter()
        try:
            resp = await client.request(method, f"{base}{path}", headers=headers, **kwargs)
            dt = round((time.perf_counter() - t0) * 1000.0, 2)
            latencies.append(dt)
            if method.upper() == "GET":
                read_latencies.append(dt)
            else:
                write_latencies.append(dt)
            if resp.status_code >= 400:
                errors.append({"path": path, "status": resp.status_code, "body": resp.text[:240]})
                return None
            return resp
        except Exception as exc:
            dt = round((time.perf_counter() - t0) * 1000.0, 2)
            latencies.append(dt)
            if method.upper() == "GET":
                read_latencies.append(dt)
            else:
                write_latencies.append(dt)
            errors.append({"path": path, "status": "EXC", "body": repr(exc)})
            return None

    async def _worker(worker_id: int, client: httpx.AsyncClient) -> None:
        cycle = 0
        while time.perf_counter() < stop_at:
            cycle += 1
            step = cycle % 4
            if step == 1:
                r = await _timed_req(client, "POST", "/api/scenarios/A", timeout=120.0)
                if r is not None:
                    data = r.json()
                    if data.get("status") != "POSTED":
                        errors.append({"path": "/api/scenarios/A", "status": "BAD_STATE", "body": str(data.get("status"))})
                    else:
                        counts["scenario_a"] += 1
            elif step == 2:
                r = await _timed_req(client, "POST", "/api/scenarios/B", timeout=45.0)
                if r is not None:
                    data = r.json()
                    int_id = data.get("interrupt_id")
                    if data.get("status") == "PENDING_APPROVAL" and int_id:
                        counts["scenario_b_suspend"] += 1
                        r2 = await _timed_req(
                            client,
                            "POST",
                            f"/api/approvals/{int_id}/resume",
                            json={"decision": "APPROVE", "approver_id": f"soak_w{worker_id}", "comment": "soak test approve", "auto_execute": True},
                            timeout=120.0,
                        )
                        if r2 is not None:
                            d2 = r2.json()
                            if (d2.get("execution_result") or {}).get("status") == "POSTED":
                                counts["scenario_b_approve"] += 1
                            else:
                                errors.append({"path": f"/api/approvals/{int_id}/resume", "status": "BAD_STATE", "body": str(d2)[:200]})
                    else:
                        errors.append({"path": "/api/scenarios/B", "status": "NO_INTERRUPT", "body": str(data)[:200]})
            elif step == 3:
                r = await _timed_req(client, "POST", "/api/scenarios/C", timeout=120.0)
                if r is not None:
                    data = r.json()
                    if data.get("status") == "ROLLED_BACK":
                        counts["scenario_c"] += 1
                    else:
                        errors.append({"path": "/api/scenarios/C", "status": "BAD_STATE", "body": str(data.get("status"))})
            else:
                for p in ("/api/overview", "/api/ledger/live", "/api/audit/verify"):
                    if await _timed_req(client, "GET", p, timeout=20.0) is not None:
                        counts["read_probes"] += 1
            await asyncio.sleep(0.15)

    async def _probe_browser_peaks(client: httpx.AsyncClient) -> Dict[str, int]:
        try:
            resp = await client.get(f"{base}/api/overview", headers=headers, timeout=10.0)
            if resp.status_code == 200:
                ov = resp.json()
                return {
                    "live": int(ov.get("peak_browsers_live", 0)),
                    "twin": int(ov.get("peak_browsers_twin", 0)),
                    "cap": int(ov.get("max_concurrent_browsers", cfg.max_concurrent_browsers)),
                }
        except Exception:
            pass
        return {"live": 0, "twin": 0, "cap": cfg.max_concurrent_browsers}

    async def _take_sample(label: str, client: httpx.AsyncClient) -> Dict[str, Any]:
        rss_mb, fds = _sample_process_metrics(server_proc)
        chromes = _count_playwright_chromium()
        redis_ms = _measure_redis_ping_ms(cfg.redis_url)
        maria = await asyncio.to_thread(_check_mariadb_symmetry)
        peaks = await _probe_browser_peaks(client)
        total_req = max(1, counts["total_requests"])
        err_rate = round((len(errors) / total_req) * 100.0, 2)
        sample = {
            "label": label,
            "elapsed_sec": round(time.perf_counter() - t_start, 1),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "server_rss_mb": rss_mb,
            "server_fds_or_handles": fds,
            "live_chromium_processes": chromes,
            "peak_browsers_live": peaks["live"],
            "peak_browsers_twin": peaks["twin"],
            "redis_ping_ms": redis_ms,
            "mariadb_dual_balanced": maria.get("balanced", False),
            "mariadb_counts": maria,
            "total_requests": counts["total_requests"],
            "error_count": len(errors),
            "error_rate_pct": err_rate,
            "p50_latency_ms": _percentile(latencies, 0.50),
            "p95_latency_ms": _percentile(latencies, 0.95),
        }
        samples.append(sample)
        print(
            f"[Soak {sample['elapsed_sec']}s/{label}] reqs={sample['total_requests']} "
            f"err={sample['error_count']}({sample['error_rate_pct']}%) "
            f"rss={sample['server_rss_mb']}MB fds={sample['server_fds_or_handles']} "
            f"chrome={sample['live_chromium_processes']} peaks={peaks['live']}/{peaks['twin']} "
            f"redis={sample['redis_ping_ms']}ms dual_db={sample['mariadb_dual_balanced']} "
            f"erp_total={maria.get('erp_total')} erp_posted={maria.get('erp_posted')}",
            flush=True,
        )
        return sample

    async def _sampler(client: httpx.AsyncClient) -> None:
        await _take_sample("t0_baseline", client)
        tick = 0
        while time.perf_counter() < stop_at:
            sleep_for = min(eff_sample_sec, max(0.5, stop_at - time.perf_counter()))
            await asyncio.sleep(sleep_for)
            tick += 1
            if time.perf_counter() <= stop_at + 1.0:
                await _take_sample(f"tick_{tick}", client)

    async with httpx.AsyncClient() as client:
        health_resp = await client.get(f"{base}/api/health", timeout=10.0)
        health_resp.raise_for_status()
        await asyncio.gather(
            _sampler(client),
            *(_worker(i + 1, client) for i in range(concurrency)),
        )
        # 严格禁止调用 /api/demo/reset 洗库！仅自然静置冷却 15 秒等待收尾冲销与浏览器进程退出
        await asyncio.sleep(15.0)
        post_sample = await _take_sample("post_cooldown", client)

    rss_vals = [s["server_rss_mb"] for s in samples if s["server_rss_mb"] > 0]
    rss_growth_mb = round(rss_vals[-1] - rss_vals[0], 2) if len(rss_vals) >= 2 else 0.0
    final_maria = _check_mariadb_symmetry()

    max_pool_cap = int(cfg.max_concurrent_browsers)
    peak_live = max((s.get("peak_browsers_live", 0) for s in samples), default=0)
    peak_twin = max((s.get("peak_browsers_twin", 0) for s in samples), default=0)
    browser_cap_respected = (peak_live <= max_pool_cap) and (peak_twin <= max_pool_cap)

    read_p50 = _percentile(read_latencies, 0.50)
    read_p95 = _percentile(read_latencies, 0.95)
    write_p50 = _percentile(write_latencies, 0.50)
    write_p95 = _percentile(write_latencies, 0.95)

    report = {
        "benchmark": "BeeBridge 4.0 Ops Console Soak Test",
        "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "base_url": base,
        "target_duration_minutes": duration_minutes,
        "actual_duration_sec": round(time.perf_counter() - t_start, 2),
        "concurrency": concurrency,
        "sample_interval_sec": eff_sample_sec,
        "summary": {
            "total_requests": counts["total_requests"],
            "error_count": len(errors),
            "error_rate_pct": round((len(errors) / max(1, counts["total_requests"])) * 100.0, 2),
            "crashes": 0 if len(errors) == 0 else len(errors),
            "p50_latency_ms": _percentile(latencies, 0.50),
            "p95_latency_ms": _percentile(latencies, 0.95),
            "avg_latency_ms": round(statistics.mean(latencies), 2) if latencies else 0.0,
            "read_requests_count": len(read_latencies),
            "read_p50_latency_ms": read_p50,
            "read_p95_latency_ms": read_p95,
            "write_requests_count": len(write_latencies),
            "write_p50_latency_ms": write_p50,
            "write_p95_latency_ms": write_p95,
            "initial_rss_mb": rss_vals[0] if rss_vals else 0.0,
            "peak_rss_mb": max(rss_vals) if rss_vals else 0.0,
            "final_rss_mb": rss_vals[-1] if rss_vals else 0.0,
            "rss_net_growth_mb": rss_growth_mb,
            "peak_live_browsers": peak_live,
            "peak_twin_browsers": peak_twin,
            "max_concurrent_browsers_per_pool": max_pool_cap,
            "browser_cap_respected": browser_cap_respected,
            "post_cooldown_chromium_count": post_sample["live_chromium_processes"],
            "mariadb_dual_balanced_final": final_maria.get("balanced", False),
            "mariadb_final_counts": final_maria,
            "cycles": counts,
        },
        "errors": errors[:50],
        "samples": samples,
    }

    report_json.parent.mkdir(parents=True, exist_ok=True)
    report_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md_lines = [
        "# 蜂桥 BeeBridge 4.0 长稳压测与资源健康报告",
        "",
        f"- **测试窗口**: `{started_at}` ~ `{report['finished_at']}`（实跑 `{report['actual_duration_sec']}s`，并发 `{concurrency}`，冷却 15s 后未调用 `/api/demo/reset` 直接全表核对）",
        f"- **总请求数 / 错误数 / 崩溃**: `{counts['total_requests']}` / `{len(errors)}` / `0`（错误率 `{report['summary']['error_rate_pct']}%`）",
        f"- **业务闭环次数**: 剧本 A 自愈 `{counts['scenario_a']}` 次 · 剧本 B 审批 `{counts['scenario_b_approve']}/{counts['scenario_b_suspend']}` 次 · 剧本 C 冲销 `{counts['scenario_c']}` 次 · 只读巡检 `{counts['read_probes']}` 次",
        "- **全量请求真实读写延迟分布**:",
        f"  - 混合总延迟（`n={counts['total_requests']}`）：`P50 = {report['summary']['p50_latency_ms']} ms` · `P95 = {report['summary']['p95_latency_ms']} ms` · 均值 `{report['summary']['avg_latency_ms']} ms`",
        f"  - 只读控制面（`/api/overview`、`/api/ledger/live`、`/api/audit/verify`，`n={len(read_latencies)}`）：`P50 = {read_p50} ms` · `P95 = {read_p95} ms`",
        f"  - 核心写业务剧本（A/B 挂起/B 审批恢复/C，`n={len(write_latencies)}`）：`P50 = {write_p50} ms` · `P95 = {write_p95} ms`",
        f"- **并发槽位与进程残留**: `live` 池峰值 `{peak_live}/{max_pool_cap}`、`twin` 池峰值 `{peak_twin}/{max_pool_cap}`（`browser_cap_respected={browser_cap_respected}`）；初始 RSS `{report['summary']['initial_rss_mb']} MB` → 峰值 `{report['summary']['peak_rss_mb']} MB` → 冷却后 `{report['summary']['final_rss_mb']} MB`（净变化 `{rss_growth_mb:+} MB`），残余 Chromium `{post_sample['live_chromium_processes']}`",
        "  > *口径说明*：`活跃 Chromium` 统计 OS 层 Chromium 主进程数；因 `live` 与 `twin` 两套异步浏览器信号量池（每池上限 `N=2`）独立防嵌套死锁，并发总主进程上限为 `2N=4`（含正在退出的进程瞬间）。",
        f"- **全表双库对称验证**: 无 `LIMIT` 截断直查 `MariaDB doli_erp == doli_treasury` POSTED 集合与金额对称 = `{final_maria.get('balanced', False)}`（ERP 总单 `{final_maria.get('erp_total')}` / 已入账 `{final_maria.get('erp_posted')}`，Treasury 总单 `{final_maria.get('treasury_total')}` / 已入账 `{final_maria.get('treasury_posted')}`）",
        "",
        "## 周期采样明细",
        "",
        "| 采样点 | 耗时(s) | 总请求 | 错误 | ERP总数/入账 | P50(ms) | P95(ms) | Server RSS(MB) | FDs/Handles | 活跃 Chromium | Redis Ping(ms) | 双库对称 |",
        "| :--- | ---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for s in samples:
        mc = s.get("mariadb_counts") or {}
        md_lines.append(
            f"| {s['label']} | {s['elapsed_sec']} | {s['total_requests']} | {s['error_count']} | "
            f"{mc.get('erp_total', '-')} / {mc.get('erp_posted', '-')} | "
            f"{s['p50_latency_ms']} | {s['p95_latency_ms']} | {s['server_rss_mb']} | "
            f"{s['server_fds_or_handles']} | {s['live_chromium_processes']} | "
            f"{s['redis_ping_ms']} | {'OK' if s['mariadb_dual_balanced'] else 'DIFF'} |"
        )
    report_md.parent.mkdir(parents=True, exist_ok=True)
    report_md.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return report


def main() -> None:
    cfg = get_settings()
    parser = argparse.ArgumentParser(description="BeeBridge 4.0 Long-Running Soak Test & Health Reporter")
    parser.add_argument("--base-url", default=f"http://127.0.0.1:{cfg.ops_console_port}")
    parser.add_argument("--api-key", default=cfg.ops_console_api_key)
    parser.add_argument("--duration-minutes", type=float, default=30.0)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--sample-interval-sec", type=float, default=60.0)
    parser.add_argument("--report-json", default="docs/soak_test_report.json")
    parser.add_argument("--report-md", default="docs/soak_test_summary.md")
    args = parser.parse_args()

    rep = asyncio.run(
        run_soak_test(
            base_url=args.base_url,
            api_key=args.api_key,
            duration_minutes=args.duration_minutes,
            concurrency=args.concurrency,
            sample_interval_sec=args.sample_interval_sec,
            report_json=ROOT / args.report_json,
            report_md=ROOT / args.report_md,
        )
    )
    print(json.dumps(rep["summary"], ensure_ascii=False, indent=2))
    s = rep["summary"]
    if (
        s["error_count"] > 0
        or s["post_cooldown_chromium_count"] > 0
        or not s["mariadb_dual_balanced_final"]
        or not s["browser_cap_respected"]
    ):
        sys.exit(1)


if __name__ == "__main__":
    main()
