"""Caption association uses same-container controls, never arbitrary screen coordinates."""
import pytest
from packages.openjiuwen_legacy_mcp import nocode_native as native


def f(handle, label, parent=1):
    return native._Field("original"+str(handle),handle,parent,0,"text",label,"")


@pytest.mark.parametrize("rtl",[False,True])
def test_captions_follow_physical_rows_not_tab_order(rtl):
    fields=[f(2,"Other"),f(3,"Room"),f(4,"x")]
    rects={2:(130,90,350,115),3:(130,120,350,145),4:(130,150,350,235)}
    left_px,r=(365,420) if rtl else (20,120)
    labels=[(1,(left_px,92,r,110),"Room:"),(1,(left_px,122,r,141),"Floor"),(1,(left_px,152,r,175),"Notes")]
    new=native._associate(fields,rects,labels)
    assert [item.label for item in new]==["Room","Floor","Notes"]
    assert all(old.id!=observed.id for old,observed in zip(fields,new, strict=False))
    assert [x.hwnd for x in new]==[2,3,4]
    assert new==native._associate(fields,rects,list(reversed(labels)))


def test_never_cross_another_control_or_parent_or_use_field_contents():
    a,b=f(2,"left"),f(3,"right")
    rects={2:(110,40,260,65),3:(280,40,410,65)}
    new=native._associate([a,b],rects,[(1,(10,42,90,62),"Name"),(4,(412,41,510,61),"Other")])
    assert [x.label for x in new]==["Name","right"]


@pytest.mark.parametrize("danger",["Bank account","工资","Amount","Password","Token"])
def test_sensitive_neighbour_never_creates_a_writable_field(danger):
    new=native._associate([f(2,"ordinary")],{2:(110,40,260,65)},[(1,(10,42,90,62),danger)])
    assert not new


def test_ambiguous_neighbour_disables_association():
    labels=[(1,(10,40,100,60),"A"),(1,(275,40,340,60),"B")]
    new=native._associate([f(2,"untrusted")],{2:(110,40,265,60)},labels)
    assert not new


@pytest.mark.parametrize("name",["Unit price","Weight kg","Currency","Fee","Units","件数","Mass [lb]"])
def test_mismatched_measurement_metadata_is_not_relabelled(name):
    new=native._associate([f(2,name)],{2:(110,40,240,63)},[(1,(40,41,80,61),"Name")])
    assert not new


def test_never_label_across_intervening_controls():
    button=native._Field("b",3,1,0,"button","Open","")
    fields=[button,f(2,"Original")]
    rects={2:(210,40,340,62),3:(110,40,190,63)}
    result=native._associate(fields,rects,[(1,(20,41,90,61),"Name")])
    assert result==fields
