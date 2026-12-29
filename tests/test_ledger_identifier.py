import pytest
from packages.swarm_agents import nocode_rules as rules
from tests.test_nocode import control


def test_number_requires_native_metadata_exact_caption_and_unique_register():
    from packages.swarm_agents.nocode_completion import reference_column
    c=dict(control("n","Member number"),native_identifier=True)
    ledger={"tables":[dict(complete=True,headers=["Member Number","Name"])]}
    assert reference_column(c,ledger)=="Member Number"
    for change in (dict(native_identifier=False),dict(kind="select"),dict(label="Amount number"),
                   dict(label="Payment number"),dict(label="Salary ID"),dict(label="Quantity")):
        assert not reference_column({**c,**change},ledger)
    assert not reference_column(c,{"tables":ledger["tables"]*2})
    s=rules.identify(c,"field",c["label"],"752134")
    values={c["label"]:"752134"}
    with pytest.raises(ValueError):
        rules.validate([s],values,50000,"desktop.auto.test")
    step=dict(s,cua=True,identifier_column="Member Number")
    rules.validate([step],values,50000,"desktop.auto.test")
    for unsafe in [dict(name="X"),dict(label="Salary ID"),dict(cua=False),
                   dict(identifier_column="Price"),dict(kind="select")]:
        with pytest.raises(ValueError):
            rules.validate([{**step,**unsafe}],values,50000,"desktop.auto.test")


def test_unmapped_empty_row_is_never_silently_an_unchanged_table():
    from packages.swarm_agents.nocode_completion import empty_editor
    t=dict(id="r",source="business_columns",headers=["Code","Name"],unread=["ID"],complete=True,rows=[])
    assert empty_editor(t,{**t,"rows":[["(null)","(null)"]]})
    for change in (dict(complete=False),dict(rows=[["(null)","actual"]]),dict(rows=[["",""],["",""]]),
                   dict(rows=[["",""]],unread=["Phone"]),dict(rows=[["",""]],source="table")):
        assert not empty_editor(t,{**t,**change})


def test_linked_draft_can_only_gain_exact_previously_verified_input_values():
    from packages.openjiuwen_legacy_mcp.nocode_native import _draft_echo
    old=dict(id="x",source="business_columns",complete=True,headers=["A","B"],rows=[["(null)",""]])
    now=dict(old,rows=[["Key",""]])
    assert _draft_echo([old],[now],["Key"])
    for change in (dict(rows=[["Key","Key"]]),dict(rows=[["Other",""]]),dict(id="other"),
                   dict(rows=[["Key",""],["X",""]]),dict(complete=False)):
        assert not _draft_echo([old],[{**now,**change}],["Key"])
    assert not _draft_echo([now],[old],["Key"])
    assert not _draft_echo([old],[now],["Key","Key"])
    assert not _draft_echo([dict(old,source="table")],[dict(now,source="table")],["Key"])


def test_contact_marker_survives_user_label_changes_and_duplicate_numbering():
    for caption in ("lblEmail","Email [2]","Contact"):
        c=dict(control("m",caption),contact_only=True)
        with pytest.raises(ValueError):
            rules.identify(c,"field","X","person@outside.test")
        step=rules.identify(c,"field","X","demo@example.invalid")
        assert step.get("contact_only")
        with pytest.raises(ValueError):
            rules.validate([step],{"X":"another@outside.test"},50000,"desktop.auto.a")


def test_identifier_must_reconcile_to_that_same_column():
    from packages.swarm_agents.nocode_adapter import check_headers
    p=dict(steps=[dict(role="field",label="Member number",name="Member number",identifier_column="Member Number"),
                  dict(role="field",label="Product",name="Product")],
           columns=[1,0],headers=["Member Number","Price"])
    with pytest.raises(ValueError):
        check_headers(p)


def test_fully_echoed_row_blocks_teaching_and_published_save():
    from packages.swarm_agents.nocode_completion import draft_matches,inspect_form
    from packages.openjiuwen_legacy_mcp.nocode_native import _draft_echo
    before=dict(id="r",source="business_columns",headers=["Code","Name"],unread=["ID"],complete=True,rows=[])
    plan=dict(columns=[0,1],steps=[dict(name=k,id=k,label=k,role="field",kind="text") for k in ("Code","Name")])
    values={"Code":"M31","Name":"Demo"}
    draft={**before,"rows":[["M31","(null)"]]}
    ready={**before,"rows":[["M31","Demo"]]}
    assert draft_matches(before,draft,plan,values)
    assert not draft_matches(before,ready,plan,values)
    assert not _draft_echo([draft],[ready],list(values.values()))
    screen=dict(controls=[control(k,k,value=v) for k,v in values.items()]+[control("s","Save","button")],tables=[ready])
    result=inspect_form(screen,plan["steps"],values,origin=dict(tables=[before]))
    assert not result["can_save"] and "EARLY_SAVE" in result["blockers"]
