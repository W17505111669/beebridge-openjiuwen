import json
import httpx
import pytest

from packages.swarm_agents.desktop_team import DesktopTeam


@pytest.mark.asyncio
@pytest.mark.parametrize("halt", [False, True])
async def test_each_role_reads_its_predecessors_and_can_hold(halt):
    calls, tools = [], []
    def process(request):
        payload = json.loads(request.content)
        state = json.loads(payload["messages"][1]["content"])
        assert len(state["previous"]) == len(calls)
        role = state["role"]
        calls.append(role)
        action = "pause" if halt and role == "guardian" else state["allowed"][0]
        return httpx.Response(200,json={"choices":[{"message":{"content":action}}],"usage":{"total_tokens":42}})
    async def inspect(tool):
        tools.append(tool)
        return {"verified":True}
    team = DesktopTeam(("http://127.0.0.1:11434/v1/chat/completions","local",""),
                       transport=httpx.MockTransport(process))
    stop = await team.prepare({"fields":[],"mode":"fill"}, inspect)
    assert bool(stop) == halt
    await team.finish({"status":"INPUT_UNVERIFIED" if halt else "FILLED_ONLY"}, [])
    # A pause requires a second, independent Guardian decision after a read-only scan.
    expected = ["leader","scout","weaver","runner","guardian"]
    if halt:
        expected.append("guardian")
        assert "selections" in tools
    assert calls == expected + ["auditor"]
    assert "rescan" in tools and "bindings" in tools
    replies = [e for e in team.events if e["status"]=="LLM"]
    assert len(replies) == len(calls)
    assert sum(e["tokens"] for e in replies) == 42 * len(calls)
    assert "http://" not in str(team.events)


@pytest.mark.asyncio
async def test_untrusted_decision_cannot_authorize_tool():
    def invalid(_):
        return httpx.Response(200,json={"choices":[{"message":{"content":"click_anything"}}]})
    team=DesktopTeam(("http://127.0.0.1/v1/chat/completions","demo",""),transport=httpx.MockTransport(invalid))
    assert await team.prepare({"mode":"fill"},lambda *_:pytest.fail("untrusted tool"))
    assert team.events[0]["status"]=="invalid"
