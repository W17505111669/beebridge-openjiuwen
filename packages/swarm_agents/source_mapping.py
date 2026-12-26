"""Typed, one-way shipment inputs. Sources cannot prescribe a target, policy or action."""
from __future__ import annotations

from io import BytesIO
from hashlib import sha256
import re

from openpyxl import Workbook

from packages.openjiuwen_legacy_mcp import intent, order_sheet
from packages.openjiuwen_legacy_mcp.transfer_lab import KEYS, field
from .plan_library import PlanError

TARGET="dispatch-lab"
TITLE="发运工作台 B · 隔离练习"
EMPTY=dict.fromkeys(KEYS,"")
INPUTS={"desktop","web"}


def invalid():
    raise PlanError("INVALID_INPUT","请核对五项文本、单号、城市、承运商及表头。数值型单号和公式不接受。",
                    "Check all five text fields, ID, destination, carrier and headers. No numeric IDs or formulas.",422)


def checked(values):
    if type(values) is not dict or values.keys()!=set(KEYS):
        invalid()
    try:
        data={k:field(k,values[k]) for k in KEYS}
    except (ValueError,TypeError):
        invalid()
    if not re.fullmatch("[A-Z0-9][A-Z0-9_-]{0,47}",data["shipment_no"]):
        invalid()
    return data


def row(line, values, hidden=False):
    return dict(line=line,values=EMPTY.copy() if hidden else checked(values),
                status="EXCLUDED" if hidden else "READY",reason="HIDDEN" if hidden else "",
                fields=dict.fromkeys(KEYS,"NOT_STARTED"),ticket="",actions=[],audit_sha256="")


def _excel_row(line,cells,cols,hidden):
    if any(cell["data_type"] in ("f","e","invalid") or
           (col not in cols.values() and cell["value"] is not None) for col,cell in cells.items()):
        invalid()
    if hidden:
        return row(line,{},True)
    if any(cells.get(col,{}).get("data_type")!="s" for col in cols.values()):
        invalid()
    return row(line,{k:cells[col]["value"] for k,col in cols.items()})


def excel(content,worksheet,mapping,include_hidden):
    try:
        view=order_sheet._read(content,worksheet,mapping,1,include_hidden,fields=KEYS,row_factory=_excel_row)
    except order_sheet.SheetError as exc:
        raise PlanError("INVALID_INPUT",str(exc),"Review file, headers, limits and text cell types.",422) from exc
    return dict(source="excel",account=worksheet,source_revision=sha256(content).hexdigest(),
                rows=view["rows"],hidden=view["hidden_rows"],
                origin=intent.digest([worksheet,include_hidden,mapping,sha256(content).hexdigest()]))


def live(lab,kind,all_rows):
    data=lab.read(kind)
    if (not all(isinstance(data[k],str) and data[k].strip() for k in ("account","instance","revision"))
            or not 1<=len(data["rows"])<=1000):
        invalid()
    items=data["rows"] if all_rows else data["rows"][:1]
    if len({v["shipment_no"] for v in items})!=len(items):
        invalid()
    return dict(source=kind,account=data["account"],source_revision=data["revision"],
                rows=[row(i,v) for i,v in enumerate(items,1)],hidden=[],
                origin=intent.digest([kind,data["account"],data["instance"],data["revision"],items]),
                all_rows=all_rows)


def capture(lab,body):
    if body.source in INPUTS and body.values is None:
        return live(lab,body.source,body.all_rows)
    if body.source=="manual" and not body.all_rows and body.values:
        return dict(source="manual",account="BeeBridge",source_revision="1",rows=[row(1,body.values)],
                    hidden=[],origin=intent.digest(["manual",body.values]))
    invalid()


def classify(items,history):
    """Never turn inconsistent duplicate input into a first-row winner."""
    unique={}
    for r in items:
        if r["status"]=="EXCLUDED":
            continue
        values=r["values"]
        key=values["shipment_no"]
        if key in unique:
            first=unique[key]
            if first["values"]!=values or first["status"]=="CONFLICT":
                first.update(status="CONFLICT",reason="CONFLICT")
                r.update(status="CONFLICT",reason="CONFLICT")
            else:
                r.update(status="REUSED",reason="DUPLICATE")
            continue
        unique[key]=r
        matches=[v for v in history if v["values"]["shipment_no"].casefold()==key.casefold()]
        if matches:
            if len(matches)==1 and matches[0]["values"]==values:
                r.update(status="EXISTING",ticket=matches[0]["ticket"])
            else:
                r.update(status="CONFLICT",reason="CONFLICT")
    for r in items:
        if r["status"]=="REUSED" and unique[r["values"]["shipment_no"]]["status"]=="CONFLICT":
            r.update(status="CONFLICT",reason="CONFLICT")


def export_copy(batch):
    """New in-memory workbook with explicit string cells. No contact with either app."""
    book=Workbook()
    page=book.active
    page.title="发运结果"
    page.append(["原行","发运单号","收货人","收货地","承运商","运单号","状态","原因",
                 "目标记录号","动作编号","审计凭据","来源","来源修订","流程版本","字段核对"])
    for r in batch["rows"]:
        values=[str(r["line"]),*(r["values"][k] for k in KEYS),r["status"],r["reason"],
                r["ticket"],",".join(r["actions"]),r["audit_sha256"],batch["source"],
                batch["source_revision"],batch["plan_version"],
                " / ".join(k+"="+r["fields"][k] for k in KEYS)]
        page.append(values)
        for cell in page[page.max_row]:
            cell.data_type="s"
    page.freeze_panes="B2"
    page.auto_filter.ref=page.dimensions
    stream=BytesIO()
    book.save(stream)
    return stream.getvalue()
