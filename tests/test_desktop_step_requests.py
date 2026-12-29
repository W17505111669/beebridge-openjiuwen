"""Exercise the separate-request HTTP path with an in-memory window and real local registry."""
from types import SimpleNamespace

import pytest

from apps.ops_console.backend import api
from apps.ops_console.backend.routers import desktop as router
from packages.openjiuwen_legacy_mcp import desktop_auto_agent as desktop
from packages.openjiuwen_legacy_mcp import desktop_transition as transfer
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node
from packages.openjiuwen_legacy_mcp.desktop_outcome import Window, Observation
from test_desktop_hold import agent as agent
from test_web_transactions import site as site


@pytest.fixture
def order(site,agent,monkeypatch):
    win = agent.backend
    pages = {"基本信息":{"合同编号":"000013","客户名称":"合成客户","联系人":"甲","交付方式":"客户自提"},
             "交付":{"联系人":"","交付日期":"","交付地址":""}}
    actions = []
    data = SimpleNamespace(page="交付",instance="original",actions=actions,pages=pages)
    delivery = {"联系人":"乙","交付日期":"2026-12-31"}
    settlement = {"联系人":"丙","合同金额":"123.45","结算方式":"月结30天"}

    def inspect(hwnd):
        controls = []
        for i,(name,val) in enumerate(pages[data.page].items()):
            y = .12 + i*.16
            controls.extend([Node(str(12+2*i),"Static",name,(.02,y,.2,.06)),
                             Node(str(13+2*i),"Edit",val,(.26,y,.6,.06), enabled=name!="交付地址")])
        nav = data.page=="交付"
        controls.append(Node("23","Button","下一页" if nav else "保存",(.43,.76,.2,.08),
                             native_id="902" if nav else "900"))
        return controls

    def change(_,x,y,value):
        name = list(pages[data.page])[round((y-.15)/.16)]
        actions.append((data.page,name,value))
        pages[data.page][name] = value

    def click(*_):
        actions.append((data.page,"click"))
        if data.page=="交付":
            pages["结算"] = dict.fromkeys(settlement,"")
            data.page = "结算"

    def observe(backend, hwnd, kind):
        assert data.page == {"delivery":"交付","settlement":"结算"}[kind]
        return transfer.View(kind,data.instance,"","native",dict(pages[data.page]),
                             {k:dict(v) for k,v in pages.items() if k!=data.page},
                             {},"23","",transfer.CONTRACT_EDITING,"")

    def outcome(*_):
        return Observation(window=Window(1,7,"Demo",0,True),page=data.page,number="000013",
                           labels=frozenset({"保存成功"}) if ("结算","click") in actions else frozenset())

    def build(**kwargs):
        service = original(backend=win,**kwargs)
        service._window_pid = lambda _:7
        return service

    def send(goal,params):
        response = site.client.post("/api/desktop/auto-run",json={
            "title_regex":"Demo","profile_id":"demo","goal":goal,"params":params})
        assert response.status_code==200,response.text[:200]
        return response.json()

    original = desktop.DesktopAutoAgent
    monkeypatch.setattr(router,"DesktopAutoAgent",build)
    monkeypatch.setattr(desktop,"DesktopAutoAgent",build)
    monkeypatch.setattr(win,"inspect_controls",inspect)
    monkeypatch.setattr(win,"set_control_text",change)
    monkeypatch.setattr(win,"click_relative",click)
    monkeypatch.setattr(win,"matching_windows",lambda *_:[win.find_window("Demo")],raising=False)
    monkeypatch.setattr(win,"window_process_id",lambda _:7,raising=False)
    monkeypatch.setattr(win,"window_usable",lambda _:True,raising=False)
    monkeypatch.setattr(win,"writable_child",lambda *_:True,raising=False)
    monkeypatch.setattr(win,"_get_process_name",lambda _:"FormLabPro.exe",raising=False)
    monkeypatch.setattr(desktop.desktop_session,"registered_profile",lambda *_:agent.auto_discover(
        "Demo",profile_id="demo",executable_name="FormLabPro.exe")[0])
    monkeypatch.setattr(desktop.desktop_tabs,"plan",lambda hwnd,b,c,params,goal:
                        desktop.desktop_tabs._plan(pages,data.page,3,params,goal))
    monkeypatch.setattr(transfer,"Win32DesktopBackend",type(win))
    monkeypatch.setattr(transfer,"observe",observe)
    monkeypatch.setattr(desktop.desktop_outcome,"observe",outcome)
    monkeypatch.setattr(desktop.desktop_outcome,"_window",lambda *_:outcome().window)
    data.next = lambda:send("下一页",delivery)
    data.save = lambda:send("保存",settlement)
    data.billing = settlement
    return data


@pytest.mark.parametrize("failure",["none","parent","new process","duplicate","changed amount"])
def test_new_request_must_prove_same_task_and_cannot_resend(order,failure):
    first=order.next()
    assert first["status"]=="NAVIGATED", first["message"]
    assert order.actions == [("交付","联系人","乙"),("交付","交付日期","2026-12-31"),("交付","click")]
    if failure=="parent":
        order.pages["基本信息"]["客户名称"]="不同客户"
    if failure=="new process":
        order.instance="other"
    result=order.save()
    if failure in {"parent","new process"}:
        assert result["status"]=="REVIEW_REQUIRED"
        assert len(order.actions)==3
        return
    assert result["status"]=="COMPLETED",result.get("message")
    assert result["root_run_id"]==first["run_id"] and result["action_id"]!=first["action_id"]
    assert order.pages["结算"]==order.billing
    if failure in {"duplicate","changed amount"}:
        if failure=="changed amount":
            order.billing["合同金额"]="234.56"
        assert order.save()["status"]=="REVIEW_REQUIRED"
    assert len(order.actions)==7 and order.actions.count(("结算","click"))==1


def test_high_value_join_suspends_before_any_terminal_edit(site,order):
    first=order.next()
    order.billing["合同金额"]="63000.00"
    pending=order.save()
    assert pending["status"]=="PENDING_APPROVAL" and len(order.actions)==3
    rec=api.CHECKPOINTER.get(pending["interrupt_id"])
    assert rec.run_id==first["run_id"] and rec.payload["continuation"]==first["action_id"]
    assert not pending["save_verified"]
    assert order.save()["status"] in {"REVIEW_REQUIRED","PENDING_APPROVAL"} and len(order.actions)==3
    # A different amount does not create another authorization or another document.
    order.billing["合同金额"]="123.45"
    assert order.save()["status"]=="REVIEW_REQUIRED"
    assert len(order.actions)==3 and not any(order.pages["结算"].values())
    assert api.CHECKPOINTER.get(pending["interrupt_id"]).status=="PENDING"


@pytest.mark.parametrize("outcome", ["approved","changed","restart","rejected"])
def test_synthetic_approval_can_only_continue_its_original_snapshot(site,order,monkeypatch,outcome):
    # In-memory fake window, new tmp_path checkpoint, no simulator or live approval.
    first=order.next()
    order.billing["合同金额"]="63000.00"
    pending=order.save()
    assert pending["status"]=="PENDING_APPROVAL" and len(order.actions)==3
    iid=pending["interrupt_id"]
    if outcome=="changed":
        order.pages["交付"]["联系人"]="另一位"
    if outcome=="restart":
        monkeypatch.setattr(transfer,"_SESSION","other process generation")
    response=site.decide(iid,decision="REJECT" if outcome=="rejected" else "APPROVE")
    if outcome=="approved":
        assert response.status_code==200,response.text[:220]
        result=response.json()["execution_result"]
        assert result["root_run_id"]==first["run_id"]
        assert result["status"]=="COMPLETED",result["message"]
        assert order.pages["结算"]==order.billing
    assert order.actions.count(("结算","click")) == int(outcome=="approved")
    count = len(order.actions)
    assert count==(7 if outcome=="approved" else 3)
    assert site.decide(iid).status_code==409
    assert len(order.actions)==count
