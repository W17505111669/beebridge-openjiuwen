from contextlib import closing
from fastapi.testclient import TestClient
from starlette.responses import Response


def test_process_scoping_is_checked_before_reading_any_title(monkeypatch):
    from types import SimpleNamespace
    from packages.openjiuwen_legacy_mcp.desktop_adapter import Win32DesktopBackend
    import psutil
    be=object.__new__(Win32DesktopBackend)
    be._user32=SimpleNamespace(IsWindowVisible=lambda h:True,
                              EnumWindows=lambda f,_:[f(h,0) for h in (12,14,16)])
    seen=[]
    be._get_text=lambda h:seen.append(h) or "TEACH"
    be._window_rect=lambda h:(0,0,100,100)
    be.window_process_id=lambda h:7 if h==14 else 11
    be.practice_process=(7,42.0)
    monkeypatch.setattr(psutil,"Process",lambda pid:SimpleNamespace(create_time=lambda:42.0))
    assert be.matching_windows("^TEACH$")==[(14,"TEACH",(0,0,100,100))]
    assert seen==[14]
    be.practice_process=(7,43.0)
    assert not be.matching_windows("^TEACH$")
    assert seen==[14]


def test_studio_practice_loopback_endpoints_only():
    from run_studio_practice import restrict
    async def accepted(scope,receive,send):
        return await Response(status_code=204)(scope,receive,send)
    host="127.0.0.1:9234"
    with closing(TestClient(restrict(accepted,host),base_url="http://"+host)) as c:
        assert c.get("/api/plans/demo").status_code==204
        for op in ("start","status","command","draft"):
            url="/api/plans/demo/"+op
            assert c.post(url,json={}).status_code==204
            assert c.post(url,json={},headers={"Origin":"https://other.invalid"}).status_code==403
            assert c.post(url,json={},headers={"Host":"other.invalid"}).status_code==403
            assert c.post(url,data={"foo":1}).status_code==403
        for op in ("desktop/auto-run","desktop/workflow","plans/demo/install","plans/order-preview",
                   "approvals/x/resume","settings","desktop/discover","order-batches/start"):
            assert c.post("/api/"+op,json={}).status_code==403
        assert c.get("/api/desktop/windows").status_code==403
        assert c.post("/api/plans/save",json={"flow":{"target":"demo"}}).status_code==403
        assert c.post("/api/plans/save",json={"flow":{"target":"replay"}}).status_code==204


def test_transfer_controller_cannot_dispatch_via_old_ports():
    from run_studio_practice import restrict
    async def ok(scope,receive,send):
        return await Response(status_code=204)(scope,receive,send)
    host="127.0.0.1:9234"
    with closing(TestClient(restrict(ok,host,transfer=True),base_url="http://"+host)) as c:
        assert c.post("/api/plans/save",json={"flow":{"target":"replay"}}).status_code==403
        assert c.post("/api/plans/save",json={"flow":{"target":"dispatch-lab"}}).status_code==204
        for path in ("plans/run","plans/preview","plans/demo/start","desktop/auto-run","transfers/install","transfers/x/resume"):
            assert c.post("/api/"+path,json={}).status_code==403
        for path in ("preview","run","a"*32+"/resume","a"*32+"/pause","a"*32+"/reconcile"):
            assert c.post("/api/transfers/"+path,json={}).status_code==204
            assert c.post("/api/transfers/"+path,json={},headers={"Origin":"http://elsewhere.invalid"}).status_code==403
        assert c.post("/api/transfers/excel",files={"file":("rows.xlsx",b"x")}).status_code==204
        assert c.get("/api/transfers/"+"b"*32+"/export").status_code==204
