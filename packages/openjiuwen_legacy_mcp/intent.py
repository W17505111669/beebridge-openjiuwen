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
