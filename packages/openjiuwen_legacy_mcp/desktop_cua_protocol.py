"""Lightweight command routing and receipt projection. No desktop execution imports."""
import re


def instruction(goal):
    matched=re.fullmatch(r"(?is)\s*cua\s*[:：]\s*(.*)",goal or "")
    return matched[1].strip() if matched else None


def public_receipts(timeline):
    """Read the same evidence back into help. Never trust a model's claim of a click."""
    rows=[]
    for entry in timeline:
        if not isinstance(entry,dict) or entry.get("step")!="desktop_cua":
            continue
        tool=entry.get("action")
        status=entry.get("status")
        if tool not in ("list_windows","zoom","plan","select","click","focus","type_text","verify","stop","finish"):
            continue
        if status not in ("requested","verified","blocked","unconfirmed","pending","dispatched"):
            continue
        row=dict(tool=tool,status=status)
        for key,pattern in (("field_ref",r"F[0-9]{1,2}"),("target_ref",r"[WUV][0-9]{2,4}")):
            if isinstance(entry.get(key),str) and re.fullmatch(pattern,entry[key]):
                row[key]=entry[key]
        if entry.get("port") in ("Win32","UIA","UIA.Text"):
            row["port"]=entry["port"]
        rows.append(row)
    return rows[-200:]
