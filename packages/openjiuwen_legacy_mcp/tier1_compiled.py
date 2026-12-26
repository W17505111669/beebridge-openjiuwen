"""Module 2：真实异步 Playwright 执行器（Tier 0 受控协议直连 + Tier 1 编译型 0 Token 浏览器执行）。"""
from __future__ import annotations

from packages.swarm_agents.runtime import guarded_adapter, WriteGate

import logging

import asyncio
import base64
from contextlib import asynccontextmanager
import hashlib
import io
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.parse import urlparse
import weakref
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional, Tuple

import httpx
from PIL import Image
from playwright.async_api import Browser, BrowserContext, Error as PlaywrightError, Frame, Page, Playwright, ViewportSize
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright

from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault, VaultHandle
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import login_dolibarr_page
from packages.openjiuwen_legacy_mcp.errors import (
    BeeBridgeError,
    ErrorCode,
    HighRiskApprovalRequiredError,
    LocatorNotFoundError,
)
from packages.openjiuwen_legacy_mcp.fingerprint import (
    extract_candidates_from_page,
    score_and_disambiguate,
)
from packages.openjiuwen_legacy_mcp.metrics import set_browser_pool_active
from packages.openjiuwen_legacy_mcp.submission import WriteObservation, visible_text
from packages.openjiuwen_legacy_mcp.web_submission import FormSubmission, Upload
from packages.openjiuwen_legacy_mcp.erp_submission import DolibarrSubmission
from packages.openjiuwen_legacy_mcp.schemas import (
    CompiledSkillSpec,
    ExecutionTier,
    ExecutionTraceEvent,
    SOPStep,
)

logger = logging.getLogger(__name__)
_LEGACY_REQUIRED_FILL_KEYS = frozenset({"idempotency_key", "vendor", "amount", "tax_id"})
_VALID_BROWSER_MODES = frozenset({"headless", "visible_persistent", "cdp", "resident"})
_VALID_BROWSER_CHANNELS = frozenset(
    {
        "msedge",
        "chrome",
        "chrome-beta",
        "chrome-dev",
        "chrome-canary",
        "msedge-beta",
        "msedge-dev",
        "msedge-canary",
    }
)
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_HEX_SHORT_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3}$")

_CHECK_HTML5_VALIDITY_JS = """(submitSelector) => {
  const labelsByFor = {};
  document.querySelectorAll('label[for]').forEach((lb) => {
    labelsByFor[lb.getAttribute('for')] = (lb.innerText || '').trim().replace(/\\s+/g, ' ');
  });
  const resolveLabel = (el) => {
    const id = (el.id || '').trim();
    if (id && labelsByFor[id]) return labelsByFor[id];
    if (el.closest && el.closest('label')) {
      const txt = (el.closest('label').innerText || '').trim().replace(/\\s+/g, ' ');
      if (txt) return txt;
    }
    if (el.previousElementSibling && el.previousElementSibling.tagName === 'LABEL') {
      const txt = (el.previousElementSibling.innerText || '').trim().replace(/\\s+/g, ' ');
      if (txt) return txt;
    }
    return (
      (el.getAttribute('aria-label') || '').trim() ||
      (el.getAttribute('placeholder') || '').trim() ||
      (el.getAttribute('name') || '').trim() ||
      id ||
      el.tagName.toLowerCase()
    );
  };
  const buildSelector = (el) => {
    const tag = el.tagName.toLowerCase();
    if (el.id) return '#' + el.id;
    const name = (el.getAttribute('name') || '').trim();
    if (name) return `${tag}[name="${name}"]`;
    return tag;
  };

  let forms = [];
  if (submitSelector) {
    try {
      const btn = document.querySelector(submitSelector);
      if (btn) {
        const ownerForm = btn.form || (btn.closest ? btn.closest('form') : null);
        if (ownerForm) forms = [ownerForm];
      }
    } catch (_e) {
      forms = [];
    }
  }
  if (forms.length === 0) {
    forms = Array.from(document.querySelectorAll('form'));
  }

  const invalidFields = [];
  const seen = new Set();
  const collectInvalidFromControls = (controls) => {
    for (const el of controls) {
      if (seen.has(el)) continue;
      const elType = (el.getAttribute('type') || '').toLowerCase();
      if (el.disabled || elType === 'hidden') continue;
      if (el.validity && !el.validity.valid) {
        seen.add(el);
        invalidFields.push({
          selector: buildSelector(el),
          label: resolveLabel(el),
          value: elType === 'password' ? '***' : String(el.value ?? ''),
          validation_message: String(el.validationMessage || '字段格式无效').trim(),
        });
      }
    }
  };

  if (forms.length > 0) {
    for (const form of forms) {
      if (typeof form.checkValidity === 'function' && !form.checkValidity()) {
        collectInvalidFromControls(Array.from(form.querySelectorAll('input, select, textarea')));
      }
    }
  } else {
    collectInvalidFromControls(Array.from(document.querySelectorAll('input, select, textarea')));
  }

  return {
    valid: invalidFields.length === 0,
    invalid_fields: invalidFields,
  };
}"""


def _visible_hold_seconds() -> float:
    raw = (os.getenv("BEEBRIDGE_VISIBLE_HOLD_SECONDS") or "1.8").strip()
    try:
        val = float(raw)
    except ValueError:
        return 1.8
    return max(0.0, min(val, 15.0))


def _normalize_browser_mode(browser_mode: str) -> str:
    mode = (browser_mode or "headless").strip().lower()
    if mode not in _VALID_BROWSER_MODES:
        logger.warning("Unknown browser_mode=%r; falling back to 'headless'", browser_mode)
        return "headless"
    return mode


def _normalize_browser_channel(browser_channel: str) -> Optional[str]:
    ch = (browser_channel or "").strip().lower()
    if ch in {"", "auto", "chromium"}:
        return None
    if ch not in _VALID_BROWSER_CHANNELS:
        logger.debug("Unsupported browser_channel=%r; using default bundled Chromium", browser_channel)
        return None
    return ch


def _origin_of(url: str) -> str:
    raw = (url or "").strip()
    if not raw or "://" not in raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}".lower()
    return ""


async def _launch_chromium_with_channel(
    pw: Playwright,
    *,
    headless: bool,
    channel: Optional[str],
) -> Browser:
    if channel:
        try:
            return await pw.chromium.launch(headless=headless, channel=channel)
        except Exception as exc:
            logger.warning(
                "Chromium launch with channel=%r failed (%s); falling back to bundled Chromium",
                channel,
                exc,
            )
    return await pw.chromium.launch(headless=headless)


async def _launch_persistent_with_channel(
    pw: Playwright,
    *,
    user_data_dir: Path,
    channel: Optional[str],
) -> BrowserContext:
    # Visible Chromium must keep the native window and OS scale. A fixed
    # viewport makes each screenshot temporarily rescale high-DPI windows.
    user_data_dir.mkdir(parents=True, exist_ok=True)
    if channel:
        try:
            return await pw.chromium.launch_persistent_context(
                str(user_data_dir),
                headless=False,
                channel=channel,
                no_viewport=True,
            )
        except Exception as exc:
            logger.warning(
                "Persistent Chromium launch with channel=%r failed (%s); falling back to bundled Chromium",
                channel,
                exc,
            )
    return await pw.chromium.launch_persistent_context(
        str(user_data_dir),
        headless=False,
        no_viewport=True,
    )


async def _pick_or_open_page(
    context: BrowserContext,
    target_url_hint: str,
    *,
    prefer_reuse_any: bool,
    action_page: bool = False,
) -> Page:
    if action_page:
        existing = tuple(context.pages)
        owned = await context.new_page()
        if (owned in existing or owned not in context.pages or owned.context is not context
                or owned.is_closed() or owned.url != "about:blank"):
            raise PermissionError("Cannot establish an isolated browser tab for this operation")
        return owned
    hint_origin = _origin_of(target_url_hint)
    open_pages: List[Page] = []
    for existing in context.pages:
        try:
            if not existing.is_closed():
                open_pages.append(existing)
        except Exception as exc:
            logger.debug("Skipping closed/inaccessible page during tab selection: %s", exc)

    page: Optional[Page] = None
    if hint_origin:
        for existing in open_pages:
            try:
                if (existing.url or "").lower().startswith(hint_origin):
                    page = existing
                    break
            except Exception as exc:
                logger.debug("Skipping page URL inspection error: %s", exc)
    if page is None and prefer_reuse_any and open_pages:
        page = open_pages[0]
    if page is None:
        page = await context.new_page()
    try:
        await page.bring_to_front()
    except Exception as exc:
        logger.debug("bring_to_front skipped: %s", exc)
    return page


def _values_match(expected: str, actual: str, *, el_type: str = "") -> bool:
    exp_s = expected.strip()
    act_s = actual.strip()
    if el_type == "color":
        return exp_s.lower() == act_s.lower()
    if exp_s == act_s:
        return True
    if el_type in {"time", "datetime-local"} and exp_s.endswith(":00") and exp_s[:-3] == act_s:
        return True
    if el_type in {"number", "range"}:
        try:
            return float(exp_s) == float(act_s)
        except ValueError:
            return False
    return False


class Tier0ProtocolExecutor:
    """对无前端动态签名的只读查询或受控接口走协议直连（0 Token、毫秒级）。"""

    def execute_query(self, client: Any, path: str) -> Dict[str, Any]:
        t0 = time.perf_counter()
        resp = client.get(path)
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        if resp.status_code != 200:
            raise RuntimeError(f"Tier0 degraded: status={resp.status_code}")
        return {
            "status": "OK",
            "data": resp.json(),
            "token_used": 0,
            "latency_ms": latency_ms,
            "tier": ExecutionTier.TIER0_PROTOCOL.value,
        }

    async def aexecute_query(
        self,
        url: str,
        cookies: Optional[Dict[str, str]] = None,
        timeout: float = 10.0,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        async with httpx.AsyncClient(cookies=cookies, timeout=timeout) as client:
            resp = await client.get(url)
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        if resp.status_code != 200:
            raise RuntimeError(f"Tier0 async query degraded: status={resp.status_code}")
        content_type = resp.headers.get("content-type", "")
        data: Any = resp.json() if "json" in content_type else resp.text
        return {
            "status": "OK",
            "data": data,
            "token_used": 0,
            "latency_ms": latency_ms,
            "tier": ExecutionTier.TIER0_PROTOCOL.value,
        }


_BROWSER_SEMAPHORES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[str, Tuple[int, asyncio.Semaphore]]]" = weakref.WeakKeyDictionary()
_ACTIVE_BROWSERS: Dict[str, int] = {"live": 0, "twin": 0}
_PEAK_BROWSERS: Dict[str, int] = {"live": 0, "twin": 0}

_RESIDENT_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()
_RESIDENT_STATE: Dict[str, Any] = {
    "pw": None,
    "context": None,
    "browser": None,
    "user_data_dir": "",
    "channel": "",
    "loop": None,
    "last_url": "",
}


def _get_resident_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _RESIDENT_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _RESIDENT_LOCKS[loop] = lock
    return lock


def _is_resident_context_alive() -> bool:
    ctx: Optional[BrowserContext] = _RESIDENT_STATE.get("context")
    if ctx is None:
        return False
    loop = _RESIDENT_STATE.get("loop")
    if loop is not None:
        try:
            if loop.is_closed():
                return False
        except Exception as exc:
            logger.debug("Resident browser loop check failed: %s", exc)
            return False
    try:
        browser_obj = ctx.browser
        if browser_obj is not None and not browser_obj.is_connected():
            return False
        pages = list(ctx.pages)
        return any(not p.is_closed() for p in pages)
    except Exception as exc:
        logger.debug("Resident browser liveness check failed: %s", exc)
        return False


def _clear_resident_state(expected_ctx: Optional[BrowserContext] = None) -> None:
    if expected_ctx is not None and _RESIDENT_STATE.get("context") is not expected_ctx:
        return
    _RESIDENT_STATE["pw"] = None
    _RESIDENT_STATE["context"] = None
    _RESIDENT_STATE["browser"] = None
    _RESIDENT_STATE["loop"] = None
    _RESIDENT_STATE["last_url"] = ""


def get_resident_browser_status() -> Dict[str, Any]:
    """查询常驻可视 Chromium 浏览器当前存活状态与活动标签页信息。"""
    alive = _is_resident_context_alive()
    if not alive:
        return {
            "open": False,
            "pages_count": 0,
            "channel": str(_RESIDENT_STATE.get("channel") or "chromium"),
            "current_url": "",
            "user_data_dir": str(_RESIDENT_STATE.get("user_data_dir") or ""),
        }
    ctx: BrowserContext = _RESIDENT_STATE["context"]
    open_pages: List[Page] = []
    try:
        for p in ctx.pages:
            if not p.is_closed():
                open_pages.append(p)
    except Exception as exc:
        logger.debug("Resident browser pages inspection failed: %s", exc)
    current_url = str(_RESIDENT_STATE.get("last_url") or "")
    if open_pages:
        try:
            current_url = str(open_pages[-1].url or current_url)
        except Exception as exc:
            logger.debug("Resident browser URL read failed: %s", exc)
    return {
        "open": True,
        "pages_count": len(open_pages),
        "channel": str(_RESIDENT_STATE.get("channel") or "chromium"),
        "current_url": current_url,
        "user_data_dir": str(_RESIDENT_STATE.get("user_data_dir") or ""),
    }


async def _ensure_resident_context_locked(
    *,
    user_data_dir: Path,
    channel: Optional[str],
) -> BrowserContext:
    cur_loop = asyncio.get_running_loop()
    eff_dir_str = str(user_data_dir.resolve())
    eff_channel_label = channel or "chromium"

    alive = _is_resident_context_alive()
    same_loop = _RESIDENT_STATE.get("loop") is cur_loop
    same_dir = _RESIDENT_STATE.get("user_data_dir") == eff_dir_str
    if alive and same_loop and same_dir:
        existing_ctx: BrowserContext = _RESIDENT_STATE["context"]
        return existing_ctx

    # Tear down stale handle if present on the same loop
    old_ctx: Optional[BrowserContext] = _RESIDENT_STATE.get("context")
    old_pw: Optional[Playwright] = _RESIDENT_STATE.get("pw")
    old_loop = _RESIDENT_STATE.get("loop")
    _clear_resident_state()
    if old_loop is cur_loop:
        if old_ctx is not None:
            try:
                await old_ctx.close()
            except Exception as exc:
                logger.debug("Ignored error closing stale resident context: %s", exc)
        if old_pw is not None:
            try:
                await old_pw.stop()
            except Exception as exc:
                logger.debug("Ignored error stopping stale resident playwright driver: %s", exc)

    pw = await async_playwright().start()
    try:
        ctx = await _launch_persistent_with_channel(
            pw,
            user_data_dir=user_data_dir,
            channel=channel,
        )
    except BaseException:
        try:
            await pw.stop()
        except Exception as stop_exc:
            logger.debug("Ignored error stopping playwright after resident launch failure: %s", stop_exc)
        raise

    def _on_close(_closed_ctx: Any = None) -> None:
        logger.debug("Resident browser context closed by user or runtime")
        _clear_resident_state(expected_ctx=ctx)

    try:
        ctx.on("close", _on_close)
    except Exception as exc:
        logger.debug("Failed to attach resident context close listener: %s", exc)

    _RESIDENT_STATE["pw"] = pw
    _RESIDENT_STATE["context"] = ctx
    _RESIDENT_STATE["browser"] = ctx.browser
    _RESIDENT_STATE["user_data_dir"] = eff_dir_str
    _RESIDENT_STATE["channel"] = eff_channel_label
    _RESIDENT_STATE["loop"] = cur_loop
    _RESIDENT_STATE["last_url"] = ""
    return ctx


async def _acquire_resident_context_and_page(
    *,
    user_data_dir: Path,
    channel: Optional[str],
    target_url_hint: str,
    action_page: bool = False,
) -> Tuple[Optional[Browser], BrowserContext, Page]:
    lock = _get_resident_lock()
    async with lock:
        ctx = await _ensure_resident_context_locked(
            user_data_dir=user_data_dir,
            channel=channel,
        )
        page = await _pick_or_open_page(ctx, target_url_hint, prefer_reuse_any=True, action_page=action_page)
        if action_page:
            return ctx.browser, ctx, page
        try:
            _RESIDENT_STATE["last_url"] = str(page.url or target_url_hint or "")
        except Exception as exc:
            logger.debug("Failed to record resident active page URL: %s", exc)
        return ctx.browser, ctx, page


async def open_resident_browser(
    user_data_dir: str,
    channel: str = "",
    open_url: str = "",
) -> Dict[str, Any]:
    """启动或唤醒常驻可视 Chromium 浏览器窗口（执行完成后不关闭，便于实时核验表单结果）。"""
    eff_dir = (
        Path(user_data_dir)
        if (user_data_dir or "").strip()
        else Path(tempfile.gettempdir()) / "beebridge_playwright_profile"
    )
    eff_channel = _normalize_browser_channel(channel)
    target_url = (open_url or "").strip()

    lock = _get_resident_lock()
    async with lock:
        ctx = await _ensure_resident_context_locked(
            user_data_dir=eff_dir,
            channel=eff_channel,
        )
        page = await _pick_or_open_page(ctx, target_url, prefer_reuse_any=True)
        if target_url:
            await page.goto(target_url, wait_until="domcontentloaded")
            try:
                await page.bring_to_front()
            except Exception as exc:
                logger.debug("bring_to_front skipped in open_resident_browser: %s", exc)
        try:
            _RESIDENT_STATE["last_url"] = str(page.url or target_url or "")
        except Exception as exc:
            logger.debug("Failed to record resident URL after open: %s", exc)

    status = get_resident_browser_status()
    return {
        "ok": True,
        **status,
        "message": f"常驻可视浏览器已就绪（{status['channel']}）",
    }


async def close_resident_browser() -> None:
    """优雅关闭常驻可视 Chromium 浏览器及其 Playwright 驱动。"""
    cur_loop = asyncio.get_running_loop()
    lock = _get_resident_lock()
    async with lock:
        ctx: Optional[BrowserContext] = _RESIDENT_STATE.get("context")
        pw: Optional[Playwright] = _RESIDENT_STATE.get("pw")
        owner_loop = _RESIDENT_STATE.get("loop")
        _clear_resident_state()
        if owner_loop is not None and owner_loop is not cur_loop:
            logger.debug("Resident browser belonged to a different event loop; cleared handle reference")
            return
        if ctx is not None:
            try:
                await ctx.close()
            except Exception as exc:
                logger.debug("Ignored error closing resident context: %s", exc)
        if pw is not None:
            try:
                await pw.stop()
            except Exception as exc:
                logger.debug("Ignored error stopping resident playwright driver: %s", exc)


def _browser_concurrency_limit() -> int:
    try:
        return max(1, int(os.getenv("MAX_CONCURRENT_BROWSERS", "2")))
    except ValueError:
        return 2


def get_browser_semaphore(kind: str = "live") -> asyncio.Semaphore:
    """获取当前事件循环绑定的全局 Playwright 并发信号量（区分 live 与 twin 防止自愈嵌套死锁）。"""
    loop = asyncio.get_running_loop()
    per_loop = _BROWSER_SEMAPHORES.setdefault(loop, {})
    limit = _browser_concurrency_limit()
    entry = per_loop.get(kind)
    if entry is None or (entry[0] != limit and _ACTIVE_BROWSERS.get(kind, 0) == 0):
        entry = (limit, asyncio.Semaphore(limit))
        per_loop[kind] = entry
    return entry[1]


def record_browser_enter(kind: str = "live") -> None:
    cur = _ACTIVE_BROWSERS.get(kind, 0) + 1
    _ACTIVE_BROWSERS[kind] = cur
    set_browser_pool_active(kind, cur)
    total = sum(_ACTIVE_BROWSERS.values())
    if cur > _PEAK_BROWSERS.get(kind, 0):
        _PEAK_BROWSERS[kind] = cur
    if total > _PEAK_BROWSERS.get("total", 0):
        _PEAK_BROWSERS["total"] = total


def record_browser_exit(kind: str = "live") -> None:
    cur = max(0, _ACTIVE_BROWSERS.get(kind, 0) - 1)
    _ACTIVE_BROWSERS[kind] = cur
    set_browser_pool_active(kind, cur)


def get_active_browser_count(kind: Optional[str] = None) -> int:
    if kind is not None:
        return int(_ACTIVE_BROWSERS.get(kind, 0))
    return int(sum(_ACTIVE_BROWSERS.values()))


def get_peak_browser_count(kind: Optional[str] = None) -> int:
    if kind is not None:
        return int(_PEAK_BROWSERS.get(kind, 0))
    return int(_PEAK_BROWSERS.get("total", max(_PEAK_BROWSERS.get("live", 0), _PEAK_BROWSERS.get("twin", 0))))


def reset_browser_metrics() -> None:
    _ACTIVE_BROWSERS["live"] = 0
    _ACTIVE_BROWSERS["twin"] = 0
    _PEAK_BROWSERS.clear()
    set_browser_pool_active("live", 0)
    set_browser_pool_active("twin", 0)


async def _retire_action_page(page, *, failed=False):
    """Retire only this action and its proven descendants before disconnect."""
    if page is None:
        return
    try:
        await _close_owned_tab(page, failed=failed)
    finally:
        popups = getattr(page, "_beebridge_owned_popups", set())
        retired = set()
        while remaining := popups - retired:
            popup = remaining.pop()
            retired.add(popup)
            try:
                await _close_owned_tab(popup, failed=failed)
            except Exception:
                page._beebridge_write_blocked = True
                logger.warning("Could not retire action popup", exc_info=True)


async def _close_owned_tab(page, *, failed=False):
    """Keep the request fence installed while closing or neutralizing the tab."""
    if page is None or page.is_closed():
        return
    try:
        await asyncio.shield(page.close(run_before_unload=False))
    except (Exception, asyncio.CancelledError):
        # Discard the queued scripts on our own tab before the driver's request fence disappears.
        try:
            if not page.is_closed():
                await asyncio.shield(page.goto("about:blank", wait_until="commit", timeout=3000))
        except Exception:
            logger.exception("Could not neutralize the operation tab after close failed")
        if not failed:
            raise
        logger.warning("Operation tab close failed during exception cleanup", exc_info=True)


async def _stop_driver(pw):
    if pw is not None:
        try:
            await pw.stop()
        except Exception as exc:
            logger.debug("Ignored error stopping Playwright: %s", exc)


@asynccontextmanager
async def managed_playwright_browser(
    *,
    headless: Optional[bool] = None,
    viewport: Optional[Dict[str, int]] = None,
    kind: str = "live",
    browser_mode: str = "headless",
    browser_channel: str = "",
    cdp_url: str = "",
    user_data_dir: Optional[Path] = None,
    target_url_hint: str = "",
    action_page: bool = False,
) -> AsyncIterator[Tuple[Optional[Browser], BrowserContext, Page]]:
    """受全局并发信号量约束的零泄漏 Playwright 浏览器上下文，支持 headless / visible_persistent / cdp 三模式。"""
    eff_headless = (os.getenv("PLAYWRIGHT_HEADLESS", "true").lower() != "false") if headless is None else headless
    eff_viewport: ViewportSize = {
        "width": int((viewport or {}).get("width", 1280)),
        "height": int((viewport or {}).get("height", 900)),
    }
    mode = _normalize_browser_mode(browser_mode)
    channel = _normalize_browser_channel(browser_channel)
    sem = get_browser_semaphore(kind)
    await sem.acquire()
    counted = False
    pw: Optional[Playwright] = None
    browser: Optional[Browser] = None
    context: Optional[BrowserContext] = None
    page: Optional[Page] = None
    clean_exit = False
    try:
        if mode == "resident":
            eff_dir = (
                Path(user_data_dir)
                if user_data_dir is not None
                else Path(tempfile.gettempdir()) / "beebridge_playwright_profile"
            )
            browser, context, page = await _acquire_resident_context_and_page(
                user_data_dir=eff_dir,
                channel=channel,
                target_url_hint=target_url_hint, action_page=action_page,
            )
            record_browser_enter(kind)
            counted = True
        elif mode == "cdp":
            pw = await async_playwright().start()
            eff_cdp = (cdp_url or "").strip() or "http://127.0.0.1:9222"
            try:
                browser = await pw.chromium.connect_over_cdp(eff_cdp, timeout=4500)
                record_browser_enter(kind)
                counted = True
                context = (
                    browser.contexts[0]
                    if browser.contexts
                    else await browser.new_context(no_viewport=True)
                )
                page = await _pick_or_open_page(context, target_url_hint, prefer_reuse_any=False,
                                                action_page=action_page)
            except Exception as cdp_exc:
                if user_data_dir is not None and not eff_headless and not action_page:
                    logger.warning(
                        "CDP connect_over_cdp(%s) failed or timed out (%s); falling back to resident visible Chromium",
                        eff_cdp,
                        cdp_exc,
                    )
                    try:
                        await pw.stop()
                    except Exception as stop_exc:
                        logger.debug("Ignored error stopping temp playwright after CDP fallback: %s", stop_exc)
                    pw = None
                    mode = "resident"
                    browser, context, page = await _acquire_resident_context_and_page(
                        user_data_dir=Path(user_data_dir),
                        channel=channel,
                        target_url_hint=target_url_hint, action_page=action_page,
                    )
                    record_browser_enter(kind)
                    counted = True
                else:
                    raise
        elif mode == "visible_persistent":
            pw = await async_playwright().start()
            eff_dir = (
                Path(user_data_dir)
                if user_data_dir is not None
                else Path(tempfile.gettempdir()) / "beebridge_playwright_profile"
            )
            context = await _launch_persistent_with_channel(
                pw,
                user_data_dir=eff_dir,
                channel=channel,
            )
            browser = context.browser
            record_browser_enter(kind)
            counted = True
            page = await _pick_or_open_page(context, target_url_hint, prefer_reuse_any=True)
        else:
            pw = await async_playwright().start()
            browser = await _launch_chromium_with_channel(
                pw,
                headless=eff_headless,
                channel=channel,
            )
            record_browser_enter(kind)
            counted = True
            context = (
                await browser.new_context(viewport=eff_viewport)
                if eff_headless else await browser.new_context(no_viewport=True)
            )
            page = await context.new_page()
        if mode in ("resident", "cdp"):
            page._beebridge_borrowed = not action_page
        yield browser, context, page
        clean_exit = True
    finally:
        try:
            if action_page and mode in ("resident", "cdp"):
                await _retire_action_page(page, failed=not clean_exit)
                page = None
            if mode == "resident":
                # Resident mode: keep browser, context, and filled page open permanently.
                if page is not None:
                    try:
                        _RESIDENT_STATE["last_url"] = str(page.url or _RESIDENT_STATE.get("last_url") or "")
                    except Exception as exc:
                        logger.debug("Failed to update resident last_url on release: %s", exc)
                logger.debug("Releasing resident browser session handle without closing window/page")
            elif mode == "cdp":
                # CDP mode: leave the user's browser & tab open; disconnect only Playwright driver.
                logger.debug("Detaching CDP session cleanly without closing user browser/tab")
            elif mode == "visible_persistent":
                if clean_exit and context is not None:
                    hold_s = _visible_hold_seconds()
                    if hold_s > 0:
                        await asyncio.sleep(hold_s)
                if context is not None:
                    try:
                        await context.close()
                    except Exception as _exc:
                        logger.debug("Ignored non-fatal exception closing persistent context: %s", _exc)
            else:
                for obj in (page, context, browser):
                    if obj is not None:
                        try:
                            await obj.close()
                        except Exception as _exc:
                            logger.debug("Ignored non-fatal exception: %s", _exc)
        finally:
            try:
                await _stop_driver(pw)
            finally:
                if counted:
                    record_browser_exit(kind)
                sem.release()


class BrowserSessionManager:
    """真实 Chromium 异步上下文管理器，支持 headless/visible_persistent/cdp 三模式、并发信号量与 Dolibarr 自动鉴权。"""

    def __init__(
        self,
        *,
        headless: Optional[bool] = None,
        viewport: Optional[Dict[str, int]] = None,
        interceptor: Any = None,
        dolibarr_login: Optional[Dict[str, Any]] = None,
        browser_kind: str = "live",
        browser_mode: str = "headless",
        browser_channel: str = "",
        cdp_url: str = "",
        user_data_dir: Optional[Path] = None,
        target_url_hint: str = "",
        action_page: bool = False,
    ) -> None:
        if headless is None:
            headless = os.getenv("PLAYWRIGHT_HEADLESS", "true").lower() != "false"
        self.headless = headless
        self.viewport: ViewportSize = {
            "width": int((viewport or {}).get("width", 1280)),
            "height": int((viewport or {}).get("height", 900)),
        }
        self.interceptor = interceptor
        self.dolibarr_login = dolibarr_login
        self.browser_kind = browser_kind
        self.browser_mode = browser_mode
        self.browser_channel = browser_channel
        self.cdp_url = cdp_url
        self.user_data_dir = Path(user_data_dir) if user_data_dir is not None else None
        self.target_url_hint = target_url_hint
        self.action_page = action_page
        self._active_mode: str = _normalize_browser_mode(browser_mode)
        self._pw: Optional[Playwright] = None
        self.browser: Optional[Browser] = None
        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None
        self._sem: Optional[asyncio.Semaphore] = None
        self._sem_acquired: bool = False
        self._counted_active: bool = False

    async def __aenter__(self) -> Page:
        self._sem = get_browser_semaphore(self.browser_kind)
        await self._sem.acquire()
        self._sem_acquired = True
        try:
            mode = _normalize_browser_mode(self.browser_mode)
            channel = _normalize_browser_channel(self.browser_channel)
            self._active_mode = mode
            if mode == "resident":
                eff_dir = (
                    self.user_data_dir
                    if self.user_data_dir is not None
                    else Path(tempfile.gettempdir()) / "beebridge_playwright_profile"
                )
                self.browser, self.context, self.page = await _acquire_resident_context_and_page(
                    user_data_dir=eff_dir,
                    channel=channel,
                    target_url_hint=self.target_url_hint, action_page=self.action_page,
                )
                record_browser_enter(self.browser_kind)
                self._counted_active = True
            elif mode == "cdp":
                self._pw = await async_playwright().start()
                eff_cdp = (self.cdp_url or "").strip() or "http://127.0.0.1:9222"
                try:
                    self.browser = await self._pw.chromium.connect_over_cdp(eff_cdp, timeout=4500)
                    record_browser_enter(self.browser_kind)
                    self._counted_active = True
                    self.context = (
                        self.browser.contexts[0]
                        if self.browser.contexts
                        else await self.browser.new_context(no_viewport=True)
                    )
                    self.page = await _pick_or_open_page(
                        self.context, self.target_url_hint, prefer_reuse_any=False, action_page=self.action_page
                    )
                except Exception as cdp_exc:
                    if self.user_data_dir is not None and not self.headless and not self.action_page:
                        logger.warning(
                            "CDP connect_over_cdp(%s) failed or timed out (%s); falling back to resident visible Chromium",
                            eff_cdp,
                            cdp_exc,
                        )
                        try:
                            await self._pw.stop()
                        except Exception as stop_exc:
                            logger.debug("Ignored error stopping temp playwright after CDP fallback: %s", stop_exc)
                        self._pw = None
                        self._active_mode = "resident"
                        self.browser, self.context, self.page = await _acquire_resident_context_and_page(
                            user_data_dir=self.user_data_dir,
                            channel=channel,
                            target_url_hint=self.target_url_hint, action_page=self.action_page,
                        )
                        record_browser_enter(self.browser_kind)
                        self._counted_active = True
                    else:
                        raise
            elif mode == "visible_persistent":
                self._pw = await async_playwright().start()
                eff_dir = (
                    self.user_data_dir
                    if self.user_data_dir is not None
                    else Path(tempfile.gettempdir()) / "beebridge_playwright_profile"
                )
                self.context = await _launch_persistent_with_channel(
                    self._pw,
                    user_data_dir=eff_dir,
                    channel=channel,
                )
                self.browser = self.context.browser
                record_browser_enter(self.browser_kind)
                self._counted_active = True
                self.page = await _pick_or_open_page(
                    self.context, self.target_url_hint, prefer_reuse_any=True
                )
            else:
                self._pw = await async_playwright().start()
                self.browser = await _launch_chromium_with_channel(
                    self._pw,
                    headless=self.headless,
                    channel=channel,
                )
                record_browser_enter(self.browser_kind)
                self._counted_active = True
                self.context = await self._browser_new_context()
                self.page = await self.context.new_page()
            if self._active_mode in ("resident", "cdp"):
                self.page._beebridge_borrowed = not self.action_page
            if self.interceptor is not None:
                await self.interceptor.attach(self.page)
            if self.dolibarr_login is not None:
                await login_dolibarr_page(
                    self.page,
                    base_url=self.dolibarr_login["base_url"],
                    vault=self.dolibarr_login["vault"],
                    secret_handle=self.dolibarr_login["secret_handle"],
                    username=self.dolibarr_login.get("username", "admin"),
                )
            return self.page
        except BaseException:
            await self.__aexit__(*sys.exc_info())
            raise

    async def _browser_new_context(self) -> BrowserContext:
        assert self.browser is not None
        options = {"service_workers": "block"} if self.action_page else {}
        if not self.headless:
            return await self.browser.new_context(no_viewport=True, **options)
        return await self.browser.new_context(viewport=self.viewport, **options)

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            try:
                await self._close_session(exc_type)
            finally:
                pw, self._pw = self._pw, None
                await _stop_driver(pw)
        finally:
            if self._counted_active:
                record_browser_exit(self.browser_kind)
                self._counted_active = False
            if self._sem_acquired and self._sem is not None:
                self._sem.release()
                self._sem_acquired = False

    async def _close_session(self, exc_type):
        if self.action_page and self._active_mode in ("resident", "cdp"):
            await _retire_action_page(self.page, failed=exc_type is not None)
            self.page = None
        if self._active_mode == "resident":
            # Resident mode: keep browser, context, and filled page open permanently.
            if self.page is not None:
                try:
                    _RESIDENT_STATE["last_url"] = str(self.page.url or _RESIDENT_STATE.get("last_url") or "")
                except Exception as exc_url:
                    logger.debug("Failed to update resident last_url on exit: %s", exc_url)
            logger.debug("Releasing resident BrowserSessionManager without closing window/page")
            self.page = None
            self.context = None
            self.browser = None
        elif self._active_mode == "cdp":
            # CDP mode: leave the user's browser & tab open; disconnect only Playwright driver.
            logger.debug("Detaching CDP BrowserSessionManager without closing user browser/tab")
            self.page = None
            self.context = None
            self.browser = None
        elif self._active_mode == "visible_persistent":
            if exc_type is None and self.context is not None:
                hold_s = _visible_hold_seconds()
                if hold_s > 0:
                    await asyncio.sleep(hold_s)
            if self.context is not None:
                try:
                    await self.context.close()
                except Exception as _exc:
                    logger.debug("Ignored non-fatal exception closing persistent context: %s", _exc)
            self.page = None
            self.context = None
            self.browser = None
        else:
            for attr in ("page", "context", "browser"):
                obj = getattr(self, attr, None)
                if obj is not None:
                    try:
                        await obj.close()
                    except Exception as _exc:
                        logger.debug("Ignored non-fatal exception: %s", _exc)
                    setattr(self, attr, None)


def _is_submit_step(step: SOPStep) -> bool:
    return step.action in {"click_canvas", "confirm_dialog"} or (
        step.action == "click" and "submit" in step.intent.casefold()
    )


class Tier1CompiledExecutor:
    """确定性编译技能热路径 Playwright 执行器：严格保证常态 LLM Token 消耗恒为 0。"""

    def __init__(
        self,
        vault: CredentialVault,
        on_event: Optional[Callable[[ExecutionTraceEvent], None]] = None,
        *,
        capture_screenshots: bool = True,
        include_screenshot_b64: bool = False,
        action_timeout_ms: int = 4000,
        check_write: Optional[Callable[[], None]] = None,
    ) -> None:
        self.vault = vault
        self.on_event = on_event
        self.capture_screenshots = capture_screenshots
        self.include_screenshot_b64 = include_screenshot_b64
        self.action_timeout_ms = action_timeout_ms
        self.check_write = check_write
        self.submission: FormSubmission | None = None
        self.uploads: dict[str, tuple[Upload, ...]] = {}
        self.write_phase: str | None = None
        self._sent_request = False

    def _begin_submit(self) -> None:
        if self._sent_request:
            raise LocatorNotFoundError("Request already sent. Read back before any further action.", {})
        if self.check_write:
            self.check_write()
        # A click can reach the server even when the await raises.
        self.write_phase = "MAY_HAVE_SUBMITTED"

    def _emit(self, ev: ExecutionTraceEvent) -> None:
        if self.on_event:
            self.on_event(ev)

    @staticmethod
    def _is_non_blank_png(png_bytes: bytes) -> bool:
        """校验截图非空白白屏：字节 > 4KB、尺寸正常、非纯白像素比例 >= 1.5%。"""
        if len(png_bytes) <= 4096:
            return False
        try:
            with Image.open(io.BytesIO(png_bytes)) as img:
                rgb = img.convert("RGB")
                if rgb.width < 200 or rgb.height < 150:
                    return False
                thumb = rgb.resize((160, 100))
                raw = thumb.tobytes()
                total_px = len(raw) // 3
                non_white = sum(
                    1
                    for i in range(0, len(raw), 3)
                    if min(raw[i], raw[i + 1], raw[i + 2]) < 245
                )
                return (non_white / max(1, total_px)) >= 0.015
        except (OSError, ValueError):
            return False

    @classmethod
    async def _screenshot_digest(
        cls,
        page: Page,
        encode_b64: bool = False,
        *,
        full_page: bool = False,
    ) -> Tuple[str, Optional[str]]:
        for attempt in range(3):
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=1500)
            except PlaywrightError as _exc:
                logger.debug("Ignored non-fatal exception: %s", _exc)
            try:
                png = await page.screenshot(type="png", full_page=full_page)
                if cls._is_non_blank_png(png):
                    digest = hashlib.sha256(png).hexdigest()
                    b64 = base64.b64encode(png).decode("ascii") if encode_b64 else None
                    return digest, b64
            except PlaywrightError as _exc:
                logger.debug("Ignored non-fatal exception: %s", _exc)
            if attempt < 2:
                try:
                    await page.wait_for_load_state("load", timeout=1000)
                except PlaywrightError as _exc:
                    logger.debug("Ignored non-fatal exception: %s", _exc)
                await page.wait_for_timeout(250)
        return "", None

    @staticmethod
    async def _resolve_frame_for_selector(
        page: Page,
        selector: str,
        preferred_frame_selector: str = "",
    ) -> Optional[Frame]:
        if preferred_frame_selector:
            for frame in page.frames:
                if frame == page.main_frame:
                    continue
                try:
                    el = await frame.frame_element()
                    fid = await el.get_attribute("id")
                    fname = await el.get_attribute("name")
                    if preferred_frame_selector == f"#{fid}" or (fname and fname in preferred_frame_selector):
                        if not selector or await frame.locator(selector).count() > 0:
                            return frame
                except PlaywrightError:
                    continue

        if not selector:
            return page.main_frame

        for frame in page.frames:
            try:
                if await frame.locator(selector).count() > 0:
                    return frame
            except PlaywrightError:
                continue
        return None

    async def _wait_for_page_ready(self, page: Page) -> None:
        for frame in page.frames:
            try:
                has_form = await frame.locator("form[name='formsoc'], form[action*='card.php'], form").count() > 0
                if has_form:
                    return
            except PlaywrightError:
                continue

    async def _detect_blocking_gates(self, page: Page, run_id: str, skill: CompiledSkillSpec) -> None:
        has_modal_step = any(s.action in {"dismiss_modal", "check"} or s.origin == "L2_healed" for s in skill.steps)
        last_step_id = skill.steps[-1].step_id if skill.steps else 11

        for frame in page.frames:
            try:
                cap = frame.locator("#captcha-gate, [data-chaos-fault='F10']")
                if await cap.count() > 0 and await cap.first.is_visible():
                    raise HighRiskApprovalRequiredError(
                        "F10 captcha gate requires human_session",
                        interrupt_id=f"CAPTCHA-{run_id}",
                        details={"fault": "F10", "failed_step": 1},
                    )
                if not has_modal_step:
                    modal = frame.locator("#compliance-gate-modal, [data-chaos-fault='F05'], [role='dialog'][aria-modal='true']")
                    if await modal.count() > 0 and await modal.first.is_visible():
                        raise LocatorNotFoundError(
                            "Unexpected F05 compliance modal blocking flow",
                            {"fault": "F05", "failed_step": last_step_id},
                        )
            except (HighRiskApprovalRequiredError, LocatorNotFoundError):
                raise
            except PlaywrightError:
                continue

    async def _resolve_fill_target(
        self,
        page: Page,
        step: SOPStep,
        candidates: List[Dict[str, Any]],
    ) -> Tuple[Frame, str]:
        if step.selector:
            frame = await self._resolve_frame_for_selector(page, step.selector, step.frame_selector)
            if frame is not None:
                return frame, step.selector

        # F01 等场景 ID 被随机改写后，优先按指纹中的稳定 name 属性定位真实控件
        fp_name = step.fingerprint.stable_attrs.get("name") if step.fingerprint else ""
        for attr_name in [fp_name, step.value_key]:
            if attr_name:
                fallback_sel = f"input[name='{attr_name}'], textarea[name='{attr_name}'], select[name='{attr_name}']"
                frame = await self._resolve_frame_for_selector(page, fallback_sel, step.frame_selector)
                if frame is not None:
                    return frame, fallback_sel

        if step.fingerprint is not None:
            res = score_and_disambiguate(step.fingerprint, candidates, min_score=0.55, min_margin=0.10, raise_on_halt=True)
            if res.top1 is not None:
                f_idx = min(res.top1.frame_index, len(page.frames) - 1)
                return page.frames[f_idx], res.top1.selector

        raise LocatorNotFoundError(
            f"Fill target not found for step {step.step_id}: {step.selector}",
            {"failed_step": step.step_id, "selector": step.selector},
        )

    async def _exec_wait(self, page: Page, step: SOPStep) -> None:
        wait_sel = step.wait_for_selector or step.selector
        frame = await self._resolve_frame_for_selector(page, wait_sel, step.frame_selector)
        if frame is None:
            raise LocatorNotFoundError(f"Wait target not found: {wait_sel}", {"failed_step": step.step_id})
        await frame.locator(wait_sel).first.wait_for(state="visible", timeout=self.action_timeout_ms)

    async def _exec_dismiss_modal(self, page: Page, step: SOPStep) -> None:
        frame = await self._resolve_frame_for_selector(page, step.selector, step.frame_selector)
        if frame is not None and step.selector:
            loc = frame.locator(step.selector).first
            await loc.wait_for(state="visible", timeout=self.action_timeout_ms)
            tag = await loc.evaluate("el => el.tagName.toLowerCase()")
            if tag in {"button", "a"} or "confirm" in step.selector:
                self._begin_submit()
                await loc.click(timeout=self.action_timeout_ms)

    async def _exec_click(self, page: Page, step: SOPStep) -> Tuple[str, str, bool]:
        if step.action == "confirm_dialog":
            if "socid=" in page.url or await page.locator("#twin-submit-receipt.show, #submit-receipt.show").count() > 0:
                return step.selector, step.frame_selector, True
        if step.intent == "expand_more_fields" and step.selector == "#morefieldslnk":
            cap_frame = await self._resolve_frame_for_selector(page, "input[name='capital']", step.frame_selector)
            if cap_frame is not None and await cap_frame.locator("input[name='capital']").first.is_visible():
                return "#morefieldslnk", step.frame_selector, False
            expand_frame = await self._resolve_frame_for_selector(page, step.selector or "#morefieldslnk", step.frame_selector)
            if expand_frame is None:
                raise LocatorNotFoundError("Dolibarr #morefieldslnk not found", {"failed_step": step.step_id})
            await expand_frame.locator(step.selector or "#morefieldslnk").first.click(timeout=self.action_timeout_ms)
            if cap_frame is not None:
                await cap_frame.locator("input[name='capital']").first.wait_for(state="visible", timeout=self.action_timeout_ms)
            return step.selector, step.frame_selector, False

        candidates: List[Dict[str, Any]] = []
        used_selector = step.selector
        used_frame_sel = step.frame_selector
        frame: Optional[Frame] = None

        if (
            step.intent.casefold() == "submit_profile_entry"
            and step.selector.startswith("#")
            and step.fingerprint is not None
            and step.fingerprint.text_label != "提交报销单"
        ):
            direct_frame = await self._resolve_frame_for_selector(page, step.selector, step.frame_selector)
            if direct_frame is not None:
                try:
                    if await direct_frame.locator(step.selector).first.is_visible():
                        frame = direct_frame
                        used_selector = step.selector
                except PlaywrightError as _vis_exc:
                    logger.debug("Direct submit button visibility check failed for %s: %s", step.selector, _vis_exc)

        if frame is None:
            candidates = await extract_candidates_from_page(page)
            if step.fingerprint is not None and step.origin == "baseline":
                try:
                    res = score_and_disambiguate(step.fingerprint, candidates, min_score=0.65, min_margin=0.12, raise_on_halt=True)
                except LocatorNotFoundError as exc:
                    details = dict(exc.details)
                    details["failed_step"] = step.step_id
                    if any(c.get("tag_name") == "canvas" for c in candidates):
                        details["fault"] = "F08"
                        details["canvas_detected"] = True
                    raise LocatorNotFoundError(str(exc), details) from exc
                assert res.top1 is not None
                used_selector, used_frame_sel = res.top1.selector, res.top1.frame_selector
                frame = page.frames[min(res.top1.frame_index, len(page.frames) - 1)]
            else:
                frame = await self._resolve_frame_for_selector(page, step.selector, step.frame_selector)
                if frame is None and step.fingerprint is not None:
                    res = score_and_disambiguate(step.fingerprint, candidates, min_score=0.65, min_margin=0.12, raise_on_halt=True)
                    assert res.top1 is not None
                    used_selector, used_frame_sel = res.top1.selector, res.top1.frame_selector
                    frame = page.frames[min(res.top1.frame_index, len(page.frames) - 1)]

        if frame is None:
            has_canvas = any(c.get("tag_name") == "canvas" for c in candidates)
            raise LocatorNotFoundError(
                f"Click target missing: {step.selector}",
                {"failed_step": step.step_id, "selector": step.selector, "canvas_detected": has_canvas},
            )
        self._begin_submit()
        await frame.locator(used_selector).first.click(timeout=self.action_timeout_ms)
        return used_selector, used_frame_sel, _is_submit_step(step)

    async def _exec_click_canvas(self, page: Page, step: SOPStep) -> None:
        frame = await self._resolve_frame_for_selector(page, step.selector, step.frame_selector)
        if frame is None:
            if step.fallback_selector:
                has_canvas = False
                for fr in page.frames:
                    try:
                        cnt = await fr.locator("canvas").count()
                        if cnt > 0 and await fr.locator("canvas").first.is_visible():
                            has_canvas = True
                            break
                    except PlaywrightError:
                        continue
                if not has_canvas:
                    fb_frame = await self._resolve_frame_for_selector(page, step.fallback_selector, step.frame_selector)
                    if fb_frame is not None:
                        self._begin_submit()
                        await fb_frame.locator(step.fallback_selector).first.click(timeout=self.action_timeout_ms)
                        return
            raise LocatorNotFoundError(f"Canvas target not found: {step.selector}", {"failed_step": step.step_id, "fault": "F08"})
        loc = frame.locator(step.selector).first
        await loc.scroll_into_view_if_needed(timeout=self.action_timeout_ms)
        box = await loc.bounding_box()
        if box is None:
            raise LocatorNotFoundError(f"Canvas bounding_box unavailable: {step.selector}", {"failed_step": step.step_id, "fault": "F08"})
        if step.visual_bbox is not None and step.visual_bbox[2] < box["width"] * 0.85:
            vx, vy, vw, vh = step.visual_bbox
            if 0 <= vx <= box["width"] and 0 <= vy <= box["height"]:
                cx, cy = box["x"] + vx + vw / 2.0, box["y"] + vy + vh / 2.0
            else:
                cx, cy = box["x"] + box["width"] / 2.0, box["y"] + box["height"] / 2.0
        else:
            cx, cy = box["x"] + box["width"] / 2.0, box["y"] + box["height"] / 2.0
        self._begin_submit()
        await page.mouse.click(cx, cy)

    @staticmethod
    def _parse_file_paths(raw: Any) -> List[str]:
        if raw is None:
            return []
        if isinstance(raw, (list, tuple)):
            return [str(p).strip() for p in raw if str(p).strip()]
        text = str(raw).strip()
        if not text:
            return []
        if Path(text).expanduser().is_file():
            return [text]
        parts = [p.strip() for p in re.split(r"[\r\n,]+", text) if p.strip()]
        return parts

    async def _exec_upload_file(
        self,
        page: Page,
        step: SOPStep,
        payload: Dict[str, Any],
    ) -> Tuple[str, bool, Optional[Dict[str, Any]]]:
        raw = payload.get(step.value_key) if step.value_key else None
        paths_list = self._parse_file_paths(raw)
        if not paths_list:
            return step.selector, True, None

        frame = await self._resolve_frame_for_selector(page, step.selector, step.frame_selector)
        used_selector = step.selector
        if frame is None:
            candidates = await extract_candidates_from_page(page)
            frame, used_selector = await self._resolve_fill_target(page, step, candidates)
        loc = frame.locator(used_selector).first
        if await loc.is_disabled():
            logger.debug("Skipping disabled file input step=%s selector=%s", step.step_id, used_selector)
            return used_selector, True, None

        resolved_paths: List[str] = []
        for p_raw in paths_list:
            p_obj = Path(p_raw).expanduser()
            if not p_obj.is_file():
                raise BeeBridgeError(
                    f"上传文件不存在或不可读取：{p_raw}",
                    ErrorCode.CONFIGURATION_ERROR,
                    {"failed_step": step.step_id, "selector": used_selector, "missing_path": p_raw},
                )
            resolved_paths.append(str(p_obj.resolve()))

        is_multiple = bool(await loc.evaluate("el => Boolean(el.multiple)"))
        if not is_multiple and len(resolved_paths) > 1:
            raise BeeBridgeError(
                f"文件控件（{used_selector}）不支持多选，但传入了 {len(resolved_paths)} 个文件路径",
                ErrorCode.CONFIGURATION_ERROR,
                {"failed_step": step.step_id, "selector": used_selector},
            )
        self._begin_submit()
        inputs = resolved_paths
        if self.submission:
            approved = self.uploads.get(step.value_key, ())
            if not approved or tuple(Upload.read(p) for p in resolved_paths) != approved:
                raise PermissionError("File contents or field mapping changed")
            inputs = [dict(name=f.name, mimeType="application/octet-stream", buffer=f.content) for f in approved]
        await loc.set_input_files(inputs if is_multiple else inputs[0], timeout=self.action_timeout_ms)

        actual_names: List[str] = []
        try:
            raw_names = await loc.evaluate("el => Array.from(el.files || []).map(f => f.name)")
            if isinstance(raw_names, list):
                actual_names = [str(n) for n in raw_names]
        except PlaywrightError as _file_exc:
            logger.debug("File input readback failed for %s: %s", used_selector, _file_exc)
        expected_names = [Path(p).name for p in resolved_paths]
        readback = {
            "key": step.value_key,
            "selector": used_selector,
            "action": step.action,
            "expected": ", ".join(expected_names),
            "actual": ", ".join(actual_names),
            "matched": actual_names == expected_names,
        }
        return used_selector, False, readback

    async def _validate_html5_forms(self, page: Page, submit_selector: str) -> None:
        invalid_fields: List[Dict[str, Any]] = []
        try:
            main_res = await page.evaluate(_CHECK_HTML5_VALIDITY_JS, submit_selector)
            if isinstance(main_res, dict) and not main_res.get("valid", True):
                invalid_fields.extend(list(main_res.get("invalid_fields") or []))
        except PlaywrightError as exc:
            logger.debug("HTML5 validity check skipped on main page: %s", exc)

        for frame in page.frames:
            if frame == page.main_frame:
                continue
            try:
                fr_res = await frame.evaluate(_CHECK_HTML5_VALIDITY_JS, submit_selector)
                if isinstance(fr_res, dict) and not fr_res.get("valid", True):
                    invalid_fields.extend(list(fr_res.get("invalid_fields") or []))
            except PlaywrightError as exc:
                logger.debug("HTML5 validity check skipped on child frame: %s", exc)

        if invalid_fields:
            parts: List[str] = []
            for item in invalid_fields:
                lbl = str(item.get("label") or "").strip()
                sel = str(item.get("selector") or "").strip()
                msg = str(item.get("validation_message") or "字段格式无效").strip()
                val = str(item.get("value") or "")
                field_desc = f"{lbl} ({sel})" if lbl and lbl != sel else (sel or lbl or "未知字段")
                if val:
                    parts.append(f"{field_desc} — {msg}（当前值：{val!r}）")
                else:
                    parts.append(f"{field_desc} — {msg}")
            raise ValueError(f"表单格式校验未通过：{'；'.join(parts)}")

    async def _dispatch_step(
        self,
        page: Page,
        step: SOPStep,
        payload: Dict[str, Any],
        secret_handle: Optional[VaultHandle],
    ) -> Tuple[str, str, bool, bool, Optional[Dict[str, Any]]]:
        used_selector = step.selector
        used_frame_sel = step.frame_selector
        did_submit = False
        skipped = False
        readback: Optional[Dict[str, Any]] = None

        if step.action == "goto":
            await page.goto(step.selector or "", wait_until="domcontentloaded")
            await self._wait_for_page_ready(page)
        elif step.action == "wait":
            await self._exec_wait(page, step)
        elif step.action == "dismiss_modal":
            await self._exec_dismiss_modal(page, step)
        elif step.action == "select":
            val = payload.get(step.value_key) if step.value_key else None
            if val is None or (isinstance(val, (list, tuple)) and len(val) == 0) or (not isinstance(val, (list, tuple)) and str(val).strip() == ""):
                return used_selector, used_frame_sel, False, True, None
            frame = await self._resolve_frame_for_selector(page, step.selector, step.frame_selector)
            if frame is None:
                candidates = await extract_candidates_from_page(page)
                frame, used_selector = await self._resolve_fill_target(page, step, candidates)
            loc = frame.locator(used_selector).first
            if await loc.is_disabled():
                logger.debug("Skipping disabled select step=%s selector=%s", step.step_id, used_selector)
                return used_selector, used_frame_sel, False, True, None
            tag_name = str(await loc.evaluate("el => el.tagName.toLowerCase()") or "").lower()
            if tag_name != "select":
                val_str = ", ".join(str(x).strip() for x in val) if isinstance(val, (list, tuple)) else str(val)
                self._begin_submit()
                await loc.click(timeout=self.action_timeout_ms)
                opt_scope: Any = frame
                try:
                    await frame.locator("[role='option']").first.wait_for(
                        state="visible", timeout=min(self.action_timeout_ms, 2000)
                    )
                except PlaywrightError as _opt_exc:
                    if frame != page.main_frame:
                        logger.debug(
                            "No [role='option'] in frame for %s (%s); checking page root",
                            used_selector,
                            _opt_exc,
                        )
                        opt_scope = page
                        await page.locator("[role='option']").first.wait_for(
                            state="visible", timeout=min(self.action_timeout_ms, 2000)
                        )
                    else:
                        raise
                exact_pat = re.compile(rf"^\s*{re.escape(val_str.strip())}\s*$")
                exact_opt = opt_scope.locator("[role='option']", has_text=exact_pat)
                if await exact_opt.count() > 0:
                    self._begin_submit()
                    await exact_opt.first.click(timeout=self.action_timeout_ms)
                else:
                    self._begin_submit()
                    await opt_scope.locator("[role='option']", has_text=val_str).first.click(
                        timeout=self.action_timeout_ms
                    )
                actual_sel = ""
                try:
                    if tag_name == "input":
                        actual_sel = (await loc.input_value(timeout=min(self.action_timeout_ms, 1500))).strip()
                    else:
                        actual_sel = (await loc.inner_text(timeout=min(self.action_timeout_ms, 1500))).strip()
                except PlaywrightError as _rb_exc:
                    logger.debug("Combobox readback failed for %s: %s", used_selector, _rb_exc)
                readback = {
                    "key": step.value_key,
                    "selector": used_selector,
                    "action": step.action,
                    "expected": val_str,
                    "actual": actual_sel,
                    "matched": bool(actual_sel) and (val_str.strip() in actual_sel or actual_sel == val_str.strip()),
                }
            else:
                is_multiple = bool(await loc.evaluate("el => Boolean(el.multiple)"))
                if is_multiple:
                    if isinstance(val, (list, tuple)):
                        vals_list = [str(v).strip() for v in val if str(v).strip()]
                    else:
                        raw_s = str(val).strip()
                        vals_list = (
                            [part.strip() for part in raw_s.split(",") if part.strip()]
                            if "," in raw_s
                            else ([raw_s] if raw_s else [])
                        )
                    if not vals_list:
                        return used_selector, used_frame_sel, False, True, None
                    resolved_vals = await loc.evaluate(
                        """(el, targets) => {
                          const opts = Array.from(el.options || []);
                          return targets.map((t) => {
                            const exactVal = opts.find((o) => String(o.value || '').trim() === t);
                            if (exactVal) return exactVal.value;
                            const exactLbl = opts.find((o) => String(o.text || '').trim() === t);
                            if (exactLbl) return exactLbl.value;
                            return t;
                          });
                        }""",
                        vals_list,
                    )
                    self._begin_submit()
                    await loc.select_option(value=resolved_vals, timeout=self.action_timeout_ms)
                    sel_info = await loc.evaluate(
                        "el => Array.from(el.selectedOptions || []).map(o => ({value: String(o.value || '').trim(), label: String(o.text || '').trim()}))"
                    )
                    actual_vals = [str(o.get("value") or "") for o in (sel_info or [])]
                    actual_labels = [str(o.get("label") or "") for o in (sel_info or [])]
                    matched_multi = len(actual_vals) == len(vals_list) and all(
                        t in actual_vals or t in actual_labels for t in vals_list
                    )
                    readback = {
                        "key": step.value_key,
                        "selector": used_selector,
                        "action": step.action,
                        "expected": ", ".join(vals_list),
                        "actual": ", ".join(actual_vals),
                        "matched": matched_multi,
                    }
                else:
                    val_str = str(val[0]).strip() if isinstance(val, (list, tuple)) else str(val)
                    try:
                        self._begin_submit()
                        await loc.select_option(value=val_str, timeout=min(self.action_timeout_ms, 1500))
                    except PlaywrightError as _val_exc:
                        logger.debug(
                            "select_option(value=%r) failed on %s (%s); falling back to label",
                            val_str,
                            used_selector,
                            _val_exc,
                        )
                        self._begin_submit()
                        await loc.select_option(label=val_str, timeout=self.action_timeout_ms)
                    actual_sel = ""
                    selected_label = ""
                    try:
                        actual_sel = await loc.input_value(timeout=min(self.action_timeout_ms, 1500))
                        selected_label = str(
                            await loc.evaluate(
                                "el => (el.options && el.selectedIndex >= 0 && el.options[el.selectedIndex]) ? (el.options[el.selectedIndex].text || '').trim() : ''"
                            )
                            or ""
                        )
                    except PlaywrightError as _rb_exc:
                        logger.debug("Select readback failed for %s: %s", used_selector, _rb_exc)
                    readback = {
                        "key": step.value_key,
                        "selector": used_selector,
                        "action": step.action,
                        "expected": val_str,
                        "actual": actual_sel,
                        "matched": val_str.strip() in {actual_sel.strip(), selected_label.strip()},
                    }
        elif step.action == "upload_file":
            used_selector, skipped, readback = await self._exec_upload_file(page, step, payload)
        elif step.action == "check":
            raw = payload.get(step.value_key) if step.value_key else True
            if step.value_key and (
                raw is None
                or raw is False
                or (isinstance(raw, str) and raw.strip() == "")
            ):
                return used_selector, used_frame_sel, False, True, None
            frame = await self._resolve_frame_for_selector(page, step.selector, step.frame_selector)
            if frame is None:
                raise LocatorNotFoundError(f"Checkbox/Radio not found: {step.selector}", {"failed_step": step.step_id})
            all_loc = frame.locator(step.selector)
            el_count = await all_loc.count()
            if el_count == 0:
                raise LocatorNotFoundError(f"Checkbox/Radio not found: {step.selector}", {"failed_step": step.step_id})
            first_type = (await all_loc.first.get_attribute("type") or "").strip().lower()
            is_bool_true = raw is True or str(raw).strip().lower() in {"true", "1", "yes", "on"}
            is_bool_false = str(raw).strip().lower() in {"false", "0", "no", "off"}
            if first_type == "radio" and (el_count > 1 or not is_bool_true):
                target_str = str(raw).strip()
                match_idx = await all_loc.evaluate_all(
                    """(els, arg) => {
                      const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
                      const getLbl = (el) => {
                        if (el.id) {
                          const escId = el.id.replace(/\\\\/g, '\\\\\\\\').replace(/"/g, '\\\\"');
                          const lb = document.querySelector(`label[for="${escId}"]`);
                          if (lb) return clean(lb.innerText);
                        }
                        const wrap = el.closest('label');
                        if (wrap) return clean(wrap.innerText);
                        const aria = clean(el.getAttribute('aria-label'));
                        if (aria) return aria;
                        const lbBy = (el.getAttribute('aria-labelledby') || '').trim();
                        if (lbBy) {
                          return lbBy.split(/\\s+/).map((lid) => {
                            const node = document.getElementById(lid);
                            return node ? clean(node.innerText) : '';
                          }).filter(Boolean).join(' ');
                        }
                        return '';
                      };
                      if (arg.isBoolTrue) {
                        const firstEnabled = els.findIndex((el) => !el.disabled);
                        return firstEnabled >= 0 ? firstEnabled : 0;
                      }
                      const target = arg.target;
                      let idx = els.findIndex((el) => String(el.value || '').trim() === target);
                      if (idx >= 0) return idx;
                      idx = els.findIndex((el) => getLbl(el) === target);
                      if (idx >= 0) return idx;
                      const low = target.toLowerCase();
                      idx = els.findIndex((el) => String(el.value || '').trim().toLowerCase() === low || getLbl(el).toLowerCase() === low);
                      return idx;
                    }""",
                    {"target": target_str, "isBoolTrue": is_bool_true},
                )
                if not isinstance(match_idx, int) or match_idx < 0:
                    if is_bool_false:
                        return used_selector, used_frame_sel, False, True, None
                    raise LocatorNotFoundError(
                        f"Radio option {target_str!r} not found in group {step.selector}",
                        {"failed_step": step.step_id, "selector": step.selector},
                    )
                target_loc = all_loc.nth(match_idx)
                if await target_loc.is_disabled():
                    logger.debug("Skipping disabled radio option step=%s selector=%s index=%s", step.step_id, step.selector, match_idx)
                    return used_selector, used_frame_sel, False, True, None
                self._begin_submit()
                await target_loc.check(timeout=self.action_timeout_ms)
                checked_info = await all_loc.evaluate_all(
                    """(els) => {
                      const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
                      const getLbl = (el) => {
                        if (el.id) {
                          const escId = el.id.replace(/\\\\/g, '\\\\\\\\').replace(/"/g, '\\\\"');
                          const lb = document.querySelector(`label[for="${escId}"]`);
                          if (lb) return clean(lb.innerText);
                        }
                        const wrap = el.closest('label');
                        if (wrap) return clean(wrap.innerText);
                        return clean(el.getAttribute('aria-label') || '');
                      };
                      const checked = els.find((el) => el.checked);
                      if (!checked) return { found: false, value: '', label: '' };
                      return { found: true, value: String(checked.value || '').trim(), label: getLbl(checked) };
                    }"""
                )
                chk_val = str((checked_info or {}).get("value") or "")
                chk_lbl = str((checked_info or {}).get("label") or "")
                chk_found = bool((checked_info or {}).get("found"))
                matched_radio = chk_found if is_bool_true else (
                    chk_found and target_str.lower() in {chk_val.lower(), chk_lbl.lower()}
                )
                readback = {
                    "key": step.value_key,
                    "selector": used_selector,
                    "action": step.action,
                    "expected": "True" if is_bool_true else target_str,
                    "actual": chk_val or chk_lbl,
                    "matched": matched_radio,
                }
            else:
                if step.value_key and not is_bool_true:
                    return used_selector, used_frame_sel, False, True, None
                loc = all_loc.first
                if step.value_key and await loc.is_disabled():
                    logger.debug("Skipping disabled checkbox/radio step=%s selector=%s", step.step_id, step.selector)
                    return used_selector, used_frame_sel, False, True, None
                self._begin_submit()
                await loc.check(timeout=self.action_timeout_ms)
                checked_val = False
                try:
                    checked_val = await loc.is_checked(timeout=min(self.action_timeout_ms, 1500))
                except PlaywrightError as _chk_exc:
                    logger.debug("Checkbox readback failed for %s: %s", used_selector, _chk_exc)
                readback = {
                    "key": step.value_key,
                    "selector": used_selector,
                    "action": step.action,
                    "expected": "True",
                    "actual": str(checked_val),
                    "matched": bool(checked_val),
                }
        elif step.action in {"fill", "fill_secret"}:
            is_legacy_field = step.value_key in _LEGACY_REQUIRED_FILL_KEYS
            if step.action == "fill" and not is_legacy_field:
                raw_fill = payload.get(step.value_key)
                if step.value_key not in payload or raw_fill is None or (isinstance(raw_fill, (list, tuple)) and len(raw_fill) == 0) or (not isinstance(raw_fill, (list, tuple)) and str(raw_fill).strip() == ""):
                    return used_selector, used_frame_sel, False, True, None
            candidates = await extract_candidates_from_page(page)
            frame, used_selector = await self._resolve_fill_target(page, step, candidates)
            if step.action == "fill":
                loc = frame.locator(used_selector).first
                if not is_legacy_field:
                    is_disabled = await loc.is_disabled()
                    readonly_attr = await loc.get_attribute("readonly")
                    if is_disabled or readonly_attr is not None:
                        logger.debug(
                            "Skipping disabled/readonly input step=%s selector=%s",
                            step.step_id,
                            used_selector,
                        )
                        return used_selector, used_frame_sel, False, True, None
                raw_val = payload.get(step.value_key, "")
                el_type = (await loc.get_attribute("type") or "").strip().lower()
                if el_type == "file":
                    used_selector, skipped, readback = await self._exec_upload_file(page, step, payload)
                    return used_selector, used_frame_sel, False, skipped, readback
                contenteditable_attr = (await loc.get_attribute("contenteditable") or "").strip().lower()
                expected_str = str(raw_val)
                if el_type == "password":
                    self._begin_submit()
                    await loc.fill(expected_str, timeout=self.action_timeout_ms)
                    actual_len = 0
                    try:
                        actual_len = int(await loc.evaluate("el => String(el.value || '').length") or 0)
                    except PlaywrightError as _pwd_exc:
                        logger.debug("Password length readback failed for %s: %s", used_selector, _pwd_exc)
                    readback = {
                        "key": step.value_key,
                        "selector": used_selector,
                        "action": step.action,
                        "expected": "••••••",
                        "actual": f"•••••• ({actual_len} chars)",
                        "matched": (actual_len == len(expected_str) and actual_len > 0),
                    }
                    return used_selector, used_frame_sel, False, False, readback
                if el_type == "color":
                    color_norm = expected_str.strip()
                    if _HEX_SHORT_COLOR_RE.fullmatch(color_norm):
                        color_norm = "#" + "".join(ch * 2 for ch in color_norm[1:])
                    if not _HEX_COLOR_RE.fullmatch(color_norm):
                        raise ValueError(
                            f"颜色字段（{used_selector}）需填写 #rrggbb 格式（例如 #2563eb），当前值：{raw_val!r}"
                        )
                    expected_str = color_norm.lower()
                    self._begin_submit()
                    await loc.fill(expected_str, timeout=self.action_timeout_ms)
                elif el_type == "range":
                    self._begin_submit()
                    await loc.evaluate(
                        "(el, v) => { el.value = v; el.dispatchEvent(new Event('input', {bubbles:true})); el.dispatchEvent(new Event('change', {bubbles:true})); }",
                        expected_str,
                    )
                elif contenteditable_attr == "true":
                    self._begin_submit()
                    await loc.click(timeout=self.action_timeout_ms)
                    self._begin_submit()
                    await loc.fill(expected_str, timeout=self.action_timeout_ms)
                else:
                    self._begin_submit()
                    await loc.fill(expected_str, timeout=self.action_timeout_ms)

                actual_val = ""
                try:
                    tag_name = str(await loc.evaluate("el => el.tagName.toLowerCase()") or "").lower()
                    if contenteditable_attr == "true" or tag_name not in {"input", "textarea", "select"}:
                        actual_val = (await loc.inner_text(timeout=min(self.action_timeout_ms, 1500))).strip()
                    else:
                        actual_val = await loc.input_value(timeout=min(self.action_timeout_ms, 1500))
                except PlaywrightError as _rb_exc:
                    logger.debug("Fill readback failed for %s: %s", used_selector, _rb_exc)
                readback = {
                    "key": step.value_key,
                    "selector": used_selector,
                    "action": step.action,
                    "expected": expected_str,
                    "actual": str(actual_val),
                    "matched": _values_match(expected_str, str(actual_val), el_type=el_type),
                }
            elif secret_handle is not None:
                self._begin_submit()
                await self.vault.safe_fill_secret(frame, used_selector, secret_handle)
        elif step.action in {"click", "confirm_dialog"}:
            used_selector, used_frame_sel, did_submit = await self._exec_click(page, step)
        elif step.action == "click_canvas":
            await self._exec_click_canvas(page, step)
            did_submit = True
        elif step.action == "assert":
            frame = await self._resolve_frame_for_selector(page, step.selector, step.frame_selector)
            if frame is None:
                raise LocatorNotFoundError(f"Assertion selector missing: {step.selector}", {"failed_step": step.step_id})
            await frame.locator(step.selector).first.wait_for(state="visible", timeout=self.action_timeout_ms)
        return used_selector, used_frame_sel, did_submit, skipped, readback

    @staticmethod
    def write_blocked(page: Page) -> bool:
        # Both guards can still fire during readback or session shutdown.
        return (getattr(page, "_beebridge_write_blocked", False) is True
                or getattr(page, "_beebridge_post_redirect_blocked", False) is True)

    @guarded_adapter
    async def execute(
        self,
        run_id: str,
        skill: CompiledSkillSpec,
        page: Page,
        payload: Dict[str, Any],
        secret_handle: Optional[VaultHandle] = None,
        *,
        navigate: bool = True,
        write_paths: tuple[str, ...] = (),
        receipt_selector: str = "",
    ) -> Dict[str, Any]:
        self._sent_request = False
        gate = self.check_write
        # A form can POST during fill, keyboard handling, or a click. Do not send another
        # request after observing a write, even if a later selector still looks valid.
        if isinstance(gate, WriteGate) and getattr(page, "_beebridge_borrowed", False):
            raise PermissionError("Cannot write through a borrowed browser tab")
        monitor = isinstance(gate, WriteGate) and hasattr(page, "route")
        form = self.submission
        erp = isinstance(gate, WriteGate) and gate.action.key[1] == "dolibarr-erp-sync"
        if erp and (not monitor or not isinstance(form, DolibarrSubmission)
                    or not form.bound(gate.action) or form.entry != skill.target_url):
            raise PermissionError("The ERP action has no matching submission contract")
        if isinstance(gate, WriteGate) and gate.action.key[2] == "SUBMIT":
            if not monitor or not form or not form.bound(gate.action):
                raise PermissionError("The Web action has no matching form submission contract")
        opening = False
        if monitor:
            observer = WriteObservation(page, skill.target_url, write_paths)
            active = True
            previous = getattr(page, "_beebridge_write_fence", None)

            async def reject(route):
                page._beebridge_write_blocked = True
                if erp:
                    gate.blocked = True
                await route.abort()

            async def observe(route):
                nonlocal opening
                # Consume this exception synchronously, before any page script can run.
                if opening and route.request.is_navigation_request() and route.request.frame is page.main_frame:
                    opening = False
                    if active and not gate.started and form.opens_entry(route.request, page):
                        return await route.fallback()
                if erp:
                    try:
                        allowed = not gate.blocked and form.allows_source(route.request, page, self._sent_request)
                    except Exception:
                        allowed = False
                    if not allowed:
                        return await reject(route)
                elif form and route.request.method in ("GET", "HEAD") and form.is_write_url(route.request.url):
                    return await reject(route)
                if route.request.method not in ("GET", "HEAD", "OPTIONS"):
                    # Observation filters must never grant an undeclared or cross-origin write.
                    if not active or not observer.matches(route.request):
                        if form:
                            return await reject(route)
                        return await route.abort()
                    if not gate.started or self._sent_request or (form and not form.accepts(route.request)):
                        return await reject(route)
                    if form:
                        try:
                            gate()
                        except Exception:
                            return await reject(route)
                    self._sent_request = True
                    if form:
                        page._beebridge_allowed_request = route.request
                await route.fallback()

            await page.route("**/*", observe)
            page._beebridge_write_fence = observe
            if erp:
                await form.protect(page, gate)
            elif isinstance(form, FormSubmission) and form.document_url:
                await form.prevent_post_replay(page)

        async def open_target():
            nonlocal opening, form
            opening = bool(monitor and not erp and isinstance(form, FormSubmission)
                           and form.document_url and form.is_write_url(form.document_url)
                           and form.document_url == skill.target_url and not gate.started
                           and gate.action.phase == "AUTHORIZED")
            try:
                await page.goto(skill.target_url, wait_until="domcontentloaded")
            finally:
                opening = False
            if monitor and not erp and isinstance(form, FormSubmission):
                form = await form.bind_defaults(page)

        try:
            if monitor and previous:
                await page.unroute("**/*", previous)
            result = await self._execute_steps(
                run_id, skill, page, payload, secret_handle, navigate=navigate,
                write_paths=write_paths, receipt_selector=receipt_selector, open_target=open_target,
            )
            denied = monitor and self.write_blocked(page)
            if denied or (form and not self._sent_request):
                result.update(status="UNVERIFIED", did_submit=self._sent_request, write_blocked=denied)
            return result
        finally:
            if monitor:
                # Freeze late sends through readback. Owned pages close with their session.
                # Shared browsers retain the original tabs. Only this action tab closes.
                active = False

    async def _execute_steps(
        self,
        run_id: str,
        skill: CompiledSkillSpec,
        page: Page,
        payload: Dict[str, Any],
        secret_handle: Optional[VaultHandle] = None,
        *,
        open_target: Callable[[], Awaitable[None]],
        navigate: bool = True,
        write_paths: tuple[str, ...] = (),
        receipt_selector: str = "",
    ) -> Dict[str, Any]:
        self.write_phase = "PRE_SUBMIT"
        t0 = time.perf_counter()
        trace: List[ExecutionTraceEvent] = []
        screenshots_sha256: List[str] = []
        field_readbacks: List[Dict[str, Any]] = []
        step_timeline: List[Dict[str, Any]] = []

        if navigate and skill.target_url:
            await open_target()
        await self._wait_for_page_ready(page)
        await self._detect_blocking_gates(page, run_id, skill)

        did_submit = False
        receipt_text = ""
        receipt_waited = False
        receipt_before = ""
        write_http = None
        uncertain = False
        is_expense = skill.skill_id == "legacy-expense-portal"
        is_custom = not is_expense and skill.skill_id != "dolibarr-erp-sync"
        has_confirm_step = any(s.action == "confirm_dialog" for s in skill.steps)
        for idx, step in enumerate(skill.steps, start=1):
            step_t0 = time.perf_counter()
            before_sha = ""
            if self.capture_screenshots:
                before_sha, _ = await self._screenshot_digest(page, encode_b64=False)
                screenshots_sha256.append(before_sha)

            used_selector = step.selector
            is_custom_submit = is_custom and _is_submit_step(step)
            observation = None
            if is_custom_submit and step.action != "confirm_dialog":
                await self._validate_html5_forms(page, step.selector)
            if is_custom_submit:
                # A skill may navigate during execution. Capture the actual form, not the login page.
                receipt_before = await visible_text(page, receipt_selector)
                observation = WriteObservation(page, skill.target_url, write_paths)
                observation.attach()

            try:
                eff_step = step if (step.action != "goto" or step.selector) else step.model_copy(update={"selector": skill.target_url})
                # The profile entry was already loaded above for the initial gate
                # checks. Keep its trace, without resetting the form a second time.
                if (
                    idx == 1 and navigate and skill.target_url
                    and eff_step.action == "goto" and eff_step.intent == "open_profile_entry"
                    and eff_step.selector == skill.target_url
                ):
                    used_selector, used_frame_sel = eff_step.selector, eff_step.frame_selector
                    step_submitted, step_skipped, readback = False, False, None
                else:
                    used_selector, used_frame_sel, step_submitted, step_skipped, readback = await self._dispatch_step(
                        page, eff_step, payload, secret_handle
                    )
                did_submit = did_submit or step_submitted or bool(observation and observation.started)
                if did_submit:
                    self.write_phase = "MAY_HAVE_SUBMITTED"
                if step_submitted and not (is_expense and receipt_waited):
                    deadline = time.monotonic() + self.action_timeout_ms / 1000
                    receipt_waited = True
                    if is_expense:
                        receipt_text = await self._wait_post_submit_outcome(
                            page, run_id, skill, has_confirm_step,
                            expected_ticket=str(payload.get("idempotency_key", "")).strip(),
                        )
                    else:
                        receipt_text = await self._wait_post_submit_outcome(page, run_id, skill, has_confirm_step)
                    if observation:
                        await observation.wait(max(0, deadline - time.monotonic()))
                        uncertain = uncertain or observation.failed
            except (PlaywrightError, LocatorNotFoundError, TimeoutError) as exc:
                # A click can time out during navigation after the target has committed.
                # Only a definite pre-click locator failure can be replayed.
                did_submit = did_submit or self._sent_request or bool(observation and observation.started)
                if (is_custom or is_expense) and (
                    did_submit or (_is_submit_step(step) and not isinstance(exc, LocatorNotFoundError))
                ):
                    uncertain = True
                    step_timeline.append({"step_id": step.step_id, "action": step.action,
                                          "intent": step.intent, "status": "UNVERIFIED",
                                          "detail": "Submission outcome unavailable"})
                    break
                if not isinstance(exc, PlaywrightTimeoutError):
                    raise
                raise LocatorNotFoundError(
                    f"Playwright timeout on step {step.step_id} ({step.action} {used_selector}): {exc}",
                    {"failed_step": step.step_id, "selector": used_selector},
                ) from exc

            finally:
                if observation:
                    observation.detach()
                    if observation.http is not None:
                        write_http = max(write_http or 0, observation.http)

            after_sha, shot_b64 = ("", None)
            if self.capture_screenshots:
                after_sha, shot_b64 = await self._screenshot_digest(page, encode_b64=self.include_screenshot_b64)
                screenshots_sha256.append(after_sha)

            step_latency_ms = round((time.perf_counter() - step_t0) * 1000, 2)
            if readback is not None:
                field_readbacks.append(readback)
                detail = (
                    f"{readback['key'] or used_selector}: actual={readback['actual']!r} "
                    f"({'matched' if readback['matched'] else 'mismatch'})"
                )
                timeline_status = "OK"
            elif step_skipped:
                detail = f"Skipped optional/disabled field {step.value_key or used_selector}"
                timeline_status = "SKIPPED"
            elif step.action == "fill_secret":
                detail = (
                    f"Injected secret handle {secret_handle.placeholder}"
                    if secret_handle is not None
                    else "Secret fill step"
                )
                timeline_status = "OK"
            elif step.action == "goto":
                detail = f"Navigated to {used_selector or skill.target_url}"
                timeline_status = "OK"
            elif step_submitted and receipt_text:
                detail = f"Submitted via {used_selector} -> {receipt_text[:100]}"
                timeline_status = "OK"
            else:
                detail = f"{step.action} {used_selector}".strip()
                timeline_status = "OK"

            step_timeline.append(
                {
                    "step_id": step.step_id,
                    "intent": step.intent,
                    "action": step.action,
                    "selector": used_selector,
                    "status": timeline_status,
                    "detail": detail,
                    "latency_ms": step_latency_ms,
                }
            )

            ev = ExecutionTraceEvent(
                run_id=run_id,
                role="runner",
                tier=ExecutionTier.TIER1_COMPILED,
                step_index=idx,
                token_used=0,
                latency_ms=step_latency_ms,
                status="OK",
                screenshot_b64=shot_b64,
                evidence={
                    "intent": step.intent,
                    "action": step.action,
                    "selector": used_selector,
                    "frame_selector": used_frame_sel,
                    "before_sha256": before_sha,
                    "after_sha256": after_sha,
                    **({"filled_ref": secret_handle.placeholder} if step.action == "fill_secret" and secret_handle else {}),
                },
            )
            trace.append(ev)
            self._emit(ev)

        return {
            "status": "UNVERIFIED" if uncertain else "COMPLETED",
            "write_http": write_http,
            "did_submit": did_submit,
            "receipt_before": receipt_before,
            "tier": ExecutionTier.TIER1_COMPILED.value,
            "skill_version": skill.version,
            "token_used": 0,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "receipt_text": receipt_text,
            "screenshots_sha256": screenshots_sha256,
            "trace_count": len(trace),
            "field_readbacks": field_readbacks,
            "step_timeline": step_timeline,
        }

    async def _wait_post_submit_outcome(
        self,
        page: Page,
        run_id: str,
        skill: CompiledSkillSpec,
        has_confirm_step: bool,
        *,
        expected_ticket: str = "",
    ) -> str:
        if skill.skill_id not in {"dolibarr-erp-sync", "legacy-expense-portal"}:
            settle_deadline = time.perf_counter() + 1.5
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=1500)
            except PlaywrightError as _exc:
                logger.debug("Post-submit domcontentloaded settle skipped: %s", _exc)
            rem_ms = int((settle_deadline - time.perf_counter()) * 1000)
            if rem_ms > 50:
                try:
                    await page.wait_for_load_state("networkidle", timeout=rem_ms)
                except PlaywrightError as _exc:
                    logger.debug("Post-submit networkidle settle skipped: %s", _exc)
            for frame in page.frames:
                try:
                    twin_ok = frame.locator("#twin-submit-receipt.show, #submit-receipt.show")
                    if await twin_ok.count() > 0 and await twin_ok.first.is_visible():
                        return (await twin_ok.first.inner_text()).strip()
                except PlaywrightError:
                    continue
            return ""

        deadline = time.perf_counter() + 6.5
        last_step_id = skill.steps[-1].step_id if skill.steps else 11
        while time.perf_counter() < deadline:
            if skill.skill_id == "dolibarr-erp-sync" and isinstance(self.submission, DolibarrSubmission) and self.check_write.blocked:
                raise PermissionError("The browser did not honor the approved ERP submission")
            if "socid=" in page.url:
                try:
                    await page.wait_for_load_state("load", timeout=2500)
                except PlaywrightError as _exc:
                    logger.debug("Ignored non-fatal exception: %s", _exc)
                try:
                    await page.locator("#id-right, div.fiche, .arearef, #id-left").first.wait_for(
                        state="visible", timeout=2000
                    )
                except PlaywrightError as _exc:
                    logger.debug("Ignored non-fatal exception: %s", _exc)
                await page.wait_for_timeout(150)
                return f"POSTED:{page.url}"

            for frame in page.frames:
                try:
                    if not has_confirm_step:
                        dlg = frame.locator("#double-confirm-dialog")
                        if await dlg.count() > 0 and await dlg.first.is_visible():
                            raise LocatorNotFoundError(
                                "Unexpected F06 double-confirm dialog blocking submission",
                                {"fault": "F06", "failed_step": last_step_id},
                            )
                    if skill.skill_id == "legacy-expense-portal":
                        receipt = frame.locator('#expense-receipt[data-ticket-no][data-status="POSTED"]').first
                        if await receipt.is_visible():
                            ticket = (await receipt.get_attribute("data-ticket-no", timeout=500) or "").strip()
                            if ticket and (not expected_ticket or ticket == expected_ticket):
                                return (await receipt.inner_text(timeout=500)).strip() or ticket
                    err_box = frame.locator("#chaos-http-error, .jnotify-error, div.error")
                    if await err_box.count() > 0 and await err_box.first.is_visible():
                        msg = (await err_box.first.inner_text()).strip()
                        if "403" in msg or "F10" in msg:
                            raise HighRiskApprovalRequiredError(
                                f"F10 captcha verification blocked submit: {msg}",
                                interrupt_id=f"CAPTCHA-{run_id}",
                                details={"fault": "F10", "failed_step": last_step_id},
                            )
                        raise LocatorNotFoundError(f"Dolibarr submission rejected: {msg}", {"failed_step": last_step_id})

                    twin_ok = frame.locator("#twin-submit-receipt.show, #submit-receipt.show")
                    if await twin_ok.count() > 0 and await twin_ok.first.is_visible():
                        return (await twin_ok.first.inner_text()).strip()
                    if "socid=" in (frame.url or ""):
                        return f"POSTED:{frame.url}"
                except (HighRiskApprovalRequiredError, LocatorNotFoundError):
                    raise
                except PlaywrightError:
                    continue
            await page.wait_for_timeout(100)
        return ""
