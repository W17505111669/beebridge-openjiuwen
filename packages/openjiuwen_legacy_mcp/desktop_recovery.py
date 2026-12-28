"""Read-only observations available to the desktop team before the first write."""
from __future__ import annotations

import asyncio
import re
import unicodedata
from collections import Counter
from dataclasses import asdict

from . import desktop_combo, desktop_fields, desktop_help, desktop_target
from .desktop_adapter import control_kind, _pair_neighbor_label


def _canonical(name):
    # Only spelling differences, no translation, partial matching or similarity.
    key = unicodedata.normalize("NFKC",name).strip().casefold()
    key = re.sub(r"[\s*:：]+","",key)
    key = re.sub(r"^第?([1-9][0-9]*)行", r"\1行",key)
    return re.sub(r"[（(](选填|必填|optional|required)[）)]$","",key)


def repair_keys(agent, controls, params):
    bindings, missing = desktop_fields.resolve(agent,controls,params)
    if not missing:
        return {}
    used = {b.node.control_id for b in bindings.values()}
    candidates = [(n, label) for n,label,ok in agent._collect_input_candidates(controls)
                  if ok and label and n.control_id not in used and not desktop_fields.protected(n)
                  and not n.evidence_role and control_kind(n.class_name) in ("edit","combobox")]
    blocked = desktop_fields.protected_labels(controls)
    changes = {}
    for source in missing:
        if not _canonical(source) or "#" in source or "::" in source:
            continue
        hits = [(n,k) for n,k in candidates if _canonical(k)==_canonical(source)]
        if len(hits)!=1:
            continue
        node, key = hits[0]
        if (key in params or key in changes.values() or desktop_fields.normalized(key) in blocked
                or sum(_canonical(k)==_canonical(key) for k in missing)!=1):
            continue
        changes[source]=key
    if not changes:
        return {}
    candidate = {changes.get(k,k):v for k,v in params.items()}
    rebound, remaining = desktop_fields.resolve(agent,controls,candidate)
    if (len(candidate)!=len(params) or set(remaining)!=set(missing)-changes.keys()
            or any(k not in rebound or rebound[k].node.control_id!=v.node.control_id for k,v in bindings.items())
            or any(rebound[s].label!=s for s in changes.values())
            or desktop_fields.invalid_choices(agent.backend,rebound,candidate)):
        return {}
    return changes


def compare(before, after):
    """Local comparison. A movement or reordered enumeration never authorizes a write."""
    old, new = ({n.control_id:n for n in group} for group in (before,after))
    metrics = dict(added=len(new.keys()-old.keys()),removed=len(old.keys()-new.keys()),
                   moved=0,value_changes=0,changed=0,reordered=False)
    if not old or len(old)!=len(before) or len(after)!=len(new) or not all(old):
        return dict(metrics,kind="identity")
    metrics["reordered"] = list(old)!=list(new)
    for key in old.keys() & new.keys():
        left, right = asdict(old[key]),asdict(new[key])
        if left["text"]!=right["text"]:
            metrics["value_changes"]+=1
        if any(left[k]!=right[k] for k in ("screen_bbox","rel_bbox")):
            metrics["moved"]+=1
        if type(old[key])!=type(new[key]) or any(left[k]!=right.get(k) for k in left
                                               if k not in {"screen_bbox","rel_bbox","text"}):
            metrics["changed"]+=1
    if metrics["added"] or metrics["removed"] or metrics["value_changes"] or metrics["changed"]:
        return dict(metrics,kind="material")
    for key,n in old.items():
        if control_kind(n.class_name) in {"edit","combobox","button","uia:edit","uia:combobox"}:
            if _pair_neighbor_label(n,before)!=_pair_neighbor_label(new[key],after):
                return dict(metrics,kind="label")
    return dict(metrics,kind="layout" if metrics["reordered"] or metrics["moved"] else "same")


class Observation:
    def __init__(self, agent, profile, controls, params, lease, connection, scan, *, aliases=False):
        self.agent, self.profile, self.nodes = agent,profile,controls
        self.params, self.lease, self.connection = params,lease,connection
        self.scan, self.aliases = scan,aliases
        self.observations = []
        self.refresh = None
        self.repaired = 0

    def describe(self):
        safe = desktop_help.facts(self.profile,None,[],"live",[])["fields"]
        bindings, _ = desktop_fields.resolve(self.agent,self.nodes,self.params)
        known = {b.label for b in bindings.values()}
        for spec in safe:
            spec["supplied"] = spec["label"] in known
        counts = Counter(control_kind(n.class_name) for n in self.nodes if n.visible)
        return dict(fields=safe[:40], requested=len(self.params), controls=len(self.nodes),
                    choice_count=sum(counts[k] for k in ("combobox","uia:combobox")),
                    read_only=sum(n.read_only for n in self.nodes),
                    separate_selectors=sum(n.evidence_role=="environment" for n in self.nodes),
                    has_api=bool(self.connection))

    def bindings(self):
        bound, missing = desktop_fields.resolve(self.agent,self.nodes,self.params)
        invalid = desktop_fields.invalid_choices(self.agent.backend,bound,self.params)
        switches = sum(bool(b.kind) or control_kind(b.node.class_name)=="combobox" for b in bound.values())
        return dict(matched=len(bound),missing=len(missing),invalid=len(invalid),switches=switches)

    async def __call__(self,tool):
        if self.lease:
            self.lease.check()
        if tool in {"choices","enumerate"} and self.lease:
            try:
                rows = desktop_combo.read_choices(self.lease,self.profile,self.connection)
            except desktop_target.WindowRefused as exc:
                if exc.status!="WINDOW_CHANGED":
                    raise
                self.lease.check()
                return dict(incomplete=1, unstable=True)
            return dict(dropdowns=len(rows), incomplete=sum(not r["complete"] for r in rows),
                        counts=[len(r["options"]) for r in rows if r["complete"]])
        if tool in {"bindings","selections"}:
            return self.bindings()
        if tool=="rebind":
            if self.aliases and self.scan()==self.nodes:
                changes=repair_keys(self.agent,self.nodes,self.params)
                if changes and self.scan()==self.nodes:
                    mapped = {changes.get(k,k):v for k,v in self.params.items()}
                    self.params.clear()
                    self.params.update(mapped)
                    self.repaired=len(changes)
            return dict(self.bindings(),repaired=self.repaired)
        if tool=="wait_stable":
            await asyncio.sleep(.18)
        fresh = self.scan()
        if self.lease:
            self.lease.check()
        if fresh==self.nodes and tool!="wait_stable":
            return dict(stable=True,controls=len(fresh))
        # Only accept two identical consecutive reads of the same lease.
        for _ in range(3):
            await asyncio.sleep(.14)
            second=self.scan()
            if self.lease:
                self.lease.check()
            if second==fresh:
                diff=compare(self.nodes,second)
                if diff["kind"]=="layout":
                    self.refresh=second
                return dict(stable=second==self.nodes,controls=len(second),difference=diff)
            fresh=second
        return dict(stable=False,controls=len(fresh),difference={"kind":"unstable"})
