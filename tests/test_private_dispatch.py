"""The operator can choose a method, never a coordinate, credential or arbitrary key."""
import pytest
from tests.test_nocode import Case, A


def launch(tmp):
    c=Case(tmp)
    c.source.desktop="BeeStudio_"+"8"*32
    c.source.private_input=True
    c.cmd("record",id="new",role="open",name="",value="",confirmed=True)
    return c


def test_authorized_field_is_routed_through_signed_method_and_verified(tmp_path):
    c=launch(tmp_path)
    driver=c.s.driver
    seen=[]
    def gesture(ident,value,*,desktop,gate,stopped,trace):
        assert gate.started and gate.action.phase=="SENDING" and not stopped()
        assert desktop==c.source.desktop
        trace.extend(["click","type_text"])
        seen.append((ident,value))
        driver.form[ident]=value
    driver.perform_cua=gesture
    assert c.s.status()["state"]["private_input"]
    r=c.cmd("record",id="x",role="field",name="Code",value="X7",confirmed=True,cua=True)
    assert r["state"]["steps"][-1]["cua"] is True and seen==[("x","X7")]
    evidence=r["state"]["cua_trace"][-1]
    assert evidence["tools"]==["click","type_text"] and evidence["verified"]
    assert evidence["control"]=="x" and "X7" not in str(evidence)
    assert driver.events==[("new","")]


@pytest.mark.parametrize("bad",["host","disabled","button","raw","wrongtype"])
def test_unknown_method_or_untrusted_scope_is_refused_before_effect(tmp_path,bad):
    c=launch(tmp_path)
    data=dict(id="x",role="field",name="Code",value="C7",confirmed=True,cua=True)
    if bad=="host":
        c.source.desktop="Default"
    if bad=="disabled":
        c.source.private_input=False
    if bad=="button":
        data.update(id="s",role="save",name="",value="")
    if bad=="raw":
        data.update(x=54,y=20)
    if bad=="wrongtype":
        data.update(cua=1)
    with pytest.raises(ValueError):
        c.cmd("record",**data)
    assert c.s.driver.events==[("new","")] and c.s.stage=="teach"


def test_ambiguous_delivery_stops_without_native_fallback(tmp_path):
    c=launch(tmp_path)
    log=[]
    def interrupted(*args,**kwargs):
        log.append(args)
        kwargs["trace"].append("click")
        raise RuntimeError("lost")
    c.s.driver.perform_cua=interrupted
    with pytest.raises(RuntimeError):
        c.cmd("record",id="x",role="field",name="Code",value="XYZ",confirmed=True,cua=True)
    assert len(log)==1 and c.s.driver.events==[("new","")]
    assert c.s.note=="UNVERIFIED"
    evidence=c.s.status()["state"]["cua_trace"][-1]
    assert evidence["tools"]==["click"] and not evidence["verified"]


@pytest.mark.parametrize("phase",["reopen","before_execute","missing_sdk"])
def test_cua_plan_checks_channel_before_issuing_any_action(tmp_path,monkeypatch,phase):
    from packages.openjiuwen_legacy_mcp import private_cua
    c=launch(tmp_path)
    driver=c.s.driver
    def gesture(ident,value,*,desktop,gate,stopped,trace):
        trace.extend(["click","type_text"])
        driver.form[ident]=value
    driver.perform_cua=gesture
    c.cmd("record",id="x",role="field",name="Code",value="QA-A",cua=True,confirmed=True)
    c.cmd("record",id="y",role="field",name="City",value="Shanghai",confirmed=True)
    c.cmd("record",id="s",role="save",name="",value="",confirmed=True)
    c.cmd("publish",reference=0,table="t",columns=[0,1],confirmed=True)
    target=c.s.driver
    target.perform_cua=gesture
    preview=c.preview(A)
    assert preview["token"]
    if phase=="missing_sdk":
        def missing():
            raise private_cua.CuaRefused("cua_unavailable")
        monkeypatch.setattr(private_cua,"preflight",missing)
    else:
        c.source.private_input=False
    if phase=="reopen":
        c.s.close()
        c.reopen()
        out=c.preview(A)
        assert not out["token"] and out["rows"][0]["status"]=="POLICY"
    else:
        with pytest.raises(ValueError,match="POLICY"):
            c.cmd("execute",confirmed=True,token=preview["token"])
    assert not target.events and not c.s.marker.exists() and not c.s.journal.rows()
    assert c.s.stage=="ready"
