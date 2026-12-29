"""One-shot UI pilots on independently installed, disposable business programs.

Only the isolated acceptance host supplies a target. No process, selector, URL,
authorization, account, tool name or method comes from the operator request.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import logging
from pathlib import Path
import secrets
from threading import Lock
import time
from uuid import uuid4

from filelock import FileLock, Timeout
from packages.openjiuwen_legacy_mcp import desktop_session, intent, operation_store as store
from packages.openjiuwen_legacy_mcp.audit_facts import evidence, projection
from packages.openjiuwen_legacy_mcp.saga_checkpointer import PolicyEngine
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle
from .runtime import Run, WriteGate

TAGS = {"inventory", "staff", "billing", "parts", "stock", "pos"}


class Refused(ValueError):
    pass


def require(condition, code="UNAVAILABLE"):
    if not condition:
        raise Refused(code)


@dataclass(frozen=True)
class Preview:
    token: str
    until: float
    snapshot: str


class BusinessPilot:
    def __init__(self, directory: Path, target, ledger, threshold):
        self.directory = directory.resolve()
        self.db = self.directory / "web_requests.db"
        self.target, self.threshold, self.ledger = target, threshold, ledger
        require(target.tag in TAGS and target.version and target.instance)
        require(ledger.ledger_path.resolve().parent == self.directory)
        self.profile = "pilot-" + target.tag
        self.desktop = target.tag not in {"stock", "pos"}
        self.name = ("desktop:" if self.desktop else "local-web:") + self.profile
        self.tool = ("desktop.auto." if self.desktop else "web.auto.") + self.profile
        self.binding = self._identity()
        self.mutex = Lock()
        self.pending = None
        self.lease = FileLock(str(self.directory / "desktop-interaction.lock"), timeout=0)
        store.migrate(self.db)

    def _identity(self):
        t = self.target
        return intent.digest([t.tag, t.title, t.instance, t.version, t.sample])

    @contextmanager
    def _exclusive(self):
        require(self.mutex.acquire(blocking=False), "PENDING")
        try:
            with self.lease:
                yield
        except Timeout as exc:
            raise Refused("PENDING") from exc
        finally:
            self.mutex.release()

    def _control(self, values):
        t = self.target
        require(self._identity() == self.binding, "TARGET_CHANGED")
        require(type(values) is dict and values.keys() == t.sample.keys()
                and all(type(s) is str and 0 < len(s) <= 128 and s.isprintable()
                        and s == s.strip() for s in values.values()), "INVALID_INPUT")
        amount = t.validate(deepcopy(values))
        require(type(amount) is int and amount >= 0, "INVALID_INPUT")
        ref = t.key(deepcopy(values))
        require(ref and ref == values.get("reference"), "INVALID_INPUT")
        threshold = self.threshold()
        decision = PolicyEngine(threshold).evaluate(self.tool, amount=amount/100)
        require(intent.gate(decision, bound=False) == "ALLOW", "POLICY")
        self.ledger.check_write()
        return intent.identity("local", self.name, "EXECUTE", ref), amount, threshold

    def _audit_complete(self, key, root, digest, rows, expected=None):
        """A valid prefix (including the empty chain) is not a receipt."""
        bundles = [b for b in self.ledger.list_bundles() if
                   (b.evidence_v2 or {}).get("evidence_refs", {}).get("root_run_id") == root]
        if not bundles or len(bundles)>48 or not self.ledger.verify_audit_chain():
            return False
        if expected is not None and len(bundles)!=len(expected):
            return False
        first = bundles[0]
        final = bundles[-1].evidence_v2.get("action_id")
        seen = set()
        subkey = key
        for i,bundle in enumerate(bundles):
            facts = bundle.evidence_v2
            refs = facts["evidence_refs"]
            action = facts.get("action_id")
            proof = dict(status="POSTED",action_id=action,run_id=bundle.run_id,**projection(bundle))
            if (first.run_id!=root or not action or action in seen or not store.verified_web(proof)
                    or bundle.tool_name!=self.tool or bundle.idempotency_key!=key[3]
                    or bundle.outcome!="POSTED" or refs.get("sequence")!=i+1
                    or refs.get("attempt")!=action or refs.get("final_action")!=final
                    or refs.get("origin")!=self.binding or refs.get("request_digest")!=digest
                    or refs.get("readback")!=intent.digest(rows) or refs.get("ticket")!=rows[0]["id"]
                    or not refs.get("scope") or refs.get("before")!=0 or refs.get("after")!=1):
                return False
            if expected is not None:
                if proof!=expected[i]:
                    return False
            else:
                record=store.inspect_operation(self.db,subkey)
                if (not record or record["state"]!="VERIFIED" or record["result"]!=proof
                        or record["action_id"]!=action or record["root_run_id"]!=root
                        or record["evidence_ref"]!=proof["audit_sha256"]):
                    return False
            seen.add(action)
            subkey=intent.identity(key[0],key[1],"EXECUTE_AFTER_"+action,key[3])
        return True

    def _reason(self, key, digest, rows, values):
        # One original document per empty installation. An entry on another
        # reference is never a license to overwrite a previous save.
        prior = store.inspect_operation(self.db, key)
        if prior and prior["digest"] != digest:
            return "CONFLICT"
        if prior and prior["state"] != "VERIFIED":
            return "PENDING"
        if rows:
            if not prior or len(rows)!=1 or not self.target.matches(rows[0],values):
                return "CONFLICT"
            if not self._audit_complete(key,prior["root_run_id"],digest,rows):
                return "PENDING"
            return "DUPLICATE"
        if prior:
            return "PENDING"
        with store.transaction(self.db,initialize=True) as con:
            if con.execute("SELECT 1 FROM operations WHERE k LIKE ? LIMIT 1",
                           ('["local","'+self.name+'",%',)).fetchone():
                return "PENDING"
        return ""

    def _inspect(self, values):
        t = self.target
        out = dict(token="", allowed=False, reason="UNAVAILABLE", reference=values.get("reference",""),
                   amount_minor=0, version=t.version, target=t.title, values=deepcopy(values), existing=0)
        try:
            key, amount, threshold = self._control(values)
            out["amount_minor"] = amount
            digest = intent.digest([self.binding, values, amount])
            rows = t.records()
            require(type(rows) is list)
            out["existing"] = len(rows)
            reason = self._reason(key, digest, rows, values)
            if reason:
                out["reason"] = reason
                return out, None
            # Approval applies only to the synthetic order named at install.
            require(values == t.sample, "POLICY")
            screen = t.observe()
            require(screen and self._control(values) == (key, amount, threshold))
            out.update(allowed=True,reason="")
            return out, (key, amount, threshold, digest, intent.digest([screen, rows, digest, threshold]))
        except Refused as exc:
            out["reason"] = str(exc)
        except Exception as exc:
            # A missing read must never look like an empty, eligible register.
            # Exception messages can contain customer data or the full UI text.
            logging.getLogger(__name__).warning("Pilot preview unavailable (%s)", type(exc).__name__)
            out.update(allowed=False, token="", reason="UNAVAILABLE")
        return out, None

    def preview(self, values):
        with self._exclusive():
            self.pending = None
            out, state = self._inspect(deepcopy(values))
            if state is not None:
                token = secrets.token_hex(32)
                self.pending = Preview(token,time.monotonic()+120,state[-1])
                out["token"] = token
            return out

    def execute(self, values, token, confirmed):
        with self._exclusive():
            pending, self.pending = self.pending, None
            require(confirmed is True and pending and type(token) is str
                    and secrets.compare_digest(token,pending.token) and time.monotonic() < pending.until,
                    "STALE_PREVIEW")
            frozen = deepcopy(values)
            _, state = self._inspect(frozen)
            require(state and state[-1] == pending.snapshot and time.monotonic() < pending.until,"STALE_PREVIEW")
            return self._create(frozen,state)

    def _create(self, values, state):
        target = self.target
        key, amount, threshold, digest, snapshot = state
        root = "pilot_" + uuid4().hex
        when = time.monotonic()
        steps, runs = [], []
        submitted = False
        active = True
        initial = deepcopy(values)
        result = dict(status="UNVERIFIED", verified=False, reference=key[3], ticket="", readback={},
                      before=0, after=0, action_id="",run_id=root,reason="UNAVAILABLE",save_attempts=0,
                      audit_sha256="",steps=steps)

        def guard():
            require(active and time.monotonic()-when < 120 and values == initial)
            require(self._control(values) == (key, amount, threshold), "POLICY")

        def dispatch(name, fn, *, save=False):
            nonlocal submitted
            require(not submitted and len(steps)<48 and name and isinstance(name,str) and type(save) is bool)
            require(not steps or steps[-1]["status"]=="OBSERVED")
            guard()
            predecessor = steps[-1]["action_id"] if steps else ""
            subkey = intent.identity(key[0],key[1],"EXECUTE_AFTER_"+predecessor,key[3]) if predecessor else key
            execution = Run(self.db, root if not steps else "pilot_"+uuid4().hex,root_run_id=root)
            scope = intent.scope(*subkey[1:],plan=[snapshot, digest, name, save, predecessor, len(steps)],
                                 skill=[self.binding, target.version],threshold=threshold)
            require(not execution.claim(subkey,"CREATE",digest if not steps else intent.digest(scope)), "PENDING")
            runs.append(execution)
            row = dict(action_id=execution.action_id,name=name,status="BLOCKED")
            steps.append(row)
            result["action_id"]=execution.action_id
            execution.current.authorize(scope,execution.deadline)
            gate = WriteGate(execution.current,guard)
            gate()
            row["status"]="UNVERIFIED"
            if save:
                submitted=True
                result["save_attempts"]=1
            gate()
            fn()
            guard()
            if not save:
                row["status"]="OBSERVED"

        try:
            guard()
            if self.desktop:
                desktop_session.bind(self.db,key,target.application,root)
            target.enter(deepcopy(values),dispatch,root)
            require(submitted and steps and result["save_attempts"]==1)
            active=False
            target.restart()
            require(self._identity()==self.binding,"TARGET_CHANGED")
            rows = target.records()
            require(type(rows) is list)
            result["after"]=len(rows)
            require(len(rows)==1 and target.matches(rows[0],values),"MISMATCH")
            ticket=rows[0]["id"]
            require(isinstance(ticket,str) and ticket.strip() and self._identity()==self.binding)
            readback=deepcopy(rows[0]["values"])
            expected=dict(initial)
            if target.tag=="pos":
                # Only the till issues the receipt. Keep the local correlation
                # key in result.reference and out of the target's readback.
                expected.pop("reference")
                require(ticket=="1002" and set(expected)=={"cash","clams","crab_cake"},"MISMATCH")
            require(readback==expected and self.ledger.verify_audit_chain(),"MISMATCH")
            proofs=[]
            for run, step in zip(runs,steps,strict=True):
                facts=evidence(run.run_id,self.profile,"POSTED",level="LEDGER",
                    app_type="desktop" if self.desktop else "web",
                    refs=dict(origin=self.binding,request_digest=digest,root_run_id=root,
                              attempt=run.action_id,sequence=len(proofs)+1,operation=step["name"],
                              ticket=ticket,scope=run.current.scope,readback=intent.digest(rows),
                              before=0,after=1,final_action=result["action_id"]))
                facts["action_id"]=run.action_id
                bundle=self.ledger.seal(AuditBundle(run_id=run.run_id,tool_name=self.tool,
                    idempotency_key=key[3],tier_used="IsolatedBusinessPilot",outcome="POSTED",
                    evidence_v2=facts,twin_verified=False,reconciliation_rate=None))
                require(bundle.bundle_sha256 and bundle.evidence_v2==facts)
                proofs.append(dict(status="POSTED",action_id=run.action_id,run_id=run.run_id,**projection(bundle)))
            require(self._control(values)==(key,amount,threshold),"POLICY")
            require(self._audit_complete(key,root,digest,rows,proofs),"PENDING")
            # The root reservation closes last. Incomplete sealing can never
            # expose the original reference as safely reusable.
            for run, proof in reversed(list(zip(runs,proofs,strict=True))):
                run.current.finish(proof)
                require(run.current.phase=="VERIFIED")
            require(self._audit_complete(key,root,digest,rows),"PENDING")
            steps[-1]["status"]="VERIFIED"
            result.update(status="VERIFIED",verified=True,ticket=ticket,readback=readback,
                          reason="",audit_sha256=proofs[-1]["audit_sha256"])
        except Exception as exc:
            result["reason"] = str(exc) if isinstance(exc,Refused) else "UNAVAILABLE"
            for run in reversed(runs):
                if run.current.phase in ("SENDING","AUTHORIZED","RESERVED"):
                    run.current.finish(dict(status="UNVERIFIED",run_id=run.run_id,action_id=run.action_id))
        finally:
            active=False
        return result
