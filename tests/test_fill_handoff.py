"""Use a temporary real shared B store and observable field adapter."""
import pytest
from test_field_binding import sample
from packages.openjiuwen_legacy_mcp import operation_store as store
from packages.openjiuwen_legacy_mcp.field_binding import Refused
from packages.openjiuwen_legacy_mcp.fill_handoff import FillService


class Window:
    def __init__(self):
        self.sheet = sample()
        self.writes = []
        self.fail = False

    def observe(self, profile_id, title_regex):
        return self.sheet

    def write(self, sheet, key, value):
        self.writes.append(key)
        self.sheet.values[key] = value
        if self.fail:
            self.sheet.instance = "other window"
            raise RuntimeError("lost window")


@pytest.fixture
def ready(tmp_path):
    w = Window()
    store.migrate(tmp_path / "web_requests.db")
    service = FillService(tmp_path, w)
    target = dict(profile_id="dispatch", title_regex="^Dispatch$")
    fp = w.sheet.fingerprint
    saved = service.save(**target, fingerprint=fp, version="", mapping={"A":"单号","B":"姓名"})
    request = dict(**target, fingerprint=fp, version=saved["version"], values={"A":"00042", "B":"测试收件人"})
    preview = service.preview(**request)
    assert preview["allowed"] and not w.writes
    return w, service, dict(**request, token=preview["token"])


def test_fill_does_not_save_manual_target_verified_separately(tmp_path, ready):
    w, service, request = ready
    out = service.fill(**request)
    assert out["status"] == "HANDOFF" and w.writes == ["A","B"]
    key = ("local","desktop:dispatch","EXECUTE","00042")
    assert store.inspect_operation(service.db,key)["state"] == "UNVERIFIED"
    assert store.reserve(service.db,key,"changed") == "CONFLICT"
    new = FillService(tmp_path,w)
    assert new.history()["items"][0]["status"] == "HANDOFF"
    assert "测试收件人" not in str(new.history())
    w.sheet.evidence = [("SAVED", {"A":"00042","B":"wrong"})]
    assert new.check(out["action_id"])["status"] != "MANUAL_SAVED"
    w.sheet.evidence = [("SAVED", dict(request["values"]))]
    assert new.check(out["action_id"])["status"] == "MANUAL_SAVED"
    assert store.inspect_operation(service.db,key)["state"] != "VERIFIED"
    assert w.writes == ["A","B"]


def test_partial_edit_crash_blocks_repeat(tmp_path, ready):
    w, service, request = ready
    w.fail = True
    result = service.fill(**request)
    assert result["status"] == "INPUT_UNVERIFIED"
    assert result["fields"][0]["state"] == "UNKNOWN"
    assert result["fields"][1]["state"] == "NOT_STARTED"
    assert FillService(tmp_path,w).history()["items"][0] == result
    w.sheet.values = {"A":"","B":""}
    assert not service.preview(**{k:v for k,v in request.items() if k!="token"})["allowed"]
    assert w.writes == ["A"]


@pytest.mark.parametrize("alter", ["target","before","values","token","policy","version","ledger"])
def test_stale_preview_never_touches_target(ready, alter):
    w, service, request = ready
    if alter == "target":
        w.sheet.instance = "two"
    if alter == "before":
        w.sheet.values["B"] = "someone"
    if alter == "values":
        request["values"]["A"] = "00043"
    if alter == "token":
        request["token"] = "bogus"
    if alter == "version":
        request["version"] = "old"
    if alter == "ledger":
        w.sheet.evidence = [("SAVED", dict(request["values"]))]
    if alter == "policy":
        w.sheet.reasons.append("POLICY")
    with pytest.raises(Refused):
        service.fill(**request)
    assert not w.writes


def test_damaged_audit_freezes_before_input(tmp_path, ready):
    w,service,req = ready
    (tmp_path/"audit_ledger.json").write_text("corrupt", encoding="utf8")
    with pytest.raises(Refused):
        service.fill(**req)
    assert not w.writes


def test_seals_only_the_observed_handoff_without_values(tmp_path, ready):
    from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
    w,service,req = ready
    out = service.fill(**req)
    ledger = AuditLedger(tmp_path/"audit_ledger.json")
    assert ledger.verify_audit_chain()
    entry, = ledger.list_bundles()
    assert entry.evidence_v2["action_id"] == out["action_id"]
    assert entry.evidence_v2["business_state"] == "UNVERIFIED"
    assert "测试收件人" not in entry.model_dump_json()


def test_discard_requires_confirmed_clear_and_no_delayed_commit(ready):
    w, service, req = ready
    action = service.fill(**req)["action_id"]
    w.sheet.values = {"A":"","B":""}
    assert service.check(action)["status"] == "HANDOFF"
    w.sheet.evidence = [("DISCARDED", dict(req["values"])), ("SAVED", dict(req["values"]))]
    assert service.check(action)["status"] != "MANUAL_DISCARDED"
    w.sheet.evidence = [("DISCARDED", dict(req["values"]))]
    assert service.check(action)["status"] == "MANUAL_DISCARDED"


def test_proven_unsent_keeps_key_without_blocking_handoffs(ready,monkeypatch):
    w, service, req = ready
    count = 0
    def changed(*_):
        nonlocal count
        count += 1
        if count > 1:
            w.sheet.instance = "replaced"
        return w.sheet
    monkeypatch.setattr(w,"observe",changed)
    with pytest.raises(Refused):
        service.fill(**req)
    assert not w.writes
    item = service.history()["items"][0]
    assert item["status"] == "NOT_SENT"
    assert service.check(item["action_id"]) == item
    assert store.reserve(service.db,("local","desktop:dispatch","EXECUTE","00042"),"new")=="CONFLICT"


@pytest.mark.parametrize("sensitive", ["Payee","收款人","账 号","PＡYMENT"])
def test_renaming_an_input_as_sensitive_cannot_grant_permission(ready, sensitive):
    w, service, req = ready
    saved=service.save(profile_id="dispatch", title_regex="^Dispatch$", version=req["version"],
                       mapping={"A":"单号","B":sensitive}, fingerprint=req["fingerprint"])
    req.pop("token")
    with pytest.raises(Refused):
        service.preview(**dict(req, version=saved["version"]))
    assert not w.writes
