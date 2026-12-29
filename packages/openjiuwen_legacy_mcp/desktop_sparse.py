"""One read-only Win32 → parallel UIA/visual observation per workbench discovery.

The model receives a synthetic wireframe, not the screenshot, labels, native IDs or values.
Its regions can corroborate structural controls but never create a locator or action.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor, TimeoutError as WorkerTimeout
from dataclasses import dataclass, field
import io
import json
import math
import re
from threading import BoundedSemaphore, Event
from time import monotonic

import httpx
from PIL import Image, ImageDraw, ImageFilter

from . import desktop_models, desktop_target
from .desktop_scan_archive import ScanArchive, png_data
from .desktop_region_map import match_regions as correlate

LIMIT = 6
DEADLINE = 12.0
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="desktop-layout")
_SLOTS = BoundedSemaphore(2)
_KINDS = {"input", "choice", "action", "grid", "display", "unknown"}
_STATUS = {
    "ok": "已分析", "disabled": "本次未启用", "unconfigured": "模型未配置或未授权", "skipped":"未触发",
    "unavailable": "不可用", "timeout": "超时", "busy": "视觉分析繁忙",
    "image": "未取得可用布局图", "invalid": "返回格式无法核实", "auth": "凭据被拒绝",
    "quota": "额度或频率受限", "unsupported": "模型未接受图片请求", "failed": "调用失败",
}


def public_regions(items):
    """Only identifiers, geometry, known role codes and categorical outcomes leave the archive."""
    from .desktop_region_report import STATE, PROBE, KIND, METHOD
    if not isinstance(items,list):
        return []
    clean=[]
    for item in items[:24]:
        if not isinstance(item,dict):
            continue
        key=item.get("id")
        box=item.get("bounds")
        if (not isinstance(key,str) or not re.fullmatch(r"V[0-9]{2}",key)
                or not isinstance(box,list) or len(box)!=4
                or not all(type(n) is int and 0<=n<=1000 for n in box)):
            continue
        row={"id":key,"bounds":box}
        for label_key,allowed in (("kind",_KINDS),("role",KIND),("state",STATE),("probe",PROBE),
                              ("method",METHOD),("refined",_KINDS),("origin",("model","local"))):
            value=item.get(label_key)
            if isinstance(value,str) and value in allowed:
                row[label_key]=value
        if isinstance(item.get("target"),str) and re.fullmatch(r"[WU][0-9]{2,4}",item["target"]):
            row["target"]=item["target"]
        clean.append(row)
    return clean


def region_details(records):
    refined={r["parent"]:r["kind"] for r in records.get("refinements",[])}
    items=[]
    for region in records.get("regions",[]):
        plan=region.get("plan",{})
        items.append(dict(id=region["id"],kind=region["kind"],state=region["state"],
                          bounds=[round(1000*v) for v in region["box"]],
                          target=region.get("target"),method=plan.get("method"),origin=plan.get("source"),
                          role=region.get("analysis",plan).get("role"),refined=refined.get(region["id"]),
                          probe=region.get("probe",{}).get("status")))
    return public_regions(items)


def region_note(report):
    from .desktop_region_report import PROBE, STATE, KIND
    rows=[]
    for row in public_regions(report.get("region_details")):
        x,y,w,h=row["bounds"]
        horizontal="左" if x+w/2<333 else "右" if x+w/2>667 else ""
        vertical="上" if y+h/2<333 else "下" if y+h/2>667 else "中"
        location=horizontal+vertical+"部"
        text=f"{row['id']} {location}（中心约 {round((x+w/2)/10)}%、{round((y+h/2)/10)}%） · "+KIND.get(row.get("kind"),"待判定")
        if row.get("refined"):
            text+=" · 复看 "+KIND.get(row["refined"],"待判定")
        if row.get("origin")=="model" and row.get("role") not in (None,"unknown",row.get("kind")):
            text+=" · 推测 "+KIND[row["role"]]
        text+=" · "+STATE.get(row.get("state"),"待核对")
        if row.get("probe"):
            text+=" · "+PROBE[row["probe"]]
        rows.append(text)
    return "\n".join(rows)


def public_scan(raw):
    """Allowlist persisted discovery facts. Never echo a stored message, name or screenshot."""
    if not isinstance(raw,dict):
        return {}
    report={}
    for key in ("uia_status","vlm_status"):
        status=raw.get(key)
        if not isinstance(status,str) or status not in _STATUS:
            return {}
        report[key]=status
    for key in ("win32_count","uia_added","regions","overlaps","conflicts","cua_zoomed","cua_requested"):
        value=raw.get(key)
        if type(value) is int and 0<=value<=4096:
            report[key]=value
    if type(raw.get("vlm_requested")) is bool:
        report["vlm_requested"]=raw["vlm_requested"]
    if isinstance(raw.get("unmatched"),list):
        report["visual_only"]=len(raw["unmatched"][:32])
    details=public_regions(raw.get("region_details"))
    if details:
        report["region_details"]=details
    return report if "win32_count" in report else {}


def scan_note(report):
    if not report:
        return ""
    if report["vlm_status"]=="skipped":
        return f"Win32 交互控件 {report['win32_count']} 个，未触发并行补充识别。"
    uia=(f"补充 {report['uia_added']} 个" if report["uia_status"]=="ok" and "uia_added" in report
         else _STATUS[report["uia_status"]])
    note=f"Win32 交互控件 {report['win32_count']} 个，UIA {uia}，VLM {_STATUS[report['vlm_status']]}。"
    if report.get("cua_requested"):
        note+=f"CUA 放大 {report.get('cua_zoomed',0)}/{report['cua_requested']} 项通过校验。"
    if report["vlm_status"]=="ok" and "visual_only" in report:
        note+=f"仅有视觉线索的区域 {report['visual_only']} 个，未作为写入目标。"
    return note


def wireframe(png, anchors):
    """Keep only long straight line segments. Draw on a new canvas, never a pixel overlay."""
    with Image.open(io.BytesIO(png)) as original:
        if min(original.size)<8 or original.width*original.height>16_777_216:
            raise ValueError("frame size")
        original.thumbnail((960,720))
        gray=original.convert("L")
    w,h=gray.size
    diagram=Image.new("RGB",(w,h),"white")
    draw=ImageDraw.Draw(diagram)
    edges=gray.filter(ImageFilter.FIND_EDGES).point(lambda v: 255 if v>=40 else 0)
    for vertical,plane in ((False,edges),(True,edges.transpose(Image.Transpose.TRANSPOSE))):
        pixels=plane.tobytes()
        width=plane.width
        # Short strokes, contours and glyphs never enter the outbound diagram.
        runs=re.compile(b"\xff{"+str(max(22,width//30)).encode()+b",}")
        lines=set()
        for y in range(2,plane.height-2):
            for match in runs.finditer(pixels[y*width:(y+1)*width]):
                a,b=match.span()
                lines.add((4*round(a/4),4*round(b/4),4*round(y/4)))
        for a,b,c in sorted(lines,key=lambda v:v[0]-v[1])[:360]:
            draw.line((c,a,c,b) if vertical else (a,c,b,c),fill="#697689",width=2)
    for x,y,bw,bh in anchors:
        if min(x,y)>=0 and min(bw,bh)>0 and x+bw<=1.01 and y+bh<=1.01:
            draw.rectangle((x*w,y*h,(x+bw)*w,(y+bh)*h),outline="#116bcd",width=2)
    return diagram


def regions(text,*,indexes=None,rejected=None):
    """Validate the provider response without discarding overlapping observations."""
    if not isinstance(text,str) or len(text)>12000:
        raise ValueError("response")
    fence=re.fullmatch(r"\s*```(?:json)?\s*(\{.*\})\s*```\s*",text,re.I|re.S)
    raw=json.loads(fence[1] if fence else text)
    if not isinstance(raw,dict) or set(raw)!={"regions"} or not isinstance(raw["regions"],list):
        raise ValueError("regions")
    if len(raw["regions"])>24:
        raise ValueError("count")
    boxes=[]
    if indexes is not None and rejected is not None:
        for i,region in enumerate(raw["regions"],1):
            try:
                entry=regions(json.dumps({"regions":[region]}))[0]
            except (ValueError,TypeError,OverflowError):
                rejected.append(f"V{i:02d}")
                continue
            indexes.append(i)
            boxes.append(entry)
        if rejected and not boxes:
            raise ValueError("no usable regions")
        return boxes
    for region in raw["regions"]:
        if (not isinstance(region,dict) or set(region)!={"kind","box"}
                or not isinstance(region["kind"],str) or region["kind"] not in _KINDS):
            raise ValueError("region")
        box=region["box"]
        if (not isinstance(box,list) or len(box)!=4 or
                any(type(x) not in (int,float) or not 0<=x<=1000 or not math.isfinite(x) for x in box)):
            raise ValueError("coordinates")
        x,y,w,h=box
        if min(w,h)<2 or x+w>1000 or y+h>1000:
            raise ValueError("range")
        normalized=tuple(v/1000 for v in box)
        boxes.append((region["kind"],normalized))
    return boxes


async def analyze(config, layout, timeout, transport, capture=None):
    prompt=("请分析无文字的 Windows 窗口布局。蓝框是原生控件范围，灰线是窗口边界和可能的自绘控件。"
            "标出疑似输入框、选择器、按钮、表格或只读区域，不要把列表各行、图标、内部子框当作独立字段。"
            "不确定可标 unknown，无证据返回空数组。仅返回 JSON 对象，唯一键 regions，至多 24 项。"
            "每项仅含 kind（input、choice、action、grid、display、unknown 之一）和 box。"
            "box 是 [左,上,宽,高]，以整张图左上角为原点，横纵分别归一到 0 至 1000 的整数，必须在图内。")
    content=[desktop_models.image_url(layout),dict(type="text",text=prompt)]
    async with asyncio.timeout(timeout):
        return await desktop_models.completion(config,[dict(role="user",content=content)],
            limit=1600,timeout=timeout,transport=transport,json_mode=config[0].startswith("https://api.deepseek.com/"),
            **({"capture":capture} if capture else {}))




@dataclass
class VisualResult:
    status: str = "unavailable"
    model: str = ""
    sent: bool = False
    tokens: int | None = None
    boxes: list = field(default_factory=list)
    indexes: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    ms: int = 0
    png: bytes = field(default=b"",repr=False)


class SparseScan:
    """Request-scoped. Never scheduled by a per-field scan, readback, or write guard."""
    def __init__(self, lease, resolve, *, preview=False, transport=None, runtime=None,
                 profile="", resolve_main=None, keep_frame=False):
        self.lease=lease
        self.resolve=resolve
        self.preview=preview
        self.transport=transport
        self.metadata={}
        self.frame=None
        self.rect=None
        self.nodes=None
        self.used=False
        self.links=[]
        self.request_started=Event()
        self.runtime=runtime
        self.profile=profile
        self.resolve_main=resolve_main
        self.keep_frame=keep_frame
        self.archive=None
        self.records={}
        self.uia_raw=[]
        self.annotated=None
        self.annotation_count=0

    def native_only(self,count):
        self.metadata=dict(mode="win32",enhanced=False,threshold=LIMIT,win32_count=count,
            uia_status="skipped",uia_added=0,vlm_status="skipped",vlm_requested=False,
            model_name="",latency_ms=0,tokens=None,suggestions=[],
            summary=f"Win32 交互控件 {count} 个，超过 {LIMIT} 个，未触发并行补充识别。")

    def for_bindings(self,bindings,params):
        data=self.evidence()
        if not self.links:
            return data
        lookup={}
        for i,key in enumerate(params,1):
            if i>96 or key not in bindings:
                continue
            node=bindings[key].node
            identity=(node.control_id,node.class_name,node.rel_bbox)
            lookup[identity]=f"F{i}" if identity not in lookup else None
        pairs=[]
        for pair,identity in zip(data["matches"],self.links, strict=False):
            ref=lookup.get(identity)
            pairs.append(dict(pair,ref=ref) if ref else dict(pair))
        data["matches"]=pairs
        return data

    def event(self):
        meta=self.metadata
        return dict(step="desktop_recognition",role="vision",intent="控件识别",action=meta["mode"],
                    status="verified" if meta["vlm_status"] in ("ok","skipped") else "unconfirmed",
                    detail=meta["summary"],model=meta["model_name"],ms=meta["latency_ms"],
                    tokens=meta["tokens"],recognition=self.evidence())

    def check(self,be,hwnd,rect):
        if not self.lease or self.lease.backend is not be:
            raise desktop_target.WindowRefused("WINDOW_CHANGED","识别窗口与绑定窗口不符。")
        self.lease.check(hwnd)
        if be._window_rect(hwnd)!=rect:
            raise desktop_target.WindowRefused("WINDOW_CHANGED","窗口在识别期间发生移动或缩放，请重新识别。")

    def _visual(self,be,hwnd,rect,anchors,start,stop):
        result=VisualResult()
        capture=None
        try:
            config=self.resolve()
            if not config:
                result.status="unconfigured"
                return result
            result.model=re.sub(r"[^\w./:-]","",config[1])[:80]
            self.check(be,hwnd,rect)
            try:
                png,captured=be.capture_window_png(hwnd)
                if captured!=rect:
                    raise desktop_target.WindowRefused("WINDOW_CHANGED","视觉图像与所选窗口范围不一致。")
                layout=wireframe(png,anchors)
                result.png=png
                if self.archive:
                    self.archive.file("original.png",png)
                    self.archive.file("layout.png",png_data(layout))
                    with Image.open(io.BytesIO(png)) as frame:
                        self.archive.update(image_size=list(frame.size),status="captured")
            except desktop_target.WindowRefused as exc:
                if exc.status not in {"IMAGE_CAPTURE_FAILED","IMAGE_BLANK","IMAGE_SCOPE_DENIED"}:
                    raise
                result.status="image"
                return result
            except (OSError,ValueError,RuntimeError,Image.DecompressionBombError):
                result.status="image"
                return result
            self.check(be,hwnd,rect)
            remaining=DEADLINE-(monotonic()-start)
            if stop.is_set() or remaining<=.25:
                result.status="timeout"
                return result
            if self.archive:
                capture=self.archive.call("vlm",result.model)
            result.sent=True
            self.request_started.set()
            answer,result.tokens=asyncio.run(analyze(config,layout,remaining,self.transport,capture))
            result.boxes=regions(answer,indexes=result.indexes,rejected=result.rejected)
            result.status="ok"
        except desktop_target.WindowRefused:
            raise
        except (TimeoutError,httpx.TimeoutException):
            result.status="timeout"
        except httpx.HTTPStatusError as exc:
            code=exc.response.status_code
            result.status=("auth" if code in (401,403) else "quota" if code in (402,429) else
                           "unsupported" if code in (400,415,422) else "failed")
        except (ValueError,KeyError,TypeError,IndexError,RecursionError):
            result.status="invalid" if result.sent else "unconfigured"
        except Exception:
            result.status="failed"
        finally:
            result.ms=round(1000*(monotonic()-start))
            if capture:
                capture(status=result.status,tokens=result.tokens)
        return result

    def run(self,be,hwnd,rect,native,count,read_uia):
        self.check(be,hwnd,rect)
        if self.runtime:
            self.archive=ScanArchive(self.runtime,self.profile)
        status="interrupted"
        try:
            result=self._run(be,hwnd,rect,native,count,read_uia)
            status=("complete" if self.metadata.get("enhanced") and not self.records.get("rejected") and
                    self.metadata.get("review_status","not_needed") in ("ok","not_needed") else "partial")
            return result
        except desktop_target.WindowRefused as exc:
            status=exc.status
            raise
        finally:
            if self.archive:
                if self.metadata:
                    self.metadata["scan_id"]=self.archive.id
                    self.metadata["tokens"]=sum(c.get("tokens",0) for c in self.archive.info["calls"])
                self.archive.publish(status=status,summary=dict(self.metadata),**self.records)
                if self.archive.failed and self.metadata:
                    self.metadata["summary"]+=" 本地识别档案写入不完整。"
                    self.metadata["archive_incomplete"]=True

    def _run(self,be,hwnd,rect,native,count,read_uia):
        self.used=True
        failure=None
        self.rect=rect
        start=monotonic()
        stop=Event()
        future=None
        visual=VisualResult(status="disabled" if not self.resolve else "busy")
        if self.resolve and _SLOTS.acquire(blocking=False):
            try:
                anchors=tuple(n.rel_bbox for n in native if n.enabled and n.visible)
                future=_POOL.submit(self._visual,be,hwnd,rect,anchors,start,stop)
                future.add_done_callback(lambda _: _SLOTS.release())
            except Exception:
                _SLOTS.release()
                visual.status="failed"
        try:
            # The model worker has already been submitted when UIA starts on the calling thread.
            try:
                merged,added,uia=read_uia()
            except desktop_target.WindowRefused as exc:
                if exc.status not in ("UIA_TIMEOUT","CONTROL_SCAN_FAILED"):
                    raise
                if not self.preview:
                    failure=exc
                merged,added,uia=native,0,"timeout" if exc.status=="UIA_TIMEOUT" else "failed"
            uia_ms=round(1000*(monotonic()-start))
            if future:
                try:
                    visual=future.result(timeout=max(0,DEADLINE-(monotonic()-start))+.15)
                except WorkerTimeout:
                    visual=VisualResult(status="timeout",sent=self.request_started.is_set(),
                                        ms=round(1000*(monotonic()-start)))
        finally:
            stop.set()
            if future:
                future.cancel()
        size=None
        if visual.png:
            with Image.open(io.BytesIO(visual.png)) as image:
                size=image.size
        self.records["rejected"]=visual.rejected
        matches=correlate(visual.boxes,merged,self.links,extra=self.uia_raw,size=size,records=self.records,
                          indexes=visual.indexes)
        if self.archive:
            self.archive.update(status="first_pass",**self.records)
        try:
            self.check(be,hwnd,rect)
        except desktop_target.WindowRefused:
            # Keep the dated picture and proposals for diagnosis. Never adopt these as a live form.
            if self.archive and visual.png:
                self._draw(visual.png)
            raise
        summary=(f"Win32 交互控件 {count} 个，UIA "+
                 (f"补充 {added} 个" if uia=="ok" else _STATUS[uia])+
                 f"，VLM {_STATUS[visual.status]}。")
        if visual.status=="ok":
            summary+=(f"视觉区域 {matches['regions']} 个，与控件重合 {matches['overlaps']} 个，"
                      f"分类分歧 {matches['conflicts']} 个，未绑定 {len(matches['unmatched'])} 个。")
        if visual.rejected:
            summary+=f" {len(visual.rejected)} 个候选格式无效，未参与匹配。"
        self.metadata=dict(mode="sparse_layout",enhanced=visual.status=="ok",threshold=LIMIT,
            win32_count=count,uia_status=uia,uia_added=added,uia_ms=uia_ms,vlm_status=visual.status,
            vlm_requested=visual.sent,model_name=visual.model,latency_ms=visual.ms,tokens=visual.tokens,
            renamed_count=0,pruned_count=0,summary=summary,suggestions=[],**matches)
        if visual.png:
            self._review_frame(be,hwnd,rect,visual,allow_probe=failure is None and uia!="timeout")
            self.check(be,hwnd,rect)
        self.metadata["region_details"]=region_details(self.records)
        if matches.get("duplicates"):
            self.metadata["summary"]+=f" 另保留 {matches['duplicates']} 个重叠候选。"
        if failure is not None:
            # A visual result cannot turn an incomplete UIA safety read into a write permit.
            raise failure
        if self.preview or self.keep_frame:
            self.frame=visual.png
        if self.preview:
            self.nodes=merged
        return merged,added

    def _review_frame(self,be,hwnd,rect,visual,*,allow_probe):
        if visual.status=="ok" and self.resolve_main:
            try:
                from .desktop_region_review import review_regions
                review_regions(self,be,hwnd,rect,visual.png,allow_probe=allow_probe)
            except desktop_target.WindowRefused:
                # Archive the original findings, not the new page, even when live checks are stopped.
                self.metadata["review_status"]="moved"
                self._draw(visual.png)
                raise
            except Exception:
                self.metadata["review_status"]="failed"
                self.metadata["summary"]+=" 局部复核未完成，已保留首次结果。"
        self._draw(visual.png)

    def _draw(self,png):
        items=self.records["controls"]+self.records["regions"]+self.records.get("refinements",[])
        try:
            from .desktop_region_report import overlay
            self.annotated=overlay(png,items)
            self.annotation_count=len(items)
            if self.archive:
                self.archive.file("annotated.png",self.annotated)
        except Exception:
            self.metadata["summary"]+=" 标注图生成失败。"
            if self.archive:
                self.archive.error()

    def evidence(self):
        return {k:self.metadata[k] for k in ("win32_count","uia_status","uia_added","vlm_status","vlm_requested",
            "regions","overlaps","conflicts","unmatched","matches","scan_id","review_status",
            "region_details","reviewed","supported","duplicates","cua_zoomed","cua_requested") if k in self.metadata}
