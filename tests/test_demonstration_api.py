"""The launcher grants read-only capability. No endpoint can choose a native PID."""
from types import SimpleNamespace
import pytest
from filelock import FileLock, Timeout
from test_order_batch import pilot as pilot
from test_plans_api import office as office
from test_plan_desktop import register
from apps.ops_console.backend import api
from packages.swarm_agents import plan_rules

BASE="/api/plans/demo"


@pytest.mark.parametrize("mode",["step","continuous"])
def test_observation_to_draft_round_trip_through_routes(office,monkeypatch,mode):
    from test_desktop_demonstration import Driver,HEAD,CARRIER,KEYS
    from apps.ops_console.backend.routers import demonstrations as d
    from packages.openjiuwen_legacy_mcp import desktop_demonstration as engine
    from packages.swarm_agents.plan_rules import Flow,compile_desktop
    c=office.client
    register("shipping")
    driver=Driver()
    monkeypatch.setattr(engine,"Native",lambda _:driver)
    d.install(api.RUNTIME_DIR,engine.Practice("studio-shipping","^Desk$",14,100.0,"FormLabPro.exe"))
    def post(path,**body):
        response=c.post(BASE+"/"+path,json=body)
        assert response.status_code==200,response.text
        for value in [*HEAD.values(),*CARRIER.values()]:
            assert value not in response.text
        return response.json()
    try:
        state=post("start",mode=mode,consent=True)
        token=state["token"]
        for action in KEYS:
            if mode=="step":
                post("command",token=token,revision=state["revision"],op="arm",action=action)
            driver.focus(True)
            driver.advance(action)
            state=post("status",token=token)
            if mode=="step":
                driver.focus(False)
                pending=post("status",token=token)
                state=post("command",token=token,revision=pending["revision"],op="confirm")
        assert state["state"]=="review" and driver.closed
        merged=post("command",token=token,revision=state["revision"],op="merge",index=0)
        assert len(merged["steps"])==6
        draft=post("draft",token=token,revision=merged["revision"],reviewed=True,declare_save=True,wait_s=3)
        assert draft["flow"]["target"]=="" and not c.get("/api/plans").json()["items"]
        flow=Flow.model_validate(draft["flow"]|dict(target="new-test"))
        compiled=compile_desktop(flow,dict(shipment_no="NEW001",recipient="新公司",city="宁波",
                                          carrier="晨星运输",tracking_no="0000004702"))
        assert [s["wait_s"] for s in compiled]==[0,3,3]
        assert compiled[1]["params"]["运单号"]=="0000004702"
        assert not office.calls
    finally:
        d.uninstall()


def test_no_demonstration_without_registered_isolation(office,monkeypatch):
    res=office.client.get(BASE)
    assert res.status_code==200 and res.json()==dict(available=False,target="")
    assert office.client.post(BASE+"/start",json=dict(mode="continuous",consent=True)).status_code==409
    assert office.client.post(BASE+"/start",json=dict(mode="step",consent=True,pid=1)).status_code==422
    for action in ["start","command","status","draft"]:
        assert office.client.post(BASE+"/"+action,headers={"X-API-Key":"bad"},json={}).status_code in (401,403)
    assert not office.calls


@pytest.fixture
def practice(office, monkeypatch):
    from apps.ops_console.backend.routers import demonstrations as d
    register("shipping")
    class Recorder:
        closed=False
        fail=False
        def __init__(self,practice,mode):
            self.mode=mode
            self.state="review"
            made.append(self)
        def status(self):
            if self.fail:
                raise ValueError("customer-private-sentinel")
            return dict(mode=self.mode,state=self.state,reason="",revision=2,expected="",can_resume=False,
                        can_undo=False,steps=[dict(action="fill",fields=["recipient"],window="current",confirmed=True)])
        def command(self,op,**kw):
            assert op in ("pause","discard")
            return self.status()
        def flow(self,**kw):
            assert kw["reviewed"] and kw["declare_save"] and kw["revision"]==2
            return plan_rules._template("shipping")
        def close(self):
            self.closed=True
    made=[]
    monkeypatch.setattr(d,"_recorder",Recorder)
    trust=SimpleNamespace(target="studio-shipping",pattern="^Desk$")
    d.install(api.RUNTIME_DIR,trust)
    try:
        yield office.client,made,d
    finally:
        d.uninstall()


def start(client):
    res=client.post(BASE+"/start",json=dict(mode="step",consent=True))
    assert res.status_code==200,res.text
    return res.json()["token"]


def test_private_session_explicit_review_and_no_execution(practice):
    c,made,d=practice
    assert c.get(BASE).json()==dict(available=True,target="studio-shipping")
    assert c.post(BASE+"/start",json=dict(mode="step",consent=False)).status_code==422 and not made
    token=start(c)
    assert c.post(BASE+"/start",json=dict(mode="step",consent=True)).status_code==409 and len(made)==1
    with pytest.raises(Timeout):
        with FileLock(str(api.RUNTIME_DIR/"desktop-interaction.lock"),timeout=0):
            pass
    assert c.post(BASE+"/status",json={"token":"e"*64}).status_code==409
    assert c.post(BASE+"/command",json=dict(token=token,revision=2,op="save")).status_code==422
    assert c.post(BASE+"/command",json=dict(token=token,revision=1,op="pause")).status_code==409
    assert c.post(BASE+"/command",json=dict(token=token,revision=2,op="pause")).status_code==200
    review=dict(token=token,revision=2,reviewed=True,declare_save=True,wait_s=5)
    for diff in ({"reviewed":False},{"declare_save":False},{"wait_s":31},{"target":"other"},{"approved":True}):
        assert c.post(BASE+"/draft",json=review|diff).status_code==422
    assert c.post(BASE+"/draft",json=review|{"revision":1}).status_code==409
    result=c.post(BASE+"/draft",json=review)
    assert result.status_code==200 and made[0].closed
    assert result.json()["flow"]["target"]==""
    assert [i["code"] for i in result.json()["issues"]]==["target_required"]
    assert c.get("/api/plans").json()=={"items":[]}
    assert c.post(BASE+"/draft",json=review).status_code==409
    with FileLock(str(api.RUNTIME_DIR/"desktop-interaction.lock"),timeout=0):
        pass


def test_public_mode_cannot_borrow_the_practice_grant(practice,monkeypatch):
    client,made,d=practice
    monkeypatch.setattr(api,"_is_public_demo_mode",lambda:True)
    assert not client.get(BASE).json()["available"]
    assert client.post(BASE+"/start",json=dict(mode="step",consent=True)).status_code==409
    assert not made


def test_only_one_racing_start_can_hold_the_desktop(practice):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    client,made,d=practice
    barrier=Barrier(4)
    def race(_):
        barrier.wait(timeout=8)
        return client.post(BASE+"/start",json=dict(mode="continuous",consent=True)).status_code
    with ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(race,range(4)))==[200,409,409,409]
    assert len(made)==1


def test_unknown_metadata_never_reaches_the_browser(practice,monkeypatch):
    c,made,d=practice
    token=start(c)
    raw=made[0].status()
    raw["steps"][0]["secret"]="sensitive-test-string"
    monkeypatch.setattr(made[0],"status",lambda:raw)
    response=c.post(BASE+"/status",json=dict(token=token))
    assert response.status_code==409 and made[0].closed and "sensitive-test-string" not in response.text


@pytest.mark.parametrize("loss",["discard","expired","error","registration","lock"])
def test_abandoned_or_uncertain_session_discards_observations(practice,monkeypatch,loss):
    c,made,d=practice
    if loss=="lock":
        with FileLock(str(api.RUNTIME_DIR/"desktop-interaction.lock")):
            assert c.post(BASE+"/start",json=dict(mode="step",consent=True)).status_code==409
            assert not made
        return
    token=start(c)
    if loss=="discard":
        assert c.post(BASE+"/command",json=dict(token=token,op="discard")).status_code==200
    if loss=="expired":
        monkeypatch.setattr(d,"_now",lambda:10**15)
    if loss=="error":
        made[0].fail=True
    if loss=="registration":
        monkeypatch.setattr(d,"_binding",lambda p:"changed")
    response=c.post(BASE+"/status",json=dict(token=token))
    assert response.status_code==409 and made[0].closed and "customer-private" not in response.text
    with FileLock(str(api.RUNTIME_DIR/"desktop-interaction.lock"),timeout=0):
        pass
