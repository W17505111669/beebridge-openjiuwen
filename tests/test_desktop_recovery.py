"""Recovery under a new process never reuses a Windows handle or sends another write."""
from dataclasses import replace
from types import SimpleNamespace as NS
import pytest
from test_desktop_fill_review import snap, begin, BLANK, FIRST, SECOND, OLD, K, TARGET, trial as trial
from test_desktop_hold import agent as agent, desktop
from packages.openjiuwen_legacy_mcp import desktop_register as reg, desktop_review as review, desktop_session
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused


def stable(rows=(OLD,BLANK),values=BLANK,editable=True,**kw):
    return replace(snap(rows,values,editable),source="origin",schema="table",
                   editor_keys=("sku","label","location"),**kw)


def test_live_recheck_does_not_replay_stored_receipt(trial):
    s=trial
    s.view.current=snap((OLD,FIRST),FIRST,False)
    result=s.call("saved",s.call()["token"])
    assert result["status"]=="SAVED"
    s.view.current=None
    out=s.call()
    assert out["status"]=="UNAVAILABLE" and out["closed_status"]=="SAVED"
    s.view.current=snap((OLD,),BLANK,False)
    assert s.call()["status"]=="MISMATCH" and not s.call().get("token")
    assert s.call("saved","0"*64)["status"]=="SAVED"
    assert len(s.ledger.list_bundles())==2


@pytest.mark.parametrize("bad",["source","schema","editor_keys","columns","extra","duplicate","lost","active",""])
def test_reopen_requires_independent_complete_ledger_and_stable_application(bad,tmp_path):
    db=tmp_path/"web_requests.db"
    ledger=AuditLedger(tmp_path/"audit_ledger.json")
    action=begin(db,ledger,stable())
    live=stable((OLD,FIRST),FIRST,False,stamp="new",layout="new-hwnd")
    if bad=="source":
        live=replace(live,source="another-version")
    if bad=="schema":
        live=replace(live,schema="other-register")
    if bad=="editor_keys":
        live=replace(live,editor_keys=("sku","other","location"))
    if bad=="columns":
        live=replace(live,headers=("A","B","C"))
    if bad=="extra":
        live=replace(live,rows=(OLD,FIRST,SECOND))
    if bad=="duplicate":
        live=replace(live,rows=(OLD,FIRST,FIRST))
    if bad=="lost":
        live=replace(live,rows=(FIRST,))
    if bad=="active":
        live=replace(live,editable=True)
    def check(d="check",t=None):
        return review.resolve(db,ledger,action,d,t,lambda *_:live)
    before=check()
    if bad:
        assert not before.get("token") and before["status"] in ("DRAFT","MISMATCH","UNAVAILABLE")
    else:
        assert before["status"]=="MATCH"
        live=replace(live,stamp="yet another PID")
        with pytest.raises(review.Refused):
            check("saved",before["token"])
        assert check("saved",check()["token"])["status"]=="SAVED"


def test_new_blank_form_after_restart_does_not_hold_unrelated_record(tmp_path):
    db=tmp_path/"web_requests.db"
    ledger=AuditLedger(tmp_path/"audit_ledger.json")
    begin(db,ledger,stable())
    after=stable((OLD,FIRST,BLANK),stamp="new-process",layout="new-handle")
    candidate=review.prepare(after,SECOND,[301,302,303])
    desktop_session.bind(db,(*K[:3],"after"),TARGET,"new",candidate=candidate)
    for bad in (dict(candidate,source="other"),dict(candidate,schema="other"),dict(candidate,prior=[])):
        with pytest.raises(WindowRefused):
            desktop_session.bind(db,(*K[:3],"after"),TARGET,"new",candidate=bad)


def test_legacy_requires_positive_same_ledger_and_explicit_rebind(trial):
    s=trial
    live=stable((OLD,FIRST),FIRST,False,stamp="reopened",layout="renewed")
    s.view.current=live
    assert s.call()["status"]=="UNAVAILABLE"
    s.view.current=replace(live,selected=True)
    out=s.call()
    assert out["status"]=="MATCH" and out["reason"]=="LEGACY_REBOUND"
    assert s.call("saved",out["token"])["status"]=="SAVED"


def test_legacy_record_does_not_freeze_verified_fresh_form(trial):
    after=stable((OLD,BLANK),stamp="reopened",layout="renewed")
    candidate=review.prepare(after,SECOND,[301,302,303])
    desktop_session.bind(trial.db,(*K[:3],"new"),TARGET,"new",candidate=candidate)
    with pytest.raises(WindowRefused):
        desktop_session.bind(trial.db,(*K[:3],"dup"),TARGET,"new",candidate=review.prepare(after,FIRST,[301,302,303]))


def test_legacy_then_rebound_receipts_can_be_checked_in_reverse_order(trial):
    s=trial
    second=begin(s.db,s.ledger,stable((OLD,FIRST,BLANK),selected=True),SECOND,(*K[:3],"other"))
    s.view.current=stable((OLD,FIRST,SECOND),SECOND,False,selected=True,stamp="restart",layout="new")
    check=s.call(which=second)
    assert s.call("saved",check["token"],which=second)["status"]=="SAVED"
    assert s.call()["status"]=="MATCH"


def test_mixed_case_new_action_has_same_target():
    from packages.openjiuwen_legacy_mcp.intent import identity
    assert identity("local","desktop:DemoApp","OPEN_FORM","nr")[1]==identity("local","desktop:DemoApp","EXECUTE","nr")[1]


def test_hidden_identifier_is_bound_to_its_business_row_after_restart():
    initial=replace(stable((OLD,SECOND)),id_header="Record ID",row_ids=("01","02"))
    plan=review.prepare(initial,FIRST,[101,102,103])
    now=replace(stable((SECOND,OLD,FIRST),FIRST,False),id_header="Record ID",row_ids=("02","01","03"))
    assert review.compare(plan,now)=="MATCH"
    assert review.compare(plan,replace(now,row_ids=("01","02","03")))=="MISMATCH"
    assert review.compare(plan,replace(now,row_ids=("02","01","01")))=="MISMATCH"
    assert review.compare(plan,replace(now,id_header="",row_ids=()))=="UNAVAILABLE"


def test_legacy_rebind_uses_live_labels_when_readonly_fields_dropped_by_rescan(monkeypatch):
    from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node
    from packages.openjiuwen_legacy_mcp import desktop_target
    nodes=[]
    for i,s in enumerate(["City","Reference","Full Name","Search"]):
        nodes.extend([Node(str(20+i),"Static",s,(.05,.2*i,.15,.05)),
                      Node(str(30+i),"Edit","",(.25,.2*i,.25,.05),enabled=i==3)])
    be=NS(inspect_controls=lambda hwnd:nodes)
    profile=NS(profile_id="sample",window_binding="verified",window_title_regex="Demo",controls=[])
    monkeypatch.setattr(reg,"Win32DesktopBackend",lambda:be)
    monkeypatch.setattr(reg,"ensure_windows_dpi_awareness",lambda:None)
    monkeypatch.setattr(desktop_session,"registered_profile",lambda *a:profile)
    monkeypatch.setattr(desktop_target.WindowLease,"capture",lambda *a:NS(hwnd=1,backend=be))
    seen=[]
    def observe(lease,profile,ids):
        seen.append(ids)
        return stable((FIRST,),FIRST,False)
    monkeypatch.setattr(reg,"observe",observe)
    assert reg.lookup(None,"sample",[41,42,43]) is not None
    assert seen[-1]==[31,32,30]


async def test_disabled_save_can_only_enable_on_the_same_bound_button(agent,monkeypatch):
    from packages.openjiuwen_legacy_mcp import desktop_actions as actions
    monkeypatch.setattr(desktop.desktop_outcome,"context_business_id",lambda *_:"")
    agent.standalone_steps=True
    agent.auto_save=True
    agent.backend.vendor=""
    def view(*args):
        done=bool(agent.backend.saved)
        return review.Snapshot("same","grid",("Vendor",),(("new",),) if done else (),
                               (agent.backend.vendor,),not done)
    monkeypatch.setattr(reg,"candidate",lambda *a:review.prepare(view(),["new"],[2]))
    monkeypatch.setattr(reg,"observe",view)
    original=agent.backend.inspect_controls
    def dynamic(hwnd):
        nodes=original(hwnd)
        nodes[2].enabled=bool(agent.backend.vendor)
        nodes[2].win_style=0 if nodes[2].enabled else 0x08000000
        return nodes
    monkeypatch.setattr(agent.backend,"inspect_controls",dynamic)
    def post(be,hwnd,n,boundary):
        boundary()
        be.saved.append(n.text)
    monkeypatch.setattr(actions,"post",post)
    result=await agent.auto_run(profile_id="demo",title_regex="Demo",params={"Vendor":"new"})
    assert result.status=="SAVED" and agent.backend.saved==["Save"]


async def test_blank_reference_reused_by_precheck_and_execution(agent,monkeypatch):
    monkeypatch.setattr(desktop.desktop_outcome,"context_business_id",lambda *_:"")
    agent.standalone_steps=True
    agent.backend.vendor=""
    review.prepare(snap(),FIRST,[1,2,3])
    monkeypatch.setattr(reg,"candidate",lambda *a:None)
    async def call(value,dry=True,**extra):
        return await agent.auto_run(profile_id="demo",title_regex="Demo",goal="",
                                    params={"Vendor":value,**extra},dry_run_dialog_cancel=dry)
    first=await call("new")
    assert first.business_id.startswith("AUTO-") and first.status=="DRY_RUN"
    assert (await call("AAA")).business_id!=first.business_id
    assert (await call("new",business_ref="manual")).business_id=="manual"
    assert (await call("new",business_ref=" ")).business_id==first.business_id
    assert agent.backend.vendor==""
    assert (await call("new",False)).business_id==first.business_id


async def test_draft_preview_does_not_reserve_or_reject_for_hidden_business_reference(agent):
    agent.standalone_steps=True
    for params in ({"Vendor":"new","business_ref":"mismatch"},{"Wrong":"X"}):
        result=await agent.auto_run(profile_id="demo",title_regex="Demo",goal="",params=params,dry_run_dialog_cancel=True)
        assert result.status=="DRY_RUN" and not agent.backend.saved and agent.backend.vendor=="old"
        assert result.suggestions == (["Wrong"] if "Wrong" in params else [])


async def test_drafts_reuse_a_filled_form_and_do_not_reserve_business_ids(agent,monkeypatch):
    from packages.openjiuwen_legacy_mcp.schemas import DesktopAppProfile
    profile=DesktopAppProfile(profile_id="demo",display_name="Demo",window_title_regex="Demo")
    monkeypatch.setattr(desktop_session,"registered_profile",lambda *_:profile)
    monkeypatch.setattr(desktop.desktop_outcome,"context_business_id",lambda *_:"")
    monkeypatch.setattr(reg,"candidate",lambda *_:None)
    agent.standalone_steps=True
    agent.backend.vendor=""
    async def run(value,key):
        return await agent.auto_run(profile_id="demo",title_regex="Demo",goal="",
                                    params={"Vendor":value,"business_ref":key})
    first=await run("Blue","1")
    assert first.status=="FILLED_ONLY" and not first.review_action_id and not first.save_attempted
    assert agent.backend.vendor=="Blue" and not agent.backend.saved
    second=await run("Red","1")
    assert second.status=="FILLED_ONLY" and second.action_id!=first.action_id
    assert (await run("Blue","different-ref")).status=="FILLED_ONLY"
    assert (await run("Red","2")).status=="FILLED_ONLY"
    assert agent.backend.vendor=="Red" and not agent.backend.saved


def test_ambiguous_new_form_can_never_be_reclicked_but_confirmed_clean_form_can_continue(tmp_path):
    import time
    from packages.swarm_agents.runtime import Run,WriteGate
    db=tmp_path/"web_requests.db"
    key=(K[0],K[1],"OPEN_FORM","new-form")
    desktop_session.bind(db,key,TARGET,"r",new_form=True)
    run=Run(db,"r")
    run.claim(key,"CREATE","new")
    run.current.authorize("open-empty",time.time()+120)
    WriteGate(run.current,lambda:None)()
    run.finish(dict(status="UNVERIFIED",run_id="r"))
    with pytest.raises(WindowRefused):
        desktop_session.bind(db,(*key[:3],"repeat"),TARGET,"second",new_form=True)
    current=review.prepare(stable(),FIRST,[100,101,102])
    desktop_session.bind(db,K,TARGET,"new",candidate=current)
