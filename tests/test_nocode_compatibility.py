"""Generic grid and grammar edge cases. Uses synthetic UI only."""
from contextlib import closing
import pytest
from tests.test_nocode_web import chromium as chromium, page, driver
from tests.test_nocode import control
from packages.swarm_agents import nocode_rules as rules


@pytest.mark.parametrize("caption",["Line unit price","Item price","零件单价","Order Line Qty","实际数量"])
def test_catalogue_numbers_keep_original_charge_semantics(caption):
    step=rules.identify(control("c",caption),"field","数值","3")
    rules.validate([step],{"数值":"3"},100,"web.auto.practice")
    for value in ("100","abc","1e3","１１２","-7.50"):
        with pytest.raises(ValueError):
            rules.validate([step],{"数值":value},100,"web.auto.practice")


@pytest.mark.parametrize("caption",["Bank Price","Password Qty","Merchant account quantity","付款单价","审批数量"])
def test_sensitive_prefix_cannot_be_renamed(caption):
    with pytest.raises(ValueError):
        rules.identify(control("c",caption),"field","数值","2")


def test_new_item_noun_is_not_a_command():
    assert rules.button("Create new record","open")
    assert not rules.button("Create and record","open")
    assert not rules.button("Record","open")
    assert not rules.button("Click Save","open")


def test_structurally_empty_header_and_actions_do_not_authorize_actions(tmp_path,chromium):
    f=page(tmp_path,"""
        <button>New</button>
        <table><tr><th>Ref</th><th>Location</th><th></th></tr>
        <tr><td>AB12</td><td>Box</td><td><button>Edit</button></td></tr></table>
        <table><tr><th>Ref</th><th><span hidden>Internal</span></th></tr></table>
        <table><tr><th></th><th></th></tr></table>""")
    with closing(driver()(f,tmp_path/"ui",chromium)) as app:
        scene=app.scan()
        ordinary,hidden,blank=scene["tables"]
        assert ordinary["complete"] and ordinary["headers"]==["Ref","Location","Column 3"]
        assert ordinary["rows"][0][:2]==["AB12","Box"]
        assert not blank["complete"] and not hidden["complete"]
        assert not any(c["label"]=="Edit" for c in scene["controls"])


def test_clear_empty_state_prose_and_counterexamples(tmp_path,chromium):
    def cell(s):
        return "<table><tr><th>Key</th><th>Value</th></tr><tr><td colspan='2'>"+s+"</td></tr></table>"
    f=page(tmp_path,"".join(map(cell,[
        "There are no records. Add an item to begin.", "No entries yet. Create your first item!",
        "No records found for ID 13", "No entries match filter", "Rows: 25", "No entries. <button>Add</button>"
    ])))
    with closing(driver()(f,tmp_path/"ui",chromium)) as app:
        a,b,*others=app.scan()["tables"]
        assert a["complete"] and b["complete"] and not a["rows"] and not b["rows"]
        assert all(not t["complete"] for t in others)
