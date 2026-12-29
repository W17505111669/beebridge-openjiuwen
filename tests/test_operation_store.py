"""Cross-process reservations, historical upgrade and HTTP safety with synthetic orders."""
from contextlib import closing
import json
import multiprocessing
import shutil
import sqlite3
import time

import pytest

from apps.ops_console.backend import write_registry
from test_compensation_proof import ERP, ORDER, books as books, swarm
from test_desktop_hold import agent as agent
from test_web_transactions import site as site


def test_restart_never_frees_reservation(tmp_path):
    from packages.openjiuwen_legacy_mcp.operation_store import reserve

    db = tmp_path / "web_requests.db"
    k = ("T", "ERP", "CREATE", "001")
    assert reserve(db, k, "v1") == "NEW"
    assert reserve(db, k, "v1") == "HOLD"
    assert reserve(db, k, "v2") == "CONFLICT"


@pytest.mark.parametrize("history", ["single", "conflict", "orphan"])
def test_legacy_desktop_alias_keeps_original_history(tmp_path, history):
    from packages.openjiuwen_legacy_mcp import operation_store as store

    db = tmp_path / "web_requests.db"
    store.migrate(db)
    key = ("local", "desktop:demo", "EXECUTE", "001")
    original = '["local","desktop:DeMo","EXECUTE","001"]'
    with store.transaction(db) as con:
        con.execute("INSERT INTO operation_events VALUES (?,1,'r','a','RESERVED','')", (original,))
        if history != "orphan":
            con.execute("INSERT INTO operations(k,digest,state,root_run_id,action_id) "
                        "VALUES (?,'v','RESERVED','r','a')", (original,))
        if history == "conflict":
            con.execute("INSERT INTO operations(k,digest,state,root_run_id,action_id) "
                        "VALUES (?,'v','RESERVED','other','b')", (original.replace("DeMo", "demo"),))
    if history == "single":
        assert store.reserve(db, key, "v") == "HOLD"
        assert store.reserve(db, key, "changed") == "CONFLICT"
        assert store.inspect_operation(db, key)["action_id"] == "a"
        store.authorize(db, key, "a", "scope", time.time() + 60)
        store.consume(db, key, "a", "scope")
        assert [e["phase"] for e in store.events(db, key)] == ["RESERVED", "AUTHORIZED", "SENDING"]
    else:
        with pytest.raises(store.StoreUnavailable):
            store.reserve(db, key, "v")
        if history == "conflict":
            with pytest.raises(store.StoreUnavailable):
                store.authorize(db, key, "b", "scope", time.time() + 60)
    with store.transaction(db) as con:
        assert con.execute("SELECT k FROM operation_events WHERE seq=1").fetchone()[0] == original
        assert con.execute("SELECT count(*) FROM operations").fetchone()[0] == {
            "single": 1, "conflict": 2, "orphan": 0,
        }[history]


def test_pending_cannot_be_bypassed_by_dropping_sibling(tmp_path):
    db = tmp_path / "web_requests.db"
    assert write_registry.claim(db, "approval:qa", "K", {})[0] == "NEW"
    write_registry.finish(db, "approval:qa", "K", {"status": "PENDING_APPROVAL", "interrupt_id": "I"})
    assert write_registry.claim(db, "write:qa", "K", {})[0] != "NEW"


def test_truncated_database_blocks_web_before_health_probe(site, tmp_path):
    (tmp_path / "web_requests.db").touch()
    reply = site.trigger(payload={"total_cost": 20})
    assert not site.writes and not site.health
    assert reply.status_code == 503

KEY = ("T", "ERP", "CREATE", "001")
ALIASES = ("internal-expense-ticket", "legacy-expense-portal")


def _submit(db, start, outcomes, entry):
    from packages.openjiuwen_legacy_mcp import operation_store as store

    start.wait(timeout=45)
    flag = store.reserve(db, KEY, "same", root_run_id=entry, action_id=entry + "-a")
    if flag == "NEW":
        store.authorize(db, KEY, entry + "-a", "s", time.time() + 60)
        store.consume(db, KEY, entry + "-a", "s")
        # Independent commit at the target, then the worker exits before persisting the response.
        with closing(sqlite3.connect(db)) as con, con:
            con.execute("INSERT INTO orders VALUES(?)", (entry,))
    outcomes.put(flag)


def test_cross_process_crash_recovery(tmp_path):
    from packages.openjiuwen_legacy_mcp import operation_store as store
    db = tmp_path / "web_requests.db"
    store.migrate(db)
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("CREATE TABLE orders(entry TEXT)")
    ctx = multiprocessing.get_context("spawn")
    start, outcomes = ctx.Barrier(2), ctx.Queue()
    processes = [ctx.Process(target=_submit, args=(db, start, outcomes, entry)) for entry in ("HTTP", "MCP")]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=90)
        assert process.exitcode == 0
    assert sorted(outcomes.get(timeout=3) for _ in processes) == ["HOLD", "NEW"]
    with closing(sqlite3.connect(db)) as con:
        (entry,), = con.execute("SELECT entry FROM orders").fetchall()
    action = entry + "-a"
    assert store.inspect_operation(db, KEY)["state"] == "SENDING"
    assert store.reserve(db, KEY, "same") == "HOLD"
    store.finish(db, KEY, action, {"status": "UNVERIFIED"})
    assert store.reserve(db, KEY, "same") == "HOLD"
    with pytest.raises(RuntimeError):
        store.renew(db, KEY, action, "new", confirmed_unsent=True)
    store.finish(db, KEY, action, {"row": 1}, evidence_ref="audit:1")
    assert store.reserve(db, KEY, "same") == "REPLAY"
    assert store.inspect_operation(db, KEY)["result"] == {"row": 1}
    assert [(e["seq"], e["phase"], e["root_run_id"], e["action_id"]) for e in store.events(db, KEY)] == [
        (1, "RESERVED", entry, action), (2, "AUTHORIZED", entry, action), (3, "SENDING", entry, action),
        (4, "UNVERIFIED", entry, action), (5, "VERIFIED", entry, action),
    ]
    with closing(sqlite3.connect(db)) as con, con:
        assert con.execute("SELECT count(*) FROM orders").fetchone() == (1,)
        con.execute("UPDATE operations SET evidence_ref=''")
    assert store.reserve(db, KEY, "same") == "HOLD"


def test_reserved_restart_needs_new_permit_and_positive_unsent_proof(tmp_path):
    from packages.openjiuwen_legacy_mcp import operation_store as store
    db = tmp_path / "web_requests.db"
    assert store.reserve(db, KEY, "same") == "NEW"
    old = store.inspect_operation(db, KEY)["action_id"]
    assert old
    with pytest.raises(RuntimeError):
        store.renew(db, KEY, old, "retry", confirmed_unsent=False)
    store.renew(db, KEY, old, "retry", confirmed_unsent=True)
    with pytest.raises(RuntimeError):
        store.authorize(db, KEY, old, "scope", time.time() + 60)
    store.authorize(db, KEY, "retry", "scope", time.time() + 60)
    store.revoke(db, KEY, "retry")
    with pytest.raises(RuntimeError):
        store.consume(db, KEY, "retry", "scope")
    store.renew(db, KEY, "retry", "final", confirmed_unsent=True)
    store.authorize(db, KEY, "final", "scope", time.time() + 60)
    with pytest.raises(RuntimeError):
        store.consume(db, KEY, "final", "other")
    store.consume(db, KEY, "final", "scope")
    with pytest.raises(RuntimeError):
        store.consume(db, KEY, "final", "scope")
    with pytest.raises(RuntimeError):
        store.revoke(db, KEY, "final")
    store.finish(db, KEY, "final", {"row": 1}, evidence_ref="audit:1")
    void = ("T", "ERP", "VOID_OWNED", "001")
    assert store.reserve(db, void, "audit:1", action_id="void") == "NEW"
    store.authorize(db, void, "void", "audit:1", time.time() + 60)
    store.consume(db, void, "void", "audit:1")
    store.finish(db, void, "void", {"original": "audit:1"}, evidence_ref="audit:2")
    assert store.reserve(db, void, "audit:1") == store.reserve(db, KEY, "same") == "REPLAY"


def test_expiry_and_event_failure_do_not_consume_permit(tmp_path, monkeypatch):
    from packages.openjiuwen_legacy_mcp import operation_store as store
    db = tmp_path / "web_requests.db"
    assert store.reserve(db, KEY, "same", action_id="a") == "NEW"
    expiry = time.time() + 60
    store.authorize(db, KEY, "a", "scope", expiry)
    with monkeypatch.context() as m:
        m.setattr(time, "time", lambda: expiry)
        with pytest.raises(RuntimeError):
            store.consume(db, KEY, "a", "scope")
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("CREATE TRIGGER fail BEFORE INSERT ON operation_events BEGIN SELECT RAISE(IGNORE); END")
    with pytest.raises(RuntimeError):
        store.consume(db, KEY, "a", "scope")
    assert store.inspect_operation(db, KEY)["state"] == "AUTHORIZED"
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("SELECT consumed_at FROM operation_permits WHERE action_id='a'").fetchone() == (None,)


def _legacy(db, rows):
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("""CREATE TABLE requests(profile TEXT NOT NULL, k TEXT NOT NULL,
            digest TEXT NOT NULL,state TEXT NOT NULL,result TEXT NOT NULL,PRIMARY KEY(profile,k))""")
        con.executemany("INSERT INTO requests VALUES(?,?,?,?,?)", [
            (profile, k, digest, state, json.dumps(result)) for profile, k, digest, state, result in rows
        ])


@pytest.mark.parametrize("alias", ALIASES)
def test_history_fences_other_expense_template_before_first_probe(site, tmp_path, alias):
    from apps.ops_console.backend import execution_service as svc

    db = tmp_path / "web_requests.db"
    _legacy(db, [("write:" + alias, "T-001", "unknown digest", "RUNNING", {})])
    sibling = next(x for x in ALIASES if x != alias)
    site.profile = svc.load_target_profile(sibling).model_copy(update={"base_url": "https://expense.invalid"})
    answer = site.trigger(payload={}, amount=20, tax_id="AC")
    assert not site.writes and not site.health
    assert answer.status_code == 409


def test_migration_is_idempotent_and_fences_old_writer(tmp_path):
    from packages.openjiuwen_legacy_mcp import operation_store as store
    from packages.openjiuwen_legacy_mcp.audit_facts import evidence, projection
    from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
    from packages.openjiuwen_legacy_mcp.schemas import AuditBundle

    audit = AuditLedger(tmp_path / "audit_ledger.json")
    sealed = audit.seal(AuditBundle(
        run_id="r1", tool_name="qa", tier_used="T", idempotency_key="good", outcome="POSTED",
        evidence_v2=evidence("r1", "qa", "POSTED", level="LEDGER"), twin_verified=False, reconciliation_rate=1.0,
    ))
    result = dict(run_id="r1", profile_id="qa", idempotency_key="good", status="POSTED", **projection(sealed))
    db = tmp_path / "web_requests.db"
    digest = write_registry.digest({"x": 1})
    pending = dict(status="PENDING_APPROVAL", interrupt_id="I", run_id="r", profile_id="qa", idempotency_key="ask")
    _legacy(db, [
        ("write:qa", "good", digest, "POSTED", result),
        ("write:qa", "bad", digest, "POSTED", dict(result, idempotency_key="bad")),
        ("write:qa", "ack", digest, "POSTED", {"status": "POSTED", "run_id": "r2"}),
        ("write:qa", "sent", digest, "RUNNING", {}),
        ("write:qa", "unsure", digest, "UNVERIFIED", {}),
        ("approval:qa", "ask", digest, "PENDING_APPROVAL", pending),
        ("approval:qa", "broken", "?", "PENDING_APPROVAL", dict(pending, idempotency_key="broken")),
        ("approval:qa", "dual", digest, "PENDING_APPROVAL", dict(pending, idempotency_key="dual")),
        ("write:qa", "dual", digest, "RUNNING", {}),
        ("decision:r0", "I0", digest, "APPROVED", {}),
    ])
    before = audit.ledger_path.read_bytes()
    with closing(sqlite3.connect(db)) as con:
        original = con.execute("SELECT * FROM requests").fetchall()
    for _ in range(2):
        store.migrate(db)
        with closing(sqlite3.connect(db)) as con:
            assert con.execute("SELECT * FROM requests").fetchall() == original
            assert [con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in
                    ("requests", "operation_sources", "operations", "operation_events")] == [10, 9, 8, 8]
        assert audit.ledger_path.read_bytes() == before
    key = ("local", "qa", "SUBMIT")
    for k in ("ack", "sent", "unsure", "dual", "broken", "bad"):
        assert store.inspect_operation(db, (*key, k))["state"] == "HOLD"
    assert store.reserve(db, (*key, "good"), digest) == "REPLAY"
    assert store.inspect_operation(db, (*key, "ask"))["interrupt_id"] == "I"
    assert not store.resume(db, (*key, "ask"), digest, "wrong", "r", "new")
    assert not store.resume(db, (*key, "ask"), digest, "I", "other", "new")
    assert store.resume(db, (*key, "ask"), digest, "I", "r", "new")
    assert not store.resume(db, (*key, "ask"), digest, "I", "r", "again")
    with closing(sqlite3.connect(db)) as con, pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO requests VALUES ('write:qa','new','v1','RUNNING','{}')")


def test_web_approval_authorizes_once_and_keeps_receipt_unverified(site, tmp_path):
    from packages.openjiuwen_legacy_mcp import operation_store as store
    db = tmp_path / "web_requests.db"
    pending = site.trigger().json()
    iid = pending["interrupt_id"]
    completed = site.decide(iid).json()["execution_result"]
    assert site.decide(iid).status_code == 409
    cached = site.trigger().json()
    assert cached["run_id"] == completed["run_id"] and cached["business_state"] == "UNVERIFIED"
    assert len(site.writes) == len(site.health) == 1
    key = ("local", "qa-local", "SUBMIT", "T-001")
    events = store.events(db, key)
    assert [e["phase"] for e in events] == [
        "RESERVED", "PENDING_APPROVAL", "RESERVED", "AUTHORIZED", "SENDING", "UNVERIFIED",
    ]
    assert {e["root_run_id"] for e in events} == {pending["run_id"]}
    assert events[-1]["action_id"] == completed["evidence_v2"]["action_id"]
    assert store.inspect_operation(db, key)["state"] == "UNVERIFIED"


@pytest.mark.parametrize("event", ["deleted", "wrong_schema", "history", "corrupt"])
def test_unavailable_store_has_no_fresh_fallback(site, tmp_path, event):
    db = tmp_path / "web_requests.db"
    if event == "deleted":
        assert site.trigger(payload={"total_cost": 10}).status_code == 200
        db.unlink()
    elif event == "wrong_schema":
        with closing(sqlite3.connect(db)) as con:
            con.execute("CREATE TABLE unrelated(key TEXT)")
    elif event == "history":
        (tmp_path / "run_history.json").write_text('[{"profile_id":"qa-local","idempotency_key":"other"}]')
    else:
        db.write_bytes(b"corrupt")
    writes = list(site.writes)
    assert site.trigger(payload={"total_cost": 10}).status_code == 503
    assert writes == site.writes


@pytest.mark.parametrize("status", ["FAILED", "REVIEW_REQUIRED", "UNVERIFIED", "UNKNOWN", "POSTED"])
def test_nonempty_reference_cannot_upgrade_an_unproven_result(tmp_path, status):
    from packages.openjiuwen_legacy_mcp import operation_store as store

    db = tmp_path / "web_requests.db"
    store.reserve(db, KEY, "v", action_id="a")
    store.authorize(db, KEY, "a", "s", time.time() + 60)
    store.consume(db, KEY, "a", "s")
    store.finish(db, KEY, "a", {"status": status, "evidence_level": "RECEIPT_ONLY"}, evidence_ref="ref")
    assert store.reserve(db, KEY, "v") == "HOLD"


@pytest.mark.parametrize("table", ["requests", "operation_sources", "operation_permits", "operation_decisions"])
def test_incomplete_schema_cannot_issue_new_work_after_upgrade(tmp_path, table):
    from packages.openjiuwen_legacy_mcp import operation_store as store

    db = tmp_path / "web_requests.db"
    store.migrate(db)
    with closing(sqlite3.connect(db)) as con:
        con.execute(f"DROP TABLE {table}")
    with pytest.raises(store.StoreUnavailable):
        store.reserve(db, KEY, "v")


def test_web_rejection_when_registry_lost_does_not_consume_approval(site, tmp_path):
    from apps.ops_console.backend import api

    iid = site.trigger().json()["interrupt_id"]
    (tmp_path / "web_requests.db").unlink()
    assert site.decide(iid).status_code == 503
    assert api.CHECKPOINTER.get(iid).status == "PENDING"
    assert not site.health and not site.writes


@pytest.mark.parametrize("change", ["target", "mapping", "selector", "alias_mapping"])
def test_success_is_never_replayed_for_a_different_target_or_mapping(site, change):
    from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows

    row = dict(rowid="7", status="POSTED", idempotency_key="T-001", amount=20, vendor="Lab", tax_id="AC")
    site.evidence = {"ui_rows": EvidenceRows([row], complete=True)}
    first = site.trigger(payload={"total_cost": "20.00"}, tax_id="AC").json()
    assert first["business_state"] == "VERIFIED"
    assert site.trigger(payload={"total_cost": 20}, tax_id="AC").json()["idempotent_replay"]
    if change == "target":
        site.profile.base_url = "https://different.invalid"
    elif change == "mapping":
        site.profile.custom_fields[0].selector = "#changed"
    elif change == "alias_mapping":
        site.profile.secondary_field_aliases = ["other"]
    else:
        site.profile.submit_button_selector = "#different"
    response = site.trigger(payload={"total_cost": 20}, tax_id="AC")
    assert response.status_code == 409
    assert len(site.writes) == len(site.health) == 1


def test_same_expense_ledger_shares_one_result_across_stock_templates(site):
    from apps.ops_console.backend import execution_service as svc
    from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows

    row = dict(rowid="7", status="POSTED", idempotency_key="T-001", amount=20, vendor="Lab", tax_id="AC")
    site.evidence = {"ui_rows": EvidenceRows([row], complete=True)}
    site.profile = svc.load_target_profile("legacy-expense-portal")
    first = site.trigger(payload={}, amount=20, tax_id="AC").json()
    assert first["business_state"] == "VERIFIED"
    site.profile = svc.load_target_profile("internal-expense-ticket").model_copy(
        update={"base_url": svc._get_expense_portal_url()})
    second = site.trigger(payload={}, amount=20, tax_id="AC").json()
    assert second["idempotent_replay"] and second["run_id"] == first["run_id"]
    site.profile.entry_path = "/different"
    assert site.trigger(payload={}, amount=20, tax_id="AC").status_code == 409
    assert len(site.writes) == len(site.health) == 1


def test_database_disappears_during_read_only_probe(site, tmp_path, monkeypatch):
    from apps.ops_console.backend import execution_service as svc

    probe = svc.httpx.AsyncClient.get

    async def disconnect(self, url):
        reply = await probe(self, url)
        (tmp_path / "web_requests.db").unlink()
        return reply

    monkeypatch.setattr(svc.httpx.AsyncClient, "get", disconnect)
    response = site.trigger(payload={"total_cost": 20})
    assert not site.writes and response.status_code == 503
    assert site.trigger(payload={"total_cost": 20}).status_code == 503
    assert len(site.health) == 1


@pytest.mark.parametrize("first", ["erp", "desktop"])
def test_first_nonweb_submission_and_later_web_share_fresh_installation(
    site, tmp_path, monkeypatch, books, agent, first,
):
    from apps.ops_console.backend import api, execution_service as svc
    from apps.ops_console.backend.routers import desktop as route
    from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger

    ledger = AuditLedger(tmp_path / "audit_ledger.json")
    monkeypatch.setattr(api, "LEDGER", ledger)
    if first == "erp":
        monkeypatch.setattr(svc, "_build_swarm_orchestrator", lambda: swarm.BeeBridgeSwarmOrchestrator(
            **books.config, db_oracle_mode=False, checkpointer=api.CHECKPOINTER, audit_ledger=ledger,
        ))
        reply = site.client.post("/api/mcp/trigger", json=dict(ORDER, sync_treasury=False, faults=[]))
        assert reply.status_code == 200 and reply.json()["status"] == "POSTED"
        assert books.attempts == [ERP] and not books.voids
    else:
        monkeypatch.setattr(agent, "audit_ledger", ledger)
        monkeypatch.setattr(route, "DesktopAutoAgent", lambda **kwargs: agent)
        reply = site.client.post("/api/desktop/auto-run", json={
            "title_regex": "Demo", "profile_id": "demo", "goal": "Save", "params": {"Vendor": "new"},
        })
        assert reply.status_code == 200 and agent.backend.saved == [("click", "new")]
    assert len(ledger.list_bundles()) == 1
    answer = site.trigger(payload={"total_cost": 20})
    assert answer.status_code == 200, answer.text
    assert len(site.writes) == len(site.health) == 1
    assert len(ledger.list_bundles()) == 2 and ledger.verify_audit_chain()
    (tmp_path / "web_requests.db").unlink()
    assert site.trigger(payload={"total_cost": 20}).status_code == 503
    assert len(site.writes) == len(site.health) == 1


@pytest.mark.parametrize("scope", ["write", "approval"])
def test_partial_restore_recognizes_python_whitespace_in_legacy_key(tmp_path, scope):
    from packages.openjiuwen_legacy_mcp import operation_store as store

    db = tmp_path / "web_requests.db"
    _legacy(db, [(scope + ":internal-expense-ticket", "\t001\u3000", "old", "RUNNING", {})])
    store.migrate(db)
    with store.transaction(db) as con:
        for table in ("operation_events", "operations", "operation_sources"):
            con.execute(f"DELETE FROM {table}")
    with pytest.raises(store.StoreUnavailable):
        store.reserve(db, ("local", "legacy-expense-portal", "SUBMIT", "001"), "new")
    assert store.reserve(db, ("local", "legacy-expense-portal", "SUBMIT", "1"), "new") == "NEW"


@pytest.mark.parametrize("remaining", ["source", "request", "permit", "decision"])
def test_partial_restore_with_other_references_cannot_issue_a_second_order(tmp_path, remaining):
    from packages.openjiuwen_legacy_mcp import operation_store as store

    db = tmp_path / "web_requests.db"
    key = ("local", "legacy-expense-portal", "SUBMIT", "T-1")
    if remaining in {"source", "request"}:
        _legacy(db, [("write:internal-expense-ticket", "T-1", "old", "RUNNING", {})])
        store.migrate(db)
    elif remaining == "permit":
        store.reserve(db, key, "v", root_run_id="r", action_id="a")
        store.authorize(db, key, "a", "s", time.time() + 60)
        store.consume(db, key, "a", "s")
    else:
        assert write_registry.claim(db, "approval:internal-expense-ticket", "T-1", {}, root_run_id="r")[0] == "NEW"
        write_registry.finish(db, "approval:internal-expense-ticket", "T-1",
                              {"status": "PENDING_APPROVAL", "interrupt_id": "I"})
        assert store.claim_decision(db, "r", "I", ("internal-expense-ticket", "T-1", write_registry.digest({}))) == "NEW"
    # Model a damaged restore into a separate file, leaving the original fixture intact.
    recovered = tmp_path / "partial.db"
    shutil.copyfile(db.with_suffix(".db.identity"), recovered.with_suffix(".db.identity"))
    with closing(sqlite3.connect(db)) as origin, closing(sqlite3.connect(recovered)) as con, con:
        origin.backup(con)
        con.execute("DELETE FROM operation_events")
        con.execute("DELETE FROM operations")
        if remaining == "request":
            con.execute("DELETE FROM operation_sources")
    with pytest.raises(store.StoreUnavailable):
        store.reserve(recovered, key, "other")


@pytest.mark.parametrize("result", [
    {"verified": False, "error": "timeout"}, {"row": 1, "error": "timeout"}, {"row": False},
    {"original": ""}, {"row": 0}, {"arbitrary": 1}, {"original": "x", "verified": False},
])
def test_only_an_explicit_positive_mapped_result_can_be_sealed(tmp_path, result):
    from packages.openjiuwen_legacy_mcp import operation_store as store

    db = tmp_path / "web_requests.db"
    store.reserve(db, KEY, "v", action_id="a")
    store.authorize(db, KEY, "a", "scope", time.time() + 60)
    store.consume(db, KEY, "a", "scope")
    store.finish(db, KEY, "a", result, evidence_ref="ref")
    assert store.reserve(db, KEY, "v") == "HOLD"


@pytest.mark.parametrize("resolver,exc", [
    ("_resolve_profile_sync", FileNotFoundError("missing")),
    ("_load_active_skill_sync", ValueError("invalid skill")),
])
def test_history_of_early_error_keeps_fresh_installation_available(site, monkeypatch, resolver, exc):
    from apps.ops_console.backend import execution_service as svc

    def broken(*args):
        raise exc

    with monkeypatch.context() as m:
        m.setattr(svc, resolver, broken)
        reply = site.trigger(payload={"total_cost": 20})
        assert reply.status_code in (404, 422)
    assert not site.health and not site.writes
    assert site.rows()[0]["status"] == "FAILED"
    assert site.trigger(payload={"total_cost": 20}).status_code == 200
    assert len(site.health) == len(site.writes) == 1


@pytest.mark.parametrize("branch", ["resume", "reserve"])
def test_old_action_id_cannot_be_reissued_after_unsent_renewal(tmp_path, branch):
    from packages.openjiuwen_legacy_mcp import operation_store as store

    db = tmp_path / "web_requests.db"
    assert store.reserve(db, KEY, "v", root_run_id="r", action_id="a") == "NEW"
    store.renew(db, KEY, "a", "b", confirmed_unsent=True)
    store.suspend(db, KEY, "b", {"status": "PENDING_APPROVAL", "interrupt_id": "i"})
    if branch == "resume":
        assert not store.resume(db, KEY, "v", "i", "r", "a")
    else:
        with pytest.raises(RuntimeError):
            store.reserve(db, ("T", "ERP", "CREATE", "002"), "v", action_id="a")
    assert store.resume(db, KEY, "v", "i", "r", "c")
    with pytest.raises(RuntimeError):
        store.authorize(db, KEY, "a", "scope", time.time() + 60)
