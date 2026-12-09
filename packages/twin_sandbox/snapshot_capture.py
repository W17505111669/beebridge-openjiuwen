"""Module 3：Record-to-Twin 改版熔断实时快照采集器（Playwright 请求/响应 HAR + 内联 CSS + Canvas 位图 + 全量脱敏）。"""
from __future__ import annotations

import logging

import asyncio
import base64
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import parse_qsl

from bs4 import BeautifulSoup

from packages.openjiuwen_legacy_mcp.sanitizer import (
    sanitize_headers,
    sanitize_html,
    sanitize_text,
    verify_no_secret_leak,
)
from packages.openjiuwen_legacy_mcp.schemas import HAREntry, TwinSnapshot
from packages.openjiuwen_legacy_mcp.som_annotator import (
    annotate_page_with_som,
    extract_sanitized_a11y_tree,
)

logger = logging.getLogger(__name__)

_SENSITIVE_BODY_KEYS = {"password", "operator_secret", "secret", "token", "api_key"}

_COLLECT_CSS_JS = """
() => {
  const chunks = [];
  for (const sheet of Array.from(document.styleSheets || [])) {
    try {
      const rules = Array.from(sheet.cssRules || []).map(r => r.cssText);
      if (rules.length) chunks.push(rules.join('\\n'));
    } catch (e) {
      // ignore cross-origin stylesheet restrictions
    }
  }
  return chunks.join('\\n');
}
"""

_COLLECT_CANVAS_BITMAPS_JS = """
() => {
  const out = {};
  const canvases = document.querySelectorAll('canvas');
  let idx = 0;
  for (const c of canvases) {
    idx += 1;
    const sel = c.id ? ('#' + c.id) : ('canvas:nth-of-type(' + idx + ')');
    try {
      out[sel] = c.toDataURL('image/png');
    } catch (e) {}
  }
  return out;
}
"""


def build_accessibility_tree(html: str) -> List[Dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    nodes: List[Dict[str, Any]] = []
    for el in soup.find_all(["h1", "form", "input", "button", "div", "canvas"]):
        role = el.get("role") or el.name
        label = el.get("aria-label") or el.get_text(strip=True)[:60]
        if role in {"h1", "form", "input", "button", "dialog", "canvas"} or el.get("id"):
            nodes.append({"role": role, "id": el.get("id", ""), "name": el.get("name", ""), "label": label})
    return nodes


def _parse_request_body(raw_post: Optional[str]) -> Dict[str, Any]:
    if not raw_post:
        return {}
    raw_str = raw_post.strip()
    if raw_str.startswith("{"):
        try:
            obj = json.loads(raw_str)
            if isinstance(obj, dict):
                return {
                    k: ("***REDACTED***" if str(k).lower() in _SENSITIVE_BODY_KEYS else v)
                    for k, v in obj.items()
                }
        except Exception as _exc:
            logger.debug("Ignored non-fatal exception: %s", _exc)
    pairs = parse_qsl(raw_str, keep_blank_values=False)
    if pairs:
        return {
            k: ("***REDACTED***" if str(k).lower() in _SENSITIVE_BODY_KEYS else v)
            for k, v in pairs
        }
    return {"raw": raw_str[:512]}


class PlaywrightTrafficRecorder:
    """挂载至生产 Playwright Page/Context 的实时网络监听器，采集脱敏 HAR 记录。"""

    def __init__(self) -> None:
        self._entries: List[HAREntry] = []
        self._pending_tasks: List[asyncio.Task[Any]] = []
        self._attached_targets: set[int] = set()

    def attach(self, page_or_context: Any) -> None:
        ident = id(page_or_context)
        if ident in self._attached_targets:
            return
        self._attached_targets.add(ident)
        page_or_context.on("response", self._on_response)

    def _on_response(self, response: Any) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._capture_response(response))
        self._pending_tasks.append(task)

    async def _capture_response(self, response: Any) -> None:
        try:
            req = response.request
            headers = dict(req.headers)
            ctype = (response.headers.get("content-type") or "").lower()
            body_text: Optional[str] = None
            if any(t in ctype for t in ("text/", "json", "javascript", "xml", "html")):
                try:
                    raw = await response.text()
                    body_text = raw[:512_000]
                except Exception:
                    body_text = None
            self._entries.append(
                HAREntry(
                    method=req.method.upper(),
                    url=req.url,
                    status=int(response.status),
                    request_headers=headers,
                    request_body=_parse_request_body(req.post_data),
                    response_body=body_text,
                )
            )
        except Exception as _exc:
            logger.debug("Ignored non-fatal exception: %s", _exc)

    async def flush(self) -> None:
        if not self._pending_tasks:
            return
        pending = list(self._pending_tasks)
        self._pending_tasks.clear()
        await asyncio.gather(*pending, return_exceptions=True)

    def export_sanitized_har(self, registered_secrets: Iterable[str] = ()) -> List[HAREntry]:
        secrets_list = list(registered_secrets)
        clean_har: List[HAREntry] = []
        for entry in self._entries:
            clean_req_body = {
                k: sanitize_text(str(v), registered_secrets=secrets_list)
                for k, v in entry.request_body.items()
            }
            clean_har.append(
                HAREntry(
                    method=entry.method,
                    url=entry.url,
                    status=entry.status,
                    request_headers=sanitize_headers(entry.request_headers, registered_secrets=secrets_list),
                    request_body=clean_req_body,
                    response_body=sanitize_text(str(entry.response_body), registered_secrets=secrets_list)
                    if entry.response_body is not None
                    else None,
                )
            )
        return clean_har


def capture_twin_snapshot(
    snapshot_id: str,
    target_url: str,
    raw_html: str,
    failed_step_id: int,
    error_code: str,
    har_entries: Optional[List[HAREntry]] = None,
    registered_secrets: Iterable[str] = (),
    output_dir: Optional[Path] = None,
    *,
    inline_css: str = "",
    frame_html_map: Optional[Dict[str, str]] = None,
    canvas_bitmaps: Optional[Dict[str, str]] = None,
    accessibility_tree: Optional[List[Dict[str, Any]]] = None,
    som_marks: Optional[List[Dict[str, Any]]] = None,
    som_screenshot_b64: str = "",
    screenshot_b64: str = "",
) -> TwinSnapshot:
    secrets_list = list(registered_secrets)
    clean_html = sanitize_html(raw_html, registered_secrets=secrets_list)
    clean_css = sanitize_text(inline_css, registered_secrets=secrets_list) if inline_css else ""
    clean_frames = {
        k: sanitize_html(v, registered_secrets=secrets_list)
        for k, v in (frame_html_map or {}).items()
    }

    clean_har: List[HAREntry] = []
    for entry in har_entries or []:
        clean_req_body = {
            k: sanitize_text(str(v), registered_secrets=secrets_list) for k, v in entry.request_body.items()
        }
        clean_har.append(
            HAREntry(
                method=entry.method,
                url=entry.url,
                status=entry.status,
                request_headers=sanitize_headers(entry.request_headers, registered_secrets=secrets_list),
                request_body=clean_req_body,
                response_body=sanitize_text(str(entry.response_body), registered_secrets=secrets_list)
                if entry.response_body is not None
                else None,
            )
        )

    a11y = accessibility_tree if accessibility_tree is not None else build_accessibility_tree(clean_html)
    digest = hashlib.sha256(
        json.dumps(
            {
                "html": clean_html,
                "css": clean_css,
                "url": target_url,
                "step": failed_step_id,
                "har_count": len(clean_har),
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()

    snap = TwinSnapshot(
        snapshot_id=snapshot_id,
        target_url=target_url,
        failed_step_id=failed_step_id,
        error_code=error_code,
        sanitized_html=clean_html,
        inline_css=clean_css,
        frame_html_map=clean_frames,
        canvas_bitmaps=dict(canvas_bitmaps or {}),
        screenshot_b64=screenshot_b64,
        som_screenshot_b64=som_screenshot_b64,
        som_marks=list(som_marks or []),
        accessibility_tree=a11y,
        har_entries=clean_har,
        content_sha256=digest,
    )

    serialized = snap.model_dump_json()
    verify_no_secret_leak(serialized, secrets_list)

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / f"{snapshot_id}.json").write_text(serialized, encoding="utf-8")
    return snap


async def capture_live_twin_snapshot(
    page: Any,
    snapshot_id: str,
    failed_step_id: int,
    error_code: str,
    *,
    recorder: Optional[PlaywrightTrafficRecorder] = None,
    registered_secrets: Iterable[str] = (),
    output_dir: Optional[Path] = None,
) -> TwinSnapshot:
    """从熔断瞬间的真实 Playwright 页面导出脱敏 DOM、子 Frame、内联 CSS、Canvas 位图、SoM 与 HAR。"""
    secrets_list = list(registered_secrets)
    if recorder is not None:
        await recorder.flush()

    raw_html = await page.content()
    try:
        inline_css = await page.evaluate(_COLLECT_CSS_JS)
    except Exception:
        inline_css = ""

    frame_html_map: Dict[str, str] = {}
    canvas_bitmaps: Dict[str, str] = {}
    main_frame = page.main_frame

    for f_idx, frame in enumerate(page.frames):
        try:
            bitmaps = await frame.evaluate(_COLLECT_CANVAS_BITMAPS_JS)
            if isinstance(bitmaps, dict):
                canvas_bitmaps.update(bitmaps)
        except Exception as _exc:
            logger.debug("Ignored non-fatal exception: %s", _exc)

        if frame == main_frame:
            continue
        f_sel = f"frame_{f_idx}"
        try:
            el = await frame.frame_element()
            fid = await el.get_attribute("id")
            fname = await el.get_attribute("name")
            if fid:
                f_sel = f"#{fid}"
            elif fname:
                f_sel = f"iframe[name='{fname}']"
            frame_html_map[f_sel] = await frame.content()
        except Exception as _exc:
            logger.debug("Ignored non-fatal exception: %s", _exc)

    try:
        await page.wait_for_load_state("domcontentloaded", timeout=1500)
    except Exception as _exc:
        logger.debug("Ignored non-fatal exception: %s", _exc)
    raw_png = await page.screenshot(type="png")
    screenshot_b64 = base64.b64encode(raw_png).decode("ascii")
    som_png, som_marks = await annotate_page_with_som(page, registered_secrets=secrets_list)
    if len(som_png) <= 4096 and len(raw_png) > 4096:
        await page.wait_for_timeout(200)
        som_png, som_marks = await annotate_page_with_som(page, registered_secrets=secrets_list)
    som_screenshot_b64 = base64.b64encode(som_png).decode("ascii")
    a11y = await extract_sanitized_a11y_tree(page, registered_secrets=secrets_list)
    har_entries = recorder.export_sanitized_har(secrets_list) if recorder is not None else []

    return capture_twin_snapshot(
        snapshot_id=snapshot_id,
        target_url=page.url,
        raw_html=raw_html,
        failed_step_id=failed_step_id,
        error_code=error_code,
        har_entries=har_entries,
        registered_secrets=secrets_list,
        output_dir=output_dir,
        inline_css=inline_css,
        frame_html_map=frame_html_map,
        canvas_bitmaps=canvas_bitmaps,
        accessibility_tree=a11y,
        som_marks=som_marks,
        som_screenshot_b64=som_screenshot_b64,
        screenshot_b64=screenshot_b64,
    )
