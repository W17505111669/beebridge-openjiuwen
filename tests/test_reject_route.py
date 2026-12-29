from apps.ops_console.backend import api as console_api  # Initialize the router registry first.  # noqa: F401
from apps.ops_console.backend.routers.approvals import reject_state

def test_reject_never_assumes_rollback():
    assert reject_state({"profile_id":"legacy-expense-portal","write_phase":"PRE_SUBMIT"}) == "REJECTED_BLOCKED"
    assert reject_state({"profile_id":"old-web"}) == "REVIEW_REQUIRED"
    assert reject_state({"write_phase":"UNKNOWN"}) != "REJECTED_VOIDED"
