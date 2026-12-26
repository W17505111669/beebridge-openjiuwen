"""D1.3 local practice. Only the synthetic Windows program built in this run is writable."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from uuid import uuid4
import webbrowser
import zipfile

ROOT = Path(__file__).resolve().parents[2]


def stage(check):
    if sys.platform != "win32" or not (ROOT / ".git").exists():
        raise RuntimeError("请在 Windows 开发副本中启动。")
    sys.path.insert(0, str(ROOT / "tests/manual"))
    from order_isolation import environment
    work = Path(tempfile.mkdtemp(prefix="BeeBridge-Practice-", dir=ROOT.parent))
    print("本轮独立练习目录", work, flush=True)
    archive = work / "source.zip"
    subprocess.run(["git", "archive", "--format=zip", "--output", str(archive), "HEAD",
                    "apps", "packages", ".env.example", "pyproject.toml", "tests/manual/DispatchDesk.cs"],
                   cwd=ROOT, check=True)
    source = work / "src"
    with zipfile.ZipFile(archive) as z:
        if any({".env",".runtime","node_modules","logs"}.intersection(Path(k).parts) for k in z.namelist()):
            raise RuntimeError("Unexpected runtime content")
        z.extractall(source)
    shutil.copyfile(source/".env.example",source/".env")
    env = environment(work)
    env.update(BEEBRIDGE_LOCAL_NO_AUTH="true", BEEBRIDGE_LOCAL_ONLY="true")
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    exe = work / "DispatchDesk.exe"
    subprocess.run([compiler, "/nologo", "/codepage:65001", "/target:winexe", "/out:"+str(exe),
                    "/reference:System.Windows.Forms.dll", "/reference:System.Drawing.dll",
                    source/"tests/manual/DispatchDesk.cs"], check=True, env=env, cwd=work)
    digest = hashlib.sha256(exe.read_bytes()).hexdigest()
    title = "发运登记 · 隔离练习 " + uuid4().hex[:8]
    fields = ["发运单号","收货人","收货地","运单号"]
    layout = dict(inputs=[[str(101+i),name] for i,name in enumerate(fields)],
                  document="101",history="301",
                  fixed={**{str(201+i):["static",name] for i,name in enumerate(fields+["历史记录"])},
                         "401":["button","保存"],"402":["button","放弃"]})
    runtime = source/"apps/ops_console/backend/.runtime"
    trust = runtime/"desktop_fill_trust"
    trust.mkdir(parents=True,exist_ok=False)
    policy = dict(adapter="counted-native-v1", executable=str(exe.resolve()), profile_id="dispatchdemo",
                  sha256=digest, no_autosave=True, independent_history=True, single_owner=True,
                  title=title, layout=layout)
    (trust/(digest+".json")).write_text(json.dumps(policy),encoding="utf8")
    shutil.copyfile(__file__,work/"exercise.py")
    return subprocess.call([sys.executable,"-I","-B","-X","utf8",work/"exercise.py","--worker",title,
                            "--check" if check else "--practice"],env=env,cwd=source)


def worker(title,check):
    source = Path.cwd()
    work = source.parent
    if (not work.name.startswith("BeeBridge-Practice-") or Path(__file__).parent != work
            or source.name != "src" or (source/".git").exists()):
        raise RuntimeError("Unexpected practice location")
    sys.path.insert(0,str(source))
    import win32gui
    import win32process
    import uvicorn
    from fastapi.responses import JSONResponse
    from apps.ops_console.backend import api
    from packages.openjiuwen_legacy_mcp.binding_window import BindingWindow
    from packages.openjiuwen_legacy_mcp.fill_handoff import FillService
    from packages.openjiuwen_legacy_mcp.desktop_adapter import inspect_desktop_window_to_profile
    from packages.twin_sandbox.profiles import register_desktop_profile
    exe = work/"DispatchDesk.exe"
    target = dict(profile_id="dispatchdemo", title_regex="^"+re.escape(title)+"$")
    process = subprocess.Popen([exe,title], cwd=work)
    try:
        for _ in range(150):
            h = win32gui.FindWindow(None,title)
            if h and win32process.GetWindowThreadProcessId(h)[1] == process.pid:
                try:
                    if win32gui.GetDlgItem(h,301):
                        break
                except win32gui.error as exc:
                    if exc.winerror != 1421:
                        raise
            time.sleep(.1)
        else:
            raise RuntimeError("未找到本轮独立练习窗口。")
        time.sleep(.25)
        profile = inspect_desktop_window_to_profile(**target,executable_name=exe.name)
        register_desktop_profile(profile,persist_dir=api.get_desktop_profiles_dir())
        demo = FillService(api.RUNTIME_DIR,BindingWindow(api.RUNTIME_DIR,api.get_desktop_profiles_dir()))
        if demo.inspect(**target)["reasons"] != ["NEED_MAPPING"]:
            raise RuntimeError("练习程序未通过控件检查。")
        sock = socket.socket()
        sock.bind(("127.0.0.1",0))
        host = "127.0.0.1:"+str(sock.getsockname()[1])
        url = "http://"+host

        @api.app.middleware("http")
        async def only_practice(request, call_next):
            path = request.url.path
            if request.headers.get("host") != host or request.headers.get("origin",url) != url:
                return JSONResponse(status_code=403,content={"detail":"Local practice only"})
            if request.method not in ("GET","HEAD"):
                if request.method!="POST" or not path.startswith("/api/desktop/bindings/"):
                    return JSONResponse(status_code=403,content={"detail":"仅支持本轮单笔填报练习"})
                if path.rsplit("/",1)[-1] not in ("history","check"):
                    body = await request.json()
                    if any(body.get(k)!=v for k,v in target.items()):
                        return JSONResponse(status_code=403,content={"detail":"Unexpected target"})
            return await call_next(request)

        if check:
            from fastapi.testclient import TestClient
            try:
                with TestClient(api.app,base_url=url) as client:
                    view = client.post("/api/desktop/bindings/inspect",json=target)
                    if view.status_code!=200 or view.json()["reasons"] != ["NEED_MAPPING"]:
                        raise RuntimeError("Cannot load the practice form")
                    for action in ("auto-run","workflow","bindings/inspect"):
                        blocked=client.post("/api/desktop/"+action,json={"profile_id":"other"})
                        if blocked.status_code!=403:
                            raise RuntimeError("Practice boundary unavailable")
            finally:
                sock.close()
            print("PASS: isolated native practice window, mapping required, no edits")
            return 0

        print("\n只用合成资料。打开操作台，选择发运登记练习，再点“字段标定与单笔填报”。")
        print("按 Ctrl+C 停止控制台，关闭前请先核对交接记录。",url,flush=True)
        import threading
        server = uvicorn.Server(uvicorn.Config(api.app,host="127.0.0.1",log_level="warning"))
        def launch():
            for _ in range(100):
                if server.started:
                    webbrowser.open(url)
                    return
                time.sleep(.1)
        threading.Thread(target=launch,daemon=True).start()
        server.run(sockets=[sock])
        return 0
    finally:
        # Do not close a user-edited window when the server stops.
        if check and process.poll() is None:
            process.terminate()
            process.wait(10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker",help=argparse.SUPPRESS)
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument("--check",action="store_true",help="检查独立窗口后退出")
    options.add_argument("--practice",action="store_true",help="打开隔离练习")
    args = parser.parse_args()
    sys.exit(worker(args.worker,args.check) if args.worker else stage(args.check))
