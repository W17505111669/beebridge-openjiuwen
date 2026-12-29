"""Fresh, local evidence for a teaching commit. A model cannot issue a permit."""
import re
from . import nocode_rules as rules


def _filter(control):
    return bool(re.fullmatch(r"(?:search|filter|find|query|lookup)(?: by \w+)?|检索|搜索|筛选|查找",
                             rules.norm(control["label"]).strip(" *:：")))


def reference_column(c,screen):
    if not (c.get("native_identifier") is True and c["kind"]=="text" and c.get("enabled")
            and rules.reference_label(c["label"]) and not c.get("cell")):
        return None
    hits=[h for t in screen["tables"] if t.get("complete") is True for h in t["headers"]
          if rules.norm(h)==rules.norm(c["label"])]
    return hits[0] if len(hits)==1 else None


def allowed_navigation(c,screen):
    if rules.button(c["label"],"lookup"):
        return False
    if not rules.button(c["label"],"save"):
        return True
    return not screen.get("omitted") and not any(k["kind"]!="button" and k["enabled"] for k in screen["controls"])


def empty_editor(before,current):
    """A blank sandbox form can add one empty grid row on New, before typing."""
    return bool(before.get("source")=="business_columns" and before["complete"] and not before["rows"]
                and len(current["rows"])==1 and len(current["rows"][0])==len(before["headers"])
                and all(v in ("","(null)") for v in current["rows"][0])
                and dict(current,rows=[])==before)


def draft_matches(before,current,plan,values):
    if empty_editor(before,current):
        return True
    if not (before.get("source")=="business_columns" and not before["rows"] and len(current["rows"])==1
            and dict(current,rows=[])==before and len(current["rows"][0])==len(before["headers"])):
        return False
    expected={col:values[f["name"]] for col,f in zip(plan["columns"],rules.fields_of(plan["steps"]),strict=True)}
    return len(expected)==len(before["headers"]) and any(
        v in ("","(null)") for v in current["rows"][0]) and all(
        v in ("","(null)",expected[i]) for i,v in enumerate(current["rows"][0]))


def inspect_form(screen,steps,values,*,origin=None):
    fields=rules.fields_of(steps)
    mapped={f["id"]:f for f in fields}
    inputs=[c for c in screen["controls"] if c["kind"]!="button" and c["enabled"]]
    buttons=[c for c in screen["controls"] if c["kind"]=="button"]
    saves=[c for c in buttons if rules.button(c["label"],"save")]
    if not fields and not inputs:
        saves=[c for c in saves if not rules.button(c["label"],"open")]
    lookups=[c for c in buttons if c["enabled"] and rules.button(c["label"],"lookup")]
    missing=[c["id"] for c in inputs if c["id"] not in mapped and not (_filter(c) and c["value"]=="")]
    found={c["id"]:c for c in inputs}
    mismatches=[i for i,f in mapped.items() if i not in found or
                found[i]["value"]!=values.get(f["name"]) or found[i]["label"]!=f["label"]]
    register=(origin or screen)["tables"]
    complete=bool(register) and all(t.get("complete") is True and t.get("headers") for t in register)
    failed=[]
    def require(condition,code):
        if not condition:
            failed.append(code)
    require(bool(fields),"NO_INPUT")
    require(not missing and not screen.get("omitted"),"MISSING_FIELDS")
    require(not mismatches and len(mapped)==len(fields),"MISMATCH")
    require(len(saves)==1,"AMBIGUOUS_SAVE")
    if len(saves)==1:
        require(saves[0]["enabled"],"DISABLED")
    require(complete,"INCOMPLETE_LEDGER")
    if complete and fields:
        needed=len({(f.get("cell") or {}).get("column",f["id"]) for f in fields})
        require(any(len(t["headers"])>=needed for t in register),"COVERAGE")
        for table in register:
            if table.get("source")=="business_columns":
                require(len(register)==1 and not table["rows"] and len(table["headers"])==needed
                        and all(f.get("kind")=="text" and not f.get("cell") for f in fields),"COVERAGE")
                live=screen["tables"]
                if live!=register:
                    # New may expose a provisional row on focus loss. Never
                    # issue Save if a whole row is already visible.
                    require(len(live)==1 and dict(live[0],rows=[])==table and len(live[0]["rows"])==1
                            and len(live[0]["rows"][0])==len(table["headers"])
                            and any(v in ("","(null)") for v in live[0]["rows"][0])
                            and all(v in ("","(null)") or list(values.values()).count(v)==1
                                    for v in live[0]["rows"][0]),"EARLY_SAVE")
    return dict(can_save=not failed,blockers=failed,missing=missing,mismatches=mismatches,
                omitted=screen.get("omitted",0),verified=len(fields)-len(mismatches),
                save_id=saves[0]["id"] if len(saves)==1 else "",
                lookup_id=lookups[0]["id"] if len(lookups)==1 else "",
                columns=[len(t["headers"]) for t in register if t.get("complete")],
                sources=[t.get("source","table") for t in register])
