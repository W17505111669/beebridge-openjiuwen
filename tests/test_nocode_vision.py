import json
import pytest
from tests.test_nocode import Case
from packages.swarm_agents import nocode_vision as v


@pytest.fixture
def example(tmp_path,monkeypatch):
    case=Case(tmp_path)
    surface=case.s.driver
    surface.capture=lambda:b"\x89PNG\r\n\x1a\nsample"
    monkeypatch.setattr(v,"extract_ocr_words_from_png", lambda image: [
        dict(text="New entry",rel_bbox=(.3,.1,.3,.3)),dict(text="offscreen",rel_bbox=(0,0,5,5))])
    monkeypatch.delenv("BEEBRIDGE_LOCAL_VISION_MODEL",raising=False)
    return case


def test_on_demand_only(example):
    c=example
    with pytest.raises(ValueError):
        c.cmd("assist",mode="ocr",confirmed=False)
    with pytest.raises(ValueError):
        c.cmd("assist",mode="remote",confirmed=True)
    assert c.cmd("assist",mode="model",confirmed=True)["assist"]["source"]=="unavailable"
    reply=c.cmd("assist",mode="ocr",confirmed=True)
    a=reply["assist"]
    assert a["source"]=="ocr" and len(a["boxes"])==1 and a["suggestions"][0]["id"]=="new"
    assert not c.s.driver.events and "image" not in json.dumps(c.s.status())


@pytest.mark.parametrize("bad",["extra","unseen","role","twice","bad-label","valid"])
def test_model_proposals_never_execute(example,bad,monkeypatch):
    c=example
    monkeypatch.setenv("BEEBRIDGE_LOCAL_VISION_MODEL","local-model")
    item=dict(index=0,role="open",label="New entry")
    if bad=="extra":
        item["script"]="click"
    if bad=="unseen":
        item["index"]=4
    if bad=="role":
        item["role"]="save"
    if bad=="bad-label":
        item["label"]="Pay"
    monkeypatch.setattr(v,"local_model",lambda *args: [item,item] if bad=="twice" else [item])
    reply=c.cmd("assist",mode="model",confirmed=True)
    assert (reply["assist"]["source"]=="model")== (bad=="valid")
    assert not c.s.driver.events and not c.s.steps


def test_change_during_capture(example):
    c=example
    def move():
        c.s.driver.title="other"
        return b"\x89PNG\r\n\x1a\nsample"
    c.s.driver.capture=move
    with pytest.raises(ValueError):
        c.cmd("assist",mode="ocr",confirmed=True)
    assert not c.s.driver.events
