"""An opt-in, read-only practice session. Trust is injected by the local launcher only."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from secrets import compare_digest, token_hex
from threading import RLock, Timer
from time import monotonic as _now
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from filelock import FileLock
from pydantic import Field

from apps.ops_console.backend import api
from . import plans
from packages.openjiuwen_legacy_mcp import desktop_session, intent
from packages.swarm_agents import plan_rules

router = APIRouter(prefix="/api/plans/demo", tags=["demonstrations"],
                   dependencies=[Depends(api.require_console_auth), Depends(plans._unique_json)])


class Start(plans.Strict):
    mode: Literal["step","continuous"]
    consent: bool


class Read(plans.Strict):
    token: str = Field(pattern=r"^[0-9a-f]{64}$")


Action = Literal["","shipment_no","recipient","city","ship_open","carrier","tracking_no","ship_apply"]


class Command(Read):
    revision: int | None = Field(default=None, ge=1)
    op: Literal["arm","confirm","pause","resume","finish","discard","split","merge","undo"]
    action: Action = ""
    index: int = Field(ge=0, le=31, default=0)


class Draft(Read):
    revision: int = Field(ge=1)
    reviewed: bool
    declare_save: bool
    wait_s: int = Field(ge=0,le=30)


class Step(plans.Strict):
    action: Literal["fill","ship_open","ship_apply"]
    fields: list[Literal["shipment_no","recipient","city","carrier","tracking_no"]]
    window: Literal["current","child"]
    confirmed: bool


class State(plans.Strict):
    mode: Literal["step","continuous"]
    state: Literal["ready","armed","recording","confirm","paused","review","blocked","discarded"]
    reason: Literal["","focus","paused","timeout","gap","target","unsafe","incomplete"]
    expected: Action
    steps: list[Step]
    revision: int
    can_undo: bool
    can_resume: bool


@dataclass
class Session:
    token: str
    digest: str
    observer: object
    lease: FileLock
    expires: float
    last_seen: float


_guard = RLock()
_active: Session | None = None
_practice = None
_root = None


def _recorder(practice, mode):
    from packages.openjiuwen_legacy_mcp.desktop_demonstration import Recorder
    return Recorder(practice, mode=mode, timeout_s=300)


def _binding(practice):
    if not practice or api.RUNTIME_DIR.resolve()!=_root or api._is_public_demo_mode():
        return ""
    p=desktop_session.registered_profile(api.get_desktop_profiles_dir(),practice.target)
    if ("shipping" not in plans._templates(p) or p.profile_id!=practice.target
            or p.window_title_regex!=practice.pattern):
        return ""
    return intent.digest(p.model_dump(mode="json"))


def _stop():
    global _active
    old,_active=_active,None
    if old:
        try:
            old.observer.close()
        finally:
            old.lease.release()


def install(root,practice):
    """No file, profile, environment variable or HTTP request can enable recording."""
    global _practice, _root
    with _guard:
        _stop()
        _practice, _root = practice, root.resolve()


def uninstall():
    install(api.RUNTIME_DIR,None)


def _expired(active):
    return _now()>=min(active.expires,active.last_seen+30)


def _watch(active):
    # Expire even if the tab is killed. A timer cannot release another session.
    with _guard:
        if active is not _active:
            return
        if _expired(active):
            _stop()
            return
        t=Timer(1,_watch,args=(active,))
        t.daemon=True
        t.start()


def _refuse(code="DEMO_UNAVAILABLE", status=409):
    raise HTTPException(status,detail=dict(error_code=code,
        message="录制条件不符或步骤已变化，请核对当前练习窗口和录制状态。",
        en="Recording unavailable or changed. Check the practice window and session."))


@contextmanager
def _safe():
    # Do not forward driver messages, native titles or input values to logs/HTTP.
    with _guard:
        try:
            if _active and _expired(_active):
                _stop()
            yield
        except HTTPException:
            raise
        except Exception as error:
            if getattr(error,"code",None) in ("stale","state","input","review"):
                _refuse("DEMO_STALE")
            _stop()
            _refuse()


def _get(body):
    active=_active
    if not active or not compare_digest(active.token,body.token):
        _refuse()
    if _binding(_practice)!=active.digest:
        _stop()
        _refuse()
    active.last_seen=_now()
    if hasattr(body,"revision") and getattr(body,"op","")!="discard":
        if body.revision!=active.observer.status()["revision"]:
            _refuse("DEMO_STALE")
    return active


def _view(active, state):
    return dict(token=active.token,**State.model_validate(state).model_dump())


@router.get("")
def capability():
    with _safe():
        enabled=bool(_binding(_practice))
        return dict(available=enabled,target=_practice.target if enabled else "")


@router.post("/start")
def start(body: Start):
    global _active
    with _safe():
        if not body.consent:
            _refuse("DEMO_CONSENT",422)
        digest=_binding(_practice)
        if _active or not digest:
            _refuse()
        lease=FileLock(str(_root/"desktop-interaction.lock"),thread_local=False)
        lease.acquire(timeout=0)
        try:
            now=_now()
            _active=Session(token_hex(32),digest,_recorder(_practice,body.mode),lease,now+300,now)
        except BaseException:
            lease.release()
            raise
        _watch(_active)
        return _view(_active,_active.observer.status())


@router.post("/status")
def status(body: Read):
    with _safe():
        active=_get(body)
        return _view(active,active.observer.status())


@router.post("/command")
def command(body: Command):
    with _safe():
        active=_get(body)
        if body.op=="discard":
            state=active.observer.status()
            _stop()
            return _view(active,dict(state,state="discarded",steps=[],expected="",can_resume=False,can_undo=False))
        return _view(active,active.observer.command(body.op,action=body.action,index=body.index,revision=body.revision))


@router.post("/draft")
def draft(body: Draft):
    with _safe():
        if not body.reviewed or not body.declare_save:
            _refuse("DEMO_REVIEW",422)
        active=_get(body)
        flow=active.observer.flow(reviewed=True,declare_save=True,revision=body.revision,wait_s=body.wait_s)
        result=plan_rules.validate(flow)
        if flow.target or flow.template!="shipping" or [i["code"] for i in result["issues"]]!=["target_required"]:
            _stop()
            _refuse()
        _stop()
        return dict(flow=flow.model_dump(),**result)
