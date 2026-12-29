"""The model sees only verified progress. Tool batches are all validated before the first read."""
import json
import httpx
import pytest

from packages.swarm_agents.desktop_team import DesktopTeam
from packages.swarm_agents.desktop_briefs import ROLES, observation_for
from packages.openjiuwen_legacy_mcp.desktop_help import readback_evidence

TARGET=("https://api.deepseek.com/chat/completions","deepseek-flash","")


def response(message):
    return httpx.Response(200,json={"choices":[{"message":message}],"usage":{"total_tokens":37}})


def decision(action,key):
    return response(dict(content=json.dumps(dict(problem="现场复查",evidence=[key],
        proposed_action=action,next_agent="runner",requires_approval=False,memory_ref=None))))


def functions(*names):
    return response(dict(tool_calls=[dict(type="function",id=f"c{i}",function=dict(name=n,arguments="{}"))
                                     for i,n in enumerate(names)]))


@pytest.mark.asyncio
async def test_two_tools_one_response_preserves_ids_and_counts_once():
    packets=[]
    def handle(req):
        packets.append(json.loads(req.content))
        if len(packets)==1:
            return functions("read_task","read_software")
        return decision("structure","read_task")
    team=DesktopTeam(TARGET,transport=httpx.MockTransport(handle))
    team.facts=dict(mode="fill",requested=3,preflight=True)
    assert await team.decide("leader")=="structure"
    messages=packets[1]["messages"][2:]
    assert [m["role"] for m in messages]==["assistant","tool","tool"]
    assert [c["id"] for c in messages[0]["tool_calls"]]==["c0","c1"]
    assert [m["tool_call_id"] for m in messages[1:]]==["c0","c1"]
    assert [json.loads(m["content"])["document"] for m in messages[1:]]==["shared/TASK.md","shared/SOFTWARE.md"]
    assert sum(e.get("tokens") or 0 for e in team.events)==74
    assert team.budget.used["leader"]==2 and team.budget.used["scout"]==0


@pytest.mark.asyncio
@pytest.mark.parametrize("second,spent",[("dispatch",0),("read_task",0),("read_software",11)])
async def test_no_prefix_executed_for_invalid_duplicate_or_overbudget_batch(second,spent):
    team=DesktopTeam(TARGET,transport=httpx.MockTransport(lambda req:functions("read_task",second)))
    team.budget.used["leader"]=spent
    assert not await team.decide("leader")
    assert team.budget.used["leader"]==spent and not any(e.get("origin")=="model" for e in team.events)


def snapshot():
    return dict(requested=6,changed_choices=1,unchanged_choices=1,pending_inputs=4,submit_attempted=False,
                scope_verified=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("again",["resume","hold"])
async def test_recheck_once_after_hold_refreshes_all_roles_and_does_not_override_second_hold(again):
    states=[]
    def handle(req):
        state=json.loads(json.loads(req.content)["messages"][1]["content"])
        states.append(state)
        return decision("selections" if state["role"]=="weaver" else "hold" if len(states)==2 else again,"change")
    team=DesktopTeam(TARGET,transport=httpx.MockTransport(handle))
    team.facts=dict(mode="fill",requested=6,preflight=False,conditional=1,
                    weaver=dict(missing=1,matched=5,invalid=0),recheck=dict(missing=1))
    ok=await team.transition(dict(kind="dependent_inputs",safe=True,added=1),snapshot)
    assert ok is (again=="resume")
    assert [s["role"] for s in states]==["weaver","runner","runner"]
    for state in states:
        obs=state["observation"]
        assert obs["weaver"]["matched"]==6 and obs["weaver"]["missing"]==obs["conditional"]==0
        assert obs["progress"]["pending_inputs"]==4 and obs["progress"]["submit_attempted"] is False
    assert all(observation_for(r,team.facts)["progress"]["changed_choices"]==1 for r in ROLES)
    assert team.tools.verify is None


@pytest.mark.asyncio
@pytest.mark.parametrize("damage",[None,{"pending_inputs":5},{"submit_attempted":True},{"scope_verified":False}])
async def test_drift_or_submit_during_model_wait_blocks_continuation(damage):
    seen=[]
    def handle(req):
        state=json.loads(json.loads(req.content)["messages"][1]["content"])
        seen.append(state["role"])
        return decision("selections" if state["role"]=="weaver" else "resume","change")
    team=DesktopTeam(TARGET,transport=httpx.MockTransport(handle))
    team.facts=dict(mode="fill",requested=6,preflight=False,weaver=dict(missing=1))
    def check():
        if "runner" not in seen:
            return snapshot()
        return None if damage is None else snapshot()|damage
    assert not await team.transition(dict(kind="dependent_inputs",safe=True,added=1),check)
    assert team.tools.verify is None


def test_rechecked_unchanged_defaults_are_not_missing_or_counted_as_a_write():
    evidence=readback_evidence(dict(readback_verified={"flag":True},field_observations=[
        dict(field="flag",attempted=False,changed=False,verified=None,unchanged_verified=True)]))
    assert evidence["matched"]==1 and evidence["unread_count"]==0


def test_choice_progress_rebinds_live_identity_and_preserves_default():
    from dataclasses import replace
    from types import SimpleNamespace
    from packages.openjiuwen_legacy_mcp.desktop_choices import ChoiceDraft
    from packages.openjiuwen_legacy_mcp.desktop_fields import resolve
    from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode
    nodes=[DesktopControlNode(str(i),kind,v,(0.1,0.1*i,0.4,0.1)) for i,(kind,v) in
           enumerate([("ComboBox","A"),("ComboBox","B"),("Edit","")],1)]
    params={"一":"A","二":"B","三":"hidden"}
    agent=SimpleNamespace(_collect_input_candidates=lambda ns:[(n,label,True) for n,label in zip(ns,params, strict=False)])
    draft=ChoiceDraft(agent,lambda:nodes,params)
    draft.bindings,_=resolve(agent,nodes,params)
    draft.journal.append(("一","","C"))
    assert draft.progress(nodes)==dict(requested=3,changed_choices=1,unchanged_choices=1,pending_inputs=1)
    assert draft.progress([replace(nodes[0],control_id="7"),*nodes[1:]]) is None
    assert draft.progress([replace(nodes[0],text="wrong"),*nodes[1:]]) is None


@pytest.mark.asyncio
async def test_local_json_multiple_tools_and_accurate_recovery_metering():
    calls=[]
    def handle(req):
        state=json.loads(json.loads(req.content)["messages"][1]["content"])
        calls.append(state)
        if len(calls)==1:
            return response(dict(content=json.dumps({"tools":["read_events","read_task"]})))
        return decision("structure","read_events")
    team=DesktopTeam(("http://127.0.0.1/v1/chat/completions","local",""),transport=httpx.MockTransport(handle))
    assert await team.decide("leader")=="structure"
    assert set(calls[1]["tool_results"])=={"read_events","read_task"}
    assert team.budget.used["leader"]==2
    assert sum(e.get("tokens") or 0 for e in team.events)==74


@pytest.mark.asyncio
async def test_failed_scope_check_during_multi_tool_use_remains_blocking():
    reads=[]
    def handle(req):
        packet=json.loads(req.content)
        state=json.loads(packet["messages"][1]["content"])
        if state["role"]=="weaver":
            return decision("bindings","change")
        if len(packet["messages"])==2:
            return functions("verify_change","review_progress")
        return decision("resume","change")
    def check():
        reads.append(True)
        return None if len(reads)==3 else snapshot()
    team=DesktopTeam(TARGET,transport=httpx.MockTransport(handle))
    team.facts=dict(mode="fill",requested=6,preflight=False,weaver=dict(missing=1))
    assert not await team.transition(dict(kind="dependent_inputs",safe=True,added=1),check)
    assert team.tools.verify is None
