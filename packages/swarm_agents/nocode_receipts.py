"""One permit per UI effect. An incomplete receipt never releases a document."""
from __future__ import annotations

from pathlib import Path
from uuid import uuid4
import math
import json

from packages.openjiuwen_legacy_mcp import desktop_session, intent, operation_store as store
from packages.openjiuwen_legacy_mcp.audit_facts import evidence, projection
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle
from .nocode_rules import need
from .runtime import Run, WriteGate


def uid():
    return "nc_"+uuid4().hex


class Journal:
    def __init__(self, root: Path, ledger, app):
        self.db=root/"web_requests.db"
        self.app=app
        self.ledger=ledger
        self.profile="nocode-"+app["id"]
        self.kind=app["kind"]
        self.target=("desktop:" if self.kind=="desktop" else "local-web:")+self.profile
        self.tool=self.kind+".auto."+self.profile
        store.migrate(self.db)

    def key(self, ref, previous=""):
        return intent.identity("local",self.target,"EXECUTE_AFTER_"+previous if previous else "EXECUTE",ref)

    def rows(self,*,with_events=False):
        pattern=('["local","'+self.target+'",%',)
        with store.transaction(self.db,initialize=True) as con:
            rows=[dict(r) for r in con.execute("SELECT k,state,root_run_id,action_id,result,evidence_ref,digest "
                "FROM operations WHERE k LIKE ?",pattern) if json.loads(r["k"])[1]==self.target]
            if not with_events:
                return rows
            permits={r["action_id"]:dict(r) for r in con.execute(
                "SELECT * FROM operation_permits WHERE k LIKE ?",pattern) if json.loads(r["k"])[1]==self.target}
            events={}
            for e in con.execute("SELECT * FROM operation_events WHERE k LIKE ? ORDER BY seq",pattern):
                if json.loads(e["k"])[1]==self.target:
                    events.setdefault(e["action_id"],[]).append(dict(e))
            need(len(rows)==len(permits)==len(events),"PENDING")
            for row in rows:
                action=row["action_id"]
                permit=permits.get(action)
                trail=events.get(action,[])
                need(permit and permit["k"]==row["k"] and not permit["revoked_at"]
                     and permit["consumed_at"] and math.isfinite(permit["expiry"])
                     and 0<permit["consumed_at"]<permit["expiry"],"PENDING")
                need([e["phase"] for e in trail]==["RESERVED","AUTHORIZED","SENDING","VERIFIED"]
                     and all(e["seq"]==n and e["k"]==row["k"] and e["root_run_id"]==row["root_run_id"]
                             for n,e in enumerate(trail,1))
                     and trail[1]["evidence_ref"]==trail[2]["evidence_ref"]==permit["scope"]
                     and trail[-1]["evidence_ref"]==row["evidence_ref"],"PENDING")
                row["permit_scope"]=permit["scope"]
            return rows

    def guard(self):
        self.ledger.check_write()
        need(self.ledger.verify_audit_chain(),"PENDING")

    def committed(self,plan,version,*,table=None):
        """Compare both sides, including missing *entire* documents and truncated audit tails."""
        self.guard()
        rows=self.rows(with_events=True)
        bundles=[b for b in self.ledger.list_bundles() if b.tool_name==self.tool]
        proofs={b.evidence_v2["action_id"]:b for b in bundles}
        need(len(proofs)==len(bundles)==len(rows),"PENDING")
        groups={}
        for row in rows:
            need(row["state"]=="VERIFIED","PENDING")
            b=proofs.pop(row["action_id"],None)
            need(b is not None and b.outcome=="POSTED","PENDING")
            proof=json.loads(row["result"])
            need(store.verified_web(proof) and row["evidence_ref"]==b.bundle_sha256 and
                 proof==dict(status="POSTED",run_id=b.run_id,action_id=row["action_id"],**projection(b)),"PENDING")
            r=b.evidence_v2["evidence_refs"]
            if plan.get("business_columns_only"):
                need(r.get("verification_scope")=="BUSINESS_FIELDS_ONLY" and
                     r.get("unread")==plan["unread"],"PENDING")
            need(r["scope"]==row["permit_scope"] and r["version"]==version and r["root"]==row["root_run_id"] and
                 r["ref"]==b.idempotency_key and r["app"]==self.app["id"],"PENDING")
            groups.setdefault(r["root"],[]).append((r,b,row))
        need(not proofs and self.ledger.verify_audit_chain(),"PENDING")
        if plan.get("cold_checks")==2 and bundles:
            last_observed=None
            for b in bundles:
                r=b.evidence_v2["evidence_refs"]
                need(r.get("reads")==2 and r.get("lines")==plan.get("lines",1)
                     and r["after"]-r["before"]==r["lines"] and r.get("ledger_after"),"PENDING")
                if r["sequence"]==0 and last_observed:
                    need(last_observed==r["ledger_before"],"PENDING")
                last_observed=r["ledger_after"]
            if table is not None:
                need(intent.digest(sorted(table["rows"]))==last_observed,"PENDING")
        complete={}
        for root,records in groups.items():
            records.sort(key=lambda item:item[0]["sequence"])
            end,bundle,last=records[-1]
            need(records[0][1].run_id==root and len(records)==len(plan["steps"])
                 and end["ref"] not in complete,"PENDING")
            prev=""
            for i,(r,b,row) in enumerate(records):
                need(r["sequence"]==i and r["final"]==last["action_id"] and r["ref"]==end["ref"]
                     and r["value_digest"]==end["value_digest"] and r["delta"]==end["delta"]
                     and r["step"]==intent.digest(plan["steps"][i]) and r["scope"] and row["digest"]==r["digest"]
                     and tuple(json.loads(row["k"]))==self.key(r["ref"],prev),"PENDING")
                prev=row["action_id"]
            complete[end["ref"]]=dict(run_id=root,action_id=prev,audit_sha256=bundle.bundle_sha256,
                                      value_digest=end["value_digest"])
            if plan.get("business_columns_only"):
                complete[end["ref"]].update(verification_scope="BUSINESS_FIELDS_ONLY",unread=plan["unread"])
        return complete

    def effect(self, runs, ref, version, values, step, threshold, validate, fn, *, teaching=False, reservation=""):
        self.guard()
        previous=runs[-1].action_id if runs else ""
        ident=uid() if runs or not reservation else reservation
        root=runs[0].run_id if runs else ident
        key=(intent.identity("local","studio-practice:"+self.profile,"TEACH",ident)
             if teaching else self.key(ref,previous))
        if not teaching and not runs and self.kind=="desktop":
            desktop_session.bind(self.db,key,"program:"+self.profile+".exe",root)
        run=Run(self.db,ident,root_run_id=root)
        scope=intent.scope(*key[1:],plan=[step,values,version,previous,len(runs)],skill=self.app,threshold=threshold)
        run.effect_digest=intent.digest(scope)
        need(not run.claim(key,"CREATE",run.effect_digest),"PENDING")
        runs.append(run)
        run.current.authorize(scope,run.deadline)
        gate=WriteGate(run.current,validate)
        fn(gate)
        validate()

    @staticmethod
    def freeze(runs):
        for run in reversed(runs):
            if run.current.phase in {"SENDING","RESERVED","AUTHORIZED"}:
                run.current.finish(dict(status="UNVERIFIED",run_id=run.run_id,action_id=run.action_id))

    def finish(self,runs,plan,version,ref,values,before,after):
        root=runs[0].run_id
        proofs=[]
        for i,(run,step) in enumerate(zip(runs,plan["steps"],strict=True)):
            refs=dict(app=self.app["id"],root=root,version=version,ref=ref,sequence=i,
                      final=runs[-1].action_id,scope=run.current.scope,digest=run.effect_digest,
                      step=intent.digest(step),value_digest=intent.digest(values),
                      delta=intent.digest([before,after]),before=len(before),after=len(after))
            if plan.get("cold_checks")==2:
                refs.update(reads=2,lines=plan.get("lines",1),ledger_before=intent.digest(sorted(before)),
                            ledger_after=intent.digest(sorted(after)))
            if plan.get("business_columns_only"):
                refs.update(verification_scope="BUSINESS_FIELDS_ONLY",unread=plan["unread"])
            facts=evidence(run.run_id,self.profile,"POSTED",level="LEDGER",app_type=self.kind,refs=refs)
            facts["action_id"]=run.action_id
            b=self.ledger.seal(AuditBundle(run_id=run.run_id,tool_name=self.tool,idempotency_key=ref,
                tier_used="LocalNoCode",outcome="POSTED",evidence_v2=facts,twin_verified=False,reconciliation_rate=None))
            need(b.bundle_sha256 and b.evidence_v2==facts,"PENDING")
            proofs.append(dict(status="POSTED",run_id=run.run_id,action_id=run.action_id,**projection(b)))
        self.guard()
        actual=[b for b in self.ledger.list_bundles() if b.tool_name==self.tool
                and b.evidence_v2["evidence_refs"]["root"]==root]
        need([b.bundle_sha256 for b in actual]==[p["audit_sha256"] for p in proofs],"PENDING")
        for run,proof in reversed(list(zip(runs,proofs,strict=True))):
            run.current.finish(proof)
            need(run.current.phase=="VERIFIED","PENDING")
        entry=self.committed(plan,version)[ref]
        need(entry["value_digest"]==intent.digest(values),"PENDING")
        return entry
