"""Separate consent for a locally redrawn layout. No rejected pixels or values."""
from base64 import b64decode
from io import BytesIO
from copy import deepcopy
import pytest
from PIL import Image, ImageDraw
from packages.openjiuwen_legacy_mcp import desktop_candidates as dc, nocode_native as native


def field(id="item",label="City",**change):
    return {"id":id,"label":label,"kind":"text","enabled":True,"value":"",
            "box":[.30,.2,.35,.07],**change}


class Driver:
    reason="native_capture_unverified"
    def __init__(self):
        self.form=dict(title="private",controls=[field(),field("second","Old",value="private"),
                        field("noncaption","opaque"),field("readonly","Output",enabled=False),
                        field("filter","Search"),field("choose","Country",kind="select",box=[.3,.5,.35,.1],
                              options=["private"])],tables=[dict(complete=False,rows=[["private"]])])
        self.paints=self.scans=0
    def scan(self):
        self.scans+=1
        return deepcopy(self.form)
    def observation_target(self):
        return 3,4,(-5,10,635,370)
    def layout_captions(self):
        return {c["id"]:(.05,c["box"][1],.18,.067) for c in self.form["controls"] if c["id"]!="noncaption"}
    def capture_blank(self,**kw):
        self.paints+=1
        raise ValueError(self.reason)


def test_new_layout_excludes_unverified_labels_pixels_and_occupied_controls(monkeypatch):
    driver=Driver()
    with pytest.raises(ValueError,match="native_capture_unverified"):
        dc.snapshot(driver,driver.form,[])
    drawn=[]
    original=ImageDraw.ImageDraw.text
    def spy(self,xy,text,*args,**kw):
        drawn.append(text)
        return original(self,xy,text,*args,**kw)
    monkeypatch.setattr(ImageDraw.ImageDraw,"text",spy)
    out=dc.snapshot(driver,driver.form,[],allow_layout=True)
    assert out["frame_kind"]=="layout" and driver.paints==2
    assert drawn==["City","Country"]
    assert [c["id"] for c in out["controls"]]==["item","choose"]
    assert "private" not in str(out["controls"])
    assert len(dc.geometry_hints(out["controls"]))==2
    with Image.open(BytesIO(b64decode(out["image"]))) as im:
        assert im.width>=640 and im.height>=360 and not im.info
        assert im.getpixel((1,1))==(255,255,255)
    driver.form["controls"][1]["value"]="changed"
    second=dc.snapshot(driver,driver.form,[],allow_layout=True)
    assert out["image"]==second["image"] and out["identity"]!=second["identity"]


@pytest.mark.parametrize("reason",["native_sensitive","native_window_changed","native_scan_failed","native_capture_bounds"])
def test_layout_not_an_alternate_path_on_identity_or_sensitive_failure(reason):
    d=Driver()
    d.reason=reason
    with pytest.raises(ValueError,match=reason):
        dc.snapshot(d,d.form,[],allow_layout=True)


def test_frame_denied_without_static_proof_or_when_target_drifts():
    d=Driver()
    d.layout_captions=lambda:{}
    with pytest.raises(ValueError,match="PRIVATE_FRAME"):
        dc.snapshot(d,d.form,[],allow_layout=True)
    d=Driver()
    d.observation_target=lambda:(3,4 if d.scans<2 else 5,(0,0,640,360))
    with pytest.raises(ValueError,match="TARGET_CHANGED"):
        dc.snapshot(d,d.form,[],allow_layout=True)


def test_only_matched_static_text_supplies_caption_geometry():
    f=native._Field("f",2,1,1,"text","Name","")
    rect=(30,41,90,61)
    new,=native._associate([f],{2:(110,40,260,65)},[(1,rect,"Item:")])
    assert new.caption_rect==rect and f.caption_rect is None
    assert "caption_rect" not in new.public()
