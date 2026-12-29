"""Structural and visual discovery. In-memory windows and model responses only."""
import base64
import io
import json
from threading import Event
from types import SimpleNamespace

import httpx
from PIL import Image, ImageDraw
import pytest

from packages.openjiuwen_legacy_mcp import desktop_adapter as adapter, desktop_sparse as sparse
from packages.openjiuwen_legacy_mcp.desktop_target import WindowLease, WindowRefused

RECT=(0,0,600,360)
CONFIG=("https://example.invalid/v1/chat/completions","vision","")


def node(index,klass="Edit"):
    return adapter.DesktopControlNode(str(index),klass,"PRIVATE",(.1,.1+index*.09,.4,.06))


class Window(adapter.Win32DesktopBackend):
    def __init__(self,count):
        self.count=count
        self.rect=RECT
        self.captures=0
        self.lease=WindowLease(self,"fixture",42,7,"fixture")

    def window_process_id(self,hwnd):
        return 7

    def window_usable(self,hwnd):
        return True

    def matching_windows(self,pattern):
        return [(42,"fixture",self.rect)]

    def _window_rect(self,hwnd):
        return self.rect

    def inspect_controls(self,hwnd):
        return [node(i) for i in range(self.count)]+[node(8,"Static")]

    def capture_window_png(self,hwnd):
        self.captures+=1
        image=Image.new("RGB",(600,360),"white")
        pen=ImageDraw.Draw(image)
        pen.rectangle((60,36,300,58),outline="black",width=2)
        pen.text((80,40),"PRIVATE",fill="red")
        buffer=io.BytesIO()
        image.save(buffer,format="PNG")
        return buffer.getvalue(),self.rect


def reply(rows):
    content=json.dumps({"regions":rows})
    return httpx.Response(200,json={"choices":[{"message":{"content":content}}],"usage":{"total_tokens":37}})


@pytest.mark.parametrize("count",[0,1,5,6,7])
def test_sparse_boundary_and_concurrent_branches(monkeypatch,count):
    window=Window(count)
    uia_started,vision_started=Event(),Event()
    submissions=[]
    def uia(hwnd,rect):
        uia_started.set()
        assert vision_started.wait(3)
        return [node(7,"UIA:Edit")]
    def vision(request):
        submissions.append(request)
        vision_started.set()
        assert uia_started.wait(3)
        return reply([dict(kind="input",box=[100,730,400,60])])
    monkeypatch.setattr(adapter,"is_uia_available",lambda:True)
    monkeypatch.setattr(adapter,"inspect_uia_controls",uia)
    scan=sparse.SparseScan(window.lease,lambda:CONFIG,transport=httpx.MockTransport(vision))
    controls,added=adapter.inspect_controls_hybrid(window,42,RECT,discovery=scan)
    assert scan.metadata["win32_count"]==count
    if count>6:
        assert not scan.used and not uia_started.is_set() and not submissions and not window.captures
        assert scan.metadata["vlm_status"]=="skipped" and added==0
        return
    assert scan.used and added==1 and scan.metadata["vlm_status"]=="ok"
    assert scan.metadata["tokens"]==37 and scan.metadata["overlaps"]==1
    assert len(submissions)==1 and window.captures==1
    body=json.loads(submissions[0].content)
    assert "PRIVATE" not in json.dumps(body)
    url=body["messages"][0]["content"][0]["image_url"]["url"]
    layout=Image.open(io.BytesIO(base64.b64decode(url.partition(",")[2])))
    assert set(layout.getdata())<={(255,255,255),(105,118,137),(17,107,205)}
    assert (105,118,137) in set(layout.getdata())
    # A later safety read must not ask the model a second time.
    adapter.inspect_controls_hybrid(window,42,RECT)
    assert len(submissions)==1 and window.captures==1
    assert not any("PRIVATE" in str(v) for v in scan.metadata.values())
    assert len(controls)==count+2


def test_uia_unavailable_still_gets_visual_hints_without_new_targets(monkeypatch):
    window=Window(0)
    monkeypatch.setattr(adapter,"is_uia_available",lambda:False)
    def visual(_):
        return reply([dict(kind="action",box=[700,700,220,60])])
    scan=sparse.SparseScan(window.lease,lambda:CONFIG,preview=True,transport=httpx.MockTransport(visual))
    nodes,added=adapter.inspect_controls_hybrid(window,42,RECT,discovery=scan)
    assert not added and [n.class_name for n in nodes]==["Static"]
    assert scan.metadata["uia_status"]=="unavailable" and scan.metadata["unmatched"]==["action"]
    assert scan.metadata["suggestions"]==[] and scan.frame


@pytest.mark.parametrize("failure",["timeout","invalid","auth","unconfigured"])
def test_model_failure_does_not_drop_real_controls(monkeypatch,failure):
    window=Window(1)
    monkeypatch.setattr(adapter,"is_uia_available",lambda:True)
    monkeypatch.setattr(adapter,"inspect_uia_controls",lambda *args:[node(5,"UIA:Edit")])
    def visual(req):
        if failure=="timeout":
            raise httpx.ReadTimeout("hidden",request=req)
        if failure=="auth":
            return httpx.Response(401)
        return reply([dict(kind="input",box=[0,0,1,1],action="click")])
    scan=sparse.SparseScan(window.lease,lambda:None if failure=="unconfigured" else CONFIG,
                           transport=httpx.MockTransport(visual))
    nodes,added=adapter.inspect_controls_hybrid(window,42,RECT,discovery=scan)
    assert added==1 and len(nodes)==3
    assert scan.metadata["vlm_status"]==failure and not scan.metadata["enhanced"]
    assert not scan.metadata["matches"] and "hidden" not in str(scan.metadata)
    assert window.captures==(0 if failure=="unconfigured" else 1)


def test_visual_matches_are_advisory_and_rebound_only_by_live_identity():
    window=Window(1)
    original=node(0)
    scan=sparse.SparseScan(window.lease,None)
    boxes=sparse.regions('{"regions":[{"kind":"action","box":[100,100,400,60]}]}')
    scan.metadata=sparse.correlate(boxes,[original],scan.links)
    assert scan.metadata["conflicts"]==1 and original.class_name=="Edit"
    bound={"key":SimpleNamespace(node=original)}
    assert scan.for_bindings(bound,["key"])["matches"][0]["ref"]=="F1"
    original.rel_bbox=(.2,.2,.3,.1)
    assert "ref" not in scan.for_bindings(bound,["key"])["matches"][0]
    assert "ref" not in scan.metadata["matches"][0]


def test_window_drift_discards_model_result(monkeypatch):
    window=Window(2)
    monkeypatch.setattr(adapter,"is_uia_available",lambda:False)
    def visual(req):
        window.rect=(100,100,600,360)
        return reply([])
    scan=sparse.SparseScan(window.lease,lambda:CONFIG,transport=httpx.MockTransport(visual))
    with pytest.raises(WindowRefused) as err:
        adapter.inspect_controls_hybrid(window,42,RECT,discovery=scan)
    assert err.value.status=="WINDOW_CHANGED"
    assert not scan.metadata and not scan.frame


def test_uia_timeout_does_not_become_a_write_permit(monkeypatch):
    window=Window(1)
    def uia(*_):
        raise WindowRefused("UIA_TIMEOUT","timeout")
    monkeypatch.setattr(adapter,"is_uia_available",lambda:True)
    monkeypatch.setattr(adapter,"inspect_uia_controls",uia)
    scan=sparse.SparseScan(window.lease,lambda:CONFIG,transport=httpx.MockTransport(lambda req:reply([])))
    with pytest.raises(WindowRefused,match="timeout"):
        adapter.inspect_controls_hybrid(window,42,RECT,discovery=scan)
    assert scan.metadata["vlm_status"]=="ok" and scan.metadata["uia_status"]=="timeout"


def test_stored_metadata_cannot_forward_text_or_arbitrary_coordinates():
    data={"win32_count":4,"uia_status":"ok","vlm_status":"invalid","uia_added":2,
          "summary":"PRIVATE","box":[10,10,40,20],"unmatched":["PRIVATE"]}
    assert sparse.public_scan(data)==dict(win32_count=4,uia_status="ok",vlm_status="invalid",
                                        uia_added=2,visual_only=1)
    assert not sparse.public_scan(data|{"vlm_status":"PRIVATE"})
