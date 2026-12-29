"""任务 3 端到端实测：基于 TargetSystemProfile 零核心改码适配第二真实异构系统 Legacy Expense Portal (SSR HTML + SQLite)。"""
from __future__ import annotations

import asyncio
import socket
import threading
import time
import uuid
from pathlib import Path
from typing import Iterator

import pytest
import uvicorn

from fastapi.testclient import TestClient
from urllib.parse import urlsplit

from apps.ops_console.backend import api, execution_service as svc
from packages.openjiuwen_legacy_mcp import operation_store as store, ui_profile_adapter as ui
from packages.openjiuwen_legacy_mcp.errors import LocatorNotFoundError
from packages.openjiuwen_legacy_mcp.tier2_multimodal import PlanPatch
from test_br_web import ORIGIN, portal as portal
from test_skill_stage import check_renewal, seed, snapshot
from test_web_transactions import site as site
from web_permits import permit
from apps.legacy_expense_portal.server import create_expense_portal_app, query_expense_records
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.ui_profile_adapter import (
    build_profile_baseline_skill,
    execute_profile_order_with_twin,
    query_profile_records_via_ui,
    void_profile_record_via_ui,
)
from packages.twin_sandbox.profiles import load_target_profile

def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture()
def live_expense_portal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[str, Path]]:
    db_file = tmp_path / "expense_portal_test.db"
    monkeypatch.setenv("EXPENSE_DB_PATH", str(db_file))
    monkeypatch.setenv("EXPENSE_PORTAL_USER", "finance_ops")
    monkeypatch.setenv("EXPENSE_PORTAL_PASSWORD", "ExpensePass2026!")

    port = _free_port()
    app = create_expense_portal_app()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.time() + 10.0
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                break
        except OSError:
            time.sleep(0.05)

    try:
        yield f"http://127.0.0.1:{port}", db_file
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


def test_heterogeneous_expense_portal_zero_code_change_twin_heal_and_ui_void(
    live_expense_portal: tuple[str, Path], site, monkeypatch, tmp_path,
):
    base_url, db = live_expense_portal
    site.profile = load_target_profile("legacy-expense-portal")
    monkeypatch.setattr(svc, "_get_expense_portal_url", lambda: base_url)
    monkeypatch.setattr(svc, "execute_profile_order_with_twin", execute_profile_order_with_twin)
    _exercise_portal(site, db, base_url, monkeypatch, tmp_path)


def test_offline_expense_portal_contract(portal, monkeypatch, tmp_path):
    """Route all Chromium requests into the packaged portal with a fresh in-process SQLite ledger."""
    db = tmp_path / "fixture.db"
    monkeypatch.setenv("EXPENSE_DB_PATH", str(db))
    monkeypatch.setenv("EXPENSE_PORTAL_USER", "finance_ops")
    monkeypatch.setenv("EXPENSE_PORTAL_PASSWORD", "ExpensePass2026!")
    client = TestClient(create_expense_portal_app(), follow_redirects=False)
    assert client.post("/login", data={"username": "finance_ops", "password": "ExpensePass2026!"}).status_code == 303
    posts = []

    async def serve(route):
        req = route.request
        parts = urlsplit(req.url)
        assert req.url.startswith(ORIGIN + "/")
        path = parts.path + ("?" + parts.query if parts.query else "")
        if req.method == "POST":
            posts.append((path, req.post_data))
            response = client.post(path, content=req.post_data_buffer, headers={"Content-Type": req.headers["content-type"]})
            assert response.status_code == 303
            detail = response.headers["location"]
            body = f"<script>history.replaceState(null,'','{detail}')</script>" + client.get(detail).text
        else:
            body = client.get(path).text
        await route.fulfill(content_type="text/html; charset=utf-8", body=body)

    portal.serve = serve
    _exercise_portal(portal, db, ORIGIN, monkeypatch, tmp_path)
    assert [path for path, _ in posts] == ["/expense/submit"] * 3 + ["/expense/void"]
    assert posts[-1][1] == "id=2"


def _exercise_portal(site, db_file, base_url, monkeypatch, tmp_path):
    profile = site.profile
    assert profile.profile_id == "legacy-expense-portal" and profile.entry_path == "/expense/submit.html"
    vault = CredentialVault(master_key="test_heterogeneous_vault_key_2026")
    pwd_handle = vault.put_secret(profile.profile_id + "_pwd", "ExpensePass2026!")
    monkeypatch.setattr(api, "get_profile_vault", lambda: vault)
    baseline = build_profile_baseline_skill(profile, base_url=base_url, version="1.0.0")
    active = seed(api.SKILLS_ROOT, baseline)
    k1, k2, k3 = [f"EXP-{uuid.uuid4().hex[:8]}" for _ in range(3)]
    p1 = dict(idempotency_key=k1, vendor="阿里云报销-1", amount=3200.5, tax_id="RD-CC-01")
    p2 = dict(idempotency_key=k2, vendor="腾讯云报销-2", amount=8640.0, tax_id="OPS-CC-02")
    p3 = dict(idempotency_key=k3, vendor="华为云报销-3", amount=4999.0, tax_id="FIN-CC-03")

    with pytest.raises(PermissionError):
        asyncio.run(execute_profile_order_with_twin(profile, p1, vault=vault, secret_handle=pwd_handle,
                                                   skills_root=api.SKILLS_ROOT, base_url=base_url))
    assert not query_expense_records(ticket_no=k1, db_path=db_file)

    def submit(order, faults=()):
        response = site.trigger(**order, payload={}, faults=list(faults))
        assert response.status_code == 200, response.text
        return response.json()

    def verified(order, result):
        assert result["status"] == "POSTED" and result["business_state"] == "VERIFIED", result.get("reason")
        assert result["audit_status"] == "SEALED" and result["reconciliation_rate"] == 1.0
        row, = query_expense_records(ticket_no=order["idempotency_key"], db_path=db_file)
        assert row["status"] == "POSTED" and row["expense_amount"] == order["amount"]
        assert row["vendor_name"] == order["vendor"] and row["cost_center"] == order["tax_id"]
        return row

    first = submit(p1)
    verified(p1, first)
    assert not first["healed"] and first["token_used"] == 0

    # A compliance modal and a new canvas require a different plan. A locator permit cannot approve them.
    blocked = dict(p1, idempotency_key="EXP-UNSUPPORTED")
    assert submit(blocked, ["F02", "F05", "F08"])["status"] in {"REVIEW_REQUIRED", "UNVERIFIED"}
    assert not query_expense_records(ticket_no="EXP-UNSUPPORTED", db_path=db_file)

    # Inject a persistent lookup failure and a synthetic proposal. Verification runs in the actual offline twin.
    original = ui.Tier1CompiledExecutor._resolve_fill_target
    proposals = []

    async def locate(self, page, step, candidates):
        if step.step_id == 2 and step.selector == "#ticket_no":
            raise LocatorNotFoundError("field locator changed", {"failed_step": 2})
        return await original(self, page, step, candidates)

    async def propose(self, captured, skill, **kwargs):
        assert captured.failed_step_id == 2
        proposals.append(captured.snapshot_id)
        return PlanPatch(patch_id="synthetic", level="L1_locator", updated_selector='input[name="ticket_no"]',
                         prompt_tokens=2, completion_tokens=3, model_name="fixture")

    with monkeypatch.context() as patch:
        patch.setattr(ui.Tier1CompiledExecutor, "_resolve_fill_target", locate)
        patch.setattr(ui, "Tier2MultimodalHealer", lambda: None)
        patch.setattr(ui.ShadowTwinSandbox, "run_offline_healing", propose)
        trial = submit(p2)
        assert len(proposals) == 1
        assert trial["healed"] and trial["twin_passed"] == "3/3" and trial["outbound_prod_calls"] == 0, (
            trial["status"], trial["reason"], trial["verification_report"])
        assert trial["skill_version"] != baseline.version and trial["evolved_from"] == baseline.version
        assert "ExpensePass2026!" not in str(trial)
        owned = verified(p2, trial)
        check_renewal(api.RUNTIME_DIR, store.web_key(profile.profile_id, k2), True)
        assert submit(p2)["idempotent_replay"] and len(proposals) == 1

    third = submit(p3)
    assert third["skill_version"] == baseline.version and not third["healed"] and third["token_used"] == 0
    verified(p3, third)
    assert snapshot(api.SKILLS_ROOT) == active
    assert not api.CHECKPOINTER.list_all()
    rid = str(owned["id"])
    detail = base_url + "/expense/detail.html?id=" + rid
    gate = permit(tmp_path, profile, k2, rowid=rid)
    result = asyncio.run(void_profile_record_via_ui(profile, base_url, k2, vault, pwd_handle, detail_url=detail,
                                                    rowid=rid, expected=p2, check_write=gate))
    assert result["status"] == "VOIDED" and result["mode"] == "ui_playwright" and result["action_sent"]
    rows = asyncio.run(query_profile_records_via_ui(profile, base_url, k2, vault, pwd_handle))
    assert rows.complete and len(rows) == 1 and rows[0]["status"] == "VOIDED" and str(rows[0]["rowid"]) == rid
    assert query_expense_records(ticket_no=k2, db_path=db_file)[0]["status"] == "VOIDED"
    verified(p1, first)
    verified(p3, third)
