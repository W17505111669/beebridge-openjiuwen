"""Leader scheduling for the single-installation Excel order pilot."""
from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import time
from typing import Callable
from uuid import uuid4

from filelock import FileLock, Timeout

from packages.openjiuwen_legacy_mcp import intent, operation_store as store
from packages.openjiuwen_legacy_mcp.audit_facts import evidence, projection
from packages.openjiuwen_legacy_mcp.order_evidence import EvidenceRows, judge
from packages.openjiuwen_legacy_mcp.order_sheet import TEMPLATE_VERSION
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PolicyEngine
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle
from .runtime import Run, WriteGate
from .plan_library import PlanError, fence

TOOL = "erp.create_order"
PLAN = "excel-order-v1"
UNSENT = {"NOT_STARTED", "PENDING_APPROVAL", "READY", "RESERVED"}
UNCERTAIN = {"SENDING", "UNVERIFIED"}


class Conflict(RuntimeError):
    """Stale revision, held queue or unavailable target."""


class _Stopped(Exception):
    """An operator stopped the queue before dispatch."""


@dataclass(frozen=True)
class OrderTarget:
    """Local configuration. Only Runner receives create(order, *, gate, binding)."""
    tenant: str
    target: str
    skill_version: str
    identify: Callable[[], str]
    lookup: Callable[[str], EvidenceRows]
    create: Callable
    preflight: Callable | None = None
    snapshot: Callable[[], EvidenceRows] | None = None
    require_action_id: bool = False


def _target_preview(target: OrderTarget, rows: list[dict]) -> dict:
    """Advisory full-register view. Dispatch always queries each order again."""
    ledger = {}
    try:
        binding = target.identify()
        observed = target.snapshot()
        complete = bool(binding) and binding == target.identify() and observed.complete is True
        for record in observed:
            ledger.setdefault(record["idempotency_key"], []).append(record)
    except Exception:
        complete = False
    advice = []
    for row in rows:
        suggestion = row["suggestion"]
        if suggestion in ("READY", "NEEDS_APPROVAL"):
            expected = row["order"].copy()
            key = expected["idempotency_key"] = expected.pop("business_id")
            verdict = target.preflight(expected, ledger.get(key, []), complete=complete)
            if verdict == "HOLD" and complete:
                suggestion = "CONFLICT"
            elif suggestion != "NEEDS_APPROVAL" or verdict != "REQUEST_CREATE":
                suggestion = verdict
        advice.append(dict(source_row=row["source_row"], suggestion=suggestion))
    return dict(complete=complete, rows=advice, counts=dict(Counter(r["suggestion"] for r in advice)))


def next_action(state: str) -> str:
    if state in {"SENDING", "UNVERIFIED"}:
        return "READ_BACK"
    if state in {"VERIFIED", "FAILED", "REJECTED_BLOCKED", "CANCELLED", "ROLLED_BACK"}:
        return "PROJECT"
    return {"NOT_STARTED": "PREFLIGHT", "READY": "GATE",
            "PENDING_APPROVAL": "WAIT", "RESERVED": "RECHECK"}.get(state, "HOLD")


_SCHEMA = (
    """CREATE TABLE order_previews (preview_id TEXT PRIMARY KEY, data TEXT NOT NULL)""",
    """CREATE TABLE batches (
        batch_id TEXT PRIMARY KEY, preview_id TEXT UNIQUE NOT NULL, revision INTEGER NOT NULL,
        target TEXT NOT NULL, plan_version TEXT NOT NULL, state TEXT NOT NULL,
        account TEXT NOT NULL, skill TEXT NOT NULL, current_row INTEGER, reason_code TEXT DEFAULT '',
        export_state TEXT DEFAULT 'NOT_EXPORTED', file_ref TEXT DEFAULT '',
        export_revision INTEGER, snapshot_at TEXT)""",
    """CREATE TABLE batch_rows (
        batch_id TEXT NOT NULL, source_row INTEGER NOT NULL, operation_key TEXT NOT NULL,
        first_row INTEGER, state TEXT NOT NULL, reason_code TEXT NOT NULL,
        receipt_ref TEXT NOT NULL, updated_at TEXT NOT NULL, detail TEXT NOT NULL,
        blocked INTEGER DEFAULT 0, release_reason TEXT DEFAULT '',
        PRIMARY KEY(batch_id,source_row))""",
    """CREATE TABLE batch_events (
        batch_id TEXT NOT NULL, revision INTEGER NOT NULL, source_row INTEGER,
        state TEXT NOT NULL, reason_code TEXT NOT NULL, updated_at TEXT NOT NULL,
        run_id TEXT, action_id TEXT, interrupt_id TEXT, evidence_ref TEXT,
        PRIMARY KEY(batch_id,revision))""",
    "CREATE INDEX batch_blocked ON batch_rows(blocked, batch_id)",
)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _header(con, bid, revision=None):
    row = con.execute("SELECT * FROM batches WHERE batch_id=?", (bid,)).fetchone()
    if not row:
        raise KeyError(bid)
    if revision is not None and revision != row["revision"]:
        raise Conflict("STALE_REVISION")
    return dict(row)


def _event(con, bid, state, reason="", *, source=None, detail=None):
    detail = detail or {}
    con.execute("""UPDATE batches SET revision=revision+1,
                export_state=CASE WHEN export_state='EXPORTED' AND ?<>'EXPORTED'
                                  THEN 'SNAPSHOT' ELSE export_state END WHERE batch_id=?""", (state, bid))
    con.execute("""INSERT INTO batch_events
        SELECT batch_id,revision,?,?,?,?,?,?,?,? FROM batches WHERE batch_id=?""",
        (source, state, reason, _now(), detail.get("run_id"), detail.get("action_id"),
         detail.get("interrupt_id"), detail.get("evidence_ref"), bid))


def _queue(con, bid, state, reason="", current=None):
    con.execute("UPDATE batches SET state=?,reason_code=?,current_row=? WHERE batch_id=?",
                (state, reason, current, bid))
    _event(con, bid, state, reason)


def _row(con, bid, source):
    row = con.execute("SELECT * FROM batch_rows WHERE batch_id=? AND source_row=?", (bid, source)).fetchone()
    if not row:
        raise KeyError(source)
    return dict(row)


def _project(row):
    data = dict(row)
    return {**json.loads(data.pop("detail")), **data, "business_state": row["state"]}


def _transition(con, bid, source, state, reason="", *, blocked=False, **updates):
    """Row, event, dependent rows and queue freeze are one checkpoint."""
    old = _row(con, bid, source)
    if old["state"] == "CANCELLED":
        return
    receipt = updates.pop("receipt_ref", old["receipt_ref"])
    detail = {**json.loads(old["detail"]), **updates}
    con.execute("""UPDATE batch_rows SET state=?,reason_code=?,receipt_ref=?,updated_at=?,
                   detail=?,blocked=? WHERE batch_id=? AND source_row=?""",
                (state, reason, receipt, _now(), _json(detail), int(blocked), bid, source))
    _event(con, bid, state, reason, source=source, detail=detail)
    if blocked and not old["release_reason"] and _header(con, bid)["state"] != "CANCELLED":
        _queue(con, bid, "FROZEN", reason, source)
    if state not in UNSENT | UNCERTAIN and old["first_row"] == source:
        links = con.execute("""SELECT source_row FROM batch_rows
            WHERE batch_id=? AND first_row=? AND state='WAIT_FIRST'""", (bid, source)).fetchall()
        for link in links:
            fields = {key: detail[key] for key in (
                "run_id", "action_id", "interrupt_id", "erp_id", "evidence_ref", "verified_at")}
            _transition(con, bid, link[0], state, reason, receipt_ref=receipt,
                        disposition="REUSED" if state == "VERIFIED" else "", **fields)


def _snapshot(con, bid):
    result = _header(con, bid)
    data = json.loads(con.execute("SELECT data FROM order_previews WHERE preview_id=?",
                                  (result["preview_id"],)).fetchone()[0])
    rows = [_project(r) for r in con.execute(
        "SELECT * FROM batch_rows WHERE batch_id=? ORDER BY source_row", (bid,))]
    # A frozen or paused worker may not consume an approved decision yet.
    # Project it for the UI without authorizing a write or changing the worker's
    # reservation. The worker still revalidates the original scope on resume.
    approved = {tuple(r) for r in con.execute("""
        SELECT d.k,d.root_run_id,d.interrupt_id FROM operation_decisions d
        JOIN batch_rows br ON br.operation_key=d.k
        WHERE br.batch_id=? AND br.state='PENDING_APPROVAL' AND d.status='APPROVED'
        """, (bid,))}
    for row in rows:
        if (row["state"] == "PENDING_APPROVAL" and
                (row["operation_key"],row["run_id"],row["interrupt_id"]) in approved):
            row["business_state"] = "APPROVED_WAITING"
    if len(data["rows"]) != len(rows):
        raise store.StoreUnavailable("Incomplete batch")
    state = result["state"]
    actions = ["export"]
    if state == "RUNNING":
        actions.append("pause")
    if state in {"RUNNING", "PAUSED", "FROZEN", "AWAITING_APPROVAL"}:
        actions.extend(["resume", "cancel"])
    if state == "CANCELLED" and any(
            r["state"] == "UNVERIFIED" and r["blocked"] and not r["release_reason"] for r in rows):
        actions.append("resume")  # administrative release only, never dispatch a cancelled batch
    if any(r["state"] in UNCERTAIN or r["blocked"] for r in rows):
        actions.append("reconcile")
    return {**data, **result, "rows": rows, "counts": dict(Counter(r["business_state"] for r in rows)),
            "allowed_actions": actions, "source_count": len(data["rows"])}


def _blocked(con, account, *, exclude=""):
    # Also cover an exit just after B2 consumed the permit, before Leader projected SENDING.
    return con.execute("""SELECT r.batch_id,r.source_row FROM batch_rows r
        JOIN batches b USING(batch_id) LEFT JOIN operations o ON r.operation_key=o.k
        WHERE b.account=? AND r.batch_id<>? AND r.release_reason=''
        AND (r.blocked OR r.state='SENDING' OR
             (r.state='RESERVED' AND o.state IN ('SENDING','UNVERIFIED'))) LIMIT 1""",
        (account, exclude)).fetchone()


def _recover_first(con, bid):
    """Find consumed permits even when a worker died before projecting SENDING."""
    return {r[0] for r in con.execute("""SELECT r.source_row FROM batch_rows r
        LEFT JOIN operations o ON r.operation_key=o.k
        WHERE r.batch_id=? AND r.release_reason='' AND
        (r.state IN ('SENDING','UNVERIFIED') OR
         (r.state='RESERVED' AND o.state IN ('SENDING','UNVERIFIED','VERIFIED')))""", (bid,))}


def _account(target):
    if (not isinstance(target, OrderTarget) or not all(isinstance(x, str) and x.strip() == x and x
            for x in (target.tenant, target.target, target.skill_version))):
        raise Conflict("TARGET_DISABLED")
    return _json([target.tenant, target.target])


class OrderBatchService:
    """One serial worker per installation, with independent short control transactions."""

    def __init__(self, db: Path, *, checkpoint, ledger, threshold, resolve, export, sleep=time.sleep):
        self.db, self.checkpoint, self.ledger = db, checkpoint, ledger
        self.threshold, self.resolve, self.export, self.sleep = threshold, resolve, export, sleep
        self._worker = FileLock(str(db) + ".order-worker.lock")
        self._control = FileLock(str(db) + ".order-control.lock", timeout=5)

    def _initialize(self):
        self.db.parent.mkdir(parents=True, exist_ok=True)
        with store.transaction(self.db, initialize=True) as con:
            names = con.execute("""SELECT name FROM sqlite_master WHERE type='table' AND name IN
                ('order_previews','batches','batch_rows','batch_events')""").fetchall()
            if not names:
                for sql in _SCHEMA:
                    con.execute(sql)
            elif len(names) != 4:
                raise store.StoreUnavailable("Incomplete batch schema")
            elif "export_revision" not in {r["name"] for r in con.execute("PRAGMA table_info(batches)")}:
                con.execute("ALTER TABLE batches ADD COLUMN export_revision INTEGER")
                con.execute("ALTER TABLE batches ADD COLUMN snapshot_at TEXT")
                con.execute("UPDATE batches SET export_state='SNAPSHOT' WHERE export_state='EXPORTED'")

    def inspect_preview(self, preview, *, bound_target=None):
        """Read the target without issuing a startable ID in order_previews."""
        target = bound_target if bound_target is not None else self.resolve(preview["target"])
        if target is not None:
            version = intent.digest([_account(target), target.skill_version, PLAN])
            preview = dict(preview, target_version=version,
                           preview_id=intent.digest([preview["preview_id"], version]))
        advice = None
        if target and target.snapshot and target.preflight:
            advice = _target_preview(target, preview["rows"])
            if not advice["complete"]:
                # A held preview must never enable dispatch, even if an earlier upload succeeded.
                preview = dict(preview, target_unavailable=True,
                               preview_id=intent.digest([preview["preview_id"], "HOLD"]))
        return dict(preview, target_preview=advice) if advice else preview

    def remember(self, preview):
        self._initialize()
        inspected = self.inspect_preview(preview)
        data = {key:value for key,value in inspected.items() if key != "target_preview"}
        with store.transaction(self.db) as con:
            con.execute("INSERT OR IGNORE INTO order_previews VALUES(?,?)",
                        (data["preview_id"], _json(data)))
        return inspected

    def list_batches(self):
        self._initialize()
        with store.transaction(self.db) as con:
            return {"items": [dict(r) for r in con.execute("""SELECT batch_id,preview_id,
                revision,target,state,reason_code,current_row,export_state
                FROM batches ORDER BY rowid DESC""")]}

    def get(self, bid):
        with store.transaction(self.db) as con:
            return _snapshot(con, bid)

    def approval_state(self, rec):
        """Cancellation takes effect at the batch commit, including a crash before B2 cleanup."""
        with store.transaction(self.db) as con:
            saved = con.execute("""SELECT r.*, b.state AS queue_state FROM batch_rows r
                JOIN batches b USING(batch_id) WHERE r.batch_id=? AND r.source_row=?""",
                (rec.payload.get("batch_id"), rec.payload.get("source_row"))).fetchone()
            if not saved or saved["queue_state"] == "CANCELLED" or saved["state"] == "CANCELLED":
                return "INACTIVE"
            row = _project(saved)
            if row["run_id"] != rec.run_id:
                return "INACTIVE"
            if row["state"] == "PENDING_APPROVAL" and row["interrupt_id"] == rec.interrupt_id:
                return "BOUND"
            return "RECOVER_FIRST" if row["state"] in {"READY", "RESERVED"} else "INACTIVE"

    def claim_decision(self, rec, claim):
        # Serialize with cancellation. Never commit an approval that the batch cannot accept.
        with self._control:
            if self.approval_state(rec) != "BOUND":
                return "NOT_READY", {}
            return claim()

    def start(self, preview_id, *, confirmed_plan=None):
        self._initialize()
        with store.transaction(self.db) as con:
            existing = con.execute("SELECT batch_id FROM batches WHERE preview_id=?", (preview_id,)).fetchone()
            if existing:
                return _snapshot(con, existing[0]), False
            if confirmed_plan is not None:
                # The workflow endpoint supplies a frozen, rechecked preview.
                # Its persistence and batch creation must commit together.
                if (not confirmed_plan.get("workflow_plan")
                        or confirmed_plan.get("preview_id") != preview_id):
                    raise Conflict("NEW_PREVIEW_REQUIRED")
                data = {k:v for k,v in confirmed_plan.items() if k != "target_preview"}
                con.execute("INSERT INTO order_previews VALUES(?,?)",(preview_id,_json(data)))
            saved = con.execute("SELECT data FROM order_previews WHERE preview_id=?", (preview_id,)).fetchone()
            if not saved:
                raise KeyError(preview_id)
            data = json.loads(saved[0])
            if data.get("target_unavailable"):
                raise Conflict("INCOMPLETE_LOOKUP")
            if data["template_version"] != TEMPLATE_VERSION:
                raise Conflict("NEW_PREVIEW_REQUIRED")
            target = self.resolve(data["target"])  # local registry only
            account = _account(target)
            if data.get("target_version") != intent.digest([account, target.skill_version, PLAN]):
                raise Conflict("NEW_PREVIEW_REQUIRED")
            bid = uuid4().hex
            con.execute("""INSERT INTO batches(batch_id,preview_id,revision,target,plan_version,state,account,skill)
                VALUES(?,?,0,?,?,'RUNNING',?,?)""",
                (bid, preview_id, data["target"], PLAN, account, target.skill_version))
            for item in data["rows"]:
                source, suggestion = item["source_row"], item["suggestion"]
                state = {"READY": "NOT_STARTED", "NEEDS_APPROVAL": "NOT_STARTED",
                         "CONFLICT": "REVIEW_REQUIRED"}.get(suggestion, suggestion)
                key = ""
                if item["order"]:
                    key = _json(intent.identity(target.tenant, target.target, "CREATE", item["order"]["business_id"]))
                detail = dict(item, run_id=uuid4().hex, action_id="", interrupt_id="", disposition="",
                              erp_id="", evidence_ref="", verified_at="")
                reason = suggestion if state in {"INVALID", "REVIEW_REQUIRED", "EXCLUDED"} else ""
                con.execute("""INSERT INTO batch_rows(batch_id,source_row,operation_key,first_row,
                    state,reason_code,receipt_ref,updated_at,detail) VALUES(?,?,?,?,?,?,'',?,?)""",
                    (bid, source, key, item["first_row"], state, reason, _now(), _json(detail)))
                _event(con, bid, state, reason, source=source, detail=detail)
            _event(con, bid, "RUNNING")
            return _snapshot(con, bid), True

    def control(self, bid, revision, command, *, reason=""):
        with self._control:
            cancelled = []
            result = self._control_locked(bid, revision, command, reason, cancelled)
            for op in cancelled:
                store.close_unsent(self.db, tuple(json.loads(op["k"])), op["action_id"],
                                   {"status": "CANCELLED"}, interrupt_id=op["interrupt_id"])
        if command in ("pause", "cancel"):
            # The current row may finish after the pause was accepted. Release
            # _control before waiting: the worker itself takes that lock to write.
            try:
                with self._worker.acquire(timeout=3):
                    return self.get(bid)
            except Timeout:
                return self.get(bid)
        return result

    def _control_locked(self, bid, revision, command, reason, cancelled):
        with store.transaction(self.db) as con:
            batch = _header(con, bid)
            state, current = batch["state"], batch["current_row"]
            if revision != batch["revision"]:
                # An in-flight row updates the revision several times per second.
                # Pause/cancel can narrow the remaining work only within the same
                # queue epoch. Resume and releases always need the exact snapshot.
                if (command not in ("pause", "cancel") or state != "RUNNING"
                        or type(revision) is not int or not 1 <= revision < batch["revision"]):
                    raise Conflict("STALE_REVISION")
                progress = con.execute("""SELECT COUNT(*), COUNT(source_row)
                    FROM batch_events WHERE batch_id=? AND revision>?""", (bid, revision)).fetchone()
                if progress[0] != batch["revision"] - revision or progress[1] != progress[0]:
                    raise Conflict("STALE_REVISION")
            release_only = state == "CANCELLED" and command == "resume" and reason.strip()
            if state == "COMPLETED" or (state == "CANCELLED" and not release_only):
                raise Conflict("BATCH_STOPPED")
            if command == "pause" and state == "RUNNING":
                _queue(con, bid, "PAUSED", current=current)
            elif command == "cancel":
                _queue(con, bid, "CANCELLED")
                rows = con.execute("SELECT * FROM batch_rows WHERE batch_id=?", (bid,)).fetchall()
                for row in rows:
                    if row["state"] not in UNSENT:
                        continue
                    # A killed worker may not have projected its last B2 event yet.
                    op = con.execute("SELECT * FROM operations WHERE k=?", (row["operation_key"],)).fetchone()
                    if op and op["root_run_id"] == json.loads(row["detail"])["run_id"]:
                        if op["state"] in UNCERTAIN | {"VERIFIED"}:
                            _transition(con, bid, row["source_row"], "SENDING", blocked=True)
                            continue
                        if op["state"] in {"PENDING_APPROVAL", "AUTHORIZED", "RESERVED"}:
                            cancelled.append(op)
                    _transition(con, bid, row["source_row"], "CANCELLED")
            elif command == "resume":
                pending = con.execute("""SELECT source_row,state FROM batch_rows
                    WHERE batch_id=? AND blocked AND release_reason=''""", (bid,)).fetchall()
                if pending:
                    if not reason or any(r["state"] != "UNVERIFIED" for r in pending):
                        raise Conflict("VERIFY_FIRST")
                    for row in pending:
                        con.execute("UPDATE batch_rows SET release_reason=? WHERE batch_id=? AND source_row=?",
                                    (reason, bid, row["source_row"]))
                        _event(con, bid, "ALLOW_UNRELATED", reason, source=row["source_row"])
                elif reason:
                    raise Conflict("NO_UNCERTAIN_ROW")
                if release_only:
                    return _snapshot(con, bid)
                if _blocked(con, batch["account"], exclude=bid):
                    raise Conflict("TARGET_FROZEN")
                _queue(con, bid, "RUNNING", current=current)
            else:
                raise Conflict("INVALID_ACTION")
            return _snapshot(con, bid)

    def export_snapshot(self, bid, revision):
        # Independent of the ERP worker. A dead exporter cannot leave a permanent mutex.
        lock = FileLock(str(self.db) + ".export-" + intent.digest(bid) + ".lock", timeout=0)
        try:
            with lock:
                return self._export_locked(bid, revision)
        except Timeout:
            raise Conflict("EXPORT_IN_PROGRESS") from None

    def _export_locked(self, bid, revision):
        self._initialize()
        with store.transaction(self.db) as con:
            _header(con, bid, revision)
            snapshot = _snapshot(con, bid)
            captured = _now()
            snapshot.update(snapshot_at=captured, export_revision=revision)
            con.execute("UPDATE batches SET export_state='EXPORTING' WHERE batch_id=?", (bid,))
            _event(con, bid, "EXPORTING")
        try:
            ref = self.export(snapshot)
            if not isinstance(ref, str) or not ref.strip():
                raise ValueError("Missing export reference")
        except Exception:
            with store.transaction(self.db) as con:
                con.execute("UPDATE batches SET export_state='FAILED' WHERE batch_id=?", (bid,))
                _event(con, bid, "EXPORT_FAILED")
            raise store.StoreUnavailable("Export unavailable") from None
        with store.transaction(self.db) as con:
            state = "EXPORTED" if _header(con, bid)["revision"] == revision + 1 else "SNAPSHOT"
            con.execute("""UPDATE batches SET export_state=?,file_ref=?,export_revision=?,snapshot_at=?
                           WHERE batch_id=?""", (state, ref, revision, captured, bid))
            _event(con, bid, state)
            return _snapshot(con, bid)

    def _finish_queue(self, bid):
        with store.transaction(self.db) as con:
            if _header(con, bid)["state"] != "RUNNING":
                return
            pending = con.execute("""SELECT source_row FROM batch_rows WHERE batch_id=?
                AND state='PENDING_APPROVAL' ORDER BY source_row LIMIT 1""", (bid,)).fetchone()
            _queue(con, bid, "AWAITING_APPROVAL" if pending else "COMPLETED",
                   current=pending[0] if pending else None)

    def run(self, bid):
        """Called by a background thread. No database transaction spans target I/O."""
        with self._worker:
            with store.transaction(self.db) as con:
                batch = _snapshot(con, bid)
                recovery = _recover_first(con, bid)
            if batch["state"] != "RUNNING":
                return
            for row in sorted(batch["rows"], key=lambda item: item["source_row"] not in recovery):
                step = next_action(row["state"])
                read_first = row["source_row"] in recovery
                if step in {"PROJECT", "HOLD"} or row["release_reason"]:
                    continue
                with store.transaction(self.db) as con:
                    if _header(con, bid)["state"] != "RUNNING":
                        return
                    if not read_first and _blocked(con, batch["account"]):
                        _queue(con, bid, "FROZEN", "TARGET_FROZEN", row["source_row"])
                        return
                    con.execute("UPDATE batches SET current_row=? WHERE batch_id=?", (row["source_row"], bid))
                    _event(con, bid, "CHECK", source=row["source_row"], detail=row)
                try:
                    order = _Order(self, batch, row)
                    if read_first:
                        order.read_back()
                    else:
                        order.process()
                except _Stopped:
                    return
                except Exception as exc:
                    # Keep the last checkpoint. Recovery must inspect B2 before choosing any path.
                    with store.transaction(self.db) as con:
                        if _header(con, bid)["state"] == "RUNNING":
                            _queue(con, bid, "FROZEN", type(exc).__name__, row["source_row"])
                    return
            self._finish_queue(bid)

    def decision(self, record):
        """The approval router has already committed both the decision and its signature."""
        bid, source = record.payload["batch_id"], record.payload["source_row"]
        with self._worker:
            batch = self.get(bid)
            row = next(r for r in batch["rows"] if r["source_row"] == source)
            if (row["run_id"] != record.run_id or row["interrupt_id"] != record.interrupt_id
                    or row["state"] != "PENDING_APPROVAL"):
                raise Conflict("STALE_APPROVAL")
            if not record.execute_approved:
                _Order(self, batch, row).process()
            if batch["state"] == "AWAITING_APPROVAL":
                with store.transaction(self.db) as con:
                    if _header(con, bid)["state"] == "AWAITING_APPROVAL":
                        _queue(con, bid, "RUNNING", current=source)
                self.run(bid)
            elif batch["state"] == "RUNNING":
                self.run(bid)
            with store.transaction(self.db) as con:
                result = _project(_row(con, bid, source))
            status = result["state"]
            if record.execute_approved and status == "PENDING_APPROVAL":
                status = "APPROVED_WAITING"
            return dict(status=status, batch_id=bid, source_row=source,
                        run_id=record.run_id, action_id=result["action_id"],
                        interrupt_id=record.interrupt_id, evidence_ref=result["evidence_ref"])

    def reconcile(self, bid, revision, source_row=None):
        """Only fresh independent reads. This endpoint never restarts the queue."""
        with self._worker:
            with store.transaction(self.db) as con:
                _header(con, bid, revision)
                batch = _snapshot(con, bid)
                rows = [r for r in batch["rows"] if (r["state"] in UNCERTAIN or r["blocked"])
                        and source_row in (None, r["source_row"])]
                if not rows:
                    raise Conflict("NO_UNRESOLVED_ROW")
                _event(con, bid, "RECONCILE", source=source_row)
            for row in rows:
                order = _Order(self, batch, row)
                if row["state"] == "REVIEW_REQUIRED":
                    order.recheck_target()
                else:
                    order.read_back(manual=True)
            with store.transaction(self.db) as con:
                if (_header(con, bid)["state"] == "FROZEN" and not _blocked(con, batch["account"])):
                    _queue(con, bid, "PAUSED", "CHECK_COMPLETE")
                return _snapshot(con, bid)


class _Order:
    """A first row, scoped to a stable business identity and one persisted root run."""

    def __init__(self, service, batch, row):
        self.service, self.batch, self.row = service, batch, row
        self.db, self.bid, self.source = service.db, batch["batch_id"], row["source_row"]
        self.order, self.root = row["order"], row["run_id"]
        self.key = tuple(json.loads(row["operation_key"]))
        self.digest = intent.digest([TEMPLATE_VERSION, self.order])
        self.expected = {**self.order, "idempotency_key": self.key[-1]}
        del self.expected["business_id"]
        self.iid = row["interrupt_id"]
        self.target = None

    def update(self, state, reason="", **values):
        with store.transaction(self.db) as con:
            _transition(con, self.bid, self.source, state, reason, **values)
            self.row = _project(_row(con, self.bid, self.source))

    def control(self):
        with store.transaction(self.db) as con:
            return _header(con, self.bid)["state"]

    def identify(self):
        target = self.service.resolve(self.batch["target"])
        if (_account(target) != self.batch["account"] or target.skill_version != self.batch["skill"]
                or self.batch["template_version"] != TEMPLATE_VERSION or self.batch["plan_version"] != PLAN):
            raise Conflict("TARGET_CHANGED")
        self.target = self.target or target
        binding = self.target.identify()
        if not isinstance(binding, str) or not binding.strip():
            raise Conflict("TARGET_AMBIGUOUS")
        plan = self.batch.get("workflow_plan")
        if plan is not None:
            # A live adapter can outlast its registry entry. Neither its old
            # session nor the replacement may stand in for the other one.
            if (plan["instance"] != intent.digest([target.tenant, target.target, target.skill_version, binding])
                    or (target is not self.target and target.identify() != binding)):
                raise Conflict("TARGET_CHANGED")
        return binding

    def lookup(self, binding):
        rows = self.target.lookup(self.key[-1])
        if binding != self.identify() or not isinstance(rows, EvidenceRows):
            raise Conflict("TARGET_CHANGED")
        return rows

    def policy(self, binding):
        threshold = self.service.threshold()
        plan = self.batch.get("workflow_plan")
        if plan is not None and plan["policy"] != intent.digest(threshold):
            raise Conflict("BINDING_CHANGED")
        decision = PolicyEngine(threshold).evaluate(TOOL, amount=self.order["amount_minor"] / 100)
        if decision not in ("allow", "ask"):
            raise Conflict("DENIED_BY_POLICY")
        scope = intent.scope(self.key[1], "CREATE", self.key[-1], tenant=self.key[0],
            plan=[PLAN, self.batch["preview_id"], self.source, self.digest, binding, TOOL, False],
            skill=self.target.skill_version, threshold=threshold)
        return scope, decision

    def _claim_args(self, scope):
        return dict(tool=TOOL, key=self.key[-1], scope=scope, attempt=self.root, root=self.root)

    def _current_approval(self, scope):
        return (store.approved(self.db, self.key, self.root, self.iid)
                and self.service.checkpoint.current_claim(self.iid, **self._claim_args(scope)))

    def _pending(self, op):
        self.iid = op["interrupt_id"]
        try:
            rec = self.service.checkpoint.get(self.iid)
        except KeyError:
            self.update("REVIEW_REQUIRED", "MISSING_APPROVAL")
            return False
        if rec.status == "PENDING" and self.service.checkpoint.pending_matches(rec, op):
            if self.row["state"] != "PENDING_APPROVAL":
                self.update("PENDING_APPROVAL", interrupt_id=self.iid, action_id=op["action_id"])
            return False
        if rec.status == "APPROVED" and rec.execute_approved:
            if self.row["state"] == "PENDING_APPROVAL" and self.row["interrupt_id"] == self.iid:
                return True
            self.update("REVIEW_REQUIRED", "APPROVAL_NOT_PROJECTED", blocked=True)
            return False
        if rec.status == "PENDING" and op["decision_claimed"]:
            return False  # a decision may still be in flight
        state = {"REJECTED": "REJECTED_BLOCKED", "APPROVED": "APPROVED_NOT_EXECUTED"}.get(
            rec.status, "REVIEW_REQUIRED")
        store.close_unsent(self.db, self.key, op["action_id"], {"status": state}, interrupt_id=self.iid)
        self.update(state, state, interrupt_id=self.iid)
        return False

    def process(self):
        op = store.inspect_operation(self.db, self.key)
        if op:
            if op["digest"] != self.digest:
                return self.update("REVIEW_REQUIRED", "CONTENT_CONFLICT")
            if op["root_run_id"] != self.root:
                if op["state"] != "VERIFIED":
                    return self.update("REVIEW_REQUIRED", "PRIOR_OPERATION")
            elif op["state"] in UNCERTAIN | {"VERIFIED"}:
                return self.read_back()
            elif op["state"] == "PENDING_APPROVAL":
                if not self._pending(op):
                    return
            elif op["state"] not in {"RESERVED", "AUTHORIZED", "REVOKED"}:
                state = op["result"].get("status")
                if state not in ("REJECTED_BLOCKED", "APPROVED_NOT_EXECUTED"):
                    state = "REVIEW_REQUIRED"
                return self.update(state, "PRIOR_OPERATION")
            self.iid = op["interrupt_id"] if op["root_run_id"] == self.root else ""
        elif self.row["state"] not in {"NOT_STARTED", "READY"}:
            raise store.StoreUnavailable("Missing reservation")
        try:
            binding = self.identify()
            if self.iid:
                # Validate before even considering a matching record in a different window.
                scope, _ = self.policy(binding)
                authorized = (store.approved(self.db, self.key, self.root, self.iid)
                              and self.service.checkpoint.approval_matches(self.iid, **self._claim_args(scope)))
                if not authorized:
                    return self.update("REVIEW_REQUIRED", "APPROVAL_SCOPE_CHANGED", blocked=True)
            rows = self.lookup(binding)
        except Exception:
            return self.update("REVIEW_REQUIRED", "TARGET_UNAVAILABLE", blocked=True)
        if rows.complete is not True:
            return self.update("REVIEW_REQUIRED", "INCOMPLETE_LOOKUP", blocked=True)
        preflight = ("REQUEST_CREATE" if not rows else
                     "EXISTING" if judge(self.expected, rows, complete=True) == "VERIFIED" else "HOLD")
        if self.target.preflight and self.target.preflight(
                self.expected.copy(), list(rows), complete=True) != preflight:
            preflight = "HOLD"
        if preflight == "EXISTING":
            return self.verified(rows[0], "EXISTING")
        if preflight != "REQUEST_CREATE" or (op and op["root_run_id"] != self.root):
            return self.update("REVIEW_REQUIRED", "LEDGER_CONFLICT")
        scope, decision = self.policy(binding)
        if op is None:
            self.update("READY")
        try:
            with self.service._control, fence(self.db.parent, self.batch.get("workflow_plan")):
                run = self.authorize(op, scope, decision, binding)
        except PlanError:
            # An approval already recorded for this row may not authorize a
            # changed plan. Do not keep projecting it as awaiting a decision.
            return self.update("REVIEW_REQUIRED", "APPROVAL_SCOPE_CHANGED", blocked=True)
        if run:
            self.dispatch(run, binding, scope, decision)

    def authorize(self, op, scope, decision, binding):
        """Caller holds the queue control lock and the version fence."""
        if self.control() != "RUNNING":
            raise _Stopped
        run = self.reserve(op, scope, decision)
        if not run:
            return
        self.update("RESERVED", action_id=run.action_id, interrupt_id=self.iid,
                    send_binding=intent.digest(binding), require_action_id=self.target.require_action_id)
        run.current.authorize(scope, run.deadline)
        return run

    def reserve(self, op, scope, decision):
        run = Run(self.db, self.root, approval=self.iid)
        if self.iid:
            # Under the control lock, after lookup and the RUNNING check. A pause in
            # Scout must leave the one-time claim available for the resumed worker.
            claimed = asyncio.run(self.service.checkpoint.claim_approval(
                self.iid, **self._claim_args(scope), continuation=op["state"] != "PENDING_APPROVAL"))
            if not claimed or not self._current_approval(scope):
                self.update("REVIEW_REQUIRED", "APPROVAL_SCOPE_CHANGED", blocked=True)
                return None
        if op and op["state"] in {"RESERVED", "REVOKED", "AUTHORIZED"}:
            # Exclusive worker lock plus B2's state and history prove that this permit never sent.
            if any(e["phase"] == "SENDING" for e in store.events(self.db, self.key)):
                raise Conflict("CANNOT_PROVE_UNSENT")
            if op["state"] == "AUTHORIZED":
                store.revoke(self.db, self.key, op["action_id"])
            store.renew(self.db, self.key, op["action_id"], run.action_id, confirmed_unsent=True)
            run.attach(self.key, "CREATE")
        elif run.claim(self.key, "CREATE", self.digest):
            self.update("REVIEW_REQUIRED", "RESERVATION_CONFLICT")
            return None
        if intent.gate(decision, bound=bool(self.iid)) == "PENDING_APPROVAL":
            rec = self.service.checkpoint.suspend(
                self.root, self.key[-1], TOOL, "高额订单，请核对客户、日期和金额", "HIGH", 1,
                dict(app_type="order_batch", profile_id=self.batch["target"], intent=scope,
                     batch_id=self.bid, source_row=self.source, sync_treasury=False,
                     **({"workflow_plan":self.batch["workflow_plan"]} if "workflow_plan" in self.batch else {}),
                     write_phase="PRE_SUBMIT", amount=self.order["amount_minor"] / 100,
                     vendor=self.order["customer_id"], **self.order))
            run.finish({"status": "PENDING_APPROVAL", "run_id": self.root, "interrupt_id": rec.interrupt_id})
            self.update("PENDING_APPROVAL", action_id=run.action_id, interrupt_id=rec.interrupt_id)
            return None
        return run

    def dispatch(self, run, binding, scope, decision):
        def check():
            if self.control() != "RUNNING":
                raise _Stopped
            if (self.identify() != binding or self.policy(binding) != (scope, decision)
                    or (self.iid and not self._current_approval(scope))):
                raise Conflict("BINDING_CHANGED")
            self.service.ledger.check_write()

        gate = WriteGate(run.current, check)
        active = True

        def before_effect():
            with self.service._control, fence(self.db.parent, self.batch.get("workflow_plan")):
                if not active or gate.started:
                    raise PermissionError("CREATE already closed")
                gate()
                self.update("SENDING", **before_effect.dispatch_metadata)

        before_effect.action_id = run.action_id
        before_effect.dispatch_metadata = {}
        response = {}
        try:
            check()
            response = self.target.create(self.order.copy(), gate=before_effect, binding=binding)
        except _Stopped:
            if not gate.started:
                raise
        except Exception as exc:
            # The transport error cannot establish whether the target committed the order.
            logging.getLogger(__name__).warning("Order dispatch action_id=%s exception=%s",
                                                run.action_id, type(exc).__name__)
        finally:
            active = False
        if not gate.started:
            store.close_unsent(self.db, self.key, run.action_id, {"status": "REVIEW_REQUIRED"})
            return self.update("REVIEW_REQUIRED", "BEFORE_SEND", blocked=True)
        if isinstance(response, dict):
            rejected = response.get("status") == "REJECTED"
            receipt = str(response.get("receipt_ref") or "").strip()
            status = response.get("status")
            issue = status if status in ("NOT_DISPATCHED", "INVALID_RECEIPT") else ""
            if rejected or receipt or issue or status == "NO_RECEIPT":
                reason = issue or ("EXPLICIT_REJECTION" if rejected else "ACK_RECEIVED" if receipt else "NO_RECEIPT")
                self.update("SENDING", reason, explicit_rejection=rejected, receipt_ref=receipt,
                            received_ref=receipt, dispatch_issue=issue)
        self.read_back(binding=binding)

    def verified(self, observed, disposition):
        erp_id = str(observed["rowid"])
        action = self.row["action_id"] or uuid4().hex
        if not self.row["action_id"]:
            self.update("READY", action_id=action)
        if self.service.ledger.writes_frozen():
            return self.audit_hold(disposition, "AUDIT_PENDING")
        # If sealing committed immediately before an exit, never re-sign this action.
        matches = [b for b in self.service.ledger.list_bundles()
                   if (b.evidence_v2 or {}).get("action_id") == action]
        refs = dict(batch_id=self.bid, source_row=self.source, erp_id=erp_id, disposition=disposition,
                    order_digest=self.digest, target=self.batch["account"], verified_at=_now())
        if "workflow_plan" in self.batch:
            refs["workflow_plan"] = self.batch["workflow_plan"]
        if disposition == "CREATED":
            refs["send_binding"] = self.row.get("send_binding")
        facts = evidence(self.root, self.batch["target"], "POSTED", level="LEDGER",
                         refs=refs, app_type="order_batch")
        facts["action_id"] = action
        if matches:
            bundle = matches[0]
            facts["evidence_refs"]["verified_at"] = bundle.evidence_v2.get("evidence_refs", {}).get("verified_at")
            if (len(matches) != 1 or bundle.run_id != self.root or bundle.idempotency_key != self.key[-1]
                    or bundle.tool_name != TOOL or bundle.outcome != "POSTED"
                    or not facts["evidence_refs"]["verified_at"] or bundle.evidence_v2 != facts):
                return self.audit_hold(disposition, "AUDIT_MISMATCH")
        else:
            bundle = self.service.ledger.seal(AuditBundle(
                run_id=self.root, idempotency_key=self.key[-1], tool_name=TOOL,
                tier_used="OrderReadback", twin_verified=False, reconciliation_rate=1.0,
                outcome="POSTED", evidence_v2=facts))
        if not bundle.bundle_sha256:
            return self.audit_hold(disposition, "AUDIT_PENDING")
        result = dict(status="POSTED", run_id=self.root, action_id=action, **projection(bundle))
        if disposition == "CREATED":
            store.finish(self.db, self.key, action, result, evidence_ref=bundle.bundle_sha256)
        self.project_verified(result)

    def audit_hold(self, disposition, reason):
        state = "UNVERIFIED" if disposition == "CREATED" else "REVIEW_REQUIRED"
        self.update(state, reason, blocked=True)

    def recheck_target(self):
        """A pre-submit hold may release the queue, never authorize the held order."""
        try:
            rows = self.lookup(self.identify())
        except Exception:
            return
        if rows.complete is True:
            self.update("REVIEW_REQUIRED", self.row["reason_code"], target_rechecked_at=_now())

    def replay(self, op):
        result = op["result"]
        if self.service.ledger.verify_audit_chain():
            matches = [b for b in self.service.ledger.list_bundles()
                       if (b.evidence_v2 or {}).get("action_id") == op["action_id"]]
            if len(matches) == 1:
                bundle = matches[0]
                if (bundle.bundle_sha256 == op["evidence_ref"] == result.get("audit_sha256")
                        and bundle.run_id == self.root and bundle.idempotency_key == self.key[-1]
                        and bundle.tool_name == TOOL and bundle.outcome == "POSTED"
                        and result.get("action_id") == op["action_id"]
                        and result.get("evidence_v2") == bundle.evidence_v2):
                    return self.project_verified(result)
        self.audit_hold("CREATED", "AUDIT_MISMATCH")

    def project_verified(self, result):
        refs = result["evidence_v2"]["evidence_refs"]
        if not (store.verified_web(result) and refs.get("order_digest") == self.digest
                and refs["batch_id"] == self.bid and refs["source_row"] == self.source
                and refs["target"] == self.batch["account"] and refs["erp_id"]):
            raise Conflict("EVIDENCE_MISMATCH")
        self.update("VERIFIED", disposition=refs["disposition"], erp_id=refs["erp_id"],
                    receipt_ref=refs["erp_id"], verified_at=refs["verified_at"],
                    evidence_ref=result["audit_sha256"], action_id=result["action_id"])

    def read_back(self, *, binding=None, manual=False):
        op = store.inspect_operation(self.db, self.key)
        if (not op or op["root_run_id"] != self.root or op["digest"] != self.digest
                or op["action_id"] != self.row["action_id"] or op["state"] not in UNCERTAIN | {"VERIFIED"}):
            raise Conflict("RESERVATION_MISMATCH")
        if op["state"] == "VERIFIED":
            return self.replay(op)
        rejected = self.row.get("explicit_rejection", False)
        reason = "MISSING_EVIDENCE"
        for index, delay in enumerate([1, 3, 10] if manual else [0]):
            if index and self.control() == "CANCELLED":
                break
            if delay and self.control() != "CANCELLED":
                self.service.sleep(delay)
            cancelled = self.control() == "CANCELLED"
            try:
                current = self.identify()
                if intent.digest(current) != self.row.get("send_binding") or (binding and current != binding):
                    raise Conflict("TARGET_CHANGED")
                rows = self.lookup(current)
            except Conflict:
                reason = "TARGET_CHANGED"
                break
            except Exception:
                reason = "LOOKUP_UNAVAILABLE"
                if cancelled:
                    break
                continue
            verdict = judge(self.expected, rows, complete=rows.complete is True)
            if self.row.get("dispatch_issue"):
                reason = self.row["dispatch_issue"]
                break
            if verdict == "VERIFIED" and not rejected:
                if ((self.row.get("require_action_id") or self.target.require_action_id)
                        and getattr(rows, "source_action_id", None) != self.row["action_id"]):
                    reason = "ACTION_MISMATCH"
                    break
                if self.row["receipt_ref"] and self.row["receipt_ref"] != str(rows[0]["rowid"]):
                    reason = "RECEIPT_MISMATCH"
                    break
                return self.verified(rows[0], "CREATED")
            if rejected and rows.complete is True and not rows and not self.row["receipt_ref"]:
                if op["state"] == "SENDING":
                    store.finish(self.db, self.key, op["action_id"], {"status": "FAILED"})
                return self.update("FAILED", "REJECTED_NO_RECORD")
            if rows and rows.complete:
                reason = "CONFLICTING_EVIDENCE"
                break
            if cancelled:
                break
        if op["state"] == "SENDING":
            store.finish(self.db, self.key, op["action_id"], {"status": "UNVERIFIED"})
        self.update("UNVERIFIED", reason, blocked=True)
