"""Short-lived evidence for separately requested steps of a reviewed desktop form.

Only an observed non-saving transition can issue evidence. The following request
still needs its own full policy evaluation, durable claim and single-use permit.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import date
import hashlib
import logging
from pathlib import Path
import re
import time
from uuid import uuid4

import psutil

from . import desktop_outcome, desktop_tabs, intent
from .control_snapshot import CONTRACT_IDLE, CONTRACT_EDITING, _REVIEWED_BUILD
from .desktop_adapter import Win32DesktopBackend, _DESKTOP_INPUT_CLASSES, _native_field_label, control_kind
from .desktop_target import WindowLease, WindowRefused

_log = logging.getLogger(__name__)
_SESSION = uuid4().hex  # Never restore an automatic continuation after a server restart.
_PAGES = {"basic":"基本信息", "delivery":"交付", "settlement":"结算"}
_FIELDS = {
    "basic": ("合同编号", "客户名称", "联系人", "交付方式"),
    "delivery": ("联系人", "交付日期", "交付地址"),
    "settlement": ("联系人", "结算方式", "合同金额"),
    "shipment": ("发运单号", "收货人", "收货地", "承运商", "运单号"),
    "carrier": ("承运商", "运单号"),
}
_COMMANDS = {
    "basic": ("下一页", "902"), "delivery": ("下一页", "902"), "settlement": ("保存", "900"),
    "open": ("登记承运商", "901"), "carrier": ("应用承运商", "900"), "shipment": ("保存发运单", "900"),
}
_EDGES = {"basic": ("NAVIGATED","delivery"), "delivery": ("NAVIGATED","settlement"),
          "open": ("WINDOW_OPENED","carrier"), "carrier": ("BACKFILLED","shipment")}
_NOTICES = {"basic":CONTRACT_IDLE, "delivery":CONTRACT_EDITING, "settlement":CONTRACT_EDITING,
            "open":"等待录入", "carrier":"等待录入", "shipment":"承运信息已带回，等待保存"}


def _require(condition):
    if not condition:
        raise WindowRefused("REVIEW_REQUIRED", "无法核实原转场、窗口或单据，请只读核对原动作。")


@dataclass(frozen=True)
class View:
    kind: str
    identity: str
    owner: str
    shape: str
    fields: dict
    previous: dict
    parent_fields: dict
    action: str
    parent_shape: str
    notice: str
    parent_notice: str

    def ready(self):
        return (self.notice == _NOTICES[self.kind]
                and self.parent_notice == (_NOTICES["open"] if self.kind == "carrier" else "")
                and (self.kind == "shipment" or not any(self.fields.values())))

    def digest(self, key, policy):
        return intent.digest([_SESSION,key,policy,asdict(self)])

    def accepts(self, key, goal, params):
        if (not self.ready() or goal != _COMMANDS[self.kind][0] or not params
                or not all(isinstance(v,str) and v.strip() and v == v.strip() and "\0" not in v
                           for v in params.values())):
            return False
        if self.kind in ("open","shipment"):
            head = _FIELDS["shipment"][:3]
            return (params.keys() == set(head) and params["发运单号"] == key[3]
                    and (self.kind == "open" or all(self.fields[k] == params[k] for k in head)))
        if self.kind == "carrier":
            return (self.parent_fields.get("发运单号") == key[3]
                    and params.keys() == set(_FIELDS["carrier"]))
        if self.kind == "basic":
            return params.keys() == set(_FIELDS["basic"]) and params["合同编号"] == key[3]
        first = self.previous.get("基本信息", {})
        if first.get("合同编号") != key[3]:
            return False
        required = set(_FIELDS[self.kind])
        if self.kind == "delivery" and first.get("交付方式") == "客户自提":
            required.remove("交付地址")
        return params.keys() == required

    def proves(self, target, params):
        if not self.ready() or not target.ready():
            return False
        if _EDGES.get(self.kind, ("",""))[1] != target.kind:
            return False
        if self.kind == "carrier":
            return (self.owner == target.identity and self.parent_shape == target.shape
                    and target.fields == self.parent_fields | params)
        if any(target.fields.values()):
            return False
        if self.kind == "open":
            return (self.identity == target.owner and self.shape == target.parent_shape
                    and target.parent_fields == self.fields | params)
        if self.kind == "delivery":
            try:
                date.fromisoformat(params["交付日期"])
            except (KeyError, ValueError):
                return False
        return (self.identity == target.identity
                and target.previous == self.previous | {_PAGES[self.kind]: self.fields | params})


def _identity(window, instance):
    return intent.digest([instance, asdict(window)])


def _panel(backend, hwnd, kind):
    """Read actual native fields, never inferred text, coordinates or an OCR result."""
    nodes = backend.inspect_controls(hwnd)
    names = _FIELDS["shipment" if kind == "open" else kind]
    fields = {}
    shape = []
    notices = []
    for node in nodes:
        row = asdict(node)
        if control_kind(node.class_name) in _DESKTOP_INPUT_CLASSES:
            i = len(fields)
            _require(i < len(names) and node.native_id == str(1000+i) and node.visible)
            name = names[i]
            _require(_native_field_label(node,nodes) == name)
            expected_kind = "combobox" if name in {"交付方式","结算方式"} else "edit"
            _require(node.class_name.casefold() == expected_kind)
            _require(node.read_only == (kind in {"open","shipment"} and i >= 3))
            _require(node.enabled or (kind=="delivery" and name=="交付地址"))
            fields[name] = row.pop("text")
        elif node.native_id == "950" and node.class_name.casefold()=="static":
            # Keep the notice separate from stable structure. It is part of
            # the signed snapshot, including the owner's notice during editing.
            notices.append(row.pop("text"))
        shape.append(row)
    _require(fields.keys() == set(names) and len(notices) == 1)
    return nodes, fields, intent.digest([backend._window_rect(hwnd),shape]), notices[0]


def observe(backend, hwnd, kind):
    window = desktop_outcome._window(hwnd, backend)
    _require(window and window.enabled and backend.window_usable(hwnd))
    process = psutil.Process(window.pid)
    path = Path(process.exe()).resolve(strict=True)
    _require(path.name.casefold() == "formlabpro.exe")
    with path.open("rb") as source:
        _require(hashlib.file_digest(source,"sha256").hexdigest() == _REVIEWED_BUILD)
    instance = (str(path),process.create_time())
    nodes, fields, shape, notice = _panel(backend, hwnd, kind)
    goal, native_id = _COMMANDS[kind]
    actions = [n for n in nodes if n.class_name.casefold()=="button" and n.text==goal]
    _require(len(actions)==1 and actions[0].native_id==native_id and actions[0].enabled
             and actions[0].visible and actions[0].win_style & 15 == 11)
    previous, parent_fields, owner, parent_shape, parent_notice = {}, {}, "", "", ""
    if kind in _PAGES:
        snapshot = desktop_tabs.read_pages(backend,hwnd)
        _require(snapshot is not None)
        selected, pages, count = snapshot
        _require(count == 3 and selected == _PAGES[kind] and pages.get(selected)==fields)
        previous = {k:v for k,v in pages.items() if k!=selected}
        prior = list(_PAGES)[:list(_PAGES).index(kind)]
        _require(previous.keys()=={_PAGES[k] for k in prior}
                 and all(previous[_PAGES[k]].keys()==set(_FIELDS[k]) for k in prior))
        if kind=="delivery":
            address = next(n for n in nodes if n.native_id=="1002")
            _require(address.enabled == (previous["基本信息"]["交付方式"]=="送货上门"))
    elif kind=="carrier":
        parent = desktop_outcome._window(window.owner,backend) if window.owner else None
        _require(parent and parent.pid==window.pid and parent.enabled and
                 desktop_outcome._owned(parent,backend)=={window})
        owner = _identity(parent,instance)
        _,parent_fields,parent_shape,parent_notice = _panel(backend, parent.hwnd, "open")
    elif kind=="shipment":
        _require(not desktop_outcome._owned(window,backend))
    _require(window == desktop_outcome._window(hwnd,backend))
    return View(kind,_identity(window,instance),owner,shape,fields,previous,parent_fields,
                actions[0].control_id,parent_shape,notice,parent_notice)


def policy_stamp(profile, threshold):
    # Each page is freshly discovered. Its native identities are in View.
    # Policy, application, and account cannot change across discoveries.
    return intent.digest([profile.profile_id, profile.executable_name.casefold(), threshold,
                          profile.high_risk_actions,profile.high_risk_threshold_field,
                          profile.high_risk_threshold_value,profile.require_approval_for_high_risk])


@dataclass(frozen=True)
class Transfer:
    source: View
    key: tuple
    policy: str
    predecessor: dict | None

    def check(self, backend, hwnd, expected_fields):
        if self.predecessor:
            _require(time.monotonic() < self.predecessor["expires"])
        live = observe(backend,hwnd,self.source.kind)
        # Form.matches covers every issued edit. Keep the owner, prior pages,
        # application instance, layout and action fixed throughout this step.
        # Form.matches has already checked the specific delivery-mode edit
        # that allows the first page's idle → editing notice.
        previous = self.source
        if previous.kind == "basic" and live.notice == CONTRACT_EDITING:
            previous = replace(previous,notice=live.notice)
        _require(live == replace(previous,fields=expected_fields))

    def issue(self, backend, status, details, params, execution):
        edge = _EDGES.get(self.source.kind)
        if not edge or status != edge[0]:
            return None
        try:
            target = details.get("_destination")
            _require(target is not None)
            destination = WindowLease.capture(backend, "^"+re.escape(target.title)+"$")
            _require(destination.hwnd == target.hwnd and destination.pid == target.pid)
            view = observe(backend,target.hwnd,edge[1])
            _require(self.source.proves(view,params))
            expiry = self.predecessor["expires"] if self.predecessor else time.monotonic()+300
            _require(time.monotonic() < expiry)
            return dict(version=1, action_id=execution.action_id, root_run_id=execution.root_run_id,
                        route=view.kind, snapshot=view.digest(self.key,self.policy), expires=expiry)
        except (WindowRefused, OSError, ValueError, KeyError, psutil.Error, StopIteration):
            _log.info("No reusable desktop transition evidence",exc_info=True)
            return None


def prepare(backend, hwnd, ledger, execution, key, profile, registered, goal, button,
            tab, params, threshold):
    """Resolve only a uniquely observed next step. No evidence means ordinary dedup."""
    if (not isinstance(backend,Win32DesktopBackend) or not registered or not button
            or registered.executable_name.casefold()!="formlabpro.exe"):
        return None
    kinds = [k for k,(caption,number) in _COMMANDS.items() if goal==caption==button.text
             and number==button.native_id and _PAGES.get(k)==(tab.page if tab else None)]
    if len(kinds)!=1:
        return None
    from .desktop_chain import predecessor

    try:
        # A changed registration is permitted only when it is the exact fresh
        # instrumented page, never a changed rule, alias or inferred control.
        _require(registered == profile.model_copy(update={"executable_name":registered.executable_name}))
        view = observe(backend,hwnd,kinds[0])
        _require(view.action == button.control_id and view.accepts(key,goal,params))
        policy = policy_stamp(registered,threshold)
        prior = predecessor(execution.db,ledger,key,pending=execution.approval)
        if prior:
            _require(prior["route"] == view.kind and prior["snapshot"] == view.digest(key,policy))
        elif view.kind not in ("basic","delivery","open"):
            return None
        return Transfer(view,key,policy,prior)
    except (WindowRefused, OSError, ValueError, KeyError, psutil.Error, StopIteration):
        _log.info("Desktop sequence cannot be joined, using ordinary registration",exc_info=True)
        return None
