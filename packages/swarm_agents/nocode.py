"""Office no-code workspace. All target access occurs on one owner thread."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import json
import logging
import re
import secrets
from threading import Lock
import time

from filelock import FileLock
from packages.openjiuwen_legacy_mcp import intent
from packages.openjiuwen_legacy_mcp.storage_utils import atomic_write_json
from .nocode_receipts import Journal, uid
from . import nocode_adapter as adapters
from . import nocode_rules as rules
from .nocode_completion import inspect_form,reference_column,draft_matches,allowed_navigation
from .nocode_rules import need, norm, fields_of

log=logging.getLogger(__name__)
REQUESTS={
    "open":"app confirmed","scan":"","reset":"confirmed","edit":"steps",
    "record":"id role name value confirmed","publish":"table columns reference confirmed",
    "preview":"rows","execute":"token confirmed","recheck":"",
    "assist":"mode confirmed",
    "vision_frame":"confirmed",
    "lookup":"id confirmed",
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
        self._stop_lock=Lock()
        self._stop_rev=None
        self._cua_trace=[]
        self.route=self.book=self.teaching_save=None
        self.button_trace=[]

    def _private_input(self):
        return bool(self.app and self.app["kind"]=="desktop" and getattr(self.provider,"private_input",False) is True
                    and re.fullmatch("BeeStudio_[a-f0-9]{32}",getattr(self.provider,"desktop","") or ""))

    def _check_transport(self,steps):
        text=any(s.get("cua") for s in steps)
        click=self.route or any(s.get("commit_cua") for s in steps)
        if not text and not click:
            return
        from packages.openjiuwen_legacy_mcp.private_cua import preflight, CuaRefused
        need(self._private_input() and (not text or callable(getattr(self.driver,"perform_cua",None)))
             and (not click or callable(getattr(self.driver,"perform_button",None))),"POLICY")
        try:
            preflight()
        except CuaRefused:
            raise ValueError("POLICY") from None

    def request_stop(self, rev):
        """Only latch this revision. Never touch the driver from the HTTP thread."""
        with self._stop_lock:
            need(type(rev) is str and rev==self.rev and self.driver is not None
                 and self.stage=="ready","STALE")
            self._stop_rev=rev
        return {"stop_requested":True}

    def _stopping(self):
        with self._stop_lock:
            return self._stop_rev==self.rev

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
        self.book=None
        self.stage,self.note="blocked","PENDING"
        self.screen=dict(title="",controls=[],tables=[])
        self.history=[result("UNVERIFIED",r["reference"],{},run_id=r["run_id"]) for r in self.history]
        self.rev=uid()

    def _state(self):
        screen=self._project(self.screen)
        plan=self.plan
        fields=[dict(s,column=plan["columns"][i] if plan else -1,
                     reference=bool(plan and plan["reference"]==i)) for i,s in enumerate(fields_of(self.steps))]
        extra={}
        if self._private_input():
            extra.update(private_input=True,cua_trace=self._cua_trace[-100:])
            extra["button_trace"]=self.button_trace[-100:]
            if self.route:
                extra["ledger_route"]=dict(label=self.route["label"],checked=self.book is not None,
                                           table_count=len(self.book or []))
            if self.teaching_save:
                extra["teaching_save"]=self.teaching_save
            if self.stage=="teach":
                extra["completion"]=inspect_form(screen,self.steps,self.sample,origin=self.origin)
        if self.app["kind"]=="desktop":
            if self.stage=="map" and not self.note:
                proposal=adapters.propose(self.origin,screen,self.steps,self.sample,self.app)
                if proposal:
                    extra["proposal"]=proposal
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
            if action=="lookup" and "follow" in data:
                need(data["follow"] is True and self._private_input(),"POLICY")
                expected.add("follow")
            if action=="record" and "blank" in data:
                expected.add("blank")
            if action=="record" and "cua" in data:
                need(data["cua"] is True and self._private_input(),"POLICY")
                expected.add("cua")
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
                    if self.plan:
                        self._degrade()
                    raise ValueError("TARGET_CHANGED") from exc
                if action=="vision_frame":
                    from packages.openjiuwen_legacy_mcp.desktop_candidates import snapshot
                    need(self.stage=="teach" and self.app["kind"]=="desktop" and not self.sample,"POLICY")
                    return dict(snapshot(self.driver, self.screen, [self.app["id"], self.rev],
                                         allow_layout=self._private_input()), app=self.app["id"])
                if action=="assist":
                    from .nocode_vision import observe
                    need(self.stage=="teach")
                    assist=observe(self.driver,self.screen,data["mode"])
                    self.rev=uid()
                    return dict(state=self._state(),assist=assist)
                if action=="lookup":
                    self._enroll(data["id"],follow=data.get("follow",False))
                elif action=="reset":
                    need(self.stage in ("teach","map") and not self.plan)
                    self._teach()
                elif action in ("scan","recheck"):
                    if action=="recheck":
                        need(self.plan)
                        try:
                            self._cold()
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
                    try:
                        rows=self._execute(data["token"])
                    except Exception:
                        # A failed preflight also consumes the preview. The
                        # next serialized status read must retire its revision.
                        self.rev=uid()
                        raise
                    return dict(state=self._state(),results=rows)
            self.rev=uid()
            return dict(state=self._state())

    def _source(self):
        need([a for a in self.provider.catalog() if a["id"]==self.app["id"]]==[self.app],"TARGET_CHANGED")
        if self.plan:
            need(self._read()==self.plan and self.version==intent.digest([self.app,self.plan]),"TARGET_CHANGED")
            if any(f.get("identifier_column") or f.get("contact_only") for f in fields_of(self.steps)):
                adapters.check_headers(self.plan)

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
        self._cua_trace=[]
        self.route=self.book=self.teaching_save=None
        self.button_trace=[]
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
            self.route=self.plan.get("route")
            if self.route and not self.marker.exists():
                try:
                    self._read_route()
                except Exception:
                    self._degrade()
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
        self.route=self.book=self.teaching_save=None
        self.stage="teach"
        self.steps=[]
        self.sample={}
        self.note=""
        self._launch("practice-"+uid())
        self.origin=deepcopy(self.screen)
        self.landing=deepcopy(self.screen)

    def _project(self,screen):
        if not self.route or self.book is None or self.stage=="blocked":
            return screen
        return dict(screen,tables=self.book)

    def _cold(self):
        self.driver.restart()
        self.screen=self.driver.scan()
        if self.route:
            self._read_route()
        return self._project(self.screen)

    def _enroll(self,ident,*,follow=False):
        need(self._private_input() and self.stage=="teach" and not self.steps and not self.sample
             and not self.plan and not self.route,"POLICY")
        need(self.driver.scan()==self.landing==self.screen,"TARGET_CHANGED")
        report=inspect_form(self.screen,[],{})
        need(ident and ident==report["lookup_id"],"POLICY")
        c=rules.control(self.screen,ident)
        self.route=dict(id=ident,label=c["label"],shape=rules.shape(self.screen))
        if follow:
            self.route["follow"]=True
        try:
            self._read_route()
            first=deepcopy(self.book)
            self._read_route()
            need(first==self.book,"MISMATCH")
            self.origin=deepcopy(self._project(self.screen))
        except Exception:
            self.route=self.book=None
            self.stage,self.note="map","UNVERIFIED"
            self.rev=uid()
            raise

    def _click(self,step,gate):
        event=dict(action_id=gate.action_id,control=step["id"],role=step["role"],tools=[])
        self.button_trace.append(event)
        self.driver.perform_button(step["id"],step["role"],desktop=self.provider.desktop,gate=gate,
                                   stopped=self._stopping,trace=event["tools"])
        need(event["tools"]==["click"],"MISMATCH")

    def _read_route(self):
        """Follow a bound, read-only button on a clean landing, then restore by restart."""
        self.book=None
        try:
            self._visit_register()
        except Exception:
            self.pending=None
            if self.plan:
                self._degrade()
            raise

    def _visit_register(self):
        self._check_transport([])
        landing=self.driver.scan()
        route=self.route
        need(landing==self.screen and rules.shape(landing)==route["shape"],"TARGET_CHANGED")
        c=rules.control(landing,route["id"])
        need(c["kind"]=="button" and c["label"]==route["label"] and rules.button(c["label"],"lookup")
             and inspect_form(landing,[],{})["lookup_id"]==c["id"],"POLICY")
        need(not any(f["value"] for f in landing["controls"] if f["kind"]=="text" and f["enabled"]),"POLICY")
        runs=[]
        step=dict(role="lookup",id=c["id"],label=c["label"],shape=route["shape"])
        def guard():
            self._source()
            self.journal.guard()
            need(self._private_input() and not self._stopping(),"PENDING")
        def advance(screen,step):
            def perform(gate):
                need(self.driver.scan()==screen,"TARGET_CHANGED")
                gate()
                self._click(step,gate)
            self.journal.effect(runs,"",self.rev,{},step,self.threshold(),guard,perform,teaching=True)
            page=self.driver.scan()
            need(page==self.driver.scan() and not rules.risk(page["title"]),"INCOMPLETE")
            return page
        guard()
        try:
            page=advance(landing,step)
            if route.get("follow") is True:
                from .nocode_pages import walk
                need(not self.plan or ("links" in route and "pager" in route),"TARGET_CHANGED")
                page=walk(page,route,advance)
            else:
                need(not any(c["kind"]=="button" and c["enabled"] and rules.button(c["label"],"page")
                             for c in page["controls"]),"INCOMPLETE")
            need(page["tables"],"INCOMPLETE")
            for t in page["tables"]:
                need(rules.get_table(page,t["id"])["headers"],"INCOMPLETE")
            identity=intent.digest([page["title"],[(t["id"],t["headers"]) for t in page["tables"]]])
            need(route.get("page",identity)==identity,"TARGET_CHANGED")
            # Neither losing the original register nor replacing an unrelated
            # side table is a successful lookup.
            for t in landing["tables"]:
                need(t["complete"] and any(t==v for v in page["tables"]),"MISMATCH")
            self.driver.restart()
            need(self.driver.scan()==landing,"TARGET_CHANGED")
            if "page" not in route:
                need(not self.plan,"TARGET_CHANGED")
                route["page"]=identity
            self.book=deepcopy(page["tables"])
        finally:
            self.journal.freeze(runs)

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
            self.book=self.pending=None
            self.stage,self.note="blocked","PENDING"
            self.history=[]
            for path in [*sorted(self.folder.glob("nc_*.json")),self.marker]:
                if path.is_file():
                    pending=json.loads(path.read_text("utf8"))
                    reference=pending["reference"]
                    run=pending["run_id"] if path==self.marker else path.stem
                    original=next((json.loads(r["k"])[3] for r in self.journal.rows()
                                   if r["root_run_id"]==run and json.loads(r["k"])[2]=="EXECUTE"),None)
                    if original!=norm(reference):
                        reference=original or ""
                    self.history.append(result("UNVERIFIED",reference,{},run_id=run))

    def _lookup(self,screen):
        screen=self._project(screen)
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
        self._check_transport(steps)
        self.journal.guard()

    def _action(self,step,values,gate,steps):
        value=values[step["name"]] if step["role"]=="field" else ""
        screen=self.driver.scan()
        need(screen==self.screen and rules.shape(screen)==step["shape"],"TARGET_CHANGED")
        original=rules.control(screen,step["id"])
        if self._private_input() and step["role"]=="open":
            need(allowed_navigation(original,screen),"POLICY")
        expected=dict(rules.identify(original,step["role"],step["name"],value),shape=step["shape"])
        if "cua" in step:
            need(self._private_input() and step["cua"] is True and original["kind"]=="text"
                 and original["value"]=="" and "cell" not in original and step["role"]=="field","POLICY")
            expected["cua"]=True
            if "identifier_column" in step:
                column=reference_column(original,self.origin if not self.plan else self._project(self._before))
                need(column and column==step["identifier_column"],"POLICY")
                expected["identifier_column"]=column
        if step.get("commit_cua"):
            need(step["role"]=="save" and self._private_input(),"POLICY")
            expected["commit_cua"]=True
        need(expected==step,"TARGET_CHANGED")
        if step["role"]=="save":
            if self._private_input():
                report=inspect_form(screen,steps,values,origin=self.origin if not self.plan else self._project(self._before))
                need(report["can_save"] and report["save_id"]==step["id"],"INCOMPLETE")
            mapped={s["id"]:s for s in fields_of(steps)}
            for c in screen["controls"]:
                if c["id"] in mapped:
                    need(c["value"]==values[mapped[c["id"]]["name"]],"MISMATCH")
                elif c["kind"]!="button" and c["value"]:
                    need(not re.search(r"\d",c["value"]) and
                         not re.search("price|qty|quantity|total|cost|单价|数量|金额",norm(c["label"])),"POLICY")
        gate()
        gate()
        # Once issued we still collect the result; only a future dispatch is stopped.
        need(not self._stopping(),"PENDING")
        if step.get("commit_cua"):
            self._click(step,gate)
        elif step.get("cua"):
            evidence=dict(action_id=gate.action_id,control=step["id"],tools=[],verified=False)
            self._cua_trace.append(evidence)
            self.driver.perform_cua(step["id"],value,desktop=self.provider.desktop,
                                    gate=gate,stopped=self._stopping,trace=evidence["tools"])
            need(evidence["tools"]==["click","type_text"],"MISMATCH")
        else:
            self.driver.perform(step["id"],value)
        if step["role"]=="save" and self.teaching_save is not None and not self.plan:
            self.teaching_save.update(dispatched=True,reason="READBACK_PENDING")
        try:
            self.screen=self.driver.scan()
        except ValueError as exc:
            # Only after an acknowledged, one-shot commit in an isolated copy.
            # Do not accept a dialog, repeat the action or trust the old form.
            # The caller immediately reopens the copy for independent evidence.
            if (not step.get("commit_cua") or not self._private_input() or
                    str(exc) not in ("native_unexpected_dialog","native_unsafe")):
                raise
            self.button_trace[-1]["after_click"]=str(exc)
            self.screen=dict(title="",controls=[],tables=[])
            return
        if step["role"]=="field":
            need(rules.control(self.screen,step["id"])["value"]==value,"MISMATCH")
            if step.get("cua"):
                evidence["verified"]=True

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
        if self._private_input() and role=="open":
            need(allowed_navigation(source,self.screen),"POLICY")
        if "cell" in source:
            need(self.app["kind"]=="desktop" and source["value"]=="" and data.get("blank") is True,"CONFIRM")
        else:
            need("blank" not in data)
        step=rules.identify(source,role,name,value)
        if role=="save" and self._private_input() and getattr(self.driver,"button_capable",lambda _:False)(step["id"]):
            step["commit_cua"]=True
        if data.get("cua"):
            from packages.openjiuwen_legacy_mcp.desktop_candidates import message_area
            need(role=="field" and source["kind"]=="text" and source["value"]=="" and
                 "cell" not in source and not message_area(source["label"]),"POLICY")
            step["cua"]=True
            column=reference_column(source,self.origin)
            if column and rules.norm(column)==rules.norm(name) and re.fullmatch(r"[0-9]{1,12}",value):
                step["identifier_column"]=column
        step["shape"]=rules.shape(self.screen)
        steps=self.steps+[step]
        sample=dict(self.sample)
        if role=="field":
            sample[name]=value
        rules.validate(steps,sample,self.threshold(),self.journal.tool)
        if role=="save":
            if self._private_input():
                report=inspect_form(self.screen,steps,sample,origin=self.origin)
                need(report["can_save"] and report["save_id"]==step["id"],"INCOMPLETE")
            need(len(sample)>0 and any(t["complete"] is True for t in self.origin["tables"]),"INCOMPLETE")
            mapped={s["id"] for s in fields_of(steps)}
            need(all(c["id"] in mapped for c in self.screen["controls"] if "cell" in c),"INCOMPLETE")
        if role=="open":
            need(not self.sample or re.search(r"row|line|明细|加行|下一步|next",norm(step["label"])),"POLICY")
        try:
            if role=="save":
                self.teaching_save=dict(dispatched=False,observed=False,persisted=False,checks=0,reason="UNVERIFIED")
                self._check_fields(steps,sample)
                restart=self._cold()
                need(restart==self.origin,"EARLY_SAVE")
                self._practice(steps,sample)
                self.teaching_save["observed"]=bool(adapters.propose(self.origin,self.screen,steps,sample,self.app))
                first=self._cold()
                mapped=adapters.propose(self.origin,first,steps,sample,self.app)
                self.teaching_save.update(checks=1,reason="MISMATCH" if first["tables"]!=self.origin["tables"] else "NO_DELTA")
                if mapped:
                    self.teaching_save.update(reason="READBACK_PENDING")
                self.stage="map"
            else:
                self._practice([step],{name:value} if role=="field" else {})
            self.steps,self.sample=steps,sample
            self.note=""
        except Exception:
            if role=="save" and self.teaching_save:
                self.teaching_save["reason"]="UNVERIFIED"
            self.stage,self.note="map","UNVERIFIED"
            self.rev=uid()
            raise

    def _edit(self,items):
        need(self.stage=="teach" and type(items) is list and len(items)<=len(self.steps))
        route=self.route
        new=[]
        sample={}
        for item in items:
            need(type(item) is dict and set(item)=={"name","index"} and type(item["index"]) is int
                 and 0<=item["index"]<len(self.steps))
            step=self.steps[item["index"]]
            new.append(dict(step,name=item["name"]))
            if step["role"]=="field":
                sample[item["name"]]=self.sample[step["name"]]
            else:
                need(not sample or re.search(r"row|line|明细|加行|下一步|next",norm(step["label"])),"POLICY")
        if new:
            rules.validate(new,sample,self.threshold(),self.journal.tool)
        self._teach()
        if route:
            self._enroll(route["id"],follow=route.get("follow",False))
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
        projected=self._project(self.screen)
        after=rules.get_table(projected,key)
        if "proposal" in data:
            desc=adapters.propose(self.origin,projected,self.steps,self.sample,self.app)
            need(desc and data["proposal"]==desc["proof"] and data["table"]==desc["table"]
                 and type(data["reference"]) is int and data["reference"]==desc["reference"]
                 and type(data["columns"]) is list and all(type(v) is int for v in data["columns"])
                 and data["columns"]==desc["columns"],"STALE")
            plan=adapters.build(before,after,self.steps,self.sample,self.app,desc)
        else:
            plan=rules.mapping(before,after,self.steps,self.sample,data["reference"],data["columns"])
        adapters.reconcile(plan,before,after,self.sample)
        if self.app["kind"]=="desktop":
            adapters.bind(plan,self.origin,projected,self.sample)
            plan["cold_checks"]=2
            plan["policy"]=self.app.get("policy","structured")
            plan["window"]=self.origin["title"]
            if self.route:
                plan["route"]=deepcopy(self.route)
            try:
                observed=self._cold()
                adapters.verify_readback(plan,projected,observed)
            except Exception:
                self.note="UNVERIFIED"
                self.rev=uid()
                if self.teaching_save:
                    self.teaching_save.update(checks=2,persisted=False,reason="MISMATCH")
                raise
            if self.teaching_save:
                self.teaching_save.update(checks=2,persisted=True,reason="VERIFIED")
        self._guard(self.threshold(),self.steps,self.sample)
        plan["window"]=self.origin["title"]
        version=intent.digest([self.app,plan])
        atomic_write_json(self.file,dict(version=version,plan=plan))
        proof=self.teaching_save
        button_trace=self.button_trace
        self._open(self.app["id"])
        self.teaching_save=proof
        self.button_trace=button_trace+self.button_trace

    def _preview(self,rows):
        need(self.stage=="ready" and type(rows) is list and 0<len(rows)<=100)
        if self.route:
            self._read_route()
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
                if self.plan.get("business_columns_only"):
                    need(not seen or key in seen,"POLICY")
                    need(not batch or key in batch,"POLICY")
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
        self._check_transport(self.steps)
        if self.route:
            prior=self.book
            self._read_route()
            if prior!=self.book:
                self._degrade()
                raise ValueError("STALE")
        need(limit==self.threshold() and self.driver.scan()==initial,"STALE")
        out=[]
        stopped=False
        for row in rows:
            values=row["values"]
            ref=row["reference"]
            stopped=stopped or self._stopping()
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
        need(not self.plan.get("business_columns_only") or not seen,"POLICY")
        self._before=screen
        need(not self.marker.exists(),"PENDING")
        reservation=uid()
        with self._stop_lock:
            if self._stop_rev==self.rev:
                return result("STOPPED",ref,values)
            atomic_write_json(self.marker,dict(reference=values[self.plan["key"]],run_id=reservation,digest=intent.digest(values)))
        try:
            for step in self.steps:
                if not runs and self._stopping():
                    # No claim or effect has begun. Archive only this invocation's
                    # unissued reservation. Never move an older or uncertain marker.
                    if json.loads(self.marker.read_text("utf8")).get("run_id")==reservation:
                        self.marker.rename(self.folder/("cancelled-"+reservation+".json"))
                        return result("STOPPED",ref,values)
                need(not self._stopping(),"PENDING")
                if step["role"]=="save":
                    self._check_fields(self.steps,values)
                def perform(gate):
                    current=self.driver.scan()
                    need(current==self.screen,"TARGET_CHANGED")
                    if any(t["id"]==table["id"] for t in current["tables"]):
                        current_table=rules.get_table(current,table["id"])
                        need(current_table==table or (self.plan.get("business_columns_only")
                             and self.steps[0]["role"]=="open"
                             and draft_matches(table,current_table,self.plan,values)),"EARLY_SAVE")
                    self._action(step,values,gate,self.steps)
                self.journal.effect(runs,ref,self.version,values,step,limit,guard,perform,reservation=reservation)
            need(self.steps[-1]["role"]=="save")
            saved=self._cold()
            need(self.screen["title"]==self.plan["window"],"TARGET_CHANGED")
            new=rules.get_table(saved,self.plan["table"])
            actual=adapters.reconcile(self.plan,table,new,values)
            if self.plan.get("cold_checks")==2:
                observed=self._cold()
                new=adapters.verify_readback(self.plan,saved,observed)
                actual=adapters.reconcile(self.plan,table,new,values)
            guard()
            receipt=self.journal.finish(runs,self.plan,self.version,ref,actual,table["rows"],new["rows"])
            self.marker.rename(self.folder/(receipt["run_id"]+".json"))
            return result("VERIFIED",values[self.plan["key"]],values,readback=actual,verified=True,
                          **{k:v for k,v in receipt.items() if k!="value_digest"})
        finally:
            self.journal.freeze(runs)
