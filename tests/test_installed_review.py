"""Installed applications remain user-owned throughout observation."""
from contextlib import contextmanager
from types import SimpleNamespace
import pytest

from packages.openjiuwen_legacy_mcp import installed_observation as installed
from tests.test_windows_review import blank
from packages.openjiuwen_legacy_mcp import intent


@pytest.fixture
def window():
    data=SimpleNamespace(events=[],identity="instance",title="Training",hwnd=100,pid=3)
    def observe(profile,regex):
        data.events.append("inspect")
        return SimpleNamespace(fingerprint="v4", title=data.title, instance=data.identity, evidence=[],
                               profile_id=profile, values={}, reasons=["UNSUPPORTED"], controls=[])
    class Read:
        def scan(self):
            return dict(title="Training",controls=[],tables=[])
        def observation_target(self):
            return data.pid,data.hwnd,(0,0,640,360)
        def capture_blank(self, *, empty_history=False):
            data.events.append("capture")
            if getattr(data,"drift",False):
                data.identity="replaced"
            return blank()
    @contextmanager
    def acquire(sheet,pattern):
        try:
            yield Read()
        finally:
            data.events.append("detach")
    data.observe=observe
    data.acquire=acquire
    return data


def target(mode):
    return dict(mode=mode,profile_id="sample",title_regex="^Training$",fingerprint="v4",
                vision_instance=intent.digest(["visual-instance-v1","instance","v4"]))


def test_replacement_before_consent_never_captured(window):
    window.identity="replacement"
    with pytest.raises(ValueError):
        installed.read_frame(target("B2"),window.observe,window.acquire)
    assert "capture" not in window.events


def test_native_and_profile_boxes_share_precision_but_ambiguous_stays_disabled(window,monkeypatch):
    def observe(*args):
        sheet=window.observe(*args)
        sheet.controls=[dict(key="n2",label="City",role="input",box=[.1111,.1,.2,.3])]
        return sheet
    def frame(*args,**kwargs):
        return {"controls":[dict(id="c",label="City",box=[100/900,.1,.2,.3],enabled=True)]}
    monkeypatch.setattr(installed.desktop_candidates,"snapshot",frame)
    control,=installed.read_frame(target("B2"),observe,window.acquire)["controls"]
    assert control["enabled"] and control["id"]=="n2"
    def duplicate(*args):
        sheet=observe(*args)
        sheet.controls.append(dict(sheet.controls[0],key="n3"))
        return sheet
    control,=installed.read_frame(target("B2"),duplicate,window.acquire)["controls"]
    assert not control["enabled"]


@pytest.mark.parametrize("mode",["B1","B2"])
def test_both_modes_only_observe_no_launch_or_close(window,mode):
    result=installed.read_frame(target(mode),window.observe,window.acquire)
    assert result["image"] and result["hwnd"]==100 and not result["controls"]
    assert window.events.count("capture")==1 and window.events.count("detach")==1


def test_stale_fingerprint_or_previous_evidence_never_captured(window):
    with pytest.raises(ValueError):
        installed.read_frame(dict(target("B1"),fingerprint="old"),window.observe,window.acquire)
    def changed(*args):
        sheet=window.observe(*args)
        sheet.evidence=[("SAVED",{"City":"Private"})]
        return sheet
    with pytest.raises(ValueError):
        installed.read_frame(target("B2"),changed,window.acquire)
    assert "capture" not in window.events


def test_b_refuses_replaced_process(window):
    window.drift=True
    with pytest.raises(ValueError):
        installed.read_frame(target("B2"),window.observe,window.acquire)
    assert window.events.count("detach")==1


def test_read_only_attachment_allows_only_disjoint_secondary_roots():
    from packages.openjiuwen_legacy_mcp.nocode_native import _Window
    main=_Window(12,0,True,"Form","Shipment")
    helper=_Window(13,0,True,"other","")
    boxes={12:(10,10,650,425),13:(1240,910,1320,990)}
    assert installed.unique_view([main,helper],12,"Shipment",boxes.get)==main
    for other in (_Window(13,12,True,"Dialog",""),_Window(13,0,True,"Form","Shipment")):
        with pytest.raises(ValueError):
            installed.unique_view([main,other],12,"Shipment",boxes.get)
    boxes[13]=(100,100,200,200)
    with pytest.raises(ValueError):
        installed.unique_view([main,helper],12,"Shipment",boxes.get)
