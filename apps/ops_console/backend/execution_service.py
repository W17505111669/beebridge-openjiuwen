"""蜂桥 4.0 控制面领域执行与遥测聚合服务（从 api.py 剥离，保持传输层精简）。"""
from __future__ import annotations

from packages.swarm_agents.runtime import Run, WriteGate

import asyncio
from copy import deepcopy
import inspect
import json
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import re
import socket
import threading
import time
import uuid
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse, urlsplit

from fastapi import HTTPException
import httpx
from filelock import FileLock
import redis.exceptions
import pymysql
import uvicorn
from playwright.async_api import Error as PlaywrightError

from apps.chaos_proxy.server import get_active_interceptor
from apps.ops_console.backend import write_registry
from apps.legacy_expense_portal.server import create_expense_portal_app, query_expense_records
from packages.openjiuwen_legacy_mcp import desktop_review, intent, operation_store
from packages.openjiuwen_legacy_mcp.audit_facts import evidence, projection
from packages.openjiuwen_legacy_mcp.erp_recovery import project_recoveries
from packages.openjiuwen_legacy_mcp.skill_stage import SkillStage
from packages.openjiuwen_legacy_mcp.web_submission import Upload, write_paths_for
from packages.openjiuwen_legacy_mcp.web_readback import web_readback
from packages.openjiuwen_legacy_mcp.amounts import as_money, resolve_amount
from packages.openjiuwen_legacy_mcp.config import is_local_only
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    build_dolibarr_baseline_skill,
    query_dolibarr_records,
)
from packages.openjiuwen_legacy_mcp.errors import BeeBridgeError
from packages.openjiuwen_legacy_mcp.fault_catalog import FaultId
from packages.openjiuwen_legacy_mcp.playwright_interceptor import PlaywrightChaosInterceptor
from packages.openjiuwen_legacy_mcp.reconciler import SagaCompensator
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PolicyEngine
from packages.openjiuwen_legacy_mcp.schemas import (
    AuditBundle,
    CompiledSkillSpec,
    ExecutionTraceEvent,
    TargetSystemProfile,
)
from packages.openjiuwen_legacy_mcp.storage_utils import atomic_update_json, locked_read_json, locked_read_text
from packages.openjiuwen_legacy_mcp.tier1_compiled import Tier1CompiledExecutor, get_active_browser_count, get_peak_browser_count
from packages.openjiuwen_legacy_mcp.ui_profile_adapter import (
    build_profile_baseline_skill,
    execute_profile_order_with_twin,
    query_profile_records_via_ui,
    void_profile_record_via_ui,
)
from packages.openjiuwen_legacy_mcp.user_settings import (
    load_user_settings,
    resolve_effective_browser_options,
)
from packages.openjiuwen_legacy_mcp.workflow_engine import (
    BeeBridgeWorkflowEngine,
    WorkflowHooks,
    active_idempotency_locks_count,
)
from packages.swarm_agents.swarmflow_entry import BeeBridgeSwarmOrchestrator, load_swarm_topology
from packages.twin_sandbox.profiles import list_target_profiles, load_target_profile

logger = logging.getLogger(__name__)

_EXPENSE_PORTAL_LOCK = threading.Lock()
_EXPENSE_PORTAL_SERVER: Optional[Any] = None
_EXPENSE_PORTAL_THREAD: Optional[threading.Thread] = None
_EXPENSE_PORTAL_PORT: Optional[int] = None
_SENSITIVE_FIELD_RE = re.compile(r"(password|passwd|secret|api_key|(?:^|_)pwd(?:$|_))", re.IGNORECASE)


def project_web_result(res: dict) -> dict:
    status = res.get("status")
    if status not in ("POSTED", "FAILED", "UNVERIFIED", "REVIEW_REQUIRED"):
        status = "UNVERIFIED"
    event, tone = {
        "POSTED": ("run_completed", "success"),
        "FAILED": ("run_failed", "error"),
        "UNVERIFIED": ("run_unverified", "warn"),
        "REVIEW_REQUIRED": ("run_unverified", "warn"),
    }[status]
    rate = None if status in {"UNVERIFIED", "REVIEW_REQUIRED"} else res.get("reconciliation_rate")
    return dict(status=status, success=status == "POSTED", event=event, tone=tone, rate=rate)


def _redact_sensitive_payload(
    payload: Dict[str, Any],
    profile: Optional[TargetSystemProfile] = None,
) -> Dict[str, Any]:
    """在持久化到 run_history.json / interrupts.json 前掩码密码类字段，防止明文泄漏。"""
    if not payload:
        return {}
    secret_keys: set[str] = set()
    if profile is not None:
        for field in profile.custom_fields:
            if field.field_type == "password":
                if field.key:
                    secret_keys.add(field.key.strip().lower())
                for alias in field.aliases:
                    if alias:
                        secret_keys.add(alias.strip().lower())
    masked: Dict[str, Any] = {}
    for key, value in payload.items():
        key_str = str(key)
        key_low = key_str.strip().lower()
        if (key_low in secret_keys or _SENSITIVE_FIELD_RE.search(key_str)) and value not in ("", None):
            masked[key_str] = "••••••"
        else:
            masked[key_str] = value
    return masked


def _get_expense_portal_url() -> str:
    return (os.getenv("LEGACY_EXPENSE_PORTAL_URL") or _api()._CFG.legacy_expense_portal_url).rstrip("/")


def _get_dolibarr_erp_url() -> str:
    return (os.getenv("DOLIBARR_ERP_URL") or _api()._CFG.dolibarr_erp_url).rstrip("/")


def _probe_http_ok(url: str, timeout_s: float = 1.0) -> bool:
    try:
        host = (urlparse(url).hostname or "").strip().lower()
        use_env = host not in {"127.0.0.1", "localhost", "::1"}
        with httpx.Client(timeout=timeout_s, follow_redirects=True, trust_env=use_env) as cli:
            resp = cli.get(url)
            return resp.status_code == 200
    except (httpx.HTTPError, OSError) as exc:
        logger.debug("Sandbox health probe failed for %s: %s", url, exc)
        return False


def _local_portal_port(url: str) -> int | None:
    try:
        parsed = urlparse(url)
        if (parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"}
                and not (parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment)):
            return parsed.port or None
    except ValueError:
        logger.debug("Invalid local expense portal address or port")
    return None


def _portal_running(port: int | None) -> bool:
    return bool(port and port == _EXPENSE_PORTAL_PORT and _EXPENSE_PORTAL_THREAD
                and _EXPENSE_PORTAL_THREAD.is_alive() and _EXPENSE_PORTAL_SERVER.started)


def stop_local_expense_portal() -> None:
    """Only shut down a portal started by this process."""
    with _EXPENSE_PORTAL_LOCK:
        if _EXPENSE_PORTAL_THREAD and _EXPENSE_PORTAL_THREAD.is_alive():
            _EXPENSE_PORTAL_SERVER.should_exit = True
            _EXPENSE_PORTAL_THREAD.join(timeout=5)


def ensure_local_expense_portal_running(timeout_s: float = 4.0) -> Dict[str, Any]:
    """线程安全单例：确保免 Docker 的内置 Legacy Expense Portal (:8104) 在线可用。"""
    global _EXPENSE_PORTAL_SERVER, _EXPENSE_PORTAL_THREAD, _EXPENSE_PORTAL_PORT

    expense_url = _get_expense_portal_url()
    health_url = f"{expense_url}/health"
    local = is_local_only()
    port = _local_portal_port(expense_url)
    unavailable = {"available": False, "url": expense_url, "started_by_console": False}

    with _EXPENSE_PORTAL_LOCK:
        if _portal_running(port) or (not local and _probe_http_ok(health_url, timeout_s=1.0)):
            return {"available": True, "url": expense_url, "started_by_console": False}
        if port is None:
            return {**unavailable, "error": "本地报销门户需要 http://127.0.0.1:端口（1..65535）。"}
        if _EXPENSE_PORTAL_THREAD and _EXPENSE_PORTAL_THREAD.is_alive() and _EXPENSE_PORTAL_PORT != port:
            return {**unavailable, "error": "请先重启控制台以更改报销门户端口。"}

        if _EXPENSE_PORTAL_THREAD is None or not _EXPENSE_PORTAL_THREAD.is_alive():
            logger.info("Auto-starting embedded Legacy Expense Portal on 127.0.0.1:%d", port)
            server = uvicorn.Server(
                uvicorn.Config(
                    create_expense_portal_app(),
                    host="127.0.0.1",
                    port=port,
                    log_level="warning",
                    access_log=False,
                )
            )
            # An unrelated HTTP 200 on this port must never be treated as our local portal.
            listener = socket.socket()
            try:
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                listener.bind(("127.0.0.1", port))
            except OSError:
                listener.close()
                return {**unavailable, "error": f"报销门户端口 {port} 已占用或不可用，请修改 LEGACY_EXPENSE_PORTAL_URL。"}
            thread = threading.Thread(
                target=server.run,
                kwargs={"sockets": [listener]},
                name=f"beebridge-expense-portal-{port}",
                daemon=True,
            )
            thread.start()
            _EXPENSE_PORTAL_SERVER = server
            _EXPENSE_PORTAL_THREAD = thread
            _EXPENSE_PORTAL_PORT = port

        deadline = time.perf_counter() + max(0.5, float(timeout_s))
        while time.perf_counter() < deadline:
            if _portal_running(port):
                return {"available": True, "url": expense_url, "started_by_console": True}
            time.sleep(0.1)

        return {
            "available": False,
            "url": expense_url,
            "started_by_console": False,
            "error": f"Embedded Legacy Expense Portal failed to start at {health_url} within {timeout_s:.1f}s",
        }


def check_tutorial_sandboxes_status() -> Dict[str, Any]:
    """探测交互教程内置靶场状态（只读并发探测，绝不拉起服务）。"""
    from concurrent.futures import ThreadPoolExecutor

    expense_url = _get_expense_portal_url()
    dolibarr_url = _get_dolibarr_erp_url()
    port = _local_portal_port(expense_url)
    if is_local_only():
        exp_ok = _portal_running(port)
        doli_ok = False
    else:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_exp = pool.submit(_probe_http_ok, f"{expense_url}/health", 1.0)
            f_doli = pool.submit(_probe_http_ok, f"{dolibarr_url}/index.php", 1.0)
            exp_ok = f_exp.result()
            doli_ok = f_doli.result()
    return {
        "expense_portal": {
            "available": exp_ok,
            "url": expense_url,
            "auto_startable": bool(port),
        },
        "dolibarr": {
            "available": doli_ok,
            "url": dolibarr_url,
            "requires_docker": True,
        },
    }


def _api() -> Any:
    from apps.ops_console.backend import api as ops_api

    return ops_api


def _cfg() -> Any:
    return _api()._CFG


def _build_workflow_engine() -> BeeBridgeWorkflowEngine:
    return BeeBridgeWorkflowEngine(
        runtime_dir=_api().RUNTIME_DIR,
        skills_root=_api().SKILLS_ROOT,
        checkpointer=_api().CHECKPOINTER,
        audit_ledger=_api().LEDGER,
        memory_store=_api().MEMORY_STORE,
    )


def _build_swarm_orchestrator() -> BeeBridgeSwarmOrchestrator:
    return BeeBridgeSwarmOrchestrator(
        runtime_dir=_api().RUNTIME_DIR,
        skills_root=_api().SKILLS_ROOT,
        checkpointer=_api().CHECKPOINTER,
        audit_ledger=_api().LEDGER,
        memory_store=_api().MEMORY_STORE,
    )


def _safe_query_rows_sync(db_name: str, limit: int = 25) -> Dict[str, Any]:
    if is_local_only():
        return {"available": False, "rows": [], "error_code": "DB_DISABLED", "error": "本地模式未连接外部数据库。"}
    try:
        rows = query_dolibarr_records(db_name)[:limit]
        return {"available": True, "rows": rows, "error_code": "", "error": ""}
    except (pymysql.MySQLError, OSError, RuntimeError, TimeoutError) as exc:
        return {"available": False, "rows": [], "error_code": "DB_UNAVAILABLE", "error": str(exc)}


def _safe_query_expense_sync(limit: int = 25) -> Dict[str, Any]:
    try:
        raw = query_expense_records()[:limit]
        mapped = [
            {
                "id": r["id"],
                "idempotency_key": r["ticket_no"],
                "vendor": r["vendor_name"],
                "amount": float(r["expense_amount"]),
                "tax_id": r["cost_center"],
                "status": r["status"],
                "created_at": r["created_at"],
            }
            for r in raw
        ]
        return {"available": True, "rows": mapped, "error": ""}
    except Exception as exc:
        return {"available": False, "rows": [], "error": str(exc)}


def audit_fields(row: dict) -> dict:
    return {key: row[key] for key in ("action_id", "actions", "approval_id", "business_state", "twin_state", "audit_status", "audit_blocked", "evidence_level",
                                       "audit_sha256", "review_audit", "evidence_v2") if key in row}


def append_run_history(entry: Dict[str, Any]) -> None:
    """原子追加通用 Web / 桌面应用执行记录，供控制台按应用展示真实历史与审计索引。"""
    rec = dict(entry)
    rec.setdefault("created_at", datetime.now(timezone.utc).isoformat())
    rec.setdefault("root_run_id", rec.get("run_id", ""))

    def _updater(items: Any) -> List[Dict[str, Any]]:
        rows = list(items) if isinstance(items, list) else []
        rows.insert(0, rec)
        return rows[:200]

    atomic_update_json(_api().get_run_history_path(), [], _updater)


def latest_attempts(rows: list[dict]) -> list[dict]:
    """History is newest first. Only explicit task links join separate runs."""
    selected = {}
    for idx, row in enumerate(rows):
        root = row.get("root_run_id") or row.get("run_id") or ("missing", idx)
        selected.setdefault((row.get("profile_id"), root), row)
    return list(selected.values())


def list_run_history(profile_id: str = "", limit: int = 30, history: str = "latest", app_type: str = "") -> List[Dict[str, Any]]:
    raw = locked_read_json(_api().get_run_history_path(), [])
    rows = list(raw) if isinstance(raw, list) else []
    pid = profile_id.strip()
    if pid in {"", "dolibarr-erp-sync"} and app_type in {"", "web"}:
        rows = project_recoveries(rows, _api().LEDGER)
    if pid:
        rows = [r for r in rows if str(r.get("profile_id") or "") == pid]
    if app_type:
        rows = [r for r in rows if r.get("app_type", "web") == app_type]
    if history != "events":
        rows = latest_attempts(rows)
        waiting = [r for r in rows if r.get("status") == "PENDING_APPROVAL" and r.get("interrupt_id")]
        if waiting:
            try:
                bindings = operation_store.pending_bindings(_api().RUNTIME_DIR / "web_requests.db")
                checkpoints = {c.interrupt_id: c for c in _api().CHECKPOINTER.list_all()}
            except (operation_store.StoreUnavailable, OSError, ValueError, RuntimeError):
                bindings = None
            for record in waiting:
                row = (bindings or {}).get(record["interrupt_id"])
                if (not row or row["root_run_id"] != record.get("root_run_id")
                        or not _api().CHECKPOINTER.pending_matches(checkpoints.get(record["interrupt_id"]), row)):
                    record.update(status="REVIEW_REQUIRED", business_state="REVIEW_REQUIRED",
                                  reason_code="STORE_UNAVAILABLE" if bindings is None else
                                  "DECISION_CLAIMED" if row and row["decision_claimed"] else "MISSING_BINDING")
    selected = rows[: max(1, min(limit, 200))]
    _api().LEDGER.resolve_pending(selected)
    if history != "events" and any(r.get("review_action_id") for r in selected):
        selected = [desktop_review.project(_api().RUNTIME_DIR / "web_requests.db", _api().LEDGER, r)
                    for r in selected]
    return selected


def _resolve_profile_sync(profile_id: str) -> TargetSystemProfile:
    all_profs = {p.profile_id: p for p in list_target_profiles(_api().RUNTIME_DIR / "profiles")}
    if profile_id in all_profs:
        return all_profs[profile_id]
    return load_target_profile(profile_id)


def _load_active_skill_sync(profile_id: str = "dolibarr-erp-sync") -> CompiledSkillSpec:
    compiled_file = _api().SKILLS_ROOT / profile_id / "compiled_skill.json"
    if compiled_file.exists():
        return CompiledSkillSpec.model_validate_json(locked_read_text(compiled_file))
    if profile_id == "dolibarr-erp-sync":
        return build_dolibarr_baseline_skill(_api()._CFG.dolibarr_erp_url)
    prof = _resolve_profile_sync(profile_id)
    base_url = _get_expense_portal_url() if profile_id == "legacy-expense-portal" else prof.base_url
    return build_profile_baseline_skill(prof, base_url=base_url)


def _load_disk_bench_results_sync() -> Dict[str, Any]:
    sota_path = _api().REPO_ROOT / "benchmarks" / "legacyui_chaosbench" / "results" / "chaosbench_external_sota.json"
    external_sota: Dict[str, Any] = {}
    if sota_path.exists():
        try:
            external_sota = json.loads(locked_read_text(sota_path, "{}"))
        except (OSError, json.JSONDecodeError, ValueError):
            external_sota = {}
    candidates = [
        _api().REPO_ROOT / "benchmarks" / "legacyui_chaosbench" / "results" / "chaosbench_results.json",
        _api().REPO_ROOT / "docs" / "bench" / "chaosbench_results.json",
        _api().RUNTIME_DIR / "chaosbench_results.json",
    ]
    for path in candidates:
        if path.exists():
            try:
                data = json.loads(locked_read_text(path, "{}"))
                return {"available": True, "source": str(path), "external_sota": external_sota, **data}
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                return {
                    "available": False,
                    "source": str(path),
                    "error_code": "BENCH_PARSE_ERROR",
                    "error": str(exc),
                    "external_sota": external_sota,
                    "summary": {},
                    "rows": [],
                }
    return {"available": False, "source": "", "external_sota": external_sota, "summary": {}, "rows": []}


def _make_ws_hooks(profile_id: str = "", *, after_history: list[tuple[str, dict]] | None = None) -> WorkflowHooks:
    def _on_trace(ev: ExecutionTraceEvent) -> None:
        action_label = str(ev.evidence.get("intent") or ev.evidence.get("action") or f"step_{ev.step_index}")
        _api().EVENT_BUS.publish_nowait(
            "trace_step",
            {
                "run_id": ev.run_id,
                "profile_id": profile_id, "app_type": "web",
                "step_id": ev.step_index,
                "action": action_label,
                "status": ev.status,
                "tier": ev.tier.value,
                "latency_ms": ev.latency_ms,
                "token_used": ev.token_used,
                "evidence": json.dumps(ev.evidence, ensure_ascii=False) if ev.evidence else "",
                "screenshot_b64": ev.screenshot_b64 or "",
                "role": ev.role or "runner",
                "role_status": "RUNNING",
            },
        )

    async def _publish(ev_type: str, data: Dict[str, Any]) -> None:
        packet = {**data, "profile_id": profile_id, "app_type": "web"}
        if after_history is not None and ev_type in {"reconciliation_pending", "run_completed", "saga_rolled_back", "interrupt_pending"}:
            # The console fetches history immediately on receiving the terminal event.
            after_history.append((ev_type, packet))
        else:
            await _api().EVENT_BUS.publish(ev_type, packet)

    return WorkflowHooks(publish_event=_publish, on_trace=_on_trace)


def _web_payload(req: Any, prof: TargetSystemProfile, key: str) -> tuple[dict, float | None]:
    """Validate the final field values before policy evaluation, probes or browser actions."""
    data = deepcopy(req.payload)
    if prof.custom_fields:
        mapping = prof.amount_field_key
        if mapping is None and not any(field.key == "amount" for field in prof.custom_fields):
            raise ValueError("请确认金额字段或明确选择无金额")
        declared = req.amount if "amount" in req.model_fields_set else None
        amount = resolve_amount(mapping, data, declared)
    else:
        amount = req.amount
    if "amount" in data and (amount is None or as_money(data["amount"]) != amount):
        raise ValueError("声明金额与实际填写金额不一致")
    for field, value in (("idempotency_key", key), ("vendor", req.vendor), ("tax_id", req.tax_id)):
        if field in data and data[field] != value:
            raise ValueError(f"表单字段 {field} 与业务参数不一致")
        data[field] = value
    if amount is not None:
        data["amount"] = amount
    return data, amount


def _mapping_version(prof: TargetSystemProfile) -> str:
    # Two stock forms address one ledger. Version that mapping as a pair so
    # switching the entry template alone cannot change the business content.
    aliases = ("internal-expense-ticket", "legacy-expense-portal")
    profiles = [prof]
    if prof.profile_id in aliases:
        profiles = [prof if name == prof.profile_id else load_target_profile(name) for name in aliases]
    exclude = {"base_url", "display_name", "profile_id", "is_builtin_demo", "ai_enhancement"}
    return intent.digest(["web-v1", *(p.model_dump(mode="json", exclude=exclude) for p in profiles)])


def _snapshot_fields(data: dict, prof: TargetSystemProfile) -> tuple[dict, bool, dict]:
    """Persist only masked inputs and content hashes. Never submit a redaction on resume."""
    masked = _redact_sensitive_payload(data, prof)
    needs_input = masked != data
    uploads = {}
    for field in prof.custom_fields:
        if field.field_type != "file" or not data.get(field.key):
            continue
        paths = Tier1CompiledExecutor._parse_file_paths(data[field.key])
        if not paths:
            raise ValueError("请重新提供待上传文件")
        files = tuple(Upload.read(path) for path in paths)
        uploads[field.key] = files
        masked[field.key] = {"sha256": [file.digest for file in files]}
        needs_input = True
    return masked, needs_input, uploads


async def _compensate_profile(prof, base_url, order, receipt, vault, handle, headless, publish, *, refs=None, execution=None):
    """F12 requests review. A receipt or a fault flag never grants write access."""
    authority = getattr(_api(), "WEB_VOID_AUTHORITY", None)
    execution = execution or Run(_api().RUNTIME_DIR / "web_requests.db", receipt.get("run_id", ""))
    target = prof.profile_id
    key = order["idempotency_key"]
    detail = receipt.get("detail_url", "")
    review = "REVIEW_REQUIRED"

    async def handoff(sender, role, event):
        await publish("swarm_handoff", dict(from_role=sender, to_role=role, event=event,
                                            role=role, role_status="RUNNING"))

    read_at = {}

    async def read():
        rows = await query_profile_records_via_ui(prof, base_url, key, vault, handle, headless=headless)
        read_at[target] = datetime.now(timezone.utc).isoformat()
        if len(rows) != 1 or rows[0].get("detail_url") != detail:
            return {}
        return {target: rows}

    async def void(item):
        gate = WriteGate(execution.current, _api().LEDGER.check_write)
        gate.dispatch(void_profile_record_via_ui)
        return await void_profile_record_via_ui(
            prof, base_url, key, vault, handle, detail_url=detail, headless=headless,
            rowid=item.rowid, expected=dict(order), check_write=gate,
        )

    saga = None
    try:
        await handoff("auditor", "leader", "request_compensation")
        await handoff("leader", "guardian", "permit_void")
        original = receipt.get("ui_rows") or []
        if (authority is None or receipt.get("reconcile_checks", {}).get("submitted") is not True
                or not detail.startswith(base_url.rstrip("/") + "/")
                or len(original) != 1 or original[0].get("detail_url") != detail
                or original[0].get("status") != "POSTED"):
            return review, []
        saga = SagaCompensator.prepare(
            authority, receipt.get("run_id", ""), order, {target: base_url + prof.entry_path}, {target: original},
        )
        if saga is None:
            return review, []
        await handoff("guardian", "scout", "read_order")
        observed = await read()
        await handoff("scout", "guardian", "verify_ownership")
        item = saga.authorize(observed)
        if item:
            void_key = intent.identity("local", intent.web_target(target), "VOID_OWNED", key)
            scope = [base_url, order, detail, item.rowid, receipt["run_id"]]
            if execution.claim(void_key, "VOID_OWNED", intent.digest(scope)):
                return review, []
            execution.current.original = item.rowid
            execution.current.authorize(scope, execution.deadline)
            await handoff("guardian", "runner", "VOID_OWNED")
            await saga.attempt(item, void)
            await handoff("runner", "scout", "read_order")
            observed = await read()
            await handoff("scout", "auditor", "verify_void")
            ack = saga.steps[0]["result"]
            if (ack.get("rowid") is not None and str(ack["rowid"]) != item.rowid
                    or ack.get("idempotency_key", key) != key or ack.get("detail_url", detail) != detail):
                return review, saga.steps
        else:
            await handoff("guardian", "auditor", "verify_void")
        proof = saga.readback_proof(observed, read_at)
        if not proof:
            return review, saga.steps
        if refs is not None:
            refs["compensation"] = proof
        return saga.verdict(observed), saga.steps
    except Exception as exc:
        logger.warning("Web compensation evidence unavailable: %s", type(exc).__name__)
        return review, saga.steps if saga else []


async def ensure_operation_store() -> None:
    """Initialize before the first console action can create history or audit data."""
    try:
        await asyncio.to_thread(operation_store.migrate, _api().RUNTIME_DIR / "web_requests.db")
    except operation_store.StoreUnavailable as exc:
        raise HTTPException(503, detail={"error_code": "STORE_UNAVAILABLE", "message": "写入登记不可用，请核查"}) from exc


def _requested_profile(req: Any) -> str:
    profile = intent.canonical_profile(req.profile_id)
    if not profile.strip() or profile != profile.strip() or "/" in profile or "\\" in profile:
        raise HTTPException(422, detail={"error_code": "PROFILE_NOT_FOUND", "message": "请指定有效的应用"})
    if profile in {"dolibarr-erp-sync", "legacy-expense-portal", "internal-expense-ticket"}:
        required = {"idempotency_key", "vendor", "amount", "tax_id"}
        if not required <= req.model_fields_set or not req.idempotency_key.strip() or not req.tax_id.strip():
            expense = profile != "dolibarr-erp-sync"
            raise HTTPException(422, detail={
                "error_code": "EXPENSE_FIELDS_REQUIRED" if expense else "ERP_FIELDS_REQUIRED",
                "message": "请提供报销单号、供应商、金额和成本中心" if expense else "请提供单号、供应商、金额和税号",
            })
    return profile


def _seal_web_readback(db, key, original, ledger, rows, run_id, profile_id, tool_name):
    """Never attribute an independent record to a click alone. Serialize only the local seal."""
    with FileLock(str(db) + ".web-recovery.lock", timeout=10):
        row = operation_store.inspect_operation(db, key)
        if not row or row["action_id"] != original["action_id"] or row["digest"] != original["digest"]:
            return None
        saved = row["result"]
        refs = saved.get("evidence_v2", {}).get("evidence_refs", {})
        if refs.get("send_action_id") != row["action_id"]:
            return None
        ids = [str(r["rowid"]) for r in rows if r.get("rowid")]
        if row["state"] == "VERIFIED":
            if ledger.verified and refs.get("rows") == ids:
                return saved
            return None
        if row["state"] != "UNVERIFIED" or saved.get("status") != "UNVERIFIED":
            return None
        rate = 1.0 if ledger.verified else None
        refs = {**refs, "write_action_id": row["action_id"], "rows": ids, "checks": ledger.checks}
        if ledger.checks.get("receipt_conflict"):
            refs["receipt"] = {**refs.get("receipt", {}), "conflict": True}
        facts = evidence(run_id, profile_id, ledger.status, level="LEDGER" if ledger.verified else "NONE", refs=refs)
        # A readback is its own audit event. A previous process may already have
        # signed it (or queued it for recovery) without projecting it into SQLite.
        audit = _api().LEDGER
        if audit.writes_frozen():
            return None
        prior = [item for item in audit.list_bundles() if item.approver_signature == "read_only_recovery"
                 and item.idempotency_key == key[-1]
                 and (item.evidence_v2 or {}).get("evidence_refs", {}).get("write_action_id") == row["action_id"]]
        if prior:
            bundle = prior[-1]
            previous = bundle.evidence_v2
            bound_profile = previous.get("scope", {}).get("profile_id", "")
            # Two expense templates use one ledger. The evidence belongs to the
            # original action, not to the template used for this read.
            if (len(prior) != 1 or intent.web_target(bound_profile) != key[1]
                    or previous["evidence_refs"].get("send_action_id") != row["action_id"]):
                return None
            if bundle.outcome == "REVIEW_REQUIRED":
                # A signed contradiction is final even if the target changes later.
                rate = None
            elif bundle.outcome != ledger.status or previous.get("evidence_refs") != refs:
                return None
        else:
            bundle = audit.seal(AuditBundle(
                run_id=run_id, idempotency_key=key[-1], tool_name=tool_name,
                tier_used="Tier0_Protocol", evidence_v2=facts, twin_verified=False,
                reconciliation_rate=rate, outcome=ledger.status, approver_signature="read_only_recovery",
            ))
        if not bundle.bundle_sha256:
            return None
        recovered = {**saved, **projection(bundle), "status": bundle.outcome, "run_id": bundle.run_id,
                     "root_run_id": row["root_run_id"], "action_id": row["action_id"],
                     "profile_id": profile_id, "idempotency_key": key[-1], "reconciliation_rate": rate}
        operation_store.finish(db, key, row["action_id"], recovered, evidence_ref=bundle.bundle_sha256)
        append_run_history({**recovered, "app_type": "web"})
        return recovered


async def _execute_heterogeneous_profile(req: Any, *, root_run_id: str = "") -> Dict[str, Any]:
    if _api().LEDGER.writes_frozen():
        raise HTTPException(409, detail={"error_code": "AUDIT_PENDING", "message": "Audit recovery required"})
    await ensure_operation_store()
    profile_id = _requested_profile(req)
    if profile_id == "dolibarr-erp-sync":
        raise HTTPException(422, detail={"error_code": "PROFILE_MISMATCH"})
    eff_run = f"swarm_{uuid.uuid4().hex[:8]}"
    try:
        prof = (await asyncio.to_thread(_resolve_profile_sync, profile_id)).model_copy(deep=True)
    except FileNotFoundError as exc:
        raise HTTPException(404, detail={"error_code":"PROFILE_NOT_FOUND","message":"请重新选择应用"}) from exc
    if prof.profile_id != profile_id:
        raise HTTPException(422, detail={"error_code": "PROFILE_MISMATCH"})
    try:
        eff_key = intent.web_reference(req.idempotency_key, prof.custom_fields, req.payload)
    except ValueError as exc:
        raise HTTPException(422, detail={"error_code": "ORDER_MISMATCH", "message":str(exc)}) from exc
    if not eff_key:
        raise HTTPException(422, detail={"error_code": "ORDER_REQUIRED", "message": "请提供业务单号或持久业务引用"})
    db = _api().RUNTIME_DIR / "web_requests.db"
    business_key = operation_store.web_key(profile_id, eff_key)
    stage = SkillStage(eff_run, profile_id, _api().RUNTIME_DIR, _api().SKILLS_ROOT)
    execution = Run(db, eff_run, root_run_id, req.approved_interrupt_id)
    link = {"root_run_id": execution.root_run_id, "interrupt_id": req.approved_interrupt_id,
            "action_id": execution.action_id, "approval_id": req.approved_interrupt_id}
    if req.approved_interrupt_id:
        link.update(resumed_from=req.approved_interrupt_id, decision="APPROVED")
    check_amount = None
    snapshot = {}
    reserved_scope = ""
    active_role = "leader"

    async def finish_order(result: dict) -> None:
        nonlocal reserved_scope
        if reserved_scope:
            scope = reserved_scope
            reserved_scope = ""
            execution.bind(result)
            for action in execution.actions[1:]:
                action.finish({"status": result["status"], "audit_sha256": result.get("audit_sha256", "")})
            await asyncio.to_thread(write_registry.finish, db, scope, eff_key, result, action_id=execution.action_id)
            row = await asyncio.to_thread(operation_store.inspect_operation, db, business_key)
            execution.actions[0].phase = row["state"]
            stage.settle(result)

    async def publish(event: str, data: dict) -> None:
        nonlocal active_role
        active_role = data.get("role", active_role)
        await _api().EVENT_BUS.publish(event, execution.event({**data, "profile_id": profile_id, "app_type": "web"}))

    async def _record_failure(error_code: str, message: str) -> None:
        await publish(
            "run_failed",
            {**link, "run_id": eff_run, "profile_id": profile_id, "error_code": error_code,
             "error": message, "role": active_role, "role_status": "FAILED"},
        )
        if not root_run_id:  # The decision route also handles failures before a run is allocated.
            await asyncio.to_thread(
                append_run_history,
                {**link, "run_id": eff_run, "profile_id": profile_id, "app_type": "web",
                 "idempotency_key": eff_key, "vendor": req.vendor, "amount": check_amount,
                 "tax_id": req.tax_id, "status": "FAILED", "summary": f"[{error_code}] {message[:240]}",
                 "latency_ms": 0.0, "token_used": 0, "audit_sha256": "", "payload": snapshot},
            )

    try:
        expense = profile_id in {"legacy-expense-portal", "internal-expense-ticket"}
        base_url = _get_expense_portal_url() if expense else prof.base_url.rstrip("/")
        if not base_url:
            raise HTTPException(
                status_code=422,
                detail={"error_code": "PROFILE_NO_BASE_URL", "message": f"Profile {profile_id} has no base_url configured"},
            )
        try:
            for field in prof.custom_fields:
                if not field.required:
                    continue
                value = req.payload.get(field.key)
                if (value is None or value == [] or not str(value).strip()
                        or (field.field_type == "checkbox" and value is not True)):
                    raise HTTPException(422, detail={"error_code": "FIELD_REQUIRED", "message": field.label or field.key})
            exec_payload, check_amount = _web_payload(req, prof, eff_key)
            payload_digest = intent.digest(exec_payload)
        except ValueError as exc:
            raise HTTPException(422, detail={"error_code": "AMOUNT_MAPPING", "message": str(exc)}) from exc
        try:
            snapshot, needs_input, uploads = await asyncio.to_thread(_snapshot_fields, deepcopy(req.payload), prof)
        except (ValueError, OSError) as exc:
            raise HTTPException(422, detail={"error_code": "INPUT_REQUIRED", "message": "请重新提供待上传文件"}) from exc

        tool_name = f"{profile_id.replace('-', '_')}.submit_entry"
        order = {"idempotency_key": eff_key, "vendor": req.vendor, "amount": check_amount,
                 "tax_id": req.tax_id, "profile_id": profile_id}
        _api().EVENT_BUS.active_profile_id = profile_id
        await publish("run_started", {**link, **order, "tool_name": tool_name,
                                      "role": "leader", "role_status": "RUNNING"})
        await publish("swarm_handoff", {"from_role": "leader", "to_role": "guardian",
                                        "event": "policy_check_request", "role": "guardian", "role_status": "RUNNING"})
        if req.tool_name not in ("erp.create_voucher", tool_name):
            raise HTTPException(403, detail={"error_code": "POLICY_DENIED", "message": req.tool_name})
        faults = list(req.faults or [])
        high_amount_threshold = float((await asyncio.to_thread(load_user_settings, _api().RUNTIME_DIR)).high_amount_threshold)
        decision = PolicyEngine(high_amount_threshold=high_amount_threshold).evaluate(
            tool_name, amount=check_amount if check_amount is not None else 0.0,
        )
        verdict = intent.gate(decision, bound=False)
        if verdict == "DENY":
            raise HTTPException(403, detail={"error_code": "POLICY_DENIED", "message": tool_name})
        identity = {**order, "tool": tool_name, "target": base_url + prof.entry_path,
                    "mapping": prof.amount_field_key, "fields": snapshot,
                    "controls": [(field.key, field.selector, field.field_type) for field in prof.custom_fields],
                    "submit": prof.submit_button_selector, "faults": faults}
        # Keep the existing registry digest compatible with prior web orders.
        active_skill = await asyncio.to_thread(_load_active_skill_sync, profile_id)
        binding = intent.scope(
            intent.web_target(profile_id), "SUBMIT", eff_key, threshold=high_amount_threshold,
            plan=[identity, prof.model_dump(mode="json")], skill=active_skill.model_dump(mode="json"),
        )
        approver_sig = "auto_policy_allow"
        if req.approved_interrupt_id:
            approved = await _api().CHECKPOINTER.claim_approval(
                req.approved_interrupt_id, tool=tool_name, key=eff_key, scope=binding,
                root=root_run_id, attempt=eff_run,
            ) if root_run_id else None
            if not approved or approved.payload.get("order_digest") != write_registry.digest(identity):
                raise HTTPException(409, detail={"error_code": "APPROVAL_MISMATCH", "message": "交易内容或目标已变更，请重新审批"})
            approver_sig = approved.approver_signature
            verdict = intent.gate(decision, bound=True)
        suspend = verdict == "PENDING_APPROVAL"
        scope = ("approval:" if suspend else "write:") + profile_id
        sibling = ("write:" if suspend else "approval:") + profile_id
        # The legacy payload binds the exact approval plan. The business digest
        # omits template, tooling, fault injection and equivalent amount spellings.
        fields = {k: v for k, v in snapshot.items() if k not in {
            "vendor", "tax_id", "amount", "idempotency_key", prof.amount_field_key,
        }}
        mapping = await asyncio.to_thread(_mapping_version, prof)
        business_digest = intent.digest([identity["target"], mapping, req.vendor, req.tax_id, check_amount, fields])
        flag, saved = await asyncio.to_thread(
            write_registry.claim, db, scope, eff_key, identity,
            related_scope=sibling, resume_id=req.approved_interrupt_id,
            root_run_id=link["root_run_id"], action_id=execution.action_id, business_digest=business_digest,
        )
        if flag == "REPLAY" and saved.get("status") == "PENDING_APPROVAL":
            try:
                waiting = await _api().CHECKPOINTER.aget(saved["interrupt_id"])
                if waiting.status != "PENDING" or _api().CHECKPOINTER._is_expired(waiting):
                    flag = "REVIEW"
            except KeyError:
                flag = "REVIEW"
        if flag == "REPLAY":
            _api().LEDGER.resolve_pending([saved])
            event = ("interrupt_pending" if saved.get("status") == "PENDING_APPROVAL"
                     else "run_completed" if saved.get("business_state") == "VERIFIED" else "run_unverified")
            await publish(event, {**saved, "idempotent_replay": True, "role": "guardian"})
            return {**saved, "idempotent_replay": True}
        if (flag in {"REVIEW", "BUSY"} and prof.reconcile_mode == "ui_table" and prof.list_path
                and not req.approved_interrupt_id and FaultId.F12 not in faults):
            row = await asyncio.to_thread(operation_store.inspect_operation, db, business_key)
            if (row and row["state"] in {"SENDING", "UNVERIFIED"} and row["digest"] == business_digest
                    and row["result"].get("status", "UNVERIFIED") == "UNVERIFIED"
                    and not any(a["kind"] == "VOID_OWNED" for a in row["result"].get("actions", []))):
                execution.proposed = row["action_id"]
                execution.phase = row["state"]
                execution.root_run_id = row["root_run_id"]
                await publish("agent_phase", {"role": "scout", "role_status": "RUNNING"})
                vault = _api().get_profile_vault()
                try:
                    rows = await query_profile_records_via_ui(
                        prof, base_url, eff_key, vault, vault.get_handle(f"{profile_id}_pwd"),
                        headless=_api()._CFG.playwright_headless,
                    )
                    await publish("agent_phase", {"role": "scout", "role_status": "COMPLETED"})
                    await publish("agent_phase", {"role": "auditor", "role_status": "RUNNING"})
                    old_refs = row["result"].get("evidence_v2", {}).get("evidence_refs", {})
                    receipt = old_refs.get("receipt", {})
                    ledger = web_readback(prof, base_url, exec_payload, rows, receipt)
                except (PlaywrightError, RuntimeError, ValueError, OSError):
                    logger.info("Read-only reconciliation unavailable for %s", eff_run)
                else:
                    # An active sender owns its own finish. Recovery only supplements a lost response.
                    if row["state"] == "UNVERIFIED" and rows:
                        if ledger.status == "UNVERIFIED":
                            await publish("run_unverified", {"role": "auditor", "role_status": "UNVERIFIED"})
                            return {**row["result"], "business_state": "UNVERIFIED", "idempotent_replay": True}
                        recovered = await asyncio.to_thread(
                            _seal_web_readback, db, business_key, row, ledger, rows, eff_run, profile_id, tool_name)
                        if recovered:
                            confirmed = recovered.get("business_state") == "VERIFIED"
                            execution.phase = "VERIFIED" if confirmed else "UNVERIFIED"
                            await publish("run_completed" if confirmed else "run_unverified",
                                          {**recovered, "role": "auditor",
                                           "role_status": "COMPLETED" if confirmed else recovered["status"]})
                            return {**recovered, "idempotent_replay": True}
        if flag != "NEW":
            detail = {"error_code": "ORDER_" + flag, "message": eff_key}
            if flag == "BUSY":
                current = await asyncio.to_thread(operation_store.inspect_operation, db, business_key)
                if current:
                    detail["recovery"] = await asyncio.to_thread(operation_store.recovery, db, current["action_id"])
            raise HTTPException(409, detail=detail)
        reserved_scope = scope
        action = execution.attach(business_key, "CREATE")
        execution.snapshot_version = binding["skill_version"]

        if suspend:
            rec = await _api().CHECKPOINTER.asuspend(
                run_id=eff_run, idempotency_key=eff_key, tool_name=tool_name,
                reason=f"[{profile_id}] Approval required: amount={check_amount}, threshold={high_amount_threshold:.2f}",
                risk_level="high", step_index=6,
                payload={**order, "write_phase": "PRE_SUBMIT", "extra_payload": snapshot, "intent": binding,
                         "order_digest": write_registry.digest(identity), "needs_input": needs_input,
                         "faults": faults},
            )
            pending_out = {**order, **link, "run_id": eff_run, "root_run_id": eff_run, "interrupt_id": rec.interrupt_id,
                           "status": "PENDING_APPROVAL", "reason": rec.reason, "role": "guardian",
                           "role_status": "SUSPENDED"}
            await asyncio.to_thread(
                append_run_history,
                {**pending_out, "app_type": "web", "summary": rec.reason, "latency_ms": 0.0,
                 "token_used": 0, "audit_sha256": ""},
            )
            await finish_order(pending_out)
            await publish("interrupt_pending", pending_out)
            return pending_out

        if expense:
            portal = await asyncio.to_thread(ensure_local_expense_portal_running)
            if is_local_only() and not portal["available"]:
                raise HTTPException(503, detail={"error_code": "TARGET_UNAVAILABLE", "message": portal["error"]})
        probe_path = (
            "/health"
            if profile_id == "legacy-expense-portal"
            else (prof.healthcheck_path or prof.entry_path or "/")
        )
        probe_url = f"{base_url}{probe_path}" if probe_path.startswith("/") else f"{base_url}/{probe_path}"
        # Self-posting forms are reached once, by the guarded browser navigation.
        if urlsplit(probe_url).path not in write_paths_for(prof):
            try:
                async with httpx.AsyncClient(timeout=4.0, follow_redirects=False, trust_env=not is_local_only()) as cli:
                    hc = await cli.get(probe_url)
                    if hc.status_code >= 500:
                        raise RuntimeError(f"HTTP {hc.status_code}")
            except Exception as exc:
                raise HTTPException(
                    status_code=503,
                    detail={"error_code": "TARGET_UNAVAILABLE", "message": f"{profile_id} at {probe_url} unavailable: {exc}"},
                ) from exc

        await publish("swarm_handoff", {"run_id": eff_run, "from_role": "guardian", "to_role": "runner", "event": "execute_tier1_request", "role": "runner", "role_status": "RUNNING"})
        vault = _api().get_profile_vault()
        pwd_handle = vault.get_handle(f"{profile_id}_pwd")
        if pwd_handle is None and profile_id == "legacy-expense-portal":
            pwd_handle = vault.put_secret(f"{profile_id}_pwd", _api()._CFG.expense_portal_password)
        hooks = _make_ws_hooks(profile_id)
        browser_opts = await asyncio.to_thread(
            resolve_effective_browser_options,
            _api().RUNTIME_DIR,
            default_headless=_api()._CFG.playwright_headless,
        )
        eff_headless = browser_opts["browser_mode"] == "headless"
        extra_browser_kwargs: Dict[str, Any] = {}
        sig_params = inspect.signature(execute_profile_order_with_twin).parameters
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_params.values())
        for b_key in ("browser_mode", "browser_channel", "cdp_url", "user_data_dir"):
            if accepts_var_kw or b_key in sig_params:
                extra_browser_kwargs[b_key] = browser_opts[b_key]

        trial = None

        def check_write() -> None:
            _api().LEDGER.check_write()
            if intent.digest(exec_payload) != payload_digest:
                raise HTTPException(409, detail={"error_code": "INPUT_CHANGED", "message": "业务字段已变更"})
            if uploads:
                try:
                    unchanged = all(tuple(Upload.read(p) for p in Tier1CompiledExecutor._parse_file_paths(exec_payload[key]))
                                    == expected for key, expected in uploads.items())
                except OSError:
                    unchanged = False
                if not unchanged:
                    raise HTTPException(409, detail={"error_code": "INPUT_CHANGED", "message": "附件已变更，请人工复核"})
            threshold = load_user_settings(_api().RUNTIME_DIR).high_amount_threshold
            decision_now = PolicyEngine(threshold).evaluate(tool_name, amount=check_amount or 0.0)
            authorized = False
            latest = _load_active_skill_sync(profile_id)
            latest_profile = _resolve_profile_sync(profile_id)
            current = intent.scope(
                intent.web_target(profile_id), "SUBMIT", eff_key, threshold=threshold,
                plan=[identity, latest_profile.model_dump(mode="json")], skill=latest.model_dump(mode="json"),
            )
            if (trial is None and current != binding) or (expense and _get_expense_portal_url() != base_url):
                raise HTTPException(409, detail={"error_code": "APPROVAL_MISMATCH", "message": "执行范围已变更"})
            if req.approved_interrupt_id or trial is not None:
                if trial is not None:
                    if (current != binding or not stage.current(latest, trial)
                            or intent.gate(decision_now, bound=False) != "ALLOW"):
                        raise PermissionError("Candidate approval scope changed")
                    return
                authorized = bool(_api().CHECKPOINTER.current_claim(
                    req.approved_interrupt_id, tool=tool_name, key=eff_key, scope=current,
                    root=root_run_id, attempt=eff_run,
                ))
            if ((req.approved_interrupt_id and not authorized)
                    or intent.gate(decision_now, bound=authorized) != "ALLOW"):
                raise HTTPException(409, detail={"error_code": "APPROVAL_MISMATCH", "message": "审批范围已变更"})

        if req.approved_interrupt_id:
            await asyncio.to_thread(check_write)
            extra_browser_kwargs["approval_bound"] = True
        gate = WriteGate(action, check_write)

        def retire():
            action.renew(confirmed_unsent=True)
            link["action_id"] = execution.action_id

        def renew(skill):
            nonlocal trial
            if req.approved_interrupt_id or trial is not None:
                return False
            trial = skill
            try:
                check_write()
            except PermissionError:
                return False
            execution.snapshot_version = intent.digest(skill.model_dump(mode="json"))
            action.authorize([binding, execution.snapshot_version], execution.deadline)
            link["action_id"] = execution.action_id
            return True

        if getattr(execute_profile_order_with_twin, "supports_write_gate", False) is True:
            extra_browser_kwargs.update(on_phase=publish, retire=retire, renew=renew, stage=stage)
            if uploads:
                extra_browser_kwargs["uploads"] = uploads
        for key, value in (("run_id", eff_run), ("check_write", gate)):
            if accepts_var_kw or key in sig_params:
                extra_browser_kwargs[key] = value
        if _api().LEDGER.writes_frozen():
            raise HTTPException(409, detail={"error_code": "AUDIT_PENDING", "message": "Audit recovery required"})
        await asyncio.to_thread(check_write)
        action.authorize(binding, execution.deadline)
        gate.dispatch(execute_profile_order_with_twin)
        res = await execute_profile_order_with_twin(
            prof,
            exec_payload,
            vault=vault,
            secret_handle=pwd_handle,
            skills_root=_api().SKILLS_ROOT,
            skill=active_skill,
            base_url=base_url,
            chaos_faults=faults,
            headless=eff_headless,
            capture_screenshots=True,
            include_screenshot_b64=True,
            on_trace=hooks.on_trace,
            **extra_browser_kwargs,
        )
        field_readbacks = list(res.get("field_readbacks") or [])
        step_timeline = list(res.get("step_timeline") or [])
        prod_screenshot_b64 = str(res.get("prod_screenshot_b64") or res.get("screenshot_b64") or "")
        await publish("agent_phase", {"role": "runner", "role_status": res.get("status", "UNVERIFIED")})
        await publish("swarm_handoff", {"run_id": eff_run, "from_role": "runner", "to_role": "auditor", "event": "reconcile_and_audit_request", "role": "auditor", "role_status": "RUNNING"})

        outcome = project_web_result(res)
        checks = res.get("reconcile_checks") or {}
        rows = res.get("ui_rows") or []
        level = "RECEIPT_ONLY" if checks.get("receipt_visible") is True else "NONE"
        receipt = res.get("receipt_reference") or {}
        dispatched = action.phase == "SENDING" and res.get("send_action_id") == action.action_id
        if prof.reconcile_mode == "ui_table" and rows and not dispatched:
            outcome = project_web_result({"status": "REVIEW_REQUIRED"})
        if prof.reconcile_mode == "ui_table" and rows and dispatched:
            ledger = res.get("ledger_result") or web_readback(prof, base_url, exec_payload, rows, receipt)
            checks.update(ledger.checks)
            if ledger.verified:
                level = "LEDGER"
            elif outcome["success"]:
                outcome = project_web_result({"status": ledger.status})
        candidate = res.get("skill")
        if (res.get("run_id") != eff_run or not isinstance(candidate, CompiledSkillSpec)
                or candidate.version != res.get("skill_version") or candidate.skill_id != profile_id):
            candidate = None
        report = res.get("verification_report") or None

        refs = {"rows": [str(r["rowid"]) for r in rows if r.get("rowid")]}
        if dispatched:
            refs["send_action_id"] = action.action_id
        if receipt:
            refs["receipt"] = {**receipt, "conflict": bool(receipt.get("conflict") or checks.get("receipt_conflict"))}

        def seal(status, reason, rate, signature):
            facts = evidence(eff_run, profile_id, status, reason=reason, level=level, skill=candidate,
                             report=report, refs=refs)
            facts["action_id"] = execution.action_id
            facts["evidence_refs"]["actions"] = execution.bind({})["actions"]
            return _api().LEDGER.seal(AuditBundle(
                run_id=eff_run, idempotency_key=eff_key, tool_name=tool_name,
                tier_used="Tier2_Twin_Multimodal" if res["healed"] else "Tier1_Compiled",
                twin_verified=facts["twin_state"] == "VERIFIED", evidence_v2=facts,
                reconciliation_rate=rate, outcome=status, dom_diff=res.get("diff_lines", []),
                approver_signature=signature,
            ))

        if FaultId.F12 in faults and outcome["success"]:
            state, steps = "REVIEW_REQUIRED", []
            if level == "LEDGER":
                state, steps = await _compensate_profile(
                    prof, base_url, order, res, vault, pwd_handle, eff_headless, publish, refs=refs, execution=execution,
                )
            verified = state == "ROLLED_BACK"
            reason = (f"[{profile_id}] F12 cross-ledger mismatch detected -> Saga UI VOIDED"
                      if verified else f"[{profile_id}] Check the original entry in the target ledger")
            bundle = seal(state, reason, 0.0 if verified else None, f"saga_{state.lower()}:{approver_sig}")
            out = {
                **order, **link,
                "status": state,
                "run_id": eff_run,
                "reason": reason,
                "rollback_steps": steps,
                **projection(bundle),
                "field_readbacks": field_readbacks,
                "step_timeline": step_timeline,
                "screenshot_b64": prod_screenshot_b64,
                "screenshot_summary": {"available": bool(prod_screenshot_b64), "size_bytes": len(prod_screenshot_b64)},
                "role": "auditor",
                "role_status": state,
            }
            await publish("saga_rolled_back" if verified else "run_unverified", out)
            _api().EVENT_BUS.set_profile_screenshots(
                profile_id,
                run_id=eff_run, prod_b64=prod_screenshot_b64,
                som_b64=str(res.get("som_screenshot_b64") or ""),
                runtime_dir=_api().RUNTIME_DIR,
            )
            await asyncio.to_thread(
                append_run_history,
                {
                    "run_id": eff_run,
                    "profile_id": profile_id,
                    "app_type": "web",
                    "idempotency_key": eff_key,
                    "vendor": req.vendor,
                    "amount": check_amount,
                    "tax_id": req.tax_id,
                    **link,
                    "status": state,
                    "summary": out["reason"],
                    "field_readbacks": field_readbacks,
                    "step_timeline": step_timeline,
                    "screenshot_available": bool(prod_screenshot_b64),
                    "latency_ms": float(res.get("latency_ms", 0.0)),
                    "token_used": int(res.get("token_used", 0)),
                    **projection(bundle),
                },
            )
            await finish_order(out)
            return out

        if outcome["success"] and level != "LEDGER":
            # Preserve legacy POSTED for request deduplication. No strict success credit.
            outcome.update(rate=None, success=False, event="run_unverified", tone="warn")
        reason = res.get("reason") or res.get("error") or ""
        bundle = seal(outcome["status"], reason, outcome["rate"], approver_sig)
        if bundle.bundle_sha256 and outcome["success"] and not res["healed"]:
            _api().MEMORY_STORE.record_outcome(
                signature=f"{profile_id}:submit", skill_id=profile_id, success=True,
                fault_type="NONE",
            )
        final_out = {
            **link,
            "status": outcome["status"],
            "reason": res.get("reason") or res.get("error") or "",
            "profile_id": profile_id,
            "run_id": eff_run,
            "idempotency_key": eff_key,
            "vendor": req.vendor,
            "amount": check_amount,
            "tax_id": req.tax_id,
            "healed": res["healed"],
            "skill_version": res["skill_version"],
            "evolved_from": res.get("evolved_from", ""),
            "twin_passed": res["twin_passed"],
            "outbound_prod_calls": res["outbound_prod_calls"],
            "verification_report": res.get("verification_report", {}),
            "token_used": res["token_used"],
            "prompt_tokens": res["prompt_tokens"],
            "completion_tokens": res["completion_tokens"],
            "model_name": res["model_name"],
            "latency_ms": res["latency_ms"],
            "reconciliation_rate": outcome["rate"],
            "reconcile_checks": checks,
            "write_http": res.get("write_http"),
            "field_readbacks": field_readbacks,
            "step_timeline": step_timeline,
            **projection(bundle),
            "diff_lines": res.get("diff_lines", []),
            "screenshot_b64": prod_screenshot_b64,
            "screenshot_summary": {"available": bool(prod_screenshot_b64), "size_bytes": len(prod_screenshot_b64)},
            "som_screenshot_b64": res.get("som_screenshot_b64", ""),
            "role": "auditor",
            "role_status": "COMPLETED" if outcome["success"] else bundle.evidence_v2["business_state"],
        }
        _api().EVENT_BUS.set_profile_screenshots(
            profile_id,
            run_id=eff_run, prod_b64=prod_screenshot_b64,
            som_b64=str(res.get("som_screenshot_b64") or ""),
            runtime_dir=_api().RUNTIME_DIR,
        )
        await asyncio.to_thread(
            append_run_history,
            {
                "run_id": eff_run,
                "profile_id": profile_id,
                "app_type": "web",
                "idempotency_key": eff_key,
                "vendor": req.vendor,
                "amount": check_amount,
                "tax_id": req.tax_id,
                "status": outcome["status"],
                "summary": final_out["reason"] or f"{prof.display_name} ({res['model_name']})",
                "reconciliation_rate": outcome["rate"],
                "reconcile_checks": final_out["reconcile_checks"],
                "write_http": final_out["write_http"],
                "healed": bool(res["healed"]),
                "field_readbacks": field_readbacks,
                "step_timeline": step_timeline,
                "screenshot_available": bool(prod_screenshot_b64),
                "latency_ms": float(res["latency_ms"]),
                "token_used": int(res["token_used"]),
                **projection(bundle),
                **link,
                "payload": snapshot,
            },
        )
        await finish_order(final_out)
        await publish(outcome["event"], final_out)
        return final_out
    except asyncio.CancelledError:
        stage.finish("CANCELLED")
        await publish("run_unverified", {"role": active_role, "role_status": "CANCELLED"})
        raise
    except operation_store.StoreUnavailable as exc:
        raise HTTPException(503, detail={"error_code": "STORE_UNAVAILABLE", "message": "写入登记不可用，请核查"}) from exc
    except PermissionError as exc:
        await _record_failure("WEB_WRITE_DENIED", str(exc))
        raise HTTPException(409, detail={"error_code": "WEB_WRITE_DENIED", "message": "无法核实写入范围"}) from exc
    except HTTPException as exc:
        if reserved_scope and isinstance(exc.detail, dict) and exc.detail.get("error_code") == "INPUT_CHANGED":
            await _record_failure("INPUT_CHANGED", exc.detail["message"])
            raise
        await publish("run_failed", {"role": active_role, "role_status": "FAILED",
                                     "status": "FAILED", "error": str(exc.detail)})
        raise
    except FileNotFoundError as exc:
        await _record_failure("PROFILE_NOT_FOUND", str(exc))
        raise HTTPException(
            status_code=404,
            detail={"error_code": "PROFILE_NOT_FOUND", "message": str(exc)},
        ) from exc
    except BeeBridgeError as exc:
        await _record_failure(exc.code.value, str(exc))
        raise HTTPException(
            status_code=422,
            detail={"error_code": exc.code.value, "message": str(exc)},
        ) from exc
    except httpx.HTTPStatusError as exc:
        await _record_failure("UPSTREAM_HTTP_ERROR", str(exc))
        raise HTTPException(
            status_code=502,
            detail={"error_code": "UPSTREAM_HTTP_ERROR", "message": str(exc)},
        ) from exc
    except (PlaywrightError, ValueError, KeyError, RuntimeError) as exc:
        await _record_failure("WEB_EXECUTION_ERROR", str(exc))
        raise HTTPException(
            status_code=422,
            detail={"error_code": "WEB_EXECUTION_ERROR", "message": str(exc)},
        ) from exc
    finally:
        # Any abandoned reservation remains blocked, including timeouts and cancellations.
        if reserved_scope:
            try:
                await finish_order({**link, "status": "UNVERIFIED", "run_id": eff_run})
            except operation_store.StoreUnavailable:
                logger.error("Operation store lost during Web cleanup for %s", eff_run)


async def _run_trigger_via_engine(req: Any, *, root_run_id: str = "") -> Dict[str, Any]:
    if bool(req.approved_interrupt_id) != bool(root_run_id):
        raise HTTPException(409, detail={"error_code": "APPROVAL_MISMATCH", "message": "请通过原审批任务恢复执行"})
    _api().EVENT_BUS.bind_loop()
    profile = _requested_profile(req)
    _api().EVENT_BUS.active_profile_id = profile
    if profile != "dolibarr-erp-sync":
        return await _execute_heterogeneous_profile(req, root_run_id=root_run_id)
    if is_local_only():
        raise HTTPException(503, detail={"error_code": "INFRA_UNAVAILABLE",
                                        "message": "本地模式未连接 Dolibarr。请选用内置报销门户。"})
    await ensure_operation_store()
    after_history: list[tuple[str, dict]] = []
    orch = _build_swarm_orchestrator()
    interceptor = PlaywrightChaosInterceptor(req.faults) if req.faults is not None else get_active_interceptor()
    try:
        out = await orch.execute_order(
            {
                "idempotency_key": req.idempotency_key,
                "vendor": req.vendor,
                "amount": req.amount,
                "tax_id": req.tax_id,
            },
            tool_name=req.tool_name,
            interceptor=interceptor,
            approved_interrupt_id=req.approved_interrupt_id,
            root_run_id=root_run_id, sync_treasury=req.sync_treasury,
            capture_screenshots=True,
            include_screenshot_b64=True,
            hooks=_make_ws_hooks(profile, after_history=after_history),
        )
        if out.get("idempotent_replay") and not out.get("recovery_recorded"):
            for event, packet in after_history:
                await _api().EVENT_BUS.publish(event, packet)
            return out
        out["root_run_id"] = out.get("root_run_id") or root_run_id or out.get("run_id", "")
        if req.approved_interrupt_id:
            out.update(decision="APPROVED", resumed_from=req.approved_interrupt_id)
            out.setdefault("interrupt_id", req.approved_interrupt_id)
        if req.faults is not None and out.get("status") == "PENDING_APPROVAL" and out.get("interrupt_id"):
            _api()._INTERRUPT_FAULTS[str(out["interrupt_id"])] = list(req.faults)
            _api()._INTERRUPT_PROFILES[str(out["interrupt_id"])] = "dolibarr-erp-sync"
        await asyncio.to_thread(
            append_run_history,
            {
                "run_id": str(out.get("run_id") or ""),
                "root_run_id": out["root_run_id"],
                **({"decision": "APPROVED", "resumed_from": req.approved_interrupt_id} if root_run_id else {}),
                "profile_id": "dolibarr-erp-sync",
                "app_type": "web",
                "idempotency_key": str(out.get("idempotency_key") or req.idempotency_key),
                "vendor": req.vendor,
                "amount": float(req.amount),
                "tax_id": req.tax_id,
                "status": str(out.get("status") or ""),
                "summary": str(out.get("reason") or out.get("model_name") or "Dolibarr ERP"),
                "healed": bool(out.get("healed", False)),
                "latency_ms": float(out.get("latency_ms", 0.0)),
                "token_used": int(out.get("token_used", 0)),
                "audit_sha256": str(out.get("audit_sha256") or ""),
                **audit_fields(out),
                "interrupt_id": str(out.get("interrupt_id") or ""),
            },
        )
        for event, packet in after_history:
            await _api().EVENT_BUS.publish(event, packet)
        return out
    except BeeBridgeError as exc:
        await _api().EVENT_BUS.publish(
            "run_failed",
            {"error_code": exc.code.value, "error": str(exc), "role": "leader", "role_status": "FAILED"},
        )
        raise HTTPException(
            status_code=422,
            detail={"error_code": exc.code.value, "message": str(exc), "details": exc.details},
        ) from exc
    except (httpx.HTTPError, pymysql.MySQLError, redis.exceptions.RedisError, OSError, TimeoutError) as exc:
        await _api().EVENT_BUS.publish(
            "run_failed",
            {"error_code": "INFRA_UNAVAILABLE", "error": str(exc), "role": "leader", "role_status": "FAILED"},
        )
        raise HTTPException(
            status_code=503,
            detail={"error_code": "INFRA_UNAVAILABLE", "message": str(exc)},
        ) from exc
    except (PlaywrightError, RuntimeError, ValueError, KeyError) as exc:
        msg = str(exc)
        if isinstance(exc, RuntimeError) and (
            "Dolibarr/MariaDB stack failed" in msg
            or "Docker" in msg
            or "docker" in msg.lower()
        ):
            infra_msg = (
                "Dolibarr/MariaDB Docker 容器未运行。请先启动 Docker Desktop 并执行 "
                "docker compose up -d，或在交互教程中改用免 Docker 的内置报销门户 (legacy-expense-portal)。"
            )
            await _api().EVENT_BUS.publish(
                "run_failed",
                {"error_code": "INFRA_UNAVAILABLE", "error": infra_msg, "role": "leader", "role_status": "FAILED"},
            )
            raise HTTPException(
                status_code=503,
                detail={"error_code": "INFRA_UNAVAILABLE", "message": infra_msg},
            ) from exc
        await _api().EVENT_BUS.publish(
            "run_failed",
            {"error_code": "WORKFLOW_EXECUTION_ERROR", "error": msg, "role": "leader", "role_status": "FAILED"},
        )
        raise HTTPException(
            status_code=500,
            detail={"error_code": "WORKFLOW_EXECUTION_ERROR", "message": msg},
        ) from exc



def _collect_ecosystem_telemetry_sync() -> Dict[str, Any]:
    import importlib.metadata
    import redis as sync_redis

    def _pkg_ver(name: str) -> str:
        try:
            return importlib.metadata.version(name)
        except Exception:
            return "installed"

    redis_connected = False
    redis_ping_ms: Optional[float] = None
    if _api()._CFG.redis_url:
        try:
            rcli = sync_redis.Redis.from_url(_api()._CFG.redis_url, socket_timeout=1.5)
            t0 = time.perf_counter()
            if rcli.ping():
                redis_connected = True
                redis_ping_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            rcli.close()
        except Exception:
            redis_connected = False

    bundles = _api().LEDGER.list_bundles()
    zero_token_bundles = sum(
        1 for b in bundles
        if b.tier_used == "Tier1_Compiled" and b.outcome == "POSTED"
        and (b.evidence_v2 or {}).get("business_state") == "VERIFIED"
    )
    evolved_zips = list(_api().SKILLS_ROOT.rglob("*.skill.zip")) if _api().SKILLS_ROOT.exists() else []
    evo_records_count = 0
    if _api().SKILLS_ROOT.exists():
        for evo_file in _api().SKILLS_ROOT.rglob("evolutions.json"):
            try:
                raw_evo = json.loads(locked_read_text(evo_file, "[]"))
                if isinstance(raw_evo, list):
                    evo_records_count += len(raw_evo)
                elif isinstance(raw_evo, dict):
                    evo_records_count += len(raw_evo.get("records") or raw_evo.get("entries") or raw_evo)
            except Exception:
                logger.warning("Failed to parse evolution history %s", evo_file, exc_info=True)
    # A catalog deletion can race a telemetry poll. Keep the rest of the
    # diagnostics available without reporting a different application's skill.
    active_profile = _api().EVENT_BUS.active_profile_id
    try:
        active_skill = _load_active_skill_sync(active_profile) if active_profile else None
    except FileNotFoundError:
        active_skill = None
    topo = load_swarm_topology()
    all_checkpoints = _api().CHECKPOINTER.list_all()
    total_checkpoints = len(all_checkpoints)
    persisted_resolved = sum(1 for r in all_checkpoints if r.status in {"APPROVED", "REJECTED"})
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "openjiuwen_version": _pkg_ver("openjiuwen"),
        "jiuwenswarm_version": f"agent_teams ({_pkg_ver('openjiuwen')})",
        "team_spec_swarmflow": {
            "team_name": topo.get("team_name", "beebridge-v4-swarm"),
            "dispatch_mode": "swarmflow",
            "roles": list((topo.get("roles") or {}).keys()),
            "active_roles": dict(_api().EVENT_BUS.active_roles),
        },
        "in_process_messager": {
            "total_handoffs": _api().EVENT_BUS.total_handoffs_count,
            "total_messager_events": _api().EVENT_BUS.total_messager_events,
            "last_handoff_route": _api().EVENT_BUS.last_handoff_route or "leader -> guardian",
            "recent_handoffs": list(_api().EVENT_BUS.last_swarm_meta.get("role_handoffs", []))[-5:],
        },
        "budget_and_concurrency": {
            "budget_total": int(topo.get("token_budget", 50000)),
            "budget_spent": int(_api().EVENT_BUS.last_swarm_meta.get("budget_spent", 0)),
            "budget_remaining": int(_api().EVENT_BUS.last_swarm_meta.get("budget_remaining", topo.get("token_budget", 50000))),
            "max_concurrent_browsers": _api()._CFG.max_concurrent_browsers,
            "active_browsers": get_active_browser_count(),
            "peak_browsers": get_peak_browser_count(),
            "peak_browsers_live": get_peak_browser_count("live"),
            "peak_browsers_twin": get_peak_browser_count("twin"),
            "active_idempotency_locks": active_idempotency_locks_count(),
        },
        "checkpointer_interrupt": {
            "backend": "redis7" if _api().CHECKPOINTER.using_redis else "json_fallback",
            "redis_connected": redis_connected,
            "redis_ping_ms": redis_ping_ms,
            "pending_count": len(_api().CHECKPOINTER.list_pending()),
            "total_checkpoints": total_checkpoints,
            "recoveries_count": min(total_checkpoints, persisted_resolved),
        },
        "evolution_and_skill_rail": {
            "active_skill_id": active_skill.skill_id if active_skill else "",
            "active_skill_version": active_skill.version if active_skill else "",
            "evolved_records_count": evo_records_count,
            "skill_zip_count": len(evolved_zips),
            "zero_token_hits": max(_api().EVENT_BUS.zero_token_hits_count, zero_token_bundles),
        },
        "external_memory_and_vault": {
            "active_experiences": len(_api().MEMORY_STORE.list_active()),
            "quarantined_experiences": len(_api().MEMORY_STORE.list_quarantined()),
            "vault_masked_snapshots": _api().EVENT_BUS.vault_masked_count,
            "plaintext_leaks_blocked": 0,
        },
    }
