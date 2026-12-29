"""Exercise permit revocation across the model and twin waits."""
from contextlib import asynccontextmanager
import asyncio
from types import SimpleNamespace

import pytest

from apps.ops_console.backend import api, execution_service as svc
from packages.openjiuwen_legacy_mcp import operation_store as store, ui_profile_adapter as ui
from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows
from test_web_transactions import site as site


@pytest.mark.parametrize("passes,changed", [(2, False), (3, False), (3, True)])
def test_web_repair_retires_prior_permit_before_first_handoff(site, monkeypatch, passes, changed):
    from packages.openjiuwen_legacy_mcp.errors import LocatorNotFoundError
    from packages.openjiuwen_legacy_mcp.tier2_multimodal import PlanPatch
    from packages.swarm_agents.runtime import guarded_adapter
    from packages.twin_sandbox.twin_runner import VerificationReport
    from test_skill_stage import seed, snapshot

    active = seed(api.SKILLS_ROOT, ui.build_profile_baseline_skill(site.profile))
    old = []
    checkpoints = []
    events = []
    writes = []

    def revoked(point):
        checkpoints.append(point)
        with pytest.raises(PermissionError):
            old[0]()

    async def capture(*args, **kw):
        revoked("capture")
        return SimpleNamespace(snapshot_id="local", som_marks=[], som_screenshot_b64="", content_sha256="test")

    async def propose(*args, **kw):
        revoked("model")
        return PlanPatch(patch_id="p", level="L1_locator", updated_selector="#new", model_name="test",
                         updated_action="confirm_dialog" if changed else "")

    async def verify(*args, **kw):
        revoked("twin")
        return VerificationReport(status="VERIFIED_READY_FOR_APPROVAL", passed_count=passes, total_count=3,
                                  outbound_prod_calls=0)

    async def read(*args, **kw):
        return EvidenceRows(writes, complete=True)

    @asynccontextmanager
    async def session(**kw):
        async def shot(**kwargs):
            return b"test"
        yield SimpleNamespace(on=lambda *_: None, url=site.profile.base_url, screenshot=shot,
                              viewport_size=None, wait_for_load_state=lambda *a, **k: shot())

    @guarded_adapter
    async def submit(self, run_id, skill, page, payload, **kw):
        if not skill.evolved_from:
            old.append(self.check_write)
            self.write_phase = "PRE_SUBMIT"
            raise LocatorNotFoundError("field drift", {"failed_step": 2})
        revoked("trial")
        self._begin_submit()
        writes.append(dict(payload, rowid=7, status="POSTED"))
        return dict(write_http=200, did_submit=True)

    async def visible(*args):
        return ""

    publish = api.EVENT_BUS.publish

    async def spy(name, data):
        events.append((name, data.get("role_status")))
        if data.get("event") == "capture_twin_snapshot_request":
            revoked("handoff")
        await publish(name, data)

    monkeypatch.setattr(api.EVENT_BUS, "publish", spy)
    monkeypatch.setattr(ui, "BrowserSessionManager", session)
    monkeypatch.setattr(ui, "query_profile_records_via_ui", read)
    monkeypatch.setattr(ui, "_read_profile_ledger", read)
    monkeypatch.setattr(ui, "visible_text", visible)
    monkeypatch.setattr(ui, "capture_live_twin_snapshot", capture)
    monkeypatch.setattr(ui, "Tier2MultimodalHealer", lambda: None)
    monkeypatch.setattr(ui, "ShadowTwinSandbox", lambda **kw: SimpleNamespace(
        run_offline_healing=propose, verify_patch_in_twin=verify))
    monkeypatch.setattr(ui.Tier1CompiledExecutor, "execute", submit)
    monkeypatch.setattr(svc, "execute_profile_order_with_twin", ui.execute_profile_order_with_twin)
    body = dict(payload={"total_cost": 120}, tax_id="T01")
    out = site.trigger(**body).json()
    accepted = passes == 3 and not changed
    assert checkpoints == ["handoff", "capture", "model", "twin"] + (["trial"] if accepted else [])
    assert ("twin_healed", "HEALED") in events if accepted else not any(
        name == "twin_healed" or status == "HEALED" for name, status in events)
    assert out["status"] == ("POSTED" if accepted else "REVIEW_REQUIRED")
    assert out["healed"] == accepted
    history = store.events(api.RUNTIME_DIR / "web_requests.db", store.web_key("qa-local", "T-001"))
    assert [e["action_id"] for e in history if e["phase"] == "REVOKED"] == [old[0].action_id]
    assert [e["action_id"] for e in history if e["phase"] == "SENDING"] == (
        [out["action_id"]] if accepted else [])
    if accepted:
        assert site.trigger(**body).json()["idempotent_replay"]
    assert snapshot(api.SKILLS_ROOT) == active
    assert len(writes) == int(accepted)


async def test_two_profiles_fix_only_the_failed_field_with_distinct_permits(site, monkeypatch):
    """The old review probe checked step 6, although its fault occurred at step 2."""
    from packages.openjiuwen_legacy_mcp.errors import LocatorNotFoundError
    from packages.openjiuwen_legacy_mcp.tier2_multimodal import PlanPatch
    from packages.swarm_agents.runtime import guarded_adapter
    from packages.twin_sandbox.twin_runner import VerificationReport
    from test_skill_stage import seed, snapshot

    names = ("qa-red", "qa-blue")
    profiles = {name: site.profile.model_copy(update={
        "profile_id": name, "base_url": f"https://{name}.invalid", "submit_button_selector": "#old",
    }) for name in names}
    for profile in profiles.values():
        seed(api.SKILLS_ROOT, ui.build_profile_baseline_skill(profile))
    active = snapshot(api.SKILLS_ROOT)
    proposals = []
    attempts = []
    together = asyncio.Event()

    async def shot(*args, **kwargs):
        return b"png"

    @asynccontextmanager
    async def browser(**kw):
        yield SimpleNamespace(on=lambda *_: None, url=kw["target_url_hint"], wait_for_load_state=shot,
                              screenshot=shot, viewport_size=None)

    async def read(*args, **kw):
        return EvidenceRows([], complete=True)

    async def visible(*args, **kw):
        return ""

    async def capture(*args, **kw):
        return SimpleNamespace(snapshot_id="local", som_marks=[], som_screenshot_b64="", content_sha256="test")

    async def propose(snap, base, **kw):
        proposals.append(base.skill_id)
        if len(proposals) == 2:
            together.set()
        await asyncio.wait_for(together.wait(), 10)
        return PlanPatch(patch_id="P", level="L1_locator", updated_selector="#new-" + base.skill_id,
                         prompt_tokens=3, completion_tokens=2, model_name="offline")

    async def verify(*args):
        return VerificationReport(status="VERIFIED_READY_FOR_APPROVAL", passed_count=3,
                                  total_count=3, outbound_prod_calls=0)

    @guarded_adapter
    async def run(self, run_id, skill, page, payload, **kw):
        if not skill.evolved_from:
            self.write_phase = "PRE_SUBMIT"
            raise LocatorNotFoundError("field drift", {"failed_step": 2})
        self._begin_submit()
        attempts.append((skill.skill_id, run_id, self.check_write.action_id, skill.steps[1].selector,
                         skill.steps[-1].selector, page.url))
        return dict(write_http=200, did_submit=True)

    monkeypatch.setattr(svc, "_resolve_profile_sync", profiles.__getitem__)
    monkeypatch.setattr(ui, "BrowserSessionManager", browser)
    monkeypatch.setattr(ui, "query_profile_records_via_ui", read)
    monkeypatch.setattr(ui, "_read_profile_ledger", read)
    monkeypatch.setattr(ui, "visible_text", visible)
    monkeypatch.setattr(ui, "capture_live_twin_snapshot", capture)
    monkeypatch.setattr(ui, "Tier2MultimodalHealer", lambda: None)
    monkeypatch.setattr(ui, "ShadowTwinSandbox", lambda **kw: SimpleNamespace(
        run_offline_healing=propose, verify_patch_in_twin=verify))
    monkeypatch.setattr(ui.Tier1CompiledExecutor, "execute", run)
    monkeypatch.setattr(svc, "execute_profile_order_with_twin", ui.execute_profile_order_with_twin)
    results = await asyncio.gather(*(svc._execute_heterogeneous_profile(api.MCPTriggerRequest(
        profile_id=p, idempotency_key="0001", vendor="Lab", tax_id="T01", payload={"total_cost": 120},
    )) for p in names))
    assert all(r["status"] == "UNVERIFIED" for r in results)
    assert sorted(proposals) == sorted(names)
    assert len({a[1] for a in attempts}) == len({a[2] for a in attempts}) == len(attempts) == 2
    assert sorted(a[0] for a in attempts) == sorted(names)
    for name, run_id, action_id, field, submit, url in attempts:
        assert field == "#new-" + name and submit == "#old" and url == f"https://{name}.invalid/form"
        row = store.inspect_operation(api.RUNTIME_DIR / "web_requests.db", store.web_key(name, "0001"))
        assert row["state"] == "UNVERIFIED" and row["action_id"] == action_id and row["root_run_id"] == run_id
    assert snapshot(api.SKILLS_ROOT) == active
    assert len(list((api.RUNTIME_DIR / "skill_stage").glob("*/outcome.json"))) == 2
