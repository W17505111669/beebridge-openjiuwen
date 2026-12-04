"""任务 3 端到端实测：基于 TargetSystemProfile 零核心改码适配第二真实异构系统 Legacy Expense Portal (SSR HTML + SQLite)。"""
from __future__ import annotations

import os
import shutil
import socket
import threading
import time
import uuid
from pathlib import Path
from typing import Iterator

import pytest
import uvicorn

from apps.chaos_proxy.fault_catalog import FaultId
from apps.legacy_expense_portal.server import create_expense_portal_app, query_expense_records
from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
from packages.openjiuwen_legacy_mcp.ui_profile_adapter import (
    build_profile_baseline_skill,
    execute_profile_order_with_twin,
    query_profile_records_via_ui,
    void_profile_record_via_ui,
)
from packages.twin_sandbox.profiles import load_target_profile

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS_ROOT = REPO_ROOT / "packages" / "swarm_agents" / "skills"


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


@pytest.mark.asyncio
async def test_heterogeneous_expense_portal_zero_code_change_twin_heal_and_ui_void(
    live_expense_portal: tuple[str, Path],
    tmp_path: Path,
) -> None:
    base_url, db_file = live_expense_portal
    profile = load_target_profile("legacy-expense-portal")
    assert profile.profile_id == "legacy-expense-portal"
    assert profile.entry_path == "/expense/submit.html"

    vault = CredentialVault(master_key="test_heterogeneous_vault_key_2026")
    pwd_handle = vault.put_secret("expense_portal_pwd", "ExpensePass2026!")
    skills_dir = tmp_path / "skills"
    shutil.copytree(SKILLS_ROOT, skills_dir)

    baseline_skill = build_profile_baseline_skill(profile, base_url=base_url, version="1.0.0")

    # 1. Clean Order -> Tier-1 0-Token 执行 + UI 台账对账 100% + SQLite Oracle 核验
    k1 = f"EXP-CLEAN-{uuid.uuid4().hex[:6].upper()}"
    p1 = {"idempotency_key": k1, "vendor": "阿里云报销-1", "amount": 3200.5, "tax_id": "RD-CC-01"}
    r1 = await execute_profile_order_with_twin(
        profile,
        p1,
        vault=vault,
        secret_handle=pwd_handle,
        skills_root=skills_dir,
        skill=baseline_skill,
        base_url=base_url,
        chaos_faults=[],
    )
    assert r1["status"] == "POSTED"
    assert r1["healed"] is False
    assert r1["token_used"] == 0
    assert r1["reconciliation_rate"] == 1.0
    sql_r1 = query_expense_records(ticket_no=k1, db_path=db_file)
    assert len(sql_r1) == 1 and sql_r1[0]["status"] == "POSTED"
    assert abs(float(sql_r1[0]["expense_amount"]) - 3200.5) < 1e-4

    # 2. Chaos Order (F02+F05+F08) -> Tier-1 熔断 -> 断网影子孪生 VLM 自愈 -> JIT 编译 -> 放行入账
    k2 = f"EXP-CHAOS-{uuid.uuid4().hex[:6].upper()}"
    p2 = {"idempotency_key": k2, "vendor": "腾讯云报销-2", "amount": 8640.0, "tax_id": "OPS-CC-02"}
    r2 = await execute_profile_order_with_twin(
        profile,
        p2,
        vault=vault,
        secret_handle=pwd_handle,
        skills_root=skills_dir,
        skill=baseline_skill,
        base_url=base_url,
        chaos_faults=[FaultId.F02, FaultId.F05, FaultId.F08],
    )
    assert r2["status"] == "POSTED"
    assert r2["healed"] is True
    assert r2["twin_passed"] == "3/3"
    assert r2["outbound_prod_calls"] == 0
    assert r2["reconciliation_rate"] == 1.0
    assert "ExpensePass2026!" not in str(r2["heal_meta"]["sanitized_html"])
    evolved_skill = r2["skill"]
    assert evolved_skill.version != baseline_skill.version
    sql_r2 = query_expense_records(ticket_no=k2, db_path=db_file)
    assert len(sql_r2) == 1 and sql_r2[0]["status"] == "POSTED"

    # 3. 复用回编译后的 evolved_skill 在相同 F02+F05+F08 混沌下直通 Tier-1 0-Token！
    k3 = f"EXP-REPLAY-{uuid.uuid4().hex[:6].upper()}"
    p3 = {"idempotency_key": k3, "vendor": "华为云报销-3", "amount": 4999.0, "tax_id": "FIN-CC-03"}
    r3 = await execute_profile_order_with_twin(
        profile,
        p3,
        vault=vault,
        secret_handle=pwd_handle,
        skills_root=skills_dir,
        skill=evolved_skill,
        base_url=base_url,
        chaos_faults=[FaultId.F02, FaultId.F05, FaultId.F08],
    )
    assert r3["status"] == "POSTED"
    assert r3["healed"] is False
    assert r3["token_used"] == 0
    assert r3["reconciliation_rate"] == 1.0
    sql_r3 = query_expense_records(ticket_no=k3, db_path=db_file)
    assert len(sql_r3) == 1 and sql_r3[0]["status"] == "POSTED"

    # 4. 纯 UI 作废（0 SQL） -> UI 台账 + SQLite Oracle 均核验为 VOIDED
    void_res = await void_profile_record_via_ui(
        profile,
        base_url,
        k2,
        vault,
        pwd_handle,
        detail_url=r2["detail_url"],
    )
    assert void_res["status"] == "VOIDED" and void_res["mode"] == "ui_playwright"
    ui_rows_k2 = await query_profile_records_via_ui(profile, base_url, k2, vault, pwd_handle)
    assert len(ui_rows_k2) == 1 and ui_rows_k2[0]["status"] == "VOIDED"
    assert query_expense_records(ticket_no=k2, db_path=db_file)[0]["status"] == "VOIDED"
