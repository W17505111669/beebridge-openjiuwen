"""Stable business keys and approval snapshots shared by the write entry points."""
from __future__ import annotations

import hashlib
import json


def identity(tenant: str, target: str, action: str, business_id: str) -> tuple[str, ...]:
    key = tuple(x.strip() for x in (tenant, target, action, business_id))
    if not all(key):
        raise ValueError("缺少账套、目标、动作或业务单号")
    if key[1].startswith("desktop:") and (key[2].startswith("EXECUTE") or key[2]=="OPEN_FORM"):
        # Windows profile names are case-insensitive. Never fold the document or continuation ID.
        return key[0], key[1].casefold(), key[2], key[3]
    return key


def draft_identity(profile_id: str, action_id: str) -> tuple[str, ...]:
    """Each edit request has an audit identity, separate from every business submission."""
    return identity("local", "desktop-draft:" + profile_id.casefold(), "FILL", action_id)


def gate(decision: str, *, bound: bool) -> str:
    if decision == "ask" and not bound:
        return "PENDING_APPROVAL"
    return "ALLOW" if decision in {"allow", "ask"} else "DENY"


def canonical_profile(profile_id: str) -> str:
    """Resolve only registered built-in aliases. Custom identifiers remain exact."""
    alias = profile_id.strip().casefold().replace("_", "-")
    if alias in {"legacy-expense-portal", "internal-expense-ticket", "dolibarr-erp-sync"}:
        return alias
    return profile_id


# Only unambiguous document fields count. Profile discovery can fall back to
# the first text field for a generic selector, e.g. customer name.
_REFERENCE_FIELDS = frozenset({
    "idempotencykey", "businessid", "businessref", "ticketno", "ticketnumber",
    "orderno", "orderid", "ordernumber", "documentno", "invoiceno", "externalorderno",
    "业务单号", "业务编号", "单号", "单据编号", "单据号", "订单号", "订单编号", "外部单号",
    "申请单号", "发运单号", "合同编号", "发票号码", "结算单号", "工单号",
})


def web_reference(reference: str, fields, payload: dict) -> str:
    """Use the form's own number when present. A second key must agree."""
    keys = {reference.strip()} if reference.strip() else set()
    for field in fields:
        if field.field_type not in {"text", "number", "tel"}:
            continue
        names = {s.strip(" \t*＊:：").casefold().replace("_", "").replace("-", "").replace(" ", "")
                 for s in (field.key, field.label)}
        if not names & _REFERENCE_FIELDS:
            continue
        value = payload.get(field.key)
        if value is None or value == "":
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ValueError("请使用文本业务单号，保留前导零。")
        if str(value).strip():
            keys.add(str(value).strip())
    if len(keys) > 1:
        raise ValueError("工作台单号与表单业务单号不一致，请核对原单。")
    return next(iter(keys), "")


def web_target(profile_id: str) -> str:
    """Both expense templates submit to the same ticket ledger."""
    profile_id = canonical_profile(profile_id)
    return "legacy-expense-portal" if profile_id == "internal-expense-ticket" else profile_id


def digest(value: object) -> str:
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def scope(target: str, action: str, reference: str, *, plan: object, skill: object,
          threshold: float, tenant: str = "local") -> dict:
    """Bind content as well as version labels. Keep raw inputs out of this evidence."""
    return {
        "identity": list(identity(tenant, target, action, reference)),
        "plan_version": digest(["plan-v1", plan]),
        "skill_version": digest(skill),
        "policy_version": digest(["policy-v1", float(threshold)]),
    }
