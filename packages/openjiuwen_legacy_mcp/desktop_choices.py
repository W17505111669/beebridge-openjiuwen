"""Resolve dependent native controls without committing a partially edited form."""
from __future__ import annotations

import logging
import time
from collections import Counter
from typing import Any, Callable

from . import desktop_fields as f, desktop_form
from .desktop_adapter import DesktopControlNode, control_kind

logger = logging.getLogger(__name__)


def is_choice(binding: f.Binding) -> bool:
    return bool(binding.kind) or control_kind(getattr(binding.node, "class_name", "")) == "combobox"


class ChoiceDraft:
    """Journal only reversible option changes and re-discover after each transition."""

    def __init__(self, agent, scan: Callable[[], list[DesktopControlNode]], params: dict[str, Any],
                 *, on_transition: Callable | None = None):
        self.on_transition = on_transition
        self.agent = agent
        self.scan = scan
        self.params = params
        self.journal: list[tuple[str, str, str | None]] = []
        self.bindings: dict[str, f.Binding] = {}
        self.revealed_missing: list[str] = []

    def read(self, b, controls):
        if b.kind == "check":
            flag = f.checked(self.agent.backend, b.node)
            return None if flag is None else str(flag).lower()
        if b.kind == "radio":
            for node in controls:
                if (f.switch_kind(node) == "radio" and not f.protected(node)
                        and (f._pair_neighbor_label(node, controls) or node.text) == b.label
                        and f.checked(self.agent.backend, node)):
                    return node.text
            return None
        return b.node.text

    def _apply(self, binding, value, *, restore=False):
        # Forward selections and draft restoration both mutate the target.
        self.agent.check_write()
        if form := desktop_form.active.get():
            form.edit(binding.node, "true" if binding.kind == "radio" else value, restore=restore)
        if binding.kind:
            return f.activate(self.agent.backend, binding, value)
        ok = f.set_combo(self.agent.backend, binding.node, str(value))
        if ok:
            # A selection change can defer rebuilding the child controls.
            time.sleep(.07)
        return ok

    def _names(self, controls):
        return Counter(label for node, label, enabled in self.agent._collect_input_candidates(controls)
                       if enabled and not f.protected(node) and label)

    def _transition(self, binding, value, params, *, restore=False):
        # The owner may replace the HWND while handling the selection notification.
        # Send once. Only the rebound control and two stable layout reads prove success.
        self._apply(binding, value, restore=restore)
        deadline = time.monotonic() + 2.0
        stable = None
        while True:
            controls = self.scan()
            live, _ = f.resolve(self.agent, controls, params)
            node = live.get(binding.key)
            if node and node.kind == binding.kind and self.read(node, controls) == value:
                signature = tuple((n.control_id, n.class_name, n.rel_bbox, n.text) for n in controls)
                if stable is not None and signature == stable:
                    if self.on_transition is not None and not restore:
                        self.on_transition(binding, value, controls)
                    return controls
                stable = signature
            else:
                stable = None
            if time.monotonic() >= deadline:
                return None
            time.sleep(.10)

    def _known_invalid(self, controls, unresolved):
        labels = f.protected_labels(controls)
        for node in controls:
            if f.switch_kind(node):
                labels.add(f.normalized(f._pair_neighbor_label(node, controls) or node.text))
        return [key for key in unresolved if f.normalized(key) in labels]

    def prepare(self, controls):
        initial = self._names(controls)
        applied = set()
        while True:
            bindings, unresolved = f.resolve(self.agent, controls, self.params)
            self.bindings = bindings
            invalid = self._known_invalid(controls, unresolved) + f.invalid_choices(
                self.agent.backend, bindings, self.params)
            if invalid:
                return invalid
            choices = [b for key, b in bindings.items() if key not in applied and is_choice(b)]
            if not choices:
                if unresolved:
                    return unresolved
                if self.journal:
                    # Do not submit a value invented by the target when a new input appeared.
                    known = self._names(controls)
                    unmatched = known - Counter(b.label for b in bindings.values())
                    self.revealed_missing = list(((known - initial) & unmatched).elements())
                    if self.revealed_missing:
                        return self.revealed_missing
                return []
            choices.sort(key=lambda b: (b.kind != "check", b.kind != "radio"))
            b = choices[0]
            key = b.key
            value = str(self.params[key])
            if b.kind == "check":
                value = str(f.checkbox(value)).lower()
            prior = self.read(b, controls)
            applied.add(key)
            if prior == value:
                continue
            if prior is None and (unresolved or b.kind != "radio"):
                return [key]
            self.journal.append((key, b.kind, prior))
            controls = self._transition(b, value, self.params)
            if controls is None:
                return [key]

    def progress(self, controls):
        """Read the final choice state. Never infer a completed choice from a click alone."""
        fresh, missing=f.resolve(self.agent,controls,self.params)
        if missing or fresh.keys()!=self.bindings.keys() or fresh.keys()!=self.params.keys():
            return None
        changed={entry[0] for entry in self.journal}
        choices=set()
        for key,binding in fresh.items():
            prior=self.bindings[key]
            if (binding.kind!=prior.kind or binding.label!=prior.label
                    or binding.node.control_id!=prior.node.control_id or is_choice(binding)!=is_choice(prior)):
                return None
            if not is_choice(binding):
                continue
            wanted=self.params[key]
            if binding.kind=="check":
                wanted=f.checkbox(wanted)
                if wanted is None:
                    return None
                wanted=str(wanted).lower()
            if self.read(binding,controls)!=str(wanted):
                return None
            choices.add(key)
        if not changed<=choices or len(changed)!=len(self.journal):
            return None
        return dict(requested=len(fresh),changed_choices=len(changed),
                    unchanged_choices=len(choices-changed),pending_inputs=len(fresh)-len(choices))

    def restore(self) -> bool:
        """Reverse dependent changes in order, including restoration of a blank combo."""
        ok = True
        while self.journal:
            key, kind, value = self.journal.pop()
            if value is None:
                ok = False
                continue
            try:
                controls = self.scan()
                params = dict(self.params, **{key: value})
                if kind == "radio":
                    params = {key: value}
                bindings, _ = f.resolve(self.agent, controls, params)
                b = bindings.get(key)
                if not b or b.kind != kind:
                    ok = False
                    continue
                if self.read(b, controls) != value and self._transition(b, value, params, restore=True) is None:
                    ok = False
            except Exception:
                logger.warning("Could not verify restored option %s", key, exc_info=True)
                ok = False
        return ok
