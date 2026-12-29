"""Request-local openJiuwen CUA ports. The model never receives SDK or OS capabilities."""
from __future__ import annotations

import asyncio
import base64
import io
from contextvars import copy_context
from time import monotonic

from PIL import Image

from .cua_desktop import CuaRefused, _require, _Snapshot, _window
from .desktop_scan_archive import png_data


class _Frame(_Snapshot):
    """The SDK sees only the anonymous captured window, in original PNG pixel units."""

    def __init__(self,window,image,expected):
        super().__init__(window)
        self.image=image
        self.expected=expected
        self.selected=False
        self.result=None

    def activate(self,window_id):
        _require(not self.selected and window_id==self.window.window_id)
        self.selected=True
        return True

    def screenshot(self,box):
        _require(self.selected and self.result is None and tuple(box)==self.expected)
        x,y,w,h=self.expected
        self.result=png_data(self.image.crop((x,y,x+w,y+h)))
        return self.result


async def zoom(lease,image,box):
    """Invoke the pinned SDK zoom tool and verify its image, scope and exact crop transform."""
    from openjiuwen.harness.tools.cua.desktop_tools import CuaDesktop, build_cua_desktop_tools

    x,y,w,h=box
    width,height=image.size
    _require(all(type(n) is int for n in box) and w>0 and h>0 and x>=0 and y>=0
             and x+w<=width and y+h<=height)
    left,top=max(0,round(x-w*.2)),max(0,round(y-h*.2))
    right,bottom=min(width,round(x+w+w*.2)),min(height,round(y+h+h*.2))
    crop=(left,top,right-left,bottom-top)
    window=_window(lease.pid,lease.hwnd,(0,0,width,height))
    port=_Frame(window,image,crop)
    sdk=CuaDesktop(backend_factory=lambda:port)
    [tool]=build_cua_desktop_tools(desktop=sdk,names=("zoom",))
    _require(tool.card.name=="zoom")
    result=await tool.invoke(dict(pid=lease.pid,window_id=lease.hwnd,x1=x,y1=y,x2=x+w,y2=y+h))
    _require(result.success is True and result.error is None and bool(port.result))
    [item]=result.data["multimodal"]
    _require(item.get("source")=="cua" and item.get("source_path")=="zoom"
             and item.get("type")=="image" and item.get("mime_type")=="image/png")
    prefix,_,encoded=item["data_url"].partition(",")
    _require(prefix=="data:image/png;base64")
    verified=base64.b64decode(encoded,validate=True)
    _require(verified==port.result)
    return verified,crop


async def zoom_batch(lease,png,targets,deadline):
    """Only approved V identifiers from this scan. The sending layer still uses wireframes."""
    crops={}
    records=[]
    with Image.open(io.BytesIO(png)) as image:
        image.load()
        for row in targets:
            begin=monotonic()
            receipt=dict(region=row["id"],tool="zoom",origin="main",status="unavailable")
            try:
                remaining=deadline-begin
                if remaining<=0:
                    raise TimeoutError
                async with asyncio.timeout(min(4,remaining)):
                    data,transform=await zoom(lease,image,row["pixels"])
                crops[row["id"]]=(data,transform)
                receipt.update(status="verified",source="openjiuwen.cua",crop=list(transform))
            except TimeoutError:
                receipt["status"]="timeout"
            except Exception:
                # A failed observation is never counted as an SDK success.
                receipt["status"]="unavailable"
            receipt["ms"]=round(1000*(monotonic()-begin))
            records.append(receipt)
    return crops,records


async def left_click(lease,rect,point,effect):
    """One execution-time click on the approved editor. No retries or global input."""
    _require(len(point)==2 and all(type(value) is int for value in point))
    await checked_input(lease,rect,"click",point,None,effect)


async def checked_input(lease,rect,op,point,text,effect):
    """Run one SDK callback on its owner loop. No default backend, clipboard or global keys."""
    from .private_cua import _Tool

    left,top,width,height=rect
    win=_window(lease.pid,lease.hwnd,(left,top,left+width,top+height))
    lease.check(win.window_id)
    # Some SDK executors do not propagate contextvars on their round trip to the owner loop.
    # Keep this call's actual lease and WriteGate. The callback must still validate both.
    request_context=copy_context()
    errors=[]
    def guarded(closed):
        try:
            request_context.run(effect,closed)
        except Exception as exc:
            errors.append(exc)
            raise
    async def send(tool,**inputs):
        try:
            await tool.run(**inputs)
        except Exception:
            if errors:
                raise errors[0] from None
            raise
    if op=="click":
        x,y=point
        _require(left<=x<left+width and top<=y<top+height)
        tool=_Tool(win,"click",(x,y,"left",1),guarded)
        await send(tool,x=x-left,y=y-top)
    elif op=="type_text":
        _require(type(text) is str and text.isprintable() and 0<len(text)<=1024)
        tool=_Tool(win,"type_text",(text,),guarded)
        await send(tool,text=text)
    else:
        raise CuaRefused("unsupported_action")
    _require(tool.used and tool.done)
    lease.check(win.window_id)
