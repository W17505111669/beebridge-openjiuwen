"""控制面用户偏好设置、Vault 加密大模型密钥管理、连通性测试、CDP 浏览器启动与脱敏诊断路由。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import inspect
import logging
import os
import platform
import sys
import time
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException
import httpx
from pydantic import BaseModel, StrictBool

from apps.ops_console.backend import execution_service as svc
from apps.ops_console.backend.api import (
    require_console_auth,
    require_demo_or_console_auth,
)
from packages.openjiuwen_legacy_mcp import tier1_compiled as _tier1
from packages.openjiuwen_legacy_mcp.config import is_local_only
from packages.openjiuwen_legacy_mcp.desktop_models import flash_mode, flash_key, inference_options, probe_state
from packages.openjiuwen_legacy_mcp.sanitizer import sanitize_text
from packages.openjiuwen_legacy_mcp.user_settings import (
    LLM_PROVIDER_PRESETS,
    UserRuntimeSettings,
    apply_settings_to_env,
    detect_installed_browsers,
    launch_cdp_browser,
    load_user_settings,
    mask_secret,
    probe_cdp_endpoint,
    read_vault_secret_text,
    resolve_effective_browser_options,
    save_user_settings,
    validate_endpoint_url,
)
from packages.twin_sandbox.profiles import list_desktop_profiles, list_target_profiles

logger = logging.getLogger(__name__)
router = APIRouter(tags=["settings"])

_PLACEHOLDER_KEYS = frozenset({"", "your_api_key_here", "your_vlm_api_key_here"})
_ENV_SYNC_FIELDS = (
    ("llm_base_url", "LLM_BASE_URL"),
    ("llm_model_name", "LLM_MODEL_NAME"),
    ("vlm_base_url", "VLM_BASE_URL"),
    ("vlm_model_name", "VLM_MODEL_NAME"),
)


def _api() -> Any:
    from apps.ops_console.backend import api as ops_api

    return ops_api


def _resolve_active_secret(vault: Any, ref_key: str, env_var: str) -> str:
    if flash_mode() and ref_key in {"llm_api_key","vlm_api_key"}:
        return flash_key(_api().RUNTIME_DIR)
    vault_val = read_vault_secret_text(vault, ref_key)
    if vault_val and vault_val not in _PLACEHOLDER_KEYS:
        return vault_val
    env_val = (os.getenv(env_var) or "").strip()
    if env_val and env_val not in _PLACEHOLDER_KEYS:
        return env_val
    return ""


def _safe_resident_browser_status() -> Dict[str, Any]:
    status_fn = getattr(_tier1, "get_resident_browser_status", None)
    if not callable(status_fn):
        return {"open": False}
    try:
        raw = status_fn()
    except Exception as exc:
        logger.debug("Resident browser status probe failed: %s", exc)
        return {"open": False}
    return dict(raw) if isinstance(raw, dict) else {"open": False}


def _overlay_env_model_settings(settings_dict: Dict[str, Any]) -> bool:
    """当已保存配置缺失模型端点/模型名时，以 .env 对应非密钥环境变量回填展示值。"""
    if flash_mode():
        preset = LLM_PROVIDER_PRESETS["deepseek"]
        settings_dict["llm_provider"] = "deepseek"
        for field_name, _ in _ENV_SYNC_FIELDS:
            settings_dict[field_name] = preset[field_name]
        return True
    synced = False
    for field_name, env_name in _ENV_SYNC_FIELDS:
        if str(settings_dict.get(field_name) or "").strip():
            continue
        env_val = (os.getenv(env_name) or "").strip()
        if not env_val:
            continue
        settings_dict[field_name] = env_val.rstrip("/") if field_name.endswith("_base_url") else env_val
        synced = True
    return synced


def _cdp_status(settings: UserRuntimeSettings) -> Dict[str, Any]:
    if is_local_only() and settings.browser_mode != "cdp":
        return {"connected": False, "browser": "", "pages_count": 0, "cdp_url": settings.cdp_url, "error": ""}
    return probe_cdp_endpoint(settings.cdp_url, 0.6)


async def _build_settings_response(settings: UserRuntimeSettings) -> Dict[str, Any]:
    vault = _api().get_profile_vault()
    llm_key = await asyncio.to_thread(_resolve_active_secret, vault, "llm_api_key", "LLM_API_KEY")
    vlm_key = await asyncio.to_thread(_resolve_active_secret, vault, "vlm_api_key", "VLM_API_KEY")
    installed_browsers, cdp_status = await asyncio.gather(
        asyncio.to_thread(detect_installed_browsers),
        asyncio.to_thread(_cdp_status, settings),
    )
    settings_dict = settings.model_dump()
    env_synced = _overlay_env_model_settings(settings_dict)
    return {
        "settings": settings_dict,
        "env_synced": bool(env_synced),
        "resident_browser_status": _safe_resident_browser_status(),
        "model_locked": flash_mode(),
        "presets": ({"deepseek": LLM_PROVIDER_PRESETS["deepseek"]} if flash_mode() else LLM_PROVIDER_PRESETS),
        "llm_key_configured": bool(llm_key),
        "llm_key_masked": mask_secret(llm_key),
        "vlm_key_configured": bool(vlm_key),
        "vlm_key_masked": mask_secret(vlm_key),
        "installed_browsers": installed_browsers,
        "cdp_status": cdp_status,
        "local_desktop_mode": _api()._is_local_desktop_mode(),
    }


class UpdateSettingsRequest(BaseModel):
    browser_mode: Optional[Literal["resident", "visible_persistent", "cdp", "headless"]] = None
    browser_channel: Optional[Literal["auto", "msedge", "chrome", "chromium"]] = None
    cdp_url: Optional[str] = None
    llm_provider: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_model_name: Optional[str] = None
    vlm_base_url: Optional[str] = None
    vlm_model_name: Optional[str] = None
    high_amount_threshold: Optional[float] = None
    developer_mode: Optional[bool] = None
    desktop_sparse_layout_remote: Optional[StrictBool] = None
    llm_api_key: Optional[str] = None
    vlm_api_key: Optional[str] = None


class TestLLMRequest(BaseModel):
    target: Literal["llm", "vlm"] = "llm"
    base_url: str = ""
    api_key: str = ""
    model_name: str = ""


class LaunchCDPBrowserRequest(BaseModel):
    channel: str = ""
    open_url: str = ""
    port: int = 0


class OpenResidentBrowserRequest(BaseModel):
    open_url: str = ""
    channel: str = ""


@router.get("/api/settings", dependencies=[Depends(require_demo_or_console_auth)])
async def get_settings_api() -> Dict[str, Any]:
    """返回用户运行时配置、服务商预设、脱敏密钥状态与本机浏览器/CDP 探测结果。"""
    settings = await asyncio.to_thread(load_user_settings, _api().RUNTIME_DIR)
    return await _build_settings_response(settings)


@router.put("/api/settings", dependencies=[Depends(require_console_auth)])
async def update_settings_api(req: UpdateSettingsRequest) -> Dict[str, Any]:
    """更新用户运行时配置；非空 API Key 经 Fernet Vault 加密落盘，永不写入明文 JSON。"""
    current = await asyncio.to_thread(load_user_settings, _api().RUNTIME_DIR)
    merged = current.model_dump()
    # The UI sends a delta relative to GET /settings, including defaults that
    # came from the launcher. Start with the same effective config on PUT.
    if flash_mode():
        _overlay_env_model_settings(merged)
        merged["llm_provider"]="deepseek"
    patch = req.model_dump(exclude_none=True, exclude={"llm_api_key", "vlm_api_key"})
    merged.update(patch)
    try:
        updated = UserRuntimeSettings.model_validate(merged)
    except Exception as exc:
        raise HTTPException(
            status_code=422,
            detail={"error_code": "INVALID_SETTINGS", "message": str(exc)},
        ) from exc

    vault = _api().get_profile_vault()
    if flash_mode():
        if updated.llm_provider!="deepseek" or any(url.rstrip("/")!="https://api.deepseek.com" for url in (updated.llm_base_url,updated.vlm_base_url)) or any(
                model!="deepseek-flash" for model in (updated.llm_model_name,updated.vlm_model_name)):
            raise HTTPException(422, detail="此启动方式仅支持 DeepSeek 官方地址和 deepseek-flash。")
        keys = {v.strip() for v in (req.llm_api_key,req.vlm_api_key) if v and v.strip()}
        if len(keys)>1:
            raise HTTPException(422,detail="图文共用同一个密钥，请只填写文本模型密钥。")
        if keys:
            await asyncio.to_thread(flash_key,_api().RUNTIME_DIR,keys.pop())
        saved = await asyncio.to_thread(save_user_settings, _api().RUNTIME_DIR, updated)
        return await _build_settings_response(saved)
    if req.llm_api_key is not None and req.llm_api_key.strip():
        await asyncio.to_thread(vault.put_secret, "llm_api_key", req.llm_api_key.strip())
    if req.vlm_api_key is not None and req.vlm_api_key.strip():
        await asyncio.to_thread(vault.put_secret, "vlm_api_key", req.vlm_api_key.strip())

    saved = await asyncio.to_thread(save_user_settings, _api().RUNTIME_DIR, updated)
    await asyncio.to_thread(apply_settings_to_env, saved, vault)
    return await _build_settings_response(saved)


@router.post("/api/settings/test-llm", dependencies=[Depends(require_console_auth)])
async def test_llm_connectivity_api(req: TestLLMRequest) -> Dict[str, Any]:
    """Validate model output against a fresh synthetic challenge."""
    from packages.openjiuwen_legacy_mcp.desktop_models import challenge, endpoint
    settings = await asyncio.to_thread(load_user_settings, _api().RUNTIME_DIR)
    vault = _api().get_profile_vault()
    preset = LLM_PROVIDER_PRESETS.get(settings.llm_provider, {})

    if req.target == "vlm":
        raw_base = (
            req.base_url.strip()
            or settings.vlm_base_url
            or (os.getenv("VLM_BASE_URL") or "").strip()
            or settings.llm_base_url
            or (os.getenv("LLM_BASE_URL") or "").strip()
            or str(preset.get("vlm_base_url") or preset.get("llm_base_url") or "")
        )
        model_name = (
            req.model_name.strip()
            or settings.vlm_model_name
            or (os.getenv("VLM_MODEL_NAME") or "").strip()
            or str(preset.get("vlm_model_name") or "")
        )
        api_key = (
            req.api_key.strip()
            or await asyncio.to_thread(_resolve_active_secret, vault, "vlm_api_key", "VLM_API_KEY")
            or await asyncio.to_thread(_resolve_active_secret, vault, "llm_api_key", "LLM_API_KEY")
        )
    else:
        raw_base = (
            req.base_url.strip()
            or settings.llm_base_url
            or (os.getenv("LLM_BASE_URL") or "").strip()
            or str(preset.get("llm_base_url") or "")
        )
        model_name = (
            req.model_name.strip()
            or settings.llm_model_name
            or (os.getenv("LLM_MODEL_NAME") or "").strip()
            or str(preset.get("llm_model_name") or "")
        )
        api_key = req.api_key.strip() or await asyncio.to_thread(
            _resolve_active_secret, vault, "llm_api_key", "LLM_API_KEY"
        )

    from types import SimpleNamespace
    values = SimpleNamespace(**{req.target+"_base_url":raw_base, req.target+"_model_name":model_name})
    try:
        config = endpoint(values, api_key, True, req.target, fallback=not req.base_url.strip())
    except ValueError:
        config = None
    if not config:
        return dict(ok=False, target=req.target, status_code=0, latency_ms=0,
                    message="仅本机模式需指定本机模型地址和名称。" if is_local_only()
                    else "请核对模型地址、名称和密钥。远程服务需要 HTTPS。")
    url, model_name, token = config
    content, verify = challenge(req.target)
    probe_state(req.target,config,False)
    payload = dict(model=model_name, messages=[{"role":"user","content":content}], max_tokens=96, temperature=0)
    payload.update(inference_options(url,model_name))
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    secrets_to_scrub = [api_key] if api_key else []
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=45.0, trust_env=False, follow_redirects=False) as client:
            resp = await client.post(url, headers=headers, json=payload)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    except httpx.TimeoutException:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "ok": False,
            "target": req.target,
            "latency_ms": latency_ms,
            "status_code": 0,
            "message": "模型 45 秒内未响应，请检查服务是否启动或仍在加载。",
        }
    except httpx.HTTPError as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        safe_err = sanitize_text(str(exc), registered_secrets=secrets_to_scrub)[:180]
        return {
            "ok": False,
            "target": req.target,
            "latency_ms": latency_ms,
            "status_code": 0,
            "message": f"网络连接失败：{safe_err} / Network connection failed.",
        }

    status_code = int(resp.status_code)
    if 200 <= status_code < 300:
        label = "图片读数" if req.target == "vlm" else "计算及 JSON 输出"
        try:
            item = resp.json()["choices"][0]
            msg = item["message"]
            ok = (not msg.get("tool_calls") and item.get("finish_reason") != "length"
                  and verify(msg["content"].strip()))
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
            ok = False
        probe_state(req.target,config,ok)
        detail = "通过" if ok else "未通过，服务有响应但答案错误或不完整"
        return dict(ok=ok, target=req.target, latency_ms=latency_ms, status_code=status_code,
                    message=f"{model_name} · {label}{detail}（{latency_ms} ms）")
    if status_code in {401, 403}:
        return {
            "ok": False,
            "target": req.target,
            "latency_ms": latency_ms,
            "status_code": status_code,
            "message": f"鉴权失败 (HTTP {status_code})：API Key 无效、已过期或无权限访问该模型 / Authentication failed.",
        }
    if status_code == 404:
        return {
            "ok": False,
            "target": req.target,
            "latency_ms": latency_ms,
            "status_code": status_code,
            "message": (
                "端点或模型不存在 (HTTP 404)：请检查 Base URL 与模型名称。DeepSeek 可填 https://api.deepseek.com "
                "或 https://api.deepseek.com/v1，其他 OpenAI 兼容服务通常需以 /v1 结尾 / Endpoint or model not found "
                "(try https://api.deepseek.com or a /v1-suffixed base URL)."
            ),
        }
    if status_code == 429:
        return {
            "ok": False,
            "target": req.target,
            "latency_ms": latency_ms,
            "status_code": status_code,
            "message": "触发限流或额度不足 (HTTP 429)：请检查账户余额或稍后重试 / Rate limited or quota exceeded.",
        }

    detail_snippet = sanitize_text(resp.text[:240], registered_secrets=secrets_to_scrub).strip()
    return {
        "ok": False,
        "target": req.target,
        "latency_ms": latency_ms,
        "status_code": status_code,
        "message": f"上游返回错误 HTTP {status_code}：{detail_snippet or '请检查模型端点配置'}",
    }


@router.post("/api/settings/launch-cdp-browser", dependencies=[Depends(require_console_auth)])
async def launch_cdp_browser_api(req: LaunchCDPBrowserRequest) -> Dict[str, Any]:
    """一键启动本机 Edge/Chrome 调试浏览器以便复用真实企业登录态。"""
    settings = await asyncio.to_thread(load_user_settings, _api().RUNTIME_DIR)
    eff_channel = (req.channel or "").strip() or settings.browser_channel
    eff_port = req.port
    if eff_port <= 0:
        parsed = urlparse(settings.cdp_url or "http://127.0.0.1:9222")
        eff_port = parsed.port or 9222
    return await asyncio.to_thread(
        launch_cdp_browser,
        _api().RUNTIME_DIR,
        channel=eff_channel,
        port=eff_port,
        open_url=req.open_url.strip(),
    )


@router.post("/api/settings/open-resident-browser", dependencies=[Depends(require_console_auth)])
async def open_resident_browser_api(req: OpenResidentBrowserRequest) -> Dict[str, Any]:
    """一键打开常驻可视浏览器（填表完成后保留页面），并将 browser_mode 持久化为 resident。"""
    clean_open_url = ""
    if req.open_url.strip():
        try:
            clean_open_url = validate_endpoint_url(req.open_url.strip(), "open_url")
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail={"error_code": "INVALID_OPEN_URL", "message": str(exc)},
            ) from exc

    open_fn = getattr(_tier1, "open_resident_browser", None)
    if not callable(open_fn):
        raise HTTPException(
            status_code=503,
            detail={"error_code": "RESIDENT_BROWSER_UNAVAILABLE", "message": "Resident browser support is not available"},
        )

    req_channel = (req.channel or "").strip().lower()
    if req_channel and req_channel not in {"auto", "msedge", "chrome", "chromium"}:
        raise HTTPException(
            status_code=422,
            detail={"error_code": "INVALID_CHANNEL", "message": f"Unsupported browser channel: {req.channel!r}"},
        )
    if req_channel in {"msedge", "chrome"}:
        eff_channel = req_channel
    elif req_channel == "chromium":
        eff_channel = ""
    else:
        browser_opts = await asyncio.to_thread(
            resolve_effective_browser_options,
            _api().RUNTIME_DIR,
            default_headless=_api()._CFG.playwright_headless,
        )
        eff_channel = str(browser_opts.get("browser_channel") or "")

    user_data_dir = str((_api().RUNTIME_DIR / "browser_profile").resolve())
    try:
        raw_result = open_fn(user_data_dir=user_data_dir, channel=eff_channel, open_url=clean_open_url)
        if inspect.isawaitable(raw_result):
            raw_result = await raw_result
    except Exception as exc:
        logger.warning("Failed to open resident browser: %s", exc)
        return {
            "ok": False,
            "browser_mode": "resident",
            "message": f"常驻浏览器启动失败：{sanitize_text(str(exc))[:240]}",
            "current_url": "",
        }
    result: Dict[str, Any] = dict(raw_result) if isinstance(raw_result, dict) else {}
    ok = bool(result.get("ok", True))

    if ok:
        current = await asyncio.to_thread(load_user_settings, _api().RUNTIME_DIR)
        if current.browser_mode != "resident":
            updated = current.model_copy(update={"browser_mode": "resident"})
            await asyncio.to_thread(save_user_settings, _api().RUNTIME_DIR, updated)

    out: Dict[str, Any] = dict(result)
    out["ok"] = ok
    out["browser_mode"] = "resident"
    out.setdefault(
        "message",
        "已打开常驻可视浏览器，填表完成后页面将保留。" if ok else "常驻浏览器启动失败。",
    )
    out.setdefault("current_url", clean_open_url)
    return out


@router.get("/api/settings/diagnostics", dependencies=[Depends(require_console_auth)])
async def get_settings_diagnostics_api() -> Dict[str, Any]:
    """导出严格脱敏的运行环境、浏览器、配置与审计链诊断摘要（零密钥、零敏感业务载荷）。"""
    settings = await asyncio.to_thread(load_user_settings, _api().RUNTIME_DIR)
    vault = _api().get_profile_vault()
    (
        installed_browsers,
        cdp_status,
        web_profiles,
        desktop_profiles,
        recent_runs,
    ) = await asyncio.gather(
        asyncio.to_thread(detect_installed_browsers),
        asyncio.to_thread(_cdp_status, settings),
        asyncio.to_thread(list_target_profiles, _api().RUNTIME_DIR / "profiles"),
        asyncio.to_thread(list_desktop_profiles, _api().get_desktop_profiles_dir()),
        asyncio.to_thread(svc.list_run_history, "", 15),
    )
    bundles, audit_ok, llm_key, vlm_key = await asyncio.gather(
        asyncio.to_thread(_api().LEDGER.list_bundles),
        asyncio.to_thread(_api().LEDGER.verify_audit_chain),
        asyncio.to_thread(_resolve_active_secret, vault, "llm_api_key", "LLM_API_KEY"),
        asyncio.to_thread(_resolve_active_secret, vault, "vlm_api_key", "VLM_API_KEY"),
    )

    sanitized_runs: List[Dict[str, Any]] = [
        {
            "run_id": str(r.get("run_id") or ""),
            "profile_id": str(r.get("profile_id") or ""),
            "app_type": str(r.get("app_type") or "web"),
            "status": str(r.get("status") or ""),
            "latency_ms": float(r.get("latency_ms") or 0.0),
            "created_at": str(r.get("created_at") or ""),
        }
        for r in recent_runs[:10]
    ]

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "os": platform.platform(),
        "platform": sys.platform,
        "python_version": platform.python_version(),
        "beebridge_env": (os.getenv("BEEBRIDGE_ENV") or _api()._CFG.beebridge_env).lower(),
        "local_desktop_mode": _api()._is_local_desktop_mode(),
        "public_demo_mode": _api()._is_public_demo_mode(),
        "browser_mode": settings.browser_mode,
        "browser_channel": settings.browser_channel,
        "developer_mode": settings.developer_mode,
        "high_amount_threshold": settings.high_amount_threshold,
        "llm_provider": settings.llm_provider,
        "llm_key_configured": bool(llm_key),
        "vlm_key_configured": bool(vlm_key),
        "installed_browsers": installed_browsers,
        "cdp_status": cdp_status,
        "profiles_count": len(web_profiles) + len(desktop_profiles),
        "web_profiles_count": len(web_profiles),
        "desktop_profiles_count": len(desktop_profiles),
        "recent_run_statuses": sanitized_runs,
        "audit_chain_valid": bool(audit_ok),
        "audit_bundles_count": len(bundles),
    }
