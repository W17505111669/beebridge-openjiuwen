"""Generate the independent synthetic trial defined in the master plan, section 5.

Never import this module from the service or the ERP adapter. Only the examiner
controls the answer, original workbook and simulator fault schedule.
"""
from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

from openpyxl import Workbook

MAPPING = {"business_id": "外部单号", "customer_id": "客户编码", "order_date": "订单日期", "amount": "含税金额"}
SHEET = "订单"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, obj):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(obj, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")


def write_csv(path, rows):
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _row(number):
    i = number - 75 if 76 <= number <= 80 else number
    minor = 12500 + i * 157
    if i == 60:
        minor = 4999999
    elif 61 <= i <= 70:
        minor = 5000000 + i - 61
    business = f"{i:06}"
    customer = f"C{(i * 7) % 101:03}"
    day = f"2026-12-{1 + (i - 1) % 23:02}"
    amount = f"{minor // 100}.{minor % 100:02}"
    if i == 86:
        business = ""
    if i == 87:
        customer = ""
    if i == 88:
        day = "2026-02-30"
    if i in (89, 90):
        amount, minor = ("0.001" if i == 89 else "=2+1"), ""
    expected = next(outcome for stop, outcome in (
        (66, "CREATED"), (70, "REJECTED_BLOCKED"), (75, "EXISTING"), (80, "REUSED"),
        (85, "REVIEW_REQUIRED"), (90, "INVALID"), (95, "FAILED"), (98, "CREATED"), (100, "UNVERIFIED"),
    ) if number <= stop)
    decision = "APPROVE" if 61 <= i <= 66 else "REJECT" if 67 <= i <= 70 else ""
    return dict(source_row=number + 1, business_id=business, customer_id=customer, order_date=day,
                amount_text=amount, amount_minor=minor, expected=expected, decision=decision,
                first_row=i + 1, requests=int(expected in ("CREATED", "FAILED", "UNVERIFIED")))


def freeze(directory: Path):
    """Refuse to refresh an existing answer after a run."""
    directory.mkdir(parents=True, exist_ok=False)
    answers = [_row(i) for i in range(1, 101)]
    book = Workbook()
    sheet = book.active
    sheet.title = SHEET
    sheet.append(list(MAPPING.values()))
    for item in answers:
        sheet.append([item["business_id"] or None, item["customer_id"] or None,
                      item["order_date"], item["amount_text"]])
    book.save(directory / "input.xlsx")
    book.close()
    history = []
    for seq, i in enumerate((*range(71, 76), *range(81, 86)), start=1):
        row = answers[i-1]
        history.append(dict(rowid=f"H-{seq:05}", idempotency_key=row["business_id"],
                            customer_id=f"OLD-{i}" if i in (81, 83, 85) else row["customer_id"],
                            order_date=row["order_date"], amount_minor=row["amount_minor"] + int(i in (82, 84)),
                            status="POSTED"))
    faults = {answers[i-1]["business_id"]: "REJECT" if i <= 95 else
              "LOST_SAVED" if i <= 98 else "LOST_NOT_SAVED" for i in range(91, 101)}
    write_csv(directory / "expected.csv", answers)
    write_json(directory / "history.json", history)
    write_json(directory / "faults.json", faults)
    files = ("input.xlsx", "expected.csv", "history.json", "faults.json")
    write_json(directory / "freeze.json", {name: sha(directory / name) for name in files})


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Create a new synthetic 100-order trial, once.")
    parser.add_argument("directory", type=Path)
    freeze(parser.parse_args().directory)
