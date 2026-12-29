"""Review one explicitly fill-only desktop action without dispatching any GUI effect."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
import secrets
import threading
import time

from . import intent, operation_store as store
from .audit_facts import evidence
from .schemas import AuditBundle


class Refused(RuntimeError):
    pass


def require(value,code="REVIEW_UNAVAILABLE"):
    if not value:
        raise Refused(code)


@dataclass(frozen=True)
class Snapshot:
    stamp: str                 # application, profile, process lifetime, window and controls
    layout: str                # independent register and column identities
    headers: tuple
    rows: tuple
    values: tuple              # same order as the independent register
    editable: bool
    unread: tuple = ()
    source: str = ""           # program path, binary, profile and window class
    schema: str = ""           # handle-independent identity of the register
    editor_keys: tuple = ()
    selected: bool = False
    id_header: str = ""
    row_ids: tuple = ()
    tabular: bool = False


def _row_links(live):
    return [intent.digest([identifier,list(row)]) for identifier,row in zip(live.row_ids,live.rows,strict=True)]


def identifiers_match(plan,live):
    if not plan.get("id_header"):
        return not live.id_header and not live.row_ids
    if (plan["id_header"]!=live.id_header or len(live.row_ids)!=len(live.rows)
            or len(set(live.row_ids))!=len(live.row_ids)):
        return False
    return Counter(plan["prior_links"])<=Counter(_row_links(live))


def _blank(row):
    return all(v in ("","(null)") for v in row)


def form_identity(form):
    """Do not issue duplicate fills just because the caller changed business_ref."""
    from .desktop_fields import normalized
    fields=[(normalized(form.labels[cid]),value) for cid,value in form.approved.items() if cid in form.labels]
    if (not fields or len(fields)!=len(form.approved) or any(form.original.values()) or
            len({k for k,_ in fields})!=len(fields) or any(not k or not v.strip() for k,v in fields)):
        return ""
    return intent.digest(sorted(fields))


def only_inputs(form,bindings,application,profile):
    """A complete verified change to blank text fields isn't evidence of a save."""
    key=form_identity(form)
    if (not key or not profile or len(form.approved)!=len(bindings)
            or any(b.kind or not b.node.control_id.isdecimal() for b in bindings.values())):
        return None
    return dict(version=1,fields=len(bindings),input_only=True,expected=key,form_key=key,
                ids=[int(b.node.control_id) for b in bindings.values()],
                stamp=intent.digest([application,profile.profile_id,form.hwnd,form.binding()]))


def prepare(before,values,ids):
    """Record digests, not contacts or snapshots. Never guess a missing value."""
    size=len(values)
    require(0<size<=64 and len(ids)==size==len(set(ids)) and all(type(i) is int and i>0 for i in ids))
    require(before.editable and len(before.values)==size and not any(before.values),"DRAFT_OPEN")
    require(before.stamp and before.layout and len(before.headers)==size and len(set(before.headers))==size)
    require(all(isinstance(v,str) and v.strip() and v!="(null)" for v in values))
    require(all(len(r)==size for r in before.rows))
    # On New one all-null editing row may appear before any field is sent.
    # Never remove a blank from a post-save observation.
    base=list(before.rows)
    editing=bool(base and _blank(base[-1]))
    if editing:
        base.pop()
    require(not any(_blank(r) for r in base))
    expected=intent.digest(list(values))
    prior=sorted(intent.digest(list(r)) for r in base)
    require(expected not in prior,"ALREADY_PRESENT")
    plan=dict(version=1,stamp=before.stamp,layout=before.layout,ids=list(ids),columns=intent.digest(before.headers),
              prior=prior,expected=expected,unread=list(before.unread),fields=size,editing_row=editing)
    if before.source and before.schema and before.editor_keys:
        require(len(before.editor_keys)==size==len(set(before.editor_keys)) and all(before.editor_keys))
        plan.update(version=2,source=before.source,schema=before.schema,editor_keys=list(before.editor_keys))
    if before.id_header:
        require(len(before.row_ids)==len(before.rows)==len(set(before.row_ids)))
        plan.update(id_header=before.id_header,prior_links=sorted(_row_links(before)[:len(base)]))
    return plan


def _binding(plan,live):
    if not live:
        return ""
    same = plan["stamp"]==live.stamp and plan["layout"]==live.layout
    if plan["version"]==2:
        if (not live.source or live.source!=plan["source"] or live.schema!=plan["schema"]
                or list(live.editor_keys)!=plan["editor_keys"]):
            return ""
        return "SAME" if same else "REOPENED"
    if same:
        return "SAME"
    # Legacy receipts did not pin the executable independently. Only an
    # explicitly selected program plus a nonempty, intact old list can be
    # offered for human review. Never use this path for automatic confirmation.
    if live.selected and live.source and live.schema and plan["prior"] and live.editor_keys:
        return "LEGACY_REBOUND"
    return ""


def compare(plan,live,subsequent=()):
    """A filled edit or an extra row does not prove a save."""
    if (not _binding(plan,live) or plan.get("id_header","")!=live.id_header
            or plan["columns"]!=intent.digest(live.headers) or plan["unread"]!=list(live.unread)
            or len(live.values)!=plan["fields"] or any(len(r)!=plan["fields"] for r in live.rows)):
        return "UNAVAILABLE"
    if live.editable and any(live.values):
        return "DRAFT"
    if not identifiers_match(plan,live):
        return "MISMATCH"
    before=Counter(plan["prior"])
    now=Counter(intent.digest(list(r)) for r in live.rows)
    if any(live.values) and intent.digest(list(live.values)) not in now:
        return "MISMATCH"
    # Pending tasks can be confirmed out of order. Walk later, already
    # sealed saves backwards, requiring an exact match at every boundary.
    for later in subsequent:
        earlier=Counter(later["prior"])
        if (not identifiers_match(later,live)
                or now!=earlier+Counter([later["expected"]]) or earlier[later["expected"]]):
            return "MISMATCH"
        now=earlier
    if now==before:
        return "ABSENT"
    if now==before+Counter([plan["expected"]]) and not before[plan["expected"]]:
        return "MATCH"
    return "MISMATCH"


def _read(db,ledger,action):
    ledger.check_write()
    require(ledger.verify_audit_chain())
    with store.transaction(db) as con:
        row=con.execute("SELECT * FROM operations WHERE action_id=?",(action,)).fetchone()
        require(row and row["state"] in {"UNVERIFIED","AWAITING_SAVE","SAVED","NOT_SAVED"})
        key=json.loads(row["k"])
        result=json.loads(row["result"])
        require(isinstance(result.get("profile_id"),str) and isinstance(result.get("business_id"),str)
                and isinstance(key,list) and len(key)==4 and result.get("run_id") and result.get("action_id")
                and (key==list(intent.draft_identity(result["profile_id"],action)) or
                     (key[:3]==["local","desktop:"+result["profile_id"].casefold(),"EXECUTE"]
                      and result["business_id"]==key[3])) and result["action_id"]==action
                and row["root_run_id"]==result["run_id"] and not row["interrupt_id"])
        trail=con.execute("SELECT phase,evidence_ref FROM operation_events WHERE action_id=? AND k=? ORDER BY seq",
                          (action,row["k"])).fetchall()
        permit=con.execute("SELECT * FROM operation_permits WHERE action_id=? AND k=?",(action,row["k"])).fetchone()
        require(permit and not permit["revoked_at"] and 0<permit["consumed_at"]<permit["expiry"])
        phases=["RESERVED","AUTHORIZED","SENDING","UNVERIFIED"]
        if row["state"]!="UNVERIFIED":
            phases.append("AWAITING_SAVE")
        if row["state"] in {"SAVED","NOT_SAVED"}:
            phases.append(row["state"])
        require([e["phase"] for e in trail]==phases and
                trail[1]["evidence_ref"]==trail[2]["evidence_ref"]==permit["scope"])
        require(trail[-1]["evidence_ref"]==row["evidence_ref"])
    bundles=ledger.list_bundles()
    sources=[b for b in bundles if (b.evidence_v2 or {}).get("action_id")==action]
    require(len(sources)==1)
    source=sources[0]
    refs=source.evidence_v2["evidence_refs"]
    require(source.outcome=="UNVERIFIED" and source.run_id==result["run_id"]
            and source.tool_name=="desktop.auto."+result["profile_id"]
            and source.bundle_sha256==trail[3]["evidence_ref"]==result["audit_sha256"]
            and refs.get("business_id")==result["business_id"] and result.get("audit_status")=="SEALED")
    if key[2]=="FILL":
        require(refs.get("draft") is True and not result.get("save_attempted"))
    plan=refs.get("fill_review")
    require(plan and plan.get("version") in (1,2) and plan["fields"]>0)
    if row["state"]!="UNVERIFIED":
        require(trail[4]["evidence_ref"]==source.bundle_sha256 and result.get("review_stamp")==plan["stamp"]
                and result.get("review_key")==plan["expected"] and result["status"]==row["state"])
    if row["state"] in {"SAVED","NOT_SAVED"}:
        require(any(b.bundle_sha256==row["evidence_ref"]==result.get("review_audit") and b.outcome==row["state"]
                    and b.run_id=="review_"+action and b.tool_name=="desktop.review."+result["profile_id"]
                    and b.evidence_v2["evidence_refs"].get("original")==action
                    and b.evidence_v2["evidence_refs"].get("source")==source.bundle_sha256
                    and b.evidence_v2["evidence_refs"].get("rows")==result.get("review_rows") for b in bundles))
    return dict(row),result,plan


def _later_saves(db,ledger,action,plan,live):
    bundles=ledger.list_bundles()
    saved={b.evidence_v2["evidence_refs"]["original"] for b in bundles
           if b.tool_name.startswith("desktop.review.") and b.outcome=="SAVED"}
    for b in reversed(bundles):
        facts=b.evidence_v2 or {}
        other=facts.get("action_id")
        if other==action:
            return
        source=(facts.get("evidence_refs") or {}).get("fill_review") or {}
        if other not in saved or not source:
            continue
        legacy_link=(plan["version"]==1 and _binding(plan,live)=="LEGACY_REBOUND"
                     and source.get("version")==2 and _binding(source,live)
                     and source["columns"]==plan["columns"] and source["unread"]==plan["unread"])
        if view_key(source)==view_key(plan) or legacy_link:
            row,later_result,proof=_read(db,ledger,other)
            require(row["state"]=="SAVED")
            require(not later_result.get("review_link") or (live.id_header and
                    later_result["review_link"] in _row_links(live)))
            yield proof
    raise Refused("REVIEW_UNAVAILABLE")


def _advance(db,row,result,phase,ref):
    with store.transaction(db) as con:
        changed=con.execute("""UPDATE operations SET state=?,result=?,evidence_ref=?
             WHERE k=? AND action_id=? AND state=? AND result=? AND evidence_ref=?""",
             (phase,store._json(dict(result,status=phase)),ref,row["k"],row["action_id"],row["state"],
              row["result"],row["evidence_ref"]))
        require(changed.rowcount==1,"STALE_REVIEW")
        store._event(con,row["k"],ref)


def register(db,ledger,action,plan,*,attempted=False):
    require(plan and plan.get("version") in (1,2))
    row,result,proof=_read(db,ledger,action)
    require(proof==plan and row["state"]==result["status"]=="UNVERIFIED")
    require(not attempted or plan.get("save_button") or (plan.get("api_create") and plan.get("api_source")))
    if plan.get("input_only"):
        require(not attempted and not plan.get("save_button"))
        _advance(db,row,dict(result,form_key=plan["form_key"]),"FILLED_ONLY",row["evidence_ref"])
        return
    _advance(db,row,dict(result,review_key=plan["expected"],review_stamp=plan["stamp"],
                         review_prior=plan["prior"],review_view=view_key(plan),review_version=plan["version"],
                         review_columns=plan["columns"],save_attempted=attempted,form_key=plan.get("form_key","")),
             "AWAITING_SAVE",row["evidence_ref"])


def view_key(plan):
    if plan.get("version")==2:
        return intent.digest([plan[k] for k in ("source","schema","editor_keys","columns","unread")])
    return intent.digest([plan[k] for k in ("stamp","layout","ids","columns","unread")])


def may_fill_next(pending,candidate):
    if (candidate.get("input_only") or
            (pending.get("form_key") and pending["form_key"]==candidate.get("form_key"))):
        return False
    old=pending.get("review_version",1)==1
    compatible=pending.get("review_view")==view_key(candidate)
    if old and candidate.get("version")==2:
        compatible=bool(pending.get("review_prior") and
                        pending.get("review_columns",candidate["columns"])==candidate["columns"])
    return (pending.get("status")=="AWAITING_SAVE" and compatible
            and not pending.get("save_attempted")
            and isinstance(pending.get("review_prior"),list)
            and Counter(pending["review_prior"]) <= Counter(candidate["prior"])
            and pending.get("review_key") and pending["review_key"]!=candidate["expected"])


def project(db,ledger,record):
    """Keep the event history immutable. Resolve only this exact original attempt."""
    action=record.get("review_action_id")
    linked=record.get("status")=="REVIEW_REQUIRED" and action!=record.get("action_id")
    if (not action or record.get("app_type")!="desktop" or
            not (linked or (record.get("status") in {"AWAITING_SAVE","SAVED","NOT_SAVED"}
                            and action==record.get("action_id")))):
        return record
    try:
        row,result,plan=_read(db,ledger,action)
        require(record.get("profile_id")==result["profile_id"])
        if row["state"] not in {"SAVED","NOT_SAVED"}:
            require(record.get("status") not in {"SAVED","NOT_SAVED"})
            return record
        receipt=dict(status=row["state"],run_id=result["run_id"],business_id=result["business_id"],
                     action_id=action,fields=plan["fields"],rows=result["review_rows"],unread=plan["unread"])
        if linked:
            return dict(record,reviewResult=receipt,review_unread=plan["unread"],save_verified=False)
        require(all(record.get(k)==result[k] for k in ("run_id","business_id")))
        saved=row["state"]=="SAVED"
        summary=("已自动保存并独立核账。" if result.get("review_automatic") else "已独立查到账目，人工确认已保存。")
        return dict(record,status=row["state"],save_verified=saved,review_unread=plan["unread"],reviewResult=receipt,
                    summary=summary if saved else "列表未新增记录，人工确认未保存。",
                    review_audit=row["evidence_ref"],business_state=row["state"],
                    evidence_level="DESKTOP_READBACK" if saved else "NONE")
    except (Refused,RuntimeError,OSError,KeyError,TypeError,ValueError):
        if record.get("status") in {"SAVED","NOT_SAVED"}:
            return dict(record,status="REVIEW_REQUIRED",business_state="REVIEW_REQUIRED",save_verified=False,
                        summary="不能核实原确认回执，请检查本机审计记录。")
        return record


# Tokens never cross workspaces or processes. Restarting the console requires another read.
_proofs={}
_lock=threading.Lock()


def resolve(db,ledger,action,decision,token,observe,*,automatic=False):
    """The HTTP entry holds the desktop lease through read, consent and audit."""
    require(decision in ("check","saved","unsaved"))
    row,result,plan=_read(db,ledger,action)
    require(row["state"]!="UNVERIFIED")
    require(not automatic or (decision=="saved" and result.get("save_attempted") and
            (plan.get("save_button") or (plan.get("api_create") and plan.get("api_source")))))
    response=dict(run_id=result["run_id"],action_id=action,business_id=result["business_id"],
                  fields=plan["fields"],rows=-1,unread=plan["unread"],reason="")
    closed=row["state"] in {"SAVED","NOT_SAVED"}
    if closed and decision!="check":
        return dict(response,status=row["state"],rows=result["review_rows"])
    slot=(str(db.resolve()),action)
    with _lock:
        for k in [k for k,v in _proofs.items() if v[1]<=time.monotonic()]:
            _proofs.pop(k)
        pending=_proofs.pop(slot,None)
    if decision!="check":
        require(pending and type(token) is str and secrets.compare_digest(token,pending[0]),"STALE_REVIEW")
    live=observe(result["profile_id"],plan if plan["version"]==2 else plan["ids"])
    status=compare(plan,live,_later_saves(db,ledger,action,plan,live))
    if live and status!="UNAVAILABLE":
        response["rows"]=len(live.rows)
    response["status"]=status
    binding=_binding(plan,live)
    if status=="UNAVAILABLE":
        response["reason"]="WINDOW_UNAVAILABLE" if not live or plan["version"]==2 else "RESTART_IDENTITY_MISSING"
    if closed:
        if live and live.id_header and result.get("review_link") and result["review_link"] not in _row_links(live):
            status="MISMATCH"
        expected="MATCH" if row["state"]=="SAVED" else "ABSENT"
        response["closed_status"]=row["state"]
        response["status"]=(row["state"] if status==expected else
                            "MISMATCH" if status in ("MATCH","ABSENT") else status)
        return response
    if result.get("save_attempted") and status!="MATCH":
        require(decision=="check","STALE_REVIEW")
        return dict(response,status="UNAVAILABLE",reason="AUTO_SAVE_UNKNOWN")
    if status not in ("ABSENT","MATCH"):
        require(decision=="check","STALE_REVIEW")
        return dict(response,reason=response["reason"] or status)
    if binding=="LEGACY_REBOUND":
        if status!="MATCH":
            require(decision=="check","STALE_REVIEW")
            return dict(response,status="UNAVAILABLE",reason="RESTART_IDENTITY_MISSING")
        response["reason"]=binding
    stamp=intent.digest([row["evidence_ref"],status,live.rows,live.values,live.editable,live.stamp,
                         live.source,live.layout,live.schema,live.editor_keys,live.id_header,live.row_ids,binding])
    if decision=="check":
        key=secrets.token_hex(32)
        with _lock:
            _proofs[slot]=(key,time.monotonic()+120,stamp)
        return dict(response,token=key)
    require(pending[1]>time.monotonic() and pending[2]==stamp and
            (decision,status) in (("saved","MATCH"),("unsaved","ABSENT")),"STALE_REVIEW")
    terminal="SAVED" if decision=="saved" else "NOT_SAVED"
    link=""
    if live.id_header and terminal=="SAVED":
        link,=[v for v,r in zip(_row_links(live),live.rows, strict=False) if intent.digest(r)==plan["expected"]]
    audit_id="review_"+action
    references=dict(original=action,source=row["evidence_ref"],business_id=result["business_id"],
                    observed=stamp,unread=plan["unread"],rows=response["rows"],decision=terminal)
    if link:
        references["record_link"]=link
    # A crash after sealing may only resume the exact same decision.
    prior=[b for b in ledger.list_bundles() if b.run_id==audit_id]
    if prior:
        require(len(prior)==1 and prior[0].evidence_v2["evidence_refs"]==references,"STALE_REVIEW")
        seal=prior[0]
    else:
        facts=evidence(audit_id,result["profile_id"],terminal,app_type="desktop",refs=references,
                       level="DESKTOP_READBACK" if decision=="saved" else "NONE")
        seal=ledger.seal(AuditBundle(run_id=audit_id,idempotency_key=audit_id,
                         tool_name="desktop.review."+result["profile_id"],tier_used="AutomaticReadback" if automatic else "ManualReview",
                         twin_verified=False,reconciliation_rate=None,outcome=terminal,evidence_v2=facts))
    require(seal.bundle_sha256 and ledger.verify_audit_chain(),"REVIEW_UNAVAILABLE")
    _advance(db,row,dict(result,review_rows=response["rows"],review_audit=seal.bundle_sha256,
                         review_automatic=seal.tier_used=="AutomaticReadback",review_link=link),
             terminal,seal.bundle_sha256)
    return dict(response,status=terminal,review_audit=seal.bundle_sha256)
