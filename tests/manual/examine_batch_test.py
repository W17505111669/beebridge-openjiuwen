"""Check loss of individual trace elements in a complete acceptance package."""
import csv
import json

import pytest
from openpyxl import load_workbook
from test_check_order_batch import evidence as evidence
from check_order_batch import examine


@pytest.mark.parametrize("tab,column,value", [
    ("订单结果", "customer_id", "OTHER"), ("订单结果", "amount_text", "10.99"),
    ("订单结果", "erp_id", "OTHER"), ("订单结果", "business_state", "FAILED"),
    ("订单结果", "business_id", "=1+1"), ("订单结果", "source_row", 88),
    ("异常明细", "reason_code", ""), ("异常明细", "source_row", 5),
])
def test_changed_workbook_fails(evidence, tab, column, value):
    path = evidence / "results.xlsx"
    book = load_workbook(path)
    sheet = book[tab]
    cells = {cell.value:cell.column for cell in sheet[1]}
    sheet.cell(2, cells[column]).value = value
    book.save(path)
    book.close()
    assert examine(evidence)


@pytest.mark.parametrize("field,value", [
    ("voids", 1), ("export_requests", [0, 1]), ("input_after", "new"), ("model_calls", 1),
    ("reimport_requests", 1), ("mode", "LIVE"),
])
def test_violated_control_fails(evidence, field, value):
    path = evidence / "manifest.json"
    data = json.loads(path.read_text())
    data[field] = value
    path.write_text(json.dumps(data))
    assert examine(evidence)


@pytest.mark.parametrize("name", ["requests.json", "decisions.json", "ledger-after.json"])
def test_missing_and_duplicate_entries_with_equal_totals_fail(evidence, name):
    path = evidence / name
    rows = json.loads(path.read_text())
    rows[-1] = rows[-2]
    path.write_text(json.dumps(rows))
    assert examine(evidence)


def test_missing_events(evidence):
    path = evidence / "events.jsonl"
    lines = path.read_text(encoding="utf8").splitlines()
    path.write_text("\n".join(lines[1:]), encoding="utf8")
    assert any("row 2:" in e for e in examine(evidence))


def test_claimed_proofs_must_match_their_receipts(evidence):
    with (evidence/"observed.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    proofs = [{"source_row": r["source_row"], "run_id": r["run_id"], "action_id": r["action_id"],
               "business_id":r["business_id"], "rowid":r["erp_id"], "evidence_ref":r["evidence_ref"]}
              for r in rows if r["business_state"] == "VERIFIED"]
    proofs[0]["rowid"] = "WRONG-REF"
    (evidence/"proofs.json").write_text(json.dumps(proofs))
    assert any("rowid" in e for e in examine(evidence))


def test_missing_freeze_is_not_a_normal_run(evidence):
    path = evidence/"manifest.json"
    m = json.loads(path.read_text())
    m["freezes"] = []
    path.write_text(json.dumps(m))
    assert any("freeze" in e for e in examine(evidence))


@pytest.mark.parametrize("field,bad", [
    ("received_ref", "T999"), ("receipt_baseline", "T2"), ("submitted_at_ns", "201"),
])
def test_receipt_baseline_and_timing(evidence, field, bad):
    path = evidence / "observed.csv"
    with path.open(encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream))
    for index, row in enumerate(rows):
        row["received_ref"] = row["erp_id"] if row["disposition"] == "CREATED" and index < 95 else ""
        row["submitted_at_ns"] = "190"
        row["receipt_baseline"] = ""
    rows[0][field] = bad
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    assert any("row 2:" in e for e in examine(evidence))


def test_new_result_must_not_silently_lose_exceptions(evidence):
    book = load_workbook(evidence / "results.xlsx")
    book["异常明细"].delete_rows(3)
    book.save(evidence / "results-2.xlsx")
    book.close()
    assert any("results-2" in e for e in examine(evidence))


def test_a_missing_interruption_must_not_pass(evidence):
    path = evidence/"manifest.json"
    info = json.loads(path.read_text(encoding="utf8"))
    info.update(case="before", os_exit_code=71)
    path.write_text(json.dumps(info))
    assert any("interruption" in err for err in examine(evidence))


def test_batch_counters_are_checked_against_all_100_lines(evidence):
    path = evidence/"manifest.json"
    info = json.loads(path.read_text(encoding="utf8"))
    info["counts"] = {"CREATED": 79, "REVIEW_REQUIRED": 21}
    path.write_text(json.dumps(info))
    assert any("counts" in err for err in examine(evidence))
