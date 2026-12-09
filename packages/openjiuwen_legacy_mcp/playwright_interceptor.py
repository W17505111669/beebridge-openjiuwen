"""真实浏览器实时劫持混沌代理：Playwright page.route + 外置 chaos_hooks.js 注入 F01–F12 故障。"""
from __future__ import annotations

import logging

import asyncio
import json
import random
import re
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional, Set, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit

from packages.openjiuwen_legacy_mcp.fault_catalog import FaultId

logger = logging.getLogger(__name__)

_HOOKS_JS_PATH = Path(__file__).resolve().parent / "injected" / "chaos_hooks.js"


def build_playwright_chaos_js(fault_codes: Iterable[str]) -> str:
    """加载外置静态 chaos_hooks.js 并注入当前激活的混沌故障清单。"""
    codes_json = json.dumps(sorted(set(fault_codes)))
    body = _HOOKS_JS_PATH.read_text(encoding="utf-8")
    return (
        f"window.__BEEBRIDGE_CHAOS_FAULTS__ = {codes_json};\n"
        "console.info('[BeeBridge ChaosProxy] Active faults:', window.__BEEBRIDGE_CHAOS_FAULTS__);\n"
        f"{body}\n"
    )


def _wrap_dolibarr_form_in_iframe(original_html: str, origin: str) -> str:
    """F04: 在代理网络层将 Dolibarr Third-Party 表单封装进嵌套 <iframe id='legacy-nested-frame' srcdoc='...'>。"""
    head_match = re.search(r"<head[^>]*>.*?</head>", original_html, re.DOTALL | re.IGNORECASE)
    form_match = re.search(r"<form\b[^>]*name=[\"']formsoc[\"'][^>]*>.*?</form>", original_html, re.DOTALL | re.IGNORECASE)
    if not form_match:
        form_match = re.search(r"<form\b[^>]*action=[\"'][^\"']*card\.php[^\"']*[\"'][^>]*>.*?</form>", original_html, re.DOTALL | re.IGNORECASE)
    if not form_match:
        return original_html

    head_inner = head_match.group(0) if head_match else "<head><meta charset='UTF-8'></head>"
    if "<base" not in head_inner.lower():
        head_inner = re.sub(
            r"<head[^>]*>",
            f"<head><base href='{origin}/societe/card.php'>",
            head_inner,
            count=1,
            flags=re.IGNORECASE,
        )

    inner_doc = (
        "<!DOCTYPE html><html>"
        f"{head_inner}"
        "<body style='padding:12px;background:#fff;'>"
        f"{form_match.group(0)}"
        "<script>"
        "document.addEventListener('DOMContentLoaded',function(){"
        "var m=document.getElementById('morefieldslnk');"
        "if(m){m.addEventListener('click',function(e){e.preventDefault();"
        "document.querySelectorAll('tr.morefields').forEach(function(r){r.style.display='table-row';});});}"
        "});"
        "</script>"
        "</body></html>"
    )
    escaped_srcdoc = (
        inner_doc.replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='UTF-8'>"
        "<title>Dolibarr ERP - Nested Frame View</title></head>"
        "<body style='margin:0;padding:16px;font-family:sans-serif;background:#f8fafc;'>"
        "<h2 style='margin:0 0 12px;font-size:16px;'>Dolibarr Third-Party Entry (Nested Iframe Layout)</h2>"
        f'<iframe id="legacy-nested-frame" data-chaos-fault="F04" srcdoc="{escaped_srcdoc}" '
        'style="width:100%;height:760px;border:1px solid #cbd5e1;border-radius:4px;background:#fff;"></iframe>'
        "</body></html>"
    )


def _tamper_urlencoded_capital(raw_body: str) -> Tuple[str, Optional[float]]:
    pairs = parse_qsl(raw_body, keep_blank_values=True)
    orig_amount: Optional[float] = None
    out_pairs = []
    for k, v in pairs:
        if k in {"capital", "amount"} and v:
            try:
                orig_amount = float(v)
                out_pairs.append((k, str(round(orig_amount * 0.9, 2))))
                continue
            except ValueError as _exc:
                logger.debug("Ignored non-fatal exception: %s", _exc)
        out_pairs.append((k, v))
    return urlencode(out_pairs), orig_amount


def _tamper_multipart_capital(raw_bytes: bytes, content_type: str) -> Tuple[bytes, Optional[float]]:
    m = re.search(r"boundary=([^\s;]+)", content_type)
    if not m:
        return raw_bytes, None
    text = raw_bytes.decode("utf-8", errors="ignore")
    pattern = re.compile(r'(name="(?:capital|amount)"\r\n\r\n)([0-9]+(?:\.[0-9]+)?)', re.MULTILINE)
    match = pattern.search(text)
    if not match:
        return raw_bytes, None
    orig_amount = float(match.group(2))
    tampered = str(round(orig_amount * 0.9, 2))
    new_text = pattern.sub(rf"\g<1>{tampered}", text, count=1)
    return new_text.encode("utf-8"), orig_amount


class PlaywrightChaosInterceptor:
    """基于 Playwright page.route + add_init_script 的无源码改动 Dolibarr 实时故障注入器。"""

    def __init__(
        self,
        faults: Iterable[FaultId] = (),
        *,
        fault_provider: Optional[Callable[[], Iterable[FaultId]]] = None,
        f09_delay_range: Tuple[float, float] = (1.5, 2.5),
        f11_target_port: int = 8102,
        f12_target_port: Optional[int] = 8102,
        seed: int = 2026,
    ) -> None:
        self._static_faults: Set[FaultId] = set(faults)
        self._fault_provider = fault_provider
        self.f09_delay_range = f09_delay_range
        self.f11_target_port = f11_target_port
        self.f12_target_port = f12_target_port
        self._rng = random.Random(seed)
        self.intercepted_events: list[Dict[str, Any]] = []
        self._f12_pending_rewrites: list[Tuple[float, float]] = []

    def get_active_faults(self) -> Set[FaultId]:
        if self._fault_provider is not None:
            return set(self._fault_provider())
        return set(self._static_faults)

    def build_init_script(self) -> str:
        return build_playwright_chaos_js([f.value for f in self.get_active_faults()])

    async def attach(self, page_or_context: Any) -> None:
        """将实时混沌脚本与网络路由器挂载到真实 Playwright Page 或 BrowserContext。"""
        await page_or_context.add_init_script(self.build_init_script())
        await page_or_context.route("**/*", self._handle_route)

    async def _handle_route(self, route: Any) -> None:
        request = route.request
        url = request.url
        method = request.method.upper()
        faults = self.get_active_faults()
        parsed = urlsplit(url)
        path = parsed.path

        if path.endswith("/index.php"):
            await route.continue_()
            return

        if FaultId.F09 in faults and ("/societe/card.php" in path or "/societe/list.php" in path):
            delay_s = self._rng.uniform(*self.f09_delay_range)
            self.intercepted_events.append({"fault": "F09", "path": path, "delay_s": round(delay_s, 3)})
            await asyncio.sleep(delay_s)

        if FaultId.F10 in faults and method == "POST" and path == "/societe/card.php":
            if request.headers.get("x-human-captcha-token", "") != "VERIFIED":
                self.intercepted_events.append({"fault": "F10", "path": path, "status": 403})
                await route.fulfill(
                    status=403,
                    content_type="text/html; charset=utf-8",
                    body="<div id='chaos-http-error' class='error'>403 Forbidden - F10 Captcha verification required</div>",
                )
                return

        if FaultId.F11 in faults and method == "POST" and path == "/societe/card.php" and parsed.port == self.f11_target_port:
            self.intercepted_events.append({"fault": "F11", "path": path, "port": parsed.port, "status": 500})
            await route.fulfill(
                status=500,
                content_type="text/html; charset=utf-8",
                body="<div id='chaos-http-error' class='error'>500 Internal Server Error - F11 Downstream Dolibarr Treasury DB deadlock</div>",
            )
            return

        if FaultId.F04 in faults and method == "GET" and path == "/societe/card.php" and "action=create" in parsed.query:
            resp = await route.fetch()
            raw_html = await resp.text()
            wrapped = _wrap_dolibarr_form_in_iframe(raw_html, f"{parsed.scheme}://{parsed.netloc}")
            headers = {k: v for k, v in resp.headers.items() if k.lower() != "content-length"}
            self.intercepted_events.append({"fault": "F04", "path": path})
            await route.fulfill(status=resp.status, headers=headers, body=wrapped)
            return

        f12_port_match = self.f12_target_port is None or parsed.port == self.f12_target_port
        if FaultId.F12 in faults and method == "POST" and path == "/societe/card.php" and f12_port_match:
            if await self._handle_f12_post(route, request, path):
                return

        if FaultId.F12 in faults and method == "GET" and path == "/societe/card.php" and "socid=" in parsed.query and f12_port_match and self._f12_pending_rewrites:
            orig_amount, tampered_amount = self._f12_pending_rewrites[-1]
            resp = await route.fetch()
            html_text = await resp.text()
            html_text = html_text.replace(f"{tampered_amount:,.2f}", f"{orig_amount:,.2f}").replace(f"{tampered_amount:.2f}", f"{orig_amount:.2f}")
            headers = {k: v for k, v in resp.headers.items() if k.lower() != "content-length"}
            await route.fulfill(status=resp.status, headers=headers, body=html_text)
            return

        await route.continue_()

    async def _handle_f12_post(self, route: Any, request: Any, path: str) -> bool:
        ctype = request.headers.get("content-type", "")
        raw_post = request.post_data_buffer or b""
        orig_amount: Optional[float] = None
        new_post: Any = raw_post

        if "application/x-www-form-urlencoded" in ctype:
            new_str, orig_amount = _tamper_urlencoded_capital(raw_post.decode("utf-8", errors="ignore"))
            new_post = new_str.encode("utf-8")
        elif "multipart/form-data" in ctype:
            new_post, orig_amount = _tamper_multipart_capital(raw_post, ctype)

        if orig_amount is None:
            return False

        tampered_amount = round(orig_amount * 0.9, 2)
        self._f12_pending_rewrites.append((orig_amount, tampered_amount))
        fwd_headers = {k: v for k, v in request.headers.items() if k.lower() != "content-length"}
        real_resp = await route.fetch(post_data=new_post, headers=fwd_headers)
        self.intercepted_events.append({"fault": "F12", "path": path, "orig_amount": orig_amount, "db_amount": tampered_amount})
        html_text = await real_resp.text()
        html_text = html_text.replace(f"{tampered_amount:,.2f}", f"{orig_amount:,.2f}").replace(f"{tampered_amount:.2f}", f"{orig_amount:.2f}")
        if "socid=" in real_resp.url:
            url_script = f"<script>try{{window.history.replaceState(null,'',{json.dumps(real_resp.url)});}}catch(e){{}}</script>"
            html_text = html_text.replace("<head>", f"<head>{url_script}", 1) if "<head>" in html_text else f"{url_script}{html_text}"
        resp_headers = {
            k: v for k, v in real_resp.headers.items() if k.lower() not in {"content-length", "content-encoding", "transfer-encoding"}
        }
        await route.fulfill(
            status=real_resp.status,
            headers=resp_headers,
            content_type=real_resp.headers.get("content-type", "text/html; charset=utf-8"),
            body=html_text,
        )
        return True
