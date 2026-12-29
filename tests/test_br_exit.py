"""A process exit is not proof of a missing write. Observe old grants through the real API."""
import multiprocessing
import os
import time

import pytest

from apps.ops_console.backend import write_registry
from packages.openjiuwen_legacy_mcp import operation_store as store
from test_web_transactions import site as site


def worker(db, phase, ready, release):
    claim = write_registry.claim(db, "write:qa", "007", {"amount": 10}, action_id="first",
                                 root_run_id="root", business_digest="business")
    assert claim[0] == "NEW"
    key = store.web_key("qa", "007")
    if phase != "RESERVED":
        store.authorize(db, key, "first", "scope", time.time() + 300)
    if phase == "SENDING":
        store.consume(db, key, "first", "scope")
    ready.set()
    release.wait(45)
    os._exit(42 if phase == "SENDING" else 41)


@pytest.mark.parametrize("phase", ["RESERVED", "AUTHORIZED", "SENDING"])
def test_takeover_requires_dead_worker_unchanged_intent_and_unsent_permit(site, tmp_path, phase):
    db = tmp_path / "web_requests.db"
    ctx = multiprocessing.get_context("spawn")
    ready, release = ctx.Event(), ctx.Event()
    process = ctx.Process(target=worker, args=(db, phase, ready, release))
    process.start()
    path = "/api/operations/first/recovery"
    key = store.web_key("qa", "007")

    def request(reason="incident-1"):
        return site.client.post(path, json={"reason": reason})

    def trigger(amount):
        return write_registry.claim(db, "write:qa", "007", {"amount": amount}, action_id="next",
                                    root_run_id="new", business_digest="business")[0]

    try:
        assert ready.wait(60)
        active = site.client.get(path)
        assert active.status_code == 200 and active.json()["owner"] == "ACTIVE"
        assert request().status_code == 409
    finally:
        release.set()
        process.join(60)
    assert process.exitcode == (42 if phase == "SENDING" else 41)
    assert trigger(10) != "NEW"
    info = site.client.get(path).json()
    assert info["owner"] == "EXITED" and info["phase"] == phase
    if phase == "SENDING":
        assert info["next_action"] == "READ_BACK"
        assert request().status_code == 409 and trigger(10) != "NEW"
        assert store.inspect_operation(db, key)["state"] == "SENDING"
        return
    assert request(" ").status_code == 422
    assert request().json()["next_action"] == "RECHECK"
    assert request().status_code == 409
    with pytest.raises(RuntimeError):
        store.consume(db, key, "first", "scope")
    assert trigger(12) != "NEW" and trigger(10) == "NEW" and trigger(10) != "NEW"
    assert store.inspect_operation(db, key)["action_id"] == "next"
    assert not site.writes
    with pytest.raises(RuntimeError):
        store.consume(db, key, "next", "scope")
    store.authorize(db, key, "next", "fresh", time.time() + 60)
    store.consume(db, key, "next", "fresh")
    events = store.events(db, key)
    assert [e["action_id"] for e in events if e["phase"] == "SENDING"] == ["next"]
    assert any("incident-1" in e["evidence_ref"] for e in events)


def abandon_decision(db, root, iid, order):
    assert store.claim_decision(db, root, iid, order) == "NEW"
    os._exit(44)


def test_abandoned_pending_decision_can_only_be_closed_without_sending(site, tmp_path):
    from apps.ops_console.backend import api
    pending = site.trigger().json()
    iid = pending["interrupt_id"]
    rec = api.CHECKPOINTER.get(iid)
    order = (rec.payload["profile_id"], rec.idempotency_key, rec.payload["order_digest"])
    db = tmp_path / "web_requests.db"
    process = multiprocessing.get_context("spawn").Process(
        target=abandon_decision, args=(db, rec.run_id, iid, order))
    process.start()
    process.join(60)
    assert process.exitcode == 44
    assert site.decide(iid).status_code == 409
    assert site.decide(iid, decision="REJECT").status_code == 409
    result = site.decide(iid, decision="REJECT", comment="verified missing sender")
    assert result.status_code == 200 and result.json()["status"] == "REJECTED_BLOCKED"
    assert site.decide(iid, decision="REJECT", comment="second").status_code == 409
    assert api.CHECKPOINTER.get(iid).status == "REJECTED" and not site.writes
    assert store.inspect_operation(db, store.web_key(order[0], order[1]))["state"] == "HOLD"
