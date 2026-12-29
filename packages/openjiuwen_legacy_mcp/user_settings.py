"""用户运行时设置、安全脱敏、本机浏览器探测与 CDP 调试浏览器启动工具。"""
from __future__ import annotations

import ipaddress
import logging
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field, field_validator

from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.amounts import APPROVAL_CEILING
from packages.openjiuwen_legacy_mcp.storage_utils import atomic_write_json, locked_read_json

logger = logging.getLogger(__name__)

_VALID_BROWSER_MODES = frozenset({"resident", "visible_persistent", "cdp", "headless"})
_PLACEHOLDER_SECRETS = frozenset({"", "your_api_key_here", "your_vlm_api_key_here"})
_BLOCKED_METADATA_HOSTS = frozenset(
    {
        "169.254.169.254",
        "100.100.100.200",
        "metadata.google.internal",
        "metadata.goog",
        "fd00:ec2::254",
    }
)

LLM_PROVIDER_PRESETS: Dict[str, Dict[str, Any]] = {
    "deepseek": {
        "id": "deepseek",
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "llm_base_url": "https://api.deepseek.com",
        "llm_model_name": "deepseek-flash",
        "vlm_base_url": "https://api.deepseek.com",
        "vlm_model_name": "deepseek-flash",
        "recommended_llm_models": ["deepseek-flash", "deepseek-chat", "deepseek-reasoner"],
        "recommended_vlm_models": ["deepseek-flash"],
        "requires_api_key": True,
        "notes": "DeepSeek-V4.1-Flash 原生支持多模态视觉理解 (image_url) 与极速文本推理，单一 API Key 同时驱动 LLM 与 VLM。",
    },
    "dashscope": {
        "id": "dashscope",
        "label": "阿里云百炼 (DashScope / 通义千问)",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "llm_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "llm_model_name": "qwen-plus",
        "vlm_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "vlm_model_name": "qwen3-vl-plus",
        "recommended_llm_models": ["qwen-plus", "qwen-max", "qwen-turbo"],
        "recommended_vlm_models": ["qwen3-vl-plus", "qwen-vl-plus", "qwen-vl-max"],
        "requires_api_key": True,
        "notes": "单一 API Key 同时支持文本与多模态视觉模型。",
    },
    "zhipu": {
        "id": "zhipu",
        "label": "智谱 AI (BigModel / GLM)",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "llm_base_url": "https://open.bigmodel.cn/api/paas/v4",
        "llm_model_name": "glm-4-plus",
        "vlm_base_url": "https://open.bigmodel.cn/api/paas/v4",
        "vlm_model_name": "glm-4v-plus",
        "recommended_llm_models": ["glm-4-plus", "glm-4-air", "glm-4-flash"],
        "recommended_vlm_models": ["glm-4v-plus", "glm-4v-flash"],
        "requires_api_key": True,
        "notes": "智谱 OpenAI 兼容接口，同时支持文本 GLM-4 与视觉 GLM-4V。",
    },
    "openai": {
        "id": "openai",
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "llm_base_url": "https://api.openai.com/v1",
        "llm_model_name": "gpt-4o-mini",
        "vlm_base_url": "https://api.openai.com/v1",
        "vlm_model_name": "gpt-4o",
        "recommended_llm_models": ["gpt-4o-mini", "gpt-4o"],
        "recommended_vlm_models": ["gpt-4o", "gpt-4o-mini"],
        "requires_api_key": True,
        "notes": "OpenAI 官方接口，同时支持文本与多模态图像输入。",
    },
    "ollama": {
        "id": "ollama",
        "label": "Ollama (本地部署)",
        "base_url": "http://127.0.0.1:11434/v1",
        "llm_base_url": "http://127.0.0.1:11434/v1",
        "llm_model_name": "qwen2.5:7b",
        "vlm_base_url": "http://127.0.0.1:11434/v1",
        "vlm_model_name": "qwen2.5vl:7b",
        "recommended_llm_models": ["qwen2.5:7b", "deepseek-r1:8b", "llama3.1:8b"],
        "recommended_vlm_models": ["qwen2.5vl:7b", "llava:latest"],
        "requires_api_key": False,
        "notes": "本机离线推理，API Key 可留空。",
    },
    "custom": {
        "id": "custom",
        "label": "自定义 OpenAI 兼容端点",
        "base_url": "",
        "llm_base_url": "",
        "llm_model_name": "",
        "vlm_base_url": "",
        "vlm_model_name": "",
        "recommended_llm_models": [],
        "recommended_vlm_models": [],
        "requires_api_key": True,
        "notes": "支持任意 OpenAI-Compatible 网关、vLLM、OneAPI 或企业内网代理。",
    },
}


def validate_endpoint_url(raw: str, field_name: str = "url") -> str:
    """校验可选 HTTP/HTTPS 端点地址，阻断危险协议与云元数据 SSRF 地址。"""
    val = (raw or "").strip()
    if not val:
        return ""
    lower = val.lower()
    if lower.startswith(("javascript:", "data:", "vbscript:", "file:", "ftp:", "gopher:")):
        raise ValueError(f"{field_name} uses forbidden URL scheme: {val!r}")
    parsed = urlparse(val)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError(f"{field_name} must use http:// or https:// scheme, got: {parsed.scheme!r}")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError(f"{field_name} must contain a valid hostname: {val!r}")
    if host in _BLOCKED_METADATA_HOSTS or host.endswith(".metadata.google.internal"):
        raise ValueError(f"{field_name} targets blocked metadata host: {host!r}")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            raise ValueError(f"{field_name} targets forbidden IP range: {host!r}")
    except ValueError as exc:
        if "forbidden IP range" in str(exc):
            raise
    return val.rstrip("/")


class UserRuntimeSettings(BaseModel):
    """用户可持久化的运行时偏好配置（零明文密钥；所有 API Key 均隔离存放于 CredentialVault）。"""

    browser_mode: Literal["resident", "visible_persistent", "cdp", "headless"] = Field(default="headless")
    browser_channel: Literal["auto", "msedge", "chrome", "chromium"] = Field(default="auto")
    cdp_url: str = Field(default="http://127.0.0.1:9222")
    llm_provider: str = Field(default="deepseek")
    llm_base_url: str = Field(default="")
    llm_model_name: str = Field(default="")
    vlm_base_url: str = Field(default="")
    vlm_model_name: str = Field(default="")
    high_amount_threshold: float = Field(default=float(APPROVAL_CEILING))
    developer_mode: bool = Field(default=False)
    # Separate opt-in for automatic synthetic layouts. Does not authorize screenshots or text.
    desktop_sparse_layout_remote: bool = Field(default=False, strict=True)

    @field_validator("cdp_url")
    @classmethod
    def _validate_cdp_url(cls, v: str) -> str:
        clean = (v or "").strip()
        if not clean:
            return "http://127.0.0.1:9222"
        return validate_endpoint_url(clean, "cdp_url")

    @field_validator("llm_base_url", "vlm_base_url")
    @classmethod
    def _validate_model_urls(cls, v: str, info: Any) -> str:
        return validate_endpoint_url(v, str(info.field_name))

    @field_validator("llm_provider")
    @classmethod
    def _validate_provider(cls, v: str) -> str:
        clean = (v or "").strip().lower()
        return clean or "deepseek"

    @field_validator("llm_model_name", "vlm_model_name")
    @classmethod
    def _strip_model_names(cls, v: str) -> str:
        return (v or "").strip()

    @field_validator("high_amount_threshold")
    @classmethod
    def _validate_threshold(cls, v: float) -> float:
        if not math.isfinite(v) or not 0.01 <= v <= APPROVAL_CEILING or v != round(v, 2):
            raise ValueError("审批门槛须在 0.01 至 50,000.00 元之间，最多两位小数。")
        return v


def _settings_path(runtime_dir: Path) -> Path:
    return Path(runtime_dir) / "user_settings.json"


def _env_browser_mode() -> Optional[Literal["resident", "visible_persistent", "cdp", "headless"]]:
    raw = (os.getenv("BEEBRIDGE_BROWSER_MODE") or "").strip().lower()
    if raw == "resident":
        return "resident"
    if raw == "visible_persistent":
        return "visible_persistent"
    if raw == "cdp":
        return "cdp"
    if raw == "headless":
        return "headless"
    return None


def load_user_settings(runtime_dir: Path) -> UserRuntimeSettings:
    """读取用户运行时配置；若尚未保存 browser_mode 则兼容 BEEBRIDGE_BROWSER_MODE 环境变量。"""
    path = _settings_path(runtime_dir)
    raw_data: Any = {}
    try:
        raw_data = locked_read_json(path, {})
    except (OSError, ValueError) as exc:
        logger.warning("Failed to read %s (%s); falling back to defaults", path, exc)
        raw_data = {}

    data: Dict[str, Any] = dict(raw_data) if isinstance(raw_data, dict) else {}
    if "browser_mode" not in data:
        env_mode = _env_browser_mode()
        if env_mode is not None:
            data["browser_mode"] = env_mode
    if "high_amount_threshold" not in data:
        env_thresh = (os.getenv("HIGH_AMOUNT_THRESHOLD") or "").strip()
        if env_thresh:
            try:
                parsed_thresh = float(env_thresh)
                if math.isfinite(parsed_thresh) and 0 < parsed_thresh <= 1_000_000_000:
                    data["high_amount_threshold"] = parsed_thresh
            except ValueError:
                logger.warning("Ignoring invalid HIGH_AMOUNT_THRESHOLD=%r", env_thresh)

    # Clamp a previously accepted setting on read without discarding the user's other preferences.
    if "high_amount_threshold" in data:
        try:
            prior = float(data["high_amount_threshold"])
            if math.isfinite(prior) and prior >= 0.01:
                data["high_amount_threshold"] = min(round(prior, 2), float(APPROVAL_CEILING))
        except (TypeError, ValueError, OverflowError):
            logger.warning("Invalid stored approval limit; validating with the settings schema")
    try:
        return UserRuntimeSettings.model_validate(data)
    except Exception as exc:
        logger.warning("Invalid user settings in %s (%s); falling back to defaults", path, exc)
        fallback = UserRuntimeSettings()
        env_mode = _env_browser_mode()
        if env_mode is not None:
            fallback = fallback.model_copy(update={"browser_mode": env_mode})
        return fallback


def save_user_settings(runtime_dir: Path, settings: UserRuntimeSettings) -> UserRuntimeSettings:
    """原子持久化用户运行时配置至 runtime_dir/user_settings.json（绝不写入明文密钥）。"""
    validated = UserRuntimeSettings.model_validate(settings.model_dump())
    atomic_write_json(_settings_path(runtime_dir), validated.model_dump())
    return validated


def read_vault_secret_text(vault: CredentialVault, ref_key: str) -> str:
    """安全解密 CredentialVault 中指定键的值，仅用于内存同步或脱敏摘要，永不记入日志。"""
    handle = vault.get_handle(ref_key)
    if handle is None:
        return ""
    try:
        return vault._decrypt_internal(handle).strip()
    except Exception as exc:
        logger.warning("Failed to decrypt secret ref=%r from CredentialVault: %s", ref_key, exc)
        return ""


def apply_settings_to_env(settings: UserRuntimeSettings, vault: CredentialVault) -> None:
    """将已保存模型端点、模型名、金额阈值与 Vault 托管密钥安全同步至当前进程环境变量。"""
    if settings.llm_base_url:
        os.environ["LLM_BASE_URL"] = settings.llm_base_url.rstrip("/")
    if settings.llm_model_name:
        os.environ["LLM_MODEL_NAME"] = settings.llm_model_name
    if settings.vlm_base_url:
        os.environ["VLM_BASE_URL"] = settings.vlm_base_url.rstrip("/")
    if settings.vlm_model_name:
        os.environ["VLM_MODEL_NAME"] = settings.vlm_model_name
    os.environ["HIGH_AMOUNT_THRESHOLD"] = str(settings.high_amount_threshold)

    llm_secret = read_vault_secret_text(vault, "llm_api_key")
    if llm_secret and llm_secret not in _PLACEHOLDER_SECRETS:
        os.environ["LLM_API_KEY"] = llm_secret

    vlm_secret = read_vault_secret_text(vault, "vlm_api_key")
    if vlm_secret and vlm_secret not in _PLACEHOLDER_SECRETS:
        os.environ["VLM_API_KEY"] = vlm_secret


def mask_secret(secret: str) -> str:
    """对密钥进行安全脱敏（如 'sk-****1234'），永不回显完整明文。"""
    clean = (secret or "").strip()
    if not clean or clean in _PLACEHOLDER_SECRETS:
        return ""
    if len(clean) <= 4:
        return "****"
    if len(clean) < 10:
        return f"****{clean[-2:]}"
    return f"{clean[:3]}****{clean[-4:]}"


def _first_existing_path(candidates: List[Path]) -> str:
    for p in candidates:
        try:
            if p.is_file():
                return str(p)
        except OSError as exc:
            logger.debug("Skipping inaccessible browser candidate %s: %s", p, exc)
    return ""


def _find_playwright_chromium() -> str:
    roots: List[Path] = []
    env_dir = (os.getenv("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
    if env_dir and env_dir != "0":
        roots.append(Path(env_dir))
    if sys.platform == "win32":
        local_app = os.getenv("LOCALAPPDATA", "")
        if local_app:
            roots.append(Path(local_app) / "ms-playwright")
    elif sys.platform == "darwin":
        roots.append(Path.home() / "Library" / "Caches" / "ms-playwright")
    else:
        roots.append(Path.home() / ".cache" / "ms-playwright")

    rel_patterns = (
        ("chromium-*", "chrome-win", "chrome.exe"),
        ("chromium-*", "chrome-win64", "chrome.exe"),
        ("chromium-*", "chrome-mac", "Chromium.app", "Contents", "MacOS", "Chromium"),
        ("chromium-*", "chrome-mac-arm64", "Chromium.app", "Contents", "MacOS", "Chromium"),
        ("chromium-*", "chrome-linux", "chrome"),
        ("chromium-*", "chrome-linux64", "chrome"),
    )
    for root in roots:
        if not root.exists():
            continue
        for pat in rel_patterns:
            glob_pat = "/".join(pat)
            try:
                matches = sorted(root.glob(glob_pat), reverse=True)
            except OSError as exc:
                logger.debug("Playwright browser glob failed under %s: %s", root, exc)
                continue
            for m in matches:
                if m.is_file():
                    return str(m)
    return ""


def detect_installed_browsers() -> List[Dict[str, Any]]:
    """探测本机已安装的 Microsoft Edge、Google Chrome 与 Playwright 内置 Chromium。"""
    edge_candidates: List[Path] = []
    chrome_candidates: List[Path] = []

    if sys.platform == "win32":
        local_app = os.getenv("LOCALAPPDATA", "")
        prog_x86 = os.getenv("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        prog_64 = os.getenv("PROGRAMFILES", r"C:\Program Files")
        edge_candidates.extend(
            [
                Path(prog_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                Path(prog_64) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            ]
        )
        chrome_candidates.extend(
            [
                Path(prog_64) / "Google" / "Chrome" / "Application" / "chrome.exe",
                Path(prog_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
            ]
        )
        if local_app:
            edge_candidates.append(Path(local_app) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
            chrome_candidates.append(Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe")
        for cmd_name, bucket in (("msedge", edge_candidates), ("chrome", chrome_candidates)):
            which_hit = shutil.which(cmd_name)
            if which_hit:
                bucket.append(Path(which_hit))
    elif sys.platform == "darwin":
        edge_candidates.append(Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"))
        chrome_candidates.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    else:
        for cmd_name in ("microsoft-edge", "microsoft-edge-stable", "microsoft-edge-beta"):
            hit = shutil.which(cmd_name)
            if hit:
                edge_candidates.append(Path(hit))
        edge_candidates.append(Path("/usr/bin/microsoft-edge"))
        for cmd_name in ("google-chrome", "google-chrome-stable", "chromium-browser", "chromium"):
            hit = shutil.which(cmd_name)
            if hit:
                chrome_candidates.append(Path(hit))
        chrome_candidates.append(Path("/usr/bin/google-chrome"))

    edge_path = _first_existing_path(edge_candidates)
    chrome_path = _first_existing_path(chrome_candidates)
    chromium_path = _find_playwright_chromium()

    return [
        {
            "channel": "msedge",
            "name": "Microsoft Edge",
            "installed": bool(edge_path),
            "executable_path": edge_path,
            "supports_cdp": True,
            "recommended": sys.platform == "win32" and bool(edge_path),
        },
        {
            "channel": "chrome",
            "name": "Google Chrome",
            "installed": bool(chrome_path),
            "executable_path": chrome_path,
            "supports_cdp": True,
            "recommended": (sys.platform != "win32" or not edge_path) and bool(chrome_path),
        },
        {
            "channel": "chromium",
            "name": "Playwright Chromium",
            "installed": bool(chromium_path),
            "executable_path": chromium_path,
            "supports_cdp": True,
            "recommended": (not edge_path and not chrome_path) and bool(chromium_path),
        },
    ]


def probe_cdp_endpoint(cdp_url: str, timeout_s: float = 0.6) -> Dict[str, Any]:
    """探测 Chrome/Edge CDP 远程调试端点是否就绪并返回浏览器版本与页面数量。"""
    raw = (cdp_url or "http://127.0.0.1:9222").strip()
    try:
        base = validate_endpoint_url(raw, "cdp_url")
    except ValueError as exc:
        logger.debug("Invalid CDP URL %r: %s", raw, exc)
        return {
            "connected": False,
            "browser": "",
            "pages_count": 0,
            "cdp_url": raw,
            "error": str(exc),
        }

    eff_timeout = max(0.1, float(timeout_s))
    host = (urlparse(base).hostname or "").strip().lower()
    use_env_proxy = host not in {"127.0.0.1", "localhost", "::1"}
    try:
        with httpx.Client(timeout=eff_timeout, trust_env=use_env_proxy) as client:
            ver_resp = client.get(f"{base}/json/version")
            if ver_resp.status_code != 200:
                return {
                    "connected": False,
                    "browser": "",
                    "pages_count": 0,
                    "cdp_url": base,
                    "error": f"HTTP {ver_resp.status_code}",
                }
            ver_data = ver_resp.json()
            browser = str(ver_data.get("Browser") or "") if isinstance(ver_data, dict) else ""
            pages_count = 0
            try:
                list_resp = client.get(f"{base}/json/list")
                if list_resp.status_code == 200:
                    targets = list_resp.json()
                    if isinstance(targets, list):
                        pages_count = sum(1 for t in targets if isinstance(t, dict) and t.get("type") == "page")
            except (httpx.HTTPError, ValueError, OSError) as exc:
                logger.debug("CDP /json/list probe failed for %s: %s", base, exc)
            return {
                "connected": True,
                "browser": browser,
                "pages_count": pages_count,
                "cdp_url": base,
                "error": "",
            }
    except (httpx.HTTPError, ValueError, OSError) as exc:
        logger.debug("CDP endpoint probe failed for %s: %s", base, exc)
        return {
            "connected": False,
            "browser": "",
            "pages_count": 0,
            "cdp_url": base,
            "error": str(exc),
        }


def launch_cdp_browser(
    runtime_dir: Path,
    channel: str = "auto",
    port: int = 9222,
    open_url: str = "",
) -> Dict[str, Any]:
    """一键以独立配置目录启动支持 CDP 远程调试的 Edge/Chrome 浏览器并等待就绪。"""
    if port < 1024 or port > 65535:
        return {
            "ok": False,
            "cdp_url": f"http://127.0.0.1:{port}",
            "browser": "",
            "message": f"CDP 端口必须在 1024..65535 之间，当前为 {port}。",
        }

    clean_open_url = ""
    if (open_url or "").strip():
        try:
            clean_open_url = validate_endpoint_url(open_url.strip(), "open_url")
        except ValueError as exc:
            return {
                "ok": False,
                "cdp_url": f"http://127.0.0.1:{port}",
                "browser": "",
                "message": f"目标网址不合法：{exc}",
            }

    cdp_url = f"http://127.0.0.1:{port}"
    installed = detect_installed_browsers()
    by_channel = {str(item["channel"]): item for item in installed}
    req_channel = (channel or "auto").strip().lower()
    chosen: Optional[Dict[str, Any]] = None
    if req_channel == "auto":
        # 优先 Playwright 内置 Chromium，避免本机 Edge/Chrome 新版本启动握手长时间挂起。
        order = ("chromium", "msedge", "chrome") if sys.platform == "win32" else ("chromium", "chrome", "msedge")
        for ch in order:
            cand = by_channel.get(ch)
            if cand and cand.get("installed") and cand.get("executable_path"):
                chosen = cand
                break
    else:
        cand = by_channel.get(req_channel)
        if cand and cand.get("installed") and cand.get("executable_path"):
            chosen = cand

    profile_dir = (Path(runtime_dir) / "cdp_browser_profile").resolve()

    existing = probe_cdp_endpoint(cdp_url, timeout_s=0.4)
    if existing.get("connected"):
        if clean_open_url and chosen is not None:
            profile_dir.mkdir(parents=True, exist_ok=True)
            reopen_cmd = [
                str(chosen["executable_path"]),
                f"--user-data-dir={profile_dir}",
                clean_open_url,
            ]
            try:
                if sys.platform == "win32":
                    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    subprocess.Popen(
                        reopen_cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        close_fds=True,
                        creationflags=creationflags,
                    )
                else:
                    subprocess.Popen(
                        reopen_cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
            except OSError as exc:
                logger.warning("Failed to open URL in running CDP browser %s: %s", chosen["executable_path"], exc)
        return {
            "ok": True,
            "cdp_url": cdp_url,
            "browser": str(existing.get("browser") or ""),
            "message": f"调试浏览器已在 {cdp_url} 运行，可直接复用当前登录态。",
        }

    if chosen is None:
        return {
            "ok": False,
            "cdp_url": cdp_url,
            "browser": "",
            "message": f"未在本机找到可用的浏览器 (channel={req_channel})，请安装 Microsoft Edge 或 Google Chrome。",
        }

    profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(chosen["executable_path"]),
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile_dir}",
        "--new-window",
        "--no-first-run",
        "--no-default-browser-check",
        clean_open_url or "about:blank",
    ]

    try:
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=creationflags,
            )
        else:
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
    except OSError as exc:
        logger.warning("Failed to launch CDP browser %s: %s", chosen["executable_path"], exc)
        return {
            "ok": False,
            "cdp_url": cdp_url,
            "browser": str(chosen["name"]),
            "message": f"启动 {chosen['name']} 失败：{exc}",
        }

    deadline = time.perf_counter() + 10.0
    while time.perf_counter() < deadline:
        status = probe_cdp_endpoint(cdp_url, timeout_s=0.5)
        if status.get("connected"):
            return {
                "ok": True,
                "cdp_url": cdp_url,
                "browser": str(status.get("browser") or chosen["name"]),
                "message": f"已启动 {chosen['name']} 调试浏览器 ({cdp_url})，请在该窗口登录业务系统，蜂桥将直接复用会话。",
            }
        time.sleep(0.25)

    return {
        "ok": False,
        "cdp_url": cdp_url,
        "browser": str(chosen["name"]),
        "message": f"已拉起 {chosen['name']}，但在 10.0 秒内未检测到 {cdp_url} 就绪；请检查端口是否被占用后重试。",
    }


def resolve_effective_browser_options(
    runtime_dir: Path,
    *,
    default_headless: bool = True,
) -> Dict[str, Any]:
    """解析最终生效的 Playwright 浏览器模式、通道、CDP 地址与持久化目录。"""
    path = _settings_path(runtime_dir)
    raw_saved: Dict[str, Any] = {}
    try:
        loaded = locked_read_json(path, {})
        if isinstance(loaded, dict):
            raw_saved = loaded
    except (OSError, ValueError) as exc:
        logger.warning("Failed to inspect %s for browser options: %s", path, exc)

    settings = load_user_settings(runtime_dir)
    saved_mode = str(raw_saved.get("browser_mode") or "").strip().lower()
    env_mode = _env_browser_mode()

    if saved_mode in _VALID_BROWSER_MODES:
        eff_mode = saved_mode
    elif env_mode is not None:
        eff_mode = env_mode
    else:
        eff_mode = "headless" if default_headless else "visible_persistent"

    eff_channel = ""
    if settings.browser_channel == "auto":
        installed = {str(b["channel"]): bool(b["installed"]) for b in detect_installed_browsers()}
        if installed.get("chromium"):
            # Playwright 内置 Chromium 已安装：使用空 channel，避免 Edge/Chrome 新版本 30s 启动挂起。
            eff_channel = ""
        elif sys.platform == "win32":
            if installed.get("msedge"):
                eff_channel = "msedge"
            elif installed.get("chrome"):
                eff_channel = "chrome"
            else:
                eff_channel = ""
        else:
            if installed.get("chrome"):
                eff_channel = "chrome"
            elif installed.get("msedge"):
                eff_channel = "msedge"
            else:
                eff_channel = ""
    elif settings.browser_channel in {"msedge", "chrome"}:
        eff_channel = settings.browser_channel
    else:
        eff_channel = ""

    user_data_dir = str((Path(runtime_dir) / "browser_profile").resolve())
    return {
        "browser_mode": eff_mode,
        "browser_channel": eff_channel,
        "cdp_url": settings.cdp_url or "http://127.0.0.1:9222",
        "user_data_dir": user_data_dir,
    }
