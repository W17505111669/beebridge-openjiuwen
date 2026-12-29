"""No process or network needed. UI semantics only, including irreversible ambiguous outcomes."""
from copy import deepcopy
import json

import pytest

from tests.test_nocode import Case, control, A, B as B
from packages.swarm_agents import nocode_adapter as adapter


def test_single_auto_proposal_is_not_a_capability(tmp_path):
    c=Case(tmp_path)
    c.teach()
    state=c.s.status()["state"]
    p=state["proposal"]
    assert (p["columns"],p["reference"],p["table"],p["lines"],p["mode"])==([0,1],0,"t",1,"record")
    assert not c.s.plan and c.s.stage=="map" and len(p["proof"])==64
    for mutation in [dict(proposal="0"*64),dict(reference=1),dict(columns=[1,0]),dict(confirmed=False)]:
        req=dict(proposal=p["proof"],columns=p["columns"],table=p["table"],reference=0,confirmed=True)
        with pytest.raises(ValueError):
            c.cmd("publish",**(req|mutation))
    state=c.cmd("publish",proposal=p["proof"],table="t",reference=0,columns=[0,1],confirmed=True)["state"]
    assert not state["adapter"]["verified"] and state["adapter"]["checks"]==0
    assert c.post(A)[0]["verified"] is True
    assert "Shanghai" not in c.s.file.read_text("utf8")
    assert c.s.status()["state"]["adapter"]["verified"]
    c.s.close()
    assert c.reopen()["state"]["adapter"]["checks"]==1


def test_unknown_mapping_remains_manual(tmp_path):
    c=Case(tmp_path)
    c.teach()
    base,after=c.s.origin,c.s.screen
    after["tables"][0]["headers"].append("Copy")
    base["tables"][0]["headers"].append("Copy")
    after["tables"][0]["rows"][0].append("Shanghai")
    assert adapter.propose(base,after,c.s.steps,c.s.sample,c.s.app) is None


def test_joined_lists_require_unique_delimiters(tmp_path):
    c=Case(tmp_path)
    c.teach()
    base,after=c.s.origin,c.s.screen
    base["tables"][0].update(headers=["Line"])
    second=after["tables"][0]
    second.update(headers=["Line"],rows=[["QA-A | Shanghai"]])
    p=adapter.propose(base,after,c.s.steps,c.s.sample,c.s.app)
    assert p and p["columns"]==[0,0]
    second["rows"]=[["QA-A|Shanghai|QA-A"]]
    assert not adapter.propose(base,after,c.s.steps,c.s.sample,c.s.app)


def test_no_demo_commit_if_original_scope_incomplete(tmp_path):
    c=Case(tmp_path)
    c.s.origin["tables"][0]["complete"]=False
    c.s.driver.fail="partial"
    c.cmd("scan")
    with pytest.raises(ValueError):
        c.teach()
    assert "s" not in [k for k,v in c.s.driver.events]


def test_failed_recheck_never_replays_cached_verified_results(tmp_path):
    c=Case(tmp_path)
    c.ready()
    assert c.post(A)[0]["verified"]
    def unavailable():raise RuntimeError("offline")
    c.s.driver.restart=unavailable
    with pytest.raises(ValueError):
        c.cmd("recheck")
    state=c.s.status()["state"]
    assert state["stage"]=="blocked" and not state["adapter"]["verified"]
    assert all(not r["verified"] for r in state["history"])


class LineWindow:
    fields=["Doc","First","Qty A","Second","Qty B"]
    demo=["S-1","Orange","1","Pear","2"]
    def __init__(self):
        self.rows=[]
        self.saved=0
        self.bad=""
        self.starts=0
        self.restart()

    def restart(self):
        self.starts+=1
        self.data=[""]*5
        if self.bad=="late" and self.saved:
            if hasattr(self,"read_once"):
                self.rows.pop()
            self.read_once=True

    def close(self):self.data=[]

    def scan(self):
        controls=[]
        for i,v in enumerate(self.data):
            row=(i+1)//2
            label="Reference" if not i else "Item" if i%2 else "Quantity"
            field=control(str(i),label if not i else f"Grid [{row}] {label}",value=v)
            if i:
                field["cell"]=dict(row=row,column=1 if i%2 else 2,header=label)
            controls.append(field)
        controls.append(control("commit","Save","button"))
        return dict(title="Form",controls=controls,tables=[dict(id="grid",label="History",complete=True,
                    headers=["Document","Unit","Count","Remarks"],rows=deepcopy(self.rows))])

    def perform(self,k,v):
        if k!="commit":
            self.data[int(k)]=v
            return
        self.saved+=1
        ref,a,b,c,d=self.data
        more=[[ref,a,b,"original"],[ref,c,d,"original"]]
        if self.bad=="wrong":
            more[1][1]="Other"
        if self.bad=="lost":
            more.pop()
        if self.bad=="repeat":
            more[1]=more[0].copy()
        if self.bad=="order":
            more.reverse()
        if self.bad=="another":
            more[1][0]="OTHER"
        if self.bad=="extra":
            more.append(more[0])
        if self.bad=="changed":
            self.rows[0][-1]="changed"
        self.rows.extend(more)


def lines(tmp_path):
    c=Case(tmp_path)
    windows={}
    def create(app,directory):
        w=windows.setdefault(directory,LineWindow())
        w.restart()
        return w
    c.source.create=create
    c.cmd("reset",confirmed=True)
    with pytest.raises(ValueError):
        c.cmd("record",id="1",name="First",value="Orange",role="field",confirmed=True)
    assert not c.s.driver.saved and c.s.driver.data==[""]*5
    for i,(name,value) in enumerate(zip(LineWindow.fields,LineWindow.demo, strict=False)):
        c.cmd("record",id=str(i),name=name,value=value,role="field",confirmed=True,**({"blank":True} if i else {}))
    state=c.cmd("record",id="commit",name="",value="",role="save",confirmed=True)["state"]
    p=state["proposal"]
    assert p["mode"]=="rows" and p["lines"]==2 and p["reference"]==0 and p["columns"]==[0,1,2,1,2]
    assert "Orange" not in json.dumps(p)
    c.cmd("publish",proposal=p["proof"],table=p["table"],reference=0,columns=p["columns"],confirmed=True)
    c.target=c.s.driver
    return c


one=dict(zip(LineWindow.fields,["A-1","Screw","3","Board","5"], strict=False))
two=dict(zip(LineWindow.fields,["B-1","Paint","1","Lamp","3"], strict=False))


def test_multiple_rows_are_one_document(tmp_path):
    c=lines(tmp_path)
    before=c.target.starts
    results=c.post(one,two)
    assert [r["readback"] for r in results]==[one,two]
    assert len(c.target.rows)==4 and c.target.saved==2 and c.target.starts>=before+4
    assert c.preview(one)["rows"][0]["status"]=="DUPLICATE"
    assert c.preview(one|{"Qty B":"7"})["rows"][0]["status"]=="CONFLICT"
    c.s.close()
    state=c.reopen()["state"]
    assert state["adapter"]["lines"]==2 and state["adapter"]["checks"]==2
    c.target.rows[1][-1]="external change"
    state=c.cmd("recheck")["state"]
    assert state["stage"]=="blocked" and not state["adapter"]["verified"]


@pytest.mark.parametrize("bad",["wrong","lost","extra","order","another","repeat","changed","late"])
def test_multi_line_failures_freeze_without_retry(tmp_path,bad):
    c=lines(tmp_path)
    assert c.post(one)[0]["verified"]
    c.target.bad=bad
    r=c.post(two)[0]
    assert not r["verified"] and r["status"]=="UNVERIFIED"
    assert c.target.saved==2
    assert c.cmd("recheck")["state"]["stage"]=="blocked"
    with pytest.raises(ValueError):
        c.preview(two)
    assert c.target.saved==2
