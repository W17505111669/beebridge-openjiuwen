"""Owner-thread regressions from the Windows pilot. No host desktop access."""
import sys
import threading
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from apps.ops_console.backend.routers.nocode import Owner
from packages.openjiuwen_legacy_mcp import nocode_native as native


@pytest.mark.parametrize("aid",[None,"nameLabel"])
def test_null_optional_uia_metadata_preserves_caption_but_risk_remains_blocked(aid):
    window = native._Window(1, 0, True, "Frame", "Practice")
    be=object.__new__(native._Windows)
    be.pid=3
    be._drafts={}
    rect={1:(0,0,500,300),2:(20,30,90,50),3:(100,30,295,50)}
    gui=SimpleNamespace(GetWindowRect=rect.get,EnumChildWindows=lambda h,cb,arg:[cb(i,arg) for i in (2,3)],
        IsWindowVisible=lambda h:True, GetParent=lambda _:1,
        GetClassName=lambda h:"Static" if h==2 else "Edit")
    label=SimpleNamespace(ControlTypeName="TextControl",NativeWindowHandle=2,ProcessId=3,
        IsOffscreen=False,IsPassword=False,AutomationId=aid,HelpText=None,Name="Location",
        BoundingRectangle=SimpleNamespace(left=20,top=30,right=90,bottom=50))
    be.gui=gui
    be.auto=SimpleNamespace(ControlFromHandle=lambda hwnd:label if hwnd==2 else
        SimpleNamespace(NativeWindowHandle=1,ProcessId=3,AutomationId=""))
    be._guard=lambda *a:None
    be._owned=lambda h:True
    be._branch=lambda *a:((),True)
    be._read=lambda h:"Location"
    be._control=lambda w,h,*args: native._Field("x",3,1,0,"text","Input","",box=(.2,.1,.39,.07)) if h==3 else None
    fields,_,_=be._inspect(window,True)
    assert [x.label for x in fields]==["Location"]
    label.HelpText="Payment approval"
    assert be._inspect(window,True)[0]==[]
    label.HelpText=None
    label.AutomationId="Password"
    assert be._inspect(window,True)[0]==[]


async def test_owner_keeps_the_apartment_across_rejection_and_closes_on_owner(monkeypatch):
    log=[]
    class Apartment:
        def __init__(self):
            log.append(("enter",threading.get_ident()))
        def Uninitialize(self):
            log.append(("exit",threading.get_ident()))
    monkeypatch.setitem(sys.modules,"uiautomation",SimpleNamespace(UIAutomationInitializerInThread=Apartment))
    def frame():
        raise ValueError("native_capture_unverified")
    def scan():
        assert log == [("enter",threading.get_ident())]
        return {"count":2}
    def close():
        log.append(("close",threading.get_ident()))
    with Owner(lambda:SimpleNamespace(provider=SimpleNamespace(desktop="BeeStudio_"+"1"*32),close=close)) as owner:
        with pytest.raises(HTTPException):
            await owner.call(frame,observation_action="vision_frame")
        assert await owner.call(scan)=={"count":2}
    assert [x[0] for x in log]==["enter","close","exit"]
    assert len(set(t for _,t in log))==1 and log[0][1]!=threading.get_ident()
