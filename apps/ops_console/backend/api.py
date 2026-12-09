"""蜂桥 4.0 控制面 FastAPI 应用装配入口（鉴权、限流、trace_id 中间件与领域 Router 注册）。"""
from __future__ import annotations

from collections import deque
import hmac
import logging
import math
import os
from pathlib import Path
import time
import uuid
from typing import Any, Deque, Dict, List, Literal, Optional

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from apps.ops_console.backend.event_bus import ConsoleEventBus
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger, ExternalMemoryStore
from packages.openjiuwen_legacy_mcp.config import get_settings
from packages.openjiuwen_legacy_mcp.fault_catalog import FaultId
from packages.openjiuwen_legacy_mcp.logging_config import (
    configure_logging,
    reset_trace_id,
    set_trace_id,
)
from packages.openjiuwen_legacy_mcp.mcp_server import LegacyMCPServer
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer
from packages.twin_sandbox.profiles import list_target_profiles

configure_logging()
logger = logging.getLogger(__name__)
_CFG = get_settings()
REPO_ROOT = _CFG.repo_root
RUNTIME_DIR = Path(__file__).resolve().parent / ".runtime"
SKILLS_ROOT = REPO_ROOT / "packages" / "swarm_agents" / "skills"
FRONTEND_DIR = Path(__file__).resolve().parents[1] / "frontend"
FRONTEND_HTML = FRONTEND_DIR / "index.html"

CHECKPOINTER = PersistentInterruptCheckpointer(RUNTIME_DIR / "interrupts.json", redis_url=_CFG.redis_url)
LEDGER = AuditLedger(RUNTIME_DIR / "audit_ledger.json")
MEMORY_STORE = ExternalMemoryStore(store_path=RUNTIME_DIR / "external_memory.json")
EVENT_BUS = ConsoleEventBus(max_history=250)

_ALLOWED_CORS_ORIGINS = [
    o for o in (_CFG.ops_console_cors_origins or []) if o and o != "*"
] or ["http://127.0.0.1:8100", "http://localhost:8100"]

app = FastAPI(title="BeeBridge 4.0 Ops Console API", version="4.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-API-Key", "X-Trace-Id"],
)
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


def _get_console_api_key() -> str:
    return (os.getenv("OPS_CONSOLE_API_KEY") or _CFG.ops_console_api_key or "").strip()


def _get_approver_api_key() -> str:
    env_key = (os.getenv("OPS_APPROVER_API_KEY") or "").strip()
    if env_key:
        return env_key
    env_mode = (os.getenv("BEEBRIDGE_ENV") or _CFG.beebridge_env or "development").strip().lower()
    if env_mode == "production":
        return (_CFG.ops_approver_api_key or "").strip()
    return (_CFG.ops_approver_api_key or _get_console_api_key()).strip()


def _is_public_demo_mode() -> bool:
    raw = os.getenv("PUBLIC_DEMO_MODE")
    if raw is not None:
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return bool(_CFG.public_demo_mode)


def _get_demo_rate_limit_per_min() -> int:
    raw = os.getenv("DEMO_RATE_LIMIT_PER_MIN")
    if raw is not None and raw.strip():
        try:
            return max(1, int(raw.strip()))
        except ValueError:
            logger.warning("Invalid DEMO_RATE_LIMIT_PER_MIN=%r; falling back to default", raw)
    return max(1, int(_CFG.demo_rate_limit_per_min))


class SlidingWindowRateLimiter:
    """轻量级内存滑动窗口 IP 限流器（仅在 PUBLIC_DEMO_MODE=true 时激活）。"""

    def __init__(self, window_seconds: float = 60.0) -> None:
        self.window_seconds = window_seconds
        self._hits: Dict[str, Deque[float]] = {}

    def reset(self) -> None:
        self._hits.clear()

    def check(self, client_ip: str, limit: int, now: Optional[float] = None) -> tuple[bool, int]:
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.window_seconds
        q = self._hits.setdefault(client_ip, deque())
        while q and q[0] <= cutoff:
            q.popleft()
        if len(q) >= limit:
            retry_after = max(1, int(self.window_seconds - (ts - q[0])) + 1)
            return False, retry_after
        q.append(ts)
        if len(self._hits) > 2048:
            stale = [ip for ip, dq in self._hits.items() if not dq or dq[-1] <= cutoff]
            for ip in stale:
                self._hits.pop(ip, None)
        return True, 0


DEMO_RATE_LIMITER = SlidingWindowRateLimiter(window_seconds=60.0)
_INTERRUPT_FAULTS: Dict[str, List[FaultId]] = {}
_INTERRUPT_PROFILES: Dict[str, str] = {}
_RUNTIME_MCP_SERVER = LegacyMCPServer()
for _init_prof in list_target_profiles(RUNTIME_DIR / "profiles"):
    _RUNTIME_MCP_SERVER.register_profile_tool(_init_prof)

_RATE_LIMITED_POST_PREFIXES = (
    "/api/scenarios/",
    "/api/mcp/trigger",
    "/api/approvals/",
    "/api/chaos/",
)


@app.middleware("http")
async def trace_id_middleware(request: Request, call_next: Any) -> Any:
    """透传或自动生成 X-Trace-Id，绑定结构化日志上下文并记录请求耗时。"""
    trace_id = (request.headers.get("x-trace-id") or "").strip() or uuid.uuid4().hex[:16]
    token = set_trace_id(trace_id)
    t0 = time.perf_counter()
    try:
        response = await call_next(request)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        response.headers["X-Trace-Id"] = trace_id
        logger.info(
            "http_request method=%s path=%s status=%s latency_ms=%.2f",
            request.method,
            request.url.path,
            response.status_code,
            latency_ms,
        )
        return response
    finally:
        reset_trace_id(token)


@app.middleware("http")
async def public_demo_rate_limit_middleware(request: Request, call_next: Any) -> Any:
    if _is_public_demo_mode() and request.method.upper() == "POST":
        path = request.url.path
        if any(path.startswith(p) for p in _RATE_LIMITED_POST_PREFIXES):
            fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
            client_ip = fwd or (request.client.host if request.client else "unknown")
            limit = _get_demo_rate_limit_per_min()
            allowed, retry_after = DEMO_RATE_LIMITER.check(client_ip, limit)
            if not allowed:
                return JSONResponse(
                    status_code=429,
                    content={
                        "error_code": "RATE_LIMIT_EXCEEDED",
                        "message": f"Public demo rate limit exceeded ({limit} requests/min per IP). Retry in {retry_after}s.",
                        "retry_after_seconds": retry_after,
                    },
                    headers={"Retry-After": str(retry_after)},
                )
    return await call_next(request)


async def require_console_auth(
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> str:
    expected = _get_console_api_key()
    if not expected:
        raise HTTPException(
            status_code=500,
            detail={"error_code": "AUTH_MISCONFIGURED", "message": "OPS_CONSOLE_API_KEY is not configured"},
        )
    token = (x_api_key or "").strip()
    if not token and authorization:
        scheme, _, cred = authorization.strip().partition(" ")
        if scheme.lower() == "bearer":
            token = cred.strip()
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(
            status_code=401,
            detail={"error_code": "UNAUTHORIZED", "message": "Missing or invalid X-API-Key / Bearer token"},
        )
    return token


async def require_demo_or_console_auth(
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> str:
    """PUBLIC_DEMO_MODE=false 时严格要求 X-API-Key；开启公网体验模式时放行受控只读/演练接口。"""
    if _is_public_demo_mode():
        return "public_demo"
    return await require_console_auth(x_api_key=x_api_key, authorization=authorization)


async def require_approver_auth(
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> str:
    """Maker-Checker 审批鉴权：生产/配置独立 OPS_APPROVER_API_KEY 时拒绝仅持操作密钥者越权审批。"""
    env_mode = (os.getenv("BEEBRIDGE_ENV") or _CFG.beebridge_env or "development").strip().lower()
    if _is_public_demo_mode() and env_mode != "production":
        return "public_demo_approver"
    expected_approver = _get_approver_api_key()
    expected_console = _get_console_api_key()
    if not expected_approver:
        raise HTTPException(
            status_code=500,
            detail={"error_code": "AUTH_MISCONFIGURED", "message": "OPS_APPROVER_API_KEY is not configured"},
        )
    token = (x_api_key or "").strip()
    if not token and authorization:
        scheme, _, cred = authorization.strip().partition(" ")
        if scheme.lower() == "bearer":
            token = cred.strip()
    if not token:
        raise HTTPException(
            status_code=401,
            detail={"error_code": "UNAUTHORIZED", "message": "Missing X-API-Key / Bearer token for approver"},
        )
    if hmac.compare_digest(token, expected_approver):
        return "approver" if expected_approver != expected_console else "dev_operator_approver"
    if expected_console and hmac.compare_digest(token, expected_console):
        raise HTTPException(
            status_code=403,
            detail={
                "error_code": "MAKER_CHECKER_FORBIDDEN",
                "message": "Operator API key cannot approve HITL requests; OPS_APPROVER_API_KEY is required.",
            },
        )
    raise HTTPException(
        status_code=401,
        detail={"error_code": "UNAUTHORIZED", "message": "Invalid approver X-API-Key / Bearer token"},
    )


class ResumeRequest(BaseModel):
    decision: Literal["APPROVE", "REJECT"]
    approver_id: str = "ops_duty_lead"
    comment: str = ""
    auto_execute: bool = True


class MCPTriggerRequest(BaseModel):
    tool_name: str = "erp.create_voucher"
    profile_id: str = "dolibarr-erp-sync"
    idempotency_key: str = ""
    vendor: str = Field(default="阿里云华东节点")
    amount: float = Field(default=15800.0)
    tax_id: str = Field(default="91330100MA2800001X", max_length=64)
    sync_treasury: bool = True
    approved_interrupt_id: str = ""
    faults: Optional[List[FaultId]] = None

    @field_validator("vendor")
    @classmethod
    def _validate_vendor(cls, v: str) -> str:
        clean = (v or "").strip()
        if not clean or len(clean) > 120:
            raise ValueError("vendor must be a non-empty string with length 1..120")
        return clean

    @field_validator("amount")
    @classmethod
    def _validate_amount(cls, v: float) -> float:
        if not math.isfinite(v) or v <= 0 or v > 1_000_000_000:
            raise ValueError("amount must be a finite number in (0, 1_000_000_000]")
        return round(float(v), 2)


class ProfileImportRequest(BaseModel):
    profile: Optional[Dict[str, Any]] = None
    template_id: Optional[str] = None
    raw_json: Optional[str] = None


class ChaosSetRequest(BaseModel):
    faults: List[FaultId] = []


# Register domain routers after auth dependencies and schemas are defined
from apps.ops_console.backend.routers import approvals, profiles, scenarios, telemetry  # noqa: E402

app.include_router(telemetry.router)
app.include_router(approvals.router)
app.include_router(profiles.router)
app.include_router(scenarios.router)
