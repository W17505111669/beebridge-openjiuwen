"""Validate visual observations and reconcile them with locally read controls.

An image is never a locator. Even a 'bound' match only offers selection in the
teaching UI; input and save remain the responsibility of the existing gates.
"""
from __future__ import annotations

from collections import Counter
import base64
from io import BytesIO
import math
import re
import unicodedata

from PIL import Image, ImageDraw, ImageFont

from .field_binding import sensitive_label
from . import intent

_KINDS = {"input": "text", "choice": "select", "check": "check", "date": "date"}
_RECOGNIZED = {*_KINDS, "save", "navigate", "message", "table", "unknown"}
_MESSAGE = re.compile(r"\b(?:messages?|status|notification|feedback|alerts?|output)\b|消息|提示栏|通知|状态栏|输出区", re.I)
_PRIVATE = re.compile(r"口令|秘钥|密钥|身份[证證]|验证码|验密|银行卡|password|api.?key|passphrase|security.?code|\bpin\b", re.I)


def message_area(text):
    return bool(_MESSAGE.search(unicodedata.normalize("NFKC", text)))


def _caption(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().strip(" *:：").split())


def _private(label):
    return not isinstance(label, str) or sensitive_label(label) or bool(_PRIVATE.search(label))


def _bounds(box):
    if not isinstance(box, (tuple, list)) or len(box) != 4:
        return False
    if not all(type(v) in (float, int) and 0 <= v <= 1 and math.isfinite(v) for v in box):
        return False
    x, y, w, h = box
    return w > 0 and h > 0 and x + w <= 1.000001 and y + h <= 1.000001


def _hits(box, target):
    if not _bounds(target):
        return False
    x, y, w, h = target
    a, b, c, d = box
    if not (x < a+c/2 < x+w and y < b+d/2 < y+h):
        return False
    overlap = max(0, min(x+w, a+c)-max(x, a))*max(0, min(y+h, b+d)-max(y, b))
    return overlap / (w*h+c*d-overlap) >= .45


def _candidate(item):
    if type(item) is not dict or set(item) != {"label", "role", "required", "box"}:
        raise ValueError("INVALID_CANDIDATE")
    label, role, points = item["label"], item["role"], item["box"]
    if not (type(label) is str and label.isprintable() and 0 < len(label.strip()) <= 100
            and type(role) is str and role in _RECOGNIZED and type(item["required"]) is bool
            and type(points) is list and len(points) == 4
            and all(type(i) is int and 0 <= i <= 1000 for i in points)):
        raise ValueError("INVALID_CANDIDATE")
    left_px, t, r, b = points
    if not (r > left_px and b > t):
        raise ValueError("INVALID_CANDIDATE")
    return dict(label=label.strip(), role=role, required=item["required"],
                box=[left_px/1000, t/1000, (r-left_px)/1000, (b-t)/1000], state="visual", control_id=None)


def geometry_hints(controls, *, typed=False):
    """Anonymous rectangles, grid indices and optional numeric shape markers."""
    hints = []
    for c in controls:
        if (c.get("enabled") is not True or not _bounds(c.get("box"))
                or c.get("value") not in ("",None) or c.get("kind") not in {"text","check","select","date"}
                or (_private(c["label"]) and not _empty_quantity(c)) or message_area(c["label"])):
            continue
        x,y,w,h=c["box"]
        box=[round(v*1000) for v in (x,y,x+w,y+h)]
        cell=c.get("cell") or {}
        if box[0]<box[2] and box[1]<box[3]:
            hint=[*box,cell.get("row",0),cell.get("column",0)]
            if typed:
                hint.append({"text":1,"select":2,"check":3,"date":4}[c["kind"]])
            hints.append(hint)
    return hints if len(hints)<=80 else []


def review(fields, controls):
    if type(fields) is not list or len(fields) > 80:
        raise ValueError("INVALID_CANDIDATE")
    rows = [_candidate(item) for item in fields]
    matched = [[c for c in controls if _hits(item["box"], c.get("box"))] for item in rows]
    usage = Counter(c["id"] for hits in matched for c in hits)
    count = sum(item["role"] in _KINDS for item in rows)
    for item, hits in zip(rows, matched, strict=True):
        role, label = item["role"], item["label"]
        item.update(matches=len(hits),reason="visual_only")
        cell = (hits[0].get("cell") or {}) if len(hits) == 1 else {}
        grid_match = role=="input" and bool(cell) and _caption(label)==_caption(cell["header"])
        quantity = grid_match and _empty_quantity(hits[0])
        if role in {"message","unknown"} or message_area(label) or (_private(label) and not quantity):
            item.update(state="blocked",reason="message" if role=="message" or message_area(label) else "restricted")
        elif role not in _KINDS:
            item.update(state="review",reason="manual_action")
        elif len(hits) == 1:
            c, = hits
            if c["enabled"] is not True:
                item.update(state="blocked",reason="read_only")
            elif c["kind"] != _KINDS[role]:
                item.update(state="blocked",reason="wrong_kind")
            elif (_private(c["label"]) and not quantity) or message_area(c["label"]):
                item.update(state="blocked",reason="restricted")
            elif c.get("value") not in ("", "false"):
                item.update(state="blocked",reason="occupied")
            elif (usage[c["id"]] == 1 and (grid_match or _caption(c["label"]) == _caption(label))
                  and _caption(label) and _caption(label) not in {"text", "input", "edit", "field"}):
                item.update(state="bound", control_id=c["id"], label=c["label"],reason="native_match")
            else:
                item.update(state="review",reason="ambiguous" if usage[c["id"]]>1 else "label_conflict")
        elif hits:
            item.update(state="review",reason="ambiguous")
    from packages.swarm_agents.nocode_rules import button
    bound={r["control_id"] for r in rows if r["state"]=="bound"}
    eligible={c["id"] for c in controls if geometry_hints([c])}
    coverage={"missing":len(eligible-bound),"required_unresolved":sum(
        r["required"] and r["role"] in _KINDS and r["state"]!="bound" for r in rows)}
    for role,action in (("save","save"),("navigate","lookup")):
        matches=[hits[0] for item,hits in zip(rows,matched,strict=True)
                 if item["role"]==role and len(hits)==1 and hits[0]["kind"]=="button"
                 and usage[hits[0]["id"]]==1 and _caption(hits[0]["label"])==_caption(item["label"])
                 and button(hits[0]["label"],action)]
        coverage[action+"_matches"]=len(matches)
        coverage[action+"_disabled"]=sum(not c["enabled"] for c in matches)
    return {"fields":rows,"coverage":coverage, "overflow":count > 10, "inputs":count,
            "unresolved":sum(row["role"] in _KINDS and row["state"] != "bound" for row in rows)}


def _empty_quantity(c):
    """An empty native grid quantity is structural. Never weaken the money/write gate."""
    cell = c.get("cell")
    if (not isinstance(cell,dict) or c.get("kind")!="text" or c.get("value")!=""
            or type(cell.get("row")) is not int or type(cell.get("column")) is not int):
        return False
    header = cell.get("header")
    if type(header) is not str or _caption(header) not in {"quantity","qty","数量","件数"}:
        return False
    prefix, mark, _ = c["label"].rpartition(f" [{cell['row']}] {header}")
    return bool(mark and prefix and c["label"].endswith(mark) and not _private(prefix))


def blank_frame(png, controls, tables, *, empty_history=False):
    """Only a reviewed blank test form can leave this process after one-shot consent."""
    if any(t.get("complete") is not True or t.get("rows") != [] for t in tables):
        raise ValueError("PRIVATE_FRAME")
    if not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) > 4*1024*1024:
        raise ValueError("BAD_FRAME")
    with Image.open(BytesIO(png)) as img:
        if not (64 <= img.width <= 4096 and 80 <= img.height <= 4096 and img.width*img.height<=8_000_000):
            raise ValueError("BAD_FRAME")
        # Decode and rebuild pixels, dropping metadata and any appended payload.
        frame = Image.new("RGB", img.size, "white")
        frame.paste(img.convert("RGB"))
    draw = ImageDraw.Draw(frame)
    draw.rectangle((0,0,frame.width, min(60, max(36,frame.height//20))), fill="#c7cdd4")
    for c in controls:
        if (_private(c["label"]) and not _empty_quantity(c)) or c.get("sensitive") or c.get("password"):
            raise ValueError("PRIVATE_FRAME")
        if c.get("kind") == "button":
            continue
        counter = (empty_history and c.get("enabled") is False and c["kind"]=="text" and c.get("value")=="0")
        if not counter and c.get("value") != "" and not (c.get("kind") == "check" and c.get("value")=="false"):
            raise ValueError("PRIVATE_FRAME")
        if not _bounds(c.get("box")):
            raise ValueError("BAD_FRAME")
        x,y,w,h=c["box"]
        left,top,right,bottom=x*frame.width,y*frame.height,(x+w)*frame.width,(y+h)*frame.height
        if counter:
            draw.rectangle((left-1,top-1,right+1,bottom+1),fill="#c7cdd4")
        elif right-left>6 and bottom-top>6 and c.get("kind")!="check":
            draw.rectangle((left+2,top+2,right-2,bottom-2),fill="#f0f3f6")
            if c["kind"]=="select":
                _arrow(draw,left,top,right,bottom)
    output=BytesIO()
    frame.save(output, "PNG")
    return output.getvalue()


def _arrow(draw,left,top,right,bottom):
    r=min((bottom-top)/5,(right-left)/6)
    x,y=right-2*r,(top+bottom)/2
    draw.polygon([(x-r,y-r/2),(x+r,y-r/2),(x,y+r/2)],fill="#24344a")


def _rtl_label(text,width,height):
    """Shape RTL glyphs with Windows even on Pillow builds without libraqm."""
    import ctypes as ct
    import struct
    from contextlib import ExitStack
    from ctypes import wintypes as wt
    import win32con as wc
    import win32gui as g
    gdi=ct.WinDLL("gdi32")
    gdi.CreateDIBSection.restype=wt.HBITMAP
    gdi.CreateDIBSection.argtypes=[wt.HDC,ct.c_void_p,wt.UINT,ct.POINTER(ct.c_void_p),wt.HANDLE,wt.DWORD]
    info=struct.pack("<IiiHHIIiiII",40,width,-height,1,32,0,0,0,0,0,0)
    pixels=ct.c_void_p()
    with ExitStack() as stack:
        dc=g.CreateCompatibleDC(0)
        stack.callback(g.DeleteDC,dc)
        bitmap=gdi.CreateDIBSection(dc,info,0,ct.byref(pixels),None,0)
        if not bitmap or not pixels.value:
            raise ValueError("BAD_FRAME")
        stack.callback(g.DeleteObject,bitmap)
        ct.memset(pixels,255,width*height*4)
        stack.callback(g.SelectObject,dc,g.SelectObject(dc,bitmap))
        style=g.LOGFONT()
        style.lfFaceName="Tahoma"
        style.lfHeight=-max(8,min(48,round(height*.78)))
        font=g.CreateFontIndirect(style)
        stack.callback(g.DeleteObject,font)
        stack.callback(g.SelectObject,dc,g.SelectObject(dc,font))
        flags=wc.DT_SINGLELINE|wc.DT_VCENTER|wc.DT_RTLREADING|wc.DT_RIGHT|wc.DT_NOPREFIX
        g.DrawTextW(dc,text,-1,(0,0,width,height),flags)
        if not gdi.GdiFlush():
            raise ValueError("BAD_FRAME")
        raw=ct.string_at(pixels,width*height*4)
    return Image.frombytes("RGB",(width,height),raw,"raw","BGRX")


def _layout(controls, captions, bounds):
    """Draw a new image from verified empty controls. No window pixels are used."""
    from .nocode_native import _input_risk
    from packages.swarm_agents.nocode_rules import button
    width,height=bounds[2]-bounds[0],bounds[3]-bounds[1]
    if not (64<=width<=4096 and 80<=height<=4096 and width*height<=8_000_000):
        raise ValueError("BAD_FRAME")
    selected=[]
    counts=Counter(_caption(c["label"]) for c in controls)
    for c in controls:
        label=c["label"]
        if (c["kind"] not in ("text","select") or c["enabled"] is not True or c.get("value")!=""
                or c.get("password") or c.get("sensitive") or c.get("cell")
                or not _bounds(captions.get(c["id"])) or not _bounds(c.get("box"))
                or not label.isprintable() or not 0<len(label)<=100 or counts[_caption(label)]!=1
                or _private(label) or _input_risk(label) or message_area(label)
                or re.search(r"search|filter|find|query|lookup|搜索|筛选|查找|\[\d+\]$|@|[\\/]|\d{4}",label,re.I)):
            continue
        selected.append(c)
    if not selected or len(selected)>80:
        raise ValueError("PRIVATE_FRAME")
    # Only allowlisted, unique action captions are eligible for visual review.
    # No ID, button state or rectangle in the response can authorize a click.
    selected.extend(c for c in controls if c["kind"]=="button" and c.get("value","")==""
                    and _bounds(c.get("box")) and not c.get("password") and not c.get("sensitive")
                    and counts[_caption(c["label"])]==1 and c["label"].isprintable()
                    and not _private(c["label"]) and not _input_risk(c["label"])
                    and any(button(c["label"],role) for role in ("save","lookup")))
    if len(selected)>80:
        raise ValueError("PRIVATE_FRAME")
    scale=2 if max(width,height)<=2048 and width*height<=2_000_000 else 1
    width,height=width*scale,height*scale
    frame=Image.new("RGB",(width,height),"white")
    draw=ImageDraw.Draw(frame)
    for c in selected:
        x,y,w,h=c["box"]
        rect=(x*width,y*height,(x+w)*width,(y+h)*height)
        draw.rectangle(rect,outline="#53697d",width=scale,fill="#f0f3f6")
        if c["kind"]=="select":
            _arrow(draw,*rect)
        action=c["kind"]=="button"
        if action:
            draw.rectangle(rect,outline="#40576c",width=scale*2,fill="#ffffff")
            x+=w*.045
            w*=.91
        else:
            x,y,w,h=captions[c["id"]]
        size=max(9,min(48,round(h*height*.86)))
        label=c["label"]
        if any(unicodedata.bidirectional(k) in {"R","AL"} for k in label):
            layer=_rtl_label(label,max(1,round(w*width)),max(1,round(h*height)))
            frame.paste(layer,(round(x*width),round(y*height)))
            continue
        face="msyh.ttc" if re.search(r"[\u3000-\u9fff]",label) else "tahoma.ttf"
        while True:
            try:
                font=ImageFont.truetype(face,size)
            except OSError:
                font=ImageFont.load_default(size=size)
            if draw.textlength(label,font=font)<=w*width or size<=9:
                break
            size-=1
        draw.text((x*width,(y+h/2)*height),label,font=font,fill="#162638" if c["enabled"] else "#848b94",anchor="lm")
    output=BytesIO()
    frame.save(output,"PNG")
    return output.getvalue(),selected


def snapshot(driver, expected, scope, *, empty_history=False, allow_layout=False):
    """Revalidate the template before and after a native, non-activating capture."""
    if driver.scan() != expected:
        raise ValueError("TARGET_CHANGED")
    identity = driver.observation_target()
    source=expected["controls"]
    kind="masked"
    try:
        png = blank_frame(driver.capture_blank(empty_history=empty_history),source,expected["tables"],
                          empty_history=empty_history)
    except ValueError as exc:
        if not allow_layout or str(exc) not in ("native_capture_unverified","PRIVATE_FRAME"):
            raise
        if driver.scan()!=expected or identity!=driver.observation_target():
            raise ValueError("TARGET_CHANGED") from None
        captions=driver.layout_captions()
        png,source=_layout(source,captions,identity[2])
        kind="layout"
    if driver.scan() != expected or identity != driver.observation_target():
        raise ValueError("TARGET_CHANGED")
    if kind=="layout" and captions!=driver.layout_captions():
        raise ValueError("TARGET_CHANGED")
    controls = [{k:c[k] for k in ("id","kind","label","enabled","box","cell") if k in c}
                for c in source]
    for item in controls:
        item["value"] = ""
    pid, hwnd, bounds = identity
    return dict(image=base64.b64encode(png).decode("ascii"), pid=pid, hwnd=hwnd, bounds=list(bounds),
                identity=intent.digest([scope,identity,expected]), controls=controls, frame_kind=kind)
