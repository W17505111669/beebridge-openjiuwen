"""The trial never infers posting from input or a banner."""
from copy import deepcopy
import json
import pytest
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger


class Example:
    application="program:inventory.exe"
    tag="inventory"
    title="Inventory Maintenance"
    instance="test-run-1"
    version="1"*64
    sample={"reference":"101","description":"Widget","price":"10"}
    def __init__(self):
        self.rows=[]
        self.sent=[]
        self.bad=""
        self.changed=False
        self.launched=1

    def key(self,v):return v["reference"]
    def validate(self,v):return int(v["price"])*100
    def observe(self):return {"changed":self.changed}
    def records(self):
        if self.bad=="unclear" and self.sent:
            raise ValueError
        return deepcopy(self.rows)
    def matches(self,r,v):return r["values"]==v
    def enter(self,values,effect,ticket):
        def add():
            self.sent.append("open")
            if self.bad=="version":
                self.version="2"*64
            if self.bad=="disconnect":
                raise TimeoutError
        def commit():
            self.sent.append("submit")
            if self.bad!="banner":
                self.rows.append({"id":"A","values":dict(values)})
        effect("open",add)
        effect("record",commit,save=True)
        if self.bad=="twice":
            effect("again",commit,save=True)
    def restart(self):
        self.launched+=1
        if self.bad=="wrong":
            self.rows[0]["values"]["description"]="wrong"
        if self.bad=="duplicate":
            self.rows*=2
        if self.bad=="vanished":
            self.rows.clear()
        if self.bad=="replaced":
            self.instance="other"
        if self.bad=="missing-ticket":
            self.rows[0]["id"]=""


@pytest.fixture
def session(tmp_path):
    from packages.swarm_agents.business_pilot import BusinessPilot
    target=Example()
    service=BusinessPilot(tmp_path,target,AuditLedger(tmp_path/"audit_ledger.json"),lambda:50000)
    return service,target


def test_pos_receipt_never_echoes_link_as_a_target_value(tmp_path):
    from packages.swarm_agents.business_pilot import BusinessPilot
    class Register(Example):
        tag="pos"
        title="SCBCarnivalPPPOS"
        sample=dict(reference="BB-POS-001",cash="20.00",clams="2",crab_cake="1")
        def validate(self,v):return 1300
        def matches(self,row,v):return row["values"]=={k:s for k,s in v.items() if k!="reference"}
        def restart(self):
            self.rows[0]["values"].pop("reference")
            self.rows[0]["id"]="1002"
    t=Register()
    service=BusinessPilot(tmp_path,t,AuditLedger(tmp_path/"audit_ledger.json"),lambda:50000)
    done=service.execute(t.sample,service.preview(t.sample)["token"],True)
    assert done["verified"] and done["reference"]=="BB-POS-001" and done["ticket"]=="1002"
    assert done["readback"]==dict(clams="2",crab_cake="1",cash="20.00")
    assert service.preview(t.sample)["reason"]=="DUPLICATE"


def test_full_trial_is_sealed_after_reopen_only(session):
    s,t=session
    p=s.preview(t.sample)
    assert p["allowed"] and not t.sent
    response=s.execute(t.sample,p["token"],True)
    assert response["status"]=="VERIFIED" and response["verified"] is True
    assert t.launched==2 and t.sent==["open","submit"] and response["save_attempts"]==1
    assert response["readback"]==t.sample and response["ticket"]=="A"
    assert response["audit_sha256"].startswith("sha256:") and s.ledger.verify_audit_chain()
    assert response["before"]==0 and response["after"]==1 and response["action_id"]==response["steps"][-1]["action_id"]
    assert len({r["action_id"] for r in response["steps"]})==2
    assert s.preview(t.sample)["reason"]=="DUPLICATE"
    assert s.preview(t.sample|{"description":"other"})["reason"]=="CONFLICT"
    assert s.preview(t.sample|{"reference":"102"})["allowed"] is False
    with pytest.raises(ValueError):
        s.execute(t.sample,p["token"],True)
    assert t.sent==["open","submit"]


@pytest.mark.parametrize("keep",[0,1])
@pytest.mark.parametrize("when",["seal","duplicate"])
def test_complete_audit_required_even_when_prefix_is_valid(session,monkeypatch,keep,when):
    service,t=session
    path=service.ledger.ledger_path
    original=service.ledger.seal
    def truncate():
        chain=json.loads(path.read_text(encoding="utf8"))
        assert len(chain)==2
        path.write_text(json.dumps(chain[:keep]),encoding="utf8")
    def incomplete(bundle):
        result=original(bundle)
        if len(service.ledger.list_bundles())==2:
            truncate()
        return result
    if when=="seal":
        monkeypatch.setattr(service.ledger,"seal",incomplete)
    result=service.execute(t.sample,service.preview(t.sample)["token"],True)
    if when=="duplicate":
        assert result["verified"]
        truncate()
    else:
        assert not result["verified"]
    assert service.preview(t.sample)["reason"]=="PENDING"
    assert t.sent==["open","submit"]


@pytest.mark.parametrize("fault",["version","disconnect","twice","wrong","banner","duplicate","vanished","replaced","missing-ticket","unclear"])
def test_unknown_or_conflicting_record_cannot_complete_or_retry(session,fault):
    s,t=session
    token=s.preview(t.sample)["token"]
    t.bad=fault
    r=s.execute(t.sample,token,True)
    assert not r["verified"] and r["status"]!="VERIFIED"
    assert t.sent.count("submit")<=1
    if fault in ("disconnect","version"):
        assert t.sent==["open"]
    t.bad=""
    assert not s.preview(t.sample)["allowed"]
    assert not s.preview(t.sample|{"reference":"102"})["allowed"]
    assert not r["audit_sha256"] or s.ledger.verify_audit_chain()


@pytest.mark.parametrize("change",["target","content","confirm","new","existing","policy","preview","corrupt"])
def test_stale_or_unapproved_never_sends(session,change):
    s,t=session
    p=s.preview(t.sample)
    values=dict(t.sample)
    if change=="target":
        t.instance="second-run"
    if change=="content":
        values["description"]="other"
    if change=="new":
        t.changed=True
    if change=="existing":
        t.rows=[{"id":"Q","values":values}]
    if change=="policy":
        s.threshold=lambda:0
    if change=="preview":
        s.preview(t.sample)
    if change=="corrupt":
        p["token"]="f"*64
    with pytest.raises(ValueError):
        s.execute(values,p["token"],change!="confirm")
    assert not t.sent


def test_threshold_never_lowered_by_assistant(session):
    s,t=session
    assert not s.preview(t.sample|{"price":"50000"})["allowed"]
    assert not t.sent


def test_unreadable_register_is_diagnosed_without_logging_content(session, caplog):
    service,target=session
    def unreadable():
        raise OSError("private synthetic record")
    target.records=unreadable
    plan=service.preview(target.sample)
    assert plan["reason"]=="UNAVAILABLE" and not plan["allowed"] and not plan["token"]
    assert not target.sent and "OSError" in caplog.text and "private synthetic record" not in caplog.text
