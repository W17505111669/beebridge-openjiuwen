"""A name-independent surface simulates lost responses and hostile readbacks."""
from copy import deepcopy
import json
import pytest
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.swarm_agents.nocode import Studio


def control(id,label,kind="text",value=""):
    return dict(id=id,label=label,kind=kind,value=value,options=[],enabled=True)


class Surface:
    def __init__(self):
        self.rows=[]
        self.events=[]
        self.fail=""
        self.title="Untitled"
        self.restart()

    def scan(self):
        controls=[control("new","New entry","button")]
        if self.form is not None:
            controls=[control(k,k,value=v) for k,v in self.form.items()]
            controls.append(control("s","Save","button"))
        return deepcopy(dict(title=self.title,controls=controls,tables=[dict(
            id="t",label="All",headers=["Code","City"],complete=self.fail!="partial",rows=self.rows)]))

    def perform(self,id,value):
        self.events.append((id,value))
        if id=="new":
            self.form={"x":"","y":""}
        elif id=="s":
            row=list(self.form.values())
            if self.fail!="banner":
                self.rows.append(row)
            if self.fail=="two":
                self.rows.append(row)
            if self.fail=="changed":
                self.rows[-1][-1]="X"
            if self.fail=="other":
                self.rows[0][-1]="X"
            if self.fail=="lost":
                raise TimeoutError
            self.form=None
        else:
            self.form[id]=value
            if self.fail=="early":
                self.rows.append(list(self.form.values()))

    def restart(self):
        self.form=None

    def close(self):
        self.restart()


class Provider:
    apps=[dict(id="f"*64,version="f"*64,name="local",kind="desktop")]
    def __init__(self):self.apps_by_root={}
    def catalog(self):return deepcopy(self.apps)
    def create(self,app,directory):
        return self.apps_by_root.setdefault(directory,Surface())


class Case:
    def __init__(self,tmp):
        self.root=tmp
        self.source=Provider()
        self.limit=50000
        self.reopen()

    def reopen(self):
        self.s=Studio(self.root,self.source,AuditLedger(self.root/"audit_ledger.json"),lambda:self.limit)
        return self.cmd("open",app="f"*64,confirmed=True)

    def cmd(self,action,**kw):
        if action!="open":
            kw.setdefault("rev",self.s.status()["state"]["rev"])
        return self.s.command(dict(action=action,**kw))

    def teach(self):
        for id,role,name,value in [("new","open","",""),("x","field","Code","QA-A"),
                                   ("y","field","City","Shanghai"),("s","save","","")]:
            self.cmd("record",id=id,role=role,name=name,value=value,confirmed=True)

    def ready(self):
        self.teach()
        self.cmd("publish",reference=0,table="t",columns=[0,1],confirmed=True)
        self.target=self.s.driver

    def preview(self,*rows):
        return self.cmd("preview",rows=list(rows))["preview"]

    def post(self,*rows):
        p=self.preview(*rows)
        assert p["token"],p
        return self.cmd("execute",confirmed=True,token=p["token"])["results"]


A={"Code":"QA-0001","City":"Wuhan"}
B={"Code":"QA-0002","City":"Nanjing"}


def test_teach_publish_batch_duplicate_reopen(tmp_path):
    c=Case(tmp_path)
    c.ready()
    assert not c.target.rows
    p=c.preview(A)
    assert not c.target.events and p["rows"][0]["status"]=="READY"
    rows=c.post(A)
    assert rows[0]["verified"] and rows[0]["readback"]==A and rows[0]["audit_sha256"]
    c.s.close()
    c.reopen()
    assert not c.preview(A)["token"] and c.preview(A)["rows"][0]["status"]=="DUPLICATE"
    assert c.preview({**A,"City":"Other"})["rows"][0]["status"]=="CONFLICT"
    r=c.post(A,B,B)
    assert [x["status"] for x in r]==["DUPLICATE","VERIFIED","DUPLICATE"]
    assert c.target.rows==[list(A.values()),list(B.values())]
    assert sum(k=="s" for k,v in c.target.events)==2
    assert len(c.cmd("recheck")["state"]["history"])==2
    assert c.s.status()["state"]["history"][0]["reference"]==A["Code"]


def test_quantity_and_unit_price_cannot_hide_behind_alias():
    from packages.swarm_agents.nocode_rules import identify, validate
    q=identify(control("a","Quantity"),"field","Count","3")
    p=identify(control("b","Unit price"),"field","Rate","2.50")
    validate([q,p],{"Count":"3","Rate":"2.50"},100,"desktop.auto.practice")
    with pytest.raises(ValueError):
        validate([q,p],{"Count":"4","Rate":"30"},100,"desktop.auto.practice")
    with pytest.raises(ValueError):
        identify(control("m","Payment amount"),"field","Note","1.00")


@pytest.mark.parametrize("fault",["two","changed","lost","early","banner","other"])
def test_uncertain_result_freezes_all_later_attempts(tmp_path,fault):
    c=Case(tmp_path)
    c.ready()
    c.post(A)
    c.target.fail=fault
    rows=c.post(B,dict(B,Code="QA-0003"))
    assert rows[0]["status"]=="UNVERIFIED" and not rows[0]["verified"]
    assert rows[1]["status"]=="STOPPED"
    writes=list(c.target.events)
    c.s.close()
    assert c.reopen()["state"]["stage"]=="blocked"
    with pytest.raises(ValueError):
        c.preview(B)
    assert c.target.events==writes


@pytest.mark.parametrize("bad",["approval","extra","empty","secret","conflict","incomplete"])
def test_restricted_input_never_writes(tmp_path,bad):
    c=Case(tmp_path)
    c.ready()
    values=[A]
    if bad=="approval":
        c.limit=0
    if bad=="extra":
        values=[dict(A,unknown="X")]
    if bad=="empty":
        values=[dict(A,Code=" ")]
    if bad=="secret":
        values=[dict(A,City="approve payment")]
    if bad=="conflict":
        values=[A,dict(A,City="Other")]
    if bad=="incomplete":
        c.target.fail="partial"
    try:
        assert not c.preview(*values)["token"]
    except ValueError:
        assert c.s.status()["state"]["stage"]!="map"
    assert not c.target.events


@pytest.mark.parametrize("change",["stale","table","threshold","title","confirm","rev","command"])
def test_strict_snapshot_and_payload(tmp_path,change):
    c=Case(tmp_path)
    c.ready()
    req=dict(token=c.preview(A)["token"],confirmed=True)
    if change=="stale":
        c.preview(B)
    if change=="table":
        c.target.rows.append(list(B.values()))
    if change=="threshold":
        c.limit=10
    if change=="title":
        c.target.title="Other"
    if change=="confirm":
        req["confirmed"]=1
    if change=="rev":
        req["rev"]="stale"
    if change=="command":
        req["script"]="noop"
    with pytest.raises(ValueError):
        c.cmd("execute",**req)
    assert not c.target.events


def test_missing_tail_must_block(tmp_path):
    c=Case(tmp_path)
    c.ready()
    c.post(A)
    ledger=tmp_path/"audit_ledger.json"
    ledger.write_text(json.dumps(json.loads(ledger.read_text("utf8"))[:-1]),encoding="utf8")
    c.s.close()
    assert c.reopen()["state"]["stage"]=="blocked"
    assert not any(x["verified"] for x in c.s.status()["state"]["history"])


def test_wrong_mapping_and_hidden_danger(tmp_path):
    c=Case(tmp_path)
    c.teach()
    with pytest.raises(ValueError):
        c.cmd("publish",reference=0,table="t",columns=[1,0],confirmed=True)
    assert c.cmd("reset",confirmed=True)["state"]["stage"]=="teach"
    with pytest.raises(ValueError):
        c.cmd("record",id="new",name="",value="",role="save",confirmed=True)
    assert not c.s.driver.events


@pytest.mark.parametrize("role,label", [
    ("open","Click Save"),("save","Save and pay"),("open","Delete everything"),
    ("save","Save and send"),("save","提交并付款"),("save","Approve")])
def test_never_authorize_compound_side_effects(role,label):
    from packages.swarm_agents.nocode_rules import button
    assert not button(label,role)


@pytest.mark.parametrize("value",["50,000","5e4","５００００","50000.00000","￥50000","Clear all"])
def test_ambiguous_numeric_forms_and_dangerous_values(tmp_path,value):
    c=Case(tmp_path)
    c.ready()
    assert not c.preview(dict(A,City=value))["token"]
    assert not c.target.events


def test_partial_batch_preserves_original_document_ids(tmp_path):
    c=Case(tmp_path)
    c.ready()
    c.post(A)
    c.target.fail="lost"
    lost,=c.post(B)
    assert lost["run_id"] and not lost["verified"]
    c.s.close()
    state=c.reopen()["state"]
    assert state["stage"]=="blocked"
    assert {r["reference"] for r in state["history"]}=={A["Code"],B["Code"]}
    assert all(not r["verified"] for r in state["history"])


def test_changed_application_cannot_reuse_a_receipt(tmp_path):
    c=Case(tmp_path)
    c.ready()
    c.post(A)
    c.target.title="Different program"
    assert c.cmd("recheck")["state"]["stage"]=="blocked"


def test_equal_demo_values_cannot_certify_swapped_columns():
    from packages.swarm_agents import nocode_rules as rules
    steps=[rules.identify(control(k,k),"field",k,"identical") for k in ("x","y")]
    table=dict(id="t",headers=["X","Y"],rows=[])
    with pytest.raises(ValueError):
        rules.mapping(table,dict(table,rows=[["identical","identical"]]),steps,
                      dict(x="identical",y="identical"),0,[1,0])


def test_detail_rows_must_have_fixed_independent_cells():
    from packages.swarm_agents import nocode_rules as rules
    sample={"Code":"QA-7","明细1数量":"3","明细2数量":"4"}
    steps=[rules.identify(control(str(i),name),"field",name,value)
           for i,(name,value) in enumerate(sample.items())]
    rules.validate(steps,sample,50000,"desktop.auto")
    initial=dict(id="t",headers=list(sample),rows=[])
    filled=dict(initial,rows=[list(sample.values())])
    plan=rules.mapping(initial,filled,steps,sample,0,[0,1,2])
    assert rules.decode(plan,filled["rows"][0])==sample
    with pytest.raises(ValueError):
        rules.validate(steps+[steps[1]],sample,50000,"desktop.auto")
