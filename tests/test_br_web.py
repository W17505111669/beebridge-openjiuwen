"""Web repair boundaries. All targets and credentials are local synthetic fixtures."""
import hashlib
import sqlite3
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from apps.legacy_expense_portal import server
from apps.ops_console.backend import api, execution_service as svc, write_registry
from packages.openjiuwen_legacy_mcp import operation_store as store, ui_profile_adapter as ui
from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows
from packages.openjiuwen_legacy_mcp.tier1_compiled import managed_playwright_browser
from packages.swarm_agents.runtime import Run, WriteGate
from test_a_review_adapters import CELLS, DETAIL, EXPENSE, FORM, GENERIC, ORDER, ORIGIN, browser as browser, table
from test_web_transactions import site as site


RESOLVE = svc._resolve_profile_sync
EXPENSE_NAMES = ("legacy-expense-portal", "legacy_expense_portal", "LEGACY-EXPENSE_PORTAL",
                 "internal_expense_ticket", "INTERNAL-EXPENSE-TICKET")


def test_aliases_require_every_field_and_share_one_order(site, monkeypatch):
    monkeypatch.setattr(svc, "_resolve_profile_sync", RESOLVE)
    for name in EXPENSE_NAMES + ("DOLIBARR_ERP_SYNC",):
        response = site.client.post("/api/mcp/trigger", json={"profile_id": name, "idempotency_key": "SIM-A"})
        assert response.status_code == 422, (name, response.text)
    assert not site.writes and not site.health
    site.result = "UNVERIFIED"
    for index, name in enumerate(EXPENSE_NAMES):
        response = site.trigger(profile_id=name, **ORDER, payload={})
        assert response.status_code == (200 if index == 0 else 409)
        assert site.trigger(profile_id=name, **dict(ORDER, amount=20), payload={}).status_code == 409
    assert site.writes == [ORDER]
    assert len(site.health) == 1


def test_approval_alias_returns_same_pending_and_only_resumes_once(site, monkeypatch):
    monkeypatch.setattr(svc, "_resolve_profile_sync", RESOLVE)
    data = dict(ORDER, amount=63000, payload={})
    first = site.trigger(profile_id=EXPENSE_NAMES[1], **data).json()
    assert first["status"] == "PENDING_APPROVAL" and first["profile_id"] == EXPENSE_NAMES[0]
    assert site.trigger(profile_id=EXPENSE_NAMES[2], **data).json()["interrupt_id"] == first["interrupt_id"]
    assert not site.writes and not site.health
    assert site.decide(first["interrupt_id"]).status_code == 200
    assert site.decide(first["interrupt_id"]).status_code == 409
    assert site.writes == [dict(ORDER, amount=63000)]


def test_unknown_profile_cannot_select_another_application(site, monkeypatch):
    monkeypatch.setattr(svc, "_resolve_profile_sync", RESOLVE)
    monkeypatch.setattr(svc, "_build_swarm_orchestrator", lambda: pytest.fail("No ERP fallback"))
    for name in ("never-existed", "", "./legacy_expense_portal"):
        response = site.trigger(profile_id=name, **ORDER, payload={})
        assert response.status_code in (404, 422)
    assert not site.writes and not site.health


@pytest.mark.parametrize("decision", ["ask", "deny"])
def test_policy_boundary_events_precede_decision_and_reservation(site, monkeypatch, decision):
    seen = []
    publish, claim = api.EVENT_BUS.publish, write_registry.claim

    async def emit(name, data):
        seen.append(data.get("event") or name)
        assert data["action_id"] and data["run_id"] and data["seq"] > 0
        return await publish(name, data)

    def evaluate(*args, **kw):
        seen.append("evaluate")
        return decision

    def reserve(*args, **kw):
        seen.append("reserve")
        return claim(*args, **kw)

    monkeypatch.setattr(api.EVENT_BUS, "publish", emit)
    monkeypatch.setattr(svc.PolicyEngine, "evaluate", evaluate)
    monkeypatch.setattr(write_registry, "claim", reserve)
    response = site.trigger()
    assert response.status_code == (403 if decision == "deny" else 200)
    assert seen[:3] == ["run_started", "policy_check_request", "evaluate"]
    assert seen[-1] == ("run_failed" if decision == "deny" else "interrupt_pending")
    assert seen.count("reserve") == int(decision == "ask")
    assert not site.writes


@pytest.fixture
def portal(site, monkeypatch):
    """Use Chromium for real serialization but route every request to local fixtures."""
    @asynccontextmanager
    async def session(**kw):
        async with managed_playwright_browser(headless=True) as (_, _, page):
            await page.context.route("**/*", site.serve)
            if interceptor := kw.get("interceptor"):
                from packages.openjiuwen_legacy_mcp.playwright_interceptor import build_playwright_chaos_js

                await page.add_init_script(build_playwright_chaos_js([f.value for f in interceptor.get_active_faults()]))
            yield page

    @asynccontextmanager
    async def managed(**kw):
        async with session() as page:
            yield None, None, page

    site.profile = svc.load_target_profile(EXPENSE_NAMES[0]).model_copy(update=dict(base_url=ORIGIN, login_path=""))
    monkeypatch.setattr(ui, "BrowserSessionManager", session)
    monkeypatch.setattr(ui, "managed_playwright_browser", managed)
    monkeypatch.setattr(svc, "_get_expense_portal_url", lambda: ORIGIN)
    monkeypatch.setattr(svc, "execute_profile_order_with_twin", ui.execute_profile_order_with_twin)
    return site


@pytest.mark.parametrize("mode", ["approved", "amount", "vendor", "tax", "key", "void", "popup", "duplicate", "query"])
def test_actual_approved_submission_is_bound_to_request_bytes(portal, tmp_path, monkeypatch, mode):
    dest = tmp_path / "expense.sqlite"
    monkeypatch.setenv("EXPENSE_DB_PATH", str(dest))
    monkeypatch.setenv("EXPENSE_PORTAL_USER", "review")
    monkeypatch.setenv("EXPENSE_PORTAL_PASSWORD", "review-synthetic")
    client = TestClient(server.create_expense_portal_app(), follow_redirects=False)
    assert client.post("/login", data={"username": "review", "password": "review-synthetic"}).status_code == 303
    seed = dict(ticket_no="OTHER", vendor_name="QA", expense_amount="1", cost_center="Lab")
    assert client.post("/expense/submit", data=seed).status_code == 303
    sent = []

    async def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        if req.method == "POST":
            sent.append(path)
            result = client.post(path, content=req.post_data_buffer, headers={"Content-Type": req.headers["content-type"]})
            assert result.status_code == 303
            body = "<p>Submitted</p>"
        elif path == "/expense/ledger.html":
            body = table(EXPENSE, [])
        else:
            body = FORM
            field = {"amount": "expense_amount", "vendor": "vendor_name", "tax": "cost_center", "key": "ticket_no"}
            if mode in field:
                body = FORM.replace("<form ", f"""<form onsubmit="document.getElementById('{field[mode]}').value=83000" """)
            if mode in {"void", "popup"}:
                body = FORM.replace("/expense/submit", "/expense/void").replace("</form>", "<input name=id value=1></form>")
                if mode == "popup":
                    body = body.replace("<form ", '<form target="_blank" ')
            if mode == "duplicate":
                body = FORM.replace("</form>", "<input type=hidden name=expense_amount value=83000></form>")
            if mode == "query":
                body = FORM.replace("/expense/submit", "/expense/submit?account=other")
        await route.fulfill(body=body, content_type="text/html; charset=utf-8")

    portal.serve = serve
    data = dict(ORDER, amount=63000, payload={})
    first = portal.trigger(**data).json()
    assert first["status"] == "PENDING_APPROVAL" and not sent
    result = portal.decide(first["interrupt_id"])
    assert result.status_code == 200, result.text
    assert portal.decide(first["interrupt_id"]).status_code == 409
    assert portal.trigger(**data).status_code == 409
    with sqlite3.connect(dest) as db:
        rows = db.execute("SELECT ticket_no,expense_amount,vendor_name,cost_center,status FROM expense_tickets ORDER BY id").fetchall()
    assert sent == (["/expense/submit"] if mode == "approved" else [])
    assert rows == [("OTHER", 1.0, "QA", "Lab", "POSTED")] + (
        [("SIM-A", 63000.0, "Vendor-A", "T01", "POSTED")] if mode == "approved" else [])


@pytest.mark.parametrize("detail,lag", [(999, True), (7, True), (999, False), (7, False)])
def test_recovery_retains_expense_detail_reference(portal, detail, lag):
    trace = []

    async def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        trace.append((req.method, path))
        if path == "/expense/ledger.html":
            shown = sum(p == path for _, p in trace) > 1 + int(lag)
            body = table(EXPENSE, CELLS + [f'<a href="{DETAIL}">查看</a>'] if shown else [])
        elif req.method == "POST":
            body = f"""<script>history.replaceState(null,'','/expense/detail.html?id={detail}')</script>
              <div id="expense-receipt" data-ticket-no="SIM-A" data-status="POSTED">
              <h2>报销单详情 #{detail}</h2><span id="detail-ticket-no">SIM-A</span>
              <span id="detail-status">POSTED</span><span id="detail-vendor-name">Vendor-A</span>
              <span id="detail-expense-amount">123.40</span><span id="detail-cost-center">T01</span>
              <form method="post" action="/expense/void"><input name="id" type="hidden" value="{detail}"></form></div>"""
        else:
            body = FORM
        await route.fulfill(body=body, content_type="text/html; charset=utf-8")

    portal.serve = serve
    results = [portal.trigger(**ORDER, payload={}) for _ in range(3)]
    row = store.inspect_operation(api.RUNTIME_DIR / "web_requests.db", store.web_key(EXPENSE_NAMES[0], "SIM-A"))
    assert sum(method == "POST" for method, _ in trace) == 1
    assert results[0].json()["status"] == ("UNVERIFIED" if lag else "POSTED" if detail == 7 else "REVIEW_REQUIRED")
    assert (row["state"] == "VERIFIED") == (detail == 7)
    assert results[0].json()["evidence_v2"]["evidence_refs"]["receipt"]["rowid"] == str(detail)
    if detail == 7:
        assert results[-1].json()["idempotent_replay"] and results[-1].json()["business_state"] == "VERIFIED"
        assert len(api.LEDGER.list_bundles()) == 1 + int(lag)
    else:
        assert all(result.json().get("business_state") != "VERIFIED" for result in results)
        assert not any(b.outcome == "POSTED" for b in api.LEDGER.list_bundles())


@pytest.mark.parametrize("note", ["Different", None, "Expected"])
@pytest.mark.parametrize("delay", [True, False])
def test_custom_required_values_have_identical_reconciliation_rules(site, monkeypatch, note, delay):
    site.profile.custom_fields[1].required = True
    row = dict(rowid="7", status="POSTED", idempotency_key="T-001", amount=20, vendor="Lab", tax_id="AC")
    if note:
        row["note"] = note
    rows = EvidenceRows([row], complete=True)
    if delay:
        site.result = "UNVERIFIED"
    else:
        site.evidence = {"ui_rows": rows}

    async def read(*args, **kw):
        return rows

    monkeypatch.setattr(svc, "query_profile_records_via_ui", read)
    body = dict(payload={"total_cost": 20, "note": "Expected"}, amount=20, tax_id="AC")
    results = [site.trigger(**body).json() for _ in range(3)]
    assert len(site.writes) == 1
    if note == "Expected":
        assert results[2]["business_state"] == "VERIFIED" and results[2]["idempotent_replay"]
    else:
        assert all(r.get("business_state") != "VERIFIED" for r in results)
        assert results[int(delay)]["business_state"] == ("REVIEW_REQUIRED" if note else "UNVERIFIED")


async def test_custom_ledger_uses_explicit_column_mapping(browser):
    from test_web_transactions import profile

    prof = profile()
    prof.list_columns = GENERIC + ["备注"]
    prof.list_table_id = "expense-ledger-table"
    prof.custom_fields[1].required = True
    prof.custom_fields[1] = prof.custom_fields[1].model_copy(update={"ledger_column": "备注"})

    async def serve(route):
        await route.fulfill(content_type="text/html; charset=utf-8", body=table(prof.list_columns, CELLS + ["Expected"]))

    browser(serve)
    rows = await ui.query_profile_records_via_ui(prof, ORIGIN, "SIM-A", None, None)
    assert rows.complete and rows[0]["note"] == "Expected"


def test_changed_attachment_stops_before_dispatch(site, tmp_path, monkeypatch):
    proof = tmp_path / "proof.txt"
    proof.write_bytes(b"original")
    probe = svc.httpx.AsyncClient.get

    async def swap(*args):
        proof.write_bytes(b"changed")
        return await probe(*args)

    monkeypatch.setattr(svc.httpx.AsyncClient, "get", swap)
    result = site.trigger(payload={"total_cost": 20, "proof": str(proof)})
    assert result.status_code == 409 and not site.writes
    assert site.rows()[0]["payload"]["proof"] == {"sha256": [hashlib.sha256(b"original").hexdigest()]}
    assert store.inspect_operation(api.RUNTIME_DIR / "web_requests.db", store.web_key("qa-local", "T-001"))["state"] == "HOLD"


def test_web_recovery_cannot_overwrite_a_late_conflict(tmp_path):
    key = store.web_key("qa", "D1")
    run = Run(tmp_path / "web_requests.db", "late")
    assert run.claim(key, "CREATE", "identity") is None
    run.current.authorize("plan", run.deadline)
    run.current.consume()
    run.current.finish({"status": "UNVERIFIED"})
    store.finish(run.db, key, run.action_id, {"status": "REVIEW_REQUIRED"}, evidence_ref="conflict")
    with pytest.raises(RuntimeError):
        store.finish(run.db, key, run.action_id, {"row": 7}, evidence_ref="later-success")
    assert store.inspect_operation(run.db, key)["result"]["status"] == "REVIEW_REQUIRED"


@pytest.mark.parametrize("case", ["same", "changed", "unknown", "wrong-method"])
def test_custom_form_payload_and_attachment_are_checked_at_send(site, tmp_path, monkeypatch, case):
    path = tmp_path / "invoice.txt"
    path.write_bytes(b"approved")
    site.profile = site.profile.model_copy(update={
        "base_url": ORIGIN, "submit_button_selector": "#save", "receipt_selector": "#ok",
        "write_endpoint_paths": [] if case == "unknown" else ["/save"], "reconcile_mode": "receipt_text",
    })
    posts = []

    async def serve(route):
        req = route.request
        if req.method != "GET":
            posts.append((req.method, req.post_data_buffer))
            return await route.fulfill(content_type="text/html", body="<p>accepted</p>")
        replacement = "d.set('proof',new File(['replaced'],'invoice.txt'));" if case == "changed" else ""
        method = "PUT" if case == "wrong-method" else "POST"
        await route.fulfill(content_type="text/html", body=f"""
          <form><input id=amount name=total_cost><input type=file id=file name=proof>
          <button id=save type=button>Submit</button></form><b id=ok></b>
          <script>save.onclick=async()=>{{
            const d=new FormData(document.forms[0]);{replacement}
            await fetch('/save',{{method:'{method}', body:d}});ok.innerText='Saved';
          }}</script>""")

    @asynccontextmanager
    async def session(**kw):
        async with managed_playwright_browser(headless=True) as (_, _, page):
            await page.context.route("**/*", serve)
            yield page

    monkeypatch.setattr(ui, "BrowserSessionManager", session)
    monkeypatch.setattr(svc, "execute_profile_order_with_twin", ui.execute_profile_order_with_twin)
    body = dict(payload={"total_cost": 20, "proof": str(path)})
    result = site.trigger(**body)
    if case == "same":
        assert result.json()["status"] == "POSTED"
        assert len(posts) == 1 and posts[0][0] == "POST" and b"approved" in posts[0][1]
        assert site.rows()[0]["payload"]["proof"] == {"sha256": [hashlib.sha256(b"approved").hexdigest()]}
        assert site.trigger(**body).json()["idempotent_replay"] and len(posts) == 1
    else:
        assert not posts
        assert result.status_code == 409 or result.json()["status"] == "REVIEW_REQUIRED"


@pytest.mark.parametrize("mode", ["unauthorized", "wrong-kind", "wrong-id", "changed-id", "valid"])
async def test_void_requires_own_permit_and_exact_outbound_id(browser, mode, tmp_path):
    profile = svc.load_target_profile(EXPENSE_NAMES[0]).model_copy(update={"login_path": ""})
    posts = []

    async def respond(route):
        posted = route.request.method == "POST"
        if posted:
            posts.append((route.request.url, route.request.post_data))
        state = "VOIDED" if posted else "POSTED"
        code = 'onsubmit="this.elements.id.value=8"' if mode == "changed-id" else ""
        body = f"""<script>history.replaceState(null,'','{DETAIL}')</script>
           <div id="expense-receipt" data-ticket-no="SIM-A" data-status="{state}">
           <span id="detail-ticket-no">SIM-A</span><span id="detail-status">{state}</span>
           <span id="detail-vendor-name">Vendor-A</span><span id="detail-expense-amount">123.40</span>
           <span id="detail-cost-center">T01</span>
           <form method="post" action="/expense/void" {code}><input type="hidden" name="id" value="7">
           <button id="btn-void-expense">Void</button></form></div>"""
        await route.fulfill(content_type="text/html; charset=utf-8", body=body)

    browser(respond)
    gate = None
    if mode != "unauthorized":
        run = Run(tmp_path / "web_requests.db", mode)
        kind = "CREATE" if mode == "wrong-kind" else "VOID_OWNED"
        action = "SUBMIT" if mode == "wrong-kind" else "VOID_OWNED"
        assert run.claim(("local", profile.profile_id, action, "SIM-A"), kind, "body") is None
        run.current.original = "8" if mode == "wrong-id" else "7"
        run.current.authorize("void plan", run.deadline)
        gate = WriteGate(run.current, lambda: None)
    result = await ui.void_profile_record_via_ui(profile, ORIGIN, "SIM-A", None, None, detail_url=ORIGIN + DETAIL,
                                                rowid="7", expected=ORDER, check_write=gate)
    assert posts == ([(ORIGIN + "/expense/void", "id=7")] if mode == "valid" else [])
    assert result["action_sent"] is (mode == "valid")
    assert result["status"] == ("VOIDED" if mode == "valid" else "UNVERIFIED")


async def test_unregistered_expense_adapter_cannot_submit(browser, tmp_path):
    writes = []

    async def serve(route):
        req = route.request
        if req.method == "POST":
            writes.append(req.url)
        await route.fulfill(content_type="text/html; charset=utf-8",
                            body=table(EXPENSE, []) if "ledger" in req.url else FORM)

    browser(serve)
    profile = svc.load_target_profile(EXPENSE_NAMES[0]).model_copy(update={"base_url": ORIGIN, "login_path": ""})
    with pytest.raises(PermissionError):
        await ui.execute_profile_order_with_twin(profile, ORDER, vault=None, skills_root=tmp_path)
    assert not writes


def test_prevented_form_submission_cannot_adopt_later_row(portal):
    trace = []

    async def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        trace.append((req.method, path))
        if path == "/expense/ledger.html":
            shown = sum(p == path for _, p in trace) > 1
            body = table(EXPENSE, CELLS + [f'<a href="{DETAIL}">view</a>'] if shown else [])
        else:
            body = FORM.replace("<form ", '<form onsubmit="return false" ')
        await route.fulfill(body=body, content_type="text/html; charset=utf-8")

    portal.serve = serve
    results = [portal.trigger(**ORDER, payload={}).json() for _ in range(3)]
    row = store.inspect_operation(api.RUNTIME_DIR / "web_requests.db", store.web_key(EXPENSE_NAMES[0], "SIM-A"))
    assert trace and all(method == "GET" for method, _ in trace)
    assert results[0]["reconcile_checks"]["submitted"] is False
    assert all(r.get("business_state") != "VERIFIED" for r in results)
    assert row["state"] != "VERIFIED"
    assert not any(b.outcome == "POSTED" for b in api.LEDGER.list_bundles())


def test_web_recovery_cannot_adopt_row_when_adapter_raised_before_dispatch(site, monkeypatch):
    async def no_send(*args, **kw):
        raise RuntimeError("no target request")

    async def other_writer(*args, **kw):
        return EvidenceRows([dict(rowid=8, idempotency_key="T-001", amount=120, vendor="Lab",
                                  tax_id="AC", status="POSTED")], complete=True)

    monkeypatch.setattr(svc, "execute_profile_order_with_twin", no_send)
    monkeypatch.setattr(svc, "query_profile_records_via_ui", other_writer)
    site.profile = svc.load_target_profile("legacy-expense-portal")
    body = dict(payload={}, amount=120, tax_id="AC")
    assert site.trigger(**body).status_code == 422
    assert site.trigger(**body).json().get("business_state") != "VERIFIED"
    assert not any(b.outcome == "POSTED" for b in api.LEDGER.list_bundles())


def test_web_concurrent_readback_shares_one_seal(site, monkeypatch):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    site.result = "UNVERIFIED"
    site.evidence = {"reconcile_checks": {"submitted": True}}
    body = dict(payload={"total_cost": 20, "note": "Expected"}, amount=20, tax_id="AC")
    assert site.trigger(**body).json()["status"] == "UNVERIFIED"
    both_reading = Barrier(2)

    async def read(*args, **kw):
        await asyncio.to_thread(both_reading.wait, 15)
        return EvidenceRows([dict(rowid="7", status="POSTED", idempotency_key="T-001",
                                  amount=20, vendor="Lab", tax_id="AC")], complete=True)

    monkeypatch.setattr(svc, "query_profile_records_via_ui", read)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: site.trigger(**body), range(2)))
    assert [r.status_code for r in responses] == [200, 200]
    assert len(site.writes) == 1
    assert [b.outcome for b in api.LEDGER.list_bundles()] == ["UNVERIFIED", "POSTED"]
    assert {r.json()["audit_sha256"] for r in responses} == {api.LEDGER.list_bundles()[-1].bundle_sha256}
    assert [r["status"] for r in site.rows("events")] == ["POSTED", "UNVERIFIED"]


@pytest.mark.parametrize("mode", ["failed_readback_seal", "failed_first_seal", "normal"])
def test_retry_only_the_missing_audit_projection(site, monkeypatch, mode):
    site.result = "UNVERIFIED"
    body = dict(payload={"total_cost": 20, "note": "Expected"}, amount=20, tax_id="AC")

    async def fresh(*args, **kwargs):
        return EvidenceRows([dict(rowid="7", status="POSTED", idempotency_key="T-001",
                                  amount=20, vendor="Lab", tax_id="AC")], complete=True)

    def fail(*args):
        raise OSError("audit unavailable")

    monkeypatch.setattr(svc, "query_profile_records_via_ui", fresh)
    with monkeypatch.context() as original:
        if mode == "failed_first_seal":
            original.setattr(api.LEDGER, "append", fail)
        first = site.trigger(**body).json()
        assert first["status"] == "UNVERIFIED"
    assert api.LEDGER.recover_pending() == int(mode == "failed_first_seal")
    with monkeypatch.context() as retry:
        if mode == "failed_readback_seal":
            retry.setattr(api.LEDGER, "append", fail)
        site.trigger(**body)
    assert api.LEDGER.recover_pending() == int(mode == "failed_readback_seal")
    assert not api.LEDGER.writes_frozen()
    recovered = site.trigger(**body).json()
    assert recovered["business_state"] == "VERIFIED" and len(site.writes) == 1
    assert [b.outcome for b in api.LEDGER.list_bundles()] == ["UNVERIFIED", "POSTED"]
    sent, read = api.LEDGER.list_bundles()
    assert sent.evidence_v2["action_id"] != read.evidence_v2["action_id"]
    assert sent.evidence_v2["action_id"] == read.evidence_v2["evidence_refs"]["write_action_id"]
    assert recovered["audit_sha256"] == read.bundle_sha256
    assert all(r["audit_status"] == "SEALED" for r in site.rows("events"))


@pytest.mark.parametrize("alias,changed,conflict", [(False, False, False), (True, False, False),
                                                    (True, True, False), (True, False, True), (False, False, True)])
def test_readback_audit_recovered_under_either_expense_profile(site, monkeypatch, alias, changed, conflict):
    site.profile = svc.load_target_profile("legacy-expense-portal")
    site.result = "UNVERIFIED"
    vendor = "Different" if conflict else "Lab"

    async def read(*args, **kw):
        return EvidenceRows([dict(rowid="7", status="POSTED", idempotency_key="T-001",
                                  amount=20, vendor=vendor, tax_id="AC")], complete=True)

    def unavailable(*args):
        raise OSError("temporary outage")

    monkeypatch.setattr(svc, "query_profile_records_via_ui", read)
    body = dict(payload={}, amount=20, tax_id="AC")
    first = site.trigger(**body).json()
    assert first["status"] == "UNVERIFIED"
    with monkeypatch.context() as retry:
        retry.setattr(api.LEDGER, "append", unavailable)
        site.trigger(**body)
    assert api.LEDGER.recover_pending() == 1
    if alias:
        site.profile = svc.load_target_profile("internal-expense-ticket")
    vendor = "Other" if changed else "Lab"
    result = site.trigger(**body)
    assert len(site.writes) == 1
    assert [b.outcome for b in api.LEDGER.list_bundles()] == [
        "UNVERIFIED", "REVIEW_REQUIRED" if conflict else "POSTED"]
    if conflict:
        assert result.json().get("business_state") != "VERIFIED"
        assert site.rows("events")[0]["status"] == "REVIEW_REQUIRED"
        assert site.trigger(**body).status_code == 409
    elif changed:
        assert result.status_code == 409 and result.json().get("business_state") != "VERIFIED"
    else:
        assert result.json()["audit_sha256"] == api.LEDGER.list_bundles()[1].bundle_sha256
        assert result.json()["action_id"] == first["action_id"]
