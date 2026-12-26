"""Module 4 真实集成测试：openjiuwen 原生 Rail/Checkpointer/EvolutionStore + WorkSwarm TeamSpec/SwarmFlow + 官方 mcp SDK。"""
from __future__ import annotations

import os
import shutil
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Generator, List

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session
from openjiuwen.agent_evolving.checkpointing.evolution_store import EvolutionStore
from openjiuwen.core.graph.pregel.base import GraphInterrupt
from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.session.checkpointer.checkpointer import CheckpointerConfig
from openjiuwen.core.session.checkpointer.persistence import PersistenceCheckpointer
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.skills.skill_use_rail import SkillUseRail

from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger, BeeBridgeMemoryProvider, ExternalMemoryStore
from packages.openjiuwen_legacy_mcp.dolibarr_adapter import (
    DOLIBARR_ERP_URL,
    ERP_DB_NAME,
    TREASURY_DB_NAME,
    delete_dolibarr_test_records,
    ensure_legacy_stack_ready,
    query_dolibarr_records,
)
from packages.openjiuwen_legacy_mcp.jit_compiler import WorkSwarmSkillEvolver
from packages.openjiuwen_legacy_mcp.mcp_server import BeeBridgeMCPGateway, create_official_mcp_server
from packages.openjiuwen_legacy_mcp.rail import BeeBridgeLegacyMCPRail, build_beebridge_rail_stack
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer, RedisKVStore
from packages.openjiuwen_legacy_mcp.schemas import CompiledSkillSpec, SOPStep
from packages.swarm_agents.swarmflow_entry import (
    BeeBridgeSwarmOrchestrator,
    build_beebridge_team_spec,
    build_swarmflow_infra,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS_ROOT = REPO_ROOT / "packages" / "swarm_agents" / "skills"


@pytest.fixture(scope="module")
def m4_live_stack() -> Generator[List[str], None, None]:
    proc = ensure_legacy_stack_ready()
    tracked_keys: List[str] = []
    try:
        yield tracked_keys
    finally:
        delete_dolibarr_test_records(tracked_keys, ERP_DB_NAME)
        delete_dolibarr_test_records(tracked_keys, TREASURY_DB_NAME)
        if proc is not None:
            proc.terminate()


@pytest.mark.asyncio
async def test_openjiuwen_redis_kvstore_and_checkpointer_factory(m4_live_stack: List[str], tmp_path: Path) -> None:
    redis_url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    ns = f"beebridge:m4cp:{uuid.uuid4().hex[:6]}"

    cp = await CheckpointerFactory.create(
        CheckpointerConfig(type="redis", conf={"redis_url": redis_url, "namespace": ns})
    )
    assert isinstance(cp, PersistenceCheckpointer)

    kv = RedisKVStore(redis_url=redis_url, namespace=ns)
    try:
        await kv.set("str_k", "hello_beebridge")
        await kv.set("bin_k", b"\x89PNG\r\n\x1a\n_binary")
        assert await kv.get("str_k") == "hello_beebridge"
        assert await kv.get("bin_k") == b"\x89PNG\r\n\x1a\n_binary"
        assert await kv.exclusive_set("lock_k", "owner_1", expiry=20) is True
        assert await kv.exclusive_set("lock_k", "owner_2", expiry=20) is False

        pipe = kv.pipeline()
        await pipe.set("p_a", "val_a")
        await pipe.set("p_b", b"\x01\x02")
        await pipe.execute()

        pipe2 = kv.pipeline()
        await pipe2.get("p_a")
        await pipe2.get("p_b")
        await pipe2.exists("p_a")
        assert await pipe2.execute() == ["val_a", b"\x01\x02", True]

        pref = await kv.get_by_prefix("p_")
        assert set(pref.keys()) == {"p_a", "p_b"}
    finally:
        await kv.delete_by_prefix("")
        await kv.aclose()

    # 验证 Redis PersistentInterruptCheckpointer + openjiuwen GraphInterrupt + InteractiveInput
    cp1 = PersistentInterruptCheckpointer(tmp_path / "m4_interrupts.json", redis_url=redis_url, redis_prefix=f"{ns}:int:")
    rec = await cp1.asuspend(
        run_id="m4_run_int",
        idempotency_key="M4-INT-001",
        tool_name="erp.create_voucher",
        reason="amount >= 50000",
        risk_level="high",
        step_index=11,
        payload={"amount": 68500.0},
        twin_diff=["+ Step 1: confirm compliance modal"],
    )
    gi = cp1.to_graph_interrupt(rec)
    assert isinstance(gi, GraphInterrupt)
    del cp1

    cp2 = PersistentInterruptCheckpointer(tmp_path / "m4_interrupts.json", redis_url=redis_url, redis_prefix=f"{ns}:int:")
    restored = await cp2.aget(rec.interrupt_id)
    assert restored.status == "PENDING" and restored.idempotency_key == "M4-INT-001"
    resumed = await cp2.aresume_from_interrupt(rec.interrupt_id, "APPROVE", "m4_ops_director")
    assert resumed.status == "APPROVED" and "m4_ops_director_sha256_" in resumed.approver_signature
    interactive_inp = cp2.build_interactive_resume_input(resumed)
    assert rec.interrupt_id in interactive_inp.interrupt_answers


@pytest.mark.asyncio
async def test_openjiuwen_three_rails_lifecycle_quarantine_and_interrupt(m4_live_stack: List[str], tmp_path: Path) -> None:
    redis_url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    mem_store = ExternalMemoryStore(fail_threshold=2, store_path=tmp_path / "mem.json")
    ledger = AuditLedger(tmp_path / "ledger.json")
    cp = PersistentInterruptCheckpointer(tmp_path / "rail_int.json", redis_url=redis_url, redis_prefix=f"beebridge:m4rail:{uuid.uuid4().hex[:5]}:")

    stack = build_beebridge_rail_stack(
        SKILLS_ROOT,
        checkpointer=cp,
        memory_store=mem_store,
        audit_ledger=ledger,
    )
    legacy_rail: BeeBridgeLegacyMCPRail = stack["legacy_mcp_rail"]
    skill_rail: SkillUseRail = stack["skill_use_rail"]
    ext_mem_rail = stack["external_memory_rail"]

    loaded_skills = await skill_rail.load_skills_from_dir(str(SKILLS_ROOT))
    assert any(s.name == "dolibarr-erp-sync" for s in loaded_skills)
    provider = getattr(ext_mem_rail, "_provider", None) or getattr(ext_mem_rail, "provider", None)
    assert isinstance(provider, BeeBridgeMemoryProvider)

    @dataclass
    class _DummyAgent:
        name: str = "beebridge-test-agent"

    legacy_rail.init(_DummyAgent())

    # 1. Policy deny -> PermissionError
    ctx_deny = AgentCallbackContext(agent=_DummyAgent(), inputs={"tool_name": "erp.drop_ledger", "arguments": {"amount": 100}})
    with pytest.raises(PermissionError):
        await legacy_rail.before_tool_call(ctx_deny)

    # 2. Policy ask (68500 >= 50000) -> GraphInterrupt + Redis suspend
    ctx_ask = AgentCallbackContext(
        agent=_DummyAgent(),
        inputs={"tool_name": "erp.create_voucher", "arguments": {"idempotency_key": "RAIL-ASK-1", "amount": 68500.0}},
    )
    with pytest.raises(GraphInterrupt):
        await legacy_rail.before_tool_call(ctx_ask)
    int_id = ctx_ask.extra["suspended_interrupt_id"]
    await cp.aresume_from_interrupt(int_id, "APPROVE", "cfo_lead")

    # 3. 审批放行后重试 -> 写入 AuditLedger SHA-256 账本
    ctx_ok = AgentCallbackContext(
        agent=_DummyAgent(),
        inputs={
            "tool_name": "erp.create_voucher",
            "arguments": {"idempotency_key": "RAIL-ASK-1", "amount": 68500.0, "approved_interrupt_id": int_id},
        },
    )
    await legacy_rail.before_tool_call(ctx_ok)
    await legacy_rail.after_tool_call(ctx_ok)
    assert ledger.verify_audit_chain() and len(ledger.list_bundles()) == 1

    # 4. 连续 2 次工具异常 -> ExternalMemoryStore 自动隔离脏经验且 prefetch 屏蔽
    mem_store.record_outcome("good:sig:f05", "dolibarr-erp-sync", "F05", success=True)
    for _ in range(2):
        ctx_err = AgentCallbackContext(
            agent=_DummyAgent(),
            inputs={
                "tool_name": "erp.create_voucher",
                "arguments": {"experience_signature": "bad:sig:f07", "fault_code": "F07"},
            },
            exception=RuntimeError("draft misclick"),
        )
        await legacy_rail.on_tool_exception(ctx_err)
    assert not mem_store.is_usable("bad:sig:f07")
    prefetched = await provider.prefetch("dolibarr-erp-sync")
    assert "good:sig:f05" in prefetched and "bad:sig:f07" not in prefetched
    legacy_rail.uninit(_DummyAgent())


@pytest.mark.asyncio
async def test_openjiuwen_evolution_store_skill_zip_and_workswarm_slash(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    shutil.copytree(SKILLS_ROOT / "dolibarr-erp-sync", skills_dir / "dolibarr-erp-sync")
    evolver = WorkSwarmSkillEvolver(skills_dir)

    evolved = CompiledSkillSpec(
        skill_id="dolibarr-erp-sync",
        version="1.2.0",
        target_url=f"{DOLIBARR_ERP_URL}/societe/card.php?leftmenu=thirdparties&action=create",
        evolved_from="1.1.0",
        steps=[SOPStep(step_id=1, intent="submit_thirdparty", action="click", selector="input[name='save']")],
    )
    meta = await evolver.apublish_evolved_skill(
        evolved,
        diff_lines=["+ Step 1 [L2_healed]: dismiss compliance modal", "~ Step 7 [L1_healed]: input[name='save']"],
        reconciliation_rate=1.0,
        fault_context="F05+F07",
    )
    assert Path(meta["package_zip"]).exists() and meta["package_bytes"] > 100

    evo_store = EvolutionStore(str(skills_dir))
    evo_log = await evo_store.load_full_evolution_log("dolibarr-erp-sync")
    assert len(evo_log.entries) >= 1 and evo_log.entries[-1].id == meta["evolution_record_id"]

    # 安装验证 .skill.zip 分发包
    reinstall_store = EvolutionStore(str(tmp_path / "reinstalled_skills"))
    installed_path = await reinstall_store.install_skill_package(
        Path(meta["package_zip"]).read_bytes(),
        skill_name="dolibarr-erp-sync",
    )
    assert installed_path is not None and (installed_path / "SKILL.md").exists()

    slash_res = await evolver.run_workswarm_slash_command("/evolve_list dolibarr-erp-sync", session_id="m4_slash_test")
    print("\n[WORKSWARM /evolve_list dolibarr-erp-sync]", slash_res)
    assert slash_res is not None
    assert slash_res.get("result_type") == "answer"
    assert "dolibarr-erp-sync" in slash_res.get("output", "")
    assert "Instructions" in slash_res.get("output", "")


@pytest.mark.asyncio
async def test_workswarm_six_role_teamspec_messager_and_real_dolibarr_orchestration(
    m4_live_stack: List[str],
    tmp_path: Path,
) -> None:
    team_spec, members = build_beebridge_team_spec(budget_tokens=40000)
    infra = build_swarmflow_infra(budget_tokens=40000)
    assert team_spec.team_name == "beebridge-v4-swarm"
    assert set(members.keys()) == {"leader", "scout", "weaver", "runner", "guardian", "auditor"}
    assert infra.budget.total == 40000

    # 测试无真实审批时被 Guardian 挂起
    orch = BeeBridgeSwarmOrchestrator(
        runtime_dir=tmp_path / "swarm_rt",
        skills_root=SKILLS_ROOT,
        budget_tokens=40000,
    )
    orch.checkpointer.redis_prefix = f"beebridge:m4sw:{uuid.uuid4().hex[:5]}:"
    key_hi = f"M4-SW-HI-{uuid.uuid4().hex[:5]}"
    pend = await orch.execute_order({"idempotency_key": key_hi, "vendor": f"SwarmHi_{key_hi}", "amount": 68500.0, "tax_id": "TAXSW"})
    assert pend["status"] == "PENDING_APPROVAL"

    # 正常单据经 6 角色协同直通 Dolibarr ERP + Treasury + MariaDB 三方 100% 对账
    key_ok = f"M4-SW-OK-{uuid.uuid4().hex[:5]}"
    m4_live_stack.append(key_ok)
    res = await orch.execute_order({"idempotency_key": key_ok, "vendor": f"SwarmOk_{key_ok}", "amount": 16800.0, "tax_id": "TAXOK"})
    print("\n" + res["run_tree"])
    assert res["status"] == "POSTED"
    assert res["token_used"] == 0
    assert res["reconciliation_rate"] == 1.0
    assert res["messager_events"] >= 2
    assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=key_ok)) == 1
    assert len(query_dolibarr_records(TREASURY_DB_NAME, idempotency_key=key_ok)) == 1


@pytest.mark.asyncio
async def test_official_mcp_sdk_inmemory_and_stdio_transports_against_dolibarr(
    m4_live_stack: List[str],
    tmp_path: Path,
) -> None:
    gw = BeeBridgeMCPGateway(runtime_dir=tmp_path / "mcp_rt", skills_root=SKILLS_ROOT)
    gw.checkpointer.redis_prefix = f"beebridge:m4mcp:{uuid.uuid4().hex[:5]}:"
    server = create_official_mcp_server(gw)
    key_ok = f"M4-MCP-{uuid.uuid4().hex[:5]}"
    key_hi = f"M4-MCPHI-{uuid.uuid4().hex[:5]}"
    m4_live_stack.extend([key_ok, key_hi])

    # 1. 官方 MCP 内存双向会话（验证工具目录、资源、Dolibarr 创建->对账->作废、以及大额 Redis 审批恢复）
    async with create_connected_server_and_client_session(server) as session:
        tools_res = await session.list_tools()
        tool_names = {t.name for t in tools_res.tools}
        assert {"erp.create_voucher", "erp.void_voucher", "finance.reconcile_ledger"}.issubset(tool_names)

        res_list = await session.list_resources()
        assert len(res_list.resources) >= 2

        import json as _json
        create_r = await session.call_tool(
            "erp.create_voucher",
            {"idempotency_key": key_ok, "vendor": f"MCPCorp_{key_ok}", "amount": 14500.0, "tax_id": "TAXMCP1"},
        )
        assert not create_r.isError
        create_payload = _json.loads(create_r.content[0].text)
        assert create_payload["status"] == "POSTED"
        assert create_payload.get("swarm_run_tree")
        assert create_payload.get("role_handoffs_count", 0) >= 3
        assert create_payload.get("budget_remaining", 0) > 0
        assert create_payload.get("messager_events", 0) >= 2
        assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=key_ok)) == 1

        recon_r = await session.call_tool(
            "finance.reconcile_ledger",
            {"idempotency_key": key_ok, "vendor": f"MCPCorp_{key_ok}", "expected_amount": 14500.0, "tax_id": "TAXMCP1"},
        )
        assert not recon_r.isError and "RECONCILED" in recon_r.content[0].text

        # A key-only MCP call cannot authorize a void. Controlled positive action is exercised in Stage 4.
        before_void = [query_dolibarr_records(db, key_ok) for db in (ERP_DB_NAME, TREASURY_DB_NAME)]
        assert all(len(rows) == 1 and rows[0]["status"] == "POSTED" for rows in before_void)
        void_r = await session.call_tool("erp.void_voucher", {"idempotency_key": key_ok, "reason": "M4 MCP void test"})
        assert not void_r.isError and _json.loads(void_r.content[0].text)["status"] == "REVIEW_REQUIRED"
        assert [query_dolibarr_records(db, key_ok) for db in (ERP_DB_NAME, TREASURY_DB_NAME)] == before_void

        # 高额挂起 -> Redis 审批恢复
        pend_r = await session.call_tool(
            "erp.create_voucher",
            {"idempotency_key": key_hi, "vendor": f"MCPHi_{key_hi}", "amount": 75000.0, "tax_id": "TAXMCPHI"},
        )
        assert "PENDING_APPROVAL" in pend_r.content[0].text
        import json as _json
        int_id = _json.loads(pend_r.content[0].text)["interrupt_id"]
        await gw.checkpointer.aresume_from_interrupt(int_id, "APPROVE", "mcp_approver")

        resumed_r = await session.call_tool(
            "erp.create_voucher",
            {
                "idempotency_key": key_hi,
                "vendor": f"MCPHi_{key_hi}",
                "amount": 75000.0,
                "tax_id": "TAXMCPHI",
                "approved_interrupt_id": int_id,
            },
        )
        assert "POSTED" in resumed_r.content[0].text
        assert len(query_dolibarr_records(ERP_DB_NAME, idempotency_key=key_hi)) == 1

    # 2. 官方 MCP stdio 独立子进程传输协议真实握手测试
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "packages.openjiuwen_legacy_mcp.mcp_server", "--transport", "stdio"],
        cwd=str(REPO_ROOT),
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as stdio_session:
            await stdio_session.initialize()
            listed = await stdio_session.list_tools()
            assert {"erp.create_voucher", "erp.void_voucher", "finance.reconcile_ledger"}.issubset(
                {t.name for t in listed.tools}
            )
