"""Desktop briefs are isolated per task. No model, UI or real credential is required."""
import json
import shutil

import httpx
import pytest

from packages.swarm_agents import desktop_briefs as briefs
from packages.swarm_agents.desktop_team import DesktopTeam


@pytest.fixture
def role_files(tmp_path,monkeypatch):
    directory = tmp_path / "roles"
    shutil.copytree(briefs.DIRECTORY, directory)
    monkeypatch.setattr(briefs, "DIRECTORY", directory)
    return directory


def test_one_version_per_task(role_files):
    first = briefs.load_briefs()
    file = role_files / "leader" / "AGENT.md"
    file.write_text(file.read_text("utf8").replace("## 职责", "## 职责\n第二轮说明"), "utf8")
    second = briefs.load_briefs()
    assert "第二轮说明" not in first["leader"].instructions
    assert "第二轮说明" in second["leader"].instructions
    assert first["leader"].version != second["leader"].version
    assert first["auditor"] == second["auditor"]
    with pytest.raises(TypeError):
        first["leader"] = second["leader"]


@pytest.mark.parametrize("invalid", ["missing","role","action","secret","empty","oversize"])
def test_refuse_broken_set_before_invoking_a_role(role_files,invalid):
    file = role_files / "guardian" / "AGENT.md"
    original = file.read_text("utf8")
    if invalid=="missing":
        file.unlink()
    else:
        file.write_text({"role":original.replace("· guardian","· scout"),
                         "action":original.replace("`policy`","`write`"),
                         "secret":original.replace("## 职责","## 职责\npassword=fixture"),
                         "empty":"","oversize":original+"a"*8193}[invalid],"utf8")
    with pytest.raises(briefs.BriefError,match=r"guardian/AGENT\.md"):
        DesktopTeam(None)


@pytest.mark.asyncio
async def test_each_request_has_own_brief_and_only_relevant_sources():
    loaded = briefs.load_briefs()
    calls=[]
    def respond(request):
        messages = json.loads(request.content)["messages"]
        state = json.loads(messages[1]["content"])
        role = state["role"]
        calls.append(role)
        system=messages[0]["content"]
        assert loaded[role].instructions in system and "维护索引" not in system
        assert not any(b.instructions in system for k,b in loaded.items() if k!=role)
        assert "raw_log" not in state["observation"]
        assert ("fields" in state["observation"]) == (role in {"scout","weaver"})
        assert ("result" in state["observation"]) == (role=="auditor")
        content=json.dumps(dict(problem="简报已核对",evidence=[state["evidence_keys"][0]],
                                proposed_action=state["allowed"][0],next_agent=None,requires_approval=None,memory_ref=None))
        return httpx.Response(200,json={"choices":[{"message":{"content":content}}]})
    team=DesktopTeam(("http://127.0.0.1/v1/chat/completions","demo",""),
                     transport=httpx.MockTransport(respond),briefs=loaded)
    team.facts={"mode":"fill","preflight":True,"fields":[],"raw_log":"untrusted","result":{"status":"DRY_RUN"}}
    for role,spec in briefs.ROLES.items():
        assert await team.decide(role)==spec.actions[0]
    assert calls==list(briefs.ROLES)
    events=[e for e in team.events if e["step"]=="desktop_agent"]
    assert len(events)==6 and all(e["role_version"]==loaded[e["role"]].version for e in events)
    assert "untrusted" not in str(team.events)
    timeline = team.continue_report(team.timeline + [{"step":"preview"}])
    await team.note("auditor","reconcile","只读核对")
    assert timeline[0]["step"] == "role_documents"
    assert [s["step"] for s in timeline].count("desktop_agent") == 6
    assert timeline[-2]["step"] == "preview" and timeline[-1]["action"] == "reconcile"
    with pytest.raises(ValueError):
        await team.decide("scout",allowed=("dispatch",))
    with pytest.raises(ValueError):
        await team.decide("runner",allowed=())
