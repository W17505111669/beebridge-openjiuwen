"""Compatibility facade for Web requests and checkpoint decisions."""
from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from packages.openjiuwen_legacy_mcp import intent, operation_store as store

digest = intent.digest
_RESULT_KEYS = (
    "status", "run_id", "root_run_id", "profile_id", "idempotency_key", "action_id", "actions", "approval_id",
    "evidence_v2", "audit_status", "business_state", "twin_state", "evidence_level",
    "audit_sha256", "interrupt_id", "amount", "reconciliation_rate",
)


def _key(profile, reference):
    kind, _, target = profile.partition(":")
    if kind in ("write", "approval"):
        return store.web_key(target, reference)
    return intent.identity("local", profile, "LEGACY", reference)


def claim(
    path: Path, profile: str, key: str, payload: dict, *,
    related_scope: str = "", resume_id: str = "",
    pending_order: tuple[str, str, str] | None = None, reservation: store.Key | None = None,
    root_run_id: str = "", action_id: str = "", business_digest: str = "",
) -> tuple[str, dict]:
    """One shared booking regardless of the old scope, threshold or expense template.

    A legacy REPLAY with only a receipt is a read-only compatibility response.
    Only store.reserve returns a strict, verified REPLAY.
    """
    if profile.startswith("decision:"):
        return store.claim_decision(path, profile[9:], key, pending_order, reservation=reservation), {}
    identity = _key(profile, key)
    if related_scope and identity != _key(related_scope, key):
        return "CONFLICT", {}
    fingerprint = digest(payload)
    business = business_digest or fingerprint
    if resume_id:
        row = store.inspect_operation(path, identity)
        if not row or row["legacy_digest"] != fingerprint or not profile.startswith("write:"):
            return "CONFLICT", {}
        root = root_run_id or row["root_run_id"]
        if (store.approved(path, identity, root, resume_id)
                and row["digest"] in (business, fingerprint)
                and store.resume(path, identity, row["digest"], resume_id, root, action_id or uuid4().hex)):
            return "NEW", {}
        return "CONFLICT", {}
    flag = store.reserve(path, identity, business, root_run_id=root_run_id,
                         action_id=action_id, legacy_digest=fingerprint)
    if flag == "NEW":
        return flag, {}
    row = store.inspect_operation(path, identity)
    if not row or row["digest"] not in (business, fingerprint):
        return "CONFLICT", {}
    state, result = row["state"], row["result"]
    if state == "PENDING_APPROVAL" and row["legacy_digest"] == fingerprint:
        if row["decision_claimed"]:
            return "REVIEW", {}
        return "REPLAY", result
    if state == "VERIFIED" and result and row["evidence_ref"].strip():
        return "REPLAY", result
    if state in ("UNVERIFIED", "HOLD") and result.get("status") == "POSTED" and result.get("run_id"):
        if business_digest:
            result["business_state"] = "UNVERIFIED"
        return "REPLAY", result
    return ("BUSY" if state in ("RESERVED", "AUTHORIZED", "SENDING") else "REVIEW"), {}


def finish(path: Path, profile: str, key: str, result: dict, *, action_id: str = "") -> None:
    if profile.startswith("decision:"):
        store.finish_decision(path, profile[9:], key, result["status"])
        return
    identity = _key(profile, key)
    row = store.inspect_operation(path, identity)
    if not row:
        raise RuntimeError("写入登记状态不一致")
    action = action_id or row["action_id"]
    keep = {k: result[k] for k in _RESULT_KEYS if k in result}
    if keep["status"] == "PENDING_APPROVAL":
        store.suspend(path, identity, action, keep)
    elif row["state"] == "SENDING":
        proof = keep["audit_sha256"] if store.verified_web(keep) else ""
        store.finish(path, identity, action, keep, evidence_ref=proof)
    else:
        store.close_unsent(path, identity, action, keep)


def close_pending(path: Path, profile: str, key: str, result: dict) -> None:
    identity = store.web_key(profile, key)
    row = store.inspect_operation(path, identity)
    if row and row["state"] == "PENDING_APPROVAL":
        store.close_unsent(path, identity, row["action_id"], {"status": result["status"]},
                           interrupt_id=result.get("interrupt_id", ""))
