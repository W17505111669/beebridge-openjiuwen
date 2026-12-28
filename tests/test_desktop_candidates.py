"""A visual hint is never itself an executable locator."""
import io
from PIL import Image
import pytest
from packages.openjiuwen_legacy_mcp import desktop_candidates as dc
from packages.swarm_agents.nocode_vision import draft


def field(label="City", **change):
    return {"label":label,"role":"input","box":[300,200,650,270],"required":True,**change}


def control(**change):
    return {"id":"city","label":"City","kind":"text","enabled":True,"value":"",
            "box":[.3,.2,.35,.07],**change}


def test_candidate_outside_enumeration_can_only_be_reviewed():
    result=dc.review([field()],[])
    assert result["fields"][0]["state"]=="visual"
    assert result["fields"][0]["control_id"] is None
    assert result["unresolved"]==1


def test_one_unique_match_may_be_selected_but_ambiguous_never_bound():
    assert dc.review([field()], [control()])["fields"][0]["control_id"]=="city"
    for controls in ([control(enabled=False)], [control(),control(id="other")],
                     [control(label="Account number")], [control(kind="button")],
                     [control(label="Postal code")], [control(value="Already filled")]):
        item=dc.review([field()],controls)["fields"][0]
        assert item["state"]!="bound" and item["control_id"] is None
    same=dc.review([field(),field("Town")],[control()])
    assert not any(row["control_id"] for row in same["fields"])


@pytest.mark.parametrize("change", [{"box":[1,True,8,10]},{"box":[0,2,1001,1]},{"box":[4,5,4,8]},
    {"role":"execute"},{"label":"a\nb"},{"required":"true"},{"command":"send"}])
def test_no_freeform_actions_or_bad_geometry(change):
    with pytest.raises(ValueError):
        dc.review([field(**change)],[control()])


def test_messages_and_oversized_plan_never_become_shortcuts():
    labels=["Messages for you","状态消息","Message box"]
    for label in labels:
        assert dc.review([field(label)],[control(label=label)])["fields"][0]["state"]=="blocked"
        with pytest.raises(ValueError):
            draft([{"index":0,"role":"field","label":label}],[control(label=label)])
    controls=[control(id=f"t{i}",label=f"Field {i}") for i in range(11)]
    with pytest.raises(ValueError):
        draft([dict(index=i,role="field",label=c["label"]) for i,c in enumerate(controls)],controls)
    result=dc.review([field(f"Field {i}") for i in range(11)],controls)
    assert result["overflow"] and len(result["fields"])==11


def test_no_existing_ledger_or_form_values_are_eligible():
    data=io.BytesIO()
    Image.new("RGB",(600,500),"blue").save(data,"PNG")
    png=data.getvalue()
    for controls,tables in [([control(value="Bob")],[]),([control(label="口令")],[]),
                            ([],[dict(rows=[["Existing order"]],complete=True)]),
                            ([],[dict(rows=[],complete=False)])]:
        with pytest.raises(ValueError):
            dc.blank_frame(png,controls,tables)
    image=Image.open(io.BytesIO(dc.blank_frame(png,[control()],[])))
    assert image.getpixel((10,10)) != (0,0,255)
    assert image.getpixel((450,350)) == (0,0,255)


def test_only_empty_quantity_caption_is_allowed_in_verified_detail_grid():
    data=io.BytesIO()
    Image.new("RGB",(640,350),"white").save(data,"PNG")
    qty=control(label="Details [2] Quantity",cell={"row":2,"column":2,"header":"Quantity"})
    assert dc.blank_frame(data.getvalue(),[qty],[])
    for changes in ({"value":"7"},{"label":"Password [2] Quantity"},{"label":"Payment [2] Quantity"},
                    {"cell":None},{"label":"Details [2] Amount"}):
        with pytest.raises(ValueError):
            dc.blank_frame(data.getvalue(),[{**qty,**changes}],[])


def test_exact_grid_header_requires_unique_native_cell_with_confirmable_row():
    qty=control(label="Details [2] Quantity",cell={"row":2,"column":2,"header":"Quantity"})
    row,=dc.review([field("Quantity")],[qty])["fields"]
    assert (row["state"],row["label"],row["control_id"])==("bound","Details [2] Quantity","city")
    for changes in ({"cell":None},{"value":"42"},{"label":"Password [2] Quantity"}):
        row,=dc.review([field("Quantity")],[{**qty,**changes}])["fields"]
        assert row["control_id"] is None
    assert dc.review([field("Price")],[qty])["fields"][0]["control_id"] is None


def test_geometry_hints_only_numeric_no_titles_no_control_ids_or_values():
    c=control(id="internal",cell={"row":1,"column":3,"header":"City"})
    assert dc.geometry_hints([c,control(enabled=False),control(label="Password"),control(value="private")])==[
        [300,200,650,270,1,3]]
    assert dc.geometry_hints([control(box=[0,-.2,1,1])])==[]


def test_control_shape_hints_are_anonymous_and_typed_when_offered():
    rows=[control(id="internal",kind=k) for k in ("text","select","check","date")]
    assert dc.geometry_hints(rows,typed=True)==[[300,200,650,270,0,0,n] for n in (1,2,3,4)]


def test_empty_history_counter_needs_verified_readonly_source_and_is_fully_masked():
    f=io.BytesIO()
    Image.new("RGB",(500,400),"blue").save(f,"PNG")
    readonly=control(value="0",label="History",enabled=False)
    for c in (readonly,dict(readonly,value="1"),dict(readonly,enabled=True)):
        with pytest.raises(ValueError):
            dc.blank_frame(f.getvalue(),[c],[],empty_history=c!=readonly)
    out=Image.open(io.BytesIO(dc.blank_frame(f.getvalue(),[readonly],[],empty_history=True)))
    assert out.getpixel((150,80))!=(0,0,255)


def test_conflict_explains_ambiguity_without_control_values():
    result,=dc.review([field()],[control(),control(id="other")])["fields"]
    assert result["reason"]=="ambiguous" and result["matches"]==2
    result,=dc.review([field()],[control(label="Country")])["fields"]
    assert result["reason"]=="label_conflict" and result["matches"]==1
