from types import SimpleNamespace
import pytest
from fastapi import FastAPI, HTTPException, Header
from fastapi.testclient import TestClient
from apps.ops_console.backend.routers.nocode import create_router, Owner
from tests.test_nocode import Case
from io import BytesIO
from openpyxl import Workbook


@pytest.fixture
def site(tmp_path):
    c=Case(tmp_path)
    c.ready()

    def auth(x_api_key: str=Header("")):
        if x_api_key!="guest":
            raise HTTPException(403)
    api=SimpleNamespace(require_console_auth=auth,_is_public_demo_mode=lambda:False,_is_local_desktop_mode=lambda:False)
    with Owner(lambda:c.s) as owner:
        a=FastAPI()
        a.include_router(create_router(api,owner))
        with TestClient(a,headers={"X-API-Key":"guest"}) as client:
            yield client,c


def test_api_reject_mutating_data(site):
    client,c=site
    url="/api/nocode"
    assert client.get(url,headers={"X-API-Key":"invalid"}).status_code==403
    state=client.get(url).json()["state"]
    assert state["stage"]=="ready"
    assert client.post(url+"/command",content='{"action":"scan","action":"reset"}',headers={"Content-Type":"application/json"}).status_code==422
    for body in [dict(action="scan",rev="stale"),dict(action="open",app="../app.exe",confirmed=True),
                 dict(action="record",id="s",confirmed=True),dict(action="scan",rev=state["rev"],script="x")]:
        assert client.post(url+"/command",json=body).status_code in (409,422)
    assert not c.target.events


def test_sheet_and_preview(site):
    client,c=site
    url="/api/nocode"
    state=client.get(url).json()["state"]
    book=Workbook()
    book.active.append(["Code","City"])
    book.active.append(["QA-B","Test"])
    file=BytesIO()
    book.save(file)
    r=client.post(url+"/sheet",data=dict(rev=state["rev"]),files=dict(file=("input.xlsx",file.getvalue())))
    assert r.json()["sheet"]==[["Code","City"],["QA-B","Test"]]
    demo=client.post(url+"/command",json=dict(action="preview",rev=r.json()["state"]["rev"],rows=[{"Code":"QA-A","City":"Test"}])).json()
    assert not demo["preview"]["token"] and not c.target.events
    p=client.post(url+"/command",json=dict(action="preview",rev=demo["state"]["rev"],rows=[{"Code":"QA-B","City":"Test"}])).json()
    assert p["preview"]["token"] and not c.target.events
    body=dict(action="execute",rev=p["state"]["rev"],token=p["preview"]["token"],confirmed=True)
    assert client.post(url+"/command",json=body).json()["results"][0]["verified"]
    assert client.post(url+"/command",json=body).status_code==409
    assert len(c.target.rows)==1
