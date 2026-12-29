"""The host must never relay credentials or any arbitrary destination to a private worker."""
import httpx
from types import SimpleNamespace
import pytest
from fastapi.testclient import TestClient
from scripts import windows_vision_lab as lab


@pytest.fixture
def site():
    seen=[]
    def respond(req):
        seen.append(req)
        return httpx.Response(200,json={"page":"isolation"})
    app=lab.isolated_app("http://127.0.0.1:9002","worker-secret","front-secret",
                         transport=httpx.MockTransport(respond))
    with TestClient(app,base_url="http://127.0.0.1:8100",client=("127.0.0.1",23456),
                    headers={"origin":"http://127.0.0.1:8100","x-api-key":"front-secret"}) as client:
        yield client,seen


def test_relay_is_bounded_to_original_no_code_host(site):
    client,seen=site
    for endpoint in ["/api/settings","/api/approvals","/api/desktop/auto-run","/api/nocode/command/","/api/nocode/command?q=1"]:
        assert client.post(endpoint,json={}).status_code>=400
    assert client.post("/api/nocode/command",json={"action":"scan"},headers={"x-api-key":"wrong"}).status_code==401
    assert client.get("/api/auth/verify",headers={"x-api-key":"wrong"}).status_code==401
    assert client.post("/api/nocode/command",json={},headers={"origin":"https://untrusted.invalid"}).status_code==403
    assert not seen
    assert client.post("/api/nocode/command",json={"action":"scan","rev":"r1"}).status_code==200
    assert len(seen)==1
    assert str(seen[0].url)=="http://127.0.0.1:9002/api/nocode/command"
    assert seen[0].headers["x-api-key"]=="worker-secret"
    assert b"front-secret" not in seen[0].content


def test_relay_keeps_execution_channel_open_through_browser_deadline(site):
    client,seen=site
    client.post("/api/nocode/command",json={"action":"execute","rev":"example","confirmed":True})
    assert seen[-1].extensions["timeout"]["read"]>=600


def test_vlm_and_forwarding_are_separate(site,monkeypatch):
    monkeypatch.setenv("BEEBRIDGE_LOCAL_ONLY","true")
    client,seen=site
    assert client.post("/api/windows-vision/probe",json={"api_key":"example"}).status_code==403
    assert not seen
    assert client.get("/api/nocode", headers={"x-api-key":"wrong"}).status_code==401
    assert not seen


def test_no_relay_to_arbitrary_host():
    with pytest.raises(ValueError):
        lab.isolated_app("https://unapproved.invalid","key","key")


def test_bind_worker_by_listening_socket_not_child_count():
    from scripts.nocode_console import _listening_child
    import psutil
    def process(port):
        return SimpleNamespace(net_connections=lambda kind:[SimpleNamespace(
            status=psutil.CONN_LISTEN,laddr=("127.0.0.1",port))])
    server=process(32145)
    supervisor=SimpleNamespace(children=lambda recursive=False:[process(10),server] if recursive else [process(10)])
    assert _listening_child(supervisor,32145) is server
    with pytest.raises(ValueError):
        _listening_child(supervisor,10_000)
    supervisor.children=lambda recursive=False:[server,process(32145)]
    with pytest.raises(ValueError):
        _listening_child(supervisor,32145)


def test_lab_refuses_all_unreviewed_actions_even_with_authentication(monkeypatch):
    from apps.ops_console.backend import api
    from fastapi import FastAPI
    fake=FastAPI()
    @fake.post("/{path:path}")
    def target(path:str):
        return {"ok":True}
    monkeypatch.setattr(api,"app",fake)
    with TestClient(lab.installed_app(),base_url="http://127.0.0.1:8100",client=("127.0.0.1",32123),
                    headers={"origin":"http://127.0.0.1:8100"}) as client:
        for path in ["desktop/auto-run","desktop/snapshot","desktop/workflow","settings/test-llm","mcp/trigger"]:
            assert client.post("/api/"+path,json={}).status_code==403
        assert client.post("/api/desktop/bindings/preview",json={}).status_code==200
