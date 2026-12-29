"""Read-only ERP settlement from the original write registrations."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from filelock import FileLock

from . import intent, operation_store as store
from .audit_facts import evidence, projection
from .compensation import VoidPlan
from .schemas import AuditBundle


PROFILE = "dolibarr-erp-sync"


def recovery_lock(db: Path):
    # Workers may not share a Redis connection or event loop. Hold this lock
    # only across local evidence lookup, signing and operation projection.
    return FileLock(str(db) + ".erp-recovery.lock", timeout=10)


@dataclass
class LedgerRecovery:
    """Recheck the same book, row, receipt and ERP-to-treasury link at every entry."""

    db: Path
    order: dict
    scope: tuple
    entries: dict[str, tuple[store.Key, dict]]

    @classmethod
    def load(cls, db: Path, order: dict, scope: tuple):
        entries = {}
        for name, tenant, kind in (("erp", scope[3], "CREATE"), ("treasury", scope[4], "SYNC_TREASURY")):
            key = intent.identity(tenant, PROFILE, kind, order["idempotency_key"])
            row = store.inspect_operation(db, key)
            if row:
                entries[name] = key, row
        return cls(db, order, scope, entries)

    @property
    def pending(self):
        return [(key, row) for key, row in self.entries.values() if row["state"] == "UNVERIFIED"]

    @property
    def root(self):
        return self.entries["erp"][1]["root_run_id"] if "erp" in self.entries else ""

    def mismatch(self, ids: dict[str, str]) -> str:
        if not self.entries:
            return ""  # Standalone read of two pre-existing records.
        if not self.root or "erp" not in ids:
            return "Missing ERP registration"
        for name, (key, row) in self.entries.items():
            saved = row["result"]
            expected = [self.order, self.scope]
            if name == "treasury":
                expected.append(ids["erp"])
            if row["digest"] != intent.digest(expected) or row["root_run_id"] != self.root:
                return "Ledger scope or ERP association changed"
            if row["state"] not in {"UNVERIFIED", "VERIFIED"} or saved.get("status") not in {
                "POSTED", "RECONCILED", "UNVERIFIED"
            }:
                return "No eligible write to reconcile"
            if saved.get("root_run_id") != self.root or saved.get("action_id") != row["action_id"]:
                return "Write reference changed"
            refs = saved.get("verified_refs")
            receipts = saved.get("receipt_refs")
            sends = saved.get("send_refs")
            if not all(isinstance(v, dict) for v in (refs, receipts, sends)):
                return "Missing original write evidence"
            if sends.get(name) != row["action_id"]:
                return "Missing dispatch evidence"
            actions = saved.get("actions", [])
            if (not isinstance(actions, list) or any(not isinstance(a, dict) for a in actions)
                    or len(actions) != len(sends) or row["action_id"] not in [a.get("action_id") for a in actions]):
                return "Invalid action references"
            if name == "erp" and saved.get("sync_treasury") is not False:
                if "treasury" not in self.entries or "treasury" not in sends:
                    return "Missing treasury registration"
            for action in actions:
                target = "erp" if action.get("kind") == "CREATE" else "treasury"
                if target not in self.entries:
                    return "Missing linked action"
                other_key, other = self.entries[target]
                if (action.get("kind") != other_key[2] or action.get("operation") != other_key[2]
                        or action.get("tenant") != other_key[0]
                        or action.get("target") != PROFILE or action.get("action_id") != other["action_id"]
                        or sends.get(target) != other["action_id"]):
                    return "Linked action changed"
            if name == "treasury" and not refs.get("erp"):
                return "Missing original ERP row"
            if any(not rid or ids.get(book) != rid for book, rid in refs.items()):
                return "First verified ledger row changed"
            if any(not rid or ids.get(book) != rid for book, rid in receipts.items()):
                return "Receipt mismatch"
        return ""

    def reconcile(self, ledger, run_id: str, tool: str, skill, ids: dict, rate: float) -> dict:
        """Append one read-only finding and project it onto the original uncertain sends."""
        with recovery_lock(self.db):
            current = self.load(self.db, self.order, self.scope)
            if not current.mismatch(ids):
                if cached := current.replay(ledger, ids):
                    return cached
                if current.pending and not ledger.writes_frozen():
                    return current._seal_read(ledger, run_id, tool, skill, ids, rate)
            return {"status": "REVIEW_REQUIRED", "business_state": "REVIEW_REQUIRED", "audit_status": "PENDING",
                    "idempotent_replay": True, "run_id": run_id, "root_run_id": self.root,
                    "reason": "Recovery evidence changed or is awaiting a signature"}

    def _seal_read(self, ledger, run_id, tool, skill, ids, rate):
        pending = self.pending
        saved = pending[0][1]["result"]
        refs = {name: [rid] for name, rid in ids.items()}
        refs.update(write_action_id=saved["action_id"], actions=saved["actions"], root_run_id=self.root)
        facts = evidence(run_id, PROFILE, "RECONCILED", skill=skill, level="LEDGER", refs=refs)
        bundle = ledger.seal(AuditBundle(
            run_id=run_id, idempotency_key=self.order["idempotency_key"], tool_name=tool,
            tier_used="Tier0_Protocol", evidence_v2=facts, outcome="RECONCILED", twin_verified=False,
            reconciliation_rate=rate, approver_signature="read_only_recovery",
        ))
        return {**self._apply_read(bundle, ids), "recovery_recorded": True}

    def replay(self, ledger, ids: dict) -> dict | None:
        """Finance always rereads both books. An unchanged signed finding needs no new seal."""
        if not self.entries or self.pending:
            return None
        row = self.entries["treasury" if "treasury" in self.entries else "erp"][1]
        saved = row["result"]
        if (row["state"] != "VERIFIED" or saved.get("status") != "RECONCILED"
                or saved.get("verified_refs") != ids or not row["evidence_ref"]
                or row["evidence_ref"] != saved.get("audit_sha256") or not ledger.verify_audit_chain()):
            return None
        for bundle in reversed(ledger.list_bundles()):
            if (bundle.bundle_sha256 == row["evidence_ref"] and bundle.outcome == "RECONCILED"
                    and bundle.idempotency_key == self.order["idempotency_key"] and bundle.run_id == saved["run_id"]):
                return {**saved, **projection(bundle), "action_id": saved["actions"][0]["action_id"],
                        "idempotent_replay": True}
        return None

    def _apply_read(self, bundle, ids):
        saved = self.pending[0][1]["result"]
        result = {**saved, **projection(bundle), "status": "RECONCILED", "verified_refs": ids,
                  "run_id": bundle.run_id, "reconciliation_rate": bundle.reconciliation_rate}
        return self._apply(result)

    def _apply(self, result):
        if result.get("audit_status") == "SEALED":
            # Finish the root last. A restart in between can still discover
            # this seal through the unresolved root without another submission.
            for key, row in reversed(self.pending):
                store.finish(self.db, key, row["action_id"], {**result, "action_id": row["action_id"]},
                             evidence_ref=result["audit_sha256"])
        return {**result, "idempotent_replay": True}

    def resume(self, ledger) -> dict | None:
        """Consume the original audit seal, including a delayed seal of a read-only recovery."""
        if not self.pending:
            return None
        with recovery_lock(self.db):
            current = self.load(self.db, self.order, self.scope)
            if current.pending:
                return current._restore(ledger)
            key, old = self.pending[0]
            row = store.inspect_operation(self.db, key)
            if (row and row["state"] == "VERIFIED" and row["evidence_ref"]
                    and row["action_id"] == old["action_id"] and row["digest"] == old["digest"]):
                return {**row["result"], "idempotent_replay": True}
            return None

    def _restore(self, ledger):
        saved = self.pending[0][1]["result"]
        if saved.get("status") in {"POSTED", "RECONCILED"} and saved.get("audit_status") == "PENDING":
            result = dict(saved)
            ledger.resolve_pending([result])
            if result["audit_status"] == "SEALED" and not self.mismatch(result.get("verified_refs") or {}):
                return self._apply(result)
        if saved.get("status") != "UNVERIFIED" or not ledger.verify_audit_chain():
            return None
        for bundle in reversed(ledger.list_bundles()):
            refs = (bundle.evidence_v2 or {}).get("evidence_refs", {})
            if (bundle.outcome != "RECONCILED" or bundle.approver_signature != "read_only_recovery"
                    or bundle.idempotency_key != self.order["idempotency_key"]
                    or refs.get("root_run_id") != self.root or refs.get("actions") != saved.get("actions")
                    or not refs.get("write_action_id") or refs["write_action_id"] != saved.get("action_id")):
                continue
            ids = {name: refs[name][0] for name in self.entries
                   if isinstance(refs.get(name), list) and len(refs[name]) == 1}
            if ids.keys() == self.entries.keys() and not self.mismatch(ids):
                return self._apply_read(bundle, ids)
        return None


@dataclass
class VoidRecovery:
    """Bind a fresh all-target compensation proof to the original void attempts."""

    db: Path
    root: str
    actions: list[dict]
    entries: list[tuple[store.Key, dict, str]]

    @classmethod
    def load(cls, db: Path, plan: VoidPlan, order: dict, scope: tuple):
        creation = store.inspect_operation(db, intent.identity(scope[3], PROFILE, "CREATE", plan.key))
        root = creation["root_run_id"] if creation else plan.run_id
        actions = creation["result"].get("actions", []) if creation else []
        if creation and (creation["digest"] != intent.digest([order, scope])
                         or creation["result"].get("run_id") != plan.run_id):
            raise ValueError("Different compensation source")
        entries = []
        for item in plan.created:
            tenant = scope[3] if item.target == "erp" else scope[4]
            key = intent.identity(tenant, PROFILE, "VOID_OWNED", plan.key)
            row = store.inspect_operation(db, key)
            if not row:
                continue  # A pre-existing void has no local action to complete.
            if (row["digest"] != intent.digest([order, scope, item.rowid]) or row["root_run_id"] != root
                    or row["state"] not in {"UNVERIFIED", "VERIFIED"}
                    or not any(a.get("kind") == "VOID_OWNED" and a.get("target") == PROFILE
                               and a.get("tenant") == tenant and a.get("action_id") == row["action_id"]
                               for a in actions)):
                raise ValueError("Void action or source changed")
            entries.append((key, row, item.rowid))
        return cls(db, root, actions, entries)

    def sealed(self, ledger, proof):
        """Reuse only an already signed proof of this exact reverse list, after fresh readback."""
        if not self.entries or not ledger.verify_audit_chain():
            return None
        for bundle in reversed(ledger.list_bundles()):
            refs = (bundle.evidence_v2 or {}).get("evidence_refs", {})
            previous = refs.get("compensation") or {}
            if (bundle.outcome == "ROLLED_BACK" and bundle.idempotency_key == self.entries[0][0][3]
                    and refs.get("actions") == self.actions
                    and previous.get("original_run_id") == proof["original_run_id"]
                    and len(previous.get("targets", [])) == len(proof["targets"])
                    and all(old.get(k) == current[k] for old, current in zip(previous["targets"], proof["targets"], strict=False)
                            for k in ("target", "source", "rowid", "status"))):
                return bundle
        return None

    def apply(self, bundle):
        if bundle.outcome == "ROLLED_BACK" and bundle.bundle_sha256:
            for key, row, rid in self.entries:
                if row["state"] == "UNVERIFIED":
                    store.finish(self.db, key, row["action_id"], {"original": rid}, evidence_ref=bundle.bundle_sha256)


def project_recoveries(rows: list[dict], ledger) -> list[dict]:
    """Join signed non-HTTP recoveries to existing HTTP runs without rewriting their events."""
    origins = {(r["root_run_id"], r["idempotency_key"]): r for r in rows
               if r.get("profile_id") == PROFILE and r.get("root_run_id") and r.get("idempotency_key")
               and r.get("status") in {"REVIEW_REQUIRED", "UNVERIFIED"}}
    if not origins or not ledger.verify_audit_chain():
        return rows
    recorded = {(r.get("root_run_id"), r.get("run_id")) for r in rows if r.get("profile_id") == PROFILE}
    extra = []
    for bundle in ledger.list_bundles():
        if (bundle.approver_signature != "read_only_recovery"
                or bundle.outcome not in {"RECONCILED", "ROLLED_BACK"}):
            continue
        refs = (bundle.evidence_v2 or {}).get("evidence_refs", {})
        root = refs.get("root_run_id")
        original = origins.get((root, bundle.idempotency_key))
        if (not original or (root, bundle.run_id) in recorded or not refs.get("actions")
                or refs["actions"] != original.get("actions")):
            continue
        extra.append({**original, **projection(bundle), "created_at": bundle.created_at,
                      "run_id": bundle.run_id, "status": bundle.outcome, "summary": bundle.outcome,
                      "healed": False, "latency_ms": 0, "token_used": 0})
    if not extra:
        return rows
    return sorted(extra + rows, key=lambda r: str(r.get("created_at") or ""), reverse=True)[:200]
