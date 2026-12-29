"""Role-local, bounded observations. Never store prompts, field values or authorizations."""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
import re
import time

from filelock import FileLock

from packages.openjiuwen_legacy_mcp.storage_utils import atomic_write_text
from .desktop_briefs import ROLES, SHARED_BOOKS

MAX_ROWS = 24
MAX_AGE = 30 * 86400
FEEDBACK = frozenset({"not_used","unconfirmed","consistent","contradicted","recovered"})
CASES = frozenset({"normal","choices","window","conditional","binding","model","approval",
                   "unverified","readback","transition","conflict","ledger"})
RESULTS = frozenset({"preview","approval","blocked","handoff","readback","receipt","ledger",
                     "unverified","model_error"})
MODES = frozenset({"fill","receipt","ledger","action"})
_ADDRESS = re.compile(r"[0-9a-f]{64}")
_MAX_SIZE = 32768


def scope_key(profile, connection, page: str = "", *, binding: str = "") -> str:
    """Names are used locally to separate forms but never written to the memory files."""
    config = getattr(connection,"config",None)
    parts_binding = str(binding or getattr(profile,"window_binding","") or "").split(".")
    # Do not key long-term memory on the per-process or per-window pin.
    identity = parts_binding[3] if len(parts_binding)>=4 else getattr(profile,"window_title_regex","")
    parts = [profile.profile_id, profile.executable_name, identity, page,
             getattr(config,"account",""), getattr(config,"image_key",""),
             [(c.control_type, c.control_name, c.action) for c in profile.controls]]
    return hashlib.sha256(json.dumps(parts,ensure_ascii=False).encode("utf8")).hexdigest()


def outcome(evidence: dict) -> str:
    status = evidence.get("status")
    if status in {"APPROVAL_REQUIRED","PENDING_APPROVAL"}:
        return "approval"
    if status == "DRY_RUN" and not evidence.get("attempted"):
        return "preview"
    if status == "SAVED" and evidence.get("ledger_verified") is True:
        return "ledger"
    if status == "COMPLETED" and evidence.get("receipt_verified") is True:
        return "receipt"
    if status in {"WINDOW_OPENED","BACKFILLED","NAVIGATED"}:
        return "handoff"
    if status == "FILLED_ONLY" and evidence.get("fields_checked") and evidence.get("matched")==evidence["fields_checked"]:
        return "readback"
    if status in {"REVIEW_REQUIRED","AWAITING_SAVE","UNVERIFIED","AWAITING_CONFIRMATION","SENDING"} or evidence.get("attempted"):
        return "unverified"
    return "blocked"


def _child(parent: Path, name: str) -> Path:
    target = parent / name
    if target.resolve()!=target or target.is_symlink():
        raise ValueError("invalid memory location")
    if target.exists() and not target.is_dir():
        raise ValueError("invalid memory folder")
    target.mkdir(exist_ok=True)
    return target


def _file(parent: Path, name: str) -> Path:
    path = parent / name
    if path.resolve()!=path or path.is_symlink() or (path.exists() and
            (not path.is_file() or path.stat().st_nlink!=1)):
        raise ValueError("invalid memory file")
    return path


def _render(heading: str, value: object) -> str:
    block = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    return f"# {heading}\n\n仅用于选择复查方法，不构成写入或审批许可。\n\n~~~json\n{block}\n~~~\n"


def _read(path: Path, role: str, now: int) -> list:
    from .desktop_tools import GRANTS
    if not path.exists():
        return []
    with path.open("rb") as stream:
        data=stream.read(_MAX_SIZE+1)
    if len(data)>_MAX_SIZE:
        raise ValueError("oversized memory")
    text=data.decode("utf-8-sig").replace("\r\n","\n")
    marker="\n~~~json\n"
    if text.count(marker)!=1 or not text.endswith("\n~~~\n"):
        raise ValueError("invalid memory format")
    rows=json.loads(text.split(marker,1)[1][:-5])
    if type(rows) is not list or len(rows)>MAX_ROWS:
        raise ValueError("invalid memory records")
    actions = (*ROLES[role].actions,"no_decision") if role in ROLES else ("summary",)
    for row in rows:
        if type(row) is dict:
            row.setdefault("evaluation","not_used")
            row.setdefault("source", "")
        if (type(row) is not dict or set(row)!={"at","id","case","mode","action","result","retried","checks","decisions","preflight","evaluation","source"}
                or row["evaluation"] not in FEEDBACK or not isinstance(row["source"],str)
                or (row["source"] and not _ADDRESS.fullmatch(row["source"]))
                or type(row["preflight"]) is not bool or type(row["decisions"]) is not list
                or len(row["decisions"])>8 or not all(v in actions for v in row["decisions"])
                or type(row["checks"]) is not list or len(row["checks"])>8
                or not all(k in GRANTS.get(role,()) for k in row["checks"])
                or type(row["at"]) is not int or not 0<=row["at"]<=now+60
                or not isinstance(row["id"],str) or not _ADDRESS.fullmatch(row["id"])
                or row["mode"] not in MODES or row["case"] not in CASES
                or row["action"] not in actions or row["result"] not in RESULTS
                or type(row["retried"]) is not bool):
            raise ValueError("invalid memory fields")
    return [row for row in rows if row["at"]>=now-MAX_AGE]


def _hints(rows: list) -> list:
    # The digest stays local. Expose only a task-local reference and structured categories.
    hints=[]
    for row in rows:
        hint={k:row[k] for k in ("case","mode","action","result","retried","checks","decisions","preflight","evaluation")}
        related=[later["evaluation"] for later in rows if later["source"]==row["id"]]
        hint.update(_local_ref=row["id"],support=related.count("consistent")+related.count("recovered"),
                    conflicts=related.count("contradicted"))
        hints.append(hint)
    return hints


class Memory:
    def __init__(self, runtime: Path, key: str, run_id: str):
        if not _ADDRESS.fullmatch(key) or not run_id:
            raise ValueError("missing memory scope")
        self.root = Path(runtime).resolve(strict=True)
        self.scope = key
        self.unavailable: set[str] = set()
        self.ref = hashlib.sha256(run_id.encode("utf8")).hexdigest()

    def _base(self) -> Path:
        return _child(_child(self.root,"agents"),self.scope)

    def snapshot(self) -> tuple[dict,dict]:
        base=self._base()
        by_role={}
        now=int(time.time())
        with FileLock(str(_file(base,".memory.lock")),timeout=1):
            for role in ROLES:
                try:
                    file=_file(_child(base,role),"MEMORY.md")
                    by_role[role] = _hints(_read(file,role,now))
                except (OSError,ValueError,TypeError,RecursionError,RuntimeError):
                    self.unavailable.add(role)
                    by_role[role]=[]
            try:
                recent=_read(_file(_child(base,"shared"),"KNOWLEDGE.md"),"shared",now)
            except (OSError,ValueError,TypeError,RecursionError,RuntimeError):
                self.unavailable.add("shared")
                recent=[]
        return by_role,dict(Counter(r["result"] for r in recent))

    def save(self, *, mode: str, case: str, result: str, decisions: dict, retries: set,
             snapshot: dict, cases: dict, checks: dict, trace: dict, feedback=None) -> None:
        from .desktop_tools import GRANTS
        if mode not in MODES or result not in RESULTS or case not in CASES:
            raise ValueError("invalid learning evidence")
        base=self._base()
        now=int(time.time())
        with FileLock(str(_file(base,".memory.lock")),timeout=1):
            shared=None if "shared" in self.unavailable else _child(base,"shared")
            pending=[]
            for role in (*ROLES,"shared"):
                if role=="shared":
                    if shared is None:
                        continue
                    path=_file(shared,"KNOWLEDGE.md")
                    action="summary"
                    title="共享知识 · 最近任务结果"
                else:
                    if role not in decisions or role in self.unavailable:
                        continue
                    action=decisions[role]
                    if action not in (*ROLES[role].actions,"no_decision"):
                        raise ValueError("invalid decision")
                    path=_file(_child(base,role),"MEMORY.md")
                    title=ROLES[role].name+" · 近期经验"
                rows=_read(path,role,now)
                if not any(r["id"]==self.ref for r in rows):
                    category=cases.get(role,case)
                    if category not in CASES:
                        raise ValueError("invalid learning category")
                    tools=[k for k in GRANTS.get(role,()) if k in checks.get(role,())]
                    actions = [a for a in trace.get(role,()) if role in ROLES and a in ROLES[role].actions]
                    source,evaluation=(feedback or {}).get(role,("","not_used"))
                    if evaluation not in FEEDBACK or (source and not _ADDRESS.fullmatch(source)):
                        raise ValueError("invalid memory assessment")
                    rows.append(dict(at=now,id=self.ref,mode=mode,case=category,action=action,checks=tools,
                                     source=source,evaluation=evaluation,
                                     decisions=actions[-8:],preflight=snapshot["TASK"]["preflight"] is True,
                                     result="model_error" if action=="no_decision" else result,retried=role in retries))
                    pending.append((path,_render(title,rows[-MAX_ROWS:])))
            if shared is not None:
                for name in ("TASK","SOFTWARE","EVENTS"):
                    pending.append((_file(shared,name+".md"),_render(SHARED_BOOKS[name],snapshot[name])))
            for path,text in pending:
                atomic_write_text(path,text)
