"""Module 2：真实异步 Playwright 执行器（Tier 0 受控协议直连 + Tier 1 编译型 0 Token 浏览器执行）。"""
from __future__ import annotations

import logging

import asyncio
import base64
from contextlib import asynccontextmanager
import hashlib
import io
import os
import sys
import time
import weakref
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Tuple

import httpx
from PIL import Image
from playwright.async_api import Browser, BrowserContext, Error as PlaywrightError, Frame, Page, Playwright
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright

from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault, VaultHandle
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import login_dolibarr_page
from packages.openjiuwen_legacy_mcp.errors import (
    HighRiskApprovalRequiredError,
    LocatorNotFoundError,
)
from packages.openjiuwen_legacy_mcp.fingerprint import (
    extract_candidates_from_page,
    score_and_disambiguate,
)
from packages.openjiuwen_legacy_mcp.metrics import set_browser_pool_active
from packages.openjiuwen_legacy_mcp.schemas import (
    CompiledSkillSpec,
    ExecutionTier,
    ExecutionTraceEvent,
    SOPStep,
)

logger = logging.getLogger(__name__)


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


@asynccontextmanager
async def managed_playwright_browser(
    *,
    headless: Optional[bool] = None,
    viewport: Optional[Dict[str, int]] = None,
    kind: str = "live",
) -> AsyncIterator[Tuple[Browser, BrowserContext, Page]]:
    """受全局并发信号量约束的零泄漏 Playwright 浏览器上下文，任意异常路径 100% 释放资源。"""
    eff_headless = (os.getenv("PLAYWRIGHT_HEADLESS", "true").lower() != "false") if headless is None else headless
    eff_viewport = viewport or {"width": 1280, "height": 900}
    sem = get_browser_semaphore(kind)
    await sem.acquire()
    counted = False
    pw: Optional[Playwright] = None
    browser: Optional[Browser] = None
    context: Optional[BrowserContext] = None
    page: Optional[Page] = None
    try:
        pw = await async_playwright().start()
        browser = await pw.chromium.launch(headless=eff_headless)
        record_browser_enter(kind)
        counted = True
        context = await browser.new_context(viewport=eff_viewport)
        page = await context.new_page()
        yield browser, context, page
    finally:
        for obj in (page, context, browser):
            if obj is not None:
                try:
                    await obj.close()
                except Exception as _exc:
                    logger.debug("Ignored non-fatal exception: %s", _exc)
        if pw is not None:
            try:
                await pw.stop()
            except Exception as _exc:
                logger.debug("Ignored non-fatal exception: %s", _exc)
        if counted:
            record_browser_exit(kind)
        sem.release()


class BrowserSessionManager:
    """真实 Chromium 异步上下文管理器，支持并发信号量受控、零泄漏清理、混沌挂载与 Dolibarr 自动鉴权。"""

    def __init__(
        self,
        *,
        headless: Optional[bool] = None,
        viewport: Optional[Dict[str, int]] = None,
        interceptor: Any = None,
        dolibarr_login: Optional[Dict[str, Any]] = None,
        browser_kind: str = "live",
    ) -> None:
        if headless is None:
            headless = os.getenv("PLAYWRIGHT_HEADLESS", "true").lower() != "false"
        self.headless = headless
        self.viewport = viewport or {"width": 1280, "height": 900}
        self.interceptor = interceptor
        self.dolibarr_login = dolibarr_login
        self.browser_kind = browser_kind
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
            self._pw = await async_playwright().start()
            self.browser = await self._pw.chromium.launch(headless=self.headless)
            record_browser_enter(self.browser_kind)
            self._counted_active = True
            self.context = await self._browser_new_context()
            self.page = await self.context.new_page()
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
        return await self.browser.new_context(viewport=self.viewport)

    async def __aexit__(self, exc_type, exc, tb) -> None:
        for attr in ("page", "context", "browser"):
            obj = getattr(self, attr, None)
            if obj is not None:
                try:
                    await obj.close()
                except Exception as _exc:
                    logger.debug("Ignored non-fatal exception: %s", _exc)
                setattr(self, attr, None)
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception as _exc:
                logger.debug("Ignored non-fatal exception: %s", _exc)
            self._pw = None
        if self._counted_active:
            record_browser_exit(self.browser_kind)
            self._counted_active = False
        if self._sem_acquired and self._sem is not None:
            self._sem.release()
            self._sem_acquired = False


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
    ) -> None:
        self.vault = vault
        self.on_event = on_event
        self.capture_screenshots = capture_screenshots
        self.include_screenshot_b64 = include_screenshot_b64
        self.action_timeout_ms = action_timeout_ms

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
    async def _screenshot_digest(cls, page: Page, encode_b64: bool = False) -> Tuple[str, Optional[str]]:
        for attempt in range(3):
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=1500)
            except PlaywrightError as _exc:
                logger.debug("Ignored non-fatal exception: %s", _exc)
            try:
                png = await page.screenshot(type="png")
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
                await loc.click(timeout=self.action_timeout_ms)

    async def _exec_click(self, page: Page, step: SOPStep) -> Tuple[str, str, bool]:
        if step.action == "confirm_dialog":
            if "socid=" in page.url or await page.locator("#twin-submit-receipt.show, #submit-receipt.show").count() > 0:
                return step.selector, step.frame_selector, True
        if step.intent == "expand_more_fields" or "morefieldslnk" in step.selector:
            cap_frame = await self._resolve_frame_for_selector(page, "input[name='capital']", step.frame_selector)
            if cap_frame is not None and await cap_frame.locator("input[name='capital']").first.is_visible():
                return "#morefieldslnk", step.frame_selector, False
            frame = await self._resolve_frame_for_selector(page, step.selector or "#morefieldslnk", step.frame_selector)
            if frame is None:
                raise LocatorNotFoundError("Dolibarr #morefieldslnk not found", {"failed_step": step.step_id})
            await frame.locator(step.selector or "#morefieldslnk").first.click(timeout=self.action_timeout_ms)
            if cap_frame is not None:
                await cap_frame.locator("input[name='capital']").first.wait_for(state="visible", timeout=self.action_timeout_ms)
            return step.selector, step.frame_selector, False

        candidates = await extract_candidates_from_page(page)
        used_selector = step.selector
        used_frame_sel = step.frame_selector
        frame: Optional[Frame] = None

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
        await frame.locator(used_selector).first.click(timeout=self.action_timeout_ms)
        did_submit = "submit" in step.intent or step.action == "confirm_dialog"
        return used_selector, used_frame_sel, did_submit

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
        await page.mouse.click(cx, cy)

    async def _dispatch_step(
        self,
        page: Page,
        step: SOPStep,
        payload: Dict[str, Any],
        secret_handle: Optional[VaultHandle],
    ) -> Tuple[str, str, bool]:
        used_selector = step.selector
        used_frame_sel = step.frame_selector
        did_submit = False

        if step.action == "goto":
            await page.goto(step.selector or "", wait_until="domcontentloaded")
            await self._wait_for_page_ready(page)
        elif step.action == "wait":
            await self._exec_wait(page, step)
        elif step.action == "dismiss_modal":
            await self._exec_dismiss_modal(page, step)
        elif step.action == "check":
            frame = await self._resolve_frame_for_selector(page, step.selector, step.frame_selector)
            if frame is None:
                raise LocatorNotFoundError(f"Checkbox not found: {step.selector}", {"failed_step": step.step_id})
            await frame.locator(step.selector).first.check(timeout=self.action_timeout_ms)
        elif step.action in {"fill", "fill_secret"}:
            candidates = await extract_candidates_from_page(page)
            frame, used_selector = await self._resolve_fill_target(page, step, candidates)
            if step.action == "fill":
                await frame.locator(used_selector).first.fill(str(payload.get(step.value_key, "")), timeout=self.action_timeout_ms)
            elif secret_handle is not None:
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
        return used_selector, used_frame_sel, did_submit

    async def execute(
        self,
        run_id: str,
        skill: CompiledSkillSpec,
        page: Page,
        payload: Dict[str, Any],
        secret_handle: Optional[VaultHandle] = None,
        *,
        navigate: bool = True,
    ) -> Dict[str, Any]:
        t0 = time.perf_counter()
        trace: List[ExecutionTraceEvent] = []
        screenshots_sha256: List[str] = []

        if navigate and skill.target_url:
            await page.goto(skill.target_url, wait_until="domcontentloaded")

        await self._wait_for_page_ready(page)
        await self._detect_blocking_gates(page, run_id, skill)

        did_submit = False
        receipt_text = ""
        has_confirm_step = any(s.action == "confirm_dialog" for s in skill.steps)
        for idx, step in enumerate(skill.steps, start=1):
            step_t0 = time.perf_counter()
            before_sha = ""
            if self.capture_screenshots:
                before_sha, _ = await self._screenshot_digest(page, encode_b64=False)
                screenshots_sha256.append(before_sha)

            used_selector = step.selector
            try:
                eff_step = step if (step.action != "goto" or step.selector) else step.model_copy(update={"selector": skill.target_url})
                used_selector, used_frame_sel, step_submitted = await self._dispatch_step(page, eff_step, payload, secret_handle)
                did_submit = did_submit or step_submitted
            except PlaywrightTimeoutError as exc:
                raise LocatorNotFoundError(
                    f"Playwright timeout on step {step.step_id} ({step.action} {used_selector}): {exc}",
                    {"failed_step": step.step_id, "selector": used_selector},
                ) from exc

            if step_submitted and ("submit" in step.intent or step.action in {"click_canvas", "confirm_dialog"}):
                receipt_text = await self._wait_post_submit_outcome(page, run_id, skill, has_confirm_step)

            after_sha, shot_b64 = ("", None)
            if self.capture_screenshots:
                after_sha, shot_b64 = await self._screenshot_digest(page, encode_b64=self.include_screenshot_b64)
                screenshots_sha256.append(after_sha)

            ev = ExecutionTraceEvent(
                run_id=run_id,
                role="runner",
                tier=ExecutionTier.TIER1_COMPILED,
                step_index=idx,
                token_used=0,
                latency_ms=round((time.perf_counter() - step_t0) * 1000, 2),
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

        if did_submit and not receipt_text:
            receipt_text = await self._wait_post_submit_outcome(page, run_id, skill, has_confirm_step)

        return {
            "status": "COMPLETED",
            "tier": ExecutionTier.TIER1_COMPILED.value,
            "skill_version": skill.version,
            "token_used": 0,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "receipt_text": receipt_text,
            "screenshots_sha256": screenshots_sha256,
            "trace_count": len(trace),
        }

    async def _wait_post_submit_outcome(
        self,
        page: Page,
        run_id: str,
        skill: CompiledSkillSpec,
        has_confirm_step: bool,
    ) -> str:
        deadline = time.perf_counter() + 6.5
        last_step_id = skill.steps[-1].step_id if skill.steps else 11
        while time.perf_counter() < deadline:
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
