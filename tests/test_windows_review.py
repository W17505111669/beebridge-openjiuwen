"""Verify both observation modes, consent consumption and stale-image rejection."""
import base64
import io

import httpx
import json
import pytest
from PIL import Image
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.ops_console.backend.vision_broker import MODEL, OFFICIAL, VisionBroker
from apps.ops_console.backend.routers.windows_vision import review_router
from tests.test_nocode import Case


def blank():
    f=io.BytesIO()
    Image.new("RGB",(640,360),"white").save(f,"PNG")
    return f.getvalue()


def test_a_snapshot_tied_to_untouched_teaching_revision(tmp_path):
    case=Case(tmp_path)
    s=case.s
    s.driver.capture_blank=lambda **kwargs:blank()
    s.driver.observation_target=lambda:(81,105,(4,5,644,365))
    old=s.rev
    assert case.cmd("vision_frame",confirmed=True)["image"]
    assert s.rev==old and not s.driver.events
    with pytest.raises(ValueError):
        case.cmd("vision_frame",confirmed=False)
    with pytest.raises(ValueError):
        case.cmd("vision_frame",confirmed=True,rev="old")
    assert not s.driver.events
    case.ready()
    with pytest.raises(ValueError):
        case.cmd("vision_frame",confirmed=True)


@pytest.fixture
def service(monkeypatch):
    import apps.ops_console.backend.vision_broker as vb
    monkeypatch.setenv("BEEBRIDGE_LOCAL_ONLY","false")
    monkeypatch.setattr(vb,"_first_side",lambda:"right")
    monkeypatch.setattr(vb,"_code",lambda:"123456")
    calls=[]
    def provider(request):
        calls.append(request.url)
        if len(calls)<3:
            out={"code":"123456","save":"right" if len(calls)==1 else "left"}
        else:
            out={"fields":[dict(label="City",role="input",box=[100,200,300,300],required=True)]}
        return httpx.Response(200,json={"model":MODEL,"choices":[{"finish_reason":"stop","message":{"content":json.dumps(out)}}]})
    frames=[]
    async def capture(target):
        frames.append(target)
        return {"image":base64.b64encode(blank()).decode(), "identity":"new" if len(frames)==4 else "same",
                "controls":[], "pid":81,"hwnd":105,"bounds":[4,5,644,365]}
    app=FastAPI()
    async def auth():
        return "operator"
    app.include_router(review_router(auth, lambda:True, capture,
        make=lambda:VisionBroker(transport=httpx.MockTransport(provider))))
    with TestClient(app,base_url="http://127.0.0.1:8100",headers={"origin":"http://127.0.0.1:8100"},
                    client=("127.0.0.1",5555)) as client:
        yield client,calls,frames


URL="/api/windows-vision"
KEY="test-only-do-not-log"
PROBE=dict(confirmed=True,model=MODEL,base_url=OFFICIAL,api_key=KEY)
TARGET={"mode":"A","app":"a"*64,"rev":"r1"}


def test_operator_session_bound_on_probe_and_close(service):
    client,calls,frames=service
    sid="f"*64
    assert client.post(URL+"/probe",json=dict(PROBE,session="bad")).status_code==422
    assert client.post(URL+"/probe",json=dict(PROBE,session=sid)).json()["session"]==sid
    assert client.post(URL+"/close",json={"session":sid}).status_code==200
    assert client.post(URL+"/preview",json=dict(session=sid,target=TARGET,confirmed=True)).status_code==409
    assert not frames and len(calls)==2


def test_close_that_arrives_before_probe_blocks_late_transmission(service):
    client,calls,_=service
    sid="e"*64
    client.post(URL+"/close",json={"session":sid}).raise_for_status()
    assert client.post(URL+"/probe",json=dict(PROBE,session=sid)).status_code==409
    assert not calls


def test_no_late_success_when_probe_closed_during_first_call(monkeypatch):
    import concurrent.futures
    import threading
    import apps.ops_console.backend.vision_broker as vb
    monkeypatch.setenv("BEEBRIDGE_LOCAL_ONLY","false")
    monkeypatch.setattr(vb,"_code",lambda:"123456")
    monkeypatch.setattr(vb,"_first_side",lambda:"right")
    started,release=threading.Event(),threading.Event()
    calls=[]
    async def provider(req):
        import asyncio
        calls.append(req.url)
        started.set()
        await asyncio.to_thread(release.wait,3)
        return httpx.Response(200,json={"model":MODEL,"choices":[{"finish_reason":"stop","message":{
            "content":json.dumps({"code":"123456","save":"right"})}}]})
    async def auth():
        pass
    app=FastAPI()
    app.include_router(review_router(auth,lambda:True,None,
        make=lambda:VisionBroker(transport=httpx.MockTransport(provider))))
    with TestClient(app,base_url="http://127.0.0.1:8100",headers={"origin":"http://127.0.0.1:8100"},
                    client=("127.0.0.1",5555)) as client, concurrent.futures.ThreadPoolExecutor(1) as pool:
        pending=pool.submit(client.post,URL+"/probe",json=dict(PROBE,session="f"*64))
        try:
            assert started.wait(2)
            assert client.post(URL+"/close",json={"session":"f"*64}).status_code==200
        finally:
            release.set()
        assert pending.result().json()["detail"]["error_code"]=="STALE"
        assert len(calls)==1


def test_rejects_offline_untrusted_and_extra_fields_before_capture(service,monkeypatch):
    client,calls,frames=service
    for bad in [dict(PROBE,command="click"),dict(PROBE,confirmed=False),dict(PROBE,api_key=19)]:
        response=client.post(URL+"/probe",json=bad)
        assert response.status_code>=400 and KEY not in response.text
    assert client.post(URL+"/probe",json=PROBE,headers={"origin":"https://evil.invalid"}).status_code==403
    monkeypatch.setenv("BEEBRIDGE_LOCAL_ONLY","true")
    assert client.post(URL+"/probe",json=PROBE).status_code==403
    assert not calls and not frames


def test_preview_and_explicit_send_are_separate_and_frame_is_rechecked(service):
    client,calls,frames=service
    r=client.post(URL+"/probe",json=PROBE)
    assert r.status_code==200 and r.json()["verified"] and KEY not in r.text
    session=r.json()["session"]
    base=dict(session=session,confirmed=True,target=TARGET)
    assert client.post(URL+"/preview",json=dict(base, image="ATTACKER")).status_code==422
    assert client.post(URL+"/preview",json=dict(base,confirmed=False)).status_code==422
    assert not frames
    r=client.post(URL+"/preview",json=base)
    assert r.status_code==200 and len(calls)==2 and len(frames)==1
    assert r.json()["anchors"]==0 and r.json()["frame_kind"]=="masked"
    operation=dict(**base,token=r.json()["token"])
    assert client.post(URL+"/analyze",json=dict(operation,confirmed=False)).status_code==422
    assert len(calls)==2
    ok=client.post(URL+"/analyze",json=operation)
    assert ok.status_code==200 and ok.json()["fields"][0]["state"]=="visual"
    assert len(calls)==3 and len(frames)==3
    assert client.post(URL+"/analyze",json=operation).status_code==409
    assert len(calls)==3
    assert client.post(URL+"/close",json={"session":session}).status_code==200
    assert client.post(URL+"/preview",json=base).status_code==409


def test_stale_snapshot_never_sent(service):
    client,calls,frames=service
    session=client.post(URL+"/probe",json=PROBE).json()["session"]
    data=dict(session=session,confirmed=True,target=TARGET)
    token=client.post(URL+"/preview",json=data).json()["token"]
    frames.extend([{},{}])
    stale=client.post(URL+"/analyze",json=dict(data,token=token))
    assert stale.status_code==409 and len(calls)==2
