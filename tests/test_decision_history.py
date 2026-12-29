from apps.ops_console.backend.execution_service import latest_attempts

def test_latest_attempts():
    raw = [dict(run_id="r2", root_run_id="r1", status="POSTED"),
           dict(run_id="r1", status="PENDING_APPROVAL"),
           dict(run_id="r3", status="REJECTED_BLOCKED"),
           dict(run_id="r3", status="PENDING_APPROVAL")]
    assert [x["status"] for x in latest_attempts(raw)] == ["POSTED","REJECTED_BLOCKED"]
    assert len(raw)==4
