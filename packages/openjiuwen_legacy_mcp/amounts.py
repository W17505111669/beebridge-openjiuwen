"""Validate the amount used for policy checks before any browser action."""
from decimal import Decimal, InvalidOperation

# The user may choose a stricter limit. Old settings must never raise this ceiling.
APPROVAL_CEILING = 50_000


def as_money(value: object) -> float:
    try:
        amount = Decimal(str(value))
        if (amount.is_finite() and Decimal("0.01") <= amount <= 1_000_000_000
                and amount == amount.quantize(Decimal("0.01"))):
            return float(amount)
    except InvalidOperation:
        raise ValueError("金额格式无效") from None
    raise ValueError("金额必须为 0.01 至 1000000000，最多两位小数")


def resolve_amount(key: str | None, payload: dict, declared: float | None) -> float | None:
    """None denotes an old mapping. An empty key is an explicit non-monetary form."""
    if key is None:
        if "amount" not in payload:
            raise ValueError("请确认金额字段或明确选择无金额")
        key = "amount"
    top = as_money(declared) if declared is not None else None
    if not key:
        return top
    value = as_money(payload.get(key))
    if top is not None and top != value:
        raise ValueError("声明金额与实际填写金额不一致")
    return value
