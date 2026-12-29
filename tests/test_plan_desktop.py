"""Only permit execution from a confirmed and unchanged window and plan."""
from types import SimpleNamespace
import pytest
from apps.ops_console.backend import api
from apps.ops_console.backend.routers import desktop, plan_desktop
from packages.openjiuwen_legacy_mcp import desktop_flow, desktop_target
from packages.openjiuwen_legacy_mcp.schemas import DesktopAppProfile, DesktopControlSpec
from packages.twin_sandbox.profiles import register_desktop_profile
from test_plans_api import BASE, save, publish, run, office as office
from test_order_batch import pilot as pilot
from test_desktop_hold import agent as agent


@pytest.mark.parametrize("mutation", ["ok","wrong_action","unreviewed","amount","status"])
def test_reviewed_pickup_change_bound_to_first_compiled_step(agent,mutation,monkeypatch):
    from packages.openjiuwen_legacy_mcp import desktop_fields
    from test_control_snapshot import contract,form
    nodes=contract()
    if mutation=="unreviewed":
        import psutil
        monkeypatch.setattr(psutil,"Process",lambda _:SimpleNamespace(exe=lambda:__file__))
        with pytest.raises(desktop_target.WindowRefused):
            desktop_flow._program(SimpleNamespace(check=lambda:None,pid=1))
        return
    agent.plan_context=dict(action="contract_save" if mutation=="wrong_action" else "contract_base",
                            pickup=True)
    allowed=desktop_flow.plan_button(agent.plan_context,nodes,"下一页",(1.0,nodes[3]),0)
    if mutation=="wrong_action":
        assert not allowed
        return
    assert allowed
    doc=form(agent,nodes)
    edits={"交付方式":"客户自提"}
    matched,_=desktop_fields.resolve(agent,nodes,edits)
    doc.project(matched,edits,SimpleNamespace(page="基本信息",policy_values={}))
    doc.edit(nodes[1],"客户自提")
    nodes[1].text="客户自提"
    nodes[2].text="正在编辑，修改尚未保存"
    if mutation=="status":
        nodes[2].text="已提交"
    if mutation=="amount":
        nodes[6].text="90000"
    assert doc.matches(nodes) is (mutation=="ok")


def test_receipt_in_a_workflow_stays_unverified():
    assert desktop_flow.plan_outcome("COMPLETED","保存成功")[0]=="UNVERIFIED"
    assert desktop_flow.plan_outcome("NAVIGATED","下一页")==("NAVIGATED","下一页")


@pytest.mark.parametrize("wrong",["action","disabled","duplicate","menu","id","title","none"])
def test_only_one_reviewed_native_button_can_dispatch(wrong):
    button=SimpleNamespace(control_id="10229446", native_id="902" if wrong=="id" else "901", enabled=wrong!="disabled",
                           visible=True, class_name="Button",text="other" if wrong=="title" else "登记承运商")
    controls=[button]*(2 if wrong=="duplicate" else 1)
    ctx=dict(action="stock_save" if wrong=="action" else "ship_open")
    assert desktop_flow.plan_button(ctx, controls, "登记承运商",
                                    (1,button), 1 if wrong=="menu" else 0) is (wrong=="none")


def register(kind):
    labels={"shipping":["发运单号","收货人","收货地","登记承运商","保存发运单"],
            "payment":["付款单号","收款单位","提交复核"],
            "contract":["合同编号","客户名称","联系人","交付方式","下一页","保存"]}
    register_desktop_profile(DesktopAppProfile(
        profile_id="studio-"+kind,display_name="合成练习",window_title_regex="^Desk$",
        executable_name="FormLabPro.exe",
        controls=[DesktopControlSpec(field_key=k,control_name=k) for k in labels[kind]]),
        persist_dir=api.get_desktop_profiles_dir())


def published(office,kind):
    register(kind)
    cat=office.client.get(BASE+"/catalog").json()
    flow=next(item for item in cat["templates"] if item["template"]==kind)
    flow["target"]="studio-"+kind
    return publish(office,save(office,flow))


def preview(office,record,values):
    return office.client.post(BASE+"/preview",json=dict(id=record["id"],revision=1,values=values))


def test_manual_payment_has_no_execution_edge(office,monkeypatch):
    record=published(office,"payment")
    monkeypatch.setattr(desktop,"Win32DesktopBackend",lambda:pytest.fail("must not inspect or invoke"))
    result=preview(office,record,{})
    assert result.status_code==200 and not result.json()["allowed"] and not result.json()["token"]
    assert run(office,record,"c"*64).status_code==409


def test_high_contract_does_not_edit_first_page(office,monkeypatch):
    record=published(office,"contract")
    monkeypatch.setattr(desktop,"Win32DesktopBackend",lambda:pytest.fail("no dispatch before amount gate"))
    result=preview(office,record,dict(contract_no="010",customer="客户",sales_contact="甲",
        delivery_mode="客户自提",delivery_contact="乙",delivery_date="2027-10-09",address="",
        billing_contact="丙",payment_method="月结30天",amount="63000.00"))
    assert result.status_code==200,result.text[:220]
    assert not result.json()["allowed"] and not result.json()["token"]


@pytest.mark.parametrize("failure",["none","drift","pending","unverified","ambiguous","wrong_parent"])
def test_observe_first_then_revalidate_and_stop(office,monkeypatch,failure):
    record=published(office,"shipping")
    seq=[]
    state = SimpleNamespace(stamp="before",child=False)
    class Windows:
        def matching_windows(self,pat):
            key = "Dock" if "Dock" in pat else "Desk"
            return [(2 if key=="Dock" else 1,key,())] * (2 if failure=="ambiguous" and state.child else 1)
        def window_process_id(self,h):return 7
        def window_usable(self,h):return True
        def owner_handle(self,h):return 8 if failure=="wrong_parent" else 1
    async def action(req,**kw):
        if req.dry_run_dialog_cancel:
            assert not seq
            return dict(status="DRY_RUN",message="first checked",suggestions=[],business_id="0001")
        seq.append((req.goal,kw.get("continuation")))
        state.child=True
        n=len(seq)
        stat=["WINDOW_OPENED","BACKFILLED","COMPLETED"][n-1]
        if failure=="pending":
            stat="PENDING_APPROVAL"
        if failure=="unverified":
            stat="UNVERIFIED"
        return dict(status=stat,message="observed",business_id="0001",action_id="action"+str(n),
                    audit_status="SEALED",audit_sha256="synthetic-evidence",
                    run_id="run"+str(n),root_run_id="run1",next_window="Dock" if n==1 else "Desk",
                    save_verified=stat=="COMPLETED")
    monkeypatch.setattr(desktop,"Win32DesktopBackend",Windows)
    monkeypatch.setattr(desktop,"_run_desktop",action)
    monkeypatch.setattr(plan_desktop,"window_stamp",lambda *_:state.stamp)
    monkeypatch.setattr(plan_desktop,"check_destination",lambda *_:None)
    values=dict(shipment_no="0001",recipient="客户",city="苏州",carrier="合成物流",tracking_no="000001")
    res=preview(office,record,values)
    assert res.status_code==200,res.text[:230]
    p=res.json()
    assert p["allowed"] and p["report"]["status"]=="DRY_RUN" and not seq
    assert p["steps"][1]["params"]["运单号"]=="000001"
    if failure=="drift":
        state.stamp="replaced"
    response=run(office,record,p["token"])
    if failure=="drift":
        assert response.status_code==409 and not seq
    else:
        assert response.status_code==200,response.text[:230]
        report=response.json()["report"]
        if failure=="none":
            assert seq==[("登记承运商",""),("应用承运商","action1"),("保存发运单","action2")]
            # A completion flag alone is not independent ledger evidence.
            assert report["status"]=="UNVERIFIED" and not report["save_verified"]
        else:
            assert len(seq)==1 and report["status"]!="COMPLETED" and not report["save_verified"]
    assert run(office,record,p["token"]).status_code==409
    assert desktop_flow.bound_step.get() is None


async def test_wait_observes_readiness_only_and_never_exceeds_deadline(monkeypatch):
    calls=[]
    def poll():
        calls.append(1)
        return len(calls)==2
    await plan_desktop.await_ready(poll,1)
    assert len(calls)==2
    with pytest.raises(desktop_target.WindowRefused):
        await plan_desktop.await_ready(lambda:False,0)
    def ambiguous():
        raise desktop_target.WindowRefused("WINDOW_AMBIGUOUS","ambiguous")
    with pytest.raises(desktop_target.WindowRefused, match="ambiguous"):
        await plan_desktop.await_ready(ambiguous,1)
    clock=SimpleNamespace(now=0)
    monkeypatch.setattr(plan_desktop,"time",SimpleNamespace(monotonic=lambda:clock.now))
    def late():
        clock.now+=2
        return True
    with pytest.raises(desktop_target.WindowRefused):
        await plan_desktop.await_ready(late,1)
