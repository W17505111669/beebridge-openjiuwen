"""One explicit, observable save only. A stale, partial, or ambiguous form cannot authorize it."""
from dataclasses import replace
from types import SimpleNamespace as NS
import pytest
from test_desktop_hold import agent as agent,desktop
from test_desktop_fill_review import snap,FIRST,SECOND,OLD,BLANK
from packages.openjiuwen_legacy_mcp import desktop_review as review,desktop_register as reg
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused


def button(h="4",label="Save",**options):
    return Node(h,"Button",label,(.1,.2,.2,.1),**options)


def test_button_must_be_unambiguous_and_non_destructive():
    from packages.openjiuwen_legacy_mcp import desktop_actions as actions
    assert actions.unique([button(label="&Save")],"save").control_id=="4"
    assert actions.unique([button(label="新建")],"new").control_id=="4"
    assert actions.unique([button(win_style=11)],"save").control_id=="4"
    for items in ([button(),button("5","保存")],[button(label="Save and send")],[button(label="Delete")],
                  [button(enabled=False)],[button(visible=False)],[button(win_style=3)],[button(),button("5","Submit")]):
        with pytest.raises(WindowRefused):
            actions.unique(items,"save")


@pytest.mark.parametrize("defect",["","earlier","draft","partial","duplicate","changed","removed","different","old","inactive"])
def test_only_a_bound_editor_or_a_proven_blank_draft_can_precede_save(defect):
    from packages.openjiuwen_legacy_mcp import desktop_actions as actions
    plan=review.prepare(snap((OLD,BLANK)),FIRST,[1,2,3])
    live=snap((OLD,FIRST),FIRST)
    if defect=="earlier":
        plan=review.prepare(snap((OLD,)),FIRST,[1,2,3])
    if defect=="draft":
        live=snap((OLD,BLANK),FIRST)
    if defect=="partial":
        live=snap((OLD,(FIRST[0],"","")),FIRST)
    if defect=="duplicate":
        live=snap((OLD,FIRST,FIRST),FIRST)
    if defect=="changed":
        live=replace(live,values=SECOND)
    if defect=="removed":
        live=snap((FIRST,),FIRST)
    if defect=="different":
        live=replace(live,stamp="new window")
    if defect=="old":
        live=snap((SECOND,FIRST),FIRST)
    if defect=="inactive":
        live=replace(live,editable=False)
    assert actions.ready(plan,live)==(not defect)
    assert actions.ready(review.prepare(snap((OLD,)),FIRST,[1,2,3]),snap((OLD,),FIRST))


@pytest.mark.parametrize("kind",["preview","saved","timeout","stale","disabled","incomplete","manual","pre_send_failure","lost_receipt"])
async def test_auto_save_uses_normal_permit_and_a_second_ledger_read(agent,monkeypatch,kind):
    from packages.openjiuwen_legacy_mcp import desktop_actions as actions
    monkeypatch.setattr(desktop.desktop_outcome,"context_business_id",lambda *_:"")
    monkeypatch.setattr(desktop.desktop_outcome,"observe",lambda *_:desktop.desktop_outcome.Observation(valid=False))
    agent.standalone_steps=True
    agent.auto_save=kind!="manual"
    agent.backend.vendor=""
    plan=review.prepare(review.Snapshot("same","grid",("Vendor",),(),("",),True),["new"],[2])
    monkeypatch.setattr(reg,"candidate",lambda *a:None if kind=="incomplete" else plan)
    def observe(*args):
        if kind=="stale":
            return None
        rows=(("new",),) if agent.backend.saved and kind!="timeout" else ()
        return review.Snapshot("same","grid",("Vendor",),rows,("new",),not agent.backend.saved)
    monkeypatch.setattr(reg,"observe",observe)
    if kind=="disabled":
        original=agent.backend.inspect_controls
        def disabled(h):
            all_nodes=original(h)
            all_nodes[2].enabled=False
            return all_nodes
        monkeypatch.setattr(agent.backend,"inspect_controls",disabled)
    def send(backend,hwnd,node,boundary=None):
        if kind=="pre_send_failure":
            raise WindowRefused("WINDOW_CHANGED","repainted")
        if boundary:
            boundary()
        backend.saved.append(node.text)
    monkeypatch.setattr(actions,"post",send)
    if kind=="lost_receipt":
        def unavailable(*a,**kw):raise OSError("disk unavailable")
        monkeypatch.setattr(review,"register",unavailable)
    out=await agent.auto_run(profile_id="demo",title_regex="Demo",goal="",params={"Vendor":"new"},
                             dry_run_dialog_cancel=kind=="preview")
    assert agent.backend.saved==(["Save"] if kind in {"saved","timeout","lost_receipt"} else []), (out.status,out.message,out.step_timeline[-2:])
    if kind=="preview":
        assert out.status=="DRY_RUN" and not agent.backend.vendor
    elif kind=="incomplete":
        assert out.status=="INPUT_UNVERIFIED" and not agent.backend.vendor
    elif kind=="saved":
        assert out.status=="SAVED" and out.save_attempted and out.button_clicked=="Save"
        assert agent.audit_ledger.verify_audit_chain()
        assert [b.outcome for b in agent.audit_ledger.list_bundles()]==["UNVERIFIED","SAVED"]
        row=review.project(agent.audit_ledger.ledger_path.parent/"web_requests.db",agent.audit_ledger,
                           dict(out.to_dict(),app_type="desktop"))
        assert row["reviewResult"]["rows"]==1 and row["review_audit"]!=row["audit_sha256"]
    elif kind=="timeout":
        assert out.status=="AWAITING_SAVE" and out.save_attempted
        assert len(agent.audit_ledger.list_bundles())==1
    elif kind=="lost_receipt":
        assert out.status=="UNVERIFIED" and out.save_attempted
        assert "已尝试保存" in out.message and "未点击" not in out.message
    else:
        assert not out.save_attempted and out.status in ("AWAITING_SAVE","INPUT_UNVERIFIED")


def test_new_never_targets_an_open_edit_or_unknown_data():
    from packages.openjiuwen_legacy_mcp import desktop_actions as actions
    node=Node("2","Edit","old",(.1,.2,.5,.1))
    be=NS(writable_child=lambda *a:True)
    controls=[node,button(label="New")]
    with pytest.raises(WindowRefused):
        actions.new_target(be,1,controls)
    be.writable_child=lambda _,h:h==4
    assert actions.new_target(be,1,controls).control_id=="4"
    rich=Node("6","RichEdit50W","draft",(.1,.3,.5,.2))
    be.writable_child=lambda _,h:h in {4,6}
    with pytest.raises(WindowRefused):
        actions.new_target(be,1,[*controls,rich])
    with pytest.raises(WindowRefused):
        actions.new_target(be,1,[button(label="New")])


def test_missing_unmapped_fields_or_active_filter_block_auto_save():
    from packages.openjiuwen_legacy_mcp import desktop_actions as actions
    form=NS(labels={"1":"Vendor","2":"Search"},original={"1":"","2":""},approved={"1":"Text"})
    assert actions.complete(form)
    form.original["flag"]="true"
    assert not actions.complete(form)
    del form.original["flag"]
    form.shape={"flag":{"visible":True,"class_name":"UIA:CheckBox"}}
    assert not actions.complete(form)
    form.shape={}
    form.original["2"]="narrowed"
    assert not actions.complete(form)
    form.original["2"]=""
    form.labels["2"]="Required choice"
    assert not actions.complete(form)


async def test_named_action_preview_does_not_promise_writes_without_a_reference(agent,monkeypatch):
    agent.standalone_steps=True
    monkeypatch.setattr(desktop.desktop_outcome,"context_business_id",lambda *_:"")
    out=await agent.auto_run(profile_id="demo",title_regex="Demo",goal="Save",
                             params={"Vendor":"new"},dry_run_dialog_cancel=True)
    assert out.status=="INPUT_UNVERIFIED" and "单号" in out.message and not agent.backend.saved
