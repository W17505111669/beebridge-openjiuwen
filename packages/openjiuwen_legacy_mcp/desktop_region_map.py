"""Read-only provenance and image coordinates. No screen positions are usable as actions."""
from __future__ import annotations

from collections import Counter
import math


def pixels(box,size):
    x,y,w,h=box
    width,height=size
    x0=max(0,min(width-1,math.floor(x*width+1e-8)))
    y0=max(0,min(height-1,math.floor(y*height+1e-8)))
    x1=min(width,max(x0+1,math.ceil((x+w)*width-1e-8)))
    y1=min(height,max(y0+1,math.ceil((y+h)*height-1e-8)))
    return [x0,y0,x1-x0,y1-y0]


def structural(nodes,extra=()):
    from .desktop_adapter import control_kind, _DESKTOP_INPUT_CLASSES, _DESKTOP_BUTTON_CLASSES
    counts=Counter()
    known=[]
    original={id(n) for n in nodes}
    for n in [*nodes,*(n for n in extra if id(n) not in original)]:
        cls=control_kind(n.class_name)
        uia=cls.startswith("uia:")
        if not n.visible or not (uia or cls in _DESKTOP_INPUT_CLASSES|_DESKTOP_BUTTON_CLASSES):
            continue
        x,y,w,h=n.rel_bbox
        if not all(math.isfinite(v) for v in (x,y,w,h)) or min(w,h)<=0:
            continue
        left,top=max(0,x),max(0,y)
        right,bottom=min(1,x+w),min(1,y+h)
        if right<=left or bottom<=top:
            continue
        code="U" if uia else "W"
        counts[code]+=1
        category=("choice" if cls.endswith(("combobox","radiobutton","checkbox"))
                  or cls=="button" and (n.win_style&15) in (2,3,4,5,6,9) else
                  "action" if cls in _DESKTOP_BUTTON_CLASSES else
                  "display" if n.read_only or cls not in _DESKTOP_INPUT_CLASSES else "input")
        row=dict(id=f"{code}{counts[code]:02d}",source="UIA" if uia else "Win32",kind=category,
                 box=[left,top,right-left,bottom-top],enabled=bool(n.enabled),read_only=bool(n.read_only),
                 state="control" if id(n) in original else "merged")
        known.append((row,n))
    return known


def match_regions(boxes, nodes, links=None, *, extra=(), size=None, records=None, indexes=()):
    from .desktop_adapter import _bbox_iou
    known=structural(nodes,extra)
    controls=[row for row,_ in known]
    rows=[]
    used={}
    matches=[]
    unmatched=[]
    for index,(kind,box) in enumerate(boxes,1):
        number=indexes[index-1] if indexes else index
        row=dict(id=f"V{number:02d}",kind=kind,source="VLM",box=list(box),state="unbound")
        rows.append(row)
        candidates=sorted(((_bbox_iou(box,item["box"]),j) for j,(item,n) in enumerate(known)
                           if item["state"]=="control" and item["enabled"]),reverse=True)
        if candidates:
            score,j=candidates[0]
            item,n=known[j]
            row["iou"]=round(score,4)
            if score:
                row["nearest"]=item["id"]
        prior=next((r for r in rows[:-1] if _bbox_iou(box,r["box"])>.8),None)
        if prior:
            row.update(state="duplicate",duplicate_of=prior["id"])
            continue
        if not candidates or score<.5:
            unmatched.append(kind)
            continue
        if len(candidates)>1 and score-candidates[1][0]<.12:
            row["state"]="ambiguous"
            unmatched.append(kind)
            continue
        if j in used:
            row.update(state="ambiguous",competes_with=used[j])
            unmatched.append(kind)
            continue
        used[j]=row["id"]
        row.update(state="overlap" if kind in ("unknown",item["kind"]) else "conflict",target=item["id"])
        if links is not None:
            links.append((n.control_id,n.class_name,n.rel_bbox))
        matches.append(dict(source=item["source"],native=item["kind"],visual=kind,
                            region=row["id"],target=item["id"]))
    if size:
        for row in controls+rows:
            row["pixels"]=pixels(row["box"],size)
    if records is not None:
        records.update(controls=controls,regions=rows)
    return dict(regions=len(rows),overlaps=len(matches),duplicates=sum(r["state"]=="duplicate" for r in rows),
                conflicts=sum(r["state"]=="conflict" for r in rows),unmatched=unmatched,matches=matches)
