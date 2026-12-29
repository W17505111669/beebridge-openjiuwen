"""Synthetic desktop + Web + workbook sources. Only adapter calls are simulated."""
from copy import deepcopy
from io import BytesIO
import pytest
from openpyxl import Workbook,load_workbook
from test_order_batch import pilot as pilot
from test_plans_api import office as office,save,publish
from apps.ops_console.backend import api
from packages.openjiuwen_legacy_mcp.transfer_lab import KEYS
from packages.swarm_agents import plan_rules

BASE="/api/transfers"


def shipment(i=1):
    return dict(zip(KEYS,[f"DO-{i:04d}","星洲实验室","苏州","东海物流",f"{i:010d}"], strict=False))


class Desk:
    version="synthetic-v1"
    application="program:transferdesk.exe"

    def __init__(self):
        self.view=dict(instance="instance",title="Shipping B",ticket="0"*32,page="main",
                       values=dict.fromkeys(KEYS,""),history=[])
        self.data=dict(instance="source",account="练习",revision="1",rows=[shipment(i) for i in range(1,11)])
        self.edits=[]
        self.clicks=[]
        self.hook=lambda op:None
        self.unreadable=False

    def read(self,source):
        assert source in ("desktop","web")
        return deepcopy(self.data)

    def observe(self):
        if self.unreadable:
            raise ValueError
        return deepcopy(self.view)

    def edit(self,key,value,expected):
        assert self.view==expected
        assert self.view["page"]==("child" if key in KEYS[3:] else "main")
        self.view["values"][key]=value
        self.edits.append(key)
        self.hook(key)

    def click(self,op,expected):
        assert self.view==expected
        self.clicks.append(op)
        self.view["page"]="child" if op=="ship_open" else "main"
        if op=="ship_save":
            self.dispatched_ticket=self.view["ticket"]
            self.view["history"].append(dict(ticket=self.view["ticket"],values=self.view["values"]))
            self.view.update(values=dict.fromkeys(KEYS,""),ticket=f"{len(self.clicks):032x}")
        self.hook(op)


@pytest.fixture
def lab(office):
    from apps.ops_console.backend.routers import transfers
    desk=Desk()
    transfers.install(api.RUNTIME_DIR,desk)
    try:
        flow=plan_rules._template("shipping").model_dump()|dict(target="dispatch-lab")
        record=publish(office,save(office,flow))
        desk.plan=dict(id=record["id"],revision=1)
        desk.client=office.client
        desk.office=office
        yield desk
    finally:
        transfers.uninstall()


def preview(desk,**opts):
    payload=dict(desk.plan,mode="submit",source="desktop")|opts
    r=desk.client.post(BASE+"/preview",json=payload)
    assert r.status_code==200,r.text[:240]
    return r.json()


def run(desk,p):
    return desk.client.post(BASE+"/run",json=dict(desk.plan,token=p["token"],confirmed=True))


def finish(desk,p):
    result=run(desk,p)
    assert result.status_code==200,result.text[:300]
    return get(desk,result.json()["batch_id"])


def get(desk,bid):
    r=desk.client.get(BASE+"/"+bid)
    assert r.status_code==200,r.text[:200]
    return r.json()


def excel(desk,rows,hidden=False,include=False,extra=False):
    wb=Workbook()
    sheet=wb.active
    sheet.title="发运"
    labels=plan_rules._template("shipping").input_mapping
    sheet.append([labels[k] for k in reversed(KEYS)])
    for values in rows:
        sheet.append([values[k] for k in reversed(KEYS)])
    if hidden:
        sheet.row_dimensions[2].hidden=True
    if extra:
        sheet["F1"]="金额"
        sheet["F2"]="=40000+20000"
    b=BytesIO()
    wb.save(b)
    return desk.client.post(BASE+"/excel",data=dict(desk.plan,mode="submit",worksheet="发运",
            include_hidden=str(include).lower()),files={"file":("rows.xlsx",b.getvalue())})


def test_unavailable_by_default_and_authenticated(office):
    assert office.client.get(BASE).status_code==200
    assert office.client.get(BASE,headers={"X-API-Key":"bad"}).status_code==401
    assert all(t["id"]!="dispatch-lab" for t in office.client.get("/api/plans/catalog").json()["targets"])


@pytest.mark.parametrize("source",["manual","desktop","web","excel"])
def test_query_confirm_submit_replay_and_independent_ledger(lab,source):
    before=deepcopy(lab.data)
    if source=="excel":
        p=excel(lab,[shipment()]).json()
    else:
        p=preview(lab,source=source,**({"values":shipment()} if source=="manual" else {}))
    assert p["allowed"] and not lab.edits and not lab.clicks
    assert p["rows"][0]["values"]==shipment()
    b=finish(lab,p)
    assert b["state"]=="FINISHED"
    row=b["rows"][0]
    assert row["status"]=="VERIFIED" and row["audit_sha256"]
    assert row["fields"]==dict.fromkeys(KEYS,"MATCH")
    assert len(set(row["actions"]))==3
    assert lab.data==before and lab.edits==list(KEYS)
    assert lab.clicks==["ship_open","ship_apply","ship_save"]
    assert lab.view["history"]==[dict(ticket=row["ticket"],values=shipment())]
    assert run(lab,p).status_code==409
    prior=preview(lab,source="manual",values=shipment())
    assert not prior["allowed"] and prior["rows"][0]["status"]=="EXISTING"
    assert not preview(lab,source="manual",values=shipment()|dict(recipient="其他客户"))["allowed"]
    assert len(lab.clicks)==3
    check=lab.client.get(BASE+"/"+b["batch_id"]+"/export")
    assert check.status_code==200
    out=load_workbook(BytesIO(check.content),read_only=True)
    assert "0000000001" in list(out.active.values)[1] and "VERIFIED" in list(out.active.values)[1]
    assert len(lab.clicks)==3


def test_handoff_no_save_blocks_same_key_and_other_rows(lab):
    p=preview(lab,mode="fill")
    b=finish(lab,p)
    assert b["state"]=="HANDOFF" and b["rows"][0]["status"]=="HANDOFF"
    assert lab.view["values"]==shipment() and lab.clicks==["ship_open","ship_apply"]
    assert not lab.view["history"]
    lab.view["values"]=dict.fromkeys(KEYS,"")
    for i in (1,2):
        assert not preview(lab,source="manual",values=shipment(i))["allowed"]
    assert lab.client.post(BASE+"/"+b["batch_id"]+"/resume",json={}).status_code==409


@pytest.mark.parametrize("source",["desktop","web","excel"])
def test_ten_rows_each_authorized_read_back_once(lab,source):
    rows=[shipment(i) for i in range(1,11)]
    p=excel(lab,rows).json() if source=="excel" else preview(lab,source=source,all_rows=True)
    b=finish(lab,p)
    assert b["state"]=="FINISHED" and [r["status"] for r in b["rows"]]==["VERIFIED"]*10
    assert [r["values"] for r in lab.view["history"]]==rows and len(lab.edits)==50
    assert len({a for r in b["rows"] for a in r["actions"]})==30
    assert lab.client.get(BASE).json()["items"][0]["count"]==10


@pytest.mark.parametrize("change",["source","instance","version","ticket","profile","policy","plan"])
def test_preview_drift_refused_before_first_input(lab,change,monkeypatch):
    p=preview(lab)
    if change=="source":
        lab.data["rows"][0]["city"]="宁波"
    if change=="instance":
        lab.data["instance"]="new"
    if change=="version":
        lab.data["revision"]="2"
    if change=="ticket":
        lab.view["ticket"]="7"*32
    if change=="profile":
        lab.version="new"
    if change=="policy":
        monkeypatch.setenv("HIGH_AMOUNT_THRESHOLD","98765")
    if change=="plan":
        record=lab.client.get("/api/plans").json()["items"][0]
        flow=record["versions"][0]["flow"]
        flow["input_mapping"]["recipient"]="客户"
        save(lab.office,flow,record)
    assert run(lab,p).status_code==409 and not lab.edits and not lab.clicks


@pytest.mark.parametrize("event",["shipment_no","ship_open","carrier","ship_apply","ship_save"])
def test_source_switch_during_each_boundary_never_resends(lab,event):
    def change(op):
        if op==event:
            lab.data["revision"]="2"
    lab.hook=change
    b=finish(lab,preview(lab,all_rows=True))
    assert b["state"]=="FROZEN"
    assert lab.clicks.count("ship_save")==int(event=="ship_save")
    assert b["rows"][0]["status"] in {"INPUT_UNVERIFIED","UNVERIFIED","REVIEW_REQUIRED"}
    assert b["rows"][1]["status"]=="READY"
    assert not preview(lab,source="manual",values=shipment(2))["allowed"]
    assert not preview(lab,source="manual",values=shipment())["allowed"]


@pytest.mark.parametrize("fault",["lost","wrong","partial","duplicate","missing","ticket"])
def test_receipt_insufficient_only_independent_exact_readback_can_resolve(lab,fault):
    def interrupt(op):
        if op!="ship_save":
            return
        if fault=="wrong":
            lab.view["history"][0]["values"]["recipient"]="其他客户"
        if fault=="partial":
            lab.view["history"][0]["values"].pop("carrier")
        if fault=="duplicate":
            lab.view["history"]*=2
        if fault=="missing":
            lab.view["history"].clear()
        if fault=="ticket":
            lab.view["history"][0]["ticket"]="e"*32
        lab.unreadable=True
        raise TimeoutError
    lab.hook=interrupt
    b=finish(lab,preview(lab))
    assert b["state"]=="FROZEN" and b["rows"][0]["status"]=="UNVERIFIED"
    lab.unreadable=False
    response=lab.client.post(BASE+"/"+b["batch_id"]+"/reconcile",json={})
    assert response.status_code in (200,409)
    checked=get(lab,b["batch_id"])
    assert (checked["rows"][0]["status"]=="VERIFIED")== (fault=="lost")
    assert lab.clicks.count("ship_save")==1


def test_hidden_duplicate_data_and_untrusted_workbooks(lab):
    assert excel(lab,[shipment()],extra=True).status_code==422
    assert excel(lab,[shipment()|{"tracking_no":123}]).status_code==422
    assert excel(lab,[shipment()|{"city":"=1+1"}]).status_code==422
    assert excel(lab,[shipment()|{"carrier":"错误联动"}]).status_code==422
    p=excel(lab,[shipment(),shipment(2),shipment(2)],hidden=True).json()
    assert p["hidden"]==[2] and [i["status"] for i in p["rows"]]==["EXCLUDED","READY","REUSED"]
    assert not any(p["rows"][0]["values"].values())
    b=finish(lab,p)
    assert len(lab.view["history"])==1 and b["rows"][1]["status"]=="VERIFIED"
    conflict=excel(lab,[shipment(),shipment()|{"city":"上海"}]).json()
    assert not conflict["allowed"] and not conflict["token"]
    assert lab.clicks.count("ship_save")==1


def test_native_precheck_may_refuse_after_the_permit_gate(lab,monkeypatch):
    from packages.openjiuwen_legacy_mcp.transfer_native import Window
    from packages.openjiuwen_legacy_mcp.transfer_lab import Lab
    native=object.__new__(Window)
    human=lab.click
    def inspect():
        human("ship_save",lab.observe())
        return lab.observe(),{}
    native.observe=inspect
    native._send_once=lambda *_: pytest.fail("no second send after a human save")
    adapter=Lab(None,native,None,lab.version)
    lab.click=lambda op,v: adapter.click(op,v) if op=="ship_save" else human(op,v)
    b=finish(lab,preview(lab))
    assert b["state"]=="FROZEN"
    b=lab.client.post(BASE+"/"+b["batch_id"]+"/reconcile",json={}).json()
    assert b["state"]=="FROZEN" and b["rows"][0]["status"]!="VERIFIED"
    assert len(lab.view["history"])==1


def test_manual_handoff_reconciled_only_from_independent_record(lab):
    b=finish(lab,preview(lab,mode="fill"))
    url=BASE+"/"+b["batch_id"]+"/reconcile"
    assert lab.client.post(url,json={}).json()["state"]=="HANDOFF"
    lab.click("ship_save",lab.observe())  # a human operates the test fixture
    done=lab.client.post(url,json={}).json()
    assert done["state"]=="FINISHED" and done["rows"][0]["reason"]=="MANUAL"
    assert done["rows"][0]["status"]=="VERIFIED"
    assert lab.clicks.count("ship_save")==1
    assert preview(lab,source="manual",values=shipment(2))["allowed"]
    ids=[item.evidence_v2["action_id"] for item in api.LEDGER.list_bundles()]
    assert len(ids)==len(set(ids))


def test_pause_then_resume_at_row_boundary_and_recheck_source(lab):
    from packages.swarm_agents.transfer_batch import Batches
    def pause(op):
        if op=="ship_open":
            log=Batches(api.RUNTIME_DIR)
            log.pause(log.list()["items"][0]["batch_id"])
    lab.hook=pause
    b=finish(lab,preview(lab,all_rows=True))
    assert b["state"]=="PAUSED" and len(lab.view["history"])==1
    lab.hook=lambda _:None
    lab.data["revision"]="2"
    url=BASE+"/"+b["batch_id"]+"/resume"
    assert lab.client.post(url,json={}).status_code==409
    assert lab.clicks.count("ship_save")==1
    lab.data["revision"]="1"
    assert lab.client.post(url,json={}).status_code==200
    final=get(lab,b["batch_id"])
    assert final["state"]=="FINISHED" and lab.clicks.count("ship_save")==10


def test_regular_plan_route_cannot_start_the_pilot(lab):
    r=lab.client.post("/api/plans/preview",json=dict(lab.plan,values=shipment()))
    assert r.status_code==409 and not lab.edits
    p=preview(lab)
    assert lab.client.post("/api/plans/run",json=dict(lab.plan,token=p["token"],confirmed=True)).status_code==409
    assert lab.client.post(BASE+"/run",json=dict(lab.plan,token=p["token"],confirmed=False)).status_code==409
    assert not lab.edits


def test_live_change_to_draft_during_input_aborts_before_next_field(lab):
    def mutate(op):
        if op=="shipment_no":
            version=lab.client.get("/api/plans").json()["items"][0]
            flow=version["versions"][0]["flow"]
            flow["input_mapping"]["recipient"]="其他客户"
            save(lab.office,flow,version)
    lab.hook=mutate
    b=finish(lab,preview(lab))
    assert b["state"]=="FROZEN" and lab.edits==["shipment_no"] and not lab.clicks
    assert b["rows"][0]["fields"]["recipient"]=="NOT_STARTED"


@pytest.mark.parametrize("fault",["switch","fail","manual"])
def test_saving_checkpoint_does_not_establish_dispatch(lab,monkeypatch,fault):
    from packages.swarm_agents.transfer_batch import Transfer
    save=Transfer.save
    fired=[]
    def hook(service,b):
        save(service,b)
        if not fired and b["rows"][0].get("save_attempted"):
            fired.append(True)
            if fault=="switch":
                lab.data["revision"]="new"
            if fault=="fail":
                raise OSError
            if fault=="manual":
                lab.click("ship_save",lab.observe())
    monkeypatch.setattr(Transfer,"save",hook)
    b=finish(lab,preview(lab))
    assert fired and b["state"]=="FROZEN" and lab.clicks.count("ship_save")==int(fault=="manual")
    if fault!="manual":
        lab.click("ship_save",lab.observe())
    reply=lab.client.post(BASE+"/"+b["batch_id"]+"/reconcile",json={})
    assert reply.json()["state"]=="FROZEN" and reply.json()["rows"][0]["status"]!="VERIFIED"
    assert lab.clicks.count("ship_save")==1


@pytest.mark.parametrize("mode",["fill","submit"])
def test_recovery_after_seal_and_before_batch_replacement_is_read_only(lab,monkeypatch,mode):
    from packages.swarm_agents.transfer_batch import Transfer
    persist=Transfer.save
    failed=[]
    def fail_once(service,b):
        if b["rows"][0]["status"] in ("VERIFIED","HANDOFF") and not failed:
            failed.append(True)
            raise OSError
        return persist(service,b)
    monkeypatch.setattr(Transfer,"save",fail_once)
    b=finish(lab,preview(lab,mode=mode))
    assert b["state"]=="FROZEN" and failed
    if mode=="fill":
        lab.click("ship_save",lab.observe())
    done=lab.client.post(BASE+"/"+b["batch_id"]+"/reconcile",json={}).json()
    assert done["state"]=="FINISHED" and done["rows"][0]["status"]=="VERIFIED"
    assert len(lab.view["history"])==lab.clicks.count("ship_save")==1
    assert len(api.LEDGER.list_bundles())==3
