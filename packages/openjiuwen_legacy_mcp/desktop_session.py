"""Desktop writers share one OS lease and a durable local application binding."""
from __future__ import annotations

import asyncio
import hashlib
from contextlib import contextmanager
from contextvars import ContextVar
import json
from pathlib import Path
import re

from filelock import FileLock, Timeout

from . import desktop_identity, desktop_review, intent, operation_store
from .desktop_target import WindowRefused


_workflow = ContextVar("desktop_workflow_lease", default=None)
_TRANSITIONS = {"NAVIGATED", "WINDOW_OPENED", "BACKFILLED", "AWAITING_CONFIRMATION"}


@contextmanager
def exclusive(directory: Path, *, workflow=False, step=False):
    """Do not block the event loop. Only an actual step in this task may share a workflow lease."""
    owner = directory.resolve(), asyncio.current_task()
    if step and _workflow.get() == owner:
        yield
        return
    lock = FileLock(str(owner[0] / "desktop-interaction.lock"))
    try:
        lock.acquire(timeout=0)
    except Timeout as exc:
        raise WindowRefused("WINDOW_BLOCKED", "桌面会话正由另一任务使用，未开始识别或编辑。") from exc
    try:
        token = _workflow.set(owner if workflow else None)
        try:
            yield
        finally:
            _workflow.reset(token)
    finally:
        lock.release()


def registered_profile(directory, requested):
    """Read persisted declarations directly. Never treat an auto-discovery result as registration."""
    if not requested or Path(requested).name != requested:
        return None
    builtins = Path(__file__).resolve().parents[1] / "twin_sandbox" / "profiles" / "desktop"
    for folder in (directory, builtins):
        declaration = desktop_identity.read_profile(folder, requested)
        if declaration:
            return declaration
    return None


def application(backend, pid, title, declaration):
    identify = getattr(backend, "_get_process_name", None)
    if identify is None:
        # An injected non-Windows adapter is itself a trusted local target. Pin the first
        # application name across processes. Never use a window title, HWND or PID as its key.
        return "adapter:" + type(backend).__module__ + "." + type(backend).__qualname__
    executable = identify(pid).casefold() if pid else ""
    from .desktop_flow import registered_root
    title = registered_root(backend, pid, title, declaration)
    if (not executable or not declaration or declaration.executable_name.casefold() != executable
            or not re.search(declaration.window_title_regex, title)):
        raise WindowRefused("REVIEW_REQUIRED", "桌面程序、窗口与已登记的应用配置不一致，请核对后再执行。")
    return "program:" + executable


def _legacy_edits(ledger, target):
    """Identify pre-split edits from both the sealed bundle and console history, without rewriting either."""
    if ledger is None:
        return {}
    try:
        from .storage_utils import locked_read_text
        entries = json.loads(locked_read_text(ledger.ledger_path.parent / "run_history.json", "[]"))
        edits = {r["action_id"]: r for r in entries if (
            r.get("app_type")=="desktop" and "desktop:"+r["profile_id"].casefold()==target
            and r.get("status")=="UNVERIFIED" and r.get("goal")=="" and r.get("save_attempted") is False
            and r.get("dry_run_dialog_cancel") is False and r.get("button_clicked")==""
            and r.get("menu_command_executed")=="" and not r.get("review_action_id")
            and r.get("readback_verified") and all(v is True for v in r["readback_verified"].values())
            and any(e.get("step")=="route" and e.get("review")=="fields" and e.get("write")=="Windows"
                    for e in r.get("step_timeline",[])))}
        if not edits or not ledger.verify_audit_chain():
            return {}
        proven = {}
        for bundle in ledger.list_bundles():
            facts = bundle.evidence_v2 or {}
            action = facts.get("action_id")
            record = edits.get(action)
            if (record and bundle.run_id==record["run_id"] and bundle.outcome=="UNVERIFIED"
                    and bundle.tool_name=="desktop.auto."+record["profile_id"]
                    and bundle.bundle_sha256 and bundle.bundle_sha256==record["audit_sha256"]
                    and facts.get("reason")=="已尝试填写字段，未点击按钮或菜单，保存结果未核实。"
                    and facts.get("evidence_refs")=={"business_id":record["business_id"]}):
                proven[action]=(record["business_id"],bundle.run_id,bundle.bundle_sha256)
        return proven
    except (AttributeError,ValueError,TypeError,KeyError,OSError,RuntimeError):
        return {}


def _frozen(rows, key, root, *, candidate=None, prior_edits=None):
    """Keep uncertain submissions frozen. A positively identified historical edit is not a send."""
    transitions = {}
    for existing, row in rows:
        if existing == key or existing[:2] != key[:2]:
            continue
        if row["state"] not in {"UNVERIFIED", "SENDING", "AUTHORIZED", "RESERVED"}:
            continue
        if (existing[2]=="OPEN_FORM" and key[2]=="EXECUTE" and row["state"]=="UNVERIFIED"
                and candidate and not candidate.get("input_only") and candidate.get("fields")):
            # The command was restricted to opening an empty form. An independent
            # blank editor and stable register can now admit a fill, not another New.
            continue
        result = json.loads(row["result"])
        status = result.get("status")
        if (prior_edits and existing[2]=="EXECUTE" and existing[3]!=key[3]
                and row["state"]==status=="UNVERIFIED" and result.get("audit_status")=="SEALED"
                and result.get("action_id")==row["action_id"]
                and result.get("audit_sha256")==row["evidence_ref"]
                and prior_edits.get(row["action_id"])==(existing[3],row["root_run_id"],row["evidence_ref"])):
            continue
        if status in _TRANSITIONS and row["state"] == "UNVERIFIED":
            transitions[row["action_id"]] = row
            continue
        return row
    # Each ordered transition must have an observed successor under the original root.
    for action, row in transitions.items():
        successor = "EXECUTE_AFTER_" + action
        if any(k[2] == successor and r["root_run_id"] == row["root_run_id"]
               and r["state"] in {"VERIFIED", "UNVERIFIED"} for k, r in rows):
            continue
        if key[2] == successor and root == row["root_run_id"]:
            continue
        return row
    return None


def require_generic_access(directory, application_id, executable=None):
    """A locally reviewed fill-only program cannot be run via a profile alias."""
    rules = directory / "desktop_fill_trust"
    if not rules.exists():
        return
    try:
        if not rules.is_dir() or rules.is_symlink():
            raise ValueError()
        image = None
        if executable is not None:
            with Path(executable).open("rb") as handle:
                image = hashlib.file_digest(handle,"sha256").hexdigest()
        for item in rules.iterdir():
            if item.suffix.lower() != ".json":
                continue
            if item.is_symlink():
                raise ValueError()
            approved = json.loads(item.read_text("utf8"))["executable"]
            if not isinstance(approved, str) or not Path(approved).name:
                raise ValueError()
            if application_id == "program:" + Path(approved).name.casefold() or item.stem.casefold() == image:
                raise WindowRefused("REVIEW_REQUIRED","目标程序仅允许单笔填报和人工核对，不能执行通用写入。")
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise WindowRefused("REVIEW_REQUIRED","无法核实桌面仅填范围，已停止写入。") from exc


def bind(db, key, application_id, root, *, fill_only=False, candidate=None, preview=False, new_form=False,
         ledger=None):
    """Pin one canonical profile per program and account. Keep UI work outside this transaction."""
    if not fill_only:
        require_generic_access(db.parent, application_id)
    account, target = key[:2]
    if preview:
        # Availability of the submit key is checked at actual dispatch, not during a dry run.
        return
    owner = intent.digest([account, application_id])
    edits = _legacy_edits(ledger,target)
    with operation_store.transaction(db, initialize=True) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS desktop_targets (
            owner TEXT PRIMARY KEY, target TEXT NOT NULL UNIQUE)""")
        bindings = dict(con.execute("SELECT owner,target FROM desktop_targets"))
        if (bindings.get(owner, target) != target
                or (owner not in bindings and target in bindings.values())):
            raise WindowRefused("REVIEW_REQUIRED", "应用别名与已登记目标不一致，请核对账套和程序。")
        rows = [(intent.identity(*json.loads(row["k"])), row) for row in con.execute(
            """SELECT k,state,root_run_id,action_id,result,evidence_ref FROM operations
               WHERE k LIKE '["local","desktop:%'""")]
        if any(k[1] not in bindings.values() for k, _ in rows):
            raise WindowRefused("REVIEW_REQUIRED", "存在尚未绑定应用的旧桌面登记，请先人工核对。")
        for existing,row in rows:
            if existing[:2]!=key[:2] or row["state"] not in {"AWAITING_SAVE","FILLED_ONLY"}:
                continue
            pending=json.loads(row["result"])
            if new_form and key[2]=="OPEN_FORM" and not pending.get("save_attempted"):
                continue
            if row["state"]=="FILLED_ONLY":
                if (existing==key or pending.get("status")!="FILLED_ONLY" or not pending.get("form_key")
                        or not candidate or not candidate.get("form_key") or pending["form_key"]==candidate["form_key"]):
                    raise WindowRefused("REVIEW_REQUIRED","请先人工核对已填写的原单。新单须使用不同的内容、单号和空白表单。")
                continue
            if existing==key or not candidate or not desktop_review.may_fill_next(pending,candidate):
                exc=WindowRefused("REVIEW_REQUIRED","存在待确认的仅填记录。请打开原动作重新查账，勿重复填写。")
                exc.review_action_id=row["action_id"]
                exc.save_attempted=bool(pending.get("save_attempted"))
                raise exc
        if prior := _frozen(rows, key, root, candidate=candidate,prior_edits=edits):
            raise WindowRefused("REVIEW_REQUIRED",
                                f"桌面目标已暂停，请人工核对原动作 {prior['action_id']}（{prior['state']}）。")
        if owner not in bindings:
            con.execute("INSERT INTO desktop_targets(owner,target) VALUES(?,?)", (owner, target))
