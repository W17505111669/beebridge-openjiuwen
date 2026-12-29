"""Physical Win32 test of B observation + the existing approved fill-only path.

This is a self-built fixture on a private desktop. It is not an installed-app blind
test. It never sends a key, touches the foreground or saves a business record.
"""
from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[3]


def prepare():
    import win32con
    import win32process
    import win32service
    import win32event
    import win32gui
    out=ROOT.parent/"D1-CUA-Checks"
    out.mkdir(exist_ok=True)
    base=Path(tempfile.mkdtemp(dir=out,prefix="attached-"))
    print("Fixture folder",base,flush=True)
    exe=base/"DispatchDesk.exe"
    compiler=Path(os.environ["WINDIR"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(compiler),"/nologo","/codepage:65001","/target:winexe","/out:"+str(exe),
                    "/reference:System.Windows.Forms.dll","/reference:System.Drawing.dll",
                    str(ROOT/"tests/manual/DispatchDesk.cs")],cwd=base,check=True)
    permitted={key:value for key,value in os.environ.items() if key.upper() in
               "SYSTEMROOT SYSTEMDRIVE WINDIR COMSPEC PATH PATHEXT TEMP TMP USERPROFILE LOCALAPPDATA APPDATA PROGRAMDATA PROGRAMFILES PROGRAMFILES(X86)".split()}
    permitted.update(JIUWENSWARM_DATA_DIR=str(base/"qa"),BEEBRIDGE_LOCAL_ONLY="true",HF_HUB_OFFLINE="1")
    before=win32gui.GetForegroundWindow()
    name="BBReview_"+uuid4().hex
    desktop=win32service.CreateDesktop(name,0,win32con.GENERIC_ALL,None)
    try:
        startup=win32process.STARTUPINFO()
        startup.lpDesktop=name
        args=[sys.executable,"-I","-B","-X","utf8",str(Path(__file__).resolve()),"--worker",name]
        hp,ht,_,_=win32process.CreateProcess(sys.executable,subprocess.list2cmdline(args),None,None,False,
                      win32con.CREATE_NO_WINDOW,permitted,str(base),startup)
        try:
            win32event.WaitForSingleObject(hp,win32event.INFINITE)
            status=win32process.GetExitCodeProcess(hp)
        finally:
            ht.Close()
            hp.Close()
    finally:
        desktop.CloseDesktop()
    print("Worker exit",status,"foreground unchanged",before==win32gui.GetForegroundWindow())
    return status


def check(mode, folder, exe):
    import win32gui
    import win32process
    from packages.openjiuwen_legacy_mcp.binding_window import BindingWindow
    from packages.openjiuwen_legacy_mcp.fill_handoff import FillService
    from packages.openjiuwen_legacy_mcp import operation_store
    from packages.openjiuwen_legacy_mcp.desktop_adapter import inspect_desktop_window_to_profile
    from packages.openjiuwen_legacy_mcp.installed_observation import capture_installed
    from packages.openjiuwen_legacy_mcp.cua_desktop import observe_bound_window
    from packages.twin_sandbox.profiles import register_desktop_profile
    folder.mkdir()
    profiles=folder/"desktop_profiles"
    title="发运登记 · 隔离练习 "+uuid4().hex[:8]
    profile_id="dispatchdemo"
    target=dict(profile_id=profile_id,title_regex="^"+re.escape(title)+"$")
    names=["发运单号","收货人","收货地","运单号"]
    layout=dict(inputs=[[str(101+i),name] for i,name in enumerate(names)],document="101",history="301",
                fixed={**{str(201+i):["static",name] for i,name in enumerate(names+["历史记录"])},
                       "401":["button","保存"],"402":["button","放弃"]})
    digest=sha256(exe.read_bytes()).hexdigest()
    trust=folder/"desktop_fill_trust"
    trust.mkdir()
    rule=dict(adapter="counted-native-v1",executable=str(exe),profile_id=profile_id,sha256=digest,
              no_autosave=True,independent_history=True,single_owner=True,title=title,layout=layout)
    (trust/(digest+".json")).write_text(json.dumps(rule),"utf8")
    proc=subprocess.Popen([str(exe),title],cwd=folder)
    try:
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            h=win32gui.FindWindow(None,title)
            if h and win32process.GetWindowThreadProcessId(h)[1]==proc.pid:
                try:
                    if win32gui.GetDlgItem(h,301):
                        break
                except win32gui.error:
                    pass
            time.sleep(.1)
        else:
            raise RuntimeError("Synthetic window missing")
        time.sleep(.5)
        profile=inspect_desktop_window_to_profile(**target,executable_name=exe.name)
        register_desktop_profile(profile,persist_dir=profiles)
        service=FillService(folder,BindingWindow(folder,profiles))
        operation_store.migrate(service.db)  # Same prerequisite as the authenticated binding router.
        sheet=service.inspect(**target)
        assert sheet["reasons"]==["NEED_MAPPING"],sheet["reasons"]
        live=dict(**target,mode=mode,fingerprint=sheet["fingerprint"],vision_instance=sheet["vision_instance"])
        def describe(h,_):
            if win32process.GetWindowThreadProcessId(h)[1]==proc.pid and win32gui.IsWindowVisible(h):
                print("Fixture HWND",h,win32gui.GetClassName(h),bool(win32gui.GetWindow(h,4)),
                      bool(win32gui.IsWindowEnabled(h)),win32gui.GetWindowText(h)==title,
                      win32gui.GetWindowRect(h),flush=True)
        win32gui.EnumWindows(describe,None)
        import uiautomation as uia
        with uia.UIAutomationInitializerInThread():
            todo=[uia.ControlFromHandle(h)]
            while todo:
                node=todo.pop()
                if node.ProcessId != proc.pid or node.IsOffscreen:
                    continue
                assert not node.IsPassword
                p=node.GetPattern(10002)
                if p:
                    value=p.Value
                    print("Fixture value",node.ControlTypeName,node.NativeWindowHandle,
                          {"empty":value=="","zero":value=="0","title":value==title,
                           "caption":value==node.Name,"readonly":p.IsReadOnly},flush=True)
                todo.extend(node.GetChildren())
        frame=asyncio.run(capture_installed(folder,profiles,live))
        assert frame["pid"]==proc.pid and frame["hwnd"]==h
        proof=asyncio.run(observe_bound_window(proc.pid,h,tuple(frame["bounds"])))
        controls=[c for c in frame["controls"] if c["enabled"] and c["kind"]=="text"]
        print(mode,"matched native fields",len(controls),flush=True)
        assert len(controls)==4
        names={c["key"]:c["label"] for c in sheet["controls"] if c["required"]}
        version=service.save(**target,fingerprint=sheet["fingerprint"],version="",mapping=names)["version"]
        vals={"n101":"00000024","n102":"练习客户","n103":"苏州","n104":"00000008"}
        submit=dict(**target,fingerprint=sheet["fingerprint"],version=version,values=vals)
        preview=service.preview(**submit)
        assert preview["allowed"]
        result=service.fill(**submit,token=preview["token"])
        assert result["status"]=="HANDOFF" and all(i["state"]=="MATCH" for i in result["fields"])
        assert not service.preview(**submit)["allowed"]
        assert proc.poll() is None and not (exe.parent/"dispatch.tsv").exists()
        report=dict(mode=mode,source="self-built private desktop Win32",window_bound=True,
                    observation=proof,matched=len(controls),readback=len(result["fields"]),status="HANDOFF",
                    business_writes=0,duplicate_blocked=True,still_open=True)
        (folder/"report.json").write_text(json.dumps(report,indent=2),"utf8")
    finally:
        # Only the harness-owned application it just compiled, after observation has detached.
        if proc.poll() is None:
            proc.terminate()
            proc.wait(10)


def worker(name):
    import ctypes
    import win32api
    import win32service
    import win32con
    desk=win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
    base=Path.cwd().resolve()
    if (base.parent!=ROOT.parent/"D1-CUA-Checks" or not base.name.startswith("attached-")
            or not re.fullmatch("BBReview_[0-9a-f]{32}",name)):
        raise RuntimeError("Invalid workspace")
    buf=ctypes.create_unicode_buffer(180)
    if not ctypes.windll.user32.GetUserObjectInformationW(int(desk),win32con.UOI_NAME,buf,
            ctypes.sizeof(buf),ctypes.byref(ctypes.c_ulong())) or buf.value!=name:
        raise RuntimeError("Not a private desktop")
    sys.path.insert(0,str(ROOT))
    import traceback
    with (base/"run.log").open("x",encoding="utf8",buffering=1) as log:
        sys.stdout=sys.stderr=log
        try:
            for mode in ("B1","B2"):
                check(mode,base/mode,base/"DispatchDesk.exe")
        except Exception:
            traceback.print_exc()
            return 1
    return 0


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--worker")
    args=parser.parse_args()
    sys.exit(worker(args.worker) if args.worker else prepare())
