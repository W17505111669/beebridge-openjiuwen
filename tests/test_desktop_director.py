"""Public evidence and authority boundaries for the desktop team."""
import json
import httpx
import pytest

from packages.swarm_agents.desktop_team import DesktopTeam
from packages.swarm_agents.desktop_reasoning import Conversations, decode_queries
from packages.openjiuwen_legacy_mcp.desktop_help import diagnostic_views

CONFIG=("https://api.deepseek.com/chat/completions","deepseek-flash","")


def reply(text):
    return httpx.Response(200,json={"choices":[{"message":{"content":text}}],"usage":{"total_tokens":20}})


def test_dialog_scope_and_expiration(monkeypatch):
    clock=[10]
    monkeypatch.setattr("packages.swarm_agents.desktop_reasoning.time.monotonic",lambda:clock[0])
    chats=Conversations(limit=2,lifetime=20)
    for i in range(8):
        chats.add(("window","account"),str(i),"answer")
    assert len(chats.history(("window","account")))==6
    assert not chats.history(("other","account"))
    assert not chats.history(("window","other"))
    clock[0]+=21
    assert not chats.history(("window","account"))


def test_queries_and_history_are_confined():
    for names in [["inspect","inspect"],["inspect","submit"],["grant"]]:
        with pytest.raises(ValueError):
            decode_queries(json.dumps({"tools":names}),{"inspect":"read"})
    other=dict(app_type="desktop",profile_id="other",status="SAVED",action_id="a"*32)
    row=dict(app_type="desktop",profile_id="mine",status="UNVERIFIED",params={"field":"private"},
             summary="请人工核对原动作 "+"a"*32+"（UNVERIFIED）")
    view=diagnostic_views([row,other],"mine",row)
    assert not view["blocked_by"] and len(view["history"])==1
    assert "private" not in json.dumps(view)


@pytest.mark.asyncio
async def test_director_plan_reaches_the_role_then_receives_new_evidence():
    seen=[]
    def handle(request):
        state=json.loads(json.loads(request.content)["messages"][1]["content"])
        seen.append(state)
        if "grants" in state:
            return reply(json.dumps(dict(objective="确认位置",jobs=[
                dict(role="leader",goal="核对窗口",checks=["inspect_route"])])))
        if state.get("role")=="leader":
            assert state["context"]["task"]["mode"]=="fill"
            assert state["assignment"]["checks"]["inspect_route"]["window"]["stable"]
            assert state["tool_results"]["inspect_route"]["window"]["stable"]
            assert "inspect_route" not in state["available_tools"]
            return reply(json.dumps(dict(problem="仅填写",proposed_action="mapping",
                evidence=["inspect_route"],plan=["先核实资料"],handoff="确认是否重复")))
        assert state["reports"][0]["conclusion"]=="仅填写"
        return reply("这次只预检，未写入。")
    team=DesktopTeam(CONFIG,directed=True,transport=httpx.MockTransport(handle))
    async def observe(tool):
        return {"stable":True} if tool=="rescan" else {"matched":2}
    team.tools.observe=observe
    team.facts=dict(preflight=True,mode="fill",progress={})
    await team.director.start()
    assert await team.decide("leader")=="mapping"
    assert team.budget.remaining("leader")==11
    assert team.budget.remaining("runner")==12
    team.facts["result"]=dict(status="DRY_RUN")
    await team.director.finish()
    assert team.director.summary=="这次只预检，未写入。"
    assert len(seen)==3


@pytest.mark.asyncio
async def test_peer_cannot_delegate_and_role_can_revise_after_peer_read():
    def handle(request):
        packet=json.loads(request.content)
        state=json.loads(packet["messages"][1]["content"])
        if state["role"]=="scout":
            assert not any(t["function"]["name"].startswith("consult_") for t in packet.get("tools",[]))
            if "read_choices" not in state["tool_results"]:
                return reply('{"tools":["read_choices"]}')
            return reply("本轮不保存。")
        if not state.get("tool_results"):
            return reply('{"tools":["consult_scout","compare_controls"]}')
        assert state["tool_results"]["consult_scout"]["advice"]=="本轮不保存。"
        return reply('{"problem":"已经确认","evidence":["consult_scout"],"proposed_action":"structure"}')
    team=DesktopTeam(CONFIG,directed=True,transport=httpx.MockTransport(handle))
    async def observe(tool):
        if tool=="enumerate":
            return dict(incomplete=0,counts=[2],dropdowns=1)
        return dict(stable=True)
    team.tools.observe=observe
    team.facts=dict(preflight=True,mode="fill",choice_count=1)
    assert await team.decide("leader")=="structure"
    assert team.budget.remaining("leader")==10 and team.budget.remaining("scout")==11
    assert team.director.consulted=={("leader","scout")}
