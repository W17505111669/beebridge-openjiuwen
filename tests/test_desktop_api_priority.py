"""Only an enrolled, account-bound service can outrank the live Windows controls."""
import json
from types import SimpleNamespace as NS

import httpx
import pytest

from packages.openjiuwen_legacy_mcp import desktop_actions, desktop_fields, desktop_review
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node
from packages.openjiuwen_legacy_mcp.desktop_target import WindowLease, WindowRefused
from test_desktop_hold import agent as agent, desktop


@pytest.fixture
def service(tmp_path, monkeypatch):
    from packages.openjiuwen_legacy_mcp import desktop_api as api
    from packages.openjiuwen_legacy_mcp.schemas import DesktopAppProfile
    image = "a"*64
    p = DesktopAppProfile(profile_id="demo", display_name="Demo", window_title_regex="Demo",
                          executable_name="example.exe", window_binding="single."+("d"*64+".")*2+image+".42")
    settings = dict(image_key=image, account="sample", catalog="http://127.0.0.1:8201/metadata",
                    records="http://127.0.0.1:8201/records", fields={"vendor":"Vendor"}, allow_create=True, require_token=False)
    entry = tmp_path/"desktop_api"/"demo.json"
    entry.parent.mkdir()
    entry.write_text(json.dumps(settings))
    be = NS(window_binding=p.window_binding, window_process_id=lambda _:42, window_usable=lambda _:True,
            _image_key=lambda *_:image, matching_windows=lambda _: [(1,"Demo",(0,0,320,200))],
            inspect_controls=lambda _:[Node("1","Static","Vendor",(.05,.20,.18,.07)),
                                       Node("2","Edit","",(.25,.20,.35,.07))])
    lease = WindowLease.capture(be, "Demo")
    s = NS(api=api,root=tmp_path,profile=p,entry=entry,settings=settings,be=be,lease=lease, log=[],
           catalog=dict(account="sample", fields={"vendor":["East","West"]}, read=True, create=True),
           ledger=dict(account="sample",complete=True,rows=[]), status=200, timeout=False)
    def handle(request):
        s.log.append(request)
        if request.method == "POST":
            if s.timeout:
                raise httpx.ReadTimeout("unknown", request=request)
            s.ledger["rows"].append(json.loads(request.content))
            return httpx.Response(201)
        body = s.catalog if request.url.path == "/metadata" else s.ledger
        return httpx.Response(s.status,json=body)
    monkeypatch.setattr(api, "_transport", lambda: httpx.MockTransport(handle))
    return s


def test_no_connection_no_network(service):
    s=service
    assert s.api.connect(s.root,"other",None) is None and not s.log
    c=s.api.connect(s.root,"demo",s.lease)
    assert c.options("Vendor")==("East","West") and c.can_create and c.can_read
    assert [request.method for request in s.log]==["GET"]


def test_writable_enrollment_must_not_fall_back_on_revocation(service):
    service.catalog["create"]=False
    with pytest.raises(WindowRefused):
        service.api.connect(service.root,"demo",service.lease)


def test_mixed_route_checks_api_after_windows_input_and_keeps_its_source(service):
    from packages.openjiuwen_legacy_mcp import desktop_register
    s=service
    s.settings["allow_create"]=False
    s.entry.write_text(json.dumps(s.settings))
    c=s.api.connect(s.root,"demo",s.lease)
    s.be.desktop_connection=c
    nodes=s.be.inspect_controls(1)
    b={"Vendor":desktop_fields.Binding("Vendor",nodes[1],"Vendor")}
    plan=c.baseline(s.lease,s.profile,b,{"Vendor":"East"})
    s.be.inspect_controls=lambda _:nodes
    nodes[1].text="East"
    assert desktop_actions.ready(plan,desktop_register.observe(s.lease,s.profile,plan))
    s.ledger["rows"].append({"vendor":"East"})
    assert not desktop_actions.ready(plan,desktop_register.observe(s.lease,s.profile,plan))
    nodes[1].text=""
    assert desktop_review.compare(plan,desktop_register.observe(s.lease,s.profile,plan))=="MATCH"
    s.entry.write_text(json.dumps(s.settings | {"account":"changed"}))
    with pytest.raises(WindowRefused):
        desktop_register.observe(s.lease,s.profile,plan)
    assert all(r.method=="GET" for r in s.log)


def test_header_only_auth_and_no_connection_secrets_in_description(service,monkeypatch):
    s=service
    s.settings["require_token"]=True
    s.entry.write_text(json.dumps(s.settings))
    monkeypatch.delenv("BEEBRIDGE_DESKTOP_TOKEN_DEMO",raising=False)
    with pytest.raises(WindowRefused):
        s.api.connect(s.root,"demo",s.lease)
    assert not s.log
    monkeypatch.setenv("BEEBRIDGE_DESKTOP_TOKEN_DEMO","synthetic-token")
    c=s.api.connect(s.root,"demo",s.lease)
    assert s.log[0].headers["Authorization"]=="Bearer synthetic-token"
    assert s.api.describe(c)==dict(registered=True,read=True,create=True,options=True)


@pytest.mark.parametrize("defect",["auth","bad_account","origin","image","redirect","duplicate","local","malformed"])
def test_refuse_missing_authority_without_silent_fallback(service,defect,monkeypatch):
    s=service
    if defect=="auth":
        s.status=403
    if defect=="bad_account":
        s.catalog["account"]="elsewhere"
    if defect=="origin":
        s.settings["records"]="http://127.0.0.1:8202/records"
    if defect=="image":
        s.settings["image_key"]="b"*64
    if defect=="redirect":
        s.status=302
    if defect=="duplicate":
        s.catalog["fields"]["vendor"]=["X","X"]
    if defect=="local":
        monkeypatch.setenv("BEEBRIDGE_LOCAL_ONLY","true")
        s.settings.update(catalog="https://example.invalid/catalog",records="https://example.invalid/list")
    s.entry.write_text("not-json" if defect=="malformed" else json.dumps(s.settings))
    with pytest.raises(WindowRefused):
        s.api.connect(s.root,"demo",s.lease)
    if defect in {"local","origin","image","malformed"}:
        assert not s.log
    assert all(r.method=="GET" for r in s.log)


def test_read_only_is_separate_from_creation_and_cannot_hide_an_extra_row(service):
    s=service
    s.settings["allow_create"]=False
    s.entry.write_text(json.dumps(s.settings))
    s.catalog["create"]=False
    c=s.api.connect(s.root,"demo",s.lease)
    assert c.can_read and not c.can_create
    b={"Vendor":desktop_fields.Binding("Vendor",s.be.inspect_controls(1)[1],"Vendor")}
    plan=c.baseline(s.lease,s.profile,b,{"Vendor":"East"})
    assert not plan.get("api_create")
    s.ledger["rows"].append({"vendor":"East"})
    assert desktop_review.compare(plan,c.observe(s.lease,s.profile))=="MATCH"
    s.ledger["rows"].append({"vendor":"extra"})
    assert desktop_review.compare(plan,c.observe(s.lease,s.profile))=="MISMATCH"
    s.ledger["complete"]=False
    with pytest.raises(WindowRefused):
        c.observe(s.lease,s.profile)


@pytest.mark.parametrize("timeout",[False,True])
async def test_preflight_then_one_authorized_post_no_ui_replay(agent,service,monkeypatch,timeout):
    from packages.twin_sandbox.profiles import register_desktop_profile
    s=service
    agent.standalone_steps=agent.auto_save=True
    agent.backend.vendor=""
    for name in ("window_process_id","window_usable","matching_windows","_image_key","window_binding"):
        monkeypatch.setattr(agent.backend,name,getattr(s.be,name),raising=False)
    monkeypatch.setattr(agent,"_window_pid",lambda _:42)
    monkeypatch.setattr(agent.backend,"_get_process_name",lambda _:"example.exe",raising=False)
    monkeypatch.setattr(desktop.desktop_outcome,"context_business_id",lambda *_:"")
    monkeypatch.setattr(agent.backend,"capture_window_png",lambda _:pytest.fail("API actions need no screenshot"))
    monkeypatch.setattr(desktop_actions,"post",lambda *_:pytest.fail("must not click after a POST"))
    register_desktop_profile(s.profile,persist_dir=s.root/"desktop_profiles")
    s.timeout=timeout
    args=dict(title_regex="Demo",profile_id="demo",params={"Vendor":"East"},goal="")
    dry=await agent.auto_run(**args,dry_run_dialog_cancel=True)
    assert dry.status=="DRY_RUN" and all(r.method=="GET" for r in s.log),dry.message
    out=await agent.auto_run(**args)
    assert out.business_id==dry.business_id and out.save_attempted
    assert out.status==("AWAITING_SAVE" if timeout else "SAVED"), (out.status,out.message)
    assert not agent.backend.vendor and not agent.backend.saved
    await agent.auto_run(**args)
    write,=[r for r in s.log if r.method=="POST"]
    assert write.headers["Idempotency-Key"] and json.loads(write.content)=={"vendor":"East"}
    assert agent.audit_ledger.verify_audit_chain()
    assert "East" not in json.dumps([b.evidence_v2 for b in agent.audit_ledger.list_bundles()])
    if timeout:
        result=await agent.auto_run(**(args | {"params":{"Vendor":"West"}}))
        assert result.status=="REVIEW_REQUIRED" and sum(r.method=="POST" for r in s.log)==1
