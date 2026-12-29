"""Run user-named visual fields inside the ordinary draft's gate and readback."""
from __future__ import annotations

import asyncio
import io
from dataclasses import replace
from threading import Event

from PIL import Image

from . import desktop_context_click as context, desktop_session, desktop_target, desktop_uia
from . import desktop_cua_tools as sdk, desktop_cua_targets as targets, desktop_region_probe as probe
from .desktop_adapter import control_kind, _bbox_iou, _DESKTOP_BUTTON_CLASSES
from .desktop_money import profile_limit_reason
from .desktop_fields import normalized
from .desktop_editor_lookup import NoEditor, find as find_editor
from .desktop_scan_archive import _SCAN
from . import intent


def input_specs(profile,values):
    if not profile:
        return {}
    return {c.control_name:c for c in getattr(profile,"controls",()) if context.visual(c) and c.control_name in values}


def _current(lease,item):
    lease.check()
    be=lease.backend
    rect=be._window_rect(lease.hwnd)
    context.check(list(rect[2:])==item["size"] and list(be._window_and_monitor_dpi(lease.hwnd))==item["dpi"],
                  "视觉输入框所在窗口尺寸或 DPI 有变化，请重新识别。")
    point=context.point_for(rect,item["box"])
    hit=context.locate(lease,point)
    context.check(hit[2]==item["hit_class"] and hit[0]==item["hit_window"],
                  "已命名的区域所属控件变化，请重新确认。")
    state=context.thread_state(hit[1])
    context.check(not (state.hwndMenuOwner or state.flags&0x1E or state.hwndCapture or state.hwndMoveSize),
                  "请先关闭菜单或弹窗，再执行填写。")
    return rect,point,hit


def _target(lease,item,diagnostic=None):
    rect,point,hit=_current(lease,item)
    native=control_kind(hit[2])=="edit" and hit[0]!=lease.hwnd
    port="Win32" if native else "UIA"
    x,y,w,h=item["box"]
    left_px,t,width,height=rect
    box=(left_px+round(width*x),t+round(height*y),round(width*w),round(height*h))
    if native:
        box=lease.backend._window_rect(hit[0])
        context.check(probe._contains(box,point))
    else:
        auto=desktop_uia.auto
        if auto is None:
            raise NoEditor("尚无可读回的编辑器。")
        with auto.UIAutomationInitializerInThread():
            ctrl=find_editor(auto,lease,point,box,hit[0],diagnostic=diagnostic)
            box=probe._geometry(ctrl)
            if ctrl.GetPattern(auto.PatternId.ValuePattern) is None:
                port="UIA.Text"
    return targets.Target(item["name"],item["region"],item["region"],item["name"],tuple(rect),
                          tuple(box),port,hit[0])


def _editable_attribute(value):
    # UIA providers expose VARIANT_FALSE as bool False or integer zero. Unknown is not writable.
    return value is False or (type(value) is int and value==0)


def _select_existing_text(pattern,expected_text):
    """Select exactly this editor's text. No global Select All, deletion or keyboard shortcuts."""
    document=pattern.DocumentRange
    raw=document.GetText(4097)
    targets.require(isinstance(raw,str) and len(raw)<=4096 and raw.rstrip("\r\n")==expected_text,
                    "执行期间原文发生变化，未覆盖。")
    targets.require(document.Select(),"编辑器未接受全文选择，未追加或清空文字。")
    ranges=pattern.GetSelection()
    targets.require(len(ranges)==1 and ranges[0].GetText(4097)==raw
                    and pattern.DocumentRange.GetText(4097)==raw,
                    "无法确认已选中该输入框的全部原文，未追加或清空文字。")


def _access(lease,target,op="read",value=None,closed=None,*,expected_text="",on_write=None):
    def resolve(auto):
        diagnostic={}
        ctrl=find_editor(auto,lease,target.center,target.box,target.child,diagnostic=diagnostic)
        return ctrl,diagnostic.get("source")=="host_tree"
    if target.port!="UIA.Text":
        return targets.access(lease,target,op,value,closed,lookup=resolve,
                              expected_text=expected_text,on_write=on_write)
    # Rich editors may expose a readable TextPattern without a settable ValuePattern.
    auto=desktop_uia.auto
    lease.check()
    targets.require(auto and lease.backend._window_rect(lease.hwnd)==target.rect)
    with auto.UIAutomationInitializerInThread():
        ctrl,from_host=resolve(auto)
        targets.require(ctrl and ctrl.ControlTypeName in ("EditControl","DocumentControl"))
        targets.require(probe.editor_scope(ctrl,lease,target.child,host_tree=from_host)[0],
                        "未能重新核实富文本编辑器的宿主窗口，未输入。")
        targets.require(ctrl.IsEnabled and ctrl.IsKeyboardFocusable and not ctrl.IsPassword and not ctrl.IsOffscreen
                        and targets.safe_name(str(ctrl.Name or "")) and targets.safe_name(str(ctrl.AutomationId or "")))
        pattern=ctrl.GetPattern(auto.PatternId.TextPattern)
        targets.require(pattern is not None,"目标未提供文字回读接口。")
        text_range=pattern.DocumentRange
        read_only=text_range.GetAttributeValue(auto.TextAttributeId.IsReadOnlyAttribute)
        targets.require(_editable_attribute(read_only) and probe._geometry(ctrl)==target.box,
                        "富文本框的编辑权限或位置无法核实。")
        runtime=tuple(ctrl.GetRuntimeId() or ())
        signature=intent.digest([runtime,lease.pid,int(ctrl.ProcessId),target.child,target.box])
        targets.require(runtime and (not target.identity or target.identity==signature))
        current=text_range.GetText(4097)
        targets.require(isinstance(current,str) and len(current)<=4096)
        current=current.rstrip("\r\n")
        if op=="read":
            return signature,current,bool(ctrl.HasKeyboardFocus)
        targets.require(target.identity and not closed.is_set() and current==expected_text,
                        "执行期间原文发生变化或操作已取消，未覆盖。")
        if op in ("click","focus"):
            targets.require(ctrl.SetFocus(),"未能聚焦富文本框。")
            return
        targets.require(op=="type_text" and type(value) is str and value.isprintable())
        encoded=value.encode("utf-16-le")
        if current:
            targets.require(ctrl.HasKeyboardFocus,"富文本框未获得焦点，未覆盖。")
            _select_existing_text(pattern,current)
        for i in range(0,len(encoded),2):
            targets.require(not closed.is_set() and ctrl.HasKeyboardFocus)
            lease.check(rescan=False)
            hit=context.locate(lease,target.center)
            targets.require(hit[0]==target.child and context.thread_state(hit[1]).hwndFocus==target.child)
            targets.require(lease.backend._window_rect(lease.hwnd)==target.rect)
            if i==0 and on_write:
                on_write()
            targets._native_message(target.child,0x102,int.from_bytes(encoded[i:i+2],"little"),1)


def _anchor(lease,item,runtime):
    """A custom editor must still look like the exact surface the user approved."""
    context.check(_SCAN.fullmatch(item["scan_id"]))
    path=runtime/"recognition"/item["scan_id"]/"original.png"
    context.check(path.is_file() and path.resolve()==path.absolute(),"找不到登记时的原图，请重新确认。")
    current,rect=lease.backend.capture_window_png(lease.hwnd)
    with Image.open(path) as original,Image.open(io.BytesIO(current)) as fresh:
        context.check(original.size==fresh.size and context.same_area(
            context._sample(original,item["box"]),context._sample(fresh,item["box"])),
            "视觉输入位置的内容已变化，未按旧位置输入。")
    return rect


def _uia_caret(lease,point,hit,item):
    """A web-style editor may report a collapsed UIA text selection but no Win32 caret."""
    auto=desktop_uia.auto
    if auto is None:
        return False
    try:
        with auto.UIAutomationInitializerInThread():
            focused=auto.GetFocusedControl()
            if (not focused or not probe.editor_scope(focused,lease,hit[0])[0]
                    or not focused.HasKeyboardFocus or focused.IsPassword or not focused.IsEnabled
                    or focused.IsOffscreen or focused.ControlTypeName not in {"EditControl","DocumentControl"}
                    or not targets.safe_name(str(focused.AutomationId or ""))
                    or not targets.safe_name(str(focused.Name or ""))):
                return False
            pattern=focused.GetPattern(auto.PatternId.TextPattern)
            if not pattern:
                return False
            selection=pattern.GetSelection()
            if len(selection)!=1 or selection[0].GetText(1)!="":
                return False
            if not _editable_attribute(selection[0].GetAttributeValue(auto.TextAttributeId.IsReadOnlyAttribute)):
                return False
            geometry=selection[0].GetBoundingRectangles()
            if len(geometry)!=1:
                return False
            loc=geometry[0]
            if loc.right-loc.left>6 or loc.bottom<=loc.top:
                return False
            return _in_region(lease,item,loc.left,(loc.top+loc.bottom)//2)
    except Exception:
        return False


def _in_region(lease,item,cx,cy):
    left,top,width,height=lease.backend._window_rect(lease.hwnd)
    x,y,w,h=item["box"]
    return (left+x*width-2<=cx<=left+(x+w)*width+2
            and top+y*height-2<=cy<=top+(y+h)*height+2)


def _caret(lease,point,hit,item):
    """Require a live, in-region text caret in the bound host, even after a focus request."""
    import win32gui as gui
    import win32process
    from .private_cua import _user32
    state=context.thread_state(hit[1])
    owner=state.hwndFocus
    message="登记区域已定位，但未确认区域内的文字光标。请将光标放入该输入框后再核对。"
    targets.require(owner and owner==hit[0] and _user32().IsWindowUnicode(owner),message)
    targets.require(win32process.GetWindowThreadProcessId(owner)==(hit[1],lease.pid)
                    and not gui.GetWindowLong(owner,-16)&0x820 and not state.hwndMenuOwner
                    and not state.hwndCapture and not state.flags&0x1E,message)
    if state.hwndCaret==owner:
        cx,cy=gui.ClientToScreen(owner,(state.rcCaret.left,state.rcCaret.top))
        targets.require(_in_region(lease,item,cx,cy),"文字光标在登记区域之外，已停止输入。")
    else:
        targets.require(_uia_caret(lease,point,hit,item),message)
    return owner


class NamedDraft:
    def __init__(self,agent,registered,lease,execution,values,specs,steps):
        self.agent=agent
        self.registered=registered
        self.lease=lease
        self.runtime=execution.db.parent
        self.directory=getattr(agent,"profiles_dir",None) or self.runtime/"desktop_profiles"
        self.steps=steps
        self.rows={}
        self.ready={}
        self.readers={}
        self.values={k:values[k] for k in specs}
        self.items={k:context.load_binding(self.runtime,registered,s) for k,s in specs.items()}
        self.approval=intent.digest(self.items) if specs else ""
        self.used=set()
        self.errors=[]
        self.pending=[]
        self.diagnostics={}

    def check(self):
        self.lease.check()
        context.check(desktop_session.registered_profile(self.directory,self.registered.profile_id)==self.registered)
        context.check(self.approval==intent.digest(self.items))

    def note(self,key,tool,state,detail):
        self.steps.append(dict(step="desktop_cua",role="runner",intent="命名文字框",
            action=tool,status=state,target_ref=self.items[key]["region"],detail=f"{key} · {detail}",
            editor_check=dict(self.diagnostics.get(key,{}))))

    def prepare(self,mapping):
        if not self.items:
            return
        context.check(self.lease and self.registered.window_binding)
        self.check()
        desktop_session.application(self.agent.backend,self.lease.pid,self.lease.title,self.registered)
        context.check(not self.agent._check_numeric_high_risk(self.values),"请通过原审批流程核对风险资料。")
        seen=[]
        for key,item in self.items.items():
            self.rows[key]=dict(field=key,attempted=False,changed=None,verified=None)
            value=self.values[key]
            try:
                targets.require(type(value) is str and 0<len(value)<=1024 and value.isprintable(),
                                "仅支持非空单行文字。")
                targets.require(targets.safe_name(key),"敏感资料不能使用视觉输入框。")
                risk=self.registered.high_risk_threshold_field
                if risk and normalized(risk)==normalized(key):
                    targets.require(not profile_limit_reason(self.registered,value),"需通过原审批流程。")
                targets.require(all(_bbox_iou(b.node.rel_bbox,item["box"])<.35 for b in mapping.values()),
                                "此位置已由普通字段指定。")
                rect,point,hit=_current(self.lease,item)
                context.check_editor_point(self.registered,item["box"])
                targets.require(control_kind(hit[2]) not in _DESKTOP_BUTTON_CLASSES,
                                "命中按钮或菜单，已停止。")
                details=self.diagnostics[key]={"window_verified":True,"size_and_dpi_verified":True}
                try:
                    target=_target(self.lease,item,details)
                    identity,old,_=_access(self.lease,target)
                except NoEditor as missing:
                    targets.require("source" not in details,"编辑器在复查时已不可用，未派发操作。")
                    targets.require(control_kind(hit[2]) not in {"button","edit","combobox","static"}
                                    and item.get("custom_editor") is True
                                    and (item.get("focus_on_execute") is True or item.get("button")=="left"),
                                    "未找到独立编辑器，且没有可用的文字框登记。")
                    targets.require(_anchor(self.lease,item,self.runtime)==rect)
                    details["anchor_verified"]=True
                    self.ready[key]=("focus",rect,point,hit,None,None)
                    self.pending.append(key)
                    self.note(key,"plan","pending",f"登记区域画面一致。{missing}实际执行时先单击并核对文字焦点。")
                    continue
                targets.require(identity not in seen,"其他资料已指向同一编辑器。")
                seen.append(identity)
                target=replace(target,identity=identity)
                # Keep the original text in this invocation only. It never goes in the public timeline.
                self.ready[key]=("same",target,old) if old==value else ("focus",rect,point,hit,target,old)
                details["replace_existing"]=bool(old and old!=value)
                if old==value:
                    detail="原值相符，仅回读。"
                elif old:
                    detail="已有内容，实际执行时单击并确认焦点后将整段替换。"
                else:
                    detail="实际执行时先单击，再核对焦点和文字。"
                self.note(key,"plan","verified",f"已重新定位 {item['region']} · {target.port}。"+detail)
            except (targets.Halt,desktop_target.WindowRefused) as exc:
                self.errors.append(f"{key} · {exc}")
                self.note(key,"stop","blocked",str(exc))
            except Exception:
                self.errors.append(f"{key} · 无法复核输入位置。")
                self.note(key,"stop","blocked","无法复核输入位置。")

    def before(self,key,op,closed):
        targets.require(not closed.is_set() and (key,op) not in self.used)
        self.check()
        self.agent.check_write()
        self.check()
        self.used.add((key,op))
        return _current(self.lease,self.items[key])

    async def focus(self,key,plan):
        """Exactly one SDK left click per writable field, only inside the actual draft gate."""
        _,rect,point,hit,expected,initial_text=plan
        item=self.items[key]
        lease=self.lease
        diag=self.diagnostics[key]
        click_point,click_hit=point,hit
        if expected is not None and not probe._contains(expected.box,point):
            # A visual selection may include padding above/below a one-line editor.
            # Its verified centre is allowed only within the user-selected rectangle.
            click_point=expected.center
            targets.require(_in_region(lease,item,*click_point),"编辑器中心在登记区域外，未点击。")
            click_hit=context.locate(lease,click_point)
            targets.require(click_hit[:3]==hit[:3],"选区和编辑器对应不同控件，未点击。")

        def click(closed):
            from ctypes import wintypes
            current=self.before(key,"click",closed)
            targets.require(current==(rect,point,hit))
            context.check_editor_point(self.registered,item["box"])
            if expected is None:
                targets.require(_anchor(lease,item,self.runtime)==rect)
            else:
                _,prior,_=_access(lease,expected)
                targets.require(prior==initial_text,"执行期间原文发生变化，未点击或覆盖。")
            user=lease.backend._user32
            if user.GetForegroundWindow()!=lease.hwnd:
                user.SetForegroundWindow(wintypes.HWND(lease.hwnd))
            diag["foreground"]=user.GetForegroundWindow()==lease.hwnd
            targets.require(not closed.is_set() and _current(lease,item)==current)
            if expected is None:
                targets.require(_anchor(lease,item,self.runtime)==rect)
            if click_point!=point:
                targets.require(context.locate(lease,click_point)==click_hit)
            targets.require(not closed.is_set() and _current(lease,item)==current)
            child,_,_,packed=click_hit
            post=lease.backend._post_message
            targets.require(post(child,0x0201,1,packed),"目标未接受聚焦操作，未输入。")
            diag["button_down"]=True
            targets.require(post(child,0x0202,0,packed),"聚焦结果待核实，未输入。")
            diag["button_up"]=True
        await sdk.left_click(lease,rect,click_point,click)
        self.note(key,"click","dispatched","CUA 已向登记区域派发一次左键单击，尚未输入文字。")
        await asyncio.sleep(.16)
        self.check()
        targets.require(_current(lease,item)==(rect,point,hit))
        # A newly activated editor can appear a frame or two after the mouse-up.
        # Only repeat observation. Never repeat the gesture.
        for attempt in range(2):
            after={}
            diag["after_focus"]=after
            try:
                target=_target(lease,item,after)
                break
            except NoEditor:
                if not attempt:
                    await asyncio.sleep(.20)
                    self.check()
                    targets.require(_current(lease,item)==(rect,point,hit))
                    continue
                targets.require(expected is None,"点击后原编辑器不可用，未发送文字。")
                _caret(lease,point,hit,item)
                self.note(key,"focus","verified","已确认登记范围内的文字光标。")
                return ("caret",rect,point,hit)
        identity,old,focused=_access(lease,target)
        if expected is not None:
            targets.require(target==replace(expected,identity="") and identity==expected.identity,
                            "点击后编辑器身份不一致，未输入。")
            # Focus can hide a placeholder. A newly empty editor is safe to fill.
            targets.require(old in ("",initial_text,self.values[key]),"执行期间原文发生变化，未覆盖。")
        diag["replace_existing"]=bool(old and old!=self.values[key])
        if not focused and target.port in {"UIA","UIA.Text"} and old!=self.values[key]:
            # Some hosted controls process the mouse event without transferring keyboard
            # focus. Use UIA focus on the very same element, never another mouse click.
            closed=Event()
            targets.require(self.before(key,"focus",closed)==(rect,point,hit))
            _access(lease,replace(target,identity=identity),"focus",None,closed,expected_text=old)
            diag["uia_focus_requested"]=True
            await asyncio.sleep(.08)
            self.check()
            targets.require(_current(lease,item)==(rect,point,hit))
            _,updated,focused=_access(lease,replace(target,identity=identity))
            targets.require(updated in ("",old,self.values[key]),"执行期间原文发生变化，未覆盖。")
            old=updated
            diag["replace_existing"]=bool(old and old!=self.values[key])
        targets.require(focused,"已定位编辑器，但未取得输入焦点，未发送文字。")
        targets.require(not any(p[0] in ("same","focused") and p[1].identity==identity
                                for other,p in self.ready.items() if other!=key),
                        "此位置已由另一资料项使用，未重复输入。")
        self.note(key,"focus","verified","聚焦后已确认同一编辑器并读到原值。")
        return ("focused",replace(target,identity=identity),old)

    async def apply(self):
        for key,plan in self.ready.items():
            value=self.values[key]
            row=self.rows[key]
            try:
                if plan[0]=="focus":
                    plan=await self.focus(key,plan)
                    self.ready[key]=plan
                if plan[0]=="caret":
                    _,rect,point,hit=plan
                    def literal(closed):
                        current=self.before(key,"type_text",closed)
                        targets.require(current==(rect,point,hit))
                        _anchor(self.lease,self.items[key],self.runtime)
                        data=value.encode("utf-16-le")
                        for i in range(0,len(data),2):
                            targets.require(not closed.is_set())
                            self.lease.check(rescan=False)
                            targets.require(self.lease.backend._window_rect(self.lease.hwnd)==rect)
                            owner=_caret(self.lease,point,hit,self.items[key])
                            row["attempted"]=True
                            targets._native_message(owner,0x0102,int.from_bytes(data[i:i+2],"little"),1)
                    await sdk.checked_input(self.lease,rect,"type_text",point,value,literal)
                    self.note(key,"type_text","unconfirmed","已向已确认的光标发送文字，无法独立回读，未认定填写成功。")
                    break
                _,target,old=plan
                if old!=value:
                    targets.require(plan[0]=="focused" and (key,"click") in self.used,
                                    "尚未确认执行阶段的点击与焦点，未输入。")
                    def effect(closed):
                        self.before(key,"type_text",closed)
                        _,current,focused=_access(self.lease,target)
                        targets.require(focused,"输入焦点已丢失，未发送文字。")
                        targets.require(current==old,"执行期间原文发生变化，未覆盖。")
                        def writing():
                            targets.require(not closed.is_set())
                            row["attempted"]=True
                        _access(self.lease,target,"type_text",value,closed,expected_text=old,on_write=writing)
                    await sdk.checked_input(self.lease,target.rect,"type_text",target.center,value,effect)
                    await asyncio.sleep(.10)
                    _,now,_=_access(self.lease,target)
                    if now!=value:
                        # Only wait for delayed readback. Never replay the input operation.
                        await asyncio.sleep(.20)
                        _,now,_=_access(self.lease,target)
                    targets.require(now==value,"输入后读回不一致，未重试。")
                    self.note(key,"type_text","verified","CUA 已替换原文，回读一致。" if old else "CUA 文字输入已读回一致。")
                else:
                    self.note(key,"verify","verified","原值已符合，未重复点击或输入。")
                self.readers[key]=(target,old)
            except (targets.Halt,desktop_target.WindowRefused) as exc:
                self.errors.append(f"{key} · {exc}")
                self.note(key,"stop","unconfirmed" if row["attempted"] else "blocked",str(exc))
                break
            except Exception:
                evidence=self.diagnostics.get(key,{})
                if row["attempted"]:
                    message="文字写入或回读未能确认，未重发。"
                elif evidence.get("button_down"):
                    message="已派发鼠标操作，但未能确认编辑器焦点，未发送文字。"
                else:
                    message="执行前未能完成目标核验或派发单击，未发送文字。"
                self.errors.append(f"{key} · {message}")
                self.note(key,"stop","unconfirmed" if row["attempted"] or evidence.get("button_down") else "blocked",message)
                break

    def observe(self):
        for key,(target,old) in self.readers.items():
            row=self.rows[key]
            try:
                self.check()
                _,now,_=_access(self.lease,target)
                ok=now==self.values[key]
                row["changed"]=now!=old
                if row["attempted"]:
                    row["verified"]=ok
                elif ok and old==now:
                    row["unchanged_verified"]=True
                self.note(key,"verify","verified" if ok else "unconfirmed",
                          "已读回一致。" if ok else "最终读回不一致。")
            except Exception:
                self.note(key,"verify","unconfirmed","最终回读不可用。")
        return list(self.rows.values())
