"""Read-only Excel order preview. No target lookups or execution permissions."""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils import coordinate_to_tuple
from openpyxl.worksheet._reader import VALUE_TAG, WorkSheetParser
from openpyxl.xml.constants import ARC_CONTENT_TYPES, XLSM, XLSX, XLTM, XLTX
from openpyxl.xml.functions import fromstring

from .amounts import as_money
from .intent import digest

if TYPE_CHECKING:
    from .saga_checkpointer import PolicyEngine

FIELDS = ("business_id", "customer_id", "order_date", "amount")
MAX_FILE = 10 * 1024 * 1024
MAX_ROWS = 1000
MAX_COLUMNS = 50
TEMPLATE_VERSION = "order-header-v1"


class SheetError(ValueError):
    """Safe message for a rejected workbook or invalid mapping."""


class SheetLimit(SheetError):
    """Reject an oversized sheet in full, including sparse or hidden rows."""


def normalize(row: dict) -> dict:
    """Validate the four mapped values. Preserve text IDs and compute exact cents."""
    order = {}
    for key in ("business_id", "customer_id"):
        value = row.get(key)
        if not isinstance(value, str) or not value.strip() or value.lstrip().startswith("="):
            raise ValueError(key)
        order[key] = value.strip()

    day = row.get("order_date")
    if isinstance(day, datetime):
        day = day.date()
    if isinstance(day, str):
        try:
            day = date.fromisoformat(day)
        except ValueError:
            raise ValueError("order_date") from None
    if not isinstance(day, date):
        raise ValueError("order_date")
    order["order_date"] = day.isoformat()

    amount = row.get("amount")
    try:
        as_money(amount)
    except ValueError as exc:
        raise ValueError(f"amount: {exc}") from None
    order["amount_minor"] = int(Decimal(str(amount)) * 100)
    return order


class _OrderParser(WorkSheetParser):
    """openpyxl 3.1.5's read-only iterator drops hidden rows' metadata and trusts dimensions.

    Use its underlying parser to get physical rows and coordinates without padding.
    Retain the XML number for money, before binary float conversion can round it.
    """

    def parse_cell(self, element):
        number = element.findtext(VALUE_TAG)
        next_column = self.col_counter + 1
        try:
            # Python accepts negative subscripts and underscores in integers. Excel
            # shared strings must reference an existing entry by unsigned index.
            if element.get("t") == "s" and not (
                number and number.isascii() and number.isdecimal() and int(number) < len(self.shared_strings)
            ):
                raise ValueError("invalid shared string index")
            cell = super().parse_cell(element)
        except (ValueError, IndexError, TypeError, OverflowError):
            # One malformed number, date or shared string does not lose later rows.
            row, col = (coordinate_to_tuple(element.get("r")) if element.get("r")
                        else (self.row_counter, next_column))
            self.col_counter = col
            return dict(row=row, column=col, data_type="invalid", value=number)
        if cell["data_type"] == "n" and number:
            cell["number"] = number
            cell["style"] = int(element.get("s", "0"))
        return cell


def header_labels(cells: dict) -> dict:
    labels = {}
    for index, cell in cells.items():
        value = cell["value"]
        if value is None:
            continue
        if cell["data_type"] != "s" or not isinstance(value, str) or value.lstrip().startswith("="):
            raise SheetError("表头必须是列名文本")
        label = value.strip()
        if label and label in labels:
            raise SheetError("表头存在重复列名")
        if label:
            labels[label] = index
    return labels


def _columns(cells: dict, mapping: dict, fields=FIELDS, *, allow_extra=False) -> dict:
    labels = header_labels(cells)
    if not set(mapping.values()).issubset(labels):
        raise SheetError("表头缺少必填列")
    if not allow_extra and fields != FIELDS and set(mapping.values()) != set(labels):
        raise SheetError("隔离发运仅接受已映射的五个文本列，请移除额外列")
    return {key: labels[mapping[key]] for key in fields}


def _raw_value(cell: dict):
    value = cell.get("value")
    if "number" in cell:
        return cell["number"]
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    if cell.get("data_type") == "f":
        return getattr(value, "text", None) or (value if isinstance(value, str) else "=")
    return value


def _order_row(n: int, cells: dict, columns: dict, excluded: bool) -> dict:
    mapped = {key: cells.get(index, {}) for key, index in columns.items()}
    raw = {key: _raw_value(cell) for key, cell in mapped.items()}
    row = dict(source_row=n, raw=raw, order=None, error=None, first_row=None)
    if excluded:
        return dict(row, suggestion="EXCLUDED")
    try:
        for key, cell in mapped.items():
            if cell.get("data_type") not in {"s", "n", "d"}:
                raise ValueError(key)
        values = {key: cell["value"] for key, cell in mapped.items()}
        values["amount"] = raw["amount"]
        order = normalize(values)
    except ValueError as exc:
        return dict(row, suggestion="INVALID", error=str(exc))
    return dict(row, suggestion="READY", order=order, first_row=n)


def _group(rows: list[dict]) -> None:
    groups = defaultdict(list)
    invalid_ids = set()
    for row in rows:
        if row["order"]:
            groups[row["order"]["business_id"]].append(row)
        elif row["suggestion"] == "INVALID" and row["error"] != "business_id":
            business_id = row["raw"]["business_id"]
            if isinstance(business_id, str):
                invalid_ids.add(business_id.strip())
    for business_id, group in groups.items():
        first = group[0]
        conflict = business_id in invalid_ids or any(r["order"] != first["order"] for r in group)
        for row in group:
            row["first_row"] = first["source_row"]
            if conflict:
                row.update(suggestion="CONFLICT", error="同一外部单号含不同或无效的订单内容")
            elif row is not first:
                row["suggestion"] = "WAIT_FIRST"


def _hidden(attrs: dict, size: str, default: bool = False) -> bool:
    flag = attrs.get("hidden", "1" if default else "0")
    return flag.lower() not in {"false", "0"} or float(attrs.get(size, "1")) == 0


def _check_visible_columns(dimensions: dict, columns: dict) -> None:
    for dim in dimensions.values():
        if _hidden(dim, "width") and any(int(dim["min"]) <= i <= int(dim["max"]) for i in columns.values()):
            raise SheetError("必填字段位于隐藏列，需明确纳入")


def _rows(page, mapping: dict, header_row: int, include_hidden: bool, *,
          fields=FIELDS, row_factory=_order_row, allow_extra=False) -> tuple[list[dict], list[int]]:
    rows = []
    hidden_rows = []
    previous = 0
    columns = None
    with page._get_source() as source:
        parser = _OrderParser(source, page._shared_strings, epoch=page.parent.epoch,
                              date_formats=page.parent._date_formats, timedelta_formats=page.parent._timedelta_formats)
        for n, physical_cells in parser.parse():
            if n <= previous:
                raise SheetError("工作表行号重复或乱序")
            previous = n
            if n > header_row + MAX_ROWS:
                raise SheetLimit(f"标题后最多 {MAX_ROWS} 行，含空行和隐藏行")
            cells = {}
            for cell in physical_cells:
                col = cell["column"]
                if col > MAX_COLUMNS:
                    raise SheetLimit(f"最多 {MAX_COLUMNS} 列")
                if col < 1 or cell["row"] != n or col in cells:
                    raise SheetError("单元格坐标重复或不匹配")
                cells[col] = cell
            if n < header_row:
                continue
            attrs = parser.row_dimensions.get(str(n), {})
            default_hidden = getattr(getattr(parser, "sheet_format", None), "zeroHeight", False)
            hidden = _hidden(attrs, "ht", default_hidden)
            if hidden:
                hidden_rows.append(n)
            if n == header_row:
                if hidden and not include_hidden:
                    raise SheetError("表头位于隐藏行，需明确纳入")
                columns = _columns(cells, mapping, fields, allow_extra=allow_extra)
                if not include_hidden:
                    _check_visible_columns(parser.column_dimensions, columns)
                continue
            if not columns:
                raise SheetError("未找到指定表头")
            if all(c["value"] is None and c["data_type"] in {"n", "s", "inlineStr"} for c in physical_cells):
                continue
            excluded = not include_hidden and (hidden or page.sheet_state != "visible")
            rows.append(row_factory(n, cells, columns, excluded))
    if not columns:
        raise SheetError("未找到指定表头")
    if row_factory is _order_row:
        _group(rows)
    return rows, hidden_rows


def _read(content: bytes, sheet: str, mapping: dict, header_row: int, include_hidden: bool, *,
          fields=FIELDS, row_factory=_order_row) -> dict:
    if len(content) > MAX_FILE:
        raise SheetLimit("文件超过 10 MiB")
    if type(header_row) is not int or not 1 <= header_row <= MAX_ROWS or type(include_hidden) is not bool:
        raise SheetError("标题行或隐藏行选项无效")
    if (not isinstance(mapping, dict) or mapping.keys() != set(fields)
            or not all(isinstance(v, str) and v.strip() for v in mapping.values())
            or len(set(mapping.values())) != len(fields)):
        raise SheetError("映射必须指定四个不同列名" if fields==FIELDS else "请为所有字段指定不同列名")
    with open_workbook(content) as book:
        if sheet not in {page.title for page in book.worksheets}:
            raise SheetError("未找到指定工作表")
        rows, hidden_rows = _rows(book[sheet], mapping, header_row, include_hidden,
                                  fields=fields, row_factory=row_factory)
        excluded = [p.title for p in book.worksheets if p.sheet_state != "visible"
                    and not (include_hidden and p.title == sheet)]
        return dict(rows=rows, hidden_rows=hidden_rows, excluded_sheets=excluded)


@contextmanager
def open_workbook(content: bytes):
    """Open a bounded, read-only .xlsx without following external references."""
    if len(content) > MAX_FILE:
        raise SheetLimit("文件超过 10 MiB")
    try:
        with ZipFile(BytesIO(content)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > 64 * 1024 * 1024:
                raise SheetLimit("工作簿解压后超过 64 MiB")
            types = {item.get("ContentType") for item in fromstring(archive.read(ARC_CONTENT_TYPES))}
            if types & {XLSX, XLSM, XLTM, XLTX} != {XLSX} or any(
                name.lower().endswith("/vbaproject.bin") for name in archive.namelist()
            ):
                raise SheetError("仅支持 .xlsx 工作簿")
        with closing(load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)) as book:
            yield book
    except SheetError:
        raise
    except Exception as exc:
        # XML, archive and worksheet parsers raise different exceptions on malformed files.
        raise SheetError("无法读取 .xlsx 工作簿") from exc


def read_sheet(path: Path, sheet: str, mapping: dict[str, str], *,
               header_row: int = 1, include_hidden: bool = False) -> list[dict]:
    if path.suffix.lower() != ".xlsx":
        raise SheetError("仅支持 .xlsx 工作簿")
    with path.open("rb") as source:
        content = source.read(MAX_FILE + 1)
    return _read(content, sheet, mapping, header_row, include_hidden)["rows"]


def preview_sheet(content: bytes, *, worksheet: str, target: str, mapping: dict[str, str],
                  header_row: int, include_hidden: bool, policy: PolicyEngine) -> dict:
    """Bind the immutable inputs. Policy advice is a snapshot, never a write permit."""
    if not target.strip():
        raise SheetError("请指定目标账套")
    result = _read(content, worksheet, mapping, header_row, include_hidden)
    binding = dict(source_sha256=hashlib.sha256(content).hexdigest(), template_version=TEMPLATE_VERSION,
                   worksheet=worksheet, target=target.strip(), mapping=mapping,
                   header_row=header_row, include_hidden=include_hidden)
    for row in result["rows"]:
        if row["suggestion"] != "READY":
            continue
        decision = policy.evaluate("erp.create_order", amount=row["order"]["amount_minor"] / 100)
        if decision == "ask":
            row["suggestion"] = "NEEDS_APPROVAL"
        elif decision != "allow":
            row.update(suggestion="INVALID", error="当前策略拒绝执行")
    counts = Counter(row["suggestion"] for row in result["rows"])
    return dict(**binding, **result, preview_id=digest(binding), counts=dict(counts))
