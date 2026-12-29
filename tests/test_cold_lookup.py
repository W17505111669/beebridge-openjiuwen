"""Only approved ledger navigation may participate in two cold reads."""
import pytest
from tests.test_nocode import Case, Surface, control, A


def routed(tmp_path,monkeypatch):
    original=Surface.scan
    def scan(self):
        base=original(self)
        if getattr(self,"viewing",False):
            if self.fail=="changed":
                base['tables'][0]['rows'].append(["extra","row"])
            if self.fail=="hidden":
                base['tables'][0]["complete"]=False
            return dict(base,controls=[],title="Register")
        return dict(base,controls=base["controls"]+[control("view","View records","button")],tables=[])
    def restart(self):
        self.form=None
        self.viewing=False
    def press(self,id,role,*,desktop,gate,stopped,trace):
        assert gate.started and not stopped()
        trace.extend(["click"])
        if role=="lookup":
            assert self.form is None and id=="view"
            self.events.append(("view",""))
            self.viewing=True
        elif role=="save":
            self.perform(id,"")
        else:
            raise AssertionError()
    monkeypatch.setattr(Surface,"scan",scan)
    monkeypatch.setattr(Surface,"restart",restart)
    monkeypatch.setattr(Surface,"perform_button",press,raising=False)
    c=Case(tmp_path)
    c.source.desktop="BeeStudio_"+"3"*32
    c.source.private_input=True
    return c


def test_read_only_route_is_confirmed_and_replayed_after_cold_save(tmp_path,monkeypatch):
    c=routed(tmp_path,monkeypatch)
    bound=c.cmd("lookup",id="view",confirmed=True)["state"]
    assert bound["ledger_route"]["checked"] and not c.s.driver.viewing
    assert len(bound["tables"])==1 and len(bound["tables"][0]["headers"])==2
    c.ready()
    assert c.s.plan["route"]["id"]=="view"
    result=c.post(A)[0]
    assert result["verified"] and result["readback"]==A
    assert c.target.events.count(("s",""))==1
    assert c.target.events.count(("view",""))>=3
    assert c.preview(A)["rows"][0]["status"]=="DUPLICATE"
    assert c.cmd("recheck")["state"]["history"][0]["verified"]
    assert not c.target.viewing
    c.s.close()
    assert c.reopen()["state"]["ledger_route"]["checked"]


@pytest.mark.parametrize("failure",["unconfirmed","wrong_target","unavailable","hidden","in_progress"])
def test_bad_route_never_sends_a_save(tmp_path,monkeypatch,failure):
    c=routed(tmp_path,monkeypatch)
    driver=c.s.driver
    if failure=="in_progress":
        c.cmd("record",id="new",role="open",name="",value="",confirmed=True)
    if failure=="hidden":
        driver.fail="hidden"
    if failure=="unavailable":
        c.source.private_input=False
    with pytest.raises(ValueError):
        c.cmd("lookup",id="new" if failure=="wrong_target" else "view",confirmed=failure!="unconfirmed")
    assert not any(id=="s" for id,_ in driver.events)
    assert ("view","") not in driver.events or failure=="hidden"
    assert not c.s.marker.exists()


def test_stale_view_data_blocks_submission_before_reservation(tmp_path,monkeypatch):
    c=routed(tmp_path,monkeypatch)
    c.cmd("lookup",id="view",confirmed=True)
    c.ready()
    p=c.preview(A)
    assert p["token"]
    c.target.fail="changed"
    with pytest.raises(ValueError):
        c.cmd("execute",token=p["token"],confirmed=True)
    assert ("s","") not in c.target.events and not c.s.marker.exists()


@pytest.mark.parametrize("reason",["native_unexpected_dialog","native_unsafe"])
def test_postcommit_controls_are_not_the_persistence_oracle(tmp_path,monkeypatch,reason):
    c=routed(tmp_path,monkeypatch)
    original=Surface.scan
    press=Surface.perform_button
    restart=Surface.restart
    def scan(self):
        if getattr(self,"popup",False):
            raise ValueError(reason)
        return original(self)
    def act(self,ident,role,**kw):
        press(self,ident,role,**kw)
        self.popup=role=="save"
    def cold(self):
        restart(self)
        self.popup=False
    monkeypatch.setattr(Surface,"scan",scan)
    monkeypatch.setattr(Surface,"restart",cold)
    monkeypatch.setattr(Surface,"perform_button",act)
    monkeypatch.setattr(Surface,"button_capable",lambda self,key:key=="s",raising=False)
    c.cmd("lookup",id="view",confirmed=True)
    c.ready()
    assert c.s.teaching_save["persisted"] and c.s.teaching_save["checks"]==2
    assert not c.s.teaching_save["observed"]
    assert c.post(A)[0]["verified"]
    assert c.target.events.count(("s",""))==1


def test_failed_lookup_after_verified_run_invalidates_cached_evidence(tmp_path,monkeypatch):
    c=routed(tmp_path,monkeypatch)
    c.cmd("lookup",id="view",confirmed=True)
    c.ready()
    assert c.post(A)[0]["verified"]
    c.target.fail="hidden"
    with pytest.raises(ValueError):
        c.preview(A)
    s=c.s.status()["state"]
    assert s["stage"]=="blocked" and not s["ledger_route"]["checked"] and not c.s.pending
    assert not any(h["verified"] for h in s["history"])
    assert c.cmd("scan")["state"]["stage"]=="blocked"
    assert c.target.events.count(("s",""))==1


def test_pending_marker_on_open_never_runs_navigation(tmp_path,monkeypatch):
    c=routed(tmp_path,monkeypatch)
    c.cmd("lookup",id="view",confirmed=True)
    c.ready()
    c.s.marker.write_text('{"run_id":"r","reference":"a"}',encoding="utf8")
    before=list(c.target.events)
    c.s.close()
    out=c.reopen()["state"]
    assert out["stage"]=="blocked" and not out["ledger_route"]["checked"]
    assert c.target.events==before


def test_mismatching_second_read_cannot_be_accepted_by_publishing_again(tmp_path,monkeypatch):
    scan=Surface.scan
    tag=["first"]
    def extra(self):
        screen=scan(self)
        screen["tables"][0]["headers"].append("Category")
        for row in screen["tables"][0]["rows"]:
            row.append(tag[0])
        return screen
    monkeypatch.setattr(Surface,"scan",extra)
    c=Case(tmp_path)
    c.teach()
    start=c.s.rev
    restart=c.s.driver.restart
    def change():
        restart()
        tag[0]="different"
    c.s.driver.restart=change
    for _ in range(2):
        with pytest.raises(ValueError):
            c.cmd("publish",reference=0,columns=[0,1],table="t",confirmed=True)
    assert c.s.note=="UNVERIFIED" and c.s.rev!=start and not c.s.file.exists()


def test_lookup_is_not_ordinary_navigation(tmp_path,monkeypatch):
    c=routed(tmp_path,monkeypatch)
    with pytest.raises(ValueError):
        c.cmd("record",role="open",id="view",name="",value="",confirmed=True)
    assert not c.s.driver.events
