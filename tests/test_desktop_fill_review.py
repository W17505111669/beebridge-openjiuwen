"""End-to-end contracts of a generic, visible desktop fill. No live mouse input."""
from dataclasses import replace
import time
from types import SimpleNamespace as NS

import pytest
from packages.openjiuwen_legacy_mcp import desktop_review as review, desktop_session, operation_store as ops
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.openjiuwen_legacy_mcp.audit_facts import evidence, projection
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused
from packages.swarm_agents.runtime import Run, WriteGate


FIRST=("A109","Demo North","Oslo")
SECOND=("B208","Demo West","Tokyo")
OLD=("C002","Test Past","Madrid")
BLANK=("","","")
K=("local","desktop:sample","EXECUTE","trial-one")
TARGET="program:synthetic.exe"


def snap(rows=(),values=BLANK,editable=True,**changes):
    original=review.Snapshot("same-process","same-grid",("Reference","Full Name","City"),tuple(rows),
                             tuple(values),editable,("ID",))
    return replace(original,**changes)


def begin(db,ledger,before=None,values=FIRST,key=K):
    baseline=before or snap((OLD,BLANK))
    plan=review.prepare(baseline,values,[101,102,103])
    desktop_session.bind(db,key,TARGET,"run",candidate=plan)
    run=Run(db,"r-"+key[3])
    assert run.claim(key,"CREATE","request-digest") is None
    run.current.authorize("field-only",time.time()+180)
    WriteGate(run.current,lambda: None)()
    facts=evidence(run.run_id,"sample","UNVERIFIED",app_type="desktop",refs={"business_id":key[3],"fill_review":plan})
    facts["action_id"]=run.action_id
    proof=ledger.seal(AuditBundle(run_id=run.run_id,idempotency_key="DSK-"+run.run_id,tool_name="desktop.auto.sample",
                     tier_used="ZeroTouch_Auto",outcome="UNVERIFIED",twin_verified=False,reconciliation_rate=None,evidence_v2=facts))
    result=dict(status="UNVERIFIED",profile_id="sample",business_id=key[3],run_id=run.run_id,**projection(proof))
    run.finish(result)
    review.register(db,ledger,run.action_id,plan)
    return run.action_id


@pytest.fixture()
def trial(tmp_path):
    db=tmp_path/"web_requests.db"
    ledger=AuditLedger(tmp_path/"audit_ledger.json")
    action=begin(db,ledger)
    view=NS(current=snap((OLD,BLANK),FIRST))
    def call(decision="check",token=None,which=action):
        return review.resolve(db,ledger,which,decision,token,lambda profile,ids:view.current)
    return NS(**locals())


def test_manual_save_is_refreshed_before_confirmation_and_audited(trial):
    s=trial
    assert ops.inspect_operation(s.db,K)["state"]=="AWAITING_SAVE"
    assert s.call()["status"]=="DRAFT"
    # The row is a live draft until the editor has left edit mode or cleared.
    s.view.current=snap((OLD,FIRST),FIRST)
    assert s.call()["status"]=="DRAFT"
    s.view.current=snap((FIRST,OLD),FIRST,False)
    check=s.call()
    assert check["status"]=="MATCH" and check["fields"]==3 and check["unread"]==["ID"]
    assert not any(v in str(check) for v in FIRST)
    assert s.call("saved",check["token"])["status"]=="SAVED"
    assert s.call()["status"]=="SAVED" and s.ledger.verify_audit_chain()
    assert len(s.ledger.list_bundles())==2
    assert s.call("saved",check["token"])["status"]=="SAVED" and len(s.ledger.list_bundles())==2
    assert [x["phase"] for x in ops.events(s.db,K)][-2:]==["AWAITING_SAVE","SAVED"]
    assert ops.reserve(s.db,K,"request-digest")=="HOLD"
    new=(*K[:3],"trial-two")
    second=begin(s.db,s.ledger,snap((FIRST,OLD,BLANK)),SECOND,new)
    s.view.current=snap((OLD,SECOND,FIRST),BLANK,False)
    c=s.call(which=second)
    assert c["status"]=="MATCH"
    assert s.call("saved",c["token"],second)["status"]=="SAVED"
    assert s.ledger.verify_audit_chain() and len(s.ledger.list_bundles())==4


def test_absent_is_a_distinct_terminal_outcome_not_a_saved_record(trial):
    s=trial
    s.view.current=snap((OLD,),BLANK,False)
    check=s.call()
    assert check["status"]=="ABSENT"
    assert s.call("unsaved",check["token"])["status"]=="NOT_SAVED"
    assert ops.inspect_operation(s.db,K)["state"]=="NOT_SAVED"
    assert s.call()["status"]=="NOT_SAVED" and ops.reserve(s.db,K,"request-digest")=="HOLD"
    desktop_session.bind(s.db,(*K[:3],"different"),TARGET,"other")


def test_history_requires_original_id_and_valid_proof(trial):
    s=trial
    history={"run_id":"r-trial-one","app_type":"desktop","profile_id":"sample","business_id":K[3],
             "action_id":s.action,"status":"AWAITING_SAVE","review_action_id":s.action}
    s.view.current=snap((OLD,FIRST),FIRST,False)
    s.call("saved",s.call()["token"])
    result=review.project(s.db,s.ledger,history)
    assert result["status"]=="SAVED" and result["save_verified"] and history["status"]=="AWAITING_SAVE"
    assert review.project(s.db,s.ledger,{**history,"run_id":"other"})["status"]!="SAVED"
    assert review.project(s.db,s.ledger,{**history,"business_id":"fake"})["status"]!="SAVED"
    blocked={**history,"status":"REVIEW_REQUIRED","run_id":"other","action_id":"7"*32,"save_verified":False}
    linked=review.project(s.db,s.ledger,blocked)
    assert linked["reviewResult"]["status"]=="SAVED" and linked["status"]=="REVIEW_REQUIRED"
    assert not linked["save_verified"]


def test_disabled_editor_still_showing_uncommitted_input_is_not_absent(trial):
    trial.view.current=snap((OLD,),FIRST,False)
    assert not trial.call().get("token")
    trial.view.current=snap((OLD,),OLD,False)
    assert trial.call()["status"]=="ABSENT"


def test_saved_row_with_one_missing_cell_is_a_mismatch_not_a_draft(trial):
    trial.view.current=snap((OLD,(*FIRST[:2],"(null)")),(*FIRST[:2],""),False)
    assert trial.call()["status"]=="MISMATCH"


def test_authenticated_console_checks_twice_and_does_not_trust_client(trial,monkeypatch):
    from fastapi.testclient import TestClient
    from apps.ops_console.backend import api
    from packages.openjiuwen_legacy_mcp import desktop_register
    monkeypatch.setattr(api,"RUNTIME_DIR",trial.db.parent)
    monkeypatch.setattr(api,"LEDGER",trial.ledger)
    monkeypatch.setenv("BEEBRIDGE_LOCAL_NO_AUTH","1")
    monkeypatch.setenv("BEEBRIDGE_ENV","development")
    observations=[]
    def observe(directory,profile,ids):
        observations.append((profile,ids))
        return snap((OLD,FIRST),FIRST,False)
    monkeypatch.setattr(desktop_register,"lookup",observe)
    c=TestClient(api.app)
    url="/api/desktop/review"
    payload=dict(action_id=trial.action,decision="check")
    assert c.post(url,json=dict(payload,rows=[FIRST])).status_code==422
    check=c.post(url,json=payload)
    assert check.status_code==200, check.text
    assert check.json()["status"]=="MATCH" and len(observations)==1
    confirmed=c.post(url,json=dict(payload,decision="saved",token=check.json()["token"]))
    assert confirmed.json()["status"]=="SAVED" and observations==[("sample",[101,102,103])]*2
    monkeypatch.setenv("BEEBRIDGE_LOCAL_NO_AUTH","0")
    monkeypatch.setattr(api,"_get_console_api_key",lambda:"local-test-credential")
    monkeypatch.setattr(api,"_is_local_desktop_mode",lambda:False)
    assert c.post(url,json=payload).status_code in (401,403,503)


@pytest.mark.parametrize("problem",["other","unknown","duplicate","lost","extra","moved","missing","different","disturbed"])
def test_no_unsafe_closure(trial,problem):
    s=trial
    s.view.current={
        "other":snap((OLD,FIRST),stamp="another-window"),
        "unknown":None,
        "duplicate":snap((OLD,FIRST,FIRST),editable=False),
        "lost":snap((FIRST,),editable=False),
        "extra":snap((OLD,FIRST,BLANK),editable=False),
        "moved":snap((OLD,FIRST),layout="grid-changed"),
        "missing":snap((OLD,FIRST),unread=()),
        "different":snap((OLD,SECOND),editable=False),
        "disturbed":snap((OLD,),values=SECOND),
    }[problem]
    result=s.call()
    assert not result.get("token") and result["status"] in {"MISMATCH","UNAVAILABLE","DRAFT"}
    with pytest.raises(review.Refused):
        s.call("saved","0"*64)
    assert ops.inspect_operation(s.db,K)["state"]=="AWAITING_SAVE"


@pytest.mark.parametrize("change",["expired","wrong-choice","stale","changed-after-check","wrong-action"])
def test_tokens_are_bound_to_one_fresh_observation(trial,monkeypatch,change):
    s=trial
    s.view.current=snap((OLD,FIRST),FIRST,False)
    check=s.call()
    if change=="expired":
        monkeypatch.setattr(review.time,"monotonic",lambda:10**15)
    if change=="stale":
        s.call()
    if change=="changed-after-check":
        s.view.current=snap((OLD,SECOND),SECOND,False)
    with pytest.raises(review.Refused):
        s.call("unsaved" if change=="wrong-choice" else "saved",check["token"],
               "1"*32 if change=="wrong-action" else s.action)
    assert len(s.ledger.list_bundles())==1


def test_pending_verified_fill_allows_an_unrelated_blank_form_but_not_resubmission(trial):
    s=trial
    new=(*K[:3],"new-doc")
    other=review.prepare(snap((OLD,BLANK)),SECOND,[101,102,103])
    desktop_session.bind(s.db,new,TARGET,"new",candidate=other)
    for changed in (dict(other,layout="elsewhere"),dict(other,ids=[11,22,33]),dict(other,prior=[])):
        with pytest.raises(WindowRefused):
            desktop_session.bind(s.db,new,TARGET,"new",candidate=changed)
    for candidate in (None,review.prepare(snap((OLD,BLANK)),FIRST,[101,102,103])):
        with pytest.raises(WindowRefused):
            desktop_session.bind(s.db,new,TARGET,"new",candidate=candidate)
    assert ops.reserve(s.db,K,"request-digest")=="HOLD"
    with pytest.raises(review.Refused):
        review.prepare(snap((OLD,FIRST,BLANK)),FIRST,[101,102,103])


@pytest.mark.parametrize("saved",[True,False])
def test_finish_previous_fill_after_another_verified_save(trial,saved):
    s=trial
    prior=(OLD,FIRST) if saved else (OLD,)
    second=begin(s.db,s.ledger,snap((*prior,BLANK)),SECOND,(*K[:3],"next"))
    s.view.current=snap((*prior,SECOND),SECOND,False)
    assert s.call()["status"]=="MISMATCH"  # a later fill alone is not evidence
    check=s.call(which=second)
    assert s.call("saved",check["token"],second)["status"]=="SAVED"
    s.view.current=snap((*prior,SECOND,("Unknown","Record","?")),SECOND,False)
    assert s.call()["status"]=="MISMATCH"
    s.view.current=snap((*prior,SECOND),SECOND,False)
    check=s.call()
    assert check["status"]==("MATCH" if saved else "ABSENT")
    assert s.call("saved" if saved else "unsaved",check["token"])["status"]==("SAVED" if saved else "NOT_SAVED")


def test_legacy_or_uncertain_action_cannot_be_converted_by_client(tmp_path):
    db=tmp_path/"web_requests.db"
    ledger=AuditLedger(tmp_path/"audit_ledger.json")
    desktop_session.bind(db,K,TARGET,"run")
    run=Run(db,"legacy")
    run.claim(K,"CREATE","legacy")
    run.current.authorize("unsafe",time.time()+90)
    WriteGate(run.current,lambda:None)()
    run.finish({"status":"UNVERIFIED","run_id":"legacy"})
    with pytest.raises(review.Refused):
        review.register(db,ledger,run.action_id,{})
    with pytest.raises(review.Refused):
        review.resolve(db,ledger,run.action_id,"check",None,lambda *_:None)
    with pytest.raises(WindowRefused):
        desktop_session.bind(db,(*K[:3],"new"),TARGET,"run",
                      candidate=review.prepare(snap(),FIRST,[101,102,103]))
