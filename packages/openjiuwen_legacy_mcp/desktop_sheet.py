"""Excel source rows for registered, single-window desktop forms.

The sheet supplies values only. A target, controls and save operation must come
from the local registration. Never interpret column names as action names.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from io import BytesIO
import re

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from . import desktop_money as money, intent, order_sheet
from .amounts import APPROVAL_CEILING
from .order_sheet import SheetError, SheetLimit


def sensitive(s):
    return bool(re.search(r'密码|口令|密钥|验证码|凭证密文|password|passwd|secret|token|passcode|api[_ -]?key|pwd',s,re.I))


def is_money(key):
    label=money._field(key)[2]
    return not money._NON_MONEY.search(label) and any(
        pattern.search(label) for pattern in (money._PAYMENT, money._AMOUNT, money._SUMMARY, money._UNIT))


def fields(profile):
    """Use the same occurrence suffixes and radio groups as the single-entry console."""
    counts=Counter()
    radios={}
    result=[]
    for c in profile.controls:
        kind=c.control_type
        if (kind not in {"Edit","ComboBox","CheckBox","RadioButton"} or c.action=="read_text"
                or c.class_name=="CUA:VisualEdit"):
            continue
        name=(c.control_name or c.field_key).strip()
        name=re.sub(r"^(?:0*(\d+)\s+)?(\d+)\s*行\s*(?=\S)",
                    lambda m:m[2]+"行" if not m[1] or m[1]==m[2] else m[0],name)
        group=re.match(r"^(.+?)\s*[：:]\s*(.+)$",name) if kind=="RadioButton" else None
        if group:
            name=group[1]
            if name in radios:
                radios[name]["options"].append(group[2])
                continue
        counts[name]+=1
        if (not name or name in ("business_ref","__proto__","prototype","constructor")
                or sensitive(name+" "+c.field_key) or c.high_risk):
            continue
        key=name if counts[name]==1 else f"{name}#{counts[name]}"
        options=[group[2]] if group else list(c.options or [])
        entry=dict(key=key,kind=kind,options=options,money=is_money(name))
        result.append(entry)
        if group:
            radios[name]=entry
    if len({f["key"] for f in result})!=len(result):
        return []
    return result


def receipt(profile):
    from .desktop_actions import _RECEIPT_CAPTION, _OTHER_COMMIT

    candidates=[c for c in profile.controls if c.control_type=="Button" and
                _OTHER_COMMIT.match(c.control_name.replace("&","").strip())]
    if len(candidates)!=1 or profile.high_risk_actions:
        return ""
    c=candidates[0]
    return c.control_name if (c.action=="click" and not c.high_risk and
                              _RECEIPT_CAPTION.fullmatch(c.control_name)) else ""


def describe(data, worksheet="", header_row=1):
    if not 1<=header_row<=order_sheet.MAX_ROWS:
        raise SheetError("请核对标题行。")
    with order_sheet.open_workbook(data) as book:
        names=[w.title for w in book.worksheets if w.sheet_state=="visible"]
        if not names or (worksheet and worksheet not in names):
            raise SheetError("未找到可见工作表。")
        page=book[worksheet or names[0]]
        values=next(page.iter_rows(min_row=header_row,max_row=header_row,
                                  max_col=order_sheet.MAX_COLUMNS+1),())
        labels=[]
        problem=""
        if len(values)>order_sheet.MAX_COLUMNS and values[-1].value is not None:
            raise SheetLimit("工作表最多 50 列。")
        try:
            labels=list(order_sheet.header_labels({i:{"value":v.value,"data_type":v.data_type}
                                                    for i,v in enumerate(values,1)}))
            if not labels or any(len(v)>160 for v in labels):
                raise SheetError("未找到有效列名，请选择正确的工作表和标题行。")
        except SheetError as exc:
            problem=str(exc)
        return dict(worksheets=names,worksheet=page.title,headers=labels if not problem else [],warning=problem)


def _text(c, label, identifier=False, number_format="General"):
    if c.get("data_type") not in {"s","n","d","b"} or c.get("value") is None:
        raise ValueError(label+" 为空、含公式或类型无效")
    value=order_sheet._raw_value(c)
    if identifier and c.get("data_type")!="s":
        if not (c["data_type"]=="n" and re.fullmatch(r"\d{1,15}",str(value))):
            raise ValueError("单号请使用文本或至多 15 位的整数")
        if re.fullmatch("0{1,100}",number_format):
            value=str(value).zfill(len(number_format))
        elif number_format not in ("General","@"):
            raise ValueError("带复杂格式的单号请转为文本，防止前导零丢失")
    if isinstance(value,bool):
        value="true" if value else "false"
    if isinstance(c['value'],datetime) and c['value']==c['value'].replace(hour=0,minute=0,second=0,microsecond=0):
        value=c['value'].date().isoformat()
    text=str(value).strip()
    if not text or len(text)>(160 if identifier else 2048) or text.startswith('=') or '\x00' in text:
        raise ValueError(label+" 为空、过长或含公式")
    return text


def _currency(v):
    number=money.amount(v)
    if (number is None or not re.fullmatch(r"[+-]?[¥￥]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]{1,2})?元?",v)
            or abs(number)>Decimal("1000000000")):
        raise ValueError("金额无效，最多保留两位小数")
    return format(number,'.2f')


def rows(data, *, worksheet, header_row, include_hidden, mapping, reference, amount, threshold, schema=None):
    if not mapping or len(mapping)!=len(set(mapping.values())) or not reference:
        raise SheetError("请指定单号列，并为不同目标字段选择不同的来源列。")
    if reference==amount or not 1<=header_row<=order_sheet.MAX_ROWS:
        raise SheetError("标题行无效或金额列与单号列相同。")
    schema=schema or {}
    if schema and not set(mapping)<=schema.keys():
        raise SheetError("映射含未登记或不可编辑的控件，请重新选择应用。")
    if any(sensitive(k) for k in [*mapping,*mapping.values(),reference,amount]):
        raise SheetError("批量任务不能传入密码、令牌或密钥。")
    threshold=min(Decimal(str(threshold)),Decimal(APPROVAL_CEILING))
    if threshold<=0:
        raise SheetError("审批金额配置无效。")
    groups=defaultdict(list)
    used=set(mapping.values())|{reference}
    if amount:
        used.add(amount)
    # A monetary source column still contributes to policy even if its destination is
    # deselected. Do not add such columns to the payload sent to the application.
    headers=describe(data,worksheet,header_row)["headers"]
    source_money=[h for h in headers if is_money(h) and not sensitive(h)]
    used.update(source_money)
    if not amount and len(source_money)==1:
        amount=source_money[0]
    currency={k for k in used if is_money(k)}|{v for k,v in mapping.items() if is_money(k)}
    if amount:
        currency.add(amount)
    if reference in currency:
        raise SheetError("单号不能映射到金额字段。")

    def collect(n,cells,columns,excluded):
        row=dict(row=n,ref="",amount="",params={},state="EXCLUDED",note="隐藏行，已排除")
        if excluded:
            return row
        try:
            def read(key):
                cell=cells.get(columns[key],{})
                fmt="General"
                if key==reference and cell.get("style"):
                    from openpyxl.styles.numbers import BUILTIN_FORMATS, BUILTIN_FORMATS_MAX_SIZE
                    style=book._cell_styles[cell["style"]].numFmtId
                    fmt=book._number_formats[style-BUILTIN_FORMATS_MAX_SIZE] if (
                        style>=BUILTIN_FORMATS_MAX_SIZE) else BUILTIN_FORMATS.get(style,"unknown")
                return _text(cell,key,key==reference,fmt)
            ref=row["ref"]=read(reference)
            groups[ref].append(row)
            values={name:read(name) for name in used}
            for key in sorted(currency):
                values[key]=_currency(values[key])
            row["amount"]=values.get(amount,"")
            params={}
            for key,col in mapping.items():
                value=values[col]
                spec=schema.get(key,{})
                if spec.get("kind")=="CheckBox":
                    if value.lower() not in {"true","false","是","否","1","0"}:
                        raise ValueError("请核对复选框 "+key)
                    value=value.lower() in {"true","是","1"}
                elif spec.get("options") and value not in spec["options"]:
                    raise ValueError("请核对选项 "+key)
                params[key]=value
            if sum(len(str(v)) for v in params.values())>16384:
                raise ValueError("单行内容过长")
            reason=money.risk_reason(params,threshold) or money.risk_reason(values,threshold)
            if any(abs(Decimal(values[k]))>=threshold for k in currency):
                reason=reason or "金额达到人工审批门槛"
            row.update(params=params,state="HIGH" if reason else "READY",note=reason or "",
                       signature=intent.digest([params,values.get(amount,""),sorted(values[c] for c in currency)]))
        except ValueError as exc:
            row.update(state="INVALID",note=str(exc))
        return row

    with order_sheet.open_workbook(data) as book:
        if worksheet not in book.sheetnames or book[worksheet].sheet_state!="visible":
            raise SheetError("未找到指定工作表")
        columns={name:name for name in sorted(used)}
        result,_=order_sheet._rows(book[worksheet],columns,header_row,include_hidden,
                                   fields=tuple(columns),row_factory=collect,allow_extra=True)
    if not result:
        raise SheetError("表格没有数据行。")
    for group in groups.values():
        conflict=len({r.get("signature") for r in group})>1
        for r in group:
            if r["state"]=="INVALID":
                continue
            if conflict:
                r.update(state="CONFLICT",note="同号内容不同或存在无效行，整组未执行")
            elif r is not group[0]:
                r.update(state="DUPLICATE",note=f"同号同内容，跟随第 {group[0]['row']} 行",first=group[0]["row"])
    return result


def check_target(context, profile, lease, threshold):
    from .desktop_target import WindowRefused
    if (not profile or not lease or not profile.window_binding
            or [lease.pid,lease.hwnd,lease.title]!=context["window"]
            or intent.digest(profile.model_dump(mode="json"))!=context["profile_hash"]
            or threshold!=context["threshold"]):
        raise WindowRefused("WINDOW_CHANGED","窗口、应用登记或审批门槛发生变化，未继续写入。请重新预检。")


LABELS={
    'READY':'待执行','HIGH':'需审批','INVALID':'输入无效','EXCLUDED':'已排除',
    'DUPLICATE':'表内重复','CONFLICT':'同号冲突','REUSED':'已处理，未重投','RUNNING':'执行中',
    'PENDING':'待人工审批','REJECTED':'已驳回','SAVED':'已独立核账','RECEIPT':'已取得回执',
    'FILLED':'仅填写，未代存','BLOCKED':'未执行，需复核','UNCERTAIN':'结果待核实',
    'CANCELLED':'已取消','HELD':'原单需复核'
}


def workbook(columns, data, title):
    """Always write untrusted strings as text; no formulas, links or numeric ID conversion."""
    book=Workbook()
    page=book.active
    page.title=title
    page.freeze_panes="A2"
    widths=[min(45,max(14,len(c)*2+4)) for c in columns]
    for i,items in enumerate([columns,*data],1):
        for j,value in enumerate(items,1):
            cell=page.cell(i,j)
            cell.value=str(value if value is not None else "")
            cell.data_type="s"
            cell.number_format="@"
            widths[j-1]=min(46,max(widths[j-1],len(cell.value)+3))
            if i==1:
                cell.font=Font(color="FFFFFF",bold=True)
                cell.fill=PatternFill("solid",fgColor="153B57")
    for j,width in enumerate(widths,1):
        dim=page.column_dimensions[get_column_letter(j)]
        dim.width=width
        dim.number_format="@"
    page.row_dimensions[1].height=24
    if data:
        page.auto_filter.ref=page.dimensions
    out=BytesIO()
    book.save(out)
    book.close()
    return out.getvalue()


def results(batch):
    source=list(batch["mapping"])
    columns=["源行","业务单号","审批金额","处理状态","处理说明","重复首行","目标应用","批次",
             "审批编号","运行编号","审计摘要"]+["填报 · "+s for s in source]
    data=[]
    for r in batch["rows"]:
        data.append([r["row"],r["ref"],r["amount"],LABELS[r["state"]],r["note"],r.get("first"),
                     batch["name"],batch["id"],r.get("interrupt"),r.get("run"),r.get("audit")]+
                    [r["params"].get(k) for k in source])
    return workbook(columns,data,"桌面填报结果")
