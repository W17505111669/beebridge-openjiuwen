"""Excel order preview, using only synthetic workbooks and isolated settings."""
import hashlib
import json
from datetime import date, datetime
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from packages.openjiuwen_legacy_mcp import order_sheet
from packages.openjiuwen_legacy_mcp.order_sheet import normalize

MAPPING = dict(business_id="外部单号", customer_id="客户编码", order_date="订单日期", amount="含税金额")
HEADERS = list(MAPPING.values())
ROW = ["0012", " C1 ", date(2026, 12, 1), "123.40"]


def workbook(tmp_path, *rows, headers=HEADERS, hidden=(), header_row=1):
    book = Workbook()
    ws = book.active
    ws.title = "订单"
    for i in range(1, header_row):
        ws.append(["说明", i])
    ws.append(headers)
    for row in rows:
        ws.append(row)
    for n in hidden:
        ws.row_dimensions[n].hidden = True
    extra = book.create_sheet("历史")
    extra.sheet_state = "veryHidden"
    extra.append(HEADERS)
    extra.append(ROW)
    path = tmp_path / "orders.xlsx"
    book.save(path)
    return path


def test_order_text_and_amount():
    x = dict(business_id="0012", customer_id="C1", order_date=date(2026, 12, 1), amount="123.40")
    assert normalize(x) == dict(business_id="0012", customer_id="C1", order_date="2026-12-01", amount_minor=12340)
    assert normalize(dict(x, customer_id=" 00 ", order_date=datetime(2026, 12, 1), amount=0.29)) == {
        "business_id": "0012", "customer_id": "00", "order_date": "2026-12-01", "amount_minor": 29,
    }
    for change in (
        {"business_id": 12}, {"business_id": " "}, {"customer_id": 8}, {"customer_id": " =C1"},
        {"amount": "0.001"}, {"amount": "=2+1"}, {"amount": "NaN"}, {"amount": 0},
        {"amount": None}, {"order_date": "2026-02-30"}, {"order_date": 45323},
    ):
        with pytest.raises(ValueError, match=next(iter(change))):
            normalize(dict(x, **change))


def test_parse_source_rows_and_preserve_raw_without_touching_original(tmp_path):
    path = workbook(
        tmp_path, ROW, [], ["A", "C1", "2026-12-01", "=2+1"], ["B", "#N/A", "2026-12-01", 123],
        [12, "C1", "2026-12-01", 50], ["C", "C1", "2026-02-30", 10], ["D", "C1", "2026-12-01", 0.001],
        ["E", "C1", "2026-12-01", 0.29], header_row=2,
    )
    before = path.read_bytes()
    rows = order_sheet.read_sheet(path, "订单", MAPPING, header_row=2)
    assert [row["source_row"] for row in rows] == [3, 5, 6, 7, 8, 9, 10]
    assert rows[0]["order"] == dict(business_id="0012", customer_id="C1", order_date="2026-12-01", amount_minor=12340)
    assert rows[0]["raw"]["customer_id"] == " C1 "
    assert rows[0]["raw"]["amount"] == "123.40"
    assert rows[0]["error"] is None
    assert rows[1]["raw"]["amount"] == "=2+1"
    for row, field in zip(rows[1:-1], ["amount", "customer_id", "business_id", "order_date", "amount"], strict=True):
        assert row["order"] is None and row["suggestion"] == "INVALID"
        assert field in row["error"]
    assert rows[-1]["order"]["amount_minor"] == 29
    assert path.read_bytes() == before
    path.rename(tmp_path / "closed.xlsx")  # Windows needs the source handle closed.


def test_duplicate_normalization_and_conflict_back_propagation(tmp_path):
    same = ["0012", "C1", "2026-12-01", 123.4]
    path = workbook(tmp_path, ROW, [], same, ["12", "C1", "2026-12-01", 123.4])
    rows = order_sheet.read_sheet(path, "订单", MAPPING)
    assert [r["suggestion"] for r in rows] == ["READY", "WAIT_FIRST", "READY"]
    assert rows[1]["first_row"] == 2
    for other in (["0012", "C2", "2026-12-01", 123.4], ["0012", "C1", "2026-12-01", 123.41]):
        path = workbook(tmp_path, ROW, same, other, same)
        rows = order_sheet.read_sheet(path, "订单", MAPPING)
        assert all(r["suggestion"] == "CONFLICT" and r["first_row"] == 2 and r["error"] for r in rows)


def test_hidden_worksheet_and_hidden_rows_require_explicit_opt_in(tmp_path):
    path = workbook(tmp_path, ROW, ["0012", "C2", "2026-12-01", 1], hidden=[3])
    visible = order_sheet.read_sheet(path, "订单", MAPPING)
    assert [r["suggestion"] for r in visible] == ["READY", "EXCLUDED"]
    assert visible[1]["source_row"] == 3 and visible[1]["order"] is None
    all_rows = order_sheet.read_sheet(path, "订单", MAPPING, include_hidden=True)
    assert [r["suggestion"] for r in all_rows] == ["CONFLICT", "CONFLICT"]
    hidden = order_sheet.read_sheet(path, "历史", MAPPING)
    assert hidden[0]["suggestion"] == "EXCLUDED"
    assert order_sheet.read_sheet(path, "历史", MAPPING, include_hidden=True)[0]["suggestion"] == "READY"
    with pytest.raises(ValueError):
        order_sheet.read_sheet(path, "订单", MAPPING, include_hidden="false")


@pytest.mark.parametrize("headers", [HEADERS + [" 客户编码 "], HEADERS[:-1], HEADERS[:-1] + ["=D1"]])
def test_bad_headers_fail_before_producing_orders(tmp_path, headers):
    with pytest.raises(ValueError, match="表头"):
        order_sheet.read_sheet(workbook(tmp_path, ROW, headers=headers), "订单", MAPPING)


@pytest.mark.parametrize("mapping", [{}, dict(MAPPING, extra="E"), dict(MAPPING, customer_id="外部单号")])
def test_bad_mapping_fails_before_producing_orders(tmp_path, mapping):
    with pytest.raises(ValueError, match="映射"):
        order_sheet.read_sheet(workbook(tmp_path, ROW), "订单", mapping)


def rewrite_sheet(path, old, new):
    """Some producers underreport worksheet dimensions. Test the physical rows too."""
    with ZipFile(path) as archive:
        contents = {name: archive.read(name) for name in archive.namelist()}
    part = "xl/worksheets/sheet1.xml"
    assert old in contents[part]
    contents[part] = contents[part].replace(old, new)
    with ZipFile(path, "w") as archive:
        for name, data in contents.items():
            archive.writestr(name, data)


@pytest.mark.parametrize("row,col,limit", [(1002, 1, "1000"), (1048576, 1, "1000"), (3, 51, "50")])
def test_reject_oversize_sparse_data_even_with_stale_dimensions(tmp_path, row, col, limit):
    from openpyxl import load_workbook
    path = workbook(tmp_path, ROW)
    wb = load_workbook(path)
    wb.active.cell(row, col, "extra")
    dimension = wb.active.calculate_dimension()
    wb.save(path)
    rewrite_sheet(path, dimension.encode(), b"A1:D2")
    with pytest.raises(ValueError, match=limit):
        order_sheet.read_sheet(path, "订单", MAPPING)


def test_allow_exact_limits_without_silently_truncating_rows(tmp_path):
    path = workbook(tmp_path, *([ROW] * 1000), headers=HEADERS + [None] * 45 + ["注释"])
    rewrite_sheet(path, b"A1:AX1001", b"A1:D2")
    rows = order_sheet.read_sheet(path, "订单", MAPPING)
    assert len(rows) == 1000 and rows[-1]["source_row"] == 1001


def test_unknown_cell_type_invalidates_only_its_row(tmp_path):
    path = workbook(tmp_path, ROW, ["ok", "C1", "2026-12-01", 30])
    rewrite_sheet(path, b'r="A2" t="inlineStr"', b'r="A2" t="unknown"')
    bad, good = order_sheet.read_sheet(path, "订单", MAPPING)
    assert bad["suggestion"] == "INVALID" and "business_id" in bad["error"]
    assert good["suggestion"] == "READY"


@pytest.mark.parametrize("index", ["-1", "0_1", "2", "bad"])
def test_bad_shared_string_reference_preserves_raw_index_and_next_order(tmp_path, index):
    path = workbook(tmp_path, [1, *ROW[1:]], [2, *ROW[1:]])
    with ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
        b"</Types>", b'<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-'
        b'officedocument.spreadsheetml.sharedStrings+xml"/></Types>',
    )
    parts["xl/sharedStrings.xml"] = (
        b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        b'<si><t>0012</t></si><si><t>unrelated</t></si></sst>'
    )
    sheet = "xl/worksheets/sheet1.xml"
    parts[sheet] = parts[sheet].replace(b'r="A2" t="n"><v>1', f'r="A2" t="s"><v>{index}'.encode())
    parts[sheet] = parts[sheet].replace(b'r="A3" t="n"><v>2', b'r="A3" t="s"><v>0')
    with ZipFile(path, "w") as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    bad, good = order_sheet.read_sheet(path, "订单", MAPPING)
    assert bad["source_row"] == 2 and bad["raw"]["business_id"] == index
    assert bad["suggestion"] == "INVALID" and bad["order"] is None and bad["error"] == "business_id"
    assert good["source_row"] == 3 and good["suggestion"] == "READY" and good["order"]["business_id"] == "0012"


@pytest.fixture
def console(tmp_path, monkeypatch):
    from apps.ops_console.backend import api
    monkeypatch.setattr(api, "RUNTIME_DIR", tmp_path / "runtime")
    monkeypatch.setenv("OPS_CONSOLE_API_KEY", "fixture-key")
    monkeypatch.setenv("BEEBRIDGE_LOCAL_NO_AUTH", "false")
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "true")
    monkeypatch.setenv("HIGH_AMOUNT_THRESHOLD", "123.40")
    with TestClient(api.app) as client:
        yield client


def post(client, content, *, filename="orders.xlsx", auth=True, **params):
    data = dict(worksheet="订单", mapping=json.dumps(MAPPING), target="test-erp")
    data.update(params)
    return client.post(
        "/api/order-batches/preview", data=data, files={"file": (filename, content)},
        headers={"X-API-Key": "fixture-key"} if auth else {},
    )


def test_preview_auth_policy_and_summary_without_creating_approvals(console, tmp_path, monkeypatch):
    from apps.ops_console.backend import api
    path = workbook(tmp_path, ROW, ROW, [], ["B", "C2", "2026-12-01", 123.39],
                    ["C", "C2", "2026-12-01", "=2+1"], ["D", "C2", "2026-12-01", 999], hidden=[7])
    content = path.read_bytes()
    before = api.CHECKPOINTER.list_all()
    assert post(console, content, auth=False).status_code == 401
    result = post(console, content)
    assert result.status_code == 200, result.text
    preview = result.json()
    assert preview["source_sha256"] == hashlib.sha256(content).hexdigest()
    assert preview["template_version"] and preview["preview_id"]
    assert preview["target"] == "test-erp" and preview["mapping"] == MAPPING
    assert preview["worksheet"] == "订单" and preview["header_row"] == 1 and not preview["include_hidden"]
    assert preview["excluded_sheets"] == ["历史"] and preview["hidden_rows"] == [7]
    assert [r["suggestion"] for r in preview["rows"]] == ["NEEDS_APPROVAL", "WAIT_FIRST", "READY", "INVALID", "EXCLUDED"]
    assert preview["counts"] == {"NEEDS_APPROVAL": 1, "WAIT_FIRST": 1, "READY": 1, "INVALID": 1, "EXCLUDED": 1}
    assert preview["rows"][0]["raw"]["amount"] == "123.40"
    assert preview["rows"][0]["order"]["amount_minor"] == 12340
    monkeypatch.setenv("HIGH_AMOUNT_THRESHOLD", "123.41")
    updated = post(console, content).json()
    assert updated["rows"][0]["suggestion"] == "READY"
    assert api.CHECKPOINTER.list_all() == before
    assert not list(api.RUNTIME_DIR.rglob("*.sqlite*")) and not list(api.RUNTIME_DIR.rglob("*.xlsx"))


def test_preview_id_binds_source_worksheet_mapping_header_visibility_and_target(console, tmp_path):
    path = workbook(tmp_path, HEADERS, ROW, hidden=[3])
    content = path.read_bytes()
    first = post(console, content).json()["preview_id"]
    assert post(console, content, filename="renamed.xlsx").json()["preview_id"] == first
    other_mapping = dict(MAPPING, business_id="客户编码", customer_id="外部单号")
    changed = workbook(tmp_path, HEADERS, ["B", *ROW[1:]], hidden=[3])
    assert post(console, changed.read_bytes()).json()["preview_id"] != first
    for params in (dict(target="other"), dict(worksheet="历史"), dict(mapping=json.dumps(other_mapping)),
                   dict(header_row="2"), dict(include_hidden="true")):
        result = post(console, content, **params)
        assert result.status_code == 200 and result.json()["preview_id"] != first


def test_preview_rejects_bad_or_oversized_input_before_returning_any_rows(console, tmp_path):
    content = workbook(tmp_path, ROW).read_bytes()
    for params in (dict(filename="orders.xlsm"), dict(worksheet="missing"), dict(target="  "),
                   dict(mapping="not-json"), dict(mapping="[]"), dict(header_row="0"),
                   dict(include_hidden="maybe"), dict(approved="true")):
        assert post(console, content, **params).status_code == 422
    assert post(console, b"broken").status_code == 422
    for size in [10 * 1024 * 1024 + 1, 11 * 1024 * 1024]:
        assert post(console, b"x" * size).status_code == 413
    too_wide = workbook(tmp_path, ROW + [None] * 46 + ["X"]).read_bytes()
    assert post(console, too_wide).status_code == 413


def test_hidden_by_default_rows_need_consent(tmp_path):
    path = workbook(tmp_path, ROW)
    rewrite_sheet(path, b"<sheetFormatPr ", b'<sheetFormatPr zeroHeight="1" ')
    rewrite_sheet(path, b'<row r="1"', b'<row r="1" hidden="0"')
    rows = order_sheet.read_sheet(path, "订单", MAPPING)
    assert rows[0]["suggestion"] == "EXCLUDED"


def test_hidden_required_columns_need_consent(tmp_path):
    path = workbook(tmp_path, ROW)
    rewrite_sheet(path, b"<sheetData>", b'<cols><col min="3" max="5" hidden="1"/></cols><sheetData>')
    with pytest.raises(ValueError, match="隐藏"):
        order_sheet.read_sheet(path, "订单", MAPPING)
    assert order_sheet.read_sheet(path, "订单", MAPPING, include_hidden=True)[0]["suggestion"] == "READY"


def test_invalid_peer_blocks_same_id_and_does_not_hide_its_validation_error(tmp_path):
    path = workbook(tmp_path, ["0012", "C2", "2026-12-01", "=1+2"], ROW, ROW)
    bad, first, second = order_sheet.read_sheet(path, "订单", MAPPING)
    assert bad["suggestion"] == "INVALID" and "amount" in bad["error"]
    assert first["suggestion"] == second["suggestion"] == "CONFLICT"


def test_malformed_cell_and_fractional_cent_do_not_round_to_valid_orders(tmp_path):
    path = workbook(tmp_path, ["A", "C", "2026-12-01", 123], ["B", "C", "2026-12-01", 456], ROW)
    rewrite_sheet(path, b"<v>123</v>", b"<v>123.000000000000001</v>")
    rewrite_sheet(path, b"<v>456</v>", b"<v>bad</v>")
    rows = order_sheet.read_sheet(path, "订单", MAPPING)
    assert [r["suggestion"] for r in rows] == ["INVALID", "INVALID", "READY"]
    assert [r["raw"]["amount"] for r in rows] == ["123.000000000000001", "bad", "123.40"]


def test_duplicate_json_keys_rejected(console, tmp_path):
    path = workbook(tmp_path, [12, "C", "2026-12-01", 123], ROW)
    ambiguous = '{"business_id":"other",' + json.dumps(MAPPING)[1:]
    assert post(console, path.read_bytes(), mapping=ambiguous).status_code == 422


def test_bad_numeric_ids_can_be_returned(console, tmp_path):
    path = workbook(tmp_path, [12, "C", "2026-12-01", 123], ROW)
    rewrite_sheet(path, b"<v>12</v>", b"<v>1e999</v>")
    preview = post(console, path.read_bytes()).json()
    assert [r["suggestion"] for r in preview["rows"]] == ["INVALID", "NEEDS_APPROVAL"]
    assert preview["rows"][0]["raw"]["business_id"] == "1e999"


def test_reject_disguised_macro_workbook_and_large_expanded_archive(tmp_path):
    path = workbook(tmp_path, ROW)
    with ZipFile(path, "a") as archive:
        archive.writestr("xl/vbaProject.bin", b"synthetic placeholder")
    with pytest.raises(ValueError, match="xlsx"):
        order_sheet.read_sheet(path, "订单", MAPPING)
    path = workbook(tmp_path, ROW)
    with ZipFile(path, "a", compression=ZIP_DEFLATED) as archive:
        with archive.open("padding.bin", "w") as padding:
            for _ in range(64):
                padding.write(b"x" * 1024 * 1024)
    with pytest.raises(ValueError, match="64 MiB"):
        order_sheet.read_sheet(path, "订单", MAPPING)
