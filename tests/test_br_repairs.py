"""Exercise the failing step, token and event boundaries from the B review."""
import json
from types import SimpleNamespace

import pytest
import httpx

from packages.openjiuwen_legacy_mcp.tier2_multimodal import Tier2MultimodalHealer
from packages.twin_sandbox.twin_runner import VerificationReport
from test_compensation_proof import books as books, ENTRIES, ORDER, swarm, wf, workflow
from test_skill_stage import seed, simulate


@pytest.mark.parametrize("entry", ENTRIES)
async def test_first_step_drift_leaves_submit_alone(books, entry, monkeypatch):
    app = workflow(books, entry)
    engine = getattr(app, "engine", app)
    base = engine.load_active_skill()
    seed(engine.skills_root, base)
    target = wf.Tier1CompiledExecutor.execute
    simulate(monkeypatch, "accepted", target)
    candidates = []

    async def drift(self, run, skill, *args, **kwargs):
        self.write_phase = "PRE_SUBMIT"
        if not skill.evolved_from:
            raise wf.LocatorNotFoundError("expand", {"failed_step": 1})
        candidates.append(skill)
        return await target(self, run, skill, *args, **kwargs)

    drift.supports_write_gate = True
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", drift)
    out = await app.execute_order(ORDER, sync_treasury=False)
    assert len(candidates) == 1 and candidates[0].steps[0].selector == "#submit-PRIVATE"
    assert candidates[0].steps[1:] == base.steps[1:]
    assert out["status"] == "POSTED" and len(books.attempts) == 1


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("mode", ["outbound", "plan"])
async def test_unverified_twin_never_signals_healed(books, entry, monkeypatch, mode):
    app = workflow(books, entry)
    engine = getattr(app, "engine", app)
    seed(engine.skills_root, engine.load_active_skill())
    simulate(monkeypatch, mode, wf.Tier1CompiledExecutor.execute)
    events = []

    async def capture(name, data):
        events.append((name, data.get("role_status")))

    result = await app.execute_order(ORDER, sync_treasury=False, hooks=wf.WorkflowHooks(publish_event=capture))
    assert not result["healed"]
    assert result["twin_state"] == "FAILED" and not books.attempts
    assert ("twin_failed", "FAILED") in events
    assert all(name != "twin_healed" and status != "HEALED" for name, status in events)


@pytest.mark.parametrize("budget, count, spent", [(4, 1, 5), (11, 2, 10)])
async def test_charge_malformed_reply_before_retry(books, monkeypatch, budget, count, spent):
    app = swarm.BeeBridgeSwarmOrchestrator(**books.config, db_oracle_mode=False, budget_tokens=budget)
    seed(app.skills_root, app.engine.load_active_skill())
    trace = simulate(monkeypatch, "retry", wf.Tier1CompiledExecutor.execute)
    healer = Tier2MultimodalHealer()
    calls = []

    async def transport(*args, **kwargs):
        calls.append(app.infra.budget.spent)
        body = "invalid" if len(calls) == 1 else json.dumps(
            dict(patch_id="P", level="L1_locator", updated_selector="#correct"))
        return dict(text=body, prompt_tokens=3, completion_tokens=2, latency_ms=1, model_name="synthetic")

    async def propose(snap, skill, **kwargs):
        return await healer.heal_in_twin(sanitized_html="<form></form>", failed_step=skill.steps[1])

    async def verify(*args):
        return VerificationReport(status="VERIFIED_READY_FOR_APPROVAL", passed_count=3,
                                  total_count=3, outbound_prod_calls=0)

    monkeypatch.setattr(healer, "call_live_llm_or_vlm", transport)
    monkeypatch.setattr(swarm, "ShadowTwinSandbox", lambda **kw: SimpleNamespace(
        run_offline_healing=propose, verify_patch_in_twin=verify))
    out = await app.execute_order(ORDER, sync_treasury=False)
    assert calls == [0, 5][:count]
    assert out["budget_spent"] == spent and out["audit_status"] == "SEALED"
    if budget == 4:
        assert not trace.trials and not books.attempts and out["status"] == "BUDGET_EXHAUSTED"
    else:
        assert len(trace.trials) == len(books.attempts) == 1 and out["status"] == "POSTED"

@pytest.mark.parametrize("status", [503, 429, 200])
async def test_transport_retry_uses_the_same_budget(books, monkeypatch, status):
    app = swarm.BeeBridgeSwarmOrchestrator(**books.config, db_oracle_mode=False, budget_tokens=4)
    seed(app.skills_root, app.engine.load_active_skill())
    trace = simulate(monkeypatch, "retry", wf.Tier1CompiledExecutor.execute)
    healer = Tier2MultimodalHealer(llm_base_url="https://model.invalid", llm_api_key="synthetic")
    calls = []

    async def reply(self, url, **kw):
        calls.append(app.infra.budget.spent)
        data = dict(usage=dict(prompt_tokens=3, completion_tokens=2), choices=[dict(message=dict(content="invalid"))])
        return httpx.Response(status if len(calls) == 1 else 200, json=data, request=httpx.Request("POST", url))

    async def propose(snap, skill, **kw):
        return await healer.heal_in_twin(sanitized_html="<form></form>", failed_step=skill.steps[1])

    monkeypatch.setattr(httpx.AsyncClient, "post", reply)
    monkeypatch.setattr(swarm, "ShadowTwinSandbox", lambda **kw: SimpleNamespace(run_offline_healing=propose))
    out = await app.execute_order(ORDER, sync_treasury=False)
    assert calls == [0] and out["budget_spent"] == 5 and out["status"] == "BUDGET_EXHAUSTED"
    assert out["audit_status"] == "SEALED" and not books.attempts and not trace.trials


@pytest.mark.parametrize("failed_step", [2, 11])
async def test_drift_contract_submission_is_not_a_repairable_step(books, monkeypatch, failed_step):
    from test_swarmflow_six_roles import assert_healed_chain
    app = workflow(books, swarm.BeeBridgeSwarmOrchestrator)
    seed(app.skills_root, app.engine.load_active_skill())
    target = wf.Tier1CompiledExecutor.execute
    trace = simulate(monkeypatch, "accepted", target)

    async def on_failure(self, run, skill, page, *args, **kwargs):
        if not skill.evolved_from and page.target == books.config["erp_url"]:
            self.write_phase = "PRE_SUBMIT"
            raise wf.LocatorNotFoundError("drift", {"failed_step": failed_step})
        return await target(self, run, skill, page, *args, **kwargs)

    on_failure.supports_write_gate = True
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", on_failure)
    out = await app.execute_order(ORDER)
    if failed_step == 11:
        assert not books.attempts and not trace.repairs and not out["healed"]
        assert out["status"] in {"REVIEW_REQUIRED", "UNVERIFIED"}
    else:
        assert_healed_chain(out)
        assert books.attempts == [books.config["erp_url"], books.config["treasury_url"]]
        assert all(len(rows) == 1 for rows in books.rows.values())
    assert app.infra.concurrency_governor.snapshot().active_workflows == 0
