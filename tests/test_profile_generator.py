"""Unit & live Playwright tests for `beebridge profile-init` DOM analyzer & TargetSystemProfile generator."""
from __future__ import annotations

import asyncio
from pathlib import Path
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from apps.legacy_expense_portal.server import create_expense_portal_app
from packages.openjiuwen_legacy_mcp.cli import main as cli_main
from packages.openjiuwen_legacy_mcp.profile_generator import build_profile_from_dom_info, generate_profile_from_url
from packages.openjiuwen_legacy_mcp.schemas import TargetSystemProfile


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_build_profile_from_dom_info_maps_signals_and_blocks_ssrf() -> None:
    dom = {
        "title": "Vendor Onboarding",
        "forms": [{"id": "vendor-form", "name": "vform", "action": "/vendor/create", "method": "POST"}],
        "elements": [
            {"tag": "input", "type": "text", "id": "voucher_key", "name": "voucher_key", "css_selector": "#voucher_key", "label_text": "Ticket Ref"},
            {"tag": "input", "type": "text", "id": "vendor_title", "name": "vendor_name", "css_selector": "#vendor_title", "label_text": "Supplier Name"},
            {"tag": "input", "type": "number", "id": "total_amt", "name": "amount", "css_selector": "#total_amt", "label_text": "Total Amount"},
            {"tag": "input", "type": "text", "id": "tax_code", "name": "tax_id", "css_selector": "#tax_code", "label_text": "Tax ID"},
            {"tag": "button", "type": "submit", "id": "btn-go", "name": "", "css_selector": "#btn-go", "text": "Submit Voucher"},
        ],
    }
    prof = build_profile_from_dom_info(target_url="http://127.0.0.1:8199/vendor/new.html", dom_info=dom)
    assert isinstance(prof, TargetSystemProfile)
    assert prof.field_selectors["idempotency_key"] == "#voucher_key"
    assert prof.field_selectors["vendor"] == "#vendor_title"
    assert prof.field_selectors["amount"] == "#total_amt"
    assert prof.field_selectors["tax_id"] == "#tax_code"
    assert prof.submit_button_selector == "#btn-go"
    assert prof.write_endpoint_paths == ["/vendor/create"]

    with pytest.raises(ValueError, match="forbidden|blocked|scheme"):
        asyncio.run(generate_profile_from_url("file:///etc/passwd"))


def test_live_profile_init_against_expense_portal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXPENSE_DB_PATH", str(tmp_path / "gen_prof.db"))
    port = _free_port()
    app = create_expense_portal_app()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    try:
        deadline = time.time() + 10.0
        while time.time() < deadline:
            try:
                if httpx.get(f"http://127.0.0.1:{port}/login", timeout=1.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)

        out_json = tmp_path / "generated_expense_profile.json"
        rc = cli_main(
            [
                "profile-init",
                "--url",
                f"http://127.0.0.1:{port}/expense/submit.html",
                "--login-url",
                f"http://127.0.0.1:{port}/login",
                "--username",
                "finance_ops",
                "--password",
                "ExpensePass2026!",
                "--list-path",
                "/expense/ledger.html",
                "--purpose",
                "企业报销单提交",
                "--out",
                str(out_json),
            ]
        )
        assert rc == 0
        loaded = TargetSystemProfile.model_validate_json(out_json.read_text(encoding="utf-8"))
        assert loaded.field_selectors["idempotency_key"] == "#ticket_no"
        assert loaded.field_selectors["vendor"] == "#vendor_name"
        assert loaded.field_selectors["amount"] == "#expense_amount"
        assert loaded.field_selectors["tax_id"] == "#cost_center"
        assert loaded.submit_button_selector == "#btn-submit-expense"
        assert "/expense/submit" in loaded.write_endpoint_paths
    finally:
        srv.should_exit = True
        th.join(timeout=5.0)
