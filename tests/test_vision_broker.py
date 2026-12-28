"""Vision admission must prove visual capability without handing out a writing tool."""
import asyncio
import base64
import io
import json

import httpx
import pytest
from PIL import Image

from apps.ops_console.backend import vision_broker as vb

FAKE = "test-only-credential-123456789"
URL = "https://api.deepseek.com"
MODEL = "deepseek-flash"


@pytest.fixture
def online(monkeypatch):
    monkeypatch.setenv("BEEBRIDGE_LOCAL_ONLY", "false")


def make(handler):
    return vb.VisionBroker(transport=httpx.MockTransport(handler))


def answer(data):
    return httpx.Response(200, json={"model": MODEL, "choices": [
        {"finish_reason": "stop", "message": {"content": json.dumps(data)}}
    ], "usage": {"total_tokens": 35}})


@pytest.mark.asyncio
async def test_offline_never_opens_transport(monkeypatch):
    monkeypatch.setenv("BEEBRIDGE_LOCAL_ONLY", "true")
    with pytest.raises(vb.Refusal, match="LOCAL_ONLY"):
        await make(lambda _: pytest.fail()).probe(URL, MODEL, FAKE)


@pytest.mark.parametrize("url", ["http://api.deepseek.com", "https://api.deepseek.com.invalid",
    "https://user@api.deepseek.com", "https://127.0.0.1", URL+"/chat/completions", URL+"?target=1"])
@pytest.mark.asyncio
async def test_no_secret_to_untrusted_destination(online, url):
    with pytest.raises(vb.Refusal, match="DESTINATION"):
        await make(lambda _: pytest.fail()).probe(url, MODEL, FAKE)


@pytest.mark.asyncio
async def test_text_ping_or_guess_does_not_pass(online):
    def respond(request):
        msg = json.loads(request.content)["messages"][-1]["content"]
        url = next(p["image_url"]["url"] for p in msg if p["type"] == "image_url")
        img = Image.open(io.BytesIO(base64.b64decode(url.partition(",")[2])))
        assert img.format == "PNG" and img.width >= 500
        return answer({"code":"wrong", "save":"left"})
    broker = make(respond)
    with pytest.raises(vb.Refusal, match="VISION_MISMATCH"):
        await broker.probe(URL, MODEL, FAKE)
    assert not broker.active


@pytest.mark.asyncio
async def test_two_distinct_images_then_single_consent(online, monkeypatch):
    seen = []
    def provider(request):
        p = json.loads(request.content)
        assert str(request.url) == URL + "/chat/completions"
        assert p["thinking"]["type"] == "disabled"
        assert request.headers["authorization"] == "Bearer " + FAKE
        msg = p["messages"][-1]["content"]
        assert all("928136" not in m.get("text","") for m in msg)
        img = next(m["image_url"]["url"] for m in msg if m["type"]=="image_url")
        seen.append(img)
        if len(seen) == 1:
            return answer({"code":"928136", "save":"left"})
        if len(seen) == 2:
            return answer({"code":"617283", "save":"right"})
        return answer({"fields":[]})
    codes = iter(["928136", "617283"])
    monkeypatch.setattr(vb, "_code", lambda: next(codes))
    monkeypatch.setattr(vb, "_first_side", lambda: "left")
    broker = make(provider)
    status = await broker.probe(URL, MODEL, FAKE)
    assert status["verified"] and status["calls"] == 2 and seen[0]!=seen[1]
    assert FAKE not in str(status) and FAKE not in repr(broker)
    png = base64.b64decode(seen[0].partition(",")[2])
    token = broker.prepare("session:frame1", png)
    with pytest.raises(vb.Refusal, match="STALE"):
        await broker.discover(token, "session:frame2", png)
    assert len(seen) == 2
    token = broker.prepare("session:frame1", png)
    assert (await broker.discover(token, "session:frame1", png))["fields"] == []
    with pytest.raises(vb.Refusal, match="STALE"):
        await broker.discover(token, "session:frame1", png)
    assert len(seen) == 3
    broker.close()
    assert not broker.active
    with pytest.raises(vb.Refusal, match="NOT_VERIFIED"):
        broker.prepare("session:frame1", png)


@pytest.mark.asyncio
async def test_revocation_discards_late_response(online):
    paused, release = asyncio.Event(), asyncio.Event()
    async def stall(request):
        paused.set()
        await release.wait()
        return answer({"code":"000000","save":"left"})
    broker = make(stall)
    job = asyncio.create_task(broker.probe(URL, MODEL, FAKE))
    await asyncio.wait_for(paused.wait(), 2)
    broker.close()
    release.set()
    with pytest.raises(vb.Refusal, match="STALE"):
        await job
    assert not broker.active


@pytest.mark.parametrize("status,expected", [(401,"AUTH"), (429,"RATE_LIMIT"), (307,"PROVIDER"), (503,"PROVIDER")])
@pytest.mark.asyncio
async def test_no_replay_no_echo(online, status, expected):
    requests=[]
    def error(request):
        requests.append(request.url)
        return httpx.Response(status, text=FAKE, headers={"Location":"https://invalid.invalid"})
    broker = make(error)
    with pytest.raises(vb.Refusal, match=expected) as err:
        await broker.probe(URL, MODEL, FAKE)
    assert len(requests)==1 and FAKE not in str(err.value) and not broker.active


@pytest.mark.asyncio
async def test_confirmed_anonymous_geometry_is_part_of_consent(online,monkeypatch):
    requests=[]
    def provider(req):
        requests.append(json.loads(req.content))
        if len(requests)<3:
            return answer({"code":"123456","save":"left" if len(requests)==1 else "right"})
        return answer({"fields":[]})
    monkeypatch.setattr(vb,"_first_side",lambda:"left")
    monkeypatch.setattr(vb,"_code",lambda:"123456")
    b=make(provider)
    await b.probe(URL,MODEL,FAKE)
    frame=vb.challenge("555555","left")
    anchors=[[330,250,650,290,1,2,1]]
    with pytest.raises(vb.Refusal,match="BAD_FRAME"):
        b.prepare("frame",frame,[[330,250,650,290,1,2,5]])
    token=b.prepare("frame",frame,anchors)
    with pytest.raises(vb.Refusal,match="STALE"):
        await b.discover(token,"frame",frame,[])
    assert len(requests)==2
    token=b.prepare("frame",frame,anchors)
    await b.discover(token,"frame",frame,anchors)
    question=requests[-1]["messages"][-1]["content"][1]["text"]
    assert "330,250,650,290,1,2,1" in question and "2=choice" in question
    with pytest.raises(vb.Refusal):
        b.prepare("frame",frame,[[330,250,650,290,1,"secret"]])


@pytest.mark.asyncio
@pytest.mark.parametrize("finish",["stop","length"])
async def test_real_token_accounting_rejects_partial_json_without_retry(online,monkeypatch,finish):
    sent=[]
    def provider(req):
        sent.append(json.loads(req.content))
        if len(sent)<3:
            return answer({"code":"123456","save":"left" if len(sent)==1 else "right"})
        return httpx.Response(200,json={"model":MODEL,"choices":[{"finish_reason":finish,
            "message":{"content":'{"fields":[]}'}}],"usage":{"prompt_tokens":1042,
            "completion_tokens":658,"total_tokens":1700}})
    monkeypatch.setattr(vb,"_first_side",lambda:"left")
    monkeypatch.setattr(vb,"_code",lambda:"123456")
    b=make(provider)
    await b.probe(URL,MODEL,FAKE)
    frame=vb.challenge("987654","right")
    token=b.prepare("frame",frame)
    if finish=="stop":
        assert await b.discover(token,"frame",frame)=={"fields":[]}
    else:
        with pytest.raises(vb.Refusal,match="TRUNCATED"):
            await b.discover(token,"frame",frame)
    assert [request["max_tokens"] for request in sent]==[128,128,12288]
    assert b.status()["tokens"]==1770
    assert b.status()["last_usage"]==dict(input_tokens=1042,output_tokens=658,
                                    total_tokens=1700,limit=12288,finish_reason=finish)
    assert FAKE not in repr(b.status())
