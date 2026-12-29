"""Offline fixtures for durable recognition, model-directed follow-up and non-mutating probes."""
import json
from time import monotonic

import httpx
from PIL import Image
import pytest

from test_desktop_sparse import Window, RECT, CONFIG, node
from packages.openjiuwen_legacy_mcp import desktop_adapter as adapter
from packages.openjiuwen_legacy_mcp import desktop_region_probe as probe
from packages.openjiuwen_legacy_mcp import desktop_region_review as review
from packages.openjiuwen_legacy_mcp.desktop_scan_archive import ScanArchive, png_data
from packages.openjiuwen_legacy_mcp.desktop_sparse import SparseScan, public_scan, regions, correlate
from packages.openjiuwen_legacy_mcp.desktop_region_report import report_html
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused


def response(data):
    text=data if isinstance(data,str) else json.dumps(data,ensure_ascii=False)
    return httpx.Response(200,json={"choices":[{"message":{"content":text,"reasoning_content":"NEVER_SAVE"},
                                              "finish_reason":"stop"}],"usage":{"total_tokens":8}})


def test_all_ten_regions_keep_their_ordinal_and_pixel_bounds():
    boxes=[dict(kind="input",box=[100,50+80*i,250,60]) for i in range(10)]
    boxes[3]=boxes[1]
    boxes[6]=dict(kind="action",box=[999,0,40,40])
    indexes,rejected=[],[]
    accepted=regions(json.dumps({"regions":boxes}),indexes=indexes,rejected=rejected)
    records={}
    result=correlate(accepted,[],size=(2000,1000),records=records,indexes=indexes)
    assert result["duplicates"]==1 and rejected==["V07"]
    assert records["regions"][3]["duplicate_of"]=="V02"
    last=records["regions"][-1]
    assert last["id"]=="V10" and last["pixels"]==[200,770,500,60]


def test_same_profile_two_unsaved_discoveries_have_independent_bundles(tmp_path,monkeypatch):
    monkeypatch.setattr(adapter,"is_uia_available",lambda:True)
    monkeypatch.setattr(adapter,"inspect_uia_controls",lambda *_:[node(6,"UIA:Button")])
    calls=[]
    def handler(req):
        body=json.loads(req.content)
        assert "PRIVATE" not in str(body)
        calls.append(body)
        return response({"regions":[dict(kind="choice",box=[100,100,400,60])]})
    bundles=[]
    for _ in range(2):
        win=Window(1)
        scan=SparseScan(win.lease,lambda:CONFIG,preview=True,transport=httpx.MockTransport(handler),
                        runtime=tmp_path,profile="same")
        adapter.inspect_controls_hybrid(win,42,RECT,discovery=scan)
        folder=scan.archive.path
        bundles.append(folder)
        record=(folder/"scan.json").read_text("utf8")
        assert "NEVER_SAVE" not in record and "PRIVATE" not in record
        assert json.loads(record)["regions"][0]["id"]=="V01"
        assert json.loads((folder/"01-vlm.json").read_text("utf8"))["status"]=="ok"
        assert scan.annotated==(folder/"annotated.png").read_bytes() and scan.annotated!=scan.frame
        assert (folder/"original.png").read_bytes()==scan.frame
        page=(folder/"report.html").read_text("utf8")
        assert all(value in page for value in ("W01","U01","V01","原图像素"))
    assert bundles[0]!=bundles[1] and len(calls)==2
    index=(tmp_path/"recognition/index.html").read_text("utf8")
    assert all(folder.name in index for folder in bundles)


def test_main_plans_local_zoom_and_probe_and_consumes_evidence(tmp_path,monkeypatch):
    win=Window(0)
    monkeypatch.setattr(adapter,"is_uia_available",lambda:False)
    packets=[]
    def handler(req):
        data=json.loads(req.content)
        packets.append(data)
        assert "PRIVATE" not in str(data)
        if len(packets)==1:
            return response({"regions":[dict(kind="input",box=[100,100,400,60])]})
        if len(packets)==2:
            return response({"reviews":[dict(id="V01",role="editor",method="both",note="核对输入候选")]})
        if len(packets)==3:
            return response({"regions":[dict(id="V01",kind="input",box=[140,290,720,420])]})
        assert "supported" in str(data)
        return response({"reviews":[dict(id="V01",role="editor",note="两次命中同一输入控件")]})
    def verify(scan,be,hwnd,rect,probes,deadline,png):
        assert len(probes)==1
        row,refined=probes[0]
        assert refined["id"]=="R01"
        row["probe"]=dict(status="supported",patterns=["Value"],reads=2,via="UIA")
    monkeypatch.setattr(probe,"verify_targets",verify)
    scan=SparseScan(win.lease,lambda:CONFIG,resolve_main=lambda:CONFIG,
                    preview=True,transport=httpx.MockTransport(handler),runtime=tmp_path,profile="example")
    controls,added=adapter.inspect_controls_hybrid(win,42,RECT,discovery=scan)
    assert len(packets)==4 and scan.metadata["tokens"]==32
    assert scan.metadata["supported"]==1 and scan.metadata["overlaps"]==0
    assert added==0 and [n.class_name for n in controls]==["Static"]
    assert public_scan(scan.metadata)["region_details"][0]["probe"]=="supported"
    data=json.loads((scan.archive.path/"scan.json").read_text("utf8"))
    assert data["regions"][0]["analysis"]["role"]=="editor"
    assert data["refinements"][0]["parent"]=="V01"
    assert (scan.archive.path/"zoom.png").is_file()
    assert [c["stage"] for c in data["calls"]]==["vlm","main-plan","vlm-zoom","main-review"]


def test_malformed_output_is_recorded_before_validation(tmp_path,monkeypatch):
    monkeypatch.setattr(adapter,"is_uia_available",lambda:False)
    win=Window(1)
    raw='{"regions":[{"kind":"action","box":'
    scan=SparseScan(win.lease,lambda:CONFIG,runtime=tmp_path,
                    transport=httpx.MockTransport(lambda _:response(raw)))
    _,added=adapter.inspect_controls_hybrid(win,42,RECT,discovery=scan)
    data=json.loads((scan.archive.path/"01-vlm.json").read_text("utf8"))
    assert data["content"]==raw and data["status"]=="invalid" and added==0
    assert scan.metadata["vlm_status"]=="invalid" and scan.metadata["regions"]==0


@pytest.mark.parametrize("extra",[dict(id="V02"),dict(method="click"),dict(box=[1,2,3,4]),
                                  dict(method="submit"),dict(role="admin")])
def test_model_cannot_invent_an_id_or_interaction(extra):
    plan=dict(id="V01",role="input",method="probe",note="核对位置")|extra
    assert not review.parse_choices([plan],[dict(id="V01")],plan=True)


def test_closed_or_changed_window_cannot_be_probed():
    win=Window(0)
    scan=SparseScan(win.lease,None)
    with pytest.raises(WindowRefused):
        probe.verify_targets(scan,win,42,(1,2,3,4),[],monotonic()+3,b"")
    item=dict(pixels=[0,0,600,360],id="V01")
    original=png_data(Image.new("RGB",(600,360),"black"))
    assert not probe.current_targets(scan,win,42,RECT,[(item,item)],original)
    assert item["probe"]["status"]=="changed"


def test_archive_does_not_copy_untrusted_markup_to_html(tmp_path):
    archive=ScanArchive(tmp_path,"<img onerror=alert(1)>","change")
    record=archive.call("vlm","test")
    record('<script>alert(1)</script>',status="invalid")
    archive.publish(status="invalid")
    assert "alert(1)" not in report_html(archive.info)
    assert "alert(1)" in (archive.path/"01-vlm.json").read_text("utf8")
