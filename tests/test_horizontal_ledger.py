"""A WinForms ledger can expose more columns than fit in its viewport."""
from copy import copy

import pytest

from packages.openjiuwen_legacy_mcp import nocode_native as native
from test_nocode_grid_controls import Node, desk as desk
from test_win_register_grid import _legacy, _register, _table


def _clipped(desk, *, omitted=False, populated=False, chinese=True):
    _register(desk, chinese=chinese)
    grid = desk.grid
    pattern = grid.patterns[native._GRID]
    pattern.GetItem = lambda *_: pytest.fail("Grid.GetItem can crash the provider")
    pattern.GetRowHeaders = lambda: [row.children[0] for row in desk.rows[:pattern.RowCount]]
    top = grid.children[0]
    for line in [top, *desk.rows]:
        line.BoundingRectangle.right = 498
        line.children[-1].BoundingRectangle.right = 530
        if omitted:
            line.children[-1].IsOffscreen = True
            line.children[-2].next = None
    if populated:
        desk.rows[0].patterns[native._LEGACY].Value = "Alpha;0007"
        for cell, text in zip(desk.cells[:2], ("Alpha", "0007"), strict=True):
            cell.patterns[native._VALUE].Value = cell.patterns[native._LEGACY].Value = text
    else:
        pattern.RowCount = 1
        desk.rows[0].next = None
        desk.rows[0].patterns[native._LEGACY].Value = "(新建)" if chinese else "(Create New)"
    if not omitted:
        bar = Node("ScrollBarControl", "", (112, 218, 498, 243))
        desk.rows[pattern.RowCount - 1].next = bar


@pytest.mark.parametrize("omitted", [False, True])
def test_only_proven_insertion_row_is_excluded_even_when_last_header_crosses_right_edge(desk, omitted):
    _clipped(desk, omitted=omitted)
    table = _table(desk)
    assert table["complete"] and table["headers"] == ["Item", "Quantity"]
    assert table["rows"] == [] and not desk.clicks


def test_clipped_data_requires_both_cell_values_and_the_entire_row_and_is_never_editable(desk):
    _clipped(desk, populated=True, chinese=False)
    table = _table(desk)
    assert table["complete"] and table["rows"] == [["Alpha", "0007"]]
    assert table["headers"] == ["Item", "Quantity"] and not desk.clicks


def test_missing_data_cell_cannot_be_reconstructed_from_row_text_alone(desk):
    _clipped(desk, omitted=True, populated=True)
    assert not _table(desk)["complete"]


def _business_columns(desk,hidden="ID",populated=True):
    _clipped(desk,populated=populated)
    last=desk.headers[-1]
    last.BoundingRectangle.right=480
    for row in desk.rows:
        row.children[-1].BoundingRectangle.right=480
    desk.grid.patterns[native._GRID].ColumnCount=3
    extra=_legacy(Node("HeaderControl",hidden,(480,130,620,150)),25,hidden)
    extra.IsOffscreen=True
    desk.headers.append(extra)
    desk.driver._ui.isolated_views=True


@pytest.mark.parametrize("populated",[True,False])
def test_explicit_separate_business_view_never_invents_or_certifies_hidden_value(desk,populated):
    _business_columns(desk,populated=populated)
    actual=_table(desk)
    assert actual["complete"] and actual["source"]=="business_columns"
    assert actual["unread"]==["ID"] and actual["headers"]==["Item","Quantity"]
    assert actual["rows"]==([["Alpha","0007"]] if populated else [])
    if populated:
        desk.driver._ui.isolated_views=False
        assert not _table(desk)["complete"]


@pytest.mark.parametrize("header",["Phone","Cost","Name","Group ID","Account","Identifier"])
def test_business_view_rejects_arbitrary_missing_columns(desk,header):
    _business_columns(desk,hidden=header)
    assert not _table(desk)["complete"]


def test_business_view_requires_exact_aggregate_and_first_entry_only(desk):
    _business_columns(desk)
    desk.rows[0].patterns[native._LEGACY].Value="Alpha;0007;123"
    assert not _table(desk)["complete"]


def test_read_only_review_never_returns_editors_or_hidden_ids(desk):
    _business_columns(desk)
    grid=desk.grid
    skipped=[]
    headers,rows,ok=native._grid(grid,101,native._rect(grid),excluded=skipped,review_only=True)
    assert ok and headers==["Item","Quantity"] and rows==[["Alpha","0007"]] and skipped==["ID"]
    with pytest.raises(ValueError):
        native._grid(grid,101,native._rect(grid),editors=[],excluded=[],review_only=True)


@pytest.mark.parametrize("defect",["","rounding","overlap","missing","name","ambiguous","aggregate","ownership","offscreen",
                                   "wrong_role","wrong_value","scroll","partial_pattern","missing_marker"])
def test_legacy_register_review_checks_each_identity_and_both_values(desk,defect):
    _register(desk)
    table=desk.grid
    del table.patterns[native._GRID]
    if defect!="partial_pattern":
        del table.patterns[native._TABLE]
    for line in desk.rows:
        for col,cell in zip(desk.headers,line.children[1:],strict=True):
            cell.Name=cell.patterns[native._LEGACY].Name=col.Name+" "+line.Name
            cell.ControlTypeName="DataItemControl"
            del cell.patterns[native._ITEM]
    first=desk.cells[0]
    first.patterns[native._VALUE].Value=first.patterns[native._LEGACY].Value="Copper"
    desk.rows[0].patterns[native._LEGACY].Value="Copper;(null)"
    if defect=="missing":
        first.next=None
    if defect=="name":
        first.Name="Quantity Row 0"
    if defect=="ambiguous":
        desk.headers[0].Name="Quantity"
    if defect=="aggregate":
        desk.rows[0].patterns[native._LEGACY].Value="Bogus;(null)"
    if defect=="ownership":
        first.ProcessId=102
    if defect=="offscreen":
        first.IsOffscreen=True
    if defect=="wrong_role":
        first.patterns[native._LEGACY].Role=28
    if defect=="wrong_value":
        first.patterns[native._VALUE].Value="Iron"
    if defect=="scroll":
        desk.rows[-1].next=Node("ScrollBarControl","",(480,130,498,240))
    if defect=="missing_marker":
        desk.rows[0].next=None
    if defect in ("rounding","overlap"):
        for node in [desk.rows[-1],*desk.rows[-1].children]:
            node.BoundingRectangle.top-=1 if defect=="rounding" else 2
    skipped=[]
    with pytest.raises(ValueError):
        native._grid(table,101,native._rect(table))
    def read():
        return native._grid(table,101,native._rect(table),excluded=skipped,review_only=True)
    if defect and defect!="rounding":
        with pytest.raises(ValueError):
            read()
    else:
        assert read()==(["Item","Quantity"],[["Copper","(null)"]],True)
        assert skipped and not desk.clicks


def test_real_blank_records_are_neither_deleted_nor_promoted_to_editors(desk):
    _clipped(desk, populated=True)
    desk.rows[1].patterns[native._LEGACY].Value = "(null);(null)"
    table = _table(desk)
    assert table["complete"] and table["rows"] == [["Alpha", "0007"], ["(null)", "(null)"]]


def test_hidden_suffix_with_independently_declared_headers_and_a_plain_email_caption(desk):
    _clipped(desk, omitted=True)
    extra = _legacy(Node("HeaderControl", "Email", (530, 130, 635, 150)), 25, "Email")
    extra.IsOffscreen = True
    desk.grid.patterns[native._GRID].ColumnCount = 3
    desk.headers.append(extra)
    result = _table(desk)
    assert result["complete"] and result["headers"] == ["Item", "Quantity", "Email"]


@pytest.mark.parametrize("name", [
    "ＩＴＥＭ", "Password", "银行", "Amount", "单价", "Currency", "USD", "总计", "Send Email",
])
def test_duplicate_sensitive_and_monetary_headers_are_rejected_even_if_not_in_tree(desk, name):
    _clipped(desk, omitted=True)
    desk.headers[1].Name = name
    _legacy(desk.headers[1], 25, name)
    assert not _table(desk)["complete"]


@pytest.mark.parametrize("value", ["Password", "Bank Account", "￥100", "$3.55"])
def test_protected_values_are_never_exposed_even_under_a_neutral_caption(desk, value):
    _clipped(desk, populated=True)
    desk.cells[1].patterns[native._VALUE].Value = desk.cells[1].patterns[native._LEGACY].Value = value
    desk.rows[0].patterns[native._LEGACY].Value = f"Alpha;{value}"
    result = _table(desk)
    assert not result["complete"] and result["rows"] == []


def test_final_row_header_query_cannot_replace_an_omitted_column_after_validation(desk):
    _clipped(desk, omitted=True)
    pattern = desk.grid.patterns[native._TABLE]
    count = 0

    def row_headers():
        nonlocal count
        count += 1
        if count == 2:
            desk.headers[-1].Name = "Different"
            _legacy(desk.headers[-1], 25, "Different")
        return [desk.rows[0].children[0]]

    pattern.GetRowHeaders = row_headers
    assert not _table(desk)["complete"]


@pytest.mark.parametrize("defect", [
    "heading_gap", "hidden_inside", "hidden_first", "wrong_column_role", "missing_column", "password",
    "wrong_owner", "row_header", "column_name", "nonblank", "marker", "overlap", "table_role",
    "foreign", "missing_value", "missing_legacy", "wrong_span", "missing_visible", "row_count",
    "truncated_viewport", "foreign_declared_row", "absent_declared_row", "malformed_heading",
    "outside_row", "private_hint", "protected_cell", "overlap_bar",
])
def test_incomplete_or_conflicting_evidence_cannot_certify_empty_ledger(desk, defect):
    _clipped(desk, omitted=True)
    grid, header, first, line = desk.grid, desk.headers[-1], desk.cells[0], desk.rows[0]
    if defect == "heading_gap":
        header.BoundingRectangle.left += 50
    elif defect == "hidden_inside":
        header.BoundingRectangle.right = 350
    elif defect == "hidden_first":
        desk.headers[0].IsOffscreen = True
    elif defect == "wrong_column_role":
        header.patterns[native._LEGACY].Role = 26
    elif defect == "missing_column":
        desk.headers.pop()
    elif defect == "password":
        header.IsPassword = True
    elif defect == "wrong_owner":
        owner = copy(grid)
        owner.NativeWindowHandle = 909
        first.patterns[native._ITEM].ContainingGrid = owner
    elif defect == "row_header":
        line.children[0].patterns[native._LEGACY].Role = 25
    elif defect == "column_name":
        header.patterns[native._LEGACY].Value = "other"
    elif defect == "nonblank":
        first.patterns[native._VALUE].Value = first.patterns[native._LEGACY].Value = "data"
    elif defect == "marker":
        line.patterns[native._LEGACY].Value = "(null)"
    elif defect == "overlap":
        header.BoundingRectangle.top = 149
    elif defect == "table_role":
        grid.patterns[native._LEGACY].Role = 26
    elif defect == "foreign":
        header.ProcessId += 1
    elif defect == "missing_value":
        del first.patterns[native._VALUE]
    elif defect == "missing_legacy":
        del first.patterns[native._LEGACY]
    elif defect == "wrong_span":
        first.patterns[native._ITEM].ColumnSpan = 2
    elif defect == "missing_visible":
        line.children[0].next = None
    elif defect == "row_count":
        grid.patterns[native._GRID].RowCount += 1
    elif defect == "truncated_viewport":
        grid.children[0].BoundingRectangle.right = line.BoundingRectangle.right = 300
    elif defect == "foreign_declared_row":
        alternate = copy(line.children[0])
        alternate.ProcessId += 1
        grid.patterns[native._TABLE].GetRowHeaders = lambda: [alternate]
    elif defect == "absent_declared_row":
        grid.patterns[native._TABLE].GetRowHeaders = lambda: []
    elif defect == "malformed_heading":
        grid.children[0].patterns[native._LEGACY].Value = "Different"
    elif defect == "outside_row":
        line.BoundingRectangle.left = 145
    elif defect == "private_hint":
        header.HelpText = "Password"
    elif defect == "protected_cell":
        first.IsPassword = True
    elif defect == "overlap_bar":
        line.next = Node("ScrollBarControl", "", (112, 170, 498, 243))
    assert not _table(desk)["complete"]


@pytest.mark.parametrize("defect", [
    "vertical", "bar_over_row", "changed_data", "width", "aggregate", "moved_column", "hwnd", "bar_removed",
])
def test_clipped_cells_must_remain_stable_and_vertically_visible(desk, defect):
    _clipped(desk, populated=True)
    bar = desk.rows[-1].next
    pattern = desk.grid.patterns[native._GRID]
    count = 0

    def headers():
        nonlocal count
        count += 1
        if count == 2:
            if defect == "vertical":
                bar.BoundingRectangle.left = 480
                bar.BoundingRectangle.top = 125
            elif defect == "bar_over_row":
                bar.BoundingRectangle.top = 180
            elif defect == "changed_data":
                cell = desk.cells[1]
                cell.patterns[native._LEGACY].Value = cell.patterns[native._VALUE].Value = "0008"
                desk.rows[0].patterns[native._LEGACY].Value = "Alpha;0008"
            elif defect == "width":
                pattern.ColumnCount += 1
            elif defect == "aggregate":
                desk.rows[0].patterns[native._LEGACY].Value = "Alpha;0008"
            elif defect == "moved_column":
                for item in (desk.headers[-1], desk.cells[1], desk.cells[-1]):
                    item.BoundingRectangle.right += 12
            elif defect == "hwnd":
                desk.grid.NativeWindowHandle += 1
            elif defect == "bar_removed":
                desk.rows[-1].next = None
        return desk.headers

    pattern.GetColumnHeaders = headers
    assert not _table(desk)["complete"]
