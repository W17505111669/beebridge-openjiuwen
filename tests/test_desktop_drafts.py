"""Draft editing is independent of submission eligibility, including pre-split history."""
import pytest
from test_desktop_hold import agent as agent
from packages.openjiuwen_legacy_mcp import desktop_draft, desktop_session, operation_store
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused
from packages.swarm_agents.runtime import Run, WriteGate


def test_only_explicit_drafts_skip_submission_planning():
    flags = dict(goal="",auto_save=False,receipt=False,approval=False,workflow=False)
    assert desktop_draft.requested(**flags)
    for k,v in dict(goal="Save",auto_save=True,receipt=True,approval=True,workflow=True).items():
        assert not desktop_draft.requested(**(flags | {k:v}))


@pytest.mark.asyncio
async def test_old_in_flight_and_same_key_allow_new_drafts_but_not_duplicate_submission(agent):
    agent.standalone_steps=True
    db=agent.audit_ledger.ledger_path.parent/"web_requests.db"
    submit=("local","desktop:demo","EXECUTE","123")
    desktop_session.bind(db,submit,"adapter:test","run-old")
    old=Run(db,"run-old")
    assert old.claim(submit,"CREATE","original") is None
    old.current.authorize("bound",old.deadline)
    WriteGate(old.current,lambda:None)()
    old.finish(dict(status="UNVERIFIED"))
    unchanged=operation_store.inspect_operation(db,submit)
    for ref,value in (("114","A"),("114","B"),("123","C"),("123","C")):
        args=dict(title_regex="Demo",profile_id="demo",params={"business_ref":ref,"Vendor":value})
        before=agent.backend.vendor
        assert (await agent.auto_run(**args,dry_run_dialog_cancel=True)).status=="DRY_RUN"
        assert agent.backend.vendor==before
        row=await agent.auto_run(**args)
        assert row.status=="FILLED_ONLY" and row.readback_verified=={"Vendor":True}
        assert not row.save_attempted and not row.button_clicked and agent.backend.vendor==value
    assert not agent.backend.saved and operation_store.inspect_operation(db,submit)==unchanged
    with pytest.raises(WindowRefused):
        desktop_session.bind(db,(*submit[:3],"114"),"adapter:test","new",ledger=agent.audit_ledger)
    assert Run(db,"dup").claim(submit,"CREATE","original")["idempotent_replay"]


@pytest.mark.asyncio
async def test_high_risk_malformed_draft_never_partially_fills(agent):
    agent.standalone_steps = True
    result = await agent.auto_run(title_regex="Demo", profile_id="demo",
                                  params={"Vendor": "updated", "金额": "60000", "bad": "x\0y"})
    assert result.status == "INPUT_UNVERIFIED"
    assert not result.save_attempted and not agent.backend.saved
    assert agent.backend.vendor == "old"


@pytest.mark.asyncio
async def test_missing_and_malformed_fields_are_local_to_each_input(agent):
    agent.standalone_steps=True
    result=await agent.auto_run(title_regex="Demo",profile_id="demo",
        params={"Vendor":"updated","金额":"125","bad":"x\0y"})
    assert result.status=="INPUT_UNVERIFIED" and agent.backend.vendor=="updated"
    assert result.readback_verified=={"Vendor":True,"金额":False,"bad":False}
    assert not result.save_attempted and not agent.backend.saved
    assert set(result.suggestions)=={"金额","bad"}


@pytest.mark.asyncio
async def test_draft_rechecks_after_unavailable_advisor(agent):
    from packages.swarm_agents.desktop_team import DesktopTeam
    agent.standalone_steps=True
    agent.team=DesktopTeam(None)
    result=await agent.auto_run(title_regex="Demo",profile_id="demo",params={"Vendor":"update"})
    assert result.status=="FILLED_ONLY" and not agent.backend.saved
    assert any(e.get("step")=="draft_advice" for e in result.step_timeline)
