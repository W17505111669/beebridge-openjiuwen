"""Business evidence scoped to a single ledger and order number."""
import re
from decimal import Decimal

from .amounts import as_money


class EvidenceRows(list[dict]):
    """Keep the existing list interface while carrying positive proof of coverage."""

    def __init__(self, rows=(), *, complete: bool):
        super().__init__(rows)
        self.complete = complete is True


def parse_amount_text(raw: str) -> float | None:
    text = str(raw or "").strip()
    # Require the whole value, including any thousands grouping, to be valid.
    if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}([,\u00a0\u202f ])[0-9]{3}(?:\1[0-9]{3})*)(?:\.[0-9]+)?", text):
        return None
    try:
        return as_money(re.sub(r"[,\u00a0\u202f ]", "", text))
    except ValueError:
        return None


def amount_minor(value: object) -> int | None:
    try:
        as_money(value)
    except ValueError:
        return None
    return int(Decimal(str(value)) * 100)


def unique_rows(rows: list[dict], *, complete: bool) -> EvidenceRows:
    """Compare observations before collapsing repeated IDs across page boundaries."""
    seen = {}
    unique = EvidenceRows(complete=complete)
    for row in rows:
        identity = str(row.get("rowid") or "").strip()
        if not identity or identity == "0" or isinstance(row.get("rowid"), bool):
            unique.complete = False
            unique.append(row)
            continue
        facts = {k: v for k, v in row.items() if k not in ("rowid", "card_url", "source")}
        if identity not in seen:
            seen[identity] = facts
            unique.append(row)
        elif seen[identity] != facts:
            unique.complete = False
            unique.append(row)
    return unique


def judge(expected: dict, rows: list[dict], *, complete: bool) -> str:
    if not str(expected.get("idempotency_key") or "").strip() or not complete or not rows:
        return "UNVERIFIED"
    rows = unique_rows(rows, complete=complete)
    if not rows.complete:
        return "UNVERIFIED"
    if len(rows) != 1:
        return "REVIEW_REQUIRED"
    return judge_fields(expected, rows[0])


def judge_fields(expected: dict, row: dict) -> str:
    """Compare one record after its source has established identity."""
    if str(row.get("status") or "").strip().upper() in ("", "UNKNOWN"):
        return "UNVERIFIED"
    for item in (expected, row):
        if any(item.get(k) is None or not str(item[k]).strip() for k in expected):
            return "UNVERIFIED"
        if "amount_minor" in expected:
            minor = item["amount_minor"]
            if type(minor) is not int or not 1 <= minor <= 100_000_000_000:
                return "UNVERIFIED"
    if row["status"] != "POSTED" or any(row[k] != v for k, v in expected.items()):
        return "REVIEW_REQUIRED"
    return "VERIFIED"
