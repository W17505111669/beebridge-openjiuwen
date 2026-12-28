"""Read-only native evidence from one synthetic, already materialized WinForms grid."""
from copy import copy
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import nocode_native as native
from test_horizontal_ledger import _business_columns
from test_nocode_grid_controls import Node, desk as desk
from test_win_register_grid import _legacy, _register


def _read(desk):
    unread = []
    headers, rows, complete = native._grid(
        desk.grid, 101, native._rect(desk.grid), excluded=unread, review_only=True,
    )
    assert complete
    assert not desk.clicks
    return headers, rows, unread


def _materialize_column(desk, header="ID"):
    _business_columns(desk, hidden=header)
    heading = desk.grid.children[0]
    heading.add(desk.headers[-1])
    for r, line in enumerate(desk.rows):
        value = "(null)" if r else "R-017"
        _, top, _, bottom = native._rect(line)
        cell = _legacy(Node("EditControl", header + " " + line.Name, (480, top, 620, bottom)), 29, value)
        cell.IsOffscreen = True
        cell.patterns[native._ITEM] = SimpleNamespace(
            ContainingGrid=desk.grid, Row=r, Column=2, RowSpan=1, ColumnSpan=1,
        )
        cell.patterns[native._VALUE] = SimpleNamespace(Value=value)
        line.add(cell)
        if not r:
            line.patterns[native._LEGACY].Value += ";" + value


@pytest.mark.parametrize("header", ["ID", "Region"])
def test_corroborated_hidden_values_available_only_in_review(desk, header):
    _materialize_column(desk, header)
    assert _read(desk) == (["Item", "Quantity", header], [["Alpha", "0007", "R-017"]], [])
    with pytest.raises(ValueError):
        native._grid(desk.grid, 101, native._rect(desk.grid), excluded=[])


def test_an_unexposed_column_is_still_explicitly_unread(desk):
    _business_columns(desk)
    assert _read(desk) == (["Item", "Quantity"], [["Alpha", "0007"]], ["ID"])
    desk.rows[0].patterns[native._LEGACY].Value += ";R-017"
    with pytest.raises(ValueError):
        _read(desk)


@pytest.mark.parametrize("defect", [
    "owner", "column", "row", "password", "heading", "aggregate", "mismatch", "role",
    "sensitive", "missing", "shows_inside", "drift",
])
def test_hidden_column_requires_independent_stable_cell_evidence(desk, defect):
    _materialize_column(desk)
    line = desk.rows[0]
    cell = line.children[-1]
    item = cell.patterns[native._ITEM]
    if defect == "owner":
        item.ContainingGrid = copy(desk.grid)
        item.ContainingGrid.NativeWindowHandle = 55
    if defect == "column":
        item.Column = 1
    if defect == "row":
        item.Row = 1
    if defect == "password":
        cell.IsPassword = True
    if defect == "heading":
        desk.headers[-1].patterns[native._LEGACY].Name = "Other"
    if defect == "aggregate":
        line.patterns[native._LEGACY].Value = "Alpha;0007"
    if defect == "mismatch":
        cell.patterns[native._VALUE].Value = "Different"
    if defect == "role":
        cell.patterns[native._LEGACY].Role = 28
    if defect == "sensitive":
        cell.HelpText = "Password"
    if defect == "missing":
        line.children[-2].next = None
    if defect == "shows_inside":
        cell.IsOffscreen = False
    if defect == "drift":
        reads = iter(["R-017", "R-018"])

        def columns():
            value = next(reads)
            cell.patterns[native._VALUE].Value = cell.patterns[native._LEGACY].Value = value
            line.patterns[native._LEGACY].Value = "Alpha;0007;" + value
            return desk.headers

        desk.grid.patterns[native._TABLE].GetColumnHeaders = columns
    with pytest.raises(ValueError):
        _read(desk)


def test_extra_native_identifier_is_paired_with_business_rows_only_when_untyped():
    headers = ["Item", "Record ID", "Quantity"]
    rows = [["Alpha", "R-042", "0007"], ["Beta", "R-001", "0002"], ["(null)"] * 3]
    assert native.review_columns(headers, rows, 2) == (
        ["Item", "Quantity"], [["Alpha", "0007"], ["Beta", "0002"], ["(null)", "(null)"]],
        "Record ID", ["R-042", "R-001", "(null)"],
    )
    assert native.review_columns(headers, rows, 3) == (headers, rows, "", [])


@pytest.mark.parametrize(("headers", "rows"), [
    (["Item", "Group ID"], [["A", "3"]]),
    (["ID", "Row ID"], [["1", "2"]]),
    (["Item", "ID"], [["A", ""]]),
    (["Item", "ID"], [["A", "(null)"]]),
    (["Item", "ID"], [["A", "3"], ["B", "3"]]),
    (["Item", "ID"], [["A", "3"], ["B", "３"]]),
    (["Item", "ID"], [["A"]]),
    (["Item", "ID"], [["", "7"]]),
])
def test_ambiguous_projection_cannot_drop_an_unknown_field_or_make_up_a_key(headers, rows):
    with pytest.raises(ValueError):
        native.review_columns(headers, rows, 1)


def _pages(desk):
    _register(desk)
    table = desk.grid
    table.BoundingRectangle.bottom = 175
    provider = table.patterns[native._TABLE]
    provider.GetItem = lambda *_: pytest.fail("unsafe provider call")
    provider.GetRowHeaders = lambda: [r.children[0] for r in desk.rows]
    for r, values in enumerate((("A", "3"), ("B", "7"))):
        line = desk.rows[r]
        line.patterns[native._LEGACY].Value = ";".join(values)
        for cell, value in zip(line.children[1:], values, strict=True):
            cell.patterns[native._VALUE].Value = cell.patterns[native._LEGACY].Value = value
        for node in [line, *line.children]:
            node.IsOffscreen = bool(r)
    table.add(Node("ScrollBarControl", "", (480, 126, 499, 174)))


def test_all_materialized_pages_are_read_under_one_native_owner(desk):
    _pages(desk)
    assert _read(desk) == (["Item", "Quantity"], [["A", "3"], ["B", "7"]], [])
    assert not native._grid(desk.grid, 101, native._rect(desk.grid))[2]


def test_offscreen_rows_and_columns_can_coexist_under_the_same_owner(desk):
    _materialize_column(desk)
    desk.grid.BoundingRectangle.right = 518
    desk.grid.BoundingRectangle.bottom = 193
    line = desk.rows[-1]
    line.IsOffscreen = True
    line.patterns[native._LEGACY].Value = "Beta;9;R-018"
    line.children[0].IsOffscreen = True
    for cell, value in zip(line.children[1:], ("Beta", "9", "R-018"), strict=True):
        cell.IsOffscreen = True
        cell.patterns[native._VALUE].Value = cell.patterns[native._LEGACY].Value = value
    line.next = Node("ScrollBarControl", "", (112, 175, 498, 192))
    line.next.next = Node("ScrollBarControl", "", (498, 127, 517, 175))
    headers, rows, unread = _read(desk)
    assert not unread
    assert native.review_columns(headers, rows, 2) == (
        ["Item", "Quantity"], [["Alpha", "0007"], ["Beta", "9"]], "ID", ["R-017", "R-018"],
    )


def test_header_query_cannot_discard_the_viewport_before_reading_pages(desk):
    _pages(desk)
    provider = desk.grid.patterns[native._TABLE]
    line = desk.rows[-1]
    bar = line.next

    def columns():
        line.next = bar
        return desk.headers

    def rows():
        line.next = None
        return [r.children[0] for r in desk.rows]

    provider.GetColumnHeaders = columns
    provider.GetRowHeaders = rows
    with pytest.raises(ValueError):
        _read(desk)


@pytest.mark.parametrize("defect", ["", "owner", "value", "aggregate", "header", "owner_name"])
def test_visible_system_id_requires_owner_and_both_native_values_even_without_an_insertion_row(desk, defect):
    desk.headers[1].Name = "ID"
    _pages(desk)
    desk.grid.BoundingRectangle.bottom = 245
    desk.rows[-1].next = None
    for node in [desk.rows[-1], *desk.rows[-1].children]:
        node.IsOffscreen = False
    cell = desk.cells[-1]
    if defect in ("owner", "owner_name"):
        owner = copy(desk.grid)
        if defect == "owner":
            owner.NativeWindowHandle = 4
        else:
            owner.AutomationId = "OtherTable"
        cell.patterns[native._ITEM].ContainingGrid = owner
    if defect == "value":
        del cell.patterns[native._VALUE]
    if defect == "aggregate":
        desk.rows[-1].patterns[native._LEGACY].Value = "B;12"
    if defect == "header":
        desk.headers[-1].patterns[native._LEGACY].Value = "Other"
    if defect:
        with pytest.raises(ValueError):
            _read(desk)
    else:
        assert _read(desk) == (["Item", "ID"], [["A", "3"], ["B", "7"]], [])


@pytest.mark.parametrize("defect", [
    "wrong_table", "wrong_header", "gap", "overlap", "visible_cell", "hidden_first", "lost_row",
    "duplicate_index", "changed_page", "extra_table", "missing_bar", "stale_aggregate",
])
def test_gaps_or_unrelated_pages_cannot_complete_a_register(desk, defect):
    _pages(desk)
    line = desk.rows[1]
    provider = desk.grid.patterns[native._TABLE]
    cell = desk.cells[-1]
    if defect == "wrong_table":
        owner = copy(desk.grid)
        owner.NativeWindowHandle = 4
        cell.patterns[native._ITEM].ContainingGrid = owner
    if defect == "wrong_header":
        provider.GetRowHeaders = lambda: [desk.rows[0].children[0]] * 2
    if defect in ("gap", "overlap"):
        for node in [line, *line.children]:
            node.BoundingRectangle.top += 6 if defect == "gap" else -6
    if defect == "visible_cell":
        cell.IsOffscreen = False
    if defect == "hidden_first":
        for node in [desk.rows[0], *desk.rows[0].children]:
            node.IsOffscreen = True
    if defect == "lost_row":
        desk.rows[0].next = line.next
    if defect == "duplicate_index":
        cell.patterns[native._ITEM].Row = 0
    if defect == "extra_table":
        desk.grid.add(Node("TableControl", "Other", (130, 180, 450, 206), 7))
    if defect == "missing_bar":
        line.next = None
    if defect == "stale_aggregate":
        line.patterns[native._LEGACY].Value = "B;53"
    if defect == "changed_page":
        reads = iter(["7", "3"])

        def headers():
            value = next(reads)
            cell.patterns[native._LEGACY].Value = cell.patterns[native._VALUE].Value = value
            line.patterns[native._LEGACY].Value = "B;" + value
            return [r.children[0] for r in desk.rows]

        provider.GetRowHeaders = headers
    try:
        observed = native._grid(desk.grid, 101, native._rect(desk.grid), excluded=[], review_only=True)
    except ValueError:
        return
    assert not observed[2]
