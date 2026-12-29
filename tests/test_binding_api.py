"""D1 native receipt, authenticated route and transport rules."""
import pytest
from fastapi.testclient import TestClient
from packages.openjiuwen_legacy_mcp.field_binding import Refused


def test_journal_is_complete_and_lossless():
    from packages.openjiuwen_legacy_mcp.binding_window import parse_evidence
    fields = ["id", "name"]
    assert parse_evidence("0", fields) == []
    assert parse_evidence("1\r\nSAVED|00001|甲", fields) == [
        ("SAVED", {"id":"00001","name":"甲"})]
    for malformed in ("", "1", "0\nSAVED|1|2", "1\nSAVED|1", "1\nPENDING|1|2",
                      "1\nSAVED|1|2|3","1\nSAVED||甲", "1\nDISCARDED|1|"):
        with pytest.raises(Refused):
            parse_evidence(malformed, fields)


def test_authenticated_binding_routes_refuse_extra_grants(monkeypatch, tmp_path):
    from apps.ops_console.backend import api
    from apps.ops_console.backend.routers import desktop_bindings
    from test_fill_handoff import Window
    monkeypatch.setattr(api,"RUNTIME_DIR",tmp_path)
    w = Window()
    monkeypatch.setattr(desktop_bindings,"BindingWindow",lambda *_: w)
    monkeypatch.setenv("BEEBRIDGE_LOCAL_NO_AUTH","1")
    monkeypatch.setenv("BEEBRIDGE_ENV", "development")
    c = TestClient(api.app)
    url = "/api/desktop/bindings/"
    source = {"profile_id":"dispatch","title_regex":"^Dispatch$"}
    sheet = c.post(url+"inspect",json=source)
    assert sheet.status_code == 200, sheet.text
    params = {**source,"fingerprint":sheet.json()["fingerprint"],"version":""}
    names = {"A":"单号","B":"客户"}
    assert c.post(url+"save",json={**params,"mapping":names,"eligible":True}).status_code == 422
    params["version"] = c.post(url+"save",json={**params,"mapping":names}).json()["version"]
    params["values"] = {"A":"0001","B":"测试客户"}
    preview = c.post(url+"preview",json=params).json()
    assert preview["allowed"] and not w.writes
    assert c.post(url+"fill",json={**params,"approved":True}).status_code == 422
    assert c.post(url+"fill",json={**params,"token":"forged"}).status_code == 409
    assert not w.writes
    result = c.post(url+"fill",json={**params,"token":preview["token"]}).json()
    assert result["status"] == "HANDOFF" and w.writes == ["A","B"]
    assert c.post(url+"check",json={"action_id":result["action_id"]}).json() == result
    assert len(c.post(url+"history",json={}).json()["items"]) == 1
    monkeypatch.setenv("BEEBRIDGE_LOCAL_NO_AUTH","0")
    monkeypatch.setattr(api,"_get_console_api_key",lambda:"local-test-credential")
    monkeypatch.setattr(api,"_is_local_desktop_mode",lambda:False)
    for route in ("inspect","save","preview","fill","history","check"):
        assert c.post(url+route,json=source).status_code in (401,403,503)


def test_counted_view_accepts_reviewed_layout_but_no_risk_override():
    from packages.openjiuwen_legacy_mcp.binding_window import validate_layout
    layout = dict(document="504", history="600",
                  inputs=[["504","业务单号"], ["502","接收单位"]],
                  fixed={"601":["static","业务单号"], "602":["static","接收单位"],
                         "707":["button","登记"]})
    assert validate_layout(layout) == ("n504", ["n504","n502"], "n600")
    for invalid in (dict(history="504"),dict(document="600"),
                    dict(inputs=[["504","业务单号"],["502","付款金额"]]),
                    dict(inputs=[["504","业务单号"],["502","收款人"]]),
                    dict(inputs=[["504","业务单号"],["504","客户"]]),
                    dict(fixed={"401":["static","隐藏金额"]})):
        with pytest.raises(Refused):
            validate_layout(layout | invalid)


def test_fill_only_scope_cannot_be_used_by_generic_runner(tmp_path):
    import json
    from packages.openjiuwen_legacy_mcp import desktop_session, operation_store
    from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused
    db=tmp_path/"web_requests.db"
    operation_store.migrate(db)
    folder=tmp_path/"desktop_fill_trust"
    folder.mkdir()
    (folder/("a"*64+".json")).write_text(json.dumps(dict(executable="DispatchDesk.exe")))
    for alias in ("original","another"):
        key = ("local","desktop:"+alias,"EXECUTE","0001")
        with pytest.raises(WindowRefused):
            desktop_session.bind(db,key,"program:dispatchdesk.exe","root")
        assert operation_store.inspect_operation(db,key) is None
    desktop_session.bind(db,("local","desktop:other","EXECUTE","B"),"program:else.exe","root")


def test_fill_only_renamed_image_cannot_be_run_generically(tmp_path):
    import hashlib
    import json
    from packages.openjiuwen_legacy_mcp import desktop_session
    from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused
    program=tmp_path/"renamed.exe"
    program.write_bytes(b"test binary")
    folder=tmp_path/"desktop_fill_trust"
    folder.mkdir()
    digest=hashlib.sha256(program.read_bytes()).hexdigest()
    (folder/(digest+".json")).write_text(json.dumps(dict(executable="original.exe", sha256=digest)))
    with pytest.raises(WindowRefused):
        desktop_session.require_generic_access(tmp_path,"program:renamed.exe",program)
