"""Evidence is local. Model decisions cannot create grants, evidence, or memory."""
import json
import pytest

from packages.openjiuwen_legacy_mcp.desktop_help import readback_evidence
from packages.swarm_agents.desktop_briefs import ROLES
from packages.swarm_agents.desktop_turn import RoleBudget, _decode


def test_role_budgets_have_no_cross_role_drain():
    budget=RoleBudget()
    for role in ROLES:
        assert budget.remaining(role)==12
        assert all(budget.spend(role) for _ in range(12))
        assert not budget.spend(role)
        assert all(budget.spend(role,recovery=True) for _ in range(2))
        assert not budget.spend(role,recovery=True)
    assert all(RoleBudget().remaining(role)==12 for role in ROLES)


@pytest.mark.parametrize("wrong",[
    {"memory_ref":"M2"}, {"evidence":["verify_change"]}, {"evidence":[]},
    {"evidence":["window","window"]}, {"proposed_action":"submit"}, {"requires_approval":1},
    {"next_agent":"invisible"}, {"grant":True}, {"problem":"https://example.invalid"},
])
def test_decisions_require_actual_inputs(wrong):
    obj=dict(problem="复查",evidence=["window"],proposed_action="verify",
             requires_approval=False,next_agent="runner",memory_ref="M1")
    args=(("verify","pause"),(),("window",),("M1",))
    assert _decode(json.dumps(obj),*args)==obj
    with pytest.raises(ValueError):
        _decode(json.dumps(obj|wrong),*args)
    with pytest.raises(ValueError):
        _decode("verify",*args)
    with pytest.raises(ValueError):
        _decode('{"memory_ref":"M2",'+json.dumps(obj)[1:],*args)


def test_final_checks_take_precedence_and_do_not_expose_values():
    observed=[dict(field=k,verified=v,attempted=True,actual="do not share") for k,v in
              (("数量",False),("日期",True),("备注",None),("选项",True))]
    report=readback_evidence(dict(readback_verified={"数量":True,"选项":False},field_observations=observed))
    assert report["fields_checked"]==4 and report["matched"]==1
    assert report["mismatches"]==["数量","选项"] and report["unread_fields"]==["备注"]
    assert "do not share" not in str(report)
