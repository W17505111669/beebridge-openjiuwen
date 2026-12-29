"""蜂桥 BeeBridge 4.0 统一配置中心（环境变量规范化、别名回退与安全默认值告警）。"""
from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import List

from dotenv import load_dotenv
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ENV_PATH = _REPO_ROOT / ".env"
_WEAK_VAULT_KEYS = {
    "",
    "beebridge_dev_vault_master_key_change_in_prod",
    "change-me",
    "default",
}
_WEAK_API_KEYS = {
    "",
    "beebridge_console_dev_token_2026",
    "change-me",
    "default",
}


def _env_first(*names: str, default: str = "") -> str:
    for name in names:
        val = os.getenv(name)
        if val is not None and val.strip() != "":
            return val.strip()
    return default


def is_local_only() -> bool:
    """The desktop launcher opts in by default. Other entry points keep their existing behavior."""
    return os.getenv("BEEBRIDGE_LOCAL_ONLY", "false").strip().lower() not in {"0", "false", "no", "off"}


class BeeBridgeSettings(BaseModel):
    """全仓库唯一受控配置契约，消除多模块环境变量各自为政问题。"""

    repo_root: Path = Field(default=_REPO_ROOT)
    beebridge_env: str = Field(default="development")
    credential_vault_key: str = Field(default="beebridge_dev_vault_master_key_change_in_prod")
    dolibarr_erp_url: str = Field(default="http://127.0.0.1:8101")
    dolibarr_treasury_url: str = Field(default="http://127.0.0.1:8102")
    dolibarr_admin_user: str = Field(default="admin")
    dolibarr_admin_password: str = Field(default="BeeBridgeAdmin2026")
    mariadb_host: str = Field(default="127.0.0.1")
    mariadb_port: int = Field(default=33060)
    mariadb_user: str = Field(default="doli")
    mariadb_password: str = Field(default="doli_pass_2026")
    dolibarr_erp_db: str = Field(default="doli_erp")
    dolibarr_treasury_db: str = Field(default="doli_treasury")
    redis_url: str = Field(default="redis://127.0.0.1:6379/0")
    chaos_proxy_url: str = Field(default="http://127.0.0.1:8103")
    ops_console_port: int = Field(default=8100)
    ops_console_api_key: str = Field(default="beebridge_console_dev_token_2026")
    ops_approver_api_key: str = Field(default="")
    hitl_approval_ttl_sec: int = Field(default=86400)
    ops_console_cors_origins: List[str] = Field(
        default_factory=lambda: ["http://127.0.0.1:8100", "http://localhost:8100"]
    )
    db_oracle_mode: bool = Field(default=False)
    high_amount_threshold: float = Field(default=50000.0)
    playwright_headless: bool = Field(default=True)
    max_concurrent_browsers: int = Field(default=2)
    public_demo_mode: bool = Field(default=False)
    demo_rate_limit_per_min: int = Field(default=12)
    legacy_expense_portal_url: str = Field(default="http://127.0.0.1:8104")
    expense_portal_user: str = Field(default="finance_ops")
    expense_portal_password: str = Field(default="ExpensePass2026!")
    llm_model_name: str = Field(default="qwen-plus")
    vlm_model_name: str = Field(default="qwen3-vl-plus")


@lru_cache(maxsize=1)
def _cached_settings() -> BeeBridgeSettings:
    load_dotenv(_ENV_PATH, override=False)
    beebridge_env = _env_first("BEEBRIDGE_ENV", default="development").lower()
    vault_key = _env_first(
        "CREDENTIAL_VAULT_KEY",
        "VAULT_MASTER_KEY",
        "BEEBRIDGE_VAULT_KEY",
        default="beebridge_dev_vault_master_key_change_in_prod",
    )
    console_api_key = _env_first("OPS_CONSOLE_API_KEY", default="beebridge_console_dev_token_2026")
    approver_api_key = _env_first("OPS_APPROVER_API_KEY", default="")
    dolibarr_admin_password = _env_first("DOLIBARR_ADMIN_PASSWORD", default="BeeBridgeAdmin2026")
    mariadb_password = _env_first("MARIADB_PASSWORD", default="doli_pass_2026")
    expense_portal_password = _env_first("EXPENSE_PORTAL_PASSWORD", default="ExpensePass2026!")
    if beebridge_env == "production":
        if vault_key in _WEAK_VAULT_KEYS:
            raise RuntimeError("BEEBRIDGE_ENV=production requires a strong CREDENTIAL_VAULT_KEY.")
        if console_api_key in _WEAK_API_KEYS:
            raise RuntimeError("BEEBRIDGE_ENV=production requires a strong OPS_CONSOLE_API_KEY.")
        if approver_api_key in _WEAK_API_KEYS:
            raise RuntimeError("BEEBRIDGE_ENV=production requires a strong OPS_APPROVER_API_KEY.")
        if approver_api_key == console_api_key:
            raise RuntimeError(
                "BEEBRIDGE_ENV=production requires OPS_APPROVER_API_KEY to be distinct from OPS_CONSOLE_API_KEY (Maker-Checker)."
            )
        if dolibarr_admin_password in {"", "BeeBridgeAdmin2026"}:
            raise RuntimeError("BEEBRIDGE_ENV=production requires a non-default DOLIBARR_ADMIN_PASSWORD.")
        if mariadb_password in {"", "doli_pass_2026"}:
            raise RuntimeError("BEEBRIDGE_ENV=production requires a non-default MARIADB_PASSWORD.")
        if expense_portal_password in {"", "ExpensePass2026!"}:
            raise RuntimeError("BEEBRIDGE_ENV=production requires a non-default EXPENSE_PORTAL_PASSWORD.")
    else:
        if not approver_api_key:
            approver_api_key = console_api_key
        if vault_key in _WEAK_VAULT_KEYS:
            logger.warning(
                "CREDENTIAL_VAULT_KEY is using a development default or weak value; "
                "set a strong secret in .env before production deployment."
            )

    return BeeBridgeSettings(
        beebridge_env=beebridge_env,
        credential_vault_key=vault_key,
        dolibarr_erp_url=_env_first("DOLIBARR_ERP_URL", "TARGET_ERP_URL", default="http://127.0.0.1:8101").rstrip("/"),
        dolibarr_treasury_url=_env_first(
            "DOLIBARR_TREASURY_URL", "TARGET_FINANCE_URL", default="http://127.0.0.1:8102"
        ).rstrip("/"),
        dolibarr_admin_user=_env_first("DOLIBARR_ADMIN_USER", default="admin"),
        dolibarr_admin_password=dolibarr_admin_password,
        mariadb_host=_env_first("MARIADB_HOST", default="127.0.0.1"),
        mariadb_port=int(_env_first("MARIADB_PORT", default="33060")),
        mariadb_user=_env_first("MARIADB_USER", default="doli"),
        mariadb_password=mariadb_password,
        dolibarr_erp_db=_env_first("DOLIBARR_ERP_DB", default="doli_erp"),
        dolibarr_treasury_db=_env_first("DOLIBARR_TREASURY_DB", default="doli_treasury"),
        redis_url=os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0").strip(),
        chaos_proxy_url=_env_first("CHAOS_PROXY_URL", default="http://127.0.0.1:8103").rstrip("/"),
        ops_console_port=int(_env_first("OPS_CONSOLE_PORT", default="8100")),
        ops_console_api_key=console_api_key,
        ops_approver_api_key=approver_api_key,
        hitl_approval_ttl_sec=max(1, int(_env_first("HITL_APPROVAL_TTL_SEC", default="86400"))),
        ops_console_cors_origins=[
            o.strip()
            for o in _env_first(
                "OPS_CONSOLE_CORS_ORIGINS",
                default="http://127.0.0.1:8100,http://localhost:8100",
            ).split(",")
            if o.strip()
        ],
        db_oracle_mode=_env_first("DB_ORACLE_MODE", default="false").lower() == "true",
        high_amount_threshold=float(_env_first("HIGH_AMOUNT_THRESHOLD", default="50000")),
        playwright_headless=_env_first("PLAYWRIGHT_HEADLESS", default="true").lower() != "false",
        max_concurrent_browsers=max(1, int(_env_first("MAX_CONCURRENT_BROWSERS", default="2"))),
        public_demo_mode=_env_first("PUBLIC_DEMO_MODE", default="false").lower() == "true",
        demo_rate_limit_per_min=max(1, int(_env_first("DEMO_RATE_LIMIT_PER_MIN", default="12"))),
        legacy_expense_portal_url=_env_first("LEGACY_EXPENSE_PORTAL_URL", default="http://127.0.0.1:8104").rstrip("/"),
        expense_portal_user=_env_first("EXPENSE_PORTAL_USER", default="finance_ops"),
        expense_portal_password=expense_portal_password,
        llm_model_name=_env_first("LLM_MODEL_NAME", default="qwen-plus"),
        vlm_model_name=_env_first("VLM_MODEL_NAME", default="qwen3-vl-plus"),
    )


def get_settings(reload: bool = False) -> BeeBridgeSettings:
    """获取全仓库唯一 BeeBridgeSettings 单例（支持测试场景 reload=True）。"""
    if reload:
        _cached_settings.cache_clear()
    return _cached_settings()
