import threading
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from apps.ops_console.backend.routers import nocode
from tests.test_nocode import Case, A, B


@pytest.fixture
def running(tmp_path):
    c=Case(tmp_path)
    c.ready()
    api=SimpleNamespace(require_console_auth=lambda:None,_is_public_demo_mode=lambda:False,_is_local_desktop_mode=lambda:False)
    with nocode.Owner(lambda:c.s) as owner:
        app=FastAPI()
        app.include_router(nocode.create_router(api,owner))
        with TestClient(app) as client:
            yield c,client


def test_stop_can_overtake_execute_without_authorizing_new_writes(running):
    c,client=running
    plan=c.preview(A,B)
    assert plan["token"]
    url="/api/nocode/command"
    rev=c.s.rev
    for opt in [dict(confirmed=False),dict(rev="old"),dict(key="extra")]:
        assert client.post(url,json={"action":"stop","rev":rev,"confirmed":True,**opt}).status_code>=400
    assert client.post(url,json={"action":"stop","rev":rev,"confirmed":True}).json()=={"stop_requested":True}
    result=client.post(url,json={"action":"execute","rev":rev,"token":plan["token"],"confirmed":True}).json()
    assert [r["status"] for r in result["results"]]==["STOPPED","STOPPED"]
    assert not c.target.events
    assert c.post(A)[0]["verified"]


def test_stop_in_first_lookup_leaves_no_unsent_marker(running):
    c,client=running
    plan=c.preview(A,B)
    original=c.s._lookup
    def before_first_reservation(screen):
        c.s._lookup=original
        c.s.request_stop(c.s.rev)
        return original(screen)
    c.s._lookup=before_first_reservation
    response=c.cmd("execute",token=plan["token"],confirmed=True)
    assert not c.s.marker.exists()
    assert [row["status"] for row in response["results"]]==["STOPPED","STOPPED"]
    assert not c.target.events and c.preview(A)["token"]


def test_rejected_execute_retires_consumed_preview_revision(running):
    c,client=running
    p=c.preview(A)
    old=c.s.rev
    body=dict(rev=old,action="execute",token="expired",confirmed=True)
    assert client.post("/api/nocode/command",json=body).status_code==409
    next_view=client.get("/api/nocode").json()["state"]
    assert next_view["rev"]!=old and next_view["stage"]=="ready"
    assert client.post("/api/nocode/command",json=dict(body,token=p["token"])).status_code==409
    assert not c.target.events and c.preview(A)["token"]


@pytest.mark.parametrize("at_save",[True,False])
def test_stop_passes_busy_owner_without_replay(running,at_save):
    c,client=running
    target=c.target
    original=target.perform
    paused=threading.Event()
    release=threading.Event()
    def step(key,value):
        original(key,value)
        if key==("s" if at_save else "x"):
            paused.set()
            assert release.wait(4)
    target.perform=step
    url="/api/nocode/command"
    token=c.preview(A,B)["token"]
    rev=c.s.rev
    with ThreadPoolExecutor(1) as pool:
        work=pool.submit(client.post,url,json=dict(action="execute",rev=rev,confirmed=True,token=token))
        try:
            assert paused.wait(3)
            stop=client.post(url,json=dict(action="stop",rev=rev,confirmed=True))
            assert stop.status_code==200 and stop.json()=={"stop_requested":True}
        finally:
            release.set()
        result=work.result().json()
    statuses=[r["status"] for r in result["results"]]
    if at_save:
        assert statuses==["VERIFIED","STOPPED"] and target.rows==[["QA-0001","Wuhan"]]
    else:
        assert statuses==["UNVERIFIED","STOPPED"] and not target.rows
        assert target.events==[("new",""),("x","QA-0001")]
    assert client.post(url,json=dict(action="execute",rev=rev,confirmed=True,token=token)).status_code==409
