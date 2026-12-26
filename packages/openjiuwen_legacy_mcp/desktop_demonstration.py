"""Short-lived semantic recorder for the reviewed shipping practice.

A demonstration yields only an unbound plan draft. No demonstrated contents,
profile, credentials, approval or ability to play actions move with that draft.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from threading import RLock
from time import monotonic

from packages.swarm_agents import plan_rules

from .demonstration_native import DemoError, Native, Practice

_FIELDS = {f["key"]: f["label"] for f in plan_rules.catalog()["fields"]["shipping"]}
_ORDER = ("shipment_no", "recipient", "city", "ship_open", "carrier", "tracking_no", "ship_apply")
_TRANSITIONS = {"ship_open": "carrier", "ship_apply": "shipment"}


def _require(condition, code="gap"):
    if not condition:
        raise DemoError(code)


class Recorder:
    """One ordered chain. Observe only while armed or actively recording."""

    def __init__(self, practice: Practice, mode="step", timeout_s=300):
        _require(mode in ("continuous", "step") and type(timeout_s) is int and 1 <= timeout_s <= 300, "input")
        _require(isinstance(practice, Practice) and practice.target, "target")
        self._lock = RLock()
        self._mode = mode
        self._target = practice.target
        self._deadline = monotonic() + timeout_s
        self._state = "ready" if mode == "step" else "armed"
        self._reason = ""
        self._revision = 1
        self._count = 0
        self._steps = []
        self._history = []
        self._watch = None
        try:
            self._watch = Native(practice)
            self._last = self._watch.initial
            _require(self._last.kind == "open" and self._last.ready()
                     and self._last.fields.keys() == set(_FIELDS.values()), "target")
            self._source = self._last
            self._watch.start(self._tick)
        except Exception as exc:
            self.close()
            raise DemoError(exc.code if isinstance(exc, DemoError) else "target") from None

    def _change(self, state, reason=""):
        self._revision += 1
        self._state, self._reason = state, reason
        if state in ("blocked", "discarded", "review"):
            self._source = self._last = None
            if self._watch:
                self._watch.close()
                self._watch = None
        if state == "discarded" or reason == "timeout":
            self._count = 0
            self._steps.clear()
            self._history.clear()

    def close(self):
        with self._lock:
            if self._state != "discarded":
                self._change("discarded")

    def _check(self, revision=None):
        if self._state != "discarded" and self._reason != "timeout" and monotonic() >= self._deadline:
            self._change("blocked", "timeout")
        if revision is not None:
            _require(type(revision) is int and revision == self._revision, "stale")

    def _expected(self):
        return _ORDER[self._count] if self._count < len(_ORDER) else ""

    def _pending(self):
        return bool(self._steps and not self._steps[-1]["confirmed"])

    def status(self):
        with self._lock:
            self._check()
            return dict(mode=self._mode, state=self._state, reason=self._reason, revision=self._revision,
                        expected=self._expected() if self._state not in ("discarded", "blocked") else "",
                        steps=deepcopy(self._steps), can_undo=bool(self._history) and self._state == "review",
                        can_resume=self._state == "paused")

    def _pause(self, reason):
        self._change("confirm" if self._pending() else "paused", reason)

    def _tick(self):
        """Called on the source thread. A missing or incoherent sample never advances the chain."""
        with self._lock:
            self._check()
            if self._state not in ("armed", "recording"):
                return
            try:
                sample = self._watch.sample(self._last.kind)
                self._check()
                if self._state == "blocked":
                    return
                if sample is None:
                    if self._state == "recording":
                        self._pause("focus")
                    return
                view, events = sample
                if self._state == "armed":
                    _require(view == self._last and not events)
                    self._change("recording")
                else:
                    self._observe(view, events)
            except DemoError as exc:
                self._change("blocked", exc.code)
            except Exception:
                self._change("blocked", "target")

    def _observe(self, view, events):
        old = self._last
        if view == old:
            _require(not events)
            return
        action = self._expected()
        if old.kind != view.kind:
            _require(not self._pending() and _TRANSITIONS.get(action) == view.kind)
            params = {k: v for k, v in old.fields.items() if v}
            _require(events == {view.kind} and self._source.proves(view, params))
            self._source = view
        else:
            _require(replace(old, fields=view.fields) == view and view.fields.keys() == old.fields.keys())
            changed = [name for name, value in view.fields.items() if old.fields[name] != value]
            _require(len(changed) == 1)
            field = changed[0]
            _require(view.fields[field] and events == {field})
            # Repeated edits of the active field are one action. A return to an
            # earlier field across another action is a discontinuity.
            if self._mode == "continuous" and self._count and field == _FIELDS.get(_ORDER[self._count-1]):
                self._last = view
                return
            _require(field == _FIELDS.get(action))
        self._last = view
        if not self._pending():
            continuous = self._mode == "continuous"
            self._steps.append(dict(action="fill" if action in _FIELDS else action,
                                    fields=[action] if action in _FIELDS else [],
                                    window="child" if old.kind == "carrier" else "current",
                                    confirmed=continuous))
            if continuous:
                self._count += 1
        self._change("review" if not self._expected() else "recording")

    def _edit(self, op, index):
        _require(self._state == "review", "state")
        if op == "undo":
            _require(self._history, "state")
            self._steps = self._history.pop()
        else:
            _require(type(index) is int and 0 <= index < len(self._steps), "input")
            first = self._steps[index]
            _require(first["action"] == "fill", "input")
            if op == "merge":
                _require(index + 1 < len(self._steps), "input")
                second = self._steps[index + 1]
                _require(second["action"] == "fill" and first["window"] == second["window"], "input")
                items = [dict(first, fields=first["fields"] + second["fields"])]
                end = index + 2
            else:
                _require(len(first["fields"]) > 1, "input")
                items = [dict(first, fields=[name]) for name in first["fields"]]
                end = index + 1
            self._history = self._history[-31:] + [self._steps]
            self._steps = self._steps[:index] + items + self._steps[end:]
        self._change("review")

    def command(self, op, *, action="", index=0, revision=None):
        with self._lock:
            self._check(revision)
            state = self._state
            if op == "discard":
                self.close()
            elif op == "arm":
                _require(state == "ready" and action == self._expected(), "state")
                self._change("armed")
            elif op == "confirm":
                _require(state in ("confirm", "recording") and self._pending(), "state")
                self._steps[-1]["confirmed"] = True
                self._count += 1
                self._change("ready" if self._expected() else "review")
            elif op == "pause":
                _require(state in ("recording", "armed"), "state")
                self._pause("paused")
            elif op == "resume":
                _require(state == "paused", "state")
                self._change("armed")
            elif op == "finish":
                _require(state not in ("discarded", "blocked"), "state")
                if state != "review":
                    self._change("blocked", "incomplete")
            elif op in ("merge", "split", "undo"):
                self._edit(op, index)
            else:
                raise DemoError("input")
            return self.status()

    def flow(self, *, reviewed: bool, declare_save: bool, wait_s: int = 5, revision=None) -> plan_rules.Flow:
        with self._lock:
            self._check(revision)
            _require(self._state == "review" and reviewed is True and declare_save is True, "review")
            _require(type(wait_s) is int and 0 <= wait_s <= 30, "input")
            observed = [name for step in self._steps if step["confirmed"]
                        for name in (step["fields"] if step["action"] == "fill" else [step["action"]])]
            _require(tuple(observed) == _ORDER)
            flow = plan_rules.draft_from_text("shipping")
            flow.target = self._target
            if wait_s:
                for name in ("ship_apply", "ship_save"):
                    pos = next(i for i, n in enumerate(flow.nodes) if n.id == name)
                    wait = plan_rules.Node(id="wait_" + name, op="WAIT", window="current", action="",
                                           page="", timeout_s=wait_s, on_failure="stop")
                    flow.nodes.insert(pos, wait)
                    incoming = next(e for e in flow.edges if e.dest == name and e.when == "next")
                    incoming.dest = wait.id
                    flow.edges.insert(flow.edges.index(incoming) + 1,
                                      plan_rules.Edge(source=wait.id, dest=name, when="next"))
            _require(plan_rules.validate(flow)["ok"], "target")
            flow.target = ""
            return flow
