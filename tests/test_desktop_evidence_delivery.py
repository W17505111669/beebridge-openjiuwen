"""Desktop decision correction, reuse and evidence provenance. No real provider or desktop."""
from types import SimpleNamespace
import json

import httpx
import pytest

from packages.openjiuwen_legacy_mcp.desktop_help import choice_summary, diagnostic_views
from packages.openjiuwen_legacy_mcp.desktop_recovery import choice_catalog
from packages.swarm_agents.desktop_decisions import Rejected, decode
from packages.swarm_agents.desktop_team import DesktopTeam

CONFIG=("https://api.deepseek.com/chat/completions","deepseek-flash","")


def reply(answer):
    message={"content":json.dumps(answer,ensure_ascii=False)}
    return httpx.Response(200,json={"choices":[{"message":message}]})


def fields():
    return [dict(ref="F1",label="名称",kind="edit",state="matched"),
            dict(ref="F2",label="标记",kind="unknown",state="missing")]


@pytest.mark.asyncio
@pytest.mark.parametrize("wrong,code",[
    ({"proposed_action":"resume"},"action"),
    ({"evidence":["window.invented"]},"evidence"),
    ({"field_order":["F2"]},"order"),
    ({"field_order":["F1","F1"]},"order"),
    ({"grant":True},"schema"),
    ({"memory_ref":"M7"},"memory"),
])
async def test_runner_repairs_only_invalid_response(wrong,code):
    packets=[]
    reads=[]
    async def observe(name):
        reads.append(name)
        return {"stable":True} if name=="rescan" else {"matched":1}
    def handle(request):
        body=json.loads(request.content)
        packet=json.loads(body["messages"][1]["content"])
        packets.append(packet)
        if len(packets)==1:
            return reply({"tools":["check_plan"]})
        assert packet["tool_results"]["check_plan"]["window"]["stable"]
        assert packet["orderable_refs"]==["F1"]
        base=dict(problem="现场已复核",proposed_action="recheck",evidence=["check_plan"])
        if len(packets)==2:
            return reply(base|wrong)
        assert packet["recovery"]["code"]==code
        assert packet["observation"]["field_map"]==fields()
        assert "tools" not in body and not packet["tools"]
        assert body["response_format"]=={"type":"json_object"}
        return reply(base)
    team=DesktopTeam(CONFIG,directed=True,transport=httpx.MockTransport(handle))
    team.facts=dict(mode="fill",preflight=True,window={"stable":True},field_map=fields())
    team.tools.observe=observe
    assert await team.decide("runner",allowed=("dispatch","recheck"))=="recheck"
    assert reads==["rescan","selections"]
    assert team.budget.used["runner"]==1 and team.budget.recovery["runner"]==0
    assert [e["validation_error"] for e in team.events if e.get("status")=="invalid"]==[code]
    assert not team.dispatched


def test_only_real_evidence_paths_resolve():
    data={"catalog":{"incomplete":0,"counts":[3]}}
    args=(("recheck",),(),("catalog",))
    def check(refs):
        raw=json.dumps(dict(problem="复核",evidence=refs,proposed_action="recheck"))
        return decode(raw,*args,namespaces={"observation":data,"":data})
    assert check(["observation.catalog.counts.0","catalog.incomplete"])["evidence"]==["catalog"]
    for ref in ("catalog.counts.1","observation.catalog.unknown","catalogue","catalog.__dict__"):
        with pytest.raises(Rejected):
            check([ref])


@pytest.mark.asyncio
async def test_planner_check_handed_to_scout_once_and_not_reused_after_change():
    reads=[]
    async def observe(name):
        reads.append(name)
        return dict(dropdowns=1,incomplete=0,counts=[3])
    def handle(request):
        packet=json.loads(json.loads(request.content)["messages"][1]["content"])
        assert packet["tool_results"]["read_choices"]["counts"]==[3]
        assert packet["tool_origins"]["read_choices"]=="director"
        assert not set(packet["available_tools"]) & {
            "read_choices","read_tools","read_task","read_software","read_events","read_knowledge"}
        return reply(dict(problem="候选已完整读取",proposed_action="choices",
                          evidence=["tool_results.read_choices.counts"]))
    team=DesktopTeam(CONFIG,directed=True,transport=httpx.MockTransport(handle))
    team.tools.observe=observe
    team.facts=dict(mode="fill",choice_count=1,preflight=True)
    await team.director._query("scout","read_choices","director")
    team.director.jobs["scout"]=dict(goal="确认列表",checks=["read_choices"])
    assert await team.decide("scout")=="choices"
    assert team.budget.used["scout"]==1 and reads==["enumerate"]
    assert any(e.get("status")=="reused" for e in team.events)
    team.tools.remember_result("compare_controls",{"stable":False},"model")
    assert not team.tools.inherited("scout")
    assert "read_choices" in team.tools.additional("scout",team.facts)


def test_incomplete_catalog_keeps_field_identity_and_never_leaks_values():
    def field(k):
        return SimpleNamespace(field_key=k,control_name=k,control_type="ComboBox",
                               action="set_text",high_risk=False)
    rows=[dict(key="部门",complete=False,source="unavailable",options=["PRIVATE"]),
          dict(key="类型",complete=True,source="Win32",options=["PRIVATE","OTHER"],current="PRIVATE")]
    catalog=choice_catalog(SimpleNamespace(controls=[field("部门"),field("类型")]),rows)
    assert catalog["incomplete"]==1 and catalog["counts"]==[2]
    first,second=catalog["selectors"]
    assert first["complete"] is False and "count" not in first
    assert second["label"]=="类型" and second["complete"] and second["count"]==2
    assert "PRIVATE" not in json.dumps(catalog)
    assert not choice_summary(rows[1]|{"options":[]})["complete"]


def test_report_keeps_planning_and_readback_separate():
    step=dict(step="agent_evidence",role="auditor",action="planning_evidence",status="verified",
              counts={"matched":4,"counts":[3],"raw":"PRIVATE"})
    invalid=dict(step="desktop_agent",role="runner",status="invalid",action="",
                 validation_error="order",detail="PRIVATE")
    record=dict(app_type="desktop",profile_id="one",status="DRY_RUN",step_timeline=[step,invalid])
    report=diagnostic_views([record],"one",record)["current"]
    assert report["task"]["checked"]==0
    assert report["planning_evidence"]=={"matched":4,"counts":[3]}
    assert report["events"][-1]["validation_error"]=="order"
    assert "PRIVATE" not in json.dumps(report)
