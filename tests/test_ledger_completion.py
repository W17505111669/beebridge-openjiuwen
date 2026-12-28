from types import SimpleNamespace as NS
import pytest
from packages.openjiuwen_legacy_mcp import nocode_native as n,desktop_candidates as dc
from packages.swarm_agents import nocode_rules as rules, nocode_adapter as adapters
from tests.test_nocode import Case,control


def test_aligned_tabbed_register_requires_two_independent_readings():
    raw="Name\tArea\t\tRef\r\nA\tSouth\t7\r\nB\tEast\t\t8\r\n"
    assert n._tabular_text(raw,raw,raw,4)==(["Name","Area","Ref"],[["A","South","7"],["B","East","8"]])
    for changed in ("Name\tID\nA\n","Name\tName\n","Name\tPassword\n","Name\tID\nA\t1\n\nB\t2\n","Name\tID\nA\t1\t2\n","Text"):
        with pytest.raises(ValueError):n._tabular_text(changed,changed,changed,changed.count("\n")+1)
    for args in [(raw,"",raw,4),(raw,raw,"",4),(raw,raw,raw,5)]:
        with pytest.raises(ValueError):n._tabular_text(*args)


def test_contact_email_is_only_a_literal_field_and_never_an_action():
    assert n._dangerous("Email") and not n._input_risk("Email") and not n._input_risk("txtEmail")
    assert all(n._input_risk(k) for k in ("Send email","Email approval","EmailPassword","Reset Email","Email API key"))
    assert not rules.button("Email","save")
    assert rules.identify(control("a","Email"),"field","Email","a@example.invalid")
    for val in ("someone@outside.test","example","@example.invalid"):
        with pytest.raises(ValueError):rules.identify(control("a","Email"),"field","Email",val)


def test_safe_register_language_and_reference_selection():
    assert rules.button("ذخیره در فهرست","save")
    assert not rules.button("ذخیره و ارسال","save")
    assert not rules.button("Save and send", "save")
    assert rules.button("View records","lookup")
    for bad in ("Delete record","Update records","Download","Look up and delete","View payroll","Next","View"):
        assert not rules.button(bad,"lookup")
    assert adapters._rank({"kind":"text","label":"تلفن","name":"Phone"})>adapters._rank({"kind":"text","label":"Name","name":"Name"})


def test_teaching_screen_shows_native_blockers_and_cannot_save_unfilled_private_form(tmp_path):
    c=Case(tmp_path)
    c.source.desktop="BeeStudio_"+"1"*32
    c.source.private_input=True
    c.cmd("record",id="new",role="open",name="",value="",confirmed=True)
    c.cmd("record",id="x",role="field",name="Code",value="X7",confirmed=True)
    review=c.s.status()["state"]["completion"]
    assert review["missing"]==["y"] and not review["can_save"]
    with pytest.raises(ValueError,match="INCOMPLETE"):
        c.cmd("record",id="s",role="save",name="",value="",confirmed=True)
    assert c.s.stage=="teach" and ("s","") not in c.s.driver.events
    reply=c.cmd("record",id="y",role="field",name="City",value="B",confirmed=True)
    assert reply["state"]["completion"]["can_save"]
    c.s.screen["omitted"]=1
    assert not c.s._state()["completion"]["can_save"]


def test_disabled_save_is_reviewable_and_missing_evidence_blocks_save():
    from packages.swarm_agents.nocode_completion import inspect_form
    field=control("x","Name",value="Ada")
    save={**control("s","Save","button"),"enabled":False}
    screen=dict(controls=[field,save],tables=[dict(complete=True,headers=["Name"],rows=[])])
    steps=[{"id":"x","name":"Name","role":"field","kind":"text","label":"Name"}]
    report=inspect_form(screen,steps,{"Name":"Ada"})
    assert report["save_id"]=="s" and "DISABLED" in report["blockers"] and not report["can_save"]
    save["enabled"]=True
    assert inspect_form(screen,steps,{"Name":"Ada"})["can_save"]
    assert not inspect_form(screen,steps,{"Name":"Eve"})["can_save"]
    screen["controls"].append(control("s2","Submit","button"))
    assert not inspect_form(screen,steps,{"Name":"Ada"})["can_save"]


def test_visual_coverage_detects_omissions_and_treats_actions_as_observations_only():
    controls=[dict(id=k,label=label,kind=kind,value="",enabled=True,box=[.1,y,.3,.08])
              for k,label,kind,y in [("t","Town","text",.1),("n","Name","text",.3),("b","Save","button",.5)]]
    report=dc.review([dict(label="Town",role="input",required=True,box=[100,100,400,180]),
                      dict(label="Save",role="save",required=False,box=[100,500,400,580])],controls)
    assert report["coverage"]["missing"]==1 and report["coverage"]["save_matches"]==1
    assert report["fields"][1]["control_id"] is None


def test_opening_an_empty_form_preserves_navigation_in_the_teaching_ui():
    from packages.swarm_agents.nocode_completion import inspect_form
    screen=dict(controls=[control("a","Add item","button")],tables=[])
    assert inspect_form(screen,[],{})["save_id"]==""


def test_projection_requires_every_visible_column_and_zero_prior_business_rows():
    from packages.swarm_agents.nocode_completion import inspect_form
    item=control("x","Item",value="Pen")
    save=control("s","Save","button")
    t=dict(source="business_columns",complete=True,unread=["ID"],headers=["Item","Town"],rows=[])
    screen=dict(controls=[item,save],tables=[t])
    steps=[{"id":"x","name":"Item","role":"field","kind":"text","label":"Item"}]
    assert not inspect_form(screen,steps,{"Item":"Pen"})["can_save"]
    screen["controls"].append(control("y","Town",value="York"))
    steps.append({"id":"y","name":"Town","role":"field","kind":"text","label":"Town"})
    assert inspect_form(screen,steps,{"Item":"Pen","Town":"York"})["can_save"]
    t["rows"]=[["Box","NY"]]
    assert not inspect_form(screen,steps,{"Item":"Pen","Town":"York"})["can_save"]
