from io import BytesIO
import pytest
from openpyxl import Workbook
from packages.swarm_agents.nocode_sheet import sheet
from packages.openjiuwen_legacy_mcp.nocode_provider import LocalProvider


@pytest.mark.parametrize("fault",["ok","formula","duplicate","hidden","hidden-column","extra-sheet","merge","numeric-format","large","gaps","text"])
def test_safe_workbook(fault):
    book=Workbook()
    ws=book.active
    ws.append(["Code","City"])
    ws.append(["001","Sydney"])
    if fault=="formula":
        ws["B2"]="=2+2"
    if fault=="duplicate":
        ws["B1"]=" code "
    if fault=="hidden":
        ws.row_dimensions[2].hidden=True
    if fault=="hidden-column":
        ws.column_dimensions["A"].hidden=True
    if fault=="extra-sheet":
        book.create_sheet()
    if fault=="merge":
        ws.merge_cells("A2:B2")
    if fault=="numeric-format":
        ws["A2"]=1
        ws["A2"].number_format="0000"
    if fault=="large":
        ws["A102"]="end"
    if fault=="gaps":
        ws["C3"]="end"
    if fault=="text":
        ws["B2"]="@unsafe"
    out=BytesIO()
    book.save(out)
    if fault=="ok":
        assert sheet(out.getvalue())==[["Code","City"],["001","Sydney"]]
    else:
        with pytest.raises(ValueError):
            sheet(out.getvalue())


def test_only_local_installed_sources(tmp_path):
    inbox=tmp_path/"Inbox"
    inbox.mkdir()
    (inbox/"demo.html").write_text("original")
    (inbox/"other.cmd").write_text("not allowed")
    p=LocalProvider(inbox,None)
    app,=p.catalog()
    assert app["kind"]=="web" and app["name"]=="demo.html" and len(app["id"])==64
    (inbox/"demo.html").write_text("changed")
    with pytest.raises(ValueError):
        p.create(app,tmp_path/"new")
    (inbox/"copy.html").write_text("changed")
    assert len(p.catalog())<=1
