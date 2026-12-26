"""Sequential, single-target shipment runner. Only the original operation store grants permits."""
from __future__ import annotations

import json
import time
from copy import deepcopy
from pathlib import Path
from uuid import uuid4
import re

from filelock import FileLock, Timeout

from packages.openjiuwen_legacy_mcp import desktop_session, intent, operation_store as store
from packages.openjiuwen_legacy_mcp.audit_facts import evidence, projection
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PolicyEngine
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle
from . import source_mapping as mapping, plan_rules
from .plan_library import PlanError, fence, _write
from .runtime import Run, WriteGate

PROFILE="desktop:"+mapping.TARGET
TOOL="desktop.auto."+mapping.TARGET
KEYS=mapping.KEYS
PUBLIC="batch_id id revision plan_version source mode account source_revision window_title rows state reason".split()


def refuse(reason):
    raise PlanError(reason,"来源、窗口、策略或登记已改变，请核对原批次，勿重投。",
                    "Source, window, policy or registration changed. Check the original batch. Do not resend.")


def identity(values,previous=""):
    return intent.identity("local",PROFILE,"EXECUTE_AFTER_"+previous if previous else "EXECUTE",
                           values["shipment_no"])


def target(lab):
    view=lab.observe()
    if (not view["instance"] or not view["title"] or not view["ticket"]
            or view["page"] not in ("main","child") or view["values"].keys()!=set(KEYS)
            or not isinstance(view["history"],list)):
        refuse("TARGET_CHANGED")
    numbers=set()
    tickets={view["ticket"]}
    for item in view["history"]:
        try:
            code=mapping.checked(item["values"])["shipment_no"]
        except PlanError:
            refuse("TARGET_CHANGED")
        if not item["ticket"] or item["ticket"] in tickets or code in numbers:
            refuse("CONFLICT")
        numbers.add(code)
        tickets.add(item["ticket"])
    return view


class Batches:
    """Atomic local projections, never a source of permission or a retry queue."""
    def __init__(self,root:Path):
        self.root=root
        self.folder=root/"shipment_batches"
        self.folder.mkdir(parents=True,exist_ok=True)
        if self.folder.resolve()!=root.resolve()/"shipment_batches":
            refuse("UNAVAILABLE")
        self.lock=FileLock(str(self.folder/"index.lock"),timeout=3)

    def path(self,bid):
        if not re.fullmatch("[a-f0-9]{32}",bid):
            refuse("UNAVAILABLE")
        path=self.folder/(bid+".json")
        if path.is_symlink() or path.resolve().parent!=self.folder.resolve():
            refuse("UNAVAILABLE")
        return path

    def save(self,b):
        with self.lock:
            _write(self.path(b["batch_id"]),dict(data=b,digest=intent.digest(b)))

    def read(self,bid):
        with self.lock:
            obj=json.loads(self.path(bid).read_text("utf8"))
            b=obj["data"]
            if b["batch_id"]!=bid or obj["digest"]!=intent.digest(b):
                refuse("UNAVAILABLE")
            return b

    def list(self):
        with self.lock:
            rows=[]
            for f in self.folder.glob("*.json"):
                b=self.read(f.stem)
                summary={k:b[k] for k in ("batch_id","id","revision","source","mode","state","created")}
                rows.append(dict(summary,count=len(b["rows"])))
            return {"items":sorted(rows,key=lambda r:r["created"],reverse=True)}

    def project(self,b):
        actions=["export"]
        if b["state"]=="RUNNING":
            actions+=["pause","reconcile"]
        if b["state"]=="PAUSED":
            actions.append("resume")
        if b["state"] in ("FROZEN","HANDOFF"):
            actions.append("reconcile")
        out={k:b[k] for k in PUBLIC if k!="rows"}
        visible=("line","values","status","reason","ticket","actions","fields","audit_sha256")
        out["rows"]=[{k:deepcopy(r[k]) for k in visible} for r in b["rows"]]
        return dict(out,allowed_actions=actions)

    def pause(self,bid):
        with self.lock:
            b=self.read(bid)
            if b["state"]!="RUNNING":
                refuse("PENDING")
            (self.folder/(bid+".pause")).touch(exist_ok=True)
            return self.project(b)


class Transfer(Batches):
    def __init__(self,root,lab,ledger,threshold,resolve):
        super().__init__(root)
        self.db=root/"web_requests.db"
        self.lab,self.ledger,self.threshold,self.resolve=lab,ledger,threshold,resolve
        self.gate=FileLock(str(root/"desktop-interaction.lock"),timeout=0,thread_local=False)

    def check_source(self,b):
        if b["source"] in mapping.INPUTS:
            try:
                data=mapping.live(self.lab,b["source"],b["all_rows"])
                if data["origin"]!=b["origin"]:
                    refuse("SOURCE_CHANGED")
            except Exception:
                refuse("SOURCE_CHANGED")

    def check_policy(self,b):
        threshold=self.threshold()
        if (intent.digest(threshold)!=b["policy"] or
                intent.gate(PolicyEngine(threshold).evaluate(TOOL),bound=False)!="ALLOW"):
            refuse("POLICY")
        if self.resolve(b["flow"])!=b["ref"]["skill_version"]:
            refuse("PLAN_CHANGED")
        self.ledger.check_write()
        return threshold

    def free(self):
        # Any unfinished row in this application must be resolved first.
        with store.transaction(self.db,initialize=True) as con:
            rows=[(tuple(json.loads(r["k"])),r) for r in con.execute(
                "SELECT k,state,root_run_id,action_id,result FROM operations WHERE k LIKE ?",
                ('["local","'+PROFILE+'",%',))]
            return not desktop_session._frozen(rows,("local",PROFILE,"CHECK",""),"")

    def prepare(self,plan,inputs,mode):
        rows=inputs["rows"]
        count=sum(r["status"]!="EXCLUDED" for r in rows)
        if not 1<=count<=1000 or (mode=="fill" and count!=1):
            raise PlanError("ROW_LIMIT","仅填限一行，提交限 1–1000 行。","Fill one row or submit 1–1,000 rows.",422)
        view=target(self.lab)
        ref=dict(plan.ref(),epoch=plan.epoch)
        b=dict(inputs,**plan.ref(),ref=ref,mode=mode,policy=intent.digest(self.threshold()),
               flow=plan.flow.model_dump(),window_title=view["title"],instance=view["instance"],
               stamp=intent.digest(view))
        self.check_policy(b)
        mapping.classify(rows,view["history"])
        reason=""
        if not self.free() or view["page"]!="main" or any(view["values"].values()):
            reason="PENDING"
        for r in rows:
            if r["status"]=="EXCLUDED":
                continue
            if r["status"]=="CONFLICT":
                reason="CONFLICT"
            if r["status"] in ("READY","EXISTING"):
                plan_rules.compile_desktop(plan.flow,r["values"])
                if r["status"]=="READY" and store.inspect_operation(self.db,identity(r["values"])):
                    reason="PENDING"
        if not reason and not any(r["status"]=="READY" for r in rows):
            reason="DUPLICATE"
        return b,dict({k:b[k] for k in PUBLIC if k in b},current=view["values"],hidden=b["hidden"],
                      allowed=not reason,reason=reason,token="")

    def check_batch(self,b):
        self.check_policy(b)
        self.check_source(b)
        view=target(self.lab)
        if intent.digest(view)!=b["stamp"] or not self.free():
            refuse("TARGET_CHANGED")
        return view

    def start(self,b):
        with self.gate:
            self.check_batch(b)
            with fence(self.root,b["ref"]):
                b.update(batch_id=uuid4().hex,created=time.time_ns(),state="RUNNING",reason="")
                self.save(b)
        return self.project(b)

    def resume(self,bid):
        with self.gate:
            b=self.read(bid)
            if b["state"]!="PAUSED":
                refuse("PENDING")
            self.check_batch(b)
            with fence(self.root,b["ref"]):
                b["state"]="RUNNING"
                b["reason"]=""
                self.save(b)
            return self.project(b)

    def work(self,bid):
        try:
            with self.gate:
                b=self.read(bid)
                if b["state"]!="RUNNING":
                    return
                self._work(b)
        except Timeout:
            with self.lock:
                b=self.read(bid)
                if b["state"]=="RUNNING" and not any(r["status"]=="RUNNING" for r in b["rows"]):
                    b.update(state="FROZEN",reason="PENDING")
                    self.save(b)

    def _work(self,b):
        pause=self.folder/(b["batch_id"]+".pause")
        for r in b["rows"]:
            if r["status"]!="READY":
                continue
            if pause.exists():
                pause.unlink()
                b.update(state="PAUSED",reason="")
                self.save(b)
                return
            try:
                view=self.check_batch(b)
                if store.inspect_operation(self.db,identity(r["values"])):
                    refuse("PENDING")
                self._row(b,r,view)
            except Exception as exc:
                reason=exc.code if isinstance(exc,PlanError) else "UNCERTAIN"
                self._freeze(b,r,reason)
                return
            if b["mode"]=="fill":
                b.update(state="HANDOFF",reason="MANUAL")
                self.save(b)
                return
        b.update(state="FINISHED",reason="")
        self.save(b)

    def _freeze(self,b,r,reason):
        # Keep the original checkpoint even if post-action observations fail.
        try:
            view=target(self.lab)
            seen=view["values"] if view["instance"]==b["instance"] and view["ticket"]==r["ticket"] else None
        except Exception:
            seen=None
        for k,state in r["fields"].items():
            if seen is None:
                if state!="NOT_STARTED":
                    r["fields"][k]="UNKNOWN"
            elif state=="NOT_STARTED":
                if seen[k]!="":
                    r["fields"][k]="DIFFERENT"
            else:
                r["fields"][k]="MATCH" if seen[k]==r["values"][k] else "DIFFERENT"
        if r.get("save_attempted"):
            status="UNVERIFIED"
        elif any(v!="NOT_STARTED" for v in r["fields"].values()):
            status="INPUT_UNVERIFIED"
        else:
            status="REVIEW_REQUIRED"
        r.update(status=status,reason=reason)
        b.update(state="FROZEN",reason=reason)
        self.save(b)

    def _seal(self,b,r,op,status,level,reason="",manual=False):
        refs=dict(workflow_plan=b["ref"],batch_id=b["batch_id"],line=r["line"],origin=b["origin"],
                  expected=intent.digest(r["values"]),target_ticket=r["ticket"],mode=b["mode"],
                  fields=dict(r["fields"]),previous=r["actions"][:-1],manual=manual)
        facts=evidence(op["run_id"],mapping.TARGET,status,app_type="desktop",
                       refs=refs,level=level,reason=reason)
        facts["action_id"]=op["action_id"]
        tool=TOOL
        if manual:
            # A read-only check of a user's manual save is a separate audit
            # fact. Retain and verify the original desktop writer's witness.
            original=[x for x in self.ledger.list_bundles()
                      if (x.evidence_v2 or {}).get("action_id")==op["action_id"]]
            if (len(original)!=1 or original[0].outcome!="HANDOFF"
                    or original[0].bundle_sha256!=r["audit_sha256"]
                    or original[0].run_id!=op["run_id"] or original[0].tool_name!=TOOL):
                refuse("UNAVAILABLE")
            tool="desktop.reconcile."+mapping.TARGET
            facts["evidence_refs"]["original_action"]=op["action_id"]
            facts["evidence_refs"]["handoff"]=r["audit_sha256"]
            facts["action_id"]=intent.digest(["read-only",op["action_id"]])[:32]
        # An exit between sealing and projection must not create a second
        # audit record for the same effect or independent read.
        matches=[x for x in self.ledger.list_bundles()
                 if (x.evidence_v2 or {}).get("action_id")==facts["action_id"]]
        if matches:
            if (len(matches)!=1 or matches[0].evidence_v2!=facts or not matches[0].bundle_sha256
                    or matches[0].tool_name!=tool or matches[0].run_id!=op["run_id"]
                    or matches[0].outcome!=status or not self.ledger.verify_audit_chain()):
                refuse("UNAVAILABLE")
            return dict(status=status,action_id=op["action_id"],run_id=op["run_id"],**projection(matches[0]))
        bundle=self.ledger.seal(AuditBundle(run_id=op["run_id"],idempotency_key=r["values"]["shipment_no"],
            tool_name=tool,tier_used="TransferReadback",twin_verified=False,evidence_v2=facts,
            reconciliation_rate=None,outcome=status))
        if not bundle.bundle_sha256:
            refuse("UNAVAILABLE")
        return dict(status=status,action_id=op["action_id"],run_id=op["run_id"],**projection(bundle))

    def _row(self,b,r,view):
        flow=plan_rules.Flow.model_validate(b["flow"])
        steps=plan_rules.compile_desktop(flow,r["values"])
        root="transfer_"+uuid4().hex
        r.update(status="RUNNING",root=root,ticket=view["ticket"],before=intent.digest(view["history"]))
        self.save(b)
        for i,step in enumerate(steps):
            action=("ship_open","ship_apply","ship_save")[i]
            keys=(KEYS[:3],KEYS[3:],())[i]
            if i==2 and b["mode"]=="fill":
                break
            if step["wait_s"]:
                deadline=time.monotonic()+step["wait_s"]
                if target(self.lab)!=view or time.monotonic()>=deadline:
                    refuse("TARGET_CHANGED")
            previous=r["actions"][-1] if i else ""
            key=identity(r["values"],previous)
            threshold=self.check_policy(b)
            scope=intent.scope(*key[1:],plan=[b["ref"],b["origin"],b["mode"],b["batch_id"],r["line"],
                               r["values"],view,previous,action],skill=self.lab.version,threshold=threshold)
            execution=Run(self.db,root if i==0 else "transfer_"+uuid4().hex,root_run_id=root)
            self.check_source(b)
            if target(self.lab)!=view:
                refuse("TARGET_CHANGED")
            desktop_session.bind(self.db,key,self.lab.application,root,fill_only=True)
            with fence(self.root,b["ref"]):
                if execution.claim(key,"CREATE",intent.digest([action,b["ref"],r["values"]])):
                    refuse("PENDING")
                execution.current.authorize(scope,execution.deadline)
            def guard():
                self.check_policy(b)
                self.check_source(b)
                if time.time()>=execution.deadline or target(self.lab)!=view:
                    refuse("TARGET_CHANGED")
            gate=WriteGate(execution.current,guard)
            try:
                r["actions"].append(execution.action_id)
                op=dict(run_id=execution.run_id,action_id=execution.action_id)
                r.update(last=op,key=list(key))
                self.save(b)
                for k in keys:
                    with fence(self.root,b["ref"]):
                        gate()
                        r["fields"][k]="ATTEMPTED"
                        self.save(b)
                        gate()  # Storage may have stalled or the source may have changed.
                    self.lab.edit(k,r["values"][k],deepcopy(view))
                    view["values"][k]=r["values"][k]
                    if target(self.lab)!=view:
                        refuse("TARGET_CHANGED")
                    r["fields"][k]="MATCH"
                    self.save(b)
                with fence(self.root,b["ref"]):
                    gate()
                    if action=="ship_save":
                        r["save_attempted"]=True
                    r["last_action"]=action
                    self.save(b)
                    gate()
                snapshot=deepcopy(view)
                try:
                    self.lab.click(action,snapshot)
                except Exception as exc:
                    # An adapter may refuse during its own final preflight.
                    # In particular, the operator could have saved first.
                    if action=="ship_save" and isinstance(exc,TimeoutError):
                        r["entered_save"]=getattr(self.lab,"dispatched_ticket",None)==r["ticket"]
                    raise
                if action=="ship_save":
                    r["entered_save"]=getattr(self.lab,"dispatched_ticket",None)==r["ticket"]
                    if not r["entered_save"]:
                        refuse("UNCERTAIN")
                after=target(self.lab)
                self.check_source(b)
                if i==2:
                    if not self._proof(b,r,after):
                        refuse("UNCERTAIN")
                    status,level="POSTED","LEDGER"
                else:
                    view["page"]="child" if i==0 else "main"
                    if view!=after:
                        refuse("TARGET_CHANGED")
                    status,level=("WINDOW_OPENED" if i==0 else "BACKFILLED"),"DESKTOP_READBACK"
                    if i==1 and b["mode"]=="fill":
                        status="HANDOFF"
                result=self._seal(b,r,op,status,level)
                execution.current.finish(result)
                view=after
                if i==2 or status=="HANDOFF":
                    r.update(status="VERIFIED" if i==2 else "HANDOFF",audit_sha256=result["audit_sha256"])
                    b["stamp"]=intent.digest(view)
                self.save(b)
            except Exception:
                if execution.current.phase in {"RESERVED","AUTHORIZED","SENDING"}:
                    execution.current.finish(dict(status="UNVERIFIED",action_id=execution.action_id))
                raise

    def _proof(self,b,r,view):
        return (view["instance"]==b["instance"] and view["page"]=="main" and not any(view["values"].values())
                and view["ticket"]!=r["ticket"] and bool(view["history"])
                and intent.digest(view["history"][:-1])==r["before"]
                and view["history"][-1]==dict(ticket=r["ticket"],values=r["values"]))

    def reconcile(self,bid):
        """Only query the original receipt. No edit, navigation or submission."""
        with self.gate:
            b=self.read(bid)
            if b["state"] not in {"RUNNING","FROZEN","HANDOFF"}:
                refuse("PENDING")
            pending=[r for r in b["rows"] if r["status"] in {"RUNNING","UNVERIFIED","HANDOFF","INPUT_UNVERIFIED","REVIEW_REQUIRED"}]
            if not pending:
                if b["state"]=="RUNNING":
                    b.update(state="PAUSED" if any(r["status"]=="READY" for r in b["rows"]) else "FINISHED",reason="")
                    self.save(b)
                return self.project(b)
            r,=pending
            if r["status"]=="RUNNING":
                self._freeze(b,r,"UNCERTAIN")
            manual=b["mode"]=="fill"
            if (not r.get("last") or not r.get("key")
                    or (manual and r.get("last_action")!="ship_apply")
                    or (not manual and not r.get("save_attempted"))):
                return self.project(b)
            view=target(self.lab)
            if not self._proof(b,r,view):
                return self.project(b)
            key=tuple(r["key"])
            op=store.inspect_operation(self.db,key)
            if (len(r["actions"])!=(2 if manual else 3)
                    or key!=identity(r["values"],r["actions"][-2]) or not op
                    or op["action_id"]!=r["actions"][-1]
                    or op["action_id"]!=r["last"]["action_id"] or op["root_run_id"]!=r["root"]
                    or not self.ledger.verify_audit_chain()):
                refuse("PENDING")
            if manual and op["state"]!="VERIFIED":
                if (op["state"]!="UNVERIFIED" or op["result"].get("status")!="HANDOFF"
                        or not op["evidence_ref"] or op["result"].get("audit_sha256")!=op["evidence_ref"]):
                    return self.project(b)
                r["audit_sha256"]=op["evidence_ref"]
            if not manual and not r.get("entered_save") and op["state"]!="VERIFIED":
                # Interrupted in the pre-send gap. A later human save can
                # produce the exact same ticket. No automatic attribution.
                return self.project(b)
            r["fields"]=dict.fromkeys(KEYS,"MATCH")
            if op["state"]=="VERIFIED":
                # A crash can leave a sealed POSTED or RECONCILED operation
                # ahead of the batch projection. Never issue another permit.
                result=op["result"]
                refs=result.get("evidence_v2",{}).get("evidence_refs",{})
                signed=[x for x in self.ledger.list_bundles() if x.bundle_sha256==op["evidence_ref"]]
                if (len(signed)!=1 or not op["evidence_ref"] or signed[0].evidence_v2!=result.get("evidence_v2")
                        or signed[0].run_id!=r["last"]["run_id"] or result.get("audit_sha256")!=op["evidence_ref"]
                        or result.get("action_id")!=op["action_id"] or not store._proven(result,key[2],op["evidence_ref"])
                        or result.get("status") not in ("POSTED","RECONCILED")
                        or refs.get("batch_id")!=bid or refs.get("line")!=r["line"]
                        or refs.get("workflow_plan")!=b["ref"] or refs.get("manual") is not manual
                        or refs.get("expected")!=intent.digest(r["values"]) or refs.get("target_ticket")!=r["ticket"]):
                    refuse("UNAVAILABLE")
            elif op["state"] in ("SENDING","UNVERIFIED"):
                self.ledger.check_write()
                sealed=any(x.outcome=="POSTED" and (x.evidence_v2 or {}).get("action_id")==op["action_id"]
                           for x in self.ledger.list_bundles())
                result=self._seal(b,r,r["last"],"POSTED" if sealed else "RECONCILED","LEDGER",manual=manual)
                store.finish(self.db,key,op["action_id"],result,evidence_ref=result["audit_sha256"])
            else:
                refuse("PENDING")
            r.update(status="VERIFIED",reason="MANUAL" if manual else "",audit_sha256=result["audit_sha256"])
            b.update(stamp=intent.digest(view),state="PAUSED" if any(i["status"]=="READY" for i in b["rows"])
                     else "FINISHED",reason="")
            self.save(b)
            return self.project(b)
