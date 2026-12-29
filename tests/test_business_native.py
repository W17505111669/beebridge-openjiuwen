"""Offline checks never access a real window or an employee file."""
from types import SimpleNamespace
import pytest
from tests.manual.business import native


@pytest.mark.parametrize("mutation",["wrong-label","missing","hourly","hourly-label","initial","good"])
def test_salary_link_proves_which_type_is_active(mutation):
    names={"Salarytextbox","SalaryLabel","SalaryRadioButton","HourlyRadioRadioButton"}
    if mutation=="missing":
        names.remove("Salarytextbox")
    if mutation=="hourly":
        names.add("HoursWorkedTextbox")
    if mutation=="hourly-label":
        names.add("HourlyRateLabel")
    if mutation=="initial":
        names.remove("SalaryLabel")
    labels={"SalaryLabel":"Salary:","SalaryRadioButton":"Salary","HourlyRadioRadioButton":"Hourly"}
    if mutation=="wrong-label":
        labels["SalaryLabel"]="Other"
    form=SimpleNamespace(_controls={k:k for k in names},read=lambda k:labels[k])
    if mutation=="good":
        native.Staff.options_match(form,{})
    else:
        with pytest.raises(ValueError):
            native.Staff.options_match(form,{})


@pytest.mark.parametrize("raw",["¥1,200.00","￥1,200.00","¥1200.00"])
def test_display_preserves_exact_grouped_cents(raw):
    assert native.display_amount(raw)=="1200.00"


@pytest.mark.parametrize("raw",["1,20.00","¥12,00","0,120.00","1,200.001","12.501","1.200,00","NaN"])
def test_ambiguous_cents_rejected(raw):
    with pytest.raises(ValueError):
        native.display_amount(raw)


@pytest.mark.parametrize("change",["bad cents","root","attribute","extra","nested","NaN","text"])
def test_original_inventory_requires_exact_schema_and_cents(tmp_path,change):
    form=object.__new__(native.Inventory)
    form.bin=tmp_path
    form.window=lambda title:None
    form.controls=lambda:None
    form._list=lambda key:["47021    BB Test bolts (¥12.50)"]
    form.title="test"
    good="<Items><Item><ItemNo>47021</ItemNo><Description>BB Test bolts</Description><Price>12.50</Price></Item></Items>"
    path=tmp_path/"InventoryItems.xml"
    path.write_text(good)
    assert form.records()[0]["values"]==form.sample
    old,new={"root":("Items","Other"),"attribute":("<Item>","<Item x='1'>"),
             "extra":("</Items>","<Other/></Items>"),"nested":("</Price>","<Other/></Price>"),
             "NaN":("12.50","NaN"),"bad cents":("12.50","12.501"),"text":("</Item>","unexpected</Item>")}[change]
    path.write_text(good.replace(old,new))
    with pytest.raises(ValueError):
        form.records()
