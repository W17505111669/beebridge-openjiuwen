import hashlib
import json

import pytest

from apps.ops_console.backend.event_bus import ConsoleEventBus
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle


@pytest.mark.parametrize("raw,event,ok", [
    ("FAILED", "run_failed", False),
    ("UNVERIFIED", "run_unverified", False),
    ("POSTED", "run_completed", True),
])
def test_event(raw, event, ok):
    from apps.ops_console.backend.execution_service import project_web_result

    x = project_web_result({"status": raw, "reconciliation_rate": 1.0 if ok else None})
    assert (x["event"], x["success"], x["status"]) == (event, ok, raw)
    if not ok:
        assert x["rate"] is None


def test_unknown_status_does_not_project_a_success_rate():
    from apps.ops_console.backend.execution_service import project_web_result

    assert project_web_result({"status": "OK", "reconciliation_rate": 1.0}) == {
        "event": "run_unverified", "status": "UNVERIFIED", "rate": None, "tone": "warn", "success": False,
    }


async def test_unverified_is_a_terminal_event_without_success_credit():
    bus = ConsoleEventBus()
    await bus.publish("run_started", {"role": "leader", "role_status": "RUNNING"})
    await bus.publish("run_unverified", {
        "role": "auditor", "role_status": "UNVERIFIED", "status": "UNVERIFIED", "token_used": 0,
    })
    assert bus.active_roles["leader"] == bus.active_roles["auditor"] == "UNVERIFIED"
    assert bus.last_run_summary["status"] == "UNVERIFIED"
    assert bus.zero_token_hits_count == 0


def test_old_bundle_roundtrip(tmp_path):
    base = AuditBundle(run_id="r", idempotency_key="k", tool_name="t", tier_used="T",
                       twin_verified=False, reconciliation_rate=1.0)
    raw = base.model_dump(exclude={"outcome", "bundle_sha256"})
    encoded = json.dumps(raw, sort_keys=True, ensure_ascii=False).encode("utf-8")
    raw["bundle_sha256"] = "sha256:" + hashlib.sha256(encoded).hexdigest()
    path = tmp_path / "ledger.json"
    path.write_text(json.dumps([raw]), encoding="utf8")
    ledger = AuditLedger(path)
    ledger.append(base.model_copy(update={"outcome": "UNVERIFIED", "reconciliation_rate": None}))
    assert ledger.verify_audit_chain()
    records = json.loads(path.read_text(encoding="utf8"))
    assert records[0] == raw
    assert records[1]["outcome"] == "UNVERIFIED"
    records[1]["outcome"] = "POSTED"
    path.write_text(json.dumps(records), encoding="utf8")
    assert not ledger.verify_audit_chain()
