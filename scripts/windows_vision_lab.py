"""Explicitly opted-in test host for blank Windows forms, not the offline launcher."""
from __future__ import annotations

import argparse
import asyncio
import hmac
import os
from pathlib import Path
import re
import secrets
import socket
import sys
import threading
import time
import webbrowser

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from apps.ops_console.backend.routers.windows_vision import review_router
from packages.openjiuwen_legacy_mcp.config import is_local_only
from scripts import nocode_console


def _require(ok, status=403):
    if not ok:
        raise HTTPException(status, "Unavailable")


def _authenticate(key):
    async def auth(request: Request):
        value = request.headers.get("x-api-key", "")
        _require(bool(key and value.isascii() and hmac.compare_digest(key, value)), 401)
    return auth


def _base():
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)

    @app.middleware("http")
    async def local(request, call_next):
        if (not request.client or request.client.host != "127.0.0.1" or request.url.hostname != "127.0.0.1"
                or not re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", request.headers.get("host", ""))
                or request.url.query or request.headers.get("sec-fetch-site") == "cross-site"
                or (request.method != "GET" and request.headers.get("origin") != "http://" + request.headers["host"])):
            return Response(status_code=403)
        result = await call_next(request)
        result.headers["Cache-Control"] = "no-store"
        result.headers["Referrer-Policy"] = "no-referrer"
        result.headers["X-Frame-Options"] = "DENY"
        return result
    return app


def isolated_app(origin, worker_key, front_key, *, transport=None, verify=None):
    """Only relay existing offline routes; external model credentials never enter the worker."""
    if not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}", origin):
        raise ValueError("Local worker required")
    if not worker_key or not front_key or worker_key == front_key:
        raise ValueError("Independent console identities required")
    app = _base()
    auth = _authenticate(front_key)

    async def call(method, path, **kwargs):
        if verify is not None:
            await asyncio.to_thread(verify)
        headers = {"X-API-Key":worker_key,"Origin":origin}
        headers.update(kwargs.pop("headers", {}))
        async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False,
                                     timeout=httpx.Timeout(620,connect=5)) as client:
            return await client.request(method,origin+path,headers=headers,**kwargs)

    async def capture(target):
        if target["mode"] != "A":
            raise ValueError("TARGET_CHANGED")
        result = await call("POST", "/api/nocode/command", json={
            "action":"vision_frame","rev":target["rev"],"confirmed":True})
        if result.status_code != 200:
            raise ValueError("FRAME_REFUSED")
        data = result.json()
        if data["app"] != target["app"]:
            raise ValueError("TARGET_CHANGED")
        return data

    app.include_router(review_router(auth, lambda:True, capture))

    @app.api_route("/{route:path}", methods=["GET","POST"])
    async def relay(route:str, request:Request):
        path = "/" + route
        _require(nocode_console.allowed(request.method,path) and path != "/local-session")
        if path.startswith("/api/") and path!="/api/health":
            await auth(request)
        args = {}
        if request.method == "POST":
            size=request.headers.get("content-length","")
            _require(size.isascii() and size.isdigit() and len(size)<9 and 0<int(size)<2400000
                     and "transfer-encoding" not in request.headers)
            body=await request.body()
            _require(len(body)==int(size))
            args=dict(content=body, headers={"Content-Type":request.headers.get("content-type","")})
        try:
            incoming = await call(request.method,path,**args)
        except Exception:
            return Response(status_code=502)
        return Response(incoming.content,status_code=incoming.status_code,
                        headers={"content-type": incoming.headers.get("content-type","text/plain")})
    return app


def installed_app():
    from apps.ops_console.backend import api
    app = _base()
    allowed_posts = {
        "/api/desktop/discover","/api/desktop/profiles/save",
        *("/api/desktop/bindings/"+name for name in ("inspect","save","preview","fill","history","check")),
        *("/api/windows-vision/"+name for name in ("capability","probe","preview","analyze","close")),
    }

    @app.middleware("http")
    async def reviewed_paths(request, call_next):
        path=request.url.path
        if not ((request.method=="POST" and path in allowed_posts) or
                (request.method=="GET" and (nocode_console.allowed("GET",path)
                     or path in {"/api/desktop/windows","/api/tutorial/status"}))):
            return Response(status_code=403)
        return await call_next(request)

    app.mount("/", api.app)
    return app


def entry_app(app, page):
    # Bootstrap a short-lived console credential via a fragment, not a query or a log line.
    entry = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @entry.get("/start")
    async def start():
        return HTMLResponse("""<!doctype html><meta charset=utf-8><script>
        const k=location.hash.slice(1);
        if (/^[0-9a-f]{64}$/.test(k)) {
          sessionStorage.setItem("beebridge_console_api_key",k);
          location.replace("/#""" + page + """");
        }</script>""", headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer"})

    entry.mount("/",app)
    return entry


def _serve(app, key, page):
    entry=entry_app(app,page)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        host=listener.getsockname()
        server=uvicorn.Server(uvicorn.Config(entry,host=host[0],port=host[1],access_log=False,
                   log_level="warning",proxy_headers=False,ws="none",lifespan="off"))
        def open_when_ready():
            while not server.started and not server.should_exit:
                time.sleep(.05)
            if server.started and not server.should_exit:
                webbrowser.open(f"http://127.0.0.1:{host[1]}/start#{key}")
        threading.Thread(target=open_when_ready,daemon=True).start()
        print("BeeBridge | Windows visual review. Synthetic data only. Ctrl+C to close.",flush=True)
        server.run(sockets=[listener])


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("mode",choices=["isolated","installed"])
    args=parser.parse_args()
    if is_local_only() or os.name!="nt":
        parser.error("Windows test session with explicit network authorization required")
    key=secrets.token_hex(32)
    if args.mode=="isolated":
        def visit(origin,worker_key,verify):
            _serve(isolated_app(origin,worker_key,key,verify=verify),key,"nocode")
        nocode_console.launch(review_host=visit)
    else:
        os.environ.update(OPS_CONSOLE_API_KEY=key, OPS_APPROVER_API_KEY=secrets.token_hex(32),
                          BEEBRIDGE_WINDOWS_VISION="1", BEEBRIDGE_LOCAL_NO_AUTH="false", PUBLIC_DEMO_MODE="false")
        _serve(installed_app(),key,"")

if __name__ == "__main__":
    main()
