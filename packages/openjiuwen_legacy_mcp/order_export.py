"""Text-safe Excel snapshots. No source workbook, ERP adapter or model needed."""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from . import intent, operation_store as store

_COLUMNS = (
    "source_row", "business_id", "customer_id", "order_date", "amount_text",
    "business_state", "disposition", "erp_id", "reason_code", "advice",
    "run_id", "evidence_ref", "verified_at", "receipt_ref", "received_ref",
    "action_id", "first_row", "raw_business_id", "raw_customer_id", "raw_order_date",
    "raw_amount", "amount_minor", "error", "interrupt_id", "updated_at", "release_reason",
)
_ADVICE = {
    "UNVERIFIED": "仅查账核对，禁止重投", "SENDING": "等待回读，仅查账核对",
    "INVALID": "核对原表字段", "EXCLUDED": "确认隐藏行范围", "WAIT_FIRST": "查看首行结果",
    "PENDING_APPROVAL": "请转审批中心", "FAILED": "核对拒收原因", "REJECTED_BLOCKED": "查看驳回决定",
    "APPROVED_WAITING": "已批准，等待原批次执行",
    "CANCELLED": "已取消", "REVIEW_REQUIRED": "人工核对订单及目标记录", "VERIFIED": "核验完成",
}
_META = ("batch_id", "target", "worksheet", "source_sha256", "source_count", "state", "export_revision", "snapshot_at")


def _values(row: dict) -> list:
    raw = row.get("raw") or {}
    order = row.get("order") or {}
    data = {**row, **order, **{"raw_" + key: value for key, value in raw.items()}}
    for key in ("business_id", "customer_id", "order_date"):
        data.setdefault(key, raw.get(key))
    data.setdefault("amount_text", raw.get("amount"))
    data.setdefault("advice", _ADVICE.get(row["business_state"], "查看批次进度"))
    return [data.get(key) for key in _COLUMNS]


def _append(sheet, number, values):
    for col, value in enumerate(values, start=1):
        if value is None:
            continue
        if _COLUMNS[col - 1] not in {"source_row", "first_row", "amount_minor"}:
            value = str(value)
        if isinstance(value, str) and len(value) > 32767:
            raise ValueError("Cell exceeds Excel text limit")
        cell = sheet.cell(number, col, value)
        if isinstance(value, str):
            # Preserve even formulas, error literals and leading zeroes as literal text.
            cell.data_type = "s"


def _book(rows, snapshot):
    book = Workbook()
    results = book.active
    results.title = "订单结果"
    errors = book.create_sheet("异常明细")
    for page in book:
        page.append(_COLUMNS)
        page.freeze_panes = "B2"
        for i, name in enumerate(_COLUMNS, 1):
            width = {"source_row": 13, "advice": 32, "evidence_ref": 68, "error": 42}.get(name, 22)
            if name.endswith("_at") or name in ("run_id", "action_id", "interrupt_id"):
                width = 36
            page.column_dimensions[get_column_letter(i)].width = width
    error_row = 1
    for number, row in enumerate(sorted(rows, key=lambda item: item["source_row"]), 2):
        values = _values(row)
        _append(results, number, values)
        if row["business_state"] != "VERIFIED":
            results.cell(number, 6).fill = PatternFill("solid", fgColor="FFE4C1")
            error_row += 1
            _append(errors, error_row, values)
    if snapshot:
        page = book.create_sheet("批次信息")
        page.append(["field", "value"])
        page.column_dimensions["A"].width = 24
        page.column_dimensions["B"].width = 72
        for number, key in enumerate(_META, 2):
            _append(page, number, [key, snapshot[key]])
    for page in book:
        page.auto_filter.ref = page.dimensions
        for cell in page[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="983E14" if page is errors else "165856")
    return book


def export_rows(source: Path, dest: Path, rows: list[dict]) -> Path:
    """Never open the original. In the HTTP flow only its digest and row data were retained."""
    if source.resolve() == dest.resolve():
        raise FileExistsError(dest)
    publish(dest, rows)
    return dest


def publish(dest: Path, rows: list[dict], *, snapshot: dict | None = None) -> str:
    if dest.exists():
        raise FileExistsError(dest)
    numbers = [row["source_row"] for row in rows]
    if (any(type(n) is not int or n < 1 for n in numbers) or len(set(numbers)) != len(rows)
            or (snapshot and len(rows) != snapshot["source_count"])):
        raise ValueError("Mismatched source rows")
    book = _book(rows, snapshot)
    with NamedTemporaryFile(dir=dest.parent, suffix=".xlsx", delete=False) as stream:
        tmp = Path(stream.name)
    try:
        book.save(tmp)
        expected = sha256(tmp.read_bytes()).digest()
        # rename is exclusive on Windows. On POSIX link publishes atomically without replacement.
        if os.name == "nt":
            tmp.rename(dest)
        else:
            os.link(tmp, dest)
        if sha256(dest.read_bytes()).digest() != expected:
            raise OSError("Published file differs from the prepared snapshot")
    finally:
        tmp.unlink(missing_ok=True)
    return expected.hex()


def file_key(bid: str, ref: str) -> store.Key:
    if not re.fullmatch("[a-f0-9]{32}", bid) or not re.fullmatch(r"r[1-9][0-9]{0,18}-[a-f0-9]{32}\.xlsx", ref):
        raise KeyError("Unknown file")
    return intent.identity("local", "order-batch:" + bid, "EXPORT", ref)


def output_dir(runtime: Path) -> Path:
    directory = runtime.resolve() / "order-exports"
    if directory.resolve() != directory:
        raise OSError("Invalid export directory")
    return directory


def read_export(db: Path, bid: str, ref: str) -> bytes:
    record = store.inspect_operation(db, file_key(bid, ref))
    if not record or record["state"] != "VERIFIED":
        raise KeyError(ref)
    path = output_dir(db.parent) / ref
    if path.is_symlink() or not path.is_file():
        raise KeyError(ref)
    content = path.read_bytes()
    if sha256(content).hexdigest() != record["evidence_ref"]:
        raise KeyError(ref)
    return content
