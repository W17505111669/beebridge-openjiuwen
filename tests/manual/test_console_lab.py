"""The isolated demo must never probe a real service to populate a dashboard."""
from contextlib import closing

from fastapi.testclient import TestClient

from run_order_console import guard


def test_telemetry_reports_disconnected_and_never_calls_a_real_gateway():
    async def unrelated(scope, receive, send):
        raise AssertionError("unexpected call to the real dashboard")

    with closing(TestClient(guard(unrelated, 8777), base_url="http://127.0.0.1:8777")) as client:
        path = "/api/ecosystem/telemetry"
        response = client.get(path)
        assert response.status_code == 200
        assert response.json()["isolated"] and not response.json()["redis_connected"]
        assert client.get(path, headers={"Origin": "https://outside.invalid"}).status_code == 403
        assert client.post(path).status_code == 403
        assert client.get("/api/desktop/windows").status_code == 403
        assert client.get("/api/diagnostics").status_code == 403


def test_full_trial_setup_keeps_the_same_synthetic_account_on_resume(tmp_path):
    from run_order_console import prepare_trial
    from erp_order_fixture import OrderFixture
    from openpyxl import load_workbook

    first = OrderFixture(tmp_path)
    source = prepare_trial(first, tmp_path)
    ledger = first.ledger()
    require_account = first.target().tenant
    first.close()
    assert len(ledger) == 10 and not any(r["idempotency_key"] == "000001" for r in ledger)
    with closing(load_workbook(source, read_only=True)) as book:
        assert book["订单"].max_row == 101
    before = source.read_bytes()
    second = OrderFixture(tmp_path)
    assert prepare_trial(second, tmp_path).read_bytes() == before
    assert second.ledger() == ledger and second.target().tenant == require_account
    assert not second.requests()
    second.close()


def test_order_workflow_practice_exposes_only_order_plan_operations():
    from starlette.responses import Response
    async def local(scope,receive,send):
        return await Response(status_code=204)(scope,receive,send)
    with closing(TestClient(guard(local,8777,plans=True),base_url="http://127.0.0.1:8777")) as client:
        assert client.get("/api/plans/catalog").status_code==204
        assert client.get("/api/plans").status_code==204
        for endpoint in ("order-preview","save","validate","publish","run","draft"):
            assert client.post("/api/plans/"+endpoint).status_code==204
        for path in ("/api/plans/preview","/api/desktop/workflow","/api/plans/other","/api/settings"):
            assert client.post(path).status_code==403
        assert client.post("/api/plans/run",headers={"Origin":"https://outside.invalid"}).status_code==403
    with closing(TestClient(guard(local,8777),base_url="http://127.0.0.1:8777")) as client:
        assert client.post("/api/plans/run").status_code==403
