"""Build declarative Windows adapters from an independent UI delta.

No file or application dependencies. Line ordinals come from verified grid
addresses, never from a user label, OCR, or model output.
"""
from __future__ import annotations

import re

from packages.openjiuwen_legacy_mcp import intent
from packages.openjiuwen_legacy_mcp.nocode_grid import declared_units as _units
from . import nocode_rules as rules
from .nocode_rules import need, norm, fields_of


def introduced(before, after):
    need(before["id"]==after["id"] and (before["headers"]==after["headers"] or
         not before["headers"] and not before["rows"]), "TARGET_CHANGED")
    old=rules.counts(before)
    additions=[]
    for row in after["rows"]:
        key=tuple(row)
        if old[key]:
            old[key]-=1
        else:
            additions.append(row)
    need(not any(old.values()) and 1<=len(additions)<=10, "MISMATCH")
    return additions


def _rank(field):
    if field["kind"]!="text" or field.get("cell"):
        return -1
    key=norm(field["label"]+" "+field["name"])
    if re.search(r"\b(?:reference|key|ref|sku|code|number|identifier|isbn|id|no)\b|编号|序号|单号|编码|条码",key):
        return 3
    if re.search(r"mail|邮箱|电话|手机号|تلفن|\b(?:phone|telephone|mobile)\b",key):
        return 2
    if re.search("name|title|名称|姓名|书名",key):
        return 1
    return 0


def _ordinals(fields,lines):
    if lines==1:
        return [0]*len(fields)
    by_row={}
    out=[]
    for field in fields:
        cell=field.get("cell")
        if not cell:
            out.append(0)
            continue
        row,col=cell["row"],cell["column"]
        addresses=by_row.setdefault(row,{})
        need(col not in addresses,"AMBIGUOUS")
        addresses[col]=cell["header"]
        out.append(row)
    need(set(by_row)==set(range(1,lines+1)) and all(v==by_row[1] for v in by_row.values()),"AMBIGUOUS")
    return out


def _matching(rowset,field,value,ordinal):
    if ordinal:
        rowset=[rowset[ordinal-1]]
    # A match must be exact and in one column, including when a shared
    # document number is repeated on every line.
    hits=[[i for i,s in enumerate(row) if s==value] for row in rowset]
    if not ordinal and len(rowset)==1 and hits==[[]]:
        # The existing joined-list decoder will also require reversible,
        # unambiguous separators for every extracted value.
        hits=[[i for i,s in enumerate(rowset[0]) if s.count(value)==1]]
    need(all(len(h)==1 and h==hits[0] for h in hits),"AMBIGUOUS")
    return hits[0][0]


def _layout(before,after,steps,sample,app):
    rows=introduced(before,after)
    n=len(rows)
    fields=fields_of(steps)
    need(fields and len({norm(v) for v in sample.values()})==len(fields),"AMBIGUOUS")
    rank=max(map(_rank,fields))
    choices=[i for i,f in enumerate(fields) if _rank(f)==rank]
    need(rank>=0 and len(choices)==1,"AMBIGUOUS")
    key=choices[0]
    need(rules.valid(sample[fields[key]["name"]],64))
    ordinals=_ordinals(fields,n)
    columns=[_matching(rows,f,sample[f["name"]],ordinal)
             for f,ordinal in zip(fields,ordinals,strict=True)]
    if n>1:
        assignments={}
        for f,i,ordinal in zip(fields,columns,ordinals,strict=True):
            address=("detail",f["cell"]["column"]) if ordinal else ("shared",f["id"])
            need(assignments.setdefault(address,i)==i,"AMBIGUOUS")
        need(len(set(assignments.values()))==len(assignments),"AMBIGUOUS")
    else:
        for c,v in zip(columns,(sample[f["name"]] for f in fields),strict=True):
            if rows[0][c]!=v:
                need(columns.count(c)>1 and sum(s.count(v) for s in rows[0])==1,"AMBIGUOUS")
    desc=dict(table=after["id"],columns=columns,reference=key,mode="rows" if n>1 else "record",lines=n)
    desc["proof"]=intent.digest(["desktop-adapter-v1",app,steps,sample,desc,before,after])
    return desc


def build(before,after,steps,sample,app,proposal):
    need(proposal==_layout(before,after,steps,sample,app),"STALE")
    ref=proposal["reference"]
    fields=fields_of(steps)
    if proposal["lines"]==1:
        plan=rules.mapping(before,after,steps,sample,ref,proposal["columns"])
    else:
        plan=dict(steps=steps,table=after["id"],columns=proposal["columns"],reference=ref,
                  key=fields[ref]["name"],headers=after["headers"],
                  ordinals=_ordinals(fields,proposal["lines"]))
    plan.update(mode=proposal["mode"],lines=proposal["lines"],proof=proposal["proof"])
    check_headers(plan)
    need(reconcile(plan,before,after,sample)==sample,"MISMATCH")
    return plan


def propose(origin,observed,steps,sample,app):
    if app["kind"]!="desktop" or not steps or steps[-1]["role"]!="save":
        return None
    candidates=[]
    for t in observed["tables"]:
        try:
            first=rules.get_table(origin,t["id"])
            second=rules.get_table(observed,t["id"])
            if rules.counts(first)==rules.counts(second):
                continue
            need(side_tables(origin,t["id"])==side_tables(observed,t["id"]),"MISMATCH")
            desc=_layout(first,second,steps,sample,app)
            build(first,second,steps,sample,app,desc)
            candidates.append(desc)
        except (KeyError,IndexError,TypeError,ValueError):
            # No implicit mapping from an unreadable list or ambiguous delta.
            return None
    return candidates[0] if len(candidates)==1 else None


def index(plan,table):
    if plan.get("mode")!="rows":
        return rules.index(plan,table)
    need(table["headers"]==plan["headers"] or not table["rows"] and not table["headers"],"TARGET_CHANGED")
    result={}
    n=plan["lines"]
    need(len(table["rows"])%n==0,"INCOMPLETE")
    for offset in range(0,len(table["rows"]),n):
        group=table["rows"][offset:offset+n]
        values={}
        for field,col,ordinal in zip(fields_of(plan["steps"]),plan["columns"],plan["ordinals"],strict=True):
            if ordinal:
                value=group[ordinal-1][col]
            else:
                value=group[0][col]
                need(all(row[col]==value for row in group),"AMBIGUOUS")
            need(value.strip(),"MISMATCH")
            values[field["name"]]=value
        ref=norm(values[plan["key"]])
        need(ref not in result,"AMBIGUOUS")
        result[ref]=values
    return result


def reconcile(plan,before,after,values):
    delta=introduced(before,after)
    need(len(delta)==plan.get("lines",1),"MISMATCH")
    old=index(plan,before)
    new=index(plan,after)
    ref=norm(values[plan["key"]])
    need(ref not in old and set(new)==set(old)|{ref} and new[ref]==values,"MISMATCH")
    need(all(new[k]==v for k,v in old.items()),"MISMATCH")
    need(index(plan,dict(after,rows=delta))=={ref:values},"MISMATCH")
    return new[ref]


def signature(table):
    return intent.digest([table["id"],table["label"],table["headers"],sorted(table["rows"])])


def side_tables(screen,exclude):
    """Extra registers cannot silently gain, lose or change records."""
    keys=[t["id"] for t in screen["tables"]]
    need(exclude in keys and len(set(keys))==len(keys),"AMBIGUOUS")
    return intent.digest(sorted(signature(rules.get_table(screen,k)) for k in keys if k!=exclude))


def check_headers(plan):
    fields=fields_of(plan["steps"])
    headers=plan["headers"]
    for field,col in zip(fields,plan["columns"],strict=True):
        if "identifier_column" in field:
            need(plan["columns"].count(col)==1 and headers[col]==field["identifier_column"]
                 and sum(norm(h)==norm(headers[col]) for h in headers)==1
                 and norm(field["label"])==norm(headers[col]) and rules.reference_label(headers[col]),"POLICY")
        if field.get("contact_only"):
            need(bool(re.fullmatch(r"e[- ]?mail(?:[ _]?address)?",norm(headers[col]))),"POLICY")
        original=_units(field["label"])
        user=_units(field["name"])
        target=_units(headers[col])
        need(len(original|user|target)<=1 and original==target and (not user or user==target),"MISMATCH")
    for index,header in enumerate(headers):
        if index not in plan["columns"]:
            need(not rules.risk(header) and not re.search(
                r"qty|quantity|price|amount|money|total|value|balance|cost|tax|fees?|数量|单价|金额|小计|总计|合计|税额|总价",
                norm(header)),"POLICY")


def bind(plan,origin,observed,sample):
    check_headers(plan)
    key=plan["table"]
    view=rules.get_table(origin,key)
    if view.get("source")=="business_columns":
        current=rules.get_table(observed,key)
        need(not view["rows"] and len(current["rows"])==1 and len(current["headers"])==len(plan["columns"])
             and sorted(plan["columns"])==list(range(len(current["headers"])))
             and view.get("unread")==current.get("unread") and current.get("source")=="business_columns",
             "INCOMPLETE")
        plan["business_columns_only"]=True
        plan["unread"]=view["unread"]
    side=side_tables(origin,key)
    need(side_tables(observed,key)==side,"MISMATCH")
    plan.update(baseline=signature(rules.get_table(origin,key)),side=side,
                demo_key=intent.digest(norm(sample[plan["key"]])))


def verify_readback(plan,screen,second):
    first=rules.get_table(screen,plan["table"])
    again=rules.get_table(second,plan["table"])
    need(screen["title"]==second["title"]==plan["window"] and first==again,"MISMATCH")
    need(side_tables(screen,plan["table"])==plan["side"]==side_tables(second,plan["table"]),"MISMATCH")
    return again
