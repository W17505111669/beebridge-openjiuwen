"""Exercise the HTTP policy, restart, decision, and ledger boundaries without external targets."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from apps.ops_console.backend import api, execution_service as svc
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger, ExternalMemoryStore
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer
from packages.openjiuwen_legacy_mcp.schemas import TargetSystemProfile


async def test_resume_preserves_disabled_treasury(monkeypatch):
    from apps.ops_console.backend.routers.approvals import _resume_web
    async def run(req, **kwargs):
        assert req.sync_treasury is False
        return {"status": "POSTED"}
    monkeypatch.setattr(svc, "_run_trigger_via_engine", run)
    rec = SimpleNamespace(run_id="R", interrupt_id="I", tool_name="erp.create_voucher", idempotency_key="T")
    await _resume_web(rec, dict(vendor="A", idempotency_key="T", sync_treasury=False, amount=60000), "dolibarr-erp-sync", None)


def profile(key="total_cost", binding="total_cost"):
    return TargetSystemProfile(
        profile_id="qa-local", display_name="QA", base_url="http://127.0.0.1:39171",
        entry_path="/form", list_path="/list", amount_field_key=binding,
        custom_fields=[dict(key=key, selector="#amount"), dict(key="note", selector="#note"),
                       dict(key="proof", selector="#file", field_type="file"),
                       dict(key="access", selector="#pwd", field_type="password")],
    )


@pytest.fixture
def site(monkeypatch, tmp_path):
    monkeypatch.setenv("BEEBRIDGE_LOCAL_NO_AUTH", "true")
    monkeypatch.setattr(api, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(api, "SKILLS_ROOT", tmp_path / "skills")
    monkeypatch.setattr(api, "LEDGER", AuditLedger(tmp_path / "audit.json"))
    monkeypatch.setattr(api, "MEMORY_STORE", ExternalMemoryStore(store_path=tmp_path / "memory.json"))
    monkeypatch.setattr(api, "CHECKPOINTER", PersistentInterruptCheckpointer(tmp_path / "interrupts.json", redis_url=""))
    monkeypatch.setattr(api, "EVENT_BUS", api.ConsoleEventBus(max_history=100, redis_url=""))
    state = SimpleNamespace(profile=profile(), writes=[], health=[], result="POSTED", client=TestClient(api.app))

    async def probe(self, url):
        state.health.append(url)
        return SimpleNamespace(status_code=200)

    async def write(prof, data, **kwargs):
        state.writes.append(data)
        if state.result == "timeout":
            raise RuntimeError("ack timeout")
        # This synthetic endpoint has just received and recorded this specific request.
        return dict(status=state.result, send_action_id=kwargs["check_write"].action_id, healed=False, twin_passed="", outbound_prod_calls=1,
                    token_used=0, prompt_tokens=0, completion_tokens=0, latency_ms=0, model_name="local",
                    skill_version="1", reconciliation_rate=1.0, **getattr(state, "evidence", {}))

    monkeypatch.setattr(svc.httpx.AsyncClient, "get", probe)
    monkeypatch.setattr(svc, "execute_profile_order_with_twin", write)
    monkeypatch.setattr(svc, "ensure_local_expense_portal_running", lambda: None)
    monkeypatch.setattr(svc, "_resolve_profile_sync", lambda pid: state.profile)
    monkeypatch.setattr(svc, "_build_workflow_engine", lambda: pytest.fail("Unexpected ERP operation"))
    state.trigger = lambda **kw: state.client.post("/api/mcp/trigger", json=dict(
        {"profile_id": state.profile.profile_id, "idempotency_key": "T-001", "vendor": "Lab",
         "payload": {"total_cost": 63000}}, **kw))
    state.decide = lambda iid, **kw: state.client.post("/api/approvals/" + iid + "/resume",
                                                       json={"decision": "APPROVE", **kw})
    state.rows = lambda mode="latest": state.client.get("/api/runs?history=" + mode).json()["items"]
    return state


@pytest.mark.parametrize("key,binding", [("amount", None), ("total_cost", "total_cost")])
def test_exact_amount_and_linked_approval_survive_restart(site, key, binding):
    site.profile = profile(key, binding)
    body = {key: "63000.00", "note": "Lab"}
    pending = site.trigger(payload=body).json()
    assert pending["status"] == "PENDING_APPROVAL" and pending["amount"] == 63000
    iid = pending["interrupt_id"]
    assert site.trigger(payload=body).json()["interrupt_id"] == iid
    assert site.trigger(payload={key: "50"}).status_code == 409
    assert not site.writes
    api.CHECKPOINTER = PersistentInterruptCheckpointer(api.RUNTIME_DIR / "interrupts.json", redis_url="")
    api._INTERRUPT_PROFILES.pop(iid, None)
    resumed = site.decide(iid)
    assert resumed.status_code == 200, resumed.text
    out = resumed.json()["execution_result"]
    assert out["status"] == "POSTED" and out["amount"] == 63000
    assert len(site.writes) == 1 and site.writes[0]["amount"] == 63000
    assert float(site.writes[0][key]) == 63000
    assert site.trigger(payload=body).json()["run_id"] == out["run_id"]
    assert site.trigger(payload=body, approved_interrupt_id=iid, idempotency_key="other").status_code == 409
    assert site.decide(iid, decision="REJECT").status_code == 409
    assert api.CHECKPOINTER.get(iid).status == "APPROVED"
    assert len(site.writes) == len(api.LEDGER.list_bundles()) == len(site.rows()) == 1
    rows = site.rows("events")
    assert [row["status"] for row in rows] == ["POSTED", "PENDING_APPROVAL"]
    assert rows[0]["decision"] == "APPROVED"
    assert all(row["root_run_id"] == pending["run_id"] and row["interrupt_id"] == iid
               and row["amount"] == 63000 for row in rows)


@pytest.mark.parametrize("body", [
    {"amount": 100}, {"payload": {}}, {"payload": {"total_cost": ".001"}},
    {"payload": {"total_cost": 63000, "amount": 20}},
    {"payload": {"total_cost": 63000, "idempotency_key": "other"}},
    {"payload": {"total_cost": 63000, "vendor": "other"}},
])
def test_inconsistent_payload_fails_before_target_access(site, body):
    assert site.trigger(**body).status_code == 422
    assert not site.writes and not site.health


def test_mapping_must_reference_the_real_field(site):
    site.profile = profile("total_cost", None)
    assert site.trigger(payload={"amount": 1, "total_cost": 63000}).status_code == 422
    with pytest.raises(ValueError):
        profile("amount", "")
    with pytest.raises(ValueError):
        profile("total_cost", "missing")


def test_no_amount_form_never_invents_an_amount(site):
    site.profile = profile("count", "")
    assert site.trigger(payload={"count": 2}).json()["amount"] is None
    assert "amount" not in site.writes[0]
    assert site.rows()[0]["amount"] is None
    pending = site.trigger(idempotency_key="B", payload={"count": 2}, amount=50000).json()
    assert pending["status"] == "PENDING_APPROVAL"


@pytest.mark.parametrize("decision,auto,status", [
    ("REJECT", True, "REJECTED_BLOCKED"), ("REJECT", False, "REJECTED_BLOCKED"),
    ("APPROVE", False, "APPROVED_NOT_EXECUTED"),
])
def test_unexecuted_decision_closes_pending_without_erp(site, decision, auto, status):
    pending = site.trigger(amount=63000).json()
    iid = pending["interrupt_id"]
    response = site.decide(iid, decision=decision, auto_execute=auto)
    assert response.status_code == 200 and response.json()["status"] == status
    assert response.json()["execution_result"] is None
    if decision == "REJECT":
        assert response.json()["void_result"]["attempted"] is False
        assert api.LEDGER.list_bundles()[-1].outcome == status
        assert api.EVENT_BUS.active_roles["guardian"] == "REJECTED"
    else:
        assert api.EVENT_BUS.hitl_recoveries_count == 0
    assert site.trigger(amount=63000).status_code == 409
    assert site.decide(iid).status_code == 409
    assert [row["status"] for row in site.rows()] == [status]
    assert len(site.rows("events")) == 2
    assert not site.writes


def test_legacy_unknown_phase_needs_review(site):
    old = api.CHECKPOINTER.suspend("r1", "key", "tool", "old", "high", 1, {"profile_id": "old"})
    assert site.decide(old.interrupt_id, decision="REJECT").json()["void_result"]["status"] == "REVIEW_REQUIRED"
    assert site.rows()[0]["status"] == "REVIEW_REQUIRED"


def test_simultaneous_submits_write_once_and_replay_without_probing(site):
    def submit(_):
        return site.trigger(payload={"total_cost": 49999.99})
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(submit, range(2)))
    assert {r.status_code for r in responses}.issubset({200, 409})
    assert submit(3).json()["idempotent_replay"]
    assert len(site.writes) == len(site.rows()) == len(site.health) == 1


def test_pending_redacted_password_never_written_as_plain_text(site):
    iid = site.trigger(payload={"total_cost": 63000, "access": "masked-for-test"}, amount=63000).json()["interrupt_id"]
    assert "masked-for-test" not in (api.RUNTIME_DIR / "interrupts.json").read_text("utf-8")
    assert site.decide(iid).status_code in (409, 422)
    assert not site.writes


def test_direct_upload_and_restaging_use_contents_not_paths(site, tmp_path):
    attachment = tmp_path / "other" / "receipt.txt"
    attachment.parent.mkdir()
    attachment.write_bytes(b"original")
    staged = tmp_path / "staged_uploads" / "folder" / "receipt.txt"
    staged.parent.mkdir(parents=True)
    staged.write_bytes(b"original")
    first = site.trigger(payload={"total_cost": 20, "proof": str(attachment)})
    assert first.json()["status"] == "POSTED"
    assert site.trigger(payload={"total_cost": 20, "proof": [str(staged)]}).json()["idempotent_replay"]
    staged.write_bytes(b"revised")
    assert site.trigger(payload={"total_cost": 20, "proof": [str(staged)]}).status_code == 409
    assert len(site.writes) == 1
    assert str(attachment) not in str(site.rows()[0]["payload"].get("proof"))


def test_concurrent_conflicting_decisions_cannot_overwrite_each_other(site):
    iid = site.trigger().json()["interrupt_id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda d: site.decide(iid, decision=d), ["APPROVE", "REJECT"]))
    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = next(r.json() for r in responses if r.status_code == 200)
    assert api.CHECKPOINTER.get(iid).status == winner["item"]["status"]
    assert len(site.writes) == int(winner["status"] == "POSTED")
    assert len(site.rows("events")) == 2
    assert site.rows()[0]["status"] == winner["status"]


def test_pending_reject_applies_to_expense_only(site):
    site.profile = svc.load_target_profile("legacy-expense-portal")
    assert site.trigger(amount=100, tax_id="AC", payload={"amount": 50000}).status_code == 422
    assert site.trigger(amount=100, tax_id="AC", payload={"idempotency_key": "K"}).status_code == 422
    iid = site.trigger(amount=50001, tax_id="AC", payload={}).json()["interrupt_id"]
    assert site.trigger(amount=1, tax_id="AC", payload={}).status_code == 409
    assert site.decide(iid, decision="REJECT").json()["status"] == "REJECTED_BLOCKED"
    assert site.trigger(amount=1, tax_id="AC", payload={}).status_code == 409
    assert not site.writes and not site.health


def test_early_decision_keeps_approval_available(site, monkeypatch):
    original = api.CHECKPOINTER.asuspend
    rejected = []
    async def suspend(**kwargs):
        rec = await original(**kwargs)
        import asyncio
        result = await asyncio.to_thread(site.decide, rec.interrupt_id)
        rejected.append(result.status_code)
        return rec
    monkeypatch.setattr(api.CHECKPOINTER, "asuspend", suspend)
    iid = site.trigger().json()["interrupt_id"]
    assert rejected == [409] and not site.writes
    assert site.decide(iid).json()["status"] == "POSTED"
    assert len(site.writes) == 1


def test_receipts_pending_replay_and_rejection_do_not_interfere_with_different_profiles(site):
    site.profile = svc.load_target_profile("legacy-expense-portal")
    pending = site.trigger(amount=50000, tax_id="AC", payload={}).json()
    assert site.trigger(amount=50000, tax_id="AC", payload={}).json()["interrupt_id"] == pending["interrupt_id"]
    assert site.decide(pending["interrupt_id"]).json()["execution_result"]["status"] == "POSTED"
    assert site.trigger(amount=50000, tax_id="AC", payload={}).json()["idempotent_replay"]
    assert site.rows()[0]["amount"] == 50000
    site.profile = profile()
    assert site.trigger().json()["status"] == "PENDING_APPROVAL"
    assert len(site.writes) == 1


@pytest.mark.parametrize("action", ["profile", "timeout", "UNVERIFIED"])
def test_approved_failure_has_final_history_and_blocks_replay(site, action):
    iid = site.trigger(amount=63000).json()["interrupt_id"]
    if action == "profile":
        site.profile.entry_path = "/other"
    else:
        site.result = action
    result = site.decide(iid)
    if action == "profile":
        assert result.status_code == 409 and not site.writes
    else:
        assert len(site.writes) == 1
    assert site.trigger(amount=63000).status_code == 409
    assert len(site.rows()) == 1
    assert site.rows()[0]["status"] in ("UNVERIFIED", "FAILED")
    assert site.rows()[0]["decision"] == "APPROVED"


def test_f12_receipt_alone_is_never_void_authority(site, monkeypatch):
    attempts = []

    async def void(*args, **kwargs):
        attempts.append(args[2])
        return dict(status="VOIDED", affected=0)

    monkeypatch.setattr(svc, "void_profile_record_via_ui", void)
    response = site.trigger(faults=["F12"], payload={"total_cost": 25}, tax_id="AC")
    assert response.json()["status"] == "REVIEW_REQUIRED"
    assert site.rows()[0]["status"] == api.LEDGER.list_bundles()[-1].outcome == "REVIEW_REQUIRED"
    assert attempts == []


@pytest.mark.parametrize("status,ledger,expected", [
    ("NOT_FOUND", "", "REVIEW_REQUIRED"), ("ALREADY_VOIDED", "", "REVIEW_REQUIRED"),
    ("VOIDED", "POSTED", "REVIEW_REQUIRED"), ("VOIDED", "VOIDED", "ROLLED_BACK"),
    ("WRONG_OBJECT", "VOIDED", "REVIEW_REQUIRED"),
])
def test_compensation_requires_matching_void_record(site, monkeypatch, status, ledger, expected):
    from packages.openjiuwen_legacy_mcp.compensation import Creation, VoidPlan
    from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows

    target = site.profile.base_url + site.profile.entry_path
    detail = site.profile.base_url + "/detail/8"
    created = dict(idempotency_key="T-001", status="POSTED", vendor="Lab", amount=25, tax_id="AC",
                   rowid=8, detail_url=detail)
    site.evidence = dict(run_id="web-run", ui_rows=EvidenceRows([created], complete=True),
                         reconcile_checks={"submitted": True}, detail_url=detail)
    plan = VoidPlan("web-run", "T-001", "Lab", 2500, "AC", (Creation("qa-local", target, "8"),), True)
    actions = []

    def consume(proof):
        assert proof == plan and actions == ["read"]
        actions.append("permit")
        return True

    monkeypatch.setattr(api, "WEB_VOID_AUTHORITY", SimpleNamespace(lookup=lambda key: plan, consume=consume),
                        raising=False)

    async def void(*args, **kwargs):
        assert kwargs["detail_url"] == detail
        actions.append("void")
        if status == "WRONG_OBJECT":
            return dict(status="VOIDED", rowid="11", affected=1, idempotency_key="T-001")
        return {"status": status, "affected": int(status == "VOIDED"), "idempotency_key": "T-001", "rowid": "8"}

    async def query(*args, **kwargs):
        actions.append("read")
        return EvidenceRows([dict(created, status=ledger if "void" in actions else "POSTED")], complete=True)

    monkeypatch.setattr(svc, "void_profile_record_via_ui", void)
    monkeypatch.setattr(svc, "query_profile_records_via_ui", query, raising=False)
    response = site.trigger(faults=["F12"], payload={"total_cost": 25}, tax_id="AC")
    assert actions == ["read", "permit", "void", "read"]
    if status == "WRONG_OBJECT":
        assert response.json()["rollback_steps"][0]["result"]["rowid"] == "11"
    assert response.json()["status"] == expected
    assert site.rows()[0]["status"] == api.LEDGER.list_bundles()[-1].outcome == expected
    if expected == "ROLLED_BACK":
        facts = site.rows()[0]["evidence_v2"]
        assert facts == api.LEDGER.list_bundles()[-1].evidence_v2
        proof = facts["evidence_refs"]["compensation"]
        assert proof["original_run_id"] == "web-run"
        target_fact, = proof["targets"]
        assert target_fact["source"] == target and target_fact["rowid"] == "8"
        assert target_fact["status"] == "VOIDED" and target_fact["read_at"]
