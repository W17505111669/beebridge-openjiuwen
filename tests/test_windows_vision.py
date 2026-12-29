from types import SimpleNamespace
import json
import pytest

from tests.test_nocode import control
from tests.test_nocode_vision import example as example
from packages.swarm_agents import nocode_vision as v


def test_visual_map_is_readonly_and_transient(example):
    c=example
    out=c.cmd("assist",mode="locate",confirmed=True)
    assert out["assist"]["source"]=="locate" and out["assist"]["image"]
    assert not out["assist"]["suggestions"] and not c.s.driver.events
    assert "image" not in json.dumps(c.s.status())


@pytest.mark.parametrize("bad",["extra","save-first","repeat","foreign","garbage","valid"])
def test_bounded_local_inference_contract(monkeypatch,bad):
    controls=[control("t","Ref",value="PRIVATE"),control("s","Save","button")]
    for i,c in enumerate(controls):
        c["box"]=[.2,.1+.5*i,.2,.12]
    response=[dict(index=0,role="field"),dict(index=1,role="save")]
    if bad=="extra":
        response[0]["command"]="go"
    if bad=="save-first":
        response.reverse()
    if bad=="repeat":
        response.append(response[1])
    if bad=="foreign":
        response[0]["index"]=5
    class Reply:
        def __enter__(self):return self
        def __exit__(self,*args):return False
        def raise_for_status(self):return None
        def iter_bytes(self):
            content=json.dumps(response) if bad!="garbage" else "Use these controls."
            yield json.dumps({"choices":[{"message":{"content":content}}]}).encode()
    class Client(Reply):
        def __init__(self,**kw):
            assert not kw["trust_env"] and not kw["follow_redirects"]
        def stream(self,method,url,json):
            assert method=="POST" and url=="http://127.0.0.1:11434/v1/chat/completions"
            prompt=json["messages"][-1]["content"]
            assert "PRIVATE" not in str(prompt) and "center" in prompt[1]["text"]
            assert prompt[0]["image_url"]["url"]=="data:image/png;base64,safe-image"
            return Reply()
    monkeypatch.setattr(v.httpx,"Client",Client)
    def call():return v.draft(v.local_model("local","safe-image",controls),controls)
    if bad=="valid":
        assert [s["id"] for s in call()]==["t","s"]
    else:
        with pytest.raises(ValueError):
            call()


def test_model_call_metadata_has_no_user_values(monkeypatch,example):
    monkeypatch.setenv("BEEBRIDGE_LOCAL_VISION_MODEL","fixture_model")
    monkeypatch.setattr(v,"local_model",lambda *args:[dict(index=0,label="New entry",role="open")])
    a=example.cmd("assist",mode="model",confirmed=True)["assist"]
    assert a["source"]=="model" and a["model"]=="fixture_model" and a["modelCalled"]
    assert a["elapsedMs"]>=0 and not example.s.driver.events


def test_unreachable_model_does_not_claim_inference(monkeypatch,example):
    monkeypatch.setenv("BEEBRIDGE_LOCAL_VISION_MODEL","unreachable")
    def fail(*args):raise v.httpx.ConnectError("offline")
    monkeypatch.setattr(v,"local_model",fail)
    a=example.cmd("assist",mode="model",confirmed=True)["assist"]
    assert not a["modelCalled"] and a["source"]=="unavailable"


@pytest.mark.parametrize("n",[0,81])
def test_local_refusal_precedes_client_creation(n,monkeypatch):
    monkeypatch.setenv("BEEBRIDGE_LOCAL_VISION_MODEL","local")
    log=[]
    monkeypatch.setattr(v.httpx,"Client",lambda **kw:log.append(kw))
    screen={"title":"Form","controls":[control(str(i),"Label") for i in range(n)]}
    driver=SimpleNamespace(capture=lambda:b"\x89PNG\r\n\x1a\nexample",scan=lambda:screen)
    result=v.observe(driver,screen,"model")
    assert not log and not result["modelCalled"]


def test_native_toolbar_is_indexed_after_fields_without_reassigning_ids(monkeypatch):
    controls=[control("do","Save","button"),control("k","Reference")]
    screen=dict(title="Form",controls=controls)
    driver=SimpleNamespace(capture=lambda:b"\x89PNG\r\n\x1a\nexample",scan=lambda:screen)
    monkeypatch.setenv("BEEBRIDGE_LOCAL_VISION_MODEL","local")
    def propose(name,image,visible):
        return [dict(index=0,role="field",label="Reference"),dict(index=1,role="save",label="Save")]
    monkeypatch.setattr(v,"local_model",propose)
    reply=v.observe(driver,screen,"model")
    assert [s["id"] for s in reply["suggestions"]]==["k","do"]
    assert controls[0]["id"]=="do"
