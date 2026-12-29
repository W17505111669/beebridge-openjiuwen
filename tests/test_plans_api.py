"""Real FastAPI routes + real isolated batch store. Only simulated target IO."""
from copy import deepcopy
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from threading import Barrier
from concurrent.futures import ThreadPoolExecutor

import pytest
from openpyxl import Workbook

from apps.ops_console.backend import api
from apps.ops_console.backend.routers import order_batches, plans
from packages.swarm_agents import order_batch
from packages.swarm_agents.plan_library import Library, PlanError
from packages.swarm_agents.plan_rules import Flow
from packages.openjiuwen_legacy_mcp.order_target import preflight
from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows
from test_order_batch import pilot as pilot, MAPPING, decide

BASE = "/api/plans"


@pytest.fixture
def office(pilot,monkeypatch):
    monkeypatch.setattr(order_batches,"resolve_target",
                        lambda alias:pilot.resolve("qa") if alias=="qa-orders" else None)
    return pilot


def model(office):
    response=office.client.get(BASE+"/catalog")
    assert response.status_code==200, response.text[:200]
    order=next(x for x in response.json()["templates"] if x["template"]=="orders")
    order.update(target="qa-orders",input_mapping=MAPPING)
    return order


def save(office,flow,previous=None):
    body=dict(id=previous["id"] if previous else "",base=previous["head"] if previous else 0,flow=flow)
    result=office.client.post(BASE+"/save",json=body)
    assert result.status_code==200,result.text[:250]
    return result.json()


def publish(office,record):
    body=dict(id=record["id"],base=record["head"])
    res=office.client.post(BASE+"/publish",json=body)
    assert res.status_code==200,res.text[:180]
    return res.json()


def upload(office,record,*rows,**extra):
    book=Workbook()
    book.active.append(list(MAPPING.values()))
    for k,amt in rows or [("00042","1.00")]:
        book.active.append([k,"C1","2026-12-24",amt])
    file=BytesIO()
    book.save(file)
    body=dict(id=record["id"],revision=str(record["published"]),worksheet="Sheet",header_row="1",
              include_hidden="false")
    return office.client.post(BASE+"/order-preview",data=body | extra,files={"file":("orders.xlsx",file.getvalue())})


def run(office,record,token,**changes):
    body=dict(id=record["id"],revision=record["published"],token=token,confirmed=True)
    return office.client.post(BASE+"/run",json=body | changes)


@pytest.mark.parametrize("change",["session","threshold","remap","restore","rename","commit"])
def test_admission_does_not_authorize_later_drift(office, monkeypatch, change):
    flow = Flow.model_validate(model(office))
    record = publish(office, save(office, flow.model_dump()))
    payload = upload(office, record, ("00042", "63000.00" if change=="threshold" else "1.00")).json()
    if change=="threshold":
        assert payload["order"]["rows"][0]["suggestion"]=="NEEDS_APPROVAL"

    def edit():
        new = flow.model_copy(deep=True)
        if change=="rename":
            new.name = "Display name"
        else:
            new.input_mapping["amount"] = "Other"
        lib=Library(api.RUNTIME_DIR)
        lib.save(record["id"], 1, new, plans.binding(new))
        if change=="restore":
            lib.save(record["id"], 2, flow, plans.binding(flow))

    if change=="commit":
        inspect=plans._inspect_order
        def before_commit(*args):
            data=inspect(*args)
            edit()
            return data
        monkeypatch.setattr(plans, "_inspect_order", before_commit)
    elif change in {"session", "threshold"}:
        worker=order_batch.OrderBatchService.run
        def before_worker(service, bid):
            if change=="session":
                office.window="other session"
            else:
                monkeypatch.setattr(api,"load_user_settings",lambda *_: SimpleNamespace(high_amount_threshold=999999))
            return worker(service,bid)
        monkeypatch.setattr(order_batch.OrderBatchService,"run",before_worker)
    else:
        office.before_gate=edit
    result=run(office,record,payload["token"])
    if change=="commit":
        assert result.status_code==409 and not office.calls
    else:
        assert result.status_code==200
        batch=office.service().get(result.json()["batch"]["batch_id"])
        if change=="rename":
            assert office.calls==["00042"]
        else:
            assert not office.calls and batch["state"]=="FROZEN"


@pytest.mark.parametrize("stage", ["registry","original","after_send"])
def test_registry_and_active_target_must_both_match_at_dispatch(office, monkeypatch, stage):
    # Keep the old connection alive while the registry points elsewhere,
    # or keep the registered connection unchanged and swap only the old one.
    original = office.resolve("qa")
    live = SimpleNamespace(registered=original)
    monkeypatch.setattr(order_batches, "resolve_target",
                        lambda alias: live.registered if alias=="qa-orders" else None)
    record = publish(office, save(office, model(office)))
    payload = upload(office, record).json()
    def change():
        if stage=="original":
            before = office.window
            live.registered = replace(original, identify=lambda: before)
            office.window = "changed-session"
        else:
            live.registered = replace(original, identify=lambda: "changed-session")
    if stage=="after_send":
        office.after_gate = change
    else:
        office.before_gate = change
    result = run(office, record, payload["token"])
    assert result.status_code == 200
    batch = office.service().get(result.json()["batch"]["batch_id"])
    if stage=="after_send":
        assert office.calls==["00042"] and batch["rows"][0]["state"]=="UNVERIFIED"
    else:
        assert not office.calls and batch["rows"][0]["state"]=="REVIEW_REQUIRED"
    assert batch["state"]=="FROZEN"


def test_live_registry_replacement_during_ledger_preview_invalidates_token(office,monkeypatch):
    # The original connection can still answer identify() after replacement.
    def snapshot():
        live.registered=replace(live.registered, identify=lambda: "another-instance")
        return EvidenceRows([],complete=True)
    live=SimpleNamespace(registered=replace(office.resolve("qa"),preflight=preflight,snapshot=snapshot))
    monkeypatch.setattr(order_batches, "resolve_target",
                        lambda alias: live.registered if alias=="qa-orders" else None)
    record=publish(office,save(office,model(office)))
    result=upload(office,record)
    assert result.status_code==409 and "token" not in result.json()
    assert not office.calls


def test_preview_token_is_one_use_across_workers(office):
    record=publish(office,save(office,model(office)))
    token=upload(office,record).json()["token"]
    lib=Library(api.RUNTIME_DIR)
    with lib.guard():
        plan=lib.current(record["id"],1,plans.binding)
    gate=Barrier(4)
    def consume(_):
        gate.wait(timeout=10)
        try:
            return bool(plans.previews.take(lib.root,plan,token))
        except PlanError as exc:
            assert exc.code=="STALE_PREVIEW"
            return False
    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(consume,range(4)))==1
    assert not office.calls


def test_version_history_compare_restore_and_concurrent_edit(office):
    order=model(office)
    one=save(office,order)
    assert one["published"]==0 and one["head"]==1
    one=publish(office,one)
    assert one["published"]==1
    two=save(office,order | {"name":"Display name"},one)
    assert two["versions"][0]["plan_version"]==two["versions"][1]["plan_version"]
    three=save(office,order | {"max_rows":12},two)
    assert three["published"]==1
    assert three["versions"][1]["plan_version"]!=three["versions"][2]["plan_version"]
    four=save(office,deepcopy(one["versions"][0]["flow"]),three)
    assert four["head"]==4 and four["versions"][3]["flow"]==one["versions"][0]["flow"]
    stale={"id":one["id"],"base":1,"flow":order}
    assert office.client.post(BASE+"/save",json=stale).status_code==409
    assert office.client.post(BASE+"/publish",json={"id":one["id"],"base":1}).status_code==409
    assert office.client.get(BASE).json()["items"]==[four]
    assert not office.calls and not office.reads


def test_untrusted_graph_and_unbound_suggestions_cannot_run(office):
    order=model(office)
    issue=office.client.post(BASE+"/draft",json={"text":"把订单表录入华东测试账套，回填 ERP 单号"})
    assert issue.status_code==200 and not issue.json()["flow"]["target"]
    assert not issue.json()["ok"] and not office.calls
    order["nodes"]=[n for n in order["nodes"] if n["op"]!="GATE"]
    invalid=office.client.post(BASE+"/validate",json={"flow":order})
    assert invalid.status_code==200 and invalid.json()["issues"] and not invalid.json()["ok"]
    draft=save(office,order)
    body=dict(id=draft["id"],base=draft["head"])
    assert office.client.post(BASE+"/publish",json=body).status_code in (409,422)
    assert upload(office,dict(draft,published=1)).status_code>=400
    assert run(office,dict(draft,published=1),"a"*64).status_code>=400
    assert not office.calls


def test_plan_preview_stays_private_until_confirmed_once(office):
    record=publish(office,save(office,model(office)))
    res=upload(office,record)
    assert res.status_code==200,res.text[:200]
    p=res.json()
    assert p["allowed"] and p["token"] and not office.calls
    bypass=office.client.post("/api/order-batches",json={"preview_id":p["order"]["preview_id"]})
    assert bypass.status_code>=400 and not office.calls
    assert run(office,record,p["token"],confirmed=False).status_code>=400
    assert run(office,record,p["token"],values={"amount":"1"}).status_code>=400
    assert not office.calls
    result=run(office,record,p["token"])
    assert result.status_code==200,result.text[:200]
    bid=result.json()["batch"]["batch_id"]
    assert office.calls==["00042"]
    assert run(office,record,p["token"]).status_code==409
    assert office.calls==["00042"]
    latest=publish(office,save(office,model(office) | {"max_rows":2},record))
    saved=office.client.get("/api/order-batches/"+bid).json()
    assert saved["workflow_plan"]["revision"]==1
    assert saved["workflow_plan"]["plan_version"]==p["plan_version"]
    assert latest["published"]==2 and saved["rows"][0]["state"]=="VERIFIED"


@pytest.mark.parametrize("change",["mapping","restore","policy","target","session","other_plan"])
def test_stale_order_preview_never_dispatches(office,monkeypatch,change):
    order=model(office)
    record=publish(office,save(office,order))
    token=upload(office,record).json()["token"]
    if change in ("mapping","restore"):
        modified=save(office,order|{"input_mapping":MAPPING|{"amount":"other"}},record)
        if change=="restore":
            save(office,order,modified)
    if change=="policy":
        monkeypatch.setattr(api,"load_user_settings",
                            lambda *_:type("Settings",(),dict(high_amount_threshold=0.1))())
    if change=="target":
        monkeypatch.setattr(order_batches,"resolve_target",lambda _:replace(office.resolve("qa"),tenant="changed"))
    if change=="session":
        office.window="other-session"
    if change=="other_plan":
        record=publish(office,save(office,order))
    assert run(office,record,token).status_code==409
    assert not office.calls


def test_too_many_rows_or_duplicate_fields_are_rejected(office):
    flow=model(office) | {"max_rows":1}
    record=publish(office,save(office,flow))
    assert upload(office,record,("A","1"),("B","2")).status_code in (409,422)
    assert upload(office,record,target="qa").status_code==422
    assert upload(office,record,mapping="{}").status_code==422
    assert not office.calls


def test_high_value_uses_real_approval_and_cannot_be_overridden(office):
    record=publish(office,save(office,model(office)))
    p=upload(office,record,("A","63000.00")).json()
    assert p["order"]["rows"][0]["suggestion"]=="NEEDS_APPROVAL"
    assert run(office,record,p["token"],approved=True).status_code==422
    result=run(office,record,p["token"])
    assert result.status_code==200
    saved=office.service().get(result.json()["batch"]["batch_id"])
    assert saved["rows"][0]["state"]=="PENDING_APPROVAL" and not office.calls


@pytest.mark.parametrize("change",["semantic","rename","reject","session"])
def test_pending_order_rechecks_frozen_workflow_and_audit(office,change):
    flow=model(office)
    record=publish(office,save(office,flow))
    p=upload(office,record,("A","63000.00")).json()
    bid=run(office,record,p["token"]).json()["batch"]["batch_id"]
    batch=office.service().get(bid)
    assert batch["rows"][0]["state"]=="PENDING_APPROVAL" and not office.calls
    if change=="session":
        office.window="new session"
    else:
        flow.update({"name":"New label"} if change=="rename" else {"max_rows":12})
        publish(office,save(office,flow,record))
    decide(office,batch["rows"][0],"REJECT" if change=="reject" else "APPROVE")
    row=office.service().get(bid)["rows"][0]
    if change=="rename":
        assert office.calls==["A"] and row["state"]=="VERIFIED"
        evidence=next(b.evidence_v2 for b in api.LEDGER.list_bundles() if b.run_id==row["run_id"])
        assert evidence["evidence_refs"]["workflow_plan"]==batch["workflow_plan"]
    else:
        assert not office.calls
        assert row["state"]==("REJECTED_BLOCKED" if change=="reject" else "REVIEW_REQUIRED")


def test_routes_require_console_even_in_public_demo(office,monkeypatch):
    monkeypatch.setenv("PUBLIC_DEMO_MODE","true")
    for path in ("","/catalog","/save","/validate","/draft","/publish","/preview","/order-preview","/run"):
        r=office.client.request("GET" if path in ("","/catalog") else "POST",BASE+path,headers={"X-API-Key":"bad"})
        assert r.status_code in (401,403),(path,r.text)
    assert not office.calls
