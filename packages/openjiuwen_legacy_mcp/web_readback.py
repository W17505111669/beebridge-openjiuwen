"""Web ledger and receipt rules shared by the first observation and later read-only checks."""
from __future__ import annotations

from dataclasses import dataclass
import re

from .errors import ReconciliationFailedError
from .order_evidence import amount_minor, parse_amount_text
from .reconciler import BusinessReconciler


def receipt_reference(receipt: dict | None, origin: str, order: dict) -> dict:
    """Retain object identity and contradictory evidence, never the full page or submitted values."""
    if not receipt:
        return {}
    url = receipt["url"]
    if (not receipt["count"] and not any(receipt[k] for k in ("ticket", "vendor", "amount", "tax", "state"))
            and url in (origin + "/expense/submit", origin + "/expense/submit.html")):
        return {}
    match = re.fullmatch(re.escape(origin) + r"/expense/detail\.html\?id=([1-9][0-9]*)", url)
    if not match:
        return {"conflict": True}
    rid = match[1]
    conflict = (receipt["count"] > 1 or receipt.get("key", order["idempotency_key"]) != order["idempotency_key"]
                or receipt.get("status", "POSTED") != "POSTED")
    for key, expected in (("titles", f"报销单详情 #{rid}"), ("ids", rid), ("ticket", order["idempotency_key"]),
                          ("vendor", order["vendor"]), ("tax", order["tax_id"]), ("state", "POSTED")):
        if receipt[key] and receipt[key] != [expected]:
            conflict = True
    amounts = receipt["amount"]
    if amounts and (len(amounts) != 1 or amount_minor(parse_amount_text(amounts[0])) != amount_minor(order["amount"])):
        conflict = True
    return {"rowid": rid, "conflict": conflict}


def custom_columns(profile) -> dict[str, str]:
    fields = {}
    for field in profile.custom_fields:
        if field.key in {"idempotency_key", "vendor", "amount", "tax_id", profile.amount_field_key}:
            continue
        if field.verify_in_ledger is False:
            continue
        if field.required or field.ledger_column or field.verify_in_ledger:
            name = field.ledger_column or field.key
            if (name in fields or field.key in fields.values()
                    or field.key in {"status", "id", "rowid", "detail_url"}):
                raise ValueError("Ambiguous ledger field mapping")
            fields[name] = field.key
    return fields


@dataclass(frozen=True)
class Readback:
    status: str
    checks: dict

    @property
    def verified(self):
        return self.status == "POSTED"


def web_readback(profile, origin: str, expected: dict, rows, receipt: dict) -> Readback:
    if receipt.get("conflict"):
        return Readback("REVIEW_REQUIRED", {"receipt_conflict": True})
    try:
        _, checks = BusinessReconciler().reconcile(expected, rows)
    except ReconciliationFailedError as exc:
        return Readback(exc.details["status"], {})
    rid = receipt.get("rowid")
    if rid and any(str(row["rowid"]) != rid or row.get("detail_url") != origin + "/expense/detail.html?id=" + rid
                   for row in rows):
        return Readback("REVIEW_REQUIRED", {"receipt_conflict": True})
    missing = False
    for key in custom_columns(profile).values():
        observed = True
        for row in rows:
            if key not in expected or row.get(key) is None or not str(row[key]).strip():
                missing = True
                observed = False
            elif row[key] != expected[key]:
                return Readback("REVIEW_REQUIRED", {"field_conflict": key})
        checks["field:" + key] = observed
    return Readback("UNVERIFIED" if missing else "POSTED", checks)
