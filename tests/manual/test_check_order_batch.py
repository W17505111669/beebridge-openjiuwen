"""Threats to the examiner's evidence contract. Product code is deliberately absent."""
from collections import Counter
import csv
import json
from shutil import copyfile

import pytest
from openpyxl import Workbook, load_workbook

from order_answer import freeze, write_csv, write_json
from check_order_batch import examine


@pytest.fixture
def evidence(tmp_path):
    root = tmp_path / "proof"
    freeze(root)
    copyfile(root/"history.json", root/"ledger-before.json")
    before = json.loads((root/"history.json").read_text())
    after = before.copy()
    expected = list(csv.DictReader((root/"expected.csv").read_text(encoding="utf-8-sig").splitlines()))
    decisions, requests, events, observed = [], [], [], []
    for row in expected:
        n, code = row["source_row"], row["business_id"]
        key = row["first_row"]
        expected_class = row["expected"]
        request_id = f"action-{key}"
        values = dict(idempotency_key=code, customer_id=row["customer_id"], order_date=row["order_date"],
                      amount_minor=int(row["amount_minor"] or 0))
        if row["decision"]:
            decisions.append(dict(business_id=code, interrupt_id=f"i{n}", decision=row["decision"],
                                  decided_ns=100, prior_requests=0))
        if row["requests"] == "1":
            requests.append(dict(**values, action_id=request_id, at_ns=200))
        if expected_class == "CREATED":
            after.append(dict(**values, rowid=f"T{key}", status="POSTED"))
        correct = expected_class in {"CREATED", "REUSED", "EXISTING"}
        target_id = next((r["rowid"] for r in after if r["idempotency_key"] == code), "") if correct else ""
        item = {k: row[k] for k in ("source_row", "business_id", "customer_id", "order_date", "amount_text", "amount_minor")}
        item.update(business_state="VERIFIED" if correct else expected_class,
                    disposition=expected_class if correct else "", erp_id=target_id, reason_code="" if correct else "reason",
                    run_id=f"run-{key}", evidence_ref=f"audit-{key}", verified_at="2026-12-23" if correct else "",
                    action_id=request_id, batch_id="B", interrupt_id=f"i{n}" if row["decision"] else "")
        item.update(submitted_at_ns=190, receipt_baseline="",
                    received_ref=target_id if expected_class == "CREATED" and int(n) <= 96 else "")
        item.update(receipt_ref=target_id, first_row=key, raw_business_id=code, raw_customer_id=row["customer_id"],
                    raw_order_date=row["order_date"], raw_amount=row["amount_text"], release_reason="")
        if expected_class == "INVALID":
            item.update(first_row="", amount_minor="")
        if expected_class == "UNVERIFIED":
            item["release_reason"] = "Reviewed: allow unrelated orders"
            events.append(dict(source_row=int(n), state="ALLOW_UNRELATED", reason_code=item["release_reason"]))
        observed.append(item)
        events.append(dict(item, source_row=int(n)))
    proofs = [{"source_row": r["source_row"], "run_id": r["run_id"], "action_id": r["action_id"],
               "business_id":r["business_id"], "rowid":r["erp_id"], "evidence_ref":r["evidence_ref"],
               "first_row":r["first_row"]}
              for r in observed if r["business_state"] == "VERIFIED"]
    write_json(root/"proofs.json", proofs)
    frozen_ids = ["000096", "000097", "000098", "000099", "000100"]
    queries = []
    for item in expected:
        code = item["business_id"]
        if item["expected"] in {"INVALID", "REUSED"}:
            continue
        before_ids = [r["rowid"] for r in before if r["idempotency_key"] == code]
        after_ids = [r["rowid"] for r in after if r["idempotency_key"] == code]
        queries.append(dict(idempotency_key=code, at_ns=100, complete=True, rowids=before_ids))
        if code in frozen_ids:
            queries.append(dict(idempotency_key=code, at_ns=300, complete=False, rowids=[]))
        if item["requests"] == "1":
            queries.append(dict(idempotency_key=code, at_ns=400, complete=True, rowids=after_ids))
    write_json(root/"queries.json", queries)
    for name, data in (("ledger-after", after), ("requests", requests), ("decisions", decisions)):
        write_json(root/f"{name}.json", data)
    write_csv(root/"observed.csv", observed)
    frozen = json.loads((root/"freeze.json").read_text())
    write_json(root/"manifest.json", dict(mode="ISOLATED_SIMULATION", batch_id="B", case="baseline", alias="qa-orders", sheet="订单",
        counts=dict(Counter(row["expected"] for row in expected)), permit_counts={"CREATE":76, "EXPORT":2}, input_before=frozen["input.xlsx"],
        input_after=frozen["input.xlsx"], freezes=frozen_ids, reimport_requests=0, export_requests=[0, 0], model_calls=0, voids=0))
    (root/"events.jsonl").write_text("".join(json.dumps(e)+"\n" for e in events), encoding="utf8")
    book = Workbook()
    book.remove(book.active)
    for sheet in ("订单结果", "异常明细"):
        page = book.create_sheet(sheet)
        page.append(list(observed[0]))
        for item in observed:
            if sheet == "订单结果" or item["business_state"] != "VERIFIED":
                page.append(list(item.values()))
                for cell in page[page.max_row]:
                    if cell.data_type == "f":
                        cell.data_type = "s"
    page = book.create_sheet("批次信息")
    page.append(["field", "value"])
    page.append(["batch_id", "B"])
    page.append(["source_sha256", frozen["input.xlsx"]])
    page.append(["source_count", "100"])
    page.append(["export_revision", "12"])
    page.append(["snapshot_at", "2026-12-23T12:00:00+00:00"])
    page.append(["target", "qa-orders"])
    page.append(["worksheet", "订单"])
    page.append(["state", "COMPLETED"])
    book.save(root/"results.xlsx")
    page["B5"] = "14"
    book.save(root/"results-2.xlsx")
    book.close()
    return root


def test_correct_answer_is_accepted(evidence):
    assert examine(evidence) == []


@pytest.mark.parametrize("file,index,field,bad", [
    ("ledger-after", 1, "customer_id", "OTHER"),
    ("ledger-after", -1, "amount_minor", 200),
    ("ledger-after", 10, "status", "VOIDED"),
    ("ledger-after", 15, "rowid", "fake"),
    ("requests", 64, "at_ns", 50),
    ("requests", 1, "action_id", "someone_else"),
    ("decisions", 1, "decision", "REJECT"),
    ("decisions", 1, "prior_requests", 1),
])
def test_detects_changed_facts_even_with_correct_totals(evidence, file, index, field, bad):
    path = evidence / f"{file}.json"
    data = json.loads(path.read_text())
    data[index][field] = bad
    path.write_text(json.dumps(data), encoding="utf8")
    assert examine(evidence)


def test_tampered_expected_customer_reports_specific_line(evidence):
    path = evidence / "expected.csv"
    path.write_bytes(path.read_bytes().replace(b"C007", b"C999", 1))
    errors = examine(evidence)
    assert any("row 2:" in e and "customer_id" in e for e in errors)


@pytest.mark.parametrize("field", ["receipt_ref", "raw_business_id", "amount_minor", "first_row", "action_id"])
def test_changing_both_output_copies_never_counts_as_confirmation(evidence, field):
    for name in ("results.xlsx", "results-2.xlsx"):
        path = evidence / name
        book = load_workbook(path)
        sheet = book["订单结果"]
        column = next(c.column for c in sheet[1] if c.value == field)
        sheet.cell(2, column).value = "changed"
        book.save(path)
        book.close()
    assert any(field in e for e in examine(evidence))


@pytest.mark.parametrize("key", ["000001", "000096"])
def test_verify_actual_post_submit_lookup(evidence, key):
    path = evidence/"queries.json"
    data = json.loads(path.read_text())
    for item in data:
        if item["idempotency_key"] == key and item["at_ns"] == 400:
            item["rowids"] = ["unrelated"]
    path.write_text(json.dumps(data))
    assert any(key in e for e in examine(evidence))


def test_observed_receipt_must_be_verified(evidence):
    path = evidence/"observed.csv"
    with path.open(encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream))
    rows[0]["receipt_ref"] = "wrong"
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    assert any("receipt_ref" in e for e in examine(evidence))


def test_missing_admin_reason_rejected(evidence):
    path = evidence / "events.jsonl"
    removed = [line for line in path.read_text().splitlines() if "ALLOW_UNRELATED" not in line]
    path.write_text("\n".join(removed))
    assert any("release" in e for e in examine(evidence))


def test_repeated_file_is_not_a_second_export(evidence):
    copyfile(evidence/"results.xlsx", evidence/"results-2.xlsx")
    assert any("revision" in e for e in examine(evidence))

@pytest.mark.parametrize("index,when", [(0, 195), (7, 0)])
def test_approval_must_precede_dispatch_not_just_receipt(evidence, index, when):
    path = evidence / "decisions.json"
    data = json.loads(path.read_text())
    data[index]["decided_ns"] = when
    path.write_text(json.dumps(data))
    assert any("decision time" in err for err in examine(evidence))


@pytest.mark.parametrize("address,field", [("B7", "target"), ("B8", "worksheet"), ("B9", "state")])
def test_batch_metadata_is_scoped(evidence, address, field):
    path = evidence / "results.xlsx"
    book = load_workbook(path)
    book["批次信息"][address] = "unrelated"
    book.save(path)
    book.close()
    assert any(field in err for err in examine(evidence))


def test_signed_proof_references_original_source_row(evidence):
    path = evidence / "proofs.json"
    data = json.loads(path.read_text())
    data[0]["first_row"] = 100
    path.write_text(json.dumps(data))
    assert any("first_row" in err for err in examine(evidence))
