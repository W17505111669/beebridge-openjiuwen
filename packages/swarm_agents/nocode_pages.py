"""Read a short, enrolled list path on an isolated desktop with a permit per click."""
from copy import deepcopy
from . import nocode_rules as rules
from .nocode_rules import need
from packages.openjiuwen_legacy_mcp import intent


def _unique(screen, role):
    need(not screen.get("omitted") and not rules.risk(screen["title"]), "INCOMPLETE")
    found=[]
    for c in screen["controls"]:
        if c["kind"]=="button":
            if rules.button(c["label"],role):
                found.append(c)
        else:
            need(not c["enabled"] or (c["kind"]=="text" and not c["value"]
                                      and rules.norm(c["label"]) in {"filter","search","搜索","筛选"}),"INCOMPLETE")
    need(len(found)<=1,"AMBIGUOUS")
    return found[0] if found else None


def walk(page,route,advance):
    """Resolve no more than two further list links and eight pages in total.

    No general Next or workflow controls are eligible. A page sequence must
    terminate with an observed disabled paging button. Once enrolled, the
    route and every button identity are immutable.
    """
    path=[]
    expected=route.get("links")
    while not page["tables"]:
        need(len(path)<2,"INCOMPLETE")
        button=_unique(page,"lookup")
        need(button and button["enabled"],"INCOMPLETE")
        step=dict(id=button["id"],label=button["label"],shape=rules.shape(page),role="lookup")
        need(step not in path and (expected is None or
             (len(path)<len(expected) and expected[len(path)]==step)),"TARGET_CHANGED")
        path.append(step)
        page=advance(page,step)
    need(expected is None or expected==path,"TARGET_CHANGED")
    route["links"]=path
    paging=_unique(page,"page")
    identity=[paging["id"],paging["label"]] if paging else []
    need(route.get("pager",identity)==identity,"TARGET_CHANGED")
    route["pager"]=identity
    if not paging:
        return page
    need(len(page["tables"])==1,"AMBIGUOUS")
    merged=deepcopy(page)
    target=merged["tables"][0]
    target["rows"]=[]
    seen=set()
    for number in range(8):
        need(len(page["tables"])==1 and page["title"]==merged["title"],"TARGET_CHANGED")
        table=rules.get_table(page,target["id"])
        need(dict(table,rows=[])==target|{"rows":[]} and table["headers"],"TARGET_CHANGED")
        rows=table["rows"]
        need((rows or (number==0 and not paging["enabled"])) and len(target["rows"])+len(rows)<=2000,"INCOMPLETE")
        for row in rows:
            key=intent.digest(row)
            need(key not in seen and any(v.strip() for v in row),"AMBIGUOUS")
            seen.add(key)
            target["rows"].append(list(row))
        if not paging["enabled"]:
            return merged
        need(number<7,"INCOMPLETE")
        page=advance(page,dict(id=paging["id"],label=paging["label"],shape=rules.shape(page),role="page"))
        paging=_unique(page,"page")
        need(paging and [paging["id"],paging["label"]]==identity,"INCOMPLETE")
    raise ValueError("INCOMPLETE")
