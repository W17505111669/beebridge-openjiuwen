"""Approval limits for desktop form fields, before any values are written."""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from .amounts import APPROVAL_CEILING

_ROW = re.compile(r"(?:第)?(\d+)行|row[\s_-]*(\d+)", re.I)
_QTY = re.compile(r"(数量|件数|qty|quantity)$")
_UNIT = re.compile(r"(单价|unitprice|unitcost|price)$")
_SUMMARY = re.compile(r"total|合计|总额|总价|总金额|小计|总计")
_NAMED_SUBTOTAL = re.compile(r"(.+?)(?:小计|subtotal)$")
# Explicit amount labels may have tax, currency or other business qualifiers on
# either side. Metadata exclusions (method, account, count, etc.) still apply.
_AMOUNT = re.compile(r"金额|价款|amount|money")
_PAYMENT = re.compile(
    r"((?:应付|实付|应收|实收|付款|支付|收款|结算|预付)(?:额|款|账款|款项)?|"
    r"报销额|预算|尾款|货款|押金|定金|订金|退款|费用|税额|"
    r"(?:运|运输|服务|手续|配送|物流|仓储|保险|劳务|材料|税)费|"
    r"payments?|settlement|payable|paid|freight|shipping|fees?|charges?|cost|refund|(?:amount|payment)due)$"
)
_NON_MONEY = re.compile(
    r"^是否|(?:日期|时间|方式|渠道|账户|账号|编号|单号|编码|名称|状态|人员|备注|单位|地址|比例|次数|件数|数量|"
    r"date|time|method|status|address|account|code|number|count|quantity|qty|units|items|rate)$"
)
_ANNOTATION = re.compile(r"(?:人民币元?|元|¥|cny|rmb|usd|eur|\$|含税|未税|不含税|(?:incl|excl)(?:uding)?\.?(?:tax|vat))$")
_FREQUENCY = re.compile(r"samplerate|ratehz|freq|频率|采样率")


def amount(value: Any) -> Decimal | None:
    s = unicodedata.normalize("NFKC", str(value)).strip().replace("¥", "").removesuffix("元").strip()
    if re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+(\.\d+)?", s):
        s = s.replace(",", "")
    try:
        result = Decimal(s)
    except (InvalidOperation, ValueError):
        return None
    if not result.is_finite() or abs(result.adjusted()) > 100:
        return None
    return result


def row_key(text: str) -> str:
    match = _ROW.search(text)
    return (match.group(1) or match.group(2)) if match else ""


def profile_limit_reason(profile, value) -> str | None:
    """The registered application's numeric limit is independent of the generic money policy."""
    limit, actual = amount(profile.high_risk_threshold_value), amount(value)
    if limit is None or limit <= 0 or actual is None:
        raise ValueError("无法核实已登记应用的风险字段或阈值。")
    if abs(actual) >= limit:
        return f"应用字段 {profile.high_risk_threshold_field} 的绝对值达到审批阈值 {limit}，请先审批。"
    return None


def _field(key: str) -> tuple[str, str, str]:
    text = unicodedata.normalize("NFKC", key).casefold()
    text = re.sub(r"[\s_:*()\[\]-]+", "", text)
    label = _ROW.sub("", text)
    suffix = re.search(r"#?(\d+)$", label)
    ordinal = suffix.group(1) if suffix else "1"
    if suffix:
        label = label[:suffix.start()]
    label = _ANNOTATION.sub("", label)
    return row_key(text), ordinal, label


@dataclass
class _Charge:
    amounts: Decimal = Decimal(0)
    extensions: Decimal = Decimal(0)
    subtotal: Decimal = Decimal(0)


def risk_reason(params: dict[str, Any], threshold: float) -> str | None:
    limit = amount(threshold)
    if limit is None or limit <= 0:
        return "审批阈值无效，请先核对设置。"
    limit = min(limit, Decimal(APPROVAL_CEILING))

    fields = {key: _field(key) for key in params}
    quantities = {
        (row, ordinal, _QTY.sub("", label)): amount(params[key])
        for key, (row, ordinal, label) in fields.items() if _QTY.search(label) and str(params[key]).strip()
    }
    charges: dict[tuple[str, str, str], _Charge] = defaultdict(_Charge)
    lines: dict[str, Decimal] = defaultdict(Decimal)
    subtotals: dict[str, Decimal] = defaultdict(Decimal)

    for key, (row, ordinal, label) in fields.items():
        value = params[key]
        if not str(value).strip():
            continue
        n = amount(value)
        if n is not None and _FREQUENCY.search(label) and abs(n) >= 10_000_000:
            return f"High-risk frequency/rate parameter {key}={n} >= 10,000,000; HITL approval required."
        summary = _SUMMARY.search(label)
        unit = _UNIT.search(label)
        if _NON_MONEY.search(label) or not (summary or unit or _AMOUNT.search(label) or _PAYMENT.search(label)):
            continue
        if n is None:
            return f"金额字段 {key} 无法确定数值，请核对后审批。"

        size = abs(n)
        if summary:
            # A document total is checked on its own. Row subtotals are lower bounds.
            category = _NAMED_SUBTOTAL.fullmatch(label)
            if row and category and category[1] not in {"行", "本行", "费用", "line", "row"}:
                charge = charges[row, ordinal, category[1]]
                charge.subtotal = max(charge.subtotal, size)
            elif row:
                subtotals[row] = max(subtotals[row], size)
        elif unit:
            stem = label[:unit.start()]
            count = quantities.get((row, ordinal, stem), quantities.get((row, ordinal, ""), Decimal(1)))
            if count is None:
                return f"单价字段 {key} 对应的数量无法确定，请核对后审批。"
            size = max(size, size * abs(count))
            charges[row, ordinal, stem].extensions += size
        else:
            charges[row, ordinal, _AMOUNT.sub("", label)].amounts += size
        if size >= limit:
            return f"「{key}」计入风控的金额为 {size:,} 元，达到审批门槛 {limit:,.2f} 元，需要人工审批。"

    # Only the corresponding unit price and amount can describe the same charge.
    for (row, _, _), charge in charges.items():
        lines[row] += max(charge.amounts, charge.extensions, charge.subtotal)
    for row, subtotal in subtotals.items():
        lines[row] = max(lines[row], subtotal)
    total = sum(lines.values(), Decimal(0))
    if total >= limit:
        return f"明细金额合计 {total:,} 元，达到审批门槛 {limit:,.2f} 元，需要人工审批。"
    return None
