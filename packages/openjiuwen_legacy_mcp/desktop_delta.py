"""Classify a structural diff. No UI values ever leave this module."""
import re
from collections import Counter

from .desktop_adapter import control_kind

_RISK = re.compile(r"金额|账户|付款|单价|数量|成功|错误|保存|提交|失败|删除|支付|审批|总计|余额|已入|已新增|已登记|"
                   r"amount|total|account|payment|saved|posted|error|deleted|created|failed", re.I)


def diagram(before, after, drift=()):
    """Reconstruct just the two layouts. No pixels, text or values from the desktop."""
    from PIL import Image, ImageDraw
    image = Image.new("RGB",(896,392),"white")
    draw = ImageDraw.Draw(image)
    for offset, nodes, label in [(0,before,"Before"),(448,after,"After")]:
        draw.text((offset+10,8),label,fill="black")
        for key, node in list(nodes.items())[:256]:
            if not node["visible"]:
                continue
            x,y,w,h = node["rel_bbox"]
            if min(x,y,w,h)<0 or max(x+w,y+h)>1.01:
                continue
            changed = key in drift or key not in before or before[key]!=node
            draw.rectangle((offset+8+430*x,30+350*y,offset+8+430*(x+w),30+350*(y+h)),
                           outline="red" if changed else "gray",width=2)
    return image


def classify(before, after, expected, attempted):
    added = after.keys() - before.keys()
    removed = before.keys() - after.keys()
    changes = [k for k in before.keys() & after.keys() if before[k] != after[k]]
    kinds = Counter(control_kind(after[k]["class_name"]) for k in added)
    report = dict(added=len(added), removed=len(removed), changed=len(changes),
                  inputs=sum(kinds[k] for k in ("edit","uia:edit","combobox","uia:combobox")),
                  passive=kinds["static"], safe=False, kind="changed")
    if removed:
        return report | {"kind":"replaced"}
    if added:
        if report["inputs"]:
            return report | {"kind":"new_input"}
        if kinds["listbox"] or kinds["combolbox"] or kinds["uia:list"]:
            return report | {"kind":"list_open"}
        return report | {"kind":"new_display" if report["passive"]==len(added) else "new_control"}
    if len(changes) != 1 or not attempted:
        return report
    cid, = changes
    old, new = before[cid], after[cid]
    text = new.get("text", "")
    # A passive projection of just-entered cells is allowed. Never allow an
    # independent register, a switch, a new control, a total, or a receipt.
    if (control_kind(old["class_name"])!="static" or not old["visible"] or old["evidence_role"]
            or old | {"text": text} != new or len(text)>32768 or _RISK.search(text)):
        return report
    original = old["text"].replace("\r\n","\n").rstrip("\n")
    fresh = text.replace("\r\n","\n").rstrip("\n")
    if "\t" not in original or not fresh.startswith(original+"\n"):
        return report
    cells = fresh[len(original)+1:].split("\t")
    if (len(cells)!=len(original.split("\n")[0].split("\t")) or len(cells)<2
            or not all(c and c.isprintable() for c in cells)):
        return report
    values = Counter(expected.get(k) for k in attempted)
    if Counter(cells) - values:
        return report | {"kind":"unverified_row"}
    return report | {"kind":"draft_row", "safe":True}
