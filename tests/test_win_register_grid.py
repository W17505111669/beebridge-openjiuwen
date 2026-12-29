"""WinForms exposes both real blank records and an insertion row as (null) cells."""
from copy import copy
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import nocode_native as native
from test_nocode_grid_controls import Node, desk as desk


def _legacy(node, role, value):
    node.patterns[native._LEGACY] = SimpleNamespace(Role=role, Name=node.Name, Value=value)
    return node


def _register(desk, *, chinese=False):
    grid = desk.grid
    grid.FrameworkId = "WinForm"
    grid.ClassName = "WindowsForms10.Window.8.app.0.host"
    _legacy(grid, 24, "")
    corner = _legacy(Node("HeaderControl", "Corner", (120, 130, 150, 150)), 25, "")
    top = _legacy(Node("CustomControl", "Top Row", (120, 130, 480, 150)), 28, "Top Row")
    for column in desk.headers:
        _legacy(column, 25, column.Name)
    top.add(corner, *desk.headers)
    top.next = desk.rows[0]
    grid.children.insert(0, top)
    for r, line in enumerate(desk.rows):
        name = ("行 " if chinese else "Row ") + str(r)
        line.Name = name
        _legacy(line, 28, "(null);(null)" if not r else ("(新建)" if chinese else "(Create New)"))
        header = _legacy(Node("HeaderControl", name, (120, 150 + r * 25, 150, 175 + r * 25)), 26, "")
        header.next = line.children[0]
        line.children.insert(0, header)
        for cell in line.children[1:]:
            cell.Name += ", Not sorted."
            cell.patterns[native._ITEM].ContainingGrid = grid
            _legacy(cell, 29, "(null)")


def _table(desk):
    screen = desk.driver.scan()
    assert all("cell" not in field for field in screen["controls"])
    table, = screen["tables"]
    return table


@pytest.mark.parametrize("chinese", [False, True])
def test_only_proven_insertion_row_is_excluded_and_real_blank_is_read_only(desk, chinese):
    _register(desk, chinese=chinese)
    result = _table(desk)
    assert result["complete"] and result["headers"] == ["Item", "Quantity"]
    assert result["rows"] == [["(null)", "(null)"]]
    assert not desk.clicks


def test_empty_register_with_only_one_insertion_row_is_complete(desk):
    _register(desk)
    desk.grid.patterns[native._GRID].RowCount = 1
    desk.rows[0].next = None
    desk.rows[0].patterns[native._LEGACY].Value = "(Create New)"
    result = _table(desk)
    assert result["complete"] and result["rows"] == []


@pytest.mark.parametrize("value", ["(Create New)", "(null)"])
def test_one_column_literal_record_is_retained_even_when_it_matches_the_row_marker(desk, value):
    _register(desk)
    desk.grid.patterns[native._GRID].ColumnCount = 1
    desk.headers.pop()
    desk.headers[0].next = desk.cells[0].next = desk.cells[2].next = None
    desk.rows[0].patterns[native._LEGACY].Value = value
    desk.cells[0].patterns[native._LEGACY].Value = desk.cells[0].patterns[native._VALUE].Value = value
    result = _table(desk)
    assert result["complete"] and result["rows"] == [[value]]


def test_insertion_row_cannot_be_removed_if_column_positions_change_during_scan(desk):
    _register(desk)
    shifted = _legacy(Node("HeaderControl", "Item", (155, 130, 250, 150)), 25, "Item")
    reads = iter([desk.headers, [shifted, desk.headers[1]]])
    desk.grid.patterns[native._TABLE].GetColumnHeaders = lambda: next(reads)
    assert not _table(desk)["complete"]


def test_grid_cell_coordinates_must_be_stable_while_proving_an_insertion_row(desk):
    _register(desk)
    reads = iter([1, 0])

    class ChangedIndex:
        ContainingGrid = desk.grid
        RowSpan = ColumnSpan = Column = 1

        @property
        def Row(self):
            return next(reads)

    desk.cells[-1].patterns[native._ITEM] = ChangedIndex()
    assert not _table(desk)["complete"]


@pytest.mark.parametrize("change", [
    "marker", "first_value", "hidden_cell", "owner", "hidden_row", "column_role",
    "replacement_pattern", "removed_cell", "new_scrollbar", "changed_heading",
])
def test_insertion_proof_must_still_hold_after_final_column_read(desk, change):
    _register(desk)
    reads = 0

    def headers():
        nonlocal reads
        reads += 1
        if reads == 2:
            cell = desk.cells[-1]
            if change == "marker":
                desk.rows[-1].patterns[native._LEGACY].Value = "(null);(null)"
            elif change == "first_value":
                desk.cells[0].patterns[native._VALUE].Value = "updated"
            elif change == "hidden_cell":
                cell.IsOffscreen = True
            elif change == "owner":
                cell.patterns[native._ITEM].ContainingGrid = None
            elif change == "hidden_row":
                desk.rows[0].IsOffscreen = True
            elif change == "column_role":
                desk.headers[0].patterns[native._LEGACY].Role = 43
            elif change == "replacement_pattern":
                cell.patterns[native._VALUE] = SimpleNamespace(Value="updated")
            elif change == "removed_cell":
                desk.cells[-2].next = None
            elif change == "new_scrollbar":
                desk.grid.add(Node("ScrollBarControl", "", (480, 130, 500, 240)))
            elif change == "changed_heading":
                desk.grid.children[0].BoundingRectangle.top += 10
        return desk.headers

    desk.grid.patterns[native._TABLE].GetColumnHeaders = headers
    assert not _table(desk)["complete"]


@pytest.mark.parametrize("attribute, value", [
    ("ControlTypeName", "ButtonControl"), ("FrameworkId", "Other"), ("ClassName", "Other"),
    ("IsOffscreen", True), ("IsPassword", True),
])
def test_same_pid_and_handle_do_not_prove_a_matching_grid_owner(desk, attribute, value):
    _register(desk)
    owner = copy(desk.grid)
    setattr(owner, attribute, value)
    desk.cells[-1].patterns[native._ITEM].ContainingGrid = owner
    assert not _table(desk)["complete"]


def test_matching_uia_owner_with_non_table_msaa_role_is_rejected(desk):
    _register(desk)
    owner = copy(desk.grid)
    owner.patterns = dict(desk.grid.patterns)
    _legacy(owner, 43, "")
    desk.cells[-1].patterns[native._ITEM].ContainingGrid = owner
    assert not _table(desk)["complete"]


@pytest.mark.parametrize("defect", [
    "nonblank", "unknown_marker", "duplicate", "wrong_row", "row_role", "no_record",
    "missing_row_heading", "row_heading_role", "row_heading_position", "missing_corner",
    "column_role", "column_mismatch", "table_role", "foreign_owner", "missing_value",
    "missing_msaa", "cell_role", "incomplete_first_row", "unrelated_framework",
    "hidden_heading", "scroll", "row_count", "wrong_index", "hidden_cell", "top_role",
    "nested_control", "sensitive_heading", "sensitive_legacy_name", "sensitive_legacy_description",
    "heading_below_records", "heading_over_record", "title_outside_heading", "corner_outside_heading",
])
def test_ambiguous_or_partially_visible_register_cannot_prove_completeness(desk, defect):
    _register(desk)
    grid, line, cell = desk.grid, desk.rows[-1], desk.cells[-1]
    heading, top = line.children[0], grid.children[0]
    record = line.patterns[native._LEGACY]
    if defect == "nonblank":
        cell.patterns[native._LEGACY].Value = cell.patterns[native._VALUE].Value = "007"
    elif defect == "unknown_marker":
        record.Value = "(Add another)"
    elif defect == "duplicate":
        desk.rows[0].patterns[native._LEGACY].Value = "(Create New)"
    elif defect == "wrong_row":
        line.Name = record.Name = heading.Name = heading.patterns[native._LEGACY].Name = "Row 4"
    elif defect == "row_role":
        record.Role = 29
    elif defect == "no_record":
        del line.patterns[native._LEGACY]
    elif defect == "missing_row_heading":
        line.children.pop(0)
    elif defect == "row_heading_role":
        heading.patterns[native._LEGACY].Role = 25
    elif defect == "row_heading_position":
        heading.BoundingRectangle.top -= 10
    elif defect == "missing_corner":
        top.children.pop(0)
    elif defect == "column_role":
        desk.headers[0].patterns[native._LEGACY].Role = 26
    elif defect == "column_mismatch":
        top.children[0].next = _legacy(Node("HeaderControl", "Different", (150, 130, 250, 150)), 25, "Different")
        top.children[0].next.next = desk.headers[1]
    elif defect == "table_role":
        grid.patterns[native._LEGACY].Role = 28
    elif defect == "foreign_owner":
        cell.patterns[native._ITEM].ContainingGrid = Node("TableControl", "", (110, 125, 500, 245), 777)
    elif defect == "missing_value":
        del cell.patterns[native._VALUE]
    elif defect == "missing_msaa":
        del cell.patterns[native._LEGACY]
    elif defect == "cell_role":
        cell.patterns[native._LEGACY].Role = 26
    elif defect == "incomplete_first_row":
        del desk.cells[0].patterns[native._LEGACY]
    elif defect == "unrelated_framework":
        grid.FrameworkId = "Other"
    elif defect == "hidden_heading":
        heading.IsOffscreen = True
    elif defect == "scroll":
        grid.add(Node("ScrollBarControl", "", (480, 130, 500, 240)))
    elif defect == "row_count":
        grid.patterns[native._GRID].RowCount = 3
    elif defect == "wrong_index":
        cell.patterns[native._ITEM].Row = 0
    elif defect == "hidden_cell":
        cell.IsOffscreen = True
    elif defect == "top_role":
        top.patterns[native._LEGACY].Role = 26
    elif defect == "nested_control":
        heading.add(Node("ButtonControl", "Apply", (120, 175, 150, 200)))
    elif defect == "sensitive_heading":
        heading.AutomationId = "Password"
    elif defect == "sensitive_legacy_name":
        cell.patterns[native._LEGACY].Name = "Password"
    elif defect == "sensitive_legacy_description":
        cell.patterns[native._LEGACY].Description = "Password"
    elif defect == "heading_below_records":
        top.BoundingRectangle.top, top.BoundingRectangle.bottom = 205, 230
    elif defect == "heading_over_record":
        top.BoundingRectangle.bottom = 177
    elif defect == "title_outside_heading":
        top.BoundingRectangle.right = 290
    elif defect == "corner_outside_heading":
        top.BoundingRectangle.left = 135
    assert not _table(desk)["complete"]
