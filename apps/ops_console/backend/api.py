"""蜂桥控制面 FastAPI 应用装配入口（鉴权、限流、trace_id 中间件与领域 Router 注册）。"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hmac
import logging
from packages.openjiuwen_legacy_mcp.version import RELEASE, VERSION
import os
from pathlib import Path
import time
import uuid
from typing import Any, Dict, List, Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from apps.ops_console.backend.event_bus import ConsoleEventBus
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger, ExternalMemoryStore
from packages.openjiuwen_legacy_mcp.amounts import as_money
from packages.openjiuwen_legacy_mcp.config import get_settings
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.distributed_state import (
    DistributedRateLimiter,
    InMemorySlidingWindowRateLimiter as SlidingWindowRateLimiter,  # noqa: F401
)
from packages.openjiuwen_legacy_mcp.fault_catalog import FaultId
from packages.openjiuwen_legacy_mcp.logging_config import (
    configure_logging,
    reset_trace_id,
    set_trace_id,
)
from packages.openjiuwen_legacy_mcp.mcp_server import LegacyMCPServer
from packages.openjiuwen_legacy_mcp.metrics import record_http_request
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer
from packages.openjiuwen_legacy_mcp.user_settings import apply_settings_to_env, load_user_settings
from packages.twin_sandbox.profiles import list_target_profiles

configure_logging()
logger = logging.getLogger(__name__)
_CFG = get_settings()
REPO_ROOT = _CFG.repo_root
RUNTIME_DIR = Path(__file__).resolve().parent / ".runtime"
SKILLS_ROOT = REPO_ROOT / "packages" / "swarm_agents" / "skills"
FRONTEND_DIR = Path(__file__).resolve().parents[1] / "frontend"
FRONTEND_DIST_DIR = FRONTEND_DIR / "dist"
FRONTEND_HTML = FRONTEND_DIST_DIR / "index.html"


def get_profile_vault() -> CredentialVault:
    """获取按应用隔离的 Fernet 持久化凭据库（零明文落盘、永不回传前端）。"""
    return CredentialVault(
        master_key=_CFG.credential_vault_key,
        storage_path=RUNTIME_DIR / "vault.enc.json",
    )


def get_desktop_profiles_dir() -> Path:
    return RUNTIME_DIR / "desktop_profiles"


def get_run_history_path() -> Path:
    return RUNTIME_DIR / "run_history.json"

CHECKPOINTER = PersistentInterruptCheckpointer(RUNTIME_DIR / "interrupts.json", redis_url=_CFG.redis_url)
LEDGER = AuditLedger(RUNTIME_DIR / "audit_ledger.json")
MEMORY_STORE = ExternalMemoryStore(store_path=RUNTIME_DIR / "external_memory.json")
EVENT_BUS = ConsoleEventBus(max_history=250, redis_url=_CFG.redis_url, runtime_dir=RUNTIME_DIR)

if (RUNTIME_DIR / "user_settings.json").exists():
    try:
        apply_settings_to_env(load_user_settings(RUNTIME_DIR), get_profile_vault())
    except Exception as _startup_settings_exc:
        logger.warning("Failed to apply persisted user settings on startup: %s", _startup_settings_exc)

_ALLOWED_CORS_ORIGINS = [
    o for o in (_CFG.ops_console_cors_origins or []) if o and o != "*"
] or ["http://127.0.0.1:8100", "http://localhost:8100"]

@asynccontextmanager
async def _lifespan(_: FastAPI):
    from apps.ops_console.backend.execution_service import stop_local_expense_portal

    try:
        yield
    finally:
        await asyncio.to_thread(stop_local_expense_portal)


app = FastAPI(title=f"BeeBridge {RELEASE} Ops Console API", version=VERSION, lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-API-Key", "X-Trace-Id"],
)
if (FRONTEND_DIST_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST_DIR / "assets")), name="spa_assets")
if FRONTEND_DIST_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIST_DIR)), name="static")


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


def _is_local_desktop_mode() -> bool:
    """仅当显式开启 BEEBRIDGE_LOCAL_NO_AUTH 且非生产环境时放行本机桌面免密钥模式。"""
    env_mode = (os.getenv("BEEBRIDGE_ENV") or _CFG.beebridge_env or "development").strip().lower()
    if env_mode == "production":
        return False
    raw = (os.getenv("BEEBRIDGE_LOCAL_NO_AUTH") or "").strip().lower()
    return raw in {"1", "true", "yes"}


def _get_demo_rate_limit_per_min() -> int:
    raw = os.getenv("DEMO_RATE_LIMIT_PER_MIN")
    if raw is not None and raw.strip():
        try:
            return max(1, int(raw.strip()))
        except ValueError:
            logger.warning("Invalid DEMO_RATE_LIMIT_PER_MIN=%r; falling back to default", raw)
    return max(1, int(_CFG.demo_rate_limit_per_min))


DEMO_RATE_LIMITER = DistributedRateLimiter(redis_url=_CFG.redis_url, window_seconds=60.0)
_INTERRUPT_FAULTS: Dict[str, List[FaultId]] = {}
_INTERRUPT_PROFILES: Dict[str, str] = {}

_RATE_LIMITED_POST_PREFIXES = (
    "/api/scenarios/",
    "/api/mcp/trigger",
    "/api/approvals/",
    "/api/chaos/",
    "/api/desktop/",
    "/api/plans/",
    "/api/transfers/",
    "/api/profiles/discover",
)


@app.middleware("http")
async def trace_id_middleware(request: Request, call_next: Any) -> Any:
    """透传或自动生成 X-Trace-Id，绑定结构化日志上下文并记录请求耗时。"""
    trace_id = (request.headers.get("x-trace-id") or "").strip() or uuid.uuid4().hex[:16]
    token = set_trace_id(trace_id)
    t0 = time.perf_counter()
    try:
        response = await call_next(request)
        elapsed_sec = time.perf_counter() - t0
        latency_ms = round(elapsed_sec * 1000.0, 2)
        response.headers["X-Trace-Id"] = trace_id
        record_http_request(request.url.path, request.method, response.status_code, elapsed_sec)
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
    if _is_local_desktop_mode():
        return "local_desktop"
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
    if _is_local_desktop_mode():
        return "local_desktop"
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
    payload: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("vendor")
    @classmethod
    def _validate_vendor(cls, v: str) -> str:
        clean = (v or "").strip()
        if not clean or len(clean) > 120:
            raise ValueError("vendor must be a non-empty string with length 1..120")
        return clean

    @field_validator("amount", mode="before")
    @classmethod
    def _validate_amount(cls, v: object) -> float:
        return as_money(v)


class ProfileImportRequest(BaseModel):
    profile: Optional[Dict[str, Any]] = None
    template_id: Optional[str] = None
    raw_json: Optional[str] = None


class ChaosSetRequest(BaseModel):
    faults: List[FaultId] = []


# Register domain routers after auth dependencies and schemas are defined
from apps.ops_console.backend.routers import (  # noqa: E402
    approvals,
    desktop,
    desktop_bindings,
    desktop_batches,
    order_batches,
    plans,
    demonstrations,
    transfers,
    profiles,
    scenarios,
    settings,
    telemetry,
)

_RUNTIME_MCP_SERVER: LegacyMCPServer = profiles.build_profile_server(list_target_profiles(RUNTIME_DIR / "profiles"))
_ROUTER_MODULES: tuple[Any, ...] = (telemetry, approvals, desktop, desktop_bindings, desktop_batches, order_batches, plans,
                                    demonstrations, transfers, profiles, scenarios, settings)
for _router_mod in _ROUTER_MODULES:
    app.include_router(_router_mod.router)

if os.getenv("BEEBRIDGE_WINDOWS_VISION") == "1":
    import sys
    from apps.ops_console.backend.routers.windows_vision import installed_router
    app.include_router(installed_router(sys.modules[__name__]))

# Only a read-only availability hint is served on the general console.
@app.get("/api/nocode", dependencies=[Depends(require_console_auth)])
async def nocode_availability():
    return {"enabled": False, "apps": [], "state": None}
