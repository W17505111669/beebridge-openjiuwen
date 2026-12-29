"""Legacy sales orders via a real isolated Chromium page."""
import pytest

from packages.openjiuwen_legacy_mcp.order_target import preflight


def test_preexisting_order():
    expected = dict(idempotency_key="001", customer_id="C1", order_date="2026-12-01", amount_minor=100)
    row = dict(expected, rowid=3, status="POSTED")
    assert preflight(expected, [], complete=False) == "HOLD"
    assert preflight(expected, [], complete=True) == "REQUEST_CREATE"
    assert preflight(expected, [row], complete=True) == "EXISTING"
    assert preflight(expected, [dict(row, customer_id="C2")], complete=True) == "HOLD"
    assert preflight(expected, [dict(row, rowid="")], complete=True) == "HOLD"
    assert preflight(expected, [row, dict(row, rowid=4)], complete=True) == "HOLD"
    assert preflight(dict(expected, idempotency_key=""), [], complete=True) == "HOLD"
    assert preflight(dict(expected, amount_minor=True), [], complete=True) == "HOLD"


@pytest.fixture
def site(tmp_path):
    from tests.manual.erp_order_fixture import OrderFixture
    fixture = OrderFixture(tmp_path)
    fixture.seed([posted("0001", "H-00001")], {
        "拒收": "REJECT", "丢失1": "LOST_SAVED", "丢失2": "LOST_NOT_SAVED",
    })
    yield fixture
    fixture.close()


def order(key):
    return dict(business_id=key, customer_id="C017", order_date="2026-12-23", amount_minor=1280050)


def posted(key, rowid):
    return dict(idempotency_key=key, customer_id="C017", order_date="2026-12-23",
                amount_minor=1280050, rowid=rowid, status="POSTED")


def dispatch(target, key, action="ACT-1"):
    binding = target.identify()
    checks = []

    def permit():
        checks.append(target.identify())

    permit.action_id = action
    reply = target.create(order(key), gate=permit, binding=binding)
    assert checks == [binding]
    return reply


def test_browser_is_lazy_reentrant_and_keeps_ledger_across_restart(site, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from tests.manual.erp_order_fixture import OrderFixture

    target = site.target()
    assert site.browser_info == {} and site.requests() == site.queries() == []
    binding = target.identify()
    assert site.browser_info["name"] == "chromium"
    assert site.browser_info["viewport"]["width"] > 0 and site.browser_info["device_scale_factor"] > 0
    assert target.lookup("0001") == [posted("0001", "H-00001")]
    key = "0002+&一"
    assert target.lookup(key).complete
    with ThreadPoolExecutor(1) as worker:
        result = worker.submit(dispatch, target, key).result(timeout=15)
    assert result["status"] == "POSTED" and result["receipt_ref"] == "SO-10001"
    assert result["receipt_baseline"] == ""
    assert result["submitted_at_ns"] <= site.requests()[0]["at_ns"]
    assert site.requests() == [dict(idempotency_key=key, customer_id="C017", order_date="2026-12-23",
                                    amount_minor=1280050, action_id="ACT-1", at_ns=site.requests()[0]["at_ns"])]
    site.close()
    reopened = OrderFixture(tmp_path)
    try:
        with pytest.raises(ValueError):
            reopened.seed([], {})
        assert reopened.target().identify() == binding
        rows = reopened.target().lookup(key)
        assert rows.complete is True and rows == [posted(key, "SO-10001")]
        assert reopened.ledger() == [posted("0001", "H-00001"), posted(key, "SO-10001")]
        assert reopened.queries()[-1]["rowids"] == ["SO-10001"]
        assert reopened.queries()[-1]["at_ns"] > reopened.requests()[0]["at_ns"]
        assert dispatch(reopened.target(), "0003", "ACT-2")["receipt_baseline"] == "SO-10001"
    finally:
        reopened.close()


def test_rejection_and_loss_need_independent_lookup(site):
    target = site.target()
    assert dispatch(target, "拒收")["status"] == "REJECTED"
    empty = target.lookup("拒收")
    assert empty.complete and not empty
    for action, key in [("ACT-2", "丢失1"), ("ACT-3", "丢失2")]:
        assert dispatch(target, key, action)["status"] == "NO_RECEIPT"
        assert target.lookup(key).complete is False
        rows = target.lookup(key)
        assert rows.complete is True
        assert len(rows) == (1 if key == "丢失1" else 0)
    assert [r["complete"] for r in site.queries()] == [True, False, True, False, True]
    assert [r["idempotency_key"] for r in site.requests()] == ["拒收", "丢失1", "丢失2"]
    assert [r["idempotency_key"] for r in site.ledger()] == ["0001", "丢失1"]


def test_permission_denied_or_different_binding_never_sends(site):
    target = site.target()

    def denied():
        raise PermissionError

    denied.action_id = "denied"
    for binding in ("other", target.identify()):
        with pytest.raises(PermissionError):
            target.create(order("NEW"), gate=denied, binding=binding)
    assert not site.requests()


def test_explicit_demo_console_is_isolated(monkeypatch, tmp_path):
    from apps.ops_console.backend import api
    from apps.ops_console.backend.routers import order_batches
    from fastapi.testclient import TestClient
    from openpyxl import load_workbook
    from tests.manual.run_order_console import demo, guard

    with monkeypatch.context() as local:
        local.setenv("BEEBRIDGE_LOCAL_NO_AUTH", "true")
        with demo(tmp_path) as (erp, workbook):
            tenant = erp.target().tenant
            with TestClient(guard(api.app, 8777), base_url="http://127.0.0.1:8777") as browser:
                assert browser.get("/").status_code == 200
                assert browser.get(BASE + "/targets").json()["items"][0]["target"] == "qa-orders"
                assert browser.get("/api/overview").json()["mariadb_available"] is False
                assert browser.post("/api/scenarios/1").status_code == 403
                assert browser.get("/api/outside-demo").status_code == 403
                assert browser.get("/api/desktop/windows").status_code == 403
                assert browser.get("/api/settings/diagnostics").status_code == 403
                assert browser.post(BASE, headers={"Origin": "http://elsewhere.invalid"}).status_code == 403
                assert browser.get("/api/health", headers={"Host": "different.invalid"}).status_code == 403
            assert load_workbook(workbook).active.max_row == 11
            assert not erp.requests() and not erp.queries() and not erp.browser_info
            assert len(erp.ledger()) == 10
            assert order_batches.resolve_target("real") is None
        with demo(tmp_path) as (reopened, same):
            assert workbook == same
            assert reopened.ledger() == erp.ledger()
            assert reopened.target().tenant == tenant


def test_large_register_repreview_is_read_only(tmp_path):
    from tests.manual.erp_order_fixture import OrderFixture
    fixture = OrderFixture(tmp_path)
    history = [posted(f"X{i}", f"H-{i:05d}") for i in range(79)]
    fixture.seed(history, {})
    try:
        rows = fixture.target().snapshot()
        assert rows.complete and rows == history
        assert fixture.requests() == [] and fixture.queries() == []
    finally:
        fixture.close()


def test_second_window_blocks_submit_even_with_same_binding(site):
    target = site.target()

    def permit():
        site._browser._page.context.new_page()

    permit.action_id = "ACT"
    result = target.create(order("A"), gate=permit, binding=target.identify())
    assert result["status"] == "NOT_DISPATCHED"
    assert not site.requests()
    with pytest.raises(PermissionError):
        target.identify()


def distort(monkeypatch, fixture, edit):
    render = fixture._page
    monkeypatch.setattr(fixture, "_page", lambda view, body: edit(view, render(view, body)))


def test_fields_window_scope_and_overlay_are_guarded(site, monkeypatch):
    target = site.target()
    binding = target.identify()
    for script in [
        "document.getElementById('amount').value='12800.51'",
        "document.querySelector('form').action='/orders/void'",
        "document.querySelector('button').disabled=true",
        "document.body.style.zoom='400%'",
        "document.body.insertAdjacentHTML('beforeend','<div style=position:fixed;inset:0></div>')",
        "document.querySelector('#account').textContent='another'",
    ]:
        def permit():
            site._browser._page.evaluate(script)

        permit.action_id = "ACT"
        assert target.create(order("NEW"), gate=permit, binding=binding)["status"] == "NOT_DISPATCHED"
        assert site.requests() == []
        site.close()
        target = site.target()

    distort(monkeypatch, site, lambda v, html: html.replace('action="/orders/save"', 'action="/elsewhere"'))
    with pytest.raises(PermissionError):
        dispatch(target, "NEW")
    assert not site.requests()


def test_wrong_scope_and_altered_dates_cannot_be_certified(site, monkeypatch):
    target = site.target()
    with monkeypatch.context() as local:
        distort(local, site, lambda v, html: html.replace('data-count="0"', 'data-count="1"'))
        assert target.lookup("NEW").complete is False
    for old, new in [("2026/12/23", "23/12/2026"), ("12,800.50", "12,800.501"),
                     ('id="key">0001', 'id="key">1'), ('id="rowid">H-00001', 'id="rowid">')]:
        with monkeypatch.context() as local:
            distort(local, site, lambda v, html: html.replace(old, new))
            with pytest.raises(PermissionError):
                target.lookup("0001")
    assert not site.requests()


BASE = "/api/order-batches"


@pytest.fixture
def client(tmp_path, monkeypatch):
    from apps.ops_console.backend import api
    from fastapi.testclient import TestClient
    from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
    from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer

    monkeypatch.setenv("OPS_CONSOLE_API_KEY", "qa-operator")
    monkeypatch.setenv("BEEBRIDGE_LOCAL_NO_AUTH", "false")
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "false")
    monkeypatch.setenv("HIGH_AMOUNT_THRESHOLD", "50000")
    monkeypatch.setattr(api, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(api, "CHECKPOINTER", PersistentInterruptCheckpointer(tmp_path / "int.json", redis_url=""))
    monkeypatch.setattr(api, "LEDGER", AuditLedger(tmp_path / "audit.json"))
    with TestClient(api.app, headers={"X-API-Key": "qa-operator"}) as console:
        yield console


def upload(client, keys):
    import io
    import json
    from openpyxl import Workbook

    mapping = dict(business_id="id", customer_id="customer", order_date="date", amount="amount")
    book = Workbook()
    book.active.append(list(mapping.values()))
    for key in keys:
        book.active.append([key, "C017", "2026-12-23", "12800.50"])
    data = io.BytesIO()
    book.save(data)
    response = client.post(BASE + "/preview", data={
        "mapping": json.dumps(mapping), "target": "qa-orders", "worksheet": "Sheet",
    }, files={"file": ("test.xlsx", data.getvalue())})
    assert response.status_code == 200, response.text
    return {"preview_id": response.json()["preview_id"]}, response.json()


def run_batch(client, body):
    response = client.post(BASE, json=body)
    assert response.status_code == 200, response.text
    return client.get(BASE + "/" + response.json()["batch_id"]).json()


def install(monkeypatch, site):
    from apps.ops_console.backend.routers import order_batches
    target = site.target()
    monkeypatch.setattr(order_batches, "resolve_target", lambda alias: target if alias == "qa-orders" else None)


@pytest.mark.parametrize("size", [1, 10])
def test_preview_and_batch_isolated_sales_orders(client, tmp_path, monkeypatch, size):
    from tests.manual.erp_order_fixture import OrderFixture
    from apps.ops_console.backend.routers import order_batches

    assert order_batches.resolve_target("qa-orders") is None
    assert client.get(BASE + "/targets").json() == {"items": []}
    history = [posted(f"H{i}", f"H-{i:05d}") for i in range(10)]
    site = OrderFixture(tmp_path / "erp")
    site.seed(history, {})
    try:
        install(monkeypatch, site)
        assert client.get(BASE + "/targets").json() == {"items": [{"target": "qa-orders", "isolated": True}]}
        assert site.browser_info == {}
        keys = ["0001"] if size == 1 else ["H1", "H8", "0001"] + [f"000{i}" for i in range(1, 8)]
        body, preview = upload(client, keys)
        assert preview["target_preview"]["complete"] is True
        assert preview["target_preview"]["counts"] == (
            {"REQUEST_CREATE": 1} if size == 1 else {"REQUEST_CREATE": 7, "EXISTING": 2, "WAIT_FIRST": 1})
        assert not site.queries() and not site.requests() and site.ledger() == history
        report = run_batch(client, body)
        assert report["state"] == "COMPLETED"
        assert report["counts"] == {"VERIFIED": size}
        assert run_batch(client, body)["batch_id"] == report["batch_id"]
        saved = [r for r in report["rows"] if r["disposition"] == "CREATED"]
        assert len(saved) == len(site.requests()) == (1 if size == 1 else 7)
        for item, request in zip(saved, site.requests(), strict=False):
            assert item["erp_id"] == item["received_ref"] == item["receipt_ref"]
            assert item["action_id"] == request["action_id"]
            assert item["submitted_at_ns"] <= request["at_ns"]
            assert item["receipt_baseline"] != item["erp_id"]
            assert [q["rowids"] for q in site.queries()
                    if q["idempotency_key"] == request["idempotency_key"]] == [[], [item["erp_id"]]]
        assert site.ledger() == history + [posted(r["order"]["business_id"], r["erp_id"]) for r in saved]
    finally:
        site.close()


@pytest.mark.parametrize("mismatch", ["wrong-action", "old-receipt", "not-dispatched"])
def test_unowned_actions_never_become_creations(site, client, monkeypatch, mismatch):
    from dataclasses import replace
    from apps.ops_console.backend.routers import order_batches

    install(monkeypatch, site)
    if mismatch == "not-dispatched":
        target = site.target()

        def inert(order, *, gate, binding):
            gate()
            return {"status": "NOT_DISPATCHED"}

        monkeypatch.setattr(order_batches, "resolve_target", lambda alias: replace(target, create=inert))
    elif mismatch == "old-receipt":
        dispatch(site.target(), "BASELINE")
        distort(monkeypatch, site, lambda v, html: html.replace(
            'data-ref="SO-10002"', 'data-ref="SO-10001"') if v == "reply" else html)
    else:
        distort(monkeypatch, site, lambda v, html: html.replace(
            'id="action-id">', 'id="action-id">OTHER-') if v == "detail" else html)
    report = run_batch(client, upload(client, ["NEW"])[0])
    item = report["rows"][0]
    assert report["state"] == "FROZEN" and item["state"] == "UNVERIFIED"
    assert item["reason_code"] == {"wrong-action": "ACTION_MISMATCH", "old-receipt": "INVALID_RECEIPT",
                                  "not-dispatched": "NOT_DISPATCHED"}[mismatch]
    assert not item["evidence_ref"]
    assert len(site.requests()) == {"not-dispatched": 0, "wrong-action": 1, "old-receipt": 2}[mismatch]


def test_incomplete_snapshot_prevents_start(site, client, monkeypatch):
    install(monkeypatch, site)
    distort(monkeypatch, site, lambda v, html: html.replace('data-complete="yes"', 'data-complete="no"'))
    body, preview = upload(client, ["NEW"])
    assert preview["target_preview"]["counts"] == {"HOLD": 1}
    assert client.post(BASE, json=body).status_code == 409
    assert not site.requests()


def test_transport_log_omits_order_data_and_recovers_without_resend(site, client, monkeypatch):
    from dataclasses import replace
    from unittest import TestCase
    from apps.ops_console.backend.routers import order_batches

    target = site.target()

    def interrupted(order, *, gate, binding):
        target.create(order, gate=gate, binding=binding)
        raise TimeoutError("private customer C017")

    adapter = replace(target, create=interrupted)
    monkeypatch.setattr(order_batches, "resolve_target", lambda key: adapter if key == "qa-orders" else None)
    with TestCase().assertLogs("packages.swarm_agents.order_batch", level="WARNING") as logs:
        report = run_batch(client, upload(client, ["PRIVATE-ORDER"])[0])
    item = report["rows"][0]
    assert item["disposition"] == "CREATED" and len(site.requests()) == 1
    assert [r.getMessage() for r in logs.records] == [
        f"Order dispatch action_id={item['action_id']} exception=TimeoutError"]
    assert not logs.records[0].exc_info
