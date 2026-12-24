"""One local execution per business order. Routing alone grants no write authority."""
from __future__ import annotations

import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from uuid import uuid4

from packages.openjiuwen_legacy_mcp import intent, operation_store as store

ACTIONS = {"CREATE", "SYNC_TREASURY", "VOID_OWNED", "EXPORT"}
TOOLS = {
    "leader": {"swarmflow.dispatch", "mcp.list_tools", "budget.check"},
    "scout": {"twin.capture_snapshot", "dom.extract_a11y", "ledger.read"},
    "weaver": {"twin.run_healing", "twin.verify_invariants", "jit.compile"},
    "runner": ACTIONS,
    "guardian": {"policy.evaluate", "checkpointer.suspend", "checkpointer.resume", "permit.authorize"},
    "auditor": {"reconciler.verify", "ledger.append"},
}


def route(phase: str, action: str) -> str:
    if phase in {"SENDING", "UNVERIFIED"}:
        return "scout"
    if action not in ACTIONS:
        return "stop"
    return {"RESERVED": "guardian", "AUTHORIZED": "runner", "OBSERVED": "auditor"}.get(phase, "stop")


@dataclass(frozen=True, slots=True)
class SnapshotReader:
    """Scout receives only capture. The adapter owns the live page and recorder."""

    capture: Callable

    @classmethod
    def bind(cls, capture, page, recorder, secrets):
        async def read(**metadata):
            return await capture(page, recorder=recorder, registered_secrets=secrets, **metadata)
        return cls(read)


@dataclass(frozen=True, slots=True)
class LedgerReader:
    """Settlement observation and reconciliation have no submission API."""

    read: Callable
    reconcile: Callable


def guarded_adapter(fn):
    """This adapter invokes the supplied gate at its first possible effect."""
    fn.supports_write_gate = True
    return fn


def _new_id():
    return uuid4().hex


@dataclass
class Action:
    db: Path
    key: store.Key
    action_id: str
    kind: str
    phase: str = "RESERVED"
    scope: str = ""
    original: str = ""

    def authorize(self, binding, deadline: float):
        if route(self.phase, self.kind) != "guardian":
            raise PermissionError("Unknown or already dispatched action")
        self.scope = intent.digest([self.kind, binding])
        store.authorize(self.db, self.key, self.action_id, self.scope, deadline)
        self.phase = "AUTHORIZED"

    def renew(self, *, confirmed_unsent: bool):
        if self.phase != "AUTHORIZED" or confirmed_unsent is not True:
            raise PermissionError("Cannot repeat a possible send")
        store.revoke(self.db, self.key, self.action_id)
        self.phase = "REVOKED"
        replacement = _new_id()
        store.renew(self.db, self.key, self.action_id, replacement, confirmed_unsent=True)
        self.action_id, self.phase, self.scope = replacement, "RESERVED", ""

    def consume(self):
        if route(self.phase, self.kind) != "runner":
            raise PermissionError("No live Runner permit")
        store.consume(self.db, self.key, self.action_id, self.scope)
        self.phase = "SENDING"

    def finish(self, result):
        if self.phase == "SENDING":
            ref = result.get("audit_sha256", "")
            if self.kind == "VOID_OWNED" and self.original and result.get("status") == "ROLLED_BACK" and ref:
                result = {"original": self.original}
            store.finish(self.db, self.key, self.action_id, result, evidence_ref=ref)
        elif self.phase in ("AUTHORIZED", "RESERVED"):
            store.close_unsent(self.db, self.key, self.action_id, result)
        self.phase = store.inspect_operation(self.db, self.key)["state"]


class WriteGate:
    """One invocation of one adapter. Revalidate the policy on subsequent UI interactions."""

    def __init__(self, action: Action, check):
        self.action = action
        self.action_id = action.action_id
        self.check = check
        self.started = False

    def _check_current(self):
        self.check()
        # renew() changes the Action in place. A delayed callback still owns only its original permit.
        if self.action.action_id != self.action_id:
            raise PermissionError("Write callback belongs to an earlier action")

    def dispatch(self, adapter):
        self._check_current()
        if getattr(adapter, "supports_write_gate", False) is not True:
            # A legacy adapter cannot prove where it first writes.
            self()

    def __call__(self):
        self._check_current()
        if not self.started:
            self.action.consume()
            self.started = True
        else:
            row = store.inspect_operation(self.action.db, self.action.key)
            if not row or row["action_id"] != self.action.action_id or row["state"] != "SENDING":
                raise PermissionError("Action is no longer current")


# Only public projections. Do not cache document contents, controls, secrets or images.
_PROJECTION = {"run_id", "root_run_id", "action_id", "status", "approval_id", "interrupt_id",
               "audit_status", "audit_sha256", "evidence_level", "business_state", "twin_state",
               "receipt_refs", "verified_refs", "send_refs", "sync_treasury", "reconciliation_rate",
               "business_id", "idempotency_key", "profile_id", "actions"}


@dataclass
class Run:
    db: Path
    run_id: str
    root_run_id: str = ""
    approval: str = ""
    budget: object = None
    deadline: float = field(default_factory=lambda: time.time() + 300)
    snapshot_version: str = ""
    seq: int = 0
    proposed: str = field(default_factory=_new_id)
    phase: str = "PLANNING"
    actions: list[Action] = field(default_factory=list)

    def __post_init__(self):
        self.root_run_id = self.root_run_id or self.run_id

    @property
    def action_id(self):
        return self.actions[0].action_id if self.actions else self.proposed

    @property
    def current(self):
        return self.actions[-1]

    def event(self, data):
        self.seq += 1
        role = data.get("role") or data.get("to_role") or "leader"
        action = next((a for a in self.actions if a.action_id == data.get("action_id")),
                      self.current if self.actions else None)
        return {**data, "run_id": self.run_id, "root_run_id": self.root_run_id,
                "seq": self.seq, "source": role, "action_id": action.action_id if action else self.proposed,
                "phase": action.phase if action else self.phase,
                "outcome": data.get("outcome") or data.get("role_status") or data.get("status") or "RUNNING",
                "evidence_level": data.get("evidence_level") or "NONE"}

    def attach(self, key, kind):
        self.actions.append(Action(self.db, key, self.proposed if not self.actions else _new_id(), kind))
        return self.current

    def claim(self, key, kind, digest, *, target_version="", pending_check=None):
        """After policy, before granting any access to a write adapter."""
        if kind not in ACTIONS:
            raise PermissionError("Unsupported operation")
        action_id = self.proposed if not self.actions else _new_id()
        if self.approval and not self.actions:
            if not store.resume(self.db, key, digest, self.approval, self.root_run_id, action_id):
                return {"status": "REVIEW_REQUIRED", "run_id": self.run_id, "reason": "No matching reservation"}
        else:
            state = store.reserve(self.db, key, digest, root_run_id=self.root_run_id, action_id=action_id,
                                  legacy_digest=target_version)
            if state != "NEW":
                row = store.inspect_operation(self.db, key)
                if state == "CONFLICT":
                    return {"status": "UNVERIFIED" if target_version and row["legacy_digest"] != target_version
                            else "REVIEW_REQUIRED", "reason": "CONFLICT", "run_id": self.run_id}
                if not self.actions:
                    self.proposed, self.root_run_id, self.phase = row["action_id"], row["root_run_id"], row["state"]
                pending = row["state"] == "PENDING_APPROVAL"
                if pending and not (pending_check and row["result"].get("status") == "PENDING_APPROVAL"
                                    and row["result"].get("interrupt_id") == row["interrupt_id"]
                                    and pending_check(row)):
                    self.phase = "REVIEW_REQUIRED"
                    return {"status": self.phase, "run_id": self.run_id, "reason": "Approval is no longer current",
                            "action_id": row["action_id"], "root_run_id": row["root_run_id"], "idempotent_replay": True}
                if state == "REPLAY" or pending:
                    return {**row["result"], "action_id": row["action_id"], "root_run_id": row["root_run_id"],
                            "idempotent_replay": True}
                return {"status": "UNVERIFIED" if state == "HOLD" and row["state"] in ("SENDING", "UNVERIFIED")
                        else "REVIEW_REQUIRED", "reason": state, "run_id": self.run_id,
                        "action_id": row["action_id"], "root_run_id": row["root_run_id"],
                        "interrupt_id": row["interrupt_id"], "idempotent_replay": True}
        self.actions.append(Action(self.db, key, action_id, kind))
        return None

    @asynccontextmanager
    async def guard(self, sync=False):
        try:
            yield
        except BaseException:
            for action in self.actions:
                row = store.inspect_operation(self.db, action.key)
                if row and row["action_id"] == action.action_id and row["state"] in ("SENDING", "AUTHORIZED", "RESERVED"):
                    action.finish(self.bind({"status": "UNVERIFIED", "run_id": self.run_id, "sync_treasury": sync}))
            raise

    def bind(self, data):
        if self.actions:
            if self.approval:
                data.setdefault("interrupt_id", self.approval)
            data.update(action_id=self.action_id, root_run_id=self.root_run_id, approval_id=self.approval,
                        actions=[{"kind": a.kind, "action_id": a.action_id, "tenant": a.key[0],
                                  "target": a.key[1], "operation": a.key[2]} for a in self.actions])
        return data

    def finish(self, result):
        self.bind(result)
        projection = {k: result[k] for k in _PROJECTION if k in result}
        if result.get("audit_status") == "PENDING" and result.get("status") in {"POSTED", "RECONCILED"}:
            projection["evidence_v2"] = result["evidence_v2"]
        for action in reversed(self.actions):
            if action.phase not in {"RESERVED", "AUTHORIZED", "SENDING"}:
                continue
            if result.get("status") == "PENDING_APPROVAL" and result.get("interrupt_id"):
                store.suspend(self.db, action.key, action.action_id, projection)
                action.phase = "PENDING_APPROVAL"
            else:
                action.finish({**projection, "action_id": action.action_id})
        return result
