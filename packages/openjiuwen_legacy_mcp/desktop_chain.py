"""Read-only verification of short standalone desktop handoffs.

Navigation is deliberately UNVERIFIED in the operation store. It never releases
the document or authorizes a write. The caller must also match the live window,
check policy and reserve the unique successor under the desktop lease.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import time

from . import intent, operation_store as store
from .audit_ledger import AuditLedger


_OUTCOME = {"delivery": "NAVIGATED", "settlement": "NAVIGATED",
            "carrier": "WINDOW_OPENED", "shipment": "BACKFILLED"}
_PATHS = {("delivery",), ("delivery", "settlement"), ("settlement",), ("carrier",), ("carrier", "shipment")}
_HEX = re.compile("[0-9a-f]{64}")


def _document(con, key):
    """Include all surviving key spellings, even if the operation itself was lost."""
    rows, branches = {}, set()
    for (raw,) in con.execute("""
        SELECT k FROM operations WHERE k LIKE '%"desktop:%'
        UNION SELECT k FROM operation_events WHERE k LIKE '%"desktop:%'
        UNION SELECT k FROM operation_permits WHERE k LIKE '%"desktop:%'
        UNION SELECT k FROM operation_decisions WHERE k LIKE '%"desktop:%'
        UNION SELECT k FROM operation_sources WHERE k LIKE '%"desktop:%'
    """):
        tenant, target, op, doc = intent.identity(*json.loads(raw))
        if (tenant, target.casefold(), doc) != (key[0], key[1], key[3]):
            branches.add(op)
            continue
        row = con.execute("SELECT * FROM operations WHERE k=?", (raw,)).fetchone()
        if (not row or op in rows or len(rows) >= 3 or row["legacy_digest"]
                or not _HEX.fullmatch(row["digest"])
                or con.execute("SELECT 1 FROM operation_sources WHERE k=?", (raw,)).fetchone()):
            return {}
        rows[op] = row
    if any("EXECUTE_AFTER_" + row["action_id"] in branches for row in rows.values()):
        return {}
    return rows


def _recorded(con, row, op, key, root, pending):
    """Require the exact event sequence and the same single consumed permission."""
    k, action, iid = row["k"], row["action_id"], row["interrupt_id"]
    result = json.loads(row["result"])
    if (not action.strip() or row["root_run_id"] != root or not result["run_id"].strip()
            or result["root_run_id"] != root or result["action_id"] != action
            or result["business_id"] != key[3] or "desktop:" + result["profile_id"].casefold() != key[1]
            or result["interrupt_id"] != iid or result["approval_id"] != ""
            or result["actions"] != [dict(kind="CREATE", action_id=action, tenant=key[0], target=key[1], operation=op)]):
        return None
    permits = con.execute("SELECT * FROM operation_permits WHERE k=? OR action_id=?", (k, action)).fetchall()
    decisions = con.execute("""SELECT k,interrupt_id,root_run_id,status FROM operation_decisions
                               WHERE k=? OR interrupt_id=?""", (k, iid)).fetchall()
    if row["state"] == "PENDING_APPROVAL":
        # The approval router durably finishes this decision before entering the agent.
        if (not pending or iid != pending or result["status"] != "PENDING_APPROVAL" or permits or row["evidence_ref"]
                or len(decisions) != 1 or tuple(decisions[0]) != (k, iid, root, "APPROVED")):
            return None
        phases = [("RESERVED", ""), ("PENDING_APPROVAL", iid)]
    else:
        if (row["state"] != "UNVERIFIED" or iid or decisions or len(permits) != 1
                or result["audit_status"] != "SEALED" or result["audit_sha256"] != row["evidence_ref"]
                or result["business_state"] != "UNVERIFIED" or result["evidence_level"] != "NONE"):
            return None
        permit = permits[0]
        scope = permit["scope"]
        if (permit["k"] != k or permit["action_id"] != action or not _HEX.fullmatch(scope)
                or permit["revoked_at"] is not None or not math.isfinite(permit["expiry"])
                or not 0 < permit["consumed_at"] < permit["expiry"] or permit["consumed_at"] > time.time()):
            return None
        # Derive this comparison from the live registry, never from its cached projection.
        result["desktop_claim"] = {"digest": row["digest"], "permit": scope}
        phases = [("RESERVED", ""), ("AUTHORIZED", scope), ("SENDING", scope), ("UNVERIFIED", row["evidence_ref"])]
    events = con.execute("""SELECT k,seq,root_run_id,action_id,phase,evidence_ref FROM operation_events
                            WHERE k=? OR action_id=? ORDER BY seq""", (k, action))
    expected = [(k, i, root, action, phase, ref) for i, (phase, ref) in enumerate(phases, 1)]
    return result if [tuple(event) for event in events] == expected else None


def _proof(bundle, result):
    facts = bundle["evidence_v2"]
    refs = facts["evidence_refs"]
    proof = refs["desktop_transition"]
    run, profile = result["run_id"], result["profile_id"]
    if (set(proof) != {"version", "action_id", "root_run_id", "route", "snapshot", "expires"}
            or type(proof["version"]) is not int or proof["version"] != 1
            or type(proof["expires"]) is not float or not _HEX.fullmatch(proof["snapshot"])
            or proof["action_id"] != result["action_id"] or proof["root_run_id"] != result["root_run_id"]
            or refs["desktop_claim"] != result["desktop_claim"]
            or facts["action_id"] != result["action_id"] or refs["business_id"] != result["business_id"]
            or facts["scope"] != dict(run_id=run, profile_id=profile, app_type="desktop")
            or facts["business_state"] != "UNVERIFIED" or facts["evidence_level"] != "NONE"
            or facts["coordinate_verified"] is not False or facts["twin_state"] != "NOT_RUN"
            or result["twin_state"] != "NOT_RUN" or bundle["approver_signature"] != "auto_policy_allow"
            or bundle["bundle_sha256"] != result["audit_sha256"] or bundle["run_id"] != run
            or bundle["idempotency_key"] != "DSK-" + run or bundle["tool_name"] != "desktop.auto." + profile
            or bundle["outcome"] != result["status"] or _OUTCOME[proof["route"]] != result["status"]):
        return None
    return proof


def predecessor(db: Path, ledger: AuditLedger, base_key: tuple[str, str, str, str], *, pending: str = "") -> dict | None:
    """Return the last sealed proof only when *all* evidence describes one open path."""
    try:
        key = intent.identity(*base_key)
        if (key[0] != "local" or not key[1].startswith("desktop:") or key[2] != "EXECUTE"
                or ledger.ledger_path.parent.resolve() != db.parent.resolve() or not db.is_file()
                or not db.with_name(db.name + ".progress.db").is_file()):
            return None
        with store.transaction(db) as con:
            rows = _document(con, key)
            if "EXECUTE" not in rows:
                return None
            root = rows["EXECUTE"]["root_run_id"]
            op, steps = "EXECUTE", []
            while rows:
                row = rows.pop(op)
                result = _recorded(con, row, op, key, root, pending)
                if not result or (result["run_id"] == root) != (not steps):
                    return None
                if row["state"] == "PENDING_APPROVAL":
                    if rows:
                        return None
                    pending = ""
                    break
                steps.append(result)
                op = "EXECUTE_AFTER_" + row["action_id"]
            if pending or not 1 <= len(steps) <= 2:
                return None

        # Validate the very snapshot being used, including unrelated links in its hash chain.
        chain = ledger._load()
        if not ledger._valid(chain):
            return None
        actions = {step["action_id"] for step in steps}
        seals = []
        for bundle in chain:
            facts = bundle.get("evidence_v2") or {}
            scope = facts.get("scope") or {}
            if (facts.get("action_id") in actions or
                    (scope.get("app_type") == "desktop" and "desktop:" + scope["profile_id"].casefold() == key[1]
                     and facts["evidence_refs"].get("business_id") == key[3])):
                seals.append(bundle)
        if len(seals) != len(steps):
            return None
        proofs = [_proof(bundle, result) for bundle, result in zip(seals, steps, strict=True)]
        if any(not p for p in proofs) or tuple(p["route"] for p in proofs) not in _PATHS:
            return None
        now = time.monotonic()
        if proofs[0]["expires"] == proofs[-1]["expires"] and now < proofs[-1]["expires"] <= now + 300:
            return proofs[-1]
    except (store.StoreUnavailable, OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return None
    return None
