"""Opt-in UI drivers for reviewed original WinForms exercises, never a generic endpoint."""
from __future__ import annotations

from collections import Counter
import ctypes
from ctypes import wintypes as wt
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import re
import time
import xml.etree.ElementTree as ET

import psutil
import win32gui as gui
import win32process
import uiautomation as uia

from packages.openjiuwen_legacy_mcp.desktop_adapter import Win32DesktopBackend, control_kind
from packages.openjiuwen_legacy_mcp import intent

BUILDS={
    "inventory":("Inventory Maintenance","49317ad9069b84e38aa338b19a94390338a6e9fc4f8dce343872b6c26bd2c6e0"),
    "staff":("Payroll System","4e70573792528968bb0276319b3c76ce2b7d117d5daa44a4c0f2478efb9616e2"),
    "billing":("Enmax Customer Bill","5e7ac349e575b4e5ac383035a005daa84d54e78d58e92eedf9c1755333d0feda"),
    "parts":("BNPPartsCatalog","db64666d530d791bdcee586130fef8e3bde83878753600c0736bff4e0d974f06")
}

_send=ctypes.WinDLL("user32",use_last_error=True).SendMessageTimeoutW
_send.argtypes=[wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM,wt.UINT,wt.UINT,ctypes.POINTER(ctypes.c_size_t)]
_send.restype=ctypes.c_ssize_t


def check(value,detail):
    if not value:
        raise ValueError(detail)


def msg(h,cmd,size=0,buf=None):
    result=ctypes.c_size_t()
    check(_send(h,cmd,size,ctypes.addressof(buf) if buf is not None else 0,
                0x22,1800,ctypes.byref(result)),"Control did not acknowledge")
    return result.value


def text(h):
    length=msg(h,14)
    check(length<2048,"Unexpected field length")
    buf=ctypes.create_unicode_buffer(length+2)
    check(msg(h,13,len(buf),buf)==length,"Unstable value")
    return buf.value


def original_file(path):
    if not path.exists():
        return b""
    info=path.stat()
    check(path.resolve()==path and info.st_nlink==1 and path.is_file() and info.st_size<=400000,"Unexpected data path")
    raw=path.read_bytes()
    check(len(raw)==info.st_size and path.stat().st_mtime_ns==info.st_mtime_ns,"Data changed during read")
    return raw


def money(s):
    check(re.fullmatch(r"(?:0|[1-9][0-9]{0,5})\.[0-9]{2}",s),"Use exact cents")
    return int(Decimal(s)*100)


def display_amount(s):
    match=re.fullmatch(r"[¥￥$€£]?\s*((?:[0-9]{1,6}|[1-9][0-9]{0,2},[0-9]{3})(?:\.[0-9]{1,2})?)",s.strip())
    check(match,"Unexpected currency")
    return f"{Decimal(match[1].replace(',','')):.2f}"


def require_text(v):
    check(re.fullmatch(r"[A-Za-z][A-Za-z0-9 -]{0,39}",v) and v==v.strip(),"Expected a synthetic label")


class Desktop:
    """The host creates a new private desktop and a zero-capability AppContainer per tag."""
    def __init__(self,tag,folder,launch):
        self.tag,self.folder,self.launch=tag,Path(folder).resolve(),launch
        self.title,self.version=BUILDS[tag]
        self.bin=self.folder/"bin"
        self.work=self.bin/"data"/"client"
        self.exe=self.work/(tag.capitalize()+".exe")
        self.application="program:"+self.exe.name.casefold()
        self.instance=intent.digest(["isolated",tag,str(self.work),self.version])
        self.be=Win32DesktopBackend()
        self.seq=0
        self._used=False
        check(self.folder.is_dir() and not self.bin.exists(),"Start with a fresh installation")
        self._start()

    def _start(self):
        self._context=self.launch(self.folder,self.tag)
        self.pid,self.process=self._context.__enter__()
        try:
            self.created=psutil.Process(self.pid).create_time()
            self.be.practice_process=self.pid,self.created
            self._identity()
            self.window()
            self.ready()
            self.main=self.window(self.title)
            self.shot("opened")
        except BaseException:
            self.close()
            raise

    def _identity(self):
        proc=psutil.Process(self.pid)
        check(self.exe.resolve(strict=True)==self.exe and Path(proc.exe())==self.exe
              and proc.create_time()==self.created and sha256(self.exe.read_bytes()).hexdigest()==self.version,
              "Program identity changed")

    def _windows(self):
        wins=[]
        def cb(h,_):
            if win32process.GetWindowThreadProcessId(h)[1]==self.pid and gui.IsWindowVisible(h):
                name=gui.GetClassName(h)
                if name in ("UAC Input Indicator","UAC_InputIndicatorOverlayWnd"):
                    check(not gui.GetWindowText(h) and gui.GetWindowLong(h,-20)&0x08000000,"Unexpected overlay")
                else:
                    wins.append(h)
            return True
        gui.EnumWindows(cb,0)
        return wins

    def window(self,title=None,owner=None):
        end=time.monotonic()+8
        while True:
            self._identity()
            wins=self._windows()
            usable=[h for h in wins if gui.IsWindowEnabled(h) and not gui.IsIconic(h)]
            if len(usable)==1:
                h=usable[0]
                if title is None or gui.GetWindowText(h)==title:
                    parent=gui.GetWindow(h,4) or 0
                    check(parent==(owner or 0) and set(wins)==({h,owner} if owner else {h}),"Wrong window family")
                    if title==self.title:
                        check(h==getattr(self,"main",h) and len(self.be.matching_windows("^"+re.escape(title)+"$"))==1,
                              "Ambiguous main window")
                    if h!=getattr(self,"hwnd",0):
                        self._controls={}
                    self.hwnd=h
                    self._title=gui.GetWindowText(h)
                    self._owner=parent
                    return h
            check(time.monotonic()<end,"Expected window unavailable")
            time.sleep(.05)

    def _current(self):
        wins=self._windows()
        check(set(wins)==({self.hwnd,self._owner} if self._owner else {self.hwnd}) and
              gui.IsWindowEnabled(self.hwnd) and not gui.IsIconic(self.hwnd)
              and gui.GetWindowText(self.hwnd)==self._title
              and (gui.GetWindow(self.hwnd,4) or 0)==self._owner
              and (not self._owner or not gui.IsWindowEnabled(self._owner)),"Window changed")

    def ready(self):
        self.window(self.title)

    def controls(self):
        self._identity()
        self._current()
        controls=[]
        with uia.UIAutomationInitializerInThread():
            root=uia.ControlFromHandle(self.hwnd)
            def visit(c,depth):
                check(depth<12 and len(controls)<350 and c.ProcessId==self.pid,"Unbounded UI tree")
                h=c.NativeWindowHandle
                aid=c.AutomationId
                if h and aid and h!=self.hwnd and gui.IsWindowVisible(h) and gui.IsChild(self.hwnd,h):
                    check(self.be.window_process_id(h)==self.pid,"Foreign UIA control")
                    controls.append((aid,h))
                for child in c.GetChildren():
                    visit(child,depth+1)
            visit(root,0)
        counts=Counter(k for k,h in controls)
        result={k:h for k,h in controls if counts[k]==1}
        check(len(set(result.values()))==len(result),"Ambiguous control mapping")
        self._current()
        self._controls=result
        return dict(result)

    def _handle(self,aid,editable=False):
        self._current()
        h=self._controls[aid]
        check(gui.IsWindow(h) and gui.IsWindowVisible(h) and gui.IsChild(self.hwnd,h)
              and self.be.window_process_id(h)==self.pid and (not editable or gui.IsWindowEnabled(h)),
              "Control lost")
        return h

    def read(self,aid):
        h=self._handle(aid)
        check(not (control_kind(gui.GetClassName(h))=="edit" and gui.GetWindowLong(h,-16)&0x20),
              "Protected input")
        return text(h)

    def set(self,aid,value):
        check(type(value) is str and value.isprintable() and len(value)<=90,"Invalid field")
        self._identity()
        h=self._handle(aid,True)
        check(control_kind(gui.GetClassName(h))=="edit" and not gui.GetWindowLong(h,-16)&0x820
              and not self.read(aid),"Not a blank editable input")
        check(msg(h,12,0,ctypes.create_unicode_buffer(value)) and self.read(aid)==value,"Readback failed")

    def click(self,aid,caption):
        self._identity()
        h=self._handle(aid,True)
        check(control_kind(gui.GetClassName(h))=="button" and self.read(aid)==caption,"Incorrect button")
        gui.PostMessage(h,0xF5,0,0)
        time.sleep(.16)

    def shot(self,name):
        self.seq+=1
        self._current()
        png,_=self.be.capture_window_png(self.hwnd)
        with (self.folder/("%03d-%s.png"%(self.seq,name))).open("xb") as stream:
            stream.write(png)

    def tree(self):
        return sorted((aid,h,gui.GetClassName(h),gui.IsWindowEnabled(h)) for aid,h in self.controls().items())

    def _list(self,code):
        h=self._handle(code)
        check("listbox" in gui.GetClassName(h).lower(),"Missing list")
        count=msg(h,0x18B)
        check(count<=1,"Unknown or multiple entries")
        if not count:
            return []
        size=msg(h,0x18A)
        check(0<size<2048,"Invalid list item")
        buf=ctypes.create_unicode_buffer(size+2)
        check(msg(h,0x189,0,buf)==size,"Unexpected list item")
        return [buf.value]

    def restart(self):
        # Close only this test's own process, preserving the original data file.
        self.shot("saved")
        old=self.pid,self.created
        self.close()
        del self.main
        self._start()
        check(old!=(self.pid,self.created),"Did not restart")
        self.shot("reopened")

    def close(self):
        if self._context is not None:
            context,self._context=self._context,None
            context.__exit__(None,None,None)

    def key(self,v):
        self.validate(v)
        return v["reference"]

    def matches(self,r,v):
        return r=={"id":self.key(v),"values":v}


class Form(Desktop):
    modal=None
    def observe(self):
        self.window(self.title)
        return dict(instance=self.instance,pid=self.pid,started=self.created,hwnd=self.hwnd,controls=self.tree())

    def enter(self,values,effect,ticket):
        self.validate(values)
        check(not self._used and not self.records(),"Not a new document")
        self._used=True
        main=self.main
        if self.modal:
            button,caption,dialog=self.modal
            def open_form():
                check(self.window(self.title)==main and not self.records(),"Wrong origin")
                self.click(button,caption)
                self.window(dialog,main)
            effect("Open item form",open_form)
        self.controls()
        self.prepare(values,effect)
        handles=self.controls()
        expected={aid:"" for aid in self.fields.values()}
        self.shot("form")
        def verify():
            check(self.controls()==handles and not self.saved_bytes(),"Changed layout or ledger")
            check(all(self.read(a)==v for a,v in expected.items()),"Unplanned field change")
            self.options_match(values)
        for k,aid in self.fields.items():
            def update():
                verify()
                self.set(aid,values[k])
                expected[aid]=values[k]
                verify()
            effect("Fill "+k,update)
        self.shot("before-save")
        def commit():
            verify()
            self.click(*self.submit)
            self.window(self.title)
            end=time.monotonic()+5
            while not self.saved_bytes() and time.monotonic()<end:
                time.sleep(.08)
            check(self.saved_bytes(),"No confirmed file change")
            self.shot("after-save")
        effect("Save original document",commit,save=True)

    def prepare(self,v,effect):
        pass

    def options_match(self,v):
        pass


class Inventory(Form):
    sample={"reference":"47021","description":"BB Test bolts","price":"12.50"}
    modal=("btnAdd","Add Item...","New Inventory Item")
    fields={"reference":"txtItemNo","description":"txtDescription","price":"txtPrice"}
    submit=("btnSave","Save")

    def validate(self,v):
        check(v.keys()==self.sample.keys() and re.fullmatch("[1-9][0-9]{0,6}",v["reference"]),"Invalid item")
        require_text(v["description"])
        return money(v["price"])

    def saved_bytes(self):
        raw=original_file(self.bin/"InventoryItems.xml")
        check(raw and b"<!" not in raw,"Unexpected inventory")
        root=ET.fromstring(raw.decode("utf-8-sig"))
        check(root.tag=="Items" and len(root)<=1 and not (root.text or "").strip(),"Invalid inventory root")
        check(all(not n.attrib and not (n.tail or "").strip() for n in root.iter()),"Unexpected inventory metadata")
        return list(root)

    def records(self):
        self.window(self.title)
        self.controls()
        rows=self.saved_bytes()
        items=self._list("lstItems")
        check(len(items)==len(rows)<=1,"Inventory list differs from file")
        if not rows:
            return []
        node,=rows
        check(node.tag=="Item" and not (node.text or "").strip() and all(len(f)==0 and f.text for f in node)
              and [f.tag for f in node]==["ItemNo","Description","Price"],"Invalid item schema")
        price=node[2].text
        check(re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,2})?",price),"Unexpected stored price")
        values=dict(reference=node[0].text,description=node[1].text,price=f"{Decimal(price):.2f}")
        self.validate(values)
        ref,rest=items[0].split("    ",1)
        descr,price=rest.rsplit(" (",1)
        check(ref==values["reference"] and descr==values["description"] and price.endswith(")")
              and display_amount(price[:-1])==values["price"],"Inventory mismatch")
        return [dict(id=ref,values=values)]


class Billing(Form):
    sample={"reference":"21011","customer":"BB North Test","kind":"Residential"}
    fields={"reference":"txtCustnumber","customer":"txtCustname"}
    submit=("btnAdd","Add")

    def validate(self,v):
        check(v.keys()==self.sample.keys() and re.fullmatch("[1-9][0-9]{0,4}",v["reference"])
              and int(v["reference"])<=32767 and v["kind"] in ("Residential","Commercial","Industrial"),"Invalid customer")
        require_text(v["customer"])
        return 0

    def saved_bytes(self):
        return original_file(self.work/"Customers.txt")

    def prepare(self,v,effect):
        def select():
            h=self._handle("CmbCustType",True)
            check(control_kind(gui.GetClassName(h))=="combobox" and msg(h,0x146)==3,"Wrong choice list")
            index=("Residential","Commercial","Industrial").index(v["kind"])
            check(msg(h,0x158,-1,ctypes.create_unicode_buffer(v["kind"]))==index,"Unknown choice")
            check(msg(h,0x14E,index)==index,"Selection not retained")
            self.options_match(v)
        effect("Select customer type",select)

    def options_match(self,v):
        check(self.read("CmbCustType")==v["kind"],"Customer type changed")

    def records(self):
        self.window(self.title)
        self.controls()
        data=self.saved_bytes().decode("utf-8-sig").splitlines()
        items=self._list("lstboxCustomer")
        check(len(items)<=1 and len(data)==4*len(items),"Customer count differs")
        if not items:
            return []
        number,name,kind,charge=data
        values=dict(reference=number,customer=name,kind={"R":"Residential","C":"Commercial","I":"Industrial"}[kind])
        self.validate(values)
        prefix=f"{values['kind']}:No-> {number} ,Name-> {name} ,Amount-> "
        check(Decimal(charge)==0 and items[0].startswith(prefix)
              and display_amount(items[0][len(prefix):])=="0.00","Customer record differs")
        return [dict(id=number,values=values)]


class Staff(Form):
    sample={"reference":"QA-STAFF-A","first":"Alice","last":"Example","hire":"2021-05-06",
            "health":"TestPlan","life":"100","vacation":"5","salary":"1200.00"}
    modal=("AddButton","Add","Employee Input Form")
    fields={"reference":"SSNTextBox","first":"FirstNameTextBox","last":"LastNameTextBox",
            "hire":"HireDateTextBox","health":"HealthInsuranceTextBox","life":"LifeInsuranceTextBox",
            "vacation":"VacationDaysTextBox","salary":"Salarytextbox"}
    submit=("SubmitButton","Submit")

    def validate(self,v):
        check(v.keys()==self.sample.keys() and re.fullmatch(r"QA-STAFF-[A-Z]{1,12}",v["reference"]),"Synthetic IDs only")
        for k in ("first","last","health"):
            require_text(v[k])
        check(date.fromisoformat(v["hire"]).isoformat()==v["hire"],"Invalid date")
        for k in ("life","vacation"):
            check(re.fullmatch("[1-9][0-9]{0,3}",v[k]),"Invalid benefits")
        return money(v["salary"])+100*int(v["life"])

    def saved_bytes(self):
        return original_file(self.work/"employee.dat")

    def prepare(self,v,effect):
        def choose():
            check(not {"Salarytextbox","SalaryLabel","HourlyRateTextbox","HoursWorkedTextbox"}.intersection(
                  self._controls),"Expected unselected employee type")
            self.click("SalaryRadioButton","Salary")
            self.controls()
            self.shot("salary")
            self.options_match(v)
        effect("Select salary record",choose)

    def options_match(self,v):
        # Owner-drawn radios lack a reliable BM_GETCHECK or accessibility
        # flag here. In the pinned InputForm only SalaryRadioButton.Checked
        # exposes this pair, and Hourly hides both and reveals four others.
        check({"Salarytextbox","SalaryLabel","SalaryRadioButton","HourlyRadioRadioButton"}<=self._controls.keys()
              and not {"HourlyRateTextbox","HoursWorkedTextbox","HourlyRateLabel","HoursWorkedLabel"}.intersection(self._controls)
              and self.read("SalaryLabel")=="Salary:" and self.read("SalaryRadioButton")=="Salary"
              and self.read("HourlyRadioRadioButton")=="Hourly","Salary option and linked fields changed")

    def restart(self):
        # Only this run's own new file may be reloaded by the program itself.
        image=self.saved_bytes()
        check(image and b"QA-STAFF-" in image,"Missing synthetic record")
        super().restart()
        self.controls()
        check(self.saved_bytes()==image and not self._list("EmployeeListBox"),"Unexpected source before Display")
        self.click("DisplayButton","Display")
        check(self.saved_bytes()==image,"Reload changed the source")
        self.shot("staff-reload")

    def records(self):
        self.window(self.title)
        self.controls()
        items=self._list("EmployeeListBox")
        raw=self.saved_bytes()
        check(len(items)==int(bool(raw)),"Employee list differs")
        if not items:
            return []
        m=re.fullmatch(r"firstName=(.+?), lastName=(.+?), ssn=(.+?), hireDate=(.+?), healthIns=(.+?), lifeIns=(\d+), vacation=(\d+)\. annualSalary=(.+)",items[0])
        check(m,"Invalid salary record")
        first,last,ref,hire,health,life,vacation,salary=m.groups()
        year,month,day=map(int,re.split("[-/.]",hire))
        values=dict(reference=ref,first=first,last=last,hire=date(year,month,day).isoformat(),
                    health=health,life=life,vacation=vacation,salary=display_amount(salary))
        self.validate(values)
        check(raw.count(ref.encode("ascii"))==1,"Unverified employee ID")
        return [dict(id=ref,values=values)]
