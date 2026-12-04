"""面向真实外部浏览器 Agent（如 browser-use）的 HTTP 混沌反向代理（与 PlaywrightChaosInterceptor 共享同一套故障规则）。"""
from __future__ import annotations

import contextlib
import re
import socket
import threading
import time
from typing import Dict, Iterable, Iterator, Optional, Tuple
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response

from apps.chaos_proxy.fault_catalog import FaultId
from apps.chaos_proxy.playwright_interceptor import build_playwright_chaos_js
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import DOLIBARR_ERP_URL, DOLIBARR_TREASURY_URL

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

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"])
    async def _proxy(request: Request, full_path: str = "") -> Response:
        path = request.url.path or "/"
        query = request.url.query
        method = request.method.upper()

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

        dom_faults = active_faults.intersection({FaultId.F01, FaultId.F02, FaultId.F05, FaultId.F08})
        if (
            dom_faults
            and "text/html" in content_type.lower()
            and not path.endswith("/index.php")
            and upstream_resp.status_code == 200
        ):
            html_text = upstream_resp.text
            html_text = _inject_chaos_script(html_text, dom_faults)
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
