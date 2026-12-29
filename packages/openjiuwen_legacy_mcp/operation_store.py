"""Single-installation claims. No timer, failed client, or approval releases a business key.

All transitions commit their event before returning. Callers run the policy and
approval checks first, consume immediately before the effect, then close with
a durable evidence reference only after verification. No external I/O in a claim.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
import math
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4

from filelock import FileLock
import psutil

from . import intent

Key = tuple[str, ...]
_SCHEMA = (
    "CREATE TABLE operation_version (version INTEGER PRIMARY KEY, installation TEXT NOT NULL)",
    """CREATE TABLE operations (
        k TEXT PRIMARY KEY, digest TEXT NOT NULL, state TEXT NOT NULL,
        root_run_id TEXT NOT NULL, action_id TEXT NOT NULL UNIQUE,
        interrupt_id TEXT NOT NULL DEFAULT '', legacy_digest TEXT NOT NULL DEFAULT '',
        result TEXT NOT NULL DEFAULT '{}', evidence_ref TEXT NOT NULL DEFAULT '')""",
    """CREATE TABLE operation_events (
        k TEXT NOT NULL, seq INTEGER NOT NULL, root_run_id TEXT NOT NULL, action_id TEXT NOT NULL,
        phase TEXT NOT NULL, evidence_ref TEXT NOT NULL, PRIMARY KEY(k,seq))""",
    """CREATE TABLE operation_permits (
        action_id TEXT PRIMARY KEY, k TEXT NOT NULL, scope TEXT NOT NULL,
        expiry REAL NOT NULL, consumed_at REAL, revoked_at REAL)""",
    """CREATE TABLE operation_sources (
        profile TEXT NOT NULL, source_key TEXT NOT NULL, k TEXT NOT NULL,
        version INTEGER NOT NULL, PRIMARY KEY(profile,source_key))""",
    """CREATE TABLE operation_decisions (
        interrupt_id TEXT PRIMARY KEY, root_run_id TEXT NOT NULL, k TEXT NOT NULL, status TEXT NOT NULL)""",
    "CREATE INDEX events_by_action ON operation_events(action_id)",
    "CREATE INDEX sources_by_key ON operation_sources(k)",
    "CREATE INDEX permits_by_key ON operation_permits(k)",
    "CREATE INDEX decisions_by_key ON operation_decisions(k)",
)
_REQUESTS = """CREATE TABLE requests (
    profile TEXT NOT NULL, k TEXT NOT NULL, digest TEXT NOT NULL,
    state TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(profile,k))"""


class StoreUnavailable(RuntimeError):
    """The shared installation could not be identified or its transaction failed."""


def web_key(profile: str, reference: str) -> Key:
    return intent.identity("local", intent.web_target(profile.strip()), "SUBMIT", reference)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _key(key: Key) -> str:
    if len(key) != 4 or any(not isinstance(v, str) or not v.strip() for v in key):
        raise ValueError("Expected a complete business identity")
    tenant, target, action, reference = intent.identity(*key)
    if tenant == "local" and action in {"SUBMIT", "VOID_OWNED"}:
        target = intent.web_target(target)
    return _json((tenant, target, action, reference))


def _one(cursor):
    if cursor.rowcount != 1:
        raise RuntimeError("Operation no longer eligible for this transition")


def _event(con, k, ref=""):
    if con.execute("SELECT state FROM operations WHERE k=?", (k,)).fetchone()[0] == "RESERVED":
        proc = psutil.Process()
        con.execute("""INSERT OR IGNORE INTO operation_owners
                       SELECT action_id,?,? FROM operations WHERE k=?""",
                    (proc.pid, proc.create_time(), k))
    _one(con.execute("""INSERT INTO operation_events
        SELECT k,(SELECT coalesce(max(seq),0)+1 FROM operation_events WHERE k=?),
               root_run_id,action_id,state,? FROM operations WHERE k=?""", (k, ref, k)))


def _insert(con, k, digest, state, root, action, *, interrupt="", legacy="", result=None, ref=""):
    _one(con.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?,?,?)",
                     (k, digest, state, root, action, interrupt, legacy, _json(result or {}), ref)))
    _event(con, k, ref)


def _historical_proofs(directory):
    """Only the existing sealed audit chain can corroborate old POSTED projections."""
    from .audit_ledger import AuditLedger
    from .schemas import AuditBundle

    path = directory / "audit_ledger.json"
    if not path.is_file():
        return {}
    chain = json.loads(path.read_text(encoding="utf8"))
    previous, proofs = "GENESIS", {}
    for raw in chain:
        bundle = AuditBundle.model_validate(raw)
        if bundle.prev_bundle_sha256 != previous or bundle.bundle_sha256 != AuditLedger._compute_hash(bundle):
            return {}
        previous = bundle.bundle_sha256
        if bundle.outcome == "POSTED":
            proofs[previous] = (bundle.run_id, bundle.idempotency_key, bundle.evidence_v2)
    return proofs


def verified_web(result: dict) -> bool:
    facts = result.get("evidence_v2") or {}
    return (result.get("status") == "POSTED" and result.get("audit_status") == "SEALED"
            and bool(result.get("audit_sha256")) and isinstance(facts, dict)
            and facts.get("business_state") == result.get("business_state") == "VERIFIED"
            and facts.get("evidence_level") == result.get("evidence_level") == "LEDGER"
            and bool(facts.get("action_id")))


def _import_requests(con, directory):
    grouped = {}
    for row in con.execute("SELECT profile,k,digest,state,result FROM requests"):
        kind, _, profile = row["profile"].partition(":")
        if kind not in ("write", "approval"):
            continue
        k = _key(web_key(profile, row["k"]))
        grouped.setdefault(k, []).append(row)
        _one(con.execute("INSERT INTO operation_sources VALUES(?,?,?,1)", (row["profile"], row["k"], k)))
    proofs = _historical_proofs(directory) if grouped else {}
    for k, rows in grouped.items():
        # Both old scopes may contain the same final projection after a resume.
        row = rows[0]
        kind, _, profile = row["profile"].partition(":")
        digest = row["digest"]
        try:
            result = json.loads(row["result"])
        except ValueError:
            result = None
        same = all((r["digest"], r["state"], r["result"]) ==
                   (digest, row["state"], row["result"]) for r in rows)
        if (not isinstance(result, dict) or not same or not re.fullmatch("[0-9a-f]{64}", digest)
                or result.get("status") != row["state"] or result.get("profile_id", profile) != profile
                or result.get("idempotency_key", row["k"]) != row["k"]):
            result = {}
        run = result.get("run_id", "")
        root = result.get("root_run_id") or run
        interrupt = result.get("interrupt_id") or ""
        state, ref, action = "HOLD", "", uuid4().hex
        if kind == "approval" and len(rows) == 1 and result.get("status") == "PENDING_APPROVAL" and interrupt and root:
            state = "PENDING_APPROVAL"
        elif verified_web(result):
            facts = result["evidence_v2"]
            scope = facts.get("scope") or {}
            if (scope.get("profile_id") == profile and scope.get("run_id") == run
                    and proofs.get(result["audit_sha256"]) == (run, row["k"], facts)):
                state, ref, action = "VERIFIED", result["audit_sha256"], facts["action_id"]
        if state == "HOLD":
            result = {}
        _insert(con, k, digest, state, root or action, action,
                interrupt=interrupt, legacy=digest, result=result, ref=ref)


def _fresh_allowed(path):
    if any(Path(str(path) + suffix).exists() for suffix in ("-journal", "-wal", "-shm")):
        return False
    for name in ("run_history.json", "audit_ledger.json", "interrupts.json"):
        source = path.parent / name
        if not source.exists():
            continue
        rows = json.loads(source.read_text(encoding="utf8"))
        if name == "interrupts.json":
            if any((item.get("payload") or {}).get("order_digest") for item in rows.values()):
                return False
        elif rows:
            return False
    return True


def _initialize(path, marker):
    # A separate OS lock serializes bootstrapping across processes. Never interpret a
    # previously created, truncated, or unrecognized database as an empty store.
    fresh = not path.exists()
    if fresh:
        if not _fresh_allowed(path):
            raise StoreUnavailable("Historical state exists without its shared database")
        path.touch(exist_ok=False)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5)) as con, con:
        con.row_factory = sqlite3.Row
        con.execute("BEGIN IMMEDIATE")
        if fresh:
            con.execute(_REQUESTS)
        columns = [(r["name"], r["pk"]) for r in con.execute("PRAGMA table_info(requests)")]
        if columns != [("profile", 1), ("k", 2), ("digest", 0), ("state", 0), ("result", 0)]:
            raise StoreUnavailable("Unrecognized requests database")
        if con.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise StoreUnavailable("Corrupt requests database")
        for sql in _SCHEMA:
            con.execute(sql)
        # A stopped legacy process cannot later allocate a second order or decision.
        for op in ("INSERT", "UPDATE", "DELETE"):
            con.execute(f"""CREATE TRIGGER fence_{op} BEFORE {op} ON requests
                            BEGIN SELECT RAISE(ABORT,'Legacy writes disabled'); END""")
        _import_requests(con, path.parent)
        installation = uuid4().hex
        _one(con.execute("INSERT INTO operation_version VALUES(1,?)", (installation,)))
        # Failure at either side of this commit leaves the store unavailable.
        with marker.open("x", encoding="ascii") as out:
            out.write(installation)


def _checkpoint(con, installation):
    """An independent witness for single-file restores. Both DBs commit in one rollback journal set."""
    if any(con.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0] != "delete"
           for schema in ("main", "witness")):
        raise StoreUnavailable("Atomic registry recovery requires rollback journals")
    main = con.execute("SELECT 1 FROM main.sqlite_master WHERE name='operation_progress'").fetchone()
    side = con.execute("SELECT 1 FROM witness.sqlite_master WHERE name='progress'").fetchone()
    if bool(main) != bool(side):
        raise StoreUnavailable("Missing registry progress, review the latest consistent backup")
    if not main:
        con.execute("CREATE TABLE main.operation_owners (action_id TEXT PRIMARY KEY, pid INT, started REAL)")
        con.execute("CREATE TABLE main.operation_progress (revision TEXT NOT NULL)")
        con.execute("CREATE TABLE witness.progress (installation TEXT, revision TEXT, counts TEXT)")
        con.execute("INSERT INTO main.operation_progress VALUES('initial')")
        con.execute("INSERT INTO witness.progress VALUES(?, 'initial', ?)", (installation, _counts(con)))
    rows = con.execute("""SELECT 1 FROM main.operation_progress JOIN witness.progress USING(revision)
                          WHERE installation=? AND counts=?""", (installation, _counts(con))).fetchall()
    if len(rows) != 1:
        raise StoreUnavailable("Stale or incomplete registry, review outstanding actions")


def _check_external_history(con, directory):
    # A paired rollback can still disagree with independent console or desktop history.
    history = directory / "run_history.json"
    witnesses = set()
    if history.exists():
        for entry in json.loads(history.read_text(encoding="utf8")):
            if not entry.get("audit_sha256") and entry.get("status") != "PENDING_APPROVAL":
                continue
            witnesses.update(a.get("action_id") for a in entry.get("actions") or ())
            if entry.get("app_type") == "desktop":
                witnesses.add(entry.get("action_id"))
    # Desktop CLI and MCP can seal actions without going through the HTTP history.
    audit = directory / "audit_ledger.json"
    if audit.exists():
        for bundle in json.loads(audit.read_text(encoding="utf8")):
            if (bundle.get("tool_name") or "").startswith("desktop.auto."):
                witnesses.add((bundle.get("evidence_v2") or {}).get("action_id"))
    for action_id in witnesses:
        if action_id and not con.execute("SELECT 1 FROM operation_events WHERE action_id=?", (action_id,)).fetchone():
            raise StoreUnavailable("Registry predates history. Review action " + action_id)


def pending_bindings(db: Path):
    """Only a matching, unclaimed durable reservation makes a checkpoint actionable."""
    with transaction(db) as con:
        return {row["interrupt_id"]: dict(row) for row in con.execute("""
            SELECT o.*, EXISTS(SELECT 1 FROM operation_decisions d WHERE d.interrupt_id=o.interrupt_id)
                   AS decision_claimed
            FROM operations o WHERE state='PENDING_APPROVAL' AND interrupt_id<>''""")}


def _counts(con):
    return _json([con.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in
                  ("operations", "operation_events", "operation_permits", "operation_sources", "operation_decisions")])


@contextmanager
def transaction(db: Path, *, initialize=False):
    """Short local transaction shared with the legacy Web decision facade."""
    try:
        path = Path(db).absolute()
        marker = path.with_name(path.name + ".identity")
        if not path.parent.is_dir() or path.is_symlink():
            raise StoreUnavailable("No shared runtime directory")
        if initialize:
            with FileLock(str(path) + ".lock", timeout=5):
                if not marker.exists():
                    _initialize(path, marker)
        installation = marker.read_text(encoding="ascii")
        witness = path.with_name(path.name + ".progress.db")
        if witness.is_symlink():
            raise StoreUnavailable("Invalid progress file")
        if not witness.exists():
            witness.touch(exist_ok=True)
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=5)) as con, con:
            con.row_factory = sqlite3.Row
            con.execute("ATTACH DATABASE ? AS witness", (witness.as_uri() + "?mode=rw",))
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT installation FROM operation_version WHERE version=1").fetchone()
            if not row or not installation or row[0] != installation:
                raise StoreUnavailable("Unknown database identity")
            required = {"requests", "operations", "operation_events", "operation_sources",
                        "operation_permits", "operation_decisions", "fence_INSERT", "fence_UPDATE", "fence_DELETE"}
            if required.difference(r[0] for r in con.execute("SELECT name FROM sqlite_master")):
                raise StoreUnavailable("Incomplete operation database")
            _checkpoint(con, installation)
            if initialize:
                _check_external_history(con, path.parent)
            before = con.total_changes
            yield con
            if con.total_changes != before:
                revision = uuid4().hex
                _one(con.execute("UPDATE main.operation_progress SET revision=?", (revision,)))
                _one(con.execute("UPDATE witness.progress SET revision=?, counts=?", (revision, _counts(con))))
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError) as exc:
        raise StoreUnavailable("Shared operation store unavailable") from exc


def migrate(db: Path):
    """Run with legacy writers stopped. Reads original requests once per installation."""
    with transaction(db, initialize=True) as con:
        con.execute("SELECT * FROM operation_sources LIMIT 0")


_HISTORY = ("operation_events", "operation_sources", "operation_permits", "operation_decisions")


def _stored_key(con, k):
    """Use an existing Windows spelling in place, including orphan evidence from partial restores."""
    tenant, target, action, reference = json.loads(k)
    if target == "dolibarr-erp-sync" and action == "CREATE":
        # A historical alias previously routed via the generic Web submit path cannot
        # establish the actual ERP tenant. Do not allocate a second identity.
        alias = _json(("local", target, "SUBMIT", reference))
        ending = _json(("SUBMIT", reference))[1:]
        for table in ("operations", *_HISTORY):
            for (raw,) in con.execute(f"SELECT DISTINCT k FROM {table} WHERE substr(k,-?)=?",
                                      (len(ending), ending)):
                if _key(tuple(json.loads(raw))) == alias:
                    raise StoreUnavailable("Ambiguous legacy ERP submission")
    if tenant == "local" and action in {"SUBMIT", "VOID_OWNED"} and target == "legacy-expense-portal":
        matches = set()
        suffix = _json((action, reference))[1:]
        for table in ("operations", *_HISTORY):
            for (raw,) in con.execute(f"SELECT DISTINCT k FROM {table} WHERE substr(k,-?)=?",
                                      (len(suffix), suffix)):
                if _key(tuple(json.loads(raw))) == k:
                    matches.add(raw)
        if len(matches) > 1:
            raise StoreUnavailable("Ambiguous expense profile history")
        return next(iter(matches), k)
    if not target.startswith("desktop:") or not action.startswith("EXECUTE"):
        return k
    # Narrow to the same action and reference. SQLite NOCASE cannot match Unicode profile names.
    prefix = _json((tenant, "desktop"))[:-2]
    suffix = _json((action, reference))[1:]
    matches = set()
    for table in ("operations", *_HISTORY):
        for (raw,) in con.execute(f"""SELECT DISTINCT k FROM {table}
            WHERE k>=? AND k<? AND substr(k, -?)=?""", (prefix + ":", prefix + ";", len(suffix), suffix)):
            if _key(tuple(json.loads(raw))) == k:
                matches.add(raw)
    if len(matches) > 1:
        raise StoreUnavailable("Conflicting Windows profile history")
    return next(iter(matches), k)


@contextmanager
def _key_transaction(db, key, *, initialize=False):
    k = _key(key)
    with transaction(db, initialize=initialize) as con:
        yield con, _stored_key(con, k)


def _has_orphan(con, k):
    # A partial restore can leave any one of these as the last surviving fact.
    for table in _HISTORY:
        if con.execute(f"SELECT 1 FROM {table} WHERE k=?", (k,)).fetchone():
            return True
    tenant, _, action, reference = json.loads(k)
    if tenant == "local" and action == "SUBMIT":
        # Match the same Unicode strip semantics used by the original migration.
        for scope, raw_key in con.execute("SELECT profile,k FROM requests"):
            if raw_key.strip() != reference:
                continue
            kind, _, profile = scope.partition(":")
            if kind in ("write", "approval") and _key(web_key(profile, raw_key)) == k:
                return True
    return False


def _used(con, action):
    return any(con.execute(f"SELECT 1 FROM {table} WHERE action_id=?", (action,)).fetchone()
               for table in ("operation_events", "operation_permits", "operations"))


def _row(con, k):
    row = con.execute("SELECT * FROM operations WHERE k=?", (k,)).fetchone()
    if row is None:
        if _has_orphan(con, k):
            raise StoreUnavailable("Missing operation")
        return None
    result = json.loads(row["result"])
    if not isinstance(result, dict):
        raise StoreUnavailable("Malformed saved result")
    return {**row, "result": result}


def inspect_operation(db: Path, key: Key) -> dict | None:
    with _key_transaction(db, key) as (con, k):
        row = _row(con, k)
        if row and row["state"] == "PENDING_APPROVAL":
            row["decision_claimed"] = bool(con.execute(
                "SELECT 1 FROM operation_decisions WHERE interrupt_id=?", (row["interrupt_id"],)).fetchone())
        return row


def events(db: Path, key: Key) -> list[dict]:
    with _key_transaction(db, key) as (con, k):
        return [dict(r) for r in con.execute("SELECT * FROM operation_events WHERE k=? ORDER BY seq", (k,))]


def reserve(db: Path, key: Key, digest: str, *, root_run_id="", action_id="", legacy_digest="") -> str:
    """After policy, reserve one stable key. The digest excludes entry and run IDs."""
    if not digest.strip():
        raise ValueError("Empty business digest")
    with _key_transaction(db, key, initialize=True) as (con, k):
        row = _row(con, k)
        if not row:
            action = action_id or uuid4().hex
            if _used(con, action):
                raise RuntimeError("Action ID already used")
            _insert(con, k, digest, "RESERVED", root_run_id or action, action, legacy=legacy_digest)
            return "NEW"
        if row["digest"] != digest:
            return "CONFLICT"
        if (row["state"] == "RECHECK" and key[2] == "SUBMIT" and legacy_digest
                and row["legacy_digest"] == legacy_digest and not row["interrupt_id"]
                and action_id and not _used(con, action_id)):
            _one(con.execute("""UPDATE operations SET state='RESERVED',action_id=?,root_run_id=?
                               WHERE k=? AND state='RECHECK'""", (action_id, root_run_id or action_id, k)))
            _event(con, k, row["action_id"])
            return "NEW"
        return ("REPLAY" if row["state"] == "VERIFIED" and row["evidence_ref"].strip()
                and row["result"] else "HOLD")


def suspend(db: Path, key: Key, action_id: str, result: dict):
    """Bind the existing reservation to the checkpoint's original interrupt."""
    iid = result.get("interrupt_id", "")
    if not iid or result.get("status") != "PENDING_APPROVAL":
        raise ValueError("Missing pending interrupt")
    with _key_transaction(db, key) as (con, k):
        _one(con.execute("""UPDATE operations SET state='PENDING_APPROVAL',interrupt_id=?,result=?
            WHERE k=? AND action_id=? AND state='RESERVED' AND interrupt_id=''""", (iid, _json(result), k, action_id)))
        _event(con, k, iid)


def resume(db: Path, key: Key, digest: str, interrupt_id: str, root_run_id: str, action_id: str) -> bool:
    """After B1 verified the approval, atomically take the original pending row once."""
    if not interrupt_id or not action_id or not root_run_id:
        return False
    with _key_transaction(db, key) as (con, k):
        if _used(con, action_id):
            return False
        cursor = con.execute("""UPDATE operations SET state='RESERVED',action_id=?,result='{}'
            WHERE k=? AND state='PENDING_APPROVAL' AND digest=? AND interrupt_id=? AND root_run_id=?
            AND action_id<>?""", (action_id, k, digest, interrupt_id, root_run_id, action_id))
        if cursor.rowcount != 1:
            return False
        _event(con, k, interrupt_id)
        return True


def authorize(db: Path, key: Key, action_id: str, scope: str, expiry: float):
    """One action per permission. Scope is a digest of the current plan and policy."""
    with _key_transaction(db, key) as (con, k):
        if not scope.strip() or not math.isfinite(expiry) or expiry <= time.time():
            raise RuntimeError("Invalid or expired permission")
        _one(con.execute("""UPDATE operations SET state='AUTHORIZED'
            WHERE k=? AND action_id=? AND state='RESERVED'""", (k, action_id)))
        _one(con.execute("INSERT INTO operation_permits(action_id,k,scope,expiry) VALUES(?,?,?,?)",
                         (action_id, k, scope, expiry)))
        _event(con, k, scope)


def consume(db: Path, key: Key, action_id: str, scope: str):
    """Commit SENDING before the first possible mutation. Never hold a lock across it."""
    with _key_transaction(db, key) as (con, k):
        now = time.time()
        _one(con.execute("""UPDATE operation_permits SET consumed_at=? WHERE k=? AND action_id=?
            AND scope=? AND expiry>? AND consumed_at IS NULL AND revoked_at IS NULL""",
                         (now, k, action_id, scope, now)))
        _one(con.execute("""UPDATE operations SET state='SENDING'
            WHERE k=? AND action_id=? AND state='AUTHORIZED'""", (k, action_id)))
        _event(con, k, scope)


def revoke(db: Path, key: Key, action_id: str):
    """Only unconsumed permissions are revocable. This never releases the business key."""
    with _key_transaction(db, key) as (con, k):
        _one(con.execute("""UPDATE operation_permits SET revoked_at=? WHERE k=? AND action_id=?
            AND consumed_at IS NULL AND revoked_at IS NULL""", (time.time(), k, action_id)))
        _one(con.execute("""UPDATE operations SET state='REVOKED'
            WHERE k=? AND action_id=? AND state='AUTHORIZED'""", (k, action_id)))
        _event(con, k)


def renew(db: Path, key: Key, old_action_id: str, new_action_id: str, *, confirmed_unsent: bool):
    """Require explicit unsent evidence and a new action. Re-check policy before authorizing."""
    if confirmed_unsent is not True or not new_action_id or old_action_id == new_action_id:
        raise RuntimeError("Unsent confirmation required")
    with _key_transaction(db, key) as (con, k):
        if _used(con, new_action_id):
            raise RuntimeError("Action ID already used")
        _one(con.execute("""UPDATE operations SET action_id=?,state='RESERVED'
            WHERE k=? AND action_id=? AND state IN ('RESERVED','REVOKED')""",
                         (new_action_id, k, old_action_id)))
        _event(con, k, old_action_id)


def _proven(result: dict, action: str, evidence_ref: str = "") -> bool:
    # Mapped readbacks (e.g. a row reference) are provided only by trusted
    # verification code. Public business projections additionally require a seal.
    if not isinstance(result, dict) or not result:
        return False
    if action == "EXPORT":
        return (result == {"file_sha256": evidence_ref}
                and re.fullmatch("[a-f0-9]{64}", evidence_ref) is not None)
    if set(result) == {"row"}:
        return type(result["row"]) is int and result["row"] > 0 and action != "VOID_OWNED"
    if set(result) == {"original"}:
        return action == "VOID_OWNED" and isinstance(result["original"], str) and bool(result["original"].strip())
    if result.get("error") or result.get("verified") is False or action == "VOID_OWNED":
        return False
    if result.get("audit_status") != "SEALED" or not result.get("audit_sha256"):
        return False
    if result.get("status") == "COMPLETED":
        return result.get("business_state") == "COMPLETED" and result.get("evidence_level") == "DESKTOP_READBACK"
    return (result.get("status") in ("POSTED", "RECONCILED") and result.get("business_state") == "VERIFIED"
            and result.get("evidence_level") == "LEDGER")


def finish(db: Path, key: Key, action_id: str, result: dict, *, evidence_ref: str = ""):
    """Seal proven results only. A later readback may resolve an uncertain send."""
    verified = bool(evidence_ref.strip() and _proven(result, key[2].strip(), evidence_ref))
    state = "VERIFIED" if verified else "UNVERIFIED"
    if (key[1].startswith("desktop:") and key[2]=="EXECUTE" and result.get("approval_id")
            and result.get("status")=="FILLED_ONLY" and result.get("audit_status")=="SEALED"
            and result.get("evidence_level")=="DESKTOP_READBACK"
            and evidence_ref and result.get("audit_sha256")==evidence_ref):
        # An approved edit with a sealed, complete readback did not dispatch a save.
        # Hold this number against replay. Do not record it as a verified submission.
        state="HOLD"
    if (key[2] == "FILL" and key == intent.draft_identity(result.get("profile_id", ""), action_id)
            and result.get("status") == "FILLED_ONLY" and result.get("audit_status") == "SEALED"
            and evidence_ref and result.get("audit_sha256") == evidence_ref):
        # Complete field readback does not attest to a save.
        state = "FILLED_ONLY"
    with _key_transaction(db, key) as (con, k):
        if key[2] == "SUBMIT":
            old = _row(con, k)
            if old and old["state"] == "UNVERIFIED":
                if old["result"].get("status") == "REVIEW_REQUIRED":
                    raise RuntimeError("Web reconciliation conflict requires manual review")
                if (old["result"].get("status") == "UNVERIFIED" and result.get("status") == "REVIEW_REQUIRED"
                        and evidence_ref.strip()):
                    _one(con.execute("""UPDATE operations SET result=?,evidence_ref=?
                        WHERE k=? AND action_id=? AND state='UNVERIFIED'""",
                                     (_json(result), evidence_ref, k, action_id)))
                    _event(con, k, evidence_ref)
                    return
        _one(con.execute("""UPDATE operations SET state=?,result=?,evidence_ref=?
            WHERE k=? AND action_id=? AND (state='SENDING' OR (state='UNVERIFIED' AND ?))""",
                         (state, _json(result), evidence_ref, k, action_id, verified)))
        _event(con, k, evidence_ref)


def close_unsent(db: Path, key: Key, action_id: str, result: dict, *, interrupt_id=""):
    """Close a denied/failed attempt without granting a replacement permit."""
    with _key_transaction(db, key) as (con, k):
        row = _row(con, k)
        if not row or row["action_id"] != action_id:
            raise RuntimeError("Stale action")
        if row["state"] == "AUTHORIZED":
            _one(con.execute("""UPDATE operation_permits SET revoked_at=? WHERE k=? AND action_id=?
                AND consumed_at IS NULL AND revoked_at IS NULL""", (time.time(), k, action_id)))
        _one(con.execute("""UPDATE operations SET state='HOLD',result=?
            WHERE k=? AND action_id=? AND (state IN ('RESERVED','AUTHORIZED')
            OR (state='PENDING_APPROVAL' AND interrupt_id=?))""", (_json(result), k, action_id, interrupt_id)))
        _event(con, k, interrupt_id)


def claim_decision(db: Path, root: str, iid: str, order: tuple[str, str, str] | None,
                   *, reservation: Key | None = None) -> str:
    """Fence an interrupt before changing its checkpoint, including non-Web decisions."""
    with transaction(db, initialize=True) as con:
        k = ""
        if reservation:
            k = _stored_key(con, _key(reservation))
            row = _row(con, k)
            if (not row or row["state"] != "PENDING_APPROVAL" or row["interrupt_id"] != iid
                    or row["root_run_id"] != root):
                return "NOT_READY"
        if order:
            profile, ref, expected = order
            k = _stored_key(con, _key(web_key(profile, ref)))
            row = _row(con, k)
            if (not row or row["state"] != "PENDING_APPROVAL" or row["interrupt_id"] != iid
                    or row["legacy_digest"] != expected or row["root_run_id"] != root):
                return "NOT_READY"
        if con.execute("SELECT 1 FROM requests WHERE profile=? AND k=?", ("decision:" + root, iid)).fetchone():
            return "REVIEW"
        if con.execute("SELECT 1 FROM operation_decisions WHERE interrupt_id=?", (iid,)).fetchone():
            return "BUSY"
        _one(con.execute("INSERT INTO operation_decisions VALUES(?,?,?,'RUNNING')", (iid, root, k)))
        owner = psutil.Process()
        _one(con.execute("INSERT INTO operation_owners VALUES(?,?,?)", ("decision:" + iid, owner.pid, owner.create_time())))
        return "NEW"


def take_over_rejection(db: Path, root: str, iid: str, reason: str) -> bool:
    """An explicit pre-submit rejection may finish a dead decision. It can never approve or release."""
    with transaction(db) as con:
        action = "decision:" + iid
        pending = con.execute("""SELECT o.k FROM operation_decisions d JOIN operations o USING(k)
             WHERE d.interrupt_id=? AND d.root_run_id=? AND d.status='RUNNING'
             AND o.state='PENDING_APPROVAL' AND o.interrupt_id=d.interrupt_id
             AND o.root_run_id=d.root_run_id""", (iid, root)).fetchone()
        if not pending or not reason.strip() or _owner_state(con, action) != "EXITED":
            return False
        owner = psutil.Process()
        _one(con.execute("UPDATE operation_owners SET pid=?,started=? WHERE action_id=?",
                         (owner.pid, owner.create_time(), action)))
        _event(con, pending["k"], "REJECT_INTERRUPTED:" + iid)
        return True


def finish_decision(db: Path, root: str, iid: str, status: str):
    with transaction(db) as con:
        _one(con.execute("""UPDATE operation_decisions SET status=?
            WHERE root_run_id=? AND interrupt_id=? AND status='RUNNING'""", (status, root, iid)))


def approved(db: Path, key: Key, root: str, iid: str) -> bool:
    with _key_transaction(db, key) as (con, k):
        return bool(con.execute("""SELECT 1 FROM operation_decisions
            WHERE root_run_id=? AND interrupt_id=? AND k=? AND status='APPROVED'""", (root, iid, k)).fetchone())


class HandoverDenied(RuntimeError):
    """No conclusive pre-dispatch evidence or a still-live owner."""


def _owner_state(con, action):
    owner = con.execute("SELECT pid, started FROM operation_owners WHERE action_id=?", (action,)).fetchone()
    if not owner:
        return "UNKNOWN"
    try:
        return "ACTIVE" if psutil.Process(owner["pid"]).create_time() == owner["started"] else "EXITED"
    except psutil.NoSuchProcess:
        return "EXITED"
    except (psutil.Error, OSError):
        return "UNKNOWN"


def recovery(db: Path, action_id: str, *, reason: str | None = None):
    """Inspect an action. Only an exited pre-dispatch Web job may be armed for a new policy check."""
    with transaction(db) as con:
        row = con.execute("SELECT * FROM operations WHERE action_id=?", (action_id,)).fetchone()
        if not row:
            raise KeyError(action_id)
        k, phase = row["k"], row["state"]
        owner = _owner_state(con, action_id)
        permit = con.execute("SELECT * FROM operation_permits WHERE action_id=?", (action_id,)).fetchone()
        eligible = (owner == "EXITED" and json.loads(k)[2] == "SUBMIT" and not row["interrupt_id"]
                    and row["legacy_digest"] and not con.execute(
                        "SELECT 1 FROM operation_events WHERE k=? AND phase='SENDING'", (k,)).fetchone()
                    and ((phase == "RESERVED" and not permit) or
                         (phase == "AUTHORIZED" and permit and permit["k"] == k
                          and permit["consumed_at"] is None and permit["revoked_at"] is None)))
        if reason is not None:
            if not eligible or not reason.strip():
                raise HandoverDenied("Only confirmed unsent actions can be handed over")
            if permit:
                _one(con.execute("""UPDATE operation_permits SET revoked_at=?
                       WHERE action_id=? AND consumed_at IS NULL AND revoked_at IS NULL""", (time.time(), action_id)))
            _one(con.execute("UPDATE operations SET state='RECHECK' WHERE k=? AND state=?", (k, phase)))
            _event(con, k, reason.strip())
            phase = "RECHECK"
        step = {"SENDING": "READ_BACK", "UNVERIFIED": "READ_BACK", "VERIFIED": "REPLAY",
                "RECHECK": "RECHECK"}.get(phase, "CONFIRM_UNSENT" if eligible else "REVIEW_REQUIRED")
        return dict(action_id=action_id, root_run_id=row["root_run_id"], phase=phase, owner=owner,
                    next_action=step, evidence_ref=row["evidence_ref"])
