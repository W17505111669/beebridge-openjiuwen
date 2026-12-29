"""Generic label collisions, private root identity and complex script layout."""
from types import SimpleNamespace as NS
import os
import pytest
from packages.openjiuwen_legacy_mcp import nocode_native as n, desktop_candidates as dc, desktop_diagnostics as diag
from tests.test_nocode_native import subject as subject


def inspect(marker="*",edge=0,meta=""):
    w=n._Window(1,0,True,"Frame","Form")
    ui=object.__new__(n._Windows)
    ui.pid=3
    ui._drafts={}
    rect={1:(0,0,400,300),2:(30,30,100+edge,54),3:(100,30,280,54),4:(12,32,38,55)}
    titles={2:"Town",4:marker}
    def node(h):
        left_px,t,r,b=rect[h]
        return NS(NativeWindowHandle=h,ProcessId=3,AutomationId=meta if h==4 else "",
                  Name=titles.get(h,""),HelpText="",ControlTypeName="TextControl",
                  IsOffscreen=False,IsPassword=False,BoundingRectangle=NS(left=left_px,top=t,right=r,bottom=b))
    ui.gui=NS(GetWindowRect=rect.get,EnumChildWindows=lambda h,cb,arg:[cb(i,arg) for i in (2,3,4)],
              IsWindowVisible=lambda h:True,GetParent=lambda _:1,GetClassName=lambda h:"Edit" if h==3 else "Static")
    ui.auto=NS(ControlFromHandle=node)
    ui._guard=lambda *a:None
    ui._owned=lambda h:True
    ui._branch=lambda *a:((),True)
    ui._read=titles.get
    ui._control=lambda w,h,*args:n._Field("x",3,1,0,"text","Input","",box=(.25,.1,.45,.08)) if h==3 else None
    return ui._inspect(w,True)[0]


@pytest.mark.parametrize("edge",[-5,0,2])
def test_small_overlap_with_verified_decorative_star_and_editor_edge(edge):
    assert [c.label for c in inspect(edge=edge)]==["Town"]


@pytest.mark.parametrize("marker,meta",[("Password",""),("?",""),("*","Password"),("Price","")])
def test_only_verified_star_is_decorative(marker,meta):
    assert not inspect(marker,meta=meta)


def test_untitled_root_requires_consistent_process_bound_uia_identifier():
    node=NS(NativeWindowHandle=1,ProcessId=2,ControlTypeName="WindowControl",IsOffscreen=False,
            IsPassword=False,Name="",AutomationId="Editor",HelpText=None)
    ui=object.__new__(n._Windows)
    ui.pid=2
    ui.auto=NS(ControlFromHandle=lambda _:node)
    first=ui._untitled(1,0,"WindowsForms10.Window.0")
    assert first and "Editor" not in first and first==ui._untitled(1,0,"WindowsForms10.Window.1")
    assert not ui._untitled(1,1,"Window") and not ui._untitled(1,0,"#32770")
    for key,bad in (("AutomationId",""),("AutomationId","123"),("AutomationId","Login"),
                    ("IsPassword",True),("Name","Another"),("ProcessId",999),("NativeWindowHandle",4)):
        old=getattr(node,key)
        setattr(node,key,bad)
        assert not ui._untitled(1,0,"Window")
        setattr(node,key,old)


@pytest.mark.parametrize("title,klass,reason",[("Notice","#32770","STARTUP_BLOCKED"),("","Form","WINDOW_BLOCKED")])
def test_startup_diagnosis_never_acknowledges_dialog(subject,title,klass,reason):
    subject.windows[:]=[n._Window(1,0,True,klass,title)]
    subject.fields[:]=[subject.fields[-1]]
    obs=diag.Observation()
    with pytest.raises(ValueError):
        obs.run(subject.driver.scan)
    assert obs.payload("A",open_only=True)["reason"]==reason and not subject.clicks


@pytest.mark.skipif(os.name!="nt",reason="Windows font shaping")
def test_rtl_render_is_a_fresh_in_memory_glyph_layer():
    layer=dc._rtl_label("شهر",180,42)
    assert layer.mode=="RGB" and layer.size==(180,42)
    assert layer.getpixel((0,0))==(255,255,255)
    assert layer.getextrema()[0][0]<100
    assert layer.tobytes()==dc._rtl_label("شهر",180,42).tobytes()
