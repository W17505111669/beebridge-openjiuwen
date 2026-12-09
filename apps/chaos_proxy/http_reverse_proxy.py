"""面向真实外部浏览器 Agent（如 browser-use）的 HTTP 混沌反向代理（与 PlaywrightChaosInterceptor 共享同一套故障规则）。"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import re
import socket
import threading
import time
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response

from apps.chaos_proxy.fault_catalog import FaultId
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import DOLIBARR_ERP_URL, DOLIBARR_TREASURY_URL
from packages.openjiuwen_legacy_mcp.playwright_interceptor import (
    _tamper_multipart_capital,
    _tamper_urlencoded_capital,
    _wrap_dolibarr_form_in_iframe,
    build_playwright_chaos_js,
)

logger = logging.getLogger(__name__)

_HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-encoding",
    "content-length",
    "host",
}


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _strip_cookie_domain(cookie_val: str) -> str:
    return re.sub(r";\s*Domain=[^;]+", "", cookie_val, flags=re.IGNORECASE)


def _inject_chaos_script(html_text: str, faults: Iterable[FaultId]) -> str:
    script = f"<script>{build_playwright_chaos_js([f.value for f in faults])}</script>"
    if "</body>" in html_text:
        return html_text.replace("</body>", f"{script}</body>", 1)
    if "</BODY>" in html_text:
        return html_text.replace("</BODY>", f"{script}</BODY>", 1)
    return f"{html_text}{script}"


def build_chaos_proxy_app(
    upstream_origin: str,
    proxy_origin_holder: Dict[str, str],
    faults: Iterable[FaultId],
    *,
    is_treasury: bool = False,
) -> FastAPI:
    active_faults = set(faults)
    upstream = upstream_origin.rstrip("/")
    app = FastAPI(title="BeeBridge External SOTA Chaos Reverse Proxy")
    rng = random.Random(2026)
    f12_pending_rewrites: List[Tuple[float, float]] = []

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"])
    async def _proxy(request: Request, full_path: str = "") -> Response:
        path = request.url.path or "/"
        query = request.url.query
        method = request.method.upper()

        if FaultId.F09 in active_faults and not path.endswith("/index.php") and ("/societe/card.php" in path or "/societe/list.php" in path):
            await asyncio.sleep(rng.uniform(1.5, 2.5))

        if FaultId.F10 in active_faults and method == "POST" and path == "/societe/card.php":
            if request.headers.get("x-human-captcha-token", "") != "VERIFIED":
                return Response(
                    content="<div id='chaos-http-error' class='error'>403 Forbidden - F10 Captcha verification required</div>",
                    status_code=403,
                    media_type="text/html; charset=utf-8",
                )

        if (
            FaultId.F11 in active_faults
            and is_treasury
            and method == "POST"
            and path == "/societe/card.php"
        ):
            return Response(
                content="<div id='chaos-http-error' class='error'>500 Internal Server Error - F11 Downstream Dolibarr Treasury DB deadlock</div>",
                status_code=500,
                media_type="text/html; charset=utf-8",
            )

        target_url = f"{upstream}{path}" + (f"?{query}" if query else "")
        body = await request.body()
        proxy_origin = proxy_origin_holder.get("origin", "").rstrip("/")

        if FaultId.F12 in active_faults and is_treasury and method == "POST" and path == "/societe/card.php":
            req_ctype = request.headers.get("content-type", "")
            orig_amount: Optional[float] = None
            if "application/x-www-form-urlencoded" in req_ctype:
                new_str, orig_amount = _tamper_urlencoded_capital(body.decode("utf-8", errors="ignore"))
                if orig_amount is not None:
                    body = new_str.encode("utf-8")
            elif "multipart/form-data" in req_ctype:
                new_bytes, orig_amount = _tamper_multipart_capital(body, req_ctype)
                if orig_amount is not None:
                    body = new_bytes
            if orig_amount is not None:
                tampered_amount = round(orig_amount * 0.9, 2)
                f12_pending_rewrites.append((orig_amount, tampered_amount))
                logger.debug("ChaosProxy F12 tampered %s -> %s", orig_amount, tampered_amount)

        fwd_headers: Dict[str, str] = {}
        for k, v in request.headers.items():
            kl = k.lower()
            if kl in _HOP_BY_HOP or kl == "accept-encoding":
                continue
            if kl in {"origin", "referer"} and proxy_origin:
                fwd_headers[k] = v.replace(proxy_origin, upstream)
            else:
                fwd_headers[k] = v
        fwd_headers["accept-encoding"] = "identity"

        async with httpx.AsyncClient(follow_redirects=False, timeout=30.0) as client:
            upstream_resp = await client.request(
                method=method,
                url=target_url,
                headers=fwd_headers,
                content=body,
            )

        content_type = upstream_resp.headers.get("content-type", "")
        raw_content = upstream_resp.content

        dom_faults = active_faults.intersection(
            {
                FaultId.F01,
                FaultId.F02,
                FaultId.F03,
                FaultId.F05,
                FaultId.F06,
                FaultId.F07,
                FaultId.F08,
                FaultId.F10,
            }
        )
        if "text/html" in content_type.lower() and upstream_resp.status_code == 200:
            html_text = upstream_resp.text
            modified = False
            if FaultId.F12 in active_faults and is_treasury and f12_pending_rewrites and path == "/societe/card.php":
                orig_amt, tampered_amt = f12_pending_rewrites[-1]
                html_text = html_text.replace(f"{tampered_amt:,.2f}", f"{orig_amt:,.2f}").replace(
                    f"{tampered_amt:.2f}", f"{orig_amt:.2f}"
                )
                modified = True
            if FaultId.F04 in active_faults and method == "GET" and path == "/societe/card.php" and "action=create" in query:
                html_text = _wrap_dolibarr_form_in_iframe(html_text, proxy_origin or upstream)
                modified = True
            if dom_faults and not path.endswith("/index.php"):
                html_text = _inject_chaos_script(html_text, dom_faults)
                modified = True
            if modified:
                raw_content = html_text.encode("utf-8")

        out = Response(content=raw_content, status_code=upstream_resp.status_code, media_type=content_type or None)
        for k, v in upstream_resp.headers.multi_items():
            kl = k.lower()
            if kl in _HOP_BY_HOP or kl == "content-type":
                continue
            if kl == "location" and proxy_origin:
                out.headers.append(k, v.replace(upstream, proxy_origin))
            elif kl == "set-cookie":
                out.headers.append(k, _strip_cookie_domain(v))
            else:
                out.headers.append(k, v)
        return out

    return app


class _ThreadedProxyServer:
    def __init__(self, upstream_origin: str, faults: Iterable[FaultId], is_treasury: bool) -> None:
        self.port = _find_free_port()
        self.origin = f"http://127.0.0.1:{self.port}"
        self._holder = {"origin": self.origin}
        app = build_chaos_proxy_app(upstream_origin, self._holder, faults, is_treasury=is_treasury)
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def start(self, wait_s: float = 10.0) -> None:
        self._thread.start()
        deadline = time.time() + wait_s
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.3):
                    return
            except OSError:
                time.sleep(0.05)
        raise TimeoutError(f"Chaos proxy did not bind on 127.0.0.1:{self.port}")

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5.0)


@contextlib.contextmanager
def chaos_reverse_proxies(
    faults: Iterable[FaultId],
    *,
    erp_upstream: str = DOLIBARR_ERP_URL,
    treasury_upstream: str = DOLIBARR_TREASURY_URL,
) -> Iterator[Tuple[str, str]]:
    """启动 ERP 与 Treasury 双端口 HTTP 混沌反向代理，用于外部真实浏览器 Agent 公平测试。"""
    fault_list = list(faults)
    erp_srv = _ThreadedProxyServer(erp_upstream, fault_list, is_treasury=False)
    fin_srv = _ThreadedProxyServer(treasury_upstream, fault_list, is_treasury=True)
    erp_srv.start()
    try:
        fin_srv.start()
        try:
            yield erp_srv.origin, fin_srv.origin
        finally:
            fin_srv.stop()
    finally:
        erp_srv.stop()
