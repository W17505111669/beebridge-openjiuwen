"""Synthetic durable desktop transitions. No window, checkpoint or real order needed."""
import json
import time

import pytest

from packages.openjiuwen_legacy_mcp import intent, operation_store as store
from packages.openjiuwen_legacy_mcp.audit_facts import evidence, projection
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.openjiuwen_legacy_mcp.desktop_chain import predecessor
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle
from packages.swarm_agents.runtime import Run


KEY = ("local", "desktop:demo", "EXECUTE", "Doc-A")
OUTCOME = dict(delivery="NAVIGATED", settlement="NAVIGATED", carrier="WINDOW_OPENED", shipment="BACKFILLED")


def after(proof):
    return (*KEY[:2], "EXECUTE_AFTER_" + proof["action_id"], KEY[3])


@pytest.fixture
def books(tmp_path):
    return tmp_path / "web_requests.db", AuditLedger(tmp_path / "audit_ledger.json")


def transition(books, route, parent=None, *, mutate=None, root="first", status=None):
    db, ledger = books
    key = after(parent) if parent else KEY
    run = Run(db, "next" if parent else "first", root)
    assert run.claim(key, "CREATE", intent.digest(key)) is None
    run.current.authorize({"plan": "approved"}, run.deadline)
    run.current.consume()
    proof = dict(version=1, route=route, action_id=run.action_id, root_run_id=root,
                 snapshot=intent.digest(route), expires=parent["expires"] if parent else time.monotonic() + 240)
    status = status or OUTCOME[route]
    refs = dict(business_id=KEY[3], desktop_transition=proof,
                desktop_claim={"digest": intent.digest(key), "permit": run.current.scope})
    facts = evidence(run.run_id, "Demo", status, app_type="desktop", refs=refs, coordinate_verified=False)
    facts["action_id"] = run.action_id
    if mutate:
        mutate(facts)
    bundle = ledger.seal(AuditBundle(
        run_id=run.run_id, idempotency_key="DSK-" + run.run_id, tool_name="desktop.auto.Demo",
        tier_used="ZeroTouch_Auto", outcome=status, evidence_v2=facts, twin_verified=False, reconciliation_rate=None,
    ))
    run.finish(dict(status=status, run_id=run.run_id, profile_id="Demo", business_id=KEY[3], interrupt_id="",
                    **projection(bundle)))
    return proof


@pytest.mark.parametrize("path", [
    ["delivery"], ["delivery", "settlement"], ["settlement"], ["carrier"], ["carrier", "shipment"],
])
def test_reads_only_last_sealed_link(books, path):
    db, ledger = books
    assert predecessor(*books, KEY) is None
    assert not db.exists()
    proof = None
    for route in path:
        proof = transition(books, route, proof)
    assert predecessor(db, AuditLedger(ledger.ledger_path), ("local", "desktop:DeMo", *KEY[2:])) == proof
    assert predecessor(*books, (*KEY[:3], "doc-a")) is None
    assert predecessor(*books, ("local", "desktop:other", *KEY[2:])) is None
    assert predecessor(*books, KEY, pending="not-an-interrupt") is None
    assert store.inspect_operation(db, KEY)["state"] == "UNVERIFIED"


@pytest.mark.parametrize("path", [
    ["shipment"], ["carrier", "settlement"], ["delivery", "delivery"], ["settlement", "shipment"],
])
def test_route_cannot_skip_repeat_or_change_family(books, path):
    proof = None
    for route in path:
        proof = transition(books, route, proof)
    assert predecessor(*books, KEY) is None


@pytest.mark.parametrize("patch", [
    {"version": True}, {"version": 2}, {"route": "shipment"}, {"route": "unknown"}, {"extra": 1},
    {"action_id": "other"}, {"root_run_id": "other"}, {"snapshot": "bad"}, {"expires": 1.0},
    {"expires": "inf"}, {"expires": 1e20},
])
def test_malformed_proof_inside_valid_seal(books, patch):
    transition(books, "delivery", mutate=lambda f: f["evidence_refs"]["desktop_transition"].update(patch))
    assert books[1].verify_audit_chain()
    assert predecessor(*books, KEY) is None


@pytest.mark.parametrize("mutate", [
    lambda f: f["evidence_refs"].pop("desktop_transition"),
    lambda f: f["evidence_refs"].pop("desktop_claim"),
    lambda f: f["evidence_refs"]["desktop_claim"].pop("permit"),
    lambda f: f["evidence_refs"]["desktop_claim"].update(extra=True),
    lambda f: f["evidence_refs"].update(business_id="doc-a"),
    lambda f: f["scope"].update(profile_id="other"),
    lambda f: f["scope"].update(app_type="web"),
    lambda f: f["scope"].update(run_id="other"),
    lambda f: f.update(action_id="other"),
    lambda f: f.update(coordinate_verified=True),
    lambda f: f.update(twin_state="VERIFIED"),
])
def test_inconsistent_audit_or_old_workflow(books, mutate):
    transition(books, "delivery", mutate=mutate)
    assert predecessor(*books, KEY) is None


def test_first_step_must_start_its_own_root(books):
    transition(books, "delivery", root="foreign")
    assert predecessor(*books, KEY) is None


def test_old_status_only_cannot_become_parent_of_new_proof(books):
    first = transition(books, "delivery", mutate=lambda f: f["evidence_refs"].pop("desktop_transition"))
    transition(books, "settlement", first)
    assert predecessor(*books, KEY) is None


def test_second_step_cannot_extend_deadline(books):
    parent = transition(books, "delivery")
    transition(books, "settlement", parent, mutate=lambda f: f["evidence_refs"]["desktop_transition"].update(
        expires=parent["expires"] + 1))
    assert predecessor(*books, KEY) is None


@pytest.mark.parametrize("sql", [
    "UPDATE operations SET state='SENDING'",
    "UPDATE operations SET evidence_ref='replacement'",
    "UPDATE operations SET result='{}'",
    "UPDATE operations SET result='broken'",
    "UPDATE operation_events SET seq=8 WHERE seq=3",
    "UPDATE operation_events SET root_run_id='other' WHERE seq=1",
    "UPDATE operation_events SET action_id='other' WHERE seq=2",
    "UPDATE operation_events SET evidence_ref='other' WHERE seq=3",
    "DELETE FROM operation_permits",
    "UPDATE operation_permits SET consumed_at=NULL",
    "UPDATE operation_permits SET consumed_at=expiry",
    "UPDATE operation_permits SET consumed_at=expiry-1",
    "UPDATE operation_permits SET revoked_at=1",
    "UPDATE operation_permits SET scope='other'",
    "DELETE FROM operations",
])
def test_every_ancestor_needs_complete_store_evidence(books, sql):
    parent = transition(books, "carrier")
    transition(books, "shipment", parent)
    with store.transaction(books[0]) as con:
        con.execute(sql + (" AND" if " WHERE" in sql else " WHERE") + " action_id=?", (parent["action_id"],))
    assert predecessor(*books, KEY) is None


@pytest.mark.parametrize("part", ["digest", "permit"])
def test_store_claim_must_agree_with_seal_even_when_all_events_match(books, part):
    first = transition(books, "delivery")
    second = transition(books, "settlement", first)
    assert predecessor(*books, KEY) == second
    replacement = (intent.digest("replacement"), first["action_id"])
    with store.transaction(books[0]) as con:
        if part == "digest":
            con.execute("UPDATE operations SET digest=? WHERE action_id=?", replacement)
        else:
            con.execute("UPDATE operation_permits SET scope=? WHERE action_id=?", replacement)
            con.execute("""UPDATE operation_events SET evidence_ref=? WHERE action_id=?
                           AND phase IN ('AUTHORIZED', 'SENDING')""", replacement)
    assert books[1].verify_audit_chain()
    assert predecessor(*books, KEY) is None


def test_no_fallback_to_earlier_proof_on_ledger_damage(books):
    transition(books, "shipment", transition(books, "carrier"))
    path = books[1].ledger_path
    chain = json.loads(path.read_text("utf8"))
    chain[-1]["outcome"] = "FAILED"
    path.write_text(json.dumps(chain), "utf8")
    assert predecessor(*books, KEY) is None


def test_valid_ledger_with_duplicate_seal_is_ambiguous(books):
    transition(books, "carrier")
    ledger = books[1]
    ledger.append(ledger.list_bundles()[0])
    assert ledger.verify_audit_chain()
    assert predecessor(*books, KEY) is None


@pytest.mark.parametrize("state", ["RESERVED", "AUTHORIZED", "SENDING", "FAILED", "HOLD", "VERIFIED"])
def test_successor_closes_previous_link(books, state):
    db = books[0]
    key = after(transition(books, "settlement"))
    assert store.reserve(db, key, "digest", action_id="second", root_run_id="first") == "NEW"
    if state == "HOLD":
        store.close_unsent(db, key, "second", {"status": "REJECTED_BLOCKED"})
    elif state != "RESERVED":
        store.authorize(db, key, "second", "scope", time.time() + 30)
        if state != "AUTHORIZED":
            store.consume(db, key, "second", "scope")
            if state == "VERIFIED":
                store.finish(db, key, "second", {"row": 1}, evidence_ref="terminal")
            elif state == "FAILED":
                store.finish(db, key, "second", {"status": "FAILED"})
    assert predecessor(*books, KEY) is None


@pytest.mark.parametrize("orphan", [True, False])
def test_unknown_branch_and_orphan_are_not_ignored(books, orphan):
    transition(books, "delivery")
    db = books[0]
    assert store.reserve(db, after({"action_id": "unknown"}), "digest", action_id="branch") == "NEW"
    if orphan:
        with store.transaction(db) as con:
            con.execute("DELETE FROM operations WHERE action_id='branch'")
    assert predecessor(*books, KEY) is None


@pytest.mark.parametrize("variant", ["alias", "other_document", "other_target"])
def test_malformed_orphan_cannot_hide_a_branch(books, variant):
    parent = transition(books, "delivery")
    key = list(after(parent))
    if variant == "alias":
        key[1] = "desktop:DeMo"
    if variant == "other_document":
        key[3] = "Doc-B"
    if variant == "other_target":
        key[1] = "desktop:other"
    with store.transaction(books[0]) as con:
        con.execute("INSERT INTO operation_events VALUES (?,1,'first','other','SENDING','')", (json.dumps(key),))
    assert predecessor(*books, KEY) is None


def suspend(db, parent):
    key = after(parent)
    run = Run(db, "terminal", "first")
    assert run.claim(key, "CREATE", intent.digest(key)) is None
    run.finish(dict(status="PENDING_APPROVAL", run_id=run.run_id, profile_id="Demo",
                    business_id=KEY[3], interrupt_id="approval"))
    return key


@pytest.mark.parametrize("decision", ["REJECTED", "APPROVED_NOT_EXECUTED", "RUNNING", "APPROVED"])
def test_only_the_bound_pending_successor_can_resume(books, decision):
    db = books[0]
    parent = transition(books, "settlement", transition(books, "delivery"))
    key = suspend(db, parent)
    assert predecessor(*books, KEY) is None
    assert predecessor(*books, KEY, pending="other") is None
    assert predecessor(*books, KEY, pending="approval") is None
    assert store.claim_decision(db, "first", "approval", None, reservation=key) == "NEW"
    if decision != "RUNNING":
        store.finish_decision(db, "first", "approval", decision)
    if decision != "APPROVED":
        assert predecessor(*books, KEY, pending="approval") is None
        return
    assert predecessor(*books, KEY) is None
    assert predecessor(*books, KEY, pending="other") is None
    assert predecessor(*books, KEY, pending="approval") == parent
    approved = Run(db, "replacement", "first", "approval")
    assert approved.claim(key, "CREATE", intent.digest(key)) is None
    assert predecessor(*books, KEY, pending="approval") is None


@pytest.mark.parametrize("column", ["k", "root_run_id", "interrupt_id"])
def test_approval_must_match_the_pending_record(books, column):
    db = books[0]
    key = suspend(db, transition(books, "settlement"))
    assert store.claim_decision(db, "first", "approval", None, reservation=key) == "NEW"
    store.finish_decision(db, "first", "approval", "APPROVED")
    with store.transaction(db) as con:
        con.execute(f"UPDATE operation_decisions SET {column}='foreign'")
    assert predecessor(*books, KEY, pending="approval") is None
