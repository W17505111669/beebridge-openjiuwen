"""Office no-code workspace. All target access occurs on one owner thread."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import json
import logging
import re
import secrets
import time

from filelock import FileLock
from packages.openjiuwen_legacy_mcp import intent
from packages.openjiuwen_legacy_mcp.storage_utils import atomic_write_json
from .nocode_receipts import Journal, uid
from . import nocode_adapter as adapters
from . import nocode_rules as rules
from .nocode_rules import need, norm, fields_of

log=logging.getLogger(__name__)
REQUESTS={
    "open":"app confirmed","scan":"","reset":"confirmed","edit":"steps",
    "record":"id role name value confirmed","publish":"table columns reference confirmed",
    "preview":"rows","execute":"token confirmed","recheck":"",
    "assist":"mode confirmed",
}


def result(status, ref, values, **details):
    return dict(dict(status=status,reason="" if status=="VERIFIED" else status,reference=ref,
                readback={},values=values,action_id="",run_id="",audit_sha256="",verified=False),**details)


class Studio:
    def __init__(self,root,provider,ledger,threshold):
        self.root=Path(root).resolve()
        self.root.mkdir(parents=True,exist_ok=True)
        need(ledger.ledger_path.resolve().parent==self.root)
        self.provider,self.ledger,self.threshold=provider,ledger,threshold
        self.lease=FileLock(str(self.root/"desktop-interaction.lock"),timeout=0)
        self.driver=self.app=self.pending=None
        self.rev=uid()

    def close(self):
        self.pending=None
        if self.driver is not None:
            old,self.driver=self.driver,None
            old.close()

    def _catalog(self):
        return [dict(a,published=(self.root/a["id"]/"plan.json").exists()) for a in self.provider.catalog()]

    def status(self):
        if self.driver and self.plan and self.app["kind"]=="desktop" and self.stage=="ready":
            try:
                self._source()
                if self.history:
                    self._lookup(self.driver.scan())
            except Exception as exc:
                log.warning("No-code status changed (%s)",type(exc).__name__)
                self._degrade()
        return dict(enabled=True,apps=self._catalog(),state=self._state() if self.driver else None)

    def _degrade(self):
        self.pending=None
        self.stage,self.note="blocked","PENDING"
        self.screen=dict(title="",controls=[],tables=[])
        self.history=[result("UNVERIFIED",r["reference"],{},run_id=r["run_id"]) for r in self.history]
        self.rev=uid()

    def _state(self):
        screen=self.screen
        plan=self.plan
        fields=[dict(s,column=plan["columns"][i] if plan else -1,
                     reference=bool(plan and plan["reference"]==i)) for i,s in enumerate(fields_of(self.steps))]
        extra={}
        if self.app["kind"]=="desktop":
            if self.stage=="map" and not self.note:
                proposal=adapters.propose(self.origin,screen,self.steps,self.sample,self.app)
                if proposal:extra["proposal"]=proposal
            if plan:
                good=self.stage=="ready" and all(h["verified"] for h in self.history)
                extra["adapter"]=dict(verified=good and bool(self.history),mode=plan.get("mode","record"),
                                      lines=plan.get("lines",1),proof=plan.get("proof",self.version),
                                      checks=len(self.history) if good else 0)
        return deepcopy(dict(rev=self.rev,app=self.app["id"],title=screen["title"],stage=self.stage,**extra,
                    version=self.version,steps=self.steps,fields=fields,table=plan["table"] if plan else "",
                    history=self.history,tables=screen["tables"],controls=screen["controls"] if self.stage=="teach" else [],
                    note=self.note or screen.get("note","")))

    def command(self,data):
        with self.lease:
            action=data.get("action")
            need(type(action) is str and action in REQUESTS)
            expected=set(REQUESTS[action].split())|{"action"}
            if action=="record" and "blank" in data:
                expected.add("blank")
            if action=="publish" and "proposal" in data:
                expected.add("proposal")
            if action!="open":
                need(self.driver and data.get("rev")==self.rev,"STALE")
                expected.add("rev")
            need(set(data)==expected)
            if "confirmed" in expected:
                need(data["confirmed"] is True,"CONFIRM")
            if action!="execute":
                self.pending=None
            if action=="open":
                self._open(data["app"])
            else:
                try:
                    self._source()
                except Exception as exc:
                    if self.plan:self._degrade()
                    raise ValueError("TARGET_CHANGED") from exc
                if action=="assist":
                    from .nocode_vision import observe
                    need(self.stage=="teach")
                    assist=observe(self.driver,self.screen,data["mode"])
                    self.rev=uid()
                    return dict(state=self._state(),assist=assist)
                if action=="reset":
                    need(self.stage in ("teach","map") and not self.plan)
                    self._teach()
                elif action in ("scan","recheck"):
                    if action=="recheck":
                        need(self.plan)
                        try:
                            self.driver.restart()
                        except Exception as exc:
                            self._degrade()
                            raise ValueError("PENDING") from exc
                    self._refresh()
                elif action=="record":
                    self._record(data)
                elif action=="edit":
                    self._edit(data["steps"])
                elif action=="publish":
                    self._publish(data)
                elif action=="preview":
                    preview=self._preview(data["rows"])
                    return dict(state=self._state(),preview=preview)
                elif action=="execute":
                    rows=self._execute(data["token"])
                    return dict(state=self._state(),results=rows)
            self.rev=uid()
            return dict(state=self._state())

    def _source(self):
        need([a for a in self.provider.catalog() if a["id"]==self.app["id"]]==[self.app],"TARGET_CHANGED")
        if self.plan:
            need(self._read()==self.plan and self.version==intent.digest([self.app,self.plan]),"TARGET_CHANGED")

    def _read(self):
        obj=json.loads(self.file.read_text("utf8"))
        need(intent.digest([self.app,obj["plan"]])==obj["version"],"TARGET_CHANGED")
        return obj["plan"]

    def _open(self,key):
        need(type(key) is str and re.fullmatch("[0-9a-f]{64}",key))
        apps=[a for a in self.provider.catalog() if a["id"]==key]
        need(len(apps)==1 and apps[0]["kind"] in {"desktop","web"})
        self.close()
        self.app=apps[0]
        self.journal=Journal(self.root,self.ledger,self.app)
        self.folder=self.root/key
        self.folder.mkdir(exist_ok=True)
        need(self.folder.resolve()==self.folder)
        self.file=self.folder/"plan.json"
        self.marker=self.folder/"dispatch.json"
        self.plan=None
        self.version=self.note=""
        self.history=[]
        if self.file.exists():
            self.plan=self._read()
            self.version=intent.digest([self.app,self.plan])
            self.steps=self.plan["steps"]
            self.stage="ready"
            self._launch("workspace")
            self._refresh()
        else:
            need(not self.marker.exists() and not self.journal.rows() and not (self.folder/"workspace").exists(),"PENDING")
            self._teach()

    def _launch(self,name):
        self.close()
        self.screen=dict(title="",controls=[],tables=[])
        self.driver=self.provider.create(self.app,self.folder/name)
        try:
            self.screen=self.driver.scan()
        except Exception:
            self.close()
            raise

    def _teach(self):
        self.stage="teach"
        self.steps=[]
        self.sample={}
        self.note=""
        self._launch("practice-"+uid())
        self.origin=deepcopy(self.screen)

    def _refresh(self):
        if not self.plan:
            self.screen=self.driver.scan()
            return
        try:
            self.screen=self.driver.scan()
            need(self.stage=="ready","PENDING")
            _,seen,committed=self._lookup(self.screen)
            self.history=[result("VERIFIED",seen[ref][self.plan["key"]],seen[ref],readback=seen[ref],verified=True,
                       **{k:v for k,v in receipt.items() if k!="value_digest"}) for ref,receipt in committed.items()]
        except Exception as exc:
            log.warning("No-code ledger needs review (%s)",type(exc).__name__)
            self.stage,self.note="blocked","PENDING"
            self.history=[]
            for path in [*sorted(self.folder.glob("nc_*.json")),self.marker]:
                if path.is_file():
                    pending=json.loads(path.read_text("utf8"))
                    reference=pending["reference"]
                    run=pending["run_id"] if path==self.marker else path.stem
                    original=next((json.loads(r["k"])[3] for r in self.journal.rows()
                                   if r["root_run_id"]==run and json.loads(r["k"])[2]=="EXECUTE"),None)
                    if original!=norm(reference):reference=original or ""
                    self.history.append(result("UNVERIFIED",reference,{},run_id=run))

    def _lookup(self,screen):
        need(screen["title"]==self.plan["window"],"TARGET_CHANGED")
        need(not self.marker.exists(),"PENDING")
        table=rules.get_table(screen,self.plan["table"])
        seen=adapters.index(self.plan,table)
        committed=self.journal.committed(self.plan,self.version,table=table)
        if self.plan.get("cold_checks")==2:
            need(adapters.side_tables(screen,self.plan["table"])==self.plan["side"],"MISMATCH")
            if not committed:
                need(adapters.signature(table)==self.plan["baseline"],"MISMATCH")
        need({p.stem for p in self.folder.glob("nc_*.json")}=={r["run_id"] for r in committed.values()},"PENDING")
        for ref,receipt in committed.items():
            need(ref in seen and intent.digest(seen[ref])==receipt["value_digest"],"PENDING")
            run=receipt["run_id"]
            record=json.loads((self.folder/(run+".json")).read_text("utf8"))
            need(record==dict(run_id=run,reference=seen[ref][self.plan["key"]],digest=receipt["value_digest"]),"PENDING")
        return table,seen,committed

    def _guard(self,limit,steps,values):
        self._source()
        need(limit==self.threshold(),"POLICY")
        rules.validate(steps,values,limit,self.journal.tool)
        self.journal.guard()

    def _action(self,step,values,gate,steps):
        value=values[step["name"]] if step["role"]=="field" else ""
        screen=self.driver.scan()
        need(screen==self.screen and rules.shape(screen)==step["shape"],"TARGET_CHANGED")
        original=rules.control(screen,step["id"])
        need(dict(rules.identify(original,step["role"],step["name"],value),shape=step["shape"])==step,"TARGET_CHANGED")
        if step["role"]=="save":
            mapped={s["id"]:s for s in fields_of(steps)}
            for c in screen["controls"]:
                if c["id"] in mapped:
                    need(c["value"]==values[mapped[c["id"]]["name"]],"MISMATCH")
                elif c["kind"]!="button" and c["value"]:
                    need(not re.search(r"\d",c["value"]) and
                         not re.search("price|qty|quantity|total|cost|单价|数量|金额",norm(c["label"])),"POLICY")
        gate()
        gate()
        self.driver.perform(step["id"],value)
        self.screen=self.driver.scan()
        if step["role"]=="field":
            need(rules.control(self.screen,step["id"])["value"]==value,"MISMATCH")

    def _check_fields(self,steps,values):
        live=self.driver.scan()
        for s in fields_of(steps):
            c=rules.control(live,s["id"])
            need(c["value"]==values[s["name"]],"MISMATCH")

    def _practice(self,steps,values):
        limit=self.threshold()
        def guard():
            self._guard(limit,steps,values)
        guard()
        for s in steps:
            runs=[]
            try:
                if s["role"]=="save":
                    self._check_fields(steps,values)
                self.journal.effect(runs,"",self.rev,values,s,limit,guard,lambda gate:self._action(s,values,gate,steps),teaching=True)
            finally:
                # A practice gesture is never a business receipt.
                self.journal.freeze(runs)

    def _record(self,data):
        need(self.stage=="teach")
        need(self.driver.scan()==self.screen,"TARGET_CHANGED")
        role,name,value=data["role"],data["name"],data["value"]
        source=rules.control(self.screen,data["id"])
        if "cell" in source:
            need(self.app["kind"]=="desktop" and source["value"]=="" and data.get("blank") is True,"CONFIRM")
        else:
            need("blank" not in data)
        step=rules.identify(source,role,name,value)
        step["shape"]=rules.shape(self.screen)
        steps=self.steps+[step]
        sample=dict(self.sample)
        if role=="field":sample[name]=value
        rules.validate(steps,sample,self.threshold(),self.journal.tool)
        if role=="save":
            need(len(sample)>0 and any(t["complete"] is True for t in self.origin["tables"]),"INCOMPLETE")
            mapped={s["id"] for s in fields_of(steps)}
            need(all(c["id"] in mapped for c in self.screen["controls"] if "cell" in c),"INCOMPLETE")
        if role=="open":
            need(not self.sample or re.search(r"row|line|明细|加行|下一步|next",norm(step["label"])),"POLICY")
        try:
            if role=="save":
                self._check_fields(steps,sample)
                self.driver.restart()
                restart=self.driver.scan()
                need(restart==self.origin,"EARLY_SAVE")
                self.screen=restart
                self._practice(steps,sample)
                self.driver.restart()
                self.screen=self.driver.scan()
                self.stage="map"
            else:
                self._practice([step],{name:value} if role=="field" else {})
            self.steps,self.sample=steps,sample
            self.note=""
        except Exception:
            self.stage,self.note="map","UNVERIFIED"
            self.rev=uid()
            raise

    def _edit(self,items):
        need(self.stage=="teach" and type(items) is list and len(items)<=len(self.steps))
        new=[]
        sample={}
        for item in items:
            need(type(item) is dict and set(item)=={"name","index"} and type(item["index"]) is int
                 and 0<=item["index"]<len(self.steps))
            step=self.steps[item["index"]]
            new.append(dict(step,name=item["name"]))
            if step["role"]=="field":sample[item["name"]]=self.sample[step["name"]]
            else:need(not sample or re.search(r"row|line|明细|加行|下一步|next",norm(step["label"])),"POLICY")
        if new:rules.validate(new,sample,self.threshold(),self.journal.tool)
        self._teach()
        self.rev=uid()
        if new:
            try:
                self._practice(new,sample)
                self.steps,self.sample=new,sample
            except Exception:
                self.stage,self.note="map","UNVERIFIED"
                raise

    def _publish(self,data):
        need(self.stage=="map" and not self.note and self.steps[-1]["role"]=="save")
        need(self.driver.scan()==self.screen and not self.file.exists(),"TARGET_CHANGED")
        key=data["table"]
        before=rules.get_table(self.origin,key)
        after=rules.get_table(self.screen,key)
        if "proposal" in data:
            desc=adapters.propose(self.origin,self.screen,self.steps,self.sample,self.app)
            need(desc and data["proposal"]==desc["proof"] and data["table"]==desc["table"]
                 and type(data["reference"]) is int and data["reference"]==desc["reference"]
                 and type(data["columns"]) is list and all(type(v) is int for v in data["columns"])
                 and data["columns"]==desc["columns"],"STALE")
            plan=adapters.build(before,after,self.steps,self.sample,self.app,desc)
        else:
            plan=rules.mapping(before,after,self.steps,self.sample,data["reference"],data["columns"])
        adapters.reconcile(plan,before,after,self.sample)
        if self.app["kind"]=="desktop":
            adapters.bind(plan,self.origin,self.screen,self.sample)
            plan["cold_checks"]=2
            plan["policy"]=self.app.get("policy","structured")
            plan["window"]=self.origin["title"]
            self.driver.restart()
            observed=self.driver.scan()
            adapters.verify_readback(plan,self.screen,observed)
            self.screen=observed
        self._guard(self.threshold(),self.steps,self.sample)
        plan["window"]=self.origin["title"]
        version=intent.digest([self.app,plan])
        atomic_write_json(self.file,dict(version=version,plan=plan))
        self._open(self.app["id"])

    def _preview(self,rows):
        need(self.stage=="ready" and type(rows) is list and 0<len(rows)<=100)
        self._refresh()
        need(self.stage=="ready","PENDING")
        table,seen,registered=self._lookup(self.screen)
        need(self.screen["title"]==self.plan["window"],"TARGET_CHANGED")
        limit=self.threshold()
        output=[]
        batch={}
        for values in rows:
            need(type(values) is dict)
            ref=values.get(self.plan["key"],"")
            status="READY"
            try:
                self._guard(limit,self.steps,values)
                need(rules.valid(ref,64))
                key=norm(ref)
                need(self.plan.get("demo_key")!=intent.digest(key),"INVALID")
                if key in seen:
                    status=("DUPLICATE" if key in registered else "EXISTING") if seen[key]==values else "CONFLICT"
                if key in batch:
                    status="DUPLICATE" if batch[key]==values else "CONFLICT"
                batch[key]=values
            except ValueError as exc:
                status="POLICY" if str(exc)=="POLICY" else "INVALID"
            output.append(dict(reference=ref,values=values,status=status,reason="" if status=="READY" else status))
        statuses={row["status"] for row in output}
        token=""
        self.rev=uid()
        if "READY" in statuses and statuses<={"READY","DUPLICATE","EXISTING"}:
            token=secrets.token_hex(32)
            self.pending=(token,time.monotonic()+120,deepcopy(output),deepcopy(self.screen),limit,self.version)
        return dict(token=token,expires=120,rows=deepcopy(output))

    def _execute(self,token):
        pending,self.pending=self.pending,None
        need(self.stage=="ready" and pending and type(token) is str and secrets.compare_digest(token,pending[0])
             and time.monotonic()<pending[1] and self.version==pending[5],"STALE")
        _,_,rows,initial,limit,_=pending
        need(limit==self.threshold() and self.driver.scan()==initial,"STALE")
        out=[]
        stopped=False
        for row in rows:
            values=row["values"]
            ref=row["reference"]
            if stopped or row["status"]!="READY":
                out.append(result("STOPPED" if stopped else row["status"],ref,values))
                continue
            try:
                out.append(self._one(values,limit))
            except Exception as exc:
                log.warning("No-code operation stopped (%s)",type(exc).__name__)
                stopped=True
                self.stage,self.note="blocked","PENDING"
                marker=json.loads(self.marker.read_text("utf8")) if self.marker.exists() else {}
                out.append(result("UNVERIFIED",ref,values,run_id=marker.get("run_id","")))
        self._refresh()
        if self.stage!="ready":
            out=[result("UNVERIFIED",r["reference"],r["values"],run_id=r["run_id"])
                 if r["verified"] else r for r in out]
        self.rev=uid()
        return out

    def _one(self,values,limit):
        ref=norm(values[self.plan["key"]])
        runs=[]
        def guard():
            self._guard(limit,self.steps,values)
        guard()
        screen=self.driver.scan()
        need(screen["title"]==self.plan["window"] and screen==self.screen,"TARGET_CHANGED")
        table,seen,_=self._lookup(screen)
        need(self.plan.get("demo_key")!=intent.digest(ref),"INVALID")
        need(ref not in seen,"CONFLICT")
        need(not self.marker.exists(),"PENDING")
        reservation=uid()
        atomic_write_json(self.marker,dict(reference=values[self.plan["key"]],run_id=reservation,digest=intent.digest(values)))
        try:
            for step in self.steps:
                if step["role"]=="save":
                    self._check_fields(self.steps,values)
                def perform(gate):
                    current=self.driver.scan()
                    need(current==self.screen,"TARGET_CHANGED")
                    if any(t["id"]==table["id"] for t in current["tables"]):
                        need(rules.get_table(current,table["id"])==table,"EARLY_SAVE")
                    self._action(step,values,gate,self.steps)
                self.journal.effect(runs,ref,self.version,values,step,limit,guard,perform,reservation=reservation)
            need(self.steps[-1]["role"]=="save")
            self.driver.restart()
            self.screen=self.driver.scan()
            need(self.screen["title"]==self.plan["window"],"TARGET_CHANGED")
            new=rules.get_table(self.screen,self.plan["table"])
            actual=adapters.reconcile(self.plan,table,new,values)
            if self.plan.get("cold_checks")==2:
                self.driver.restart()
                observed=self.driver.scan()
                new=adapters.verify_readback(self.plan,self.screen,observed)
                self.screen=observed
                actual=adapters.reconcile(self.plan,table,new,values)
            guard()
            receipt=self.journal.finish(runs,self.plan,self.version,ref,actual,table["rows"],new["rows"])
            self.marker.rename(self.folder/(receipt["run_id"]+".json"))
            return result("VERIFIED",values[self.plan["key"]],values,readback=actual,verified=True,
                          **{k:v for k,v in receipt.items() if k!="value_digest"})
        finally:
            self.journal.freeze(runs)
