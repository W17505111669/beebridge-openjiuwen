"""Phase B review. Exercise the application paths with isolated books and real registries."""
import asyncio
from contextlib import asynccontextmanager
from threading import Barrier

import pytest

from packages.openjiuwen_legacy_mcp import intent, operation_store as store
from erp_form_fixture import routed_page
from test_compensation_proof import CHECK, ENTRIES, ERP, FIN, ORDER, Permit, books as books, gateway, proof, row, wf, workflow
from test_web_transactions import api, site as site, svc


execute_compiled = wf.Tier1CompiledExecutor.execute


def operation(books, target, kind=None):
    db = books.config["runtime_dir"] / "web_requests.db"
    tenant = wf.ERP_DB_NAME if target == ERP else wf.TREASURY_DB_NAME
    kind = kind or ("CREATE" if target == ERP else "SYNC_TREASURY")
    key = intent.identity(tenant, "dolibarr-erp-sync", kind, ORDER["idempotency_key"])
    return store.inspect_operation(db, key)


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("fail_at", [ERP, FIN])
@pytest.mark.parametrize("mode", ["route", "unconsumed", "no_request"])
async def test_no_write(books, monkeypatch, entry, fail_at, mode):
    fake = wf.Tier1CompiledExecutor.execute
    observed = []

    async def begin(self, run, skill, page, *args, **kwargs):
        if page.target != fail_at:
            return await fake(self, run, skill, page, *args, **kwargs)

        async def setup(*args):
            books.rows[fail_at].append(row(fail_at))
            observed.append((self.check_write.started, self.write_phase, self._sent_request))
            raise TimeoutError("route setup failed")

        if mode == "route":
            page.route = setup
            return await execute_compiled(self, run, skill, page, *args, **kwargs)
        books.rows[fail_at].append(row(fail_at))
        if mode == "unconsumed":
            return {"did_submit": True, "status": "POSTED"}
        async def fail(*args, **kwargs):
            self._begin_submit()
            observed.append((self.check_write.started, self.write_phase, self._sent_request))
            raise TimeoutError("fill interrupted before a request")

        routed_page(page)
        self._execute_steps = fail
        return await execute_compiled(self, run, skill, page, *args, **kwargs)

    begin.supports_write_gate = True
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", begin)
    out = await workflow(books, entry).execute_order(ORDER)
    assert out["status"] == out["business_state"] == "REVIEW_REQUIRED"
    assert books.attempts == ([] if fail_at == ERP else [ERP])
    assert not books.voids and operation(books, ERP)["state"] != "VERIFIED"
    assert operation(books, fail_at)["state"] == ("UNVERIFIED" if mode == "no_request" else "HOLD")
    if mode == "route":
        assert observed == [(False, "INITIALIZING", False)]
    if mode == "no_request":
        assert observed == [(True, "MAY_HAVE_SUBMITTED", False)]
    again = await gateway(books).erp_create_voucher(**ORDER)
    assert again["status"] not in {"POSTED", "RECONCILED"}
    assert books.attempts == ([] if fail_at == ERP else [ERP]) and not books.voids


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("target", [ERP, FIN])
async def test_lost_receipt_after_observed_send(books, monkeypatch, entry, target):
    fake = wf.Tier1CompiledExecutor.execute

    async def send(self, run, skill, page, *args, **kwargs):
        result = await fake(self, run, skill, page, *args, **kwargs)
        if page.target == target:
            self._sent_request = True
            raise TimeoutError("lost receipt")
        return result

    send.supports_write_gate = True
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", send)
    out = await workflow(books, entry).execute_order(ORDER)
    assert out["status"] == "POSTED" and out["business_state"] == "VERIFIED"
    assert books.attempts == [ERP, FIN] and not books.voids
    assert all(operation(books, t)["state"] == "VERIFIED" for t in [ERP, FIN])


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("current_id", [7, 8])
@pytest.mark.parametrize("via", ["create", "finance"])
async def test_switch(books, entry, current_id, via):
    books.lost.add(ERP)
    books.omit.add(FIN)
    first = await workflow(books, entry).execute_order(ORDER)
    assert first["status"] == "UNVERIFIED"
    assert first["receipt_refs"] == {"treasury": "9"}
    assert first["evidence_v2"]["evidence_refs"]["erp"] == ["7"]
    books.rows[ERP][0]["rowid"] = current_id
    books.rows[FIN].append(row(FIN))
    gw = gateway(books)
    second = (await gw.erp_create_voucher(**ORDER) if via == "create"
              else await gw.finance_reconcile_ledger(**CHECK))
    if current_id == 8:
        assert second["status"] == "REVIEW_REQUIRED" and second.get("business_state") != "VERIFIED"
        assert all(operation(books, t)["state"] != "VERIFIED" for t in [ERP, FIN])
    else:
        assert second["status"] == "RECONCILED" and second["business_state"] == "VERIFIED"
        assert second["root_run_id"] == first["root_run_id"]
        for target in [ERP, FIN]:
            action = operation(books, target)
            assert action["state"] == "VERIFIED" and action["evidence_ref"] == second["audit_sha256"]
    assert books.attempts == [ERP, FIN] and not books.voids


@pytest.mark.parametrize("erp_id, finance_id", [(7, 9), (7, 99), (8, 9)])
@pytest.mark.parametrize("sync", [True, False])
async def test_independent(books, erp_id, finance_id, sync):
    gw = gateway(books)
    creation = await gw.erp_create_voucher(**ORDER)
    books.omit.add(FIN)
    first = await gw.finance_reconcile_ledger(**CHECK)
    assert first["status"] == "UNVERIFIED" and first["receipt_refs"] == {"treasury": "9"}
    books.rows[ERP][0]["rowid"] = erp_id
    books.rows[FIN].append(row(FIN, rowid=finance_id))
    second = await gateway(books).finance_reconcile_ledger(**CHECK, sync_treasury=sync)
    finance = operation(books, FIN)
    if (erp_id, finance_id) != (7, 9):
        assert second["status"] == "REVIEW_REQUIRED" and second.get("business_state") != "VERIFIED"
        assert finance["state"] != "VERIFIED"
    else:
        assert second["status"] == "RECONCILED" and second["business_state"] == "VERIFIED"
        assert finance["state"] == "VERIFIED" and finance["evidence_ref"] == second["audit_sha256"]
        assert second["root_run_id"] == first["root_run_id"] == creation["root_run_id"]
        assert second["action_id"] == first["action_id"]
        assert operation(books, ERP)["evidence_ref"] == creation["audit_sha256"]
    assert books.attempts == [ERP, FIN] and not books.voids


@pytest.mark.parametrize("target", [ERP, FIN])
async def test_lost_receipt_keeps_the_first_verified_row_on_future_reads(books, target):
    books.lost.add(target)
    first = await workflow(books, ENTRIES[0]).execute_order(ORDER)
    assert first["status"] == "POSTED"
    books.rows[target][0]["rowid"] = 99
    changed = await gateway(books).finance_reconcile_ledger(**CHECK)
    assert changed["status"] == "REVIEW_REQUIRED" and changed["business_state"] == "REVIEW_REQUIRED"
    assert books.attempts == [ERP, FIN] and not books.voids
    assert all(operation(books, t)["evidence_ref"] == first["audit_sha256"] for t in [ERP, FIN])


def offline(*args, **kwargs):
    raise OSError("audit offline")


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("restore", ["workflow", "gateway"])
async def test_audit(books, entry, restore, monkeypatch):
    app = workflow(books, entry)
    with monkeypatch.context() as m:
        m.setattr(app.audit_ledger, "append", offline)
        first = await app.execute_order(ORDER)
    assert first["status"] == "POSTED" and first["audit_status"] == "PENDING"
    assert all(operation(books, t)["state"] == "UNVERIFIED" for t in [ERP, FIN])
    assert app.audit_ledger.recover_pending() == 1
    trace = books.trace.copy()
    if restore == "gateway":
        second = await gateway(books).erp_create_voucher(**ORDER)
        third = await workflow(books, entry).execute_order(ORDER)
    else:
        second = await workflow(books, entry).execute_order(ORDER)
        third = await gateway(books).erp_create_voucher(**ORDER)
    bundle, = app.audit_ledger.list_bundles()
    for result in [second, third]:
        assert result["status"] == "POSTED" and result["audit_status"] == "SEALED"
        assert result["audit_sha256"] == bundle.bundle_sha256
        assert result["actions"] == first["actions"] and result["root_run_id"] == first["root_run_id"]
    for target in [ERP, FIN]:
        action = operation(books, target)
        assert action["state"] == "VERIFIED" and action["evidence_ref"] == bundle.bundle_sha256
        assert action["result"]["action_id"] == action["action_id"]
    assert books.trace == trace and books.attempts == [ERP, FIN] and not books.voids


@pytest.mark.parametrize("sync", [True, False])
def test_http_recovered(site, books, monkeypatch, sync):
    monkeypatch.setattr(svc, "_build_swarm_orchestrator", lambda: ENTRIES[1](
        **books.config, db_oracle_mode=False, checkpointer=api.CHECKPOINTER, audit_ledger=api.LEDGER))
    target = FIN if sync else ERP
    books.omit.add(target)
    body = dict(ORDER, sync_treasury=sync, faults=[])
    first = site.client.post("/api/mcp/trigger", json=body).json()
    assert first["status"] == "UNVERIFIED"
    books.rows[target].append(row(target))
    second = site.client.post("/api/mcp/trigger", json=body).json()
    third = site.client.post("/api/mcp/trigger", json=body).json()
    assert second["status"] == third["status"] == "RECONCILED"
    assert second["audit_sha256"] == third["audit_sha256"] == svc.list_run_history()[0]["audit_sha256"]
    assert first["root_run_id"] == second["root_run_id"] == third["root_run_id"]
    assert [r["audit_sha256"] for r in site.rows("events")] == [second["audit_sha256"], first["audit_sha256"]]
    assert [b.bundle_sha256 for b in api.LEDGER.list_bundles()] == [first["audit_sha256"], second["audit_sha256"]]
    assert len(site.rows()) == 1 and api.LEDGER.verify_audit_chain()
    assert books.attempts == ([ERP, FIN] if sync else [ERP]) and not books.voids


@pytest.mark.parametrize("changed", [False, True])
async def test_void_recovered(books, changed):
    app = workflow(books, ENTRIES[0])
    app.void_authority = Permit(proof())
    books.void_mode[ERP] = "timeout"
    first = await app.execute_order(ORDER, run_id="R")
    assert first["status"] == "REVIEW_REQUIRED"
    books.rows[ERP][0].update(status="VOIDED", rowid=8 if changed else 7)
    second = await app.void_voucher(ORDER["idempotency_key"])
    voids = [operation(books, target, "VOID_OWNED") for target in [ERP, FIN]]
    if changed:
        assert second["status"] == "REVIEW_REQUIRED" and all(v["state"] != "VERIFIED" for v in voids)
    else:
        assert second["status"] == "ROLLED_BACK" and all(v["state"] == "VERIFIED" for v in voids)
        assert [v["result"]["original"] for v in voids] == ["7", "9"]
        assert all(v["evidence_ref"] == second["audit_sha256"] for v in voids)
        assert second["root_run_id"] == first["root_run_id"]
        again = await app.void_voucher(ORDER["idempotency_key"])
        assert again["audit_sha256"] == second["audit_sha256"]
    assert len(app.audit_ledger.list_bundles()) == 2 and app.audit_ledger.verify_audit_chain()
    assert app.audit_ledger.list_bundles()[0].bundle_sha256 == first["audit_sha256"]
    assert books.attempts == [ERP, FIN] and books.voids == [(FIN, "9"), (ERP, "7")]


async def test_late_signature_recovers_its_original_read_without_another_seal(books, monkeypatch):
    books.omit.add(FIN)
    app = workflow(books, ENTRIES[0])
    first = await app.execute_order(ORDER)
    books.rows[FIN].append(row(FIN))
    with monkeypatch.context() as m:
        m.setattr(app.audit_ledger, "append", offline)
        pending = await app.execute_order(ORDER)
    assert pending["status"] == "RECONCILED" and pending["audit_status"] == "PENDING"
    assert app.audit_ledger.recover_pending() == 1
    sealed = await gateway(books).erp_create_voucher(**ORDER)
    original, recovered = app.audit_ledger.list_bundles()
    assert first["audit_sha256"] == original.bundle_sha256
    assert sealed["audit_sha256"] == recovered.bundle_sha256 and sealed["run_id"] == pending["run_id"]
    assert all(operation(books, t)["evidence_ref"] == sealed["audit_sha256"] for t in [ERP, FIN])
    assert books.attempts == [ERP, FIN] and not books.voids


@pytest.mark.parametrize("via", ["create", "finance"])
async def test_http_history_includes_later_gateway_recovery(site, books, monkeypatch, via):
    monkeypatch.setattr(svc, "_build_swarm_orchestrator", lambda: ENTRIES[1](
        **books.config, db_oracle_mode=False, checkpointer=api.CHECKPOINTER, audit_ledger=api.LEDGER))
    books.omit.add(FIN)
    body = dict(ORDER, sync_treasury=True, faults=[])
    first = site.client.post("/api/mcp/trigger", json=body).json()
    assert first["status"] == "UNVERIFIED"
    books.rows[FIN].append(row(FIN))
    gw = gateway(books)
    gw.engine.audit_ledger = gw.audit_ledger = api.LEDGER
    gw.orchestrator.audit_ledger = api.LEDGER
    if via == "create":
        second = await gw.erp_create_voucher(**ORDER)
        cached = await gw.erp_create_voucher(**ORDER)
    else:
        second = await gw.finance_reconcile_ledger(**CHECK)
        cached = await gw.finance_reconcile_ledger(**CHECK)
    assert second["status"] == cached["status"] == "RECONCILED"
    assert second["audit_sha256"] == cached["audit_sha256"]
    for _ in range(2):
        assert [r["audit_sha256"] for r in site.rows()] == [second["audit_sha256"]]
        history = site.rows("events")
        assert [r["audit_sha256"] for r in history] == [second["audit_sha256"], first["audit_sha256"]]
        assert all(r["root_run_id"] == first["root_run_id"] for r in history)
    assert len(api.LEDGER.list_bundles()) == 2 and api.LEDGER.verify_audit_chain()
    assert books.attempts == [ERP, FIN] and not books.voids


async def test_compensation_recovery_history_preserves_the_original_event(site, books):
    app = workflow(books, ENTRIES[0])
    app.audit_ledger = api.LEDGER
    app.void_authority = Permit(proof())
    books.void_mode[ERP] = "timeout"
    first = await app.execute_order(ORDER, run_id="R")
    svc.append_run_history({"run_id": "R", "root_run_id": "R", "profile_id": "dolibarr-erp-sync",
                            "status": first["status"], **ORDER, **svc.audit_fields(first)})
    books.rows[ERP][0].update(status="VOIDED")
    second = await app.void_voucher(ORDER["idempotency_key"])
    assert [x["status"] for x in site.rows()] == ["ROLLED_BACK"]
    assert [x["audit_sha256"] for x in site.rows("events")] == [second["audit_sha256"], first["audit_sha256"]]
    assert books.attempts == [ERP, FIN] and books.voids == [(FIN, "9"), (ERP, "7")]


@pytest.mark.parametrize("sync", [True, False])
async def test_concurrent_recovery_seals_once_without_a_shared_event_loop(books, monkeypatch, sync):
    target = FIN if sync else ERP
    books.omit.add(target)
    app = workflow(books, ENTRIES[0])
    first = await app.execute_order(ORDER, sync_treasury=sync)
    assert first["status"] == "UNVERIFIED"
    books.rows[target].append(row(target))
    rendezvous = Barrier(2, timeout=10)
    original = wf.LedgerRecovery.reconcile

    def both_observed_pending(self, *args):
        rendezvous.wait()
        return original(self, *args)

    @asynccontextmanager
    async def separate_worker(self, key):
        # Two workers with separate in-memory locks and the same installation.
        yield

    def retry():
        return asyncio.run(workflow(books, ENTRIES[0]).execute_order(ORDER, sync_treasury=sync))

    monkeypatch.setattr(wf.BeeBridgeWorkflowEngine, "idempotency_lock", separate_worker)
    monkeypatch.setattr(wf.LedgerRecovery, "reconcile", both_observed_pending)
    results = await asyncio.gather(asyncio.to_thread(retry), asyncio.to_thread(retry))
    assert [r["status"] for r in results] == ["RECONCILED", "RECONCILED"]
    assert sum(bool(r.get("recovery_recorded")) for r in results) == 1
    before, after = app.audit_ledger.list_bundles()
    assert before.bundle_sha256 == first["audit_sha256"]
    assert all(r["audit_sha256"] == after.bundle_sha256 for r in results)
    assert books.attempts == ([ERP, FIN] if sync else [ERP]) and not books.voids
