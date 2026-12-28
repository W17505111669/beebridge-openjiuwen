"""Local browser smoke for the real bundle. The remote model is replaced at HTTP boundary."""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import secrets
import socket
import threading
import time

import httpx
import uvicorn
from playwright.sync_api import sync_playwright


@contextmanager
def serve(site):
    server=uvicorn.Server(uvicorn.Config(site,access_log=False,proxy_headers=False,
                                        log_level="warning",lifespan="off",ws="none"))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[listener]},daemon=True)
        thread.start()
        try:
            deadline=time.monotonic()+12
            while not server.started:
                if time.monotonic()>deadline:
                    raise TimeoutError("Synthetic UI server failed")
                time.sleep(.05)
            yield "http://127.0.0.1:"+str(listener.getsockname()[1])
        finally:
            server.should_exit=True
            thread.join(timeout=10)


def run(app, key, root:Path):
    from scripts import windows_vision_lab as lab
    base=root/"ui"
    base.mkdir()
    site=lab.entry_app(app,"nocode")
    with serve(site) as url, sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,args=["--disable-background-networking",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
        try:
            for lang,width in (("zh",1440),("en",1024)):
                page=browser.new_page(viewport={"width":width,"height":930},service_workers="block")
                page.add_init_script(f"localStorage.setItem('beebridge_lang','{lang}')")
                page.route_web_socket("**/*",lambda _:None)
                page.route("**/*",lambda r:r.continue_() if r.request.url.startswith(url+"/") else r.abort())
                errors=[]
                page.on("pageerror",lambda e: errors.append(type(e).__name__))
                page.set_default_timeout(18000)
                try:
                    page.goto(url+"/start#"+key,wait_until="domcontentloaded")
                    page.get_by_test_id("nc-vision").click()
                    page.locator(".wv-review > button").click()
                    section=page.locator(".wv-body")
                    section.locator('input[type="password"]').fill("synthetic-not-a-credential")
                    def accept():
                        section.locator('input[type="checkbox"]').last.check()
                        section.locator("button.of-primary").click()
                    accept()
                    section.get_by_text("读图验证通过" if lang=="zh" else "Image check passed",exact=False).wait_for()
                    accept()
                    image=section.locator(".wv-image img")
                    image.wait_for()
                    assert image.evaluate("(img)=>img.naturalWidth")>200
                    accept()
                    section.locator(".wv-fields li").first.wait_for()
                    section.screenshot(path=str(base/(lang+".png")),animations="disabled")
                    assert not errors
                    assert not section.locator('input[type="password"]').count()
                    assert page.evaluate("() => ![localStorage,sessionStorage].some(s=>JSON.stringify(s).includes('synthetic-not-a-credential'))")
                    with page.expect_response("**/api/windows-vision/close") as closing:
                        section.get_by_role("button",name="关闭并清除" if lang=="zh" else "Close and clear").click()
                    assert closing.value.ok
                except Exception:
                    page.screenshot(path=str(base/(lang+"-failure.png")))
                    raise
                finally:
                    page.close()
        finally:
            browser.close()


def fake_provider():
    from apps.ops_console.backend import vision_broker as vb
    from unittest.mock import patch
    from contextlib import ExitStack
    stack=ExitStack()
    n=0
    def response(request):
        nonlocal n
        n+=1
        assert request.headers["authorization"]=="Bearer synthetic-not-a-credential"
        assert request.url.host=="api.deepseek.com"
        if n%3:
            content=dict(code="781225",save="left" if n%3==1 else "right")
        else:
            content=dict(fields=[dict(label="Reference",role="input",required=True,box=[247,132,745,170])])
        return httpx.Response(200,json={"model":vb.MODEL,"choices":[{
            "finish_reason":"stop","message":{"content":json.dumps(content)}}],"usage":{"total_tokens":11}})
    original=vb.VisionBroker.__init__
    def init(self,*args,**kwargs):
        original(self,transport=httpx.MockTransport(response))
    stack.enter_context(patch.object(vb,"_code",lambda:"781225"))
    stack.enter_context(patch.object(vb,"_first_side",lambda:"left"))
    stack.enter_context(patch.object(vb.VisionBroker,"__init__",init))
    return stack
