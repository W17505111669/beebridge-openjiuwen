"""Start a dedicated local BeeBridge workbench without loading the user's runtime."""
from pathlib import Path
from contextlib import contextmanager
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
import webbrowser

from filelock import FileLock

BASE=Path(__file__).resolve().parents[1]
READ_ONLY={"/","/api/auth/verify","/api/health","/api/desktop/profiles","/api/profiles","/api/settings",
           "/api/benchmarks","/api/audit/bundles","/api/approvals","/api/order-batches","/api/ecosystem/telemetry",
           "/api/nocode","/local-session"}


def allowed(method,path):
    if method=="GET":
        return path in READ_ONLY or bool(re.fullmatch(r"/assets/[\w-]+\.(css|js)",path))
    return method=="POST" and path in ("/api/nocode/command","/api/nocode/sheet")


def check(condition):
    if not condition:
        raise ValueError("Unexpected console files or private environment")


def prepare(repo,home):
    home.mkdir(exist_ok=True)
    src=home/"console"
    check(home.resolve()==home and src.resolve()==src and not src.is_symlink())
    fresh=not src.exists()
    src.mkdir(exist_ok=True)
    manifest=(repo/"scripts/portable-files.txt").read_text("utf-8-sig").splitlines()
    expected=set()
    for name in manifest:
        if not (name.startswith(("apps/","packages/")) or name in {".env.example","pyproject.toml"}):
            continue
        source=(repo/name).resolve(strict=True)
        check(source.is_relative_to(repo) and source==repo/name)
        dest=src/(".env" if name==".env.example" else name)
        check(dest.resolve()==dest and dest.is_relative_to(src))
        if fresh:
            dest.parent.mkdir(exist_ok=True,parents=True)
            shutil.copyfile(source,dest)
        check(dest.is_file() and dest.stat().st_nlink==1 and dest.read_bytes()==source.read_bytes())
        expected.add(dest)
    expected.add(src/"debug.log")
    mutable={src/"logs",src/"apps/ops_console/backend/.runtime"}
    folders={f for p in expected|mutable for f in p.parents if f.is_relative_to(src)}
    def verify(folder):
        for path in folder.iterdir():
            check(path.resolve()==path and not path.is_symlink())
            if path in mutable:
                check(path.is_dir())
            elif path.is_dir():
                check(path in folders)
                verify(path)
            else:
                check(path in expected and path.is_file() and path.stat().st_nlink==1)
    verify(src)
    return src


def serve(desktop,session):
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse, PlainTextResponse
    import uvicorn
    import win32service as ws
    import win32api
    from apps.ops_console.backend import api
    from apps.ops_console.backend.routers.nocode import create_router, Owner
    from packages.openjiuwen_legacy_mcp.nocode_provider import LocalProvider
    from packages.swarm_agents.nocode import Studio

    cwd=Path.cwd()
    check(cwd==BASE/"NoCode-State"/"console" and api.RUNTIME_DIR.resolve()==cwd/"apps/ops_console/backend/.runtime")
    import ctypes
    import win32con
    desk=ws.GetThreadDesktop(win32api.GetCurrentThreadId())
    buf=ctypes.create_unicode_buffer(180)
    check(ctypes.windll.user32.GetUserObjectInformationW(int(desk),win32con.UOI_NAME,buf,
          ctypes.sizeof(buf),ctypes.byref(ctypes.c_ulong())) and buf.value==desktop)
    check(not api._is_local_desktop_mode() and not api._is_public_demo_mode())
    directory=cwd.parent
    browsers=Path(os.environ["PLAYWRIGHT_BROWSERS_PATH"])
    candidates=list(browsers.glob("chromium_headless_shell-*/**/chrome-headless-shell.exe"))
    provider=LocalProvider(BASE/"NoCode-Inbox",candidates[0] if len(candidates)==1 else None,desktop,directory/"data")
    check(set(provider.installed)==set(json.loads(os.environ["BB_SELECTED"])))
    def make():
        return Studio(api.RUNTIME_DIR,provider,api.LEDGER,
                      lambda:api.load_user_settings(api.RUNTIME_DIR).high_amount_threshold)
    with Owner(make) as owner,socket.socket() as server:
        server.bind(("127.0.0.1",0))
        host="127.0.0.1:"+str(server.getsockname()[1])
        site=FastAPI(openapi_url=None,docs_url=None,redoc_url=None)
        site.include_router(create_router(api,owner))

        @site.get("/local-session")
        async def enter():
            return HTMLResponse("""<!doctype html><meta charset=utf-8><script>
              const key=location.hash.slice(1);
              if (/^[0-9a-f]{64}$/.test(key)) {
                sessionStorage.setItem("beebridge_console_api_key",key);
                location.replace("/#nocode");
              }</script>""",headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer"})

        site.mount("/",api.app)

        async def boundary(scope,receive,send):
            if scope["type"]=="websocket":
                return await send({"type":"websocket.close","code":1008})
            headers=dict(scope.get("headers",[]))
            post=scope["method"]=="POST"
            size=headers.get(b"content-length",b"0")
            if (scope["type"]!="http" or headers.get(b"host")!=host.encode()
                or scope["client"][0]!="127.0.0.1" or not allowed(scope["method"],scope["path"])
                or (post and (headers.get(b"origin")!=("http://"+host).encode()
                              or not size.isdigit() or not 0<int(size)<2400000 or b"transfer-encoding" in headers))):
                return await PlainTextResponse("Unavailable",403)(scope,receive,send)
            if scope.get("path") == "/api/health":
                scope = {**scope, "state": {**scope.get("state", {}), "plans_enabled": False, "console_scope": "nocode"}}
            await site(scope,receive,send)

        runner=uvicorn.Server(uvicorn.Config(boundary,host="127.0.0.1",log_level="warning",proxy_headers=False,
                                             lifespan="off",access_log=False))
        def watch():
            while not runner.started and not runner.should_exit:time.sleep(.05)
            (session/"port").write_text(host.split(":")[1],"ascii")
            while not (session/"stop").exists() and not runner.should_exit:time.sleep(.1)
            runner.should_exit=True
        threading.Thread(target=watch,daemon=True).start()
        runner.run(sockets=[server])


def start_browser(url):
    print("BeeBridge · 免代码接入 / No-code studio")
    print("仅限隔离测试。关闭前请先核查执行结果。 / Use synthetic data only.")
    webbrowser.open(url)
    input("按 Enter 结束本次会话 / Press Enter to stop. ")


def _start_worker(desktop,env,src):
    """Start our private console without inheriting an unrelated host MSIX capability.

    A packaged launcher can confer its own capability on Windows
    AppContainers created from a packaged child. Use an ordinary Win32 tree
    for the worker. The target still must pass check_token before resuming.
    No executable or arguments come from the browser or the target.
    """
    import ctypes as c
    import win32process as wp, win32con as wc, pywintypes
    from packages.openjiuwen_legacy_mcp.nocode_windows import kernel, D, SIZE, W, Startup, Proc, ok
    check(re.fullmatch("BeeStudio_[0-9a-f]{32}",desktop) and src.resolve()==BASE/"NoCode-State"/"console")
    params=[sys.executable,"-I","-B","-X","utf8",str(Path(__file__).resolve()),"--desktop",desktop]
    args=subprocess.list2cmdline(params)
    if kernel.GetCurrentPackageFamilyName(c.byref(D()),None)!=122:
        si=wp.STARTUPINFO()
        hp,ht,_,_=wp.CreateProcess(sys.executable,args,None,None,False,wc.CREATE_NO_WINDOW,env,str(src),si)
        return hp,ht
    startup=Startup()
    startup.cb=c.sizeof(startup)
    size=SIZE()
    kernel.InitializeProcThreadAttributeList(None,1,0,c.byref(size))
    attrs=c.create_string_buffer(size.value)
    ok(kernel.InitializeProcThreadAttributeList(attrs,1,0,c.byref(size)))
    try:
        startup.attrs=c.addressof(attrs)
        policy=D(1)  # DesktopAppPolicy, new desktop app process tree
        ok(kernel.UpdateProcThreadAttribute(attrs,0,SIZE(0x20012),c.byref(policy),SIZE(c.sizeof(policy)),None,None))
        block=c.create_unicode_buffer("\0".join(k+"="+v for k,v in sorted(env.items()))+"\0\0")
        info=Proc()
        flags=wc.CREATE_NO_WINDOW|0x80000|0x400
        ok(kernel.CreateProcessW(W(sys.executable),c.create_unicode_buffer(args),None,None,0,
            flags,block,W(str(src)),c.byref(startup),c.byref(info)))
        return pywintypes.HANDLE(info.proc),pywintypes.HANDLE(info.thread)
    finally:
        kernel.DeleteProcThreadAttributeList(attrs)


def _private_desktop(desktop):
    """Create the desktop and its worker under the very same Windows identity."""
    import win32service as ws, win32process as wp, win32con as wc, win32event as we
    from packages.openjiuwen_legacy_mcp.nocode_windows import new_desktop_security
    from packages.openjiuwen_legacy_mcp.nocode_provider import sources
    files=sources(BASE/"NoCode-Inbox")
    check(len(files)<=40 and set(files)==set(json.loads(os.environ["BB_SELECTED"])))
    tags=[k+s for k,a in files.items() if a["kind"]=="desktop" for s in ("-business","-learn")]
    desk=ws.CreateDesktop(desktop,0,wc.GENERIC_ALL,new_desktop_security(desktop,tags))
    try:
        si=wp.STARTUPINFO()
        si.lpDesktop=desktop
        cmd=[sys.executable,"-I","-B","-X","utf8",str(Path(__file__).resolve()),"--serve",desktop]
        hp,ht,_,_=wp.CreateProcess(sys.executable,subprocess.list2cmdline(cmd),None,None,
                                  False,wc.CREATE_NO_WINDOW,None,str(Path.cwd()),si)
        try:
            we.WaitForSingleObject(hp,we.INFINITE)
            check(wp.GetExitCodeProcess(hp)==0)
        finally:
            ht.Close()
            hp.Close()
    finally:
        desk.CloseDesktop()


def _listening_child(supervisor, port):
    """A Windows broker can also have a console host or helper child."""
    import psutil
    servers=[]
    # On Windows each venv python.exe is itself a launcher for the base interpreter.
    for child in supervisor.children(recursive=True):
        try:
            if any(c.status==psutil.CONN_LISTEN and c.laddr==("127.0.0.1",port)
                   for c in child.net_connections(kind="tcp4")):
                servers.append(child)
        except (psutil.NoSuchProcess,psutil.AccessDenied):
            continue
    check(len(servers)==1)
    return servers[0]


def launch(visit=start_browser, *, review_host=None):
    import win32process as wp, win32con as wc, win32event as we
    sys.path.insert(0,str(BASE))
    from packages.openjiuwen_legacy_mcp.nocode_provider import sources
    inbox=BASE/"NoCode-Inbox"
    inbox.mkdir(exist_ok=True)
    home=BASE/"NoCode-State"
    with FileLock(str(BASE/".nocode-session.lock"),timeout=0):
        src=prepare(BASE,home)
        files=sources(inbox)
        check(len(files)<=40)
        desktop="BeeStudio_"+uuid.uuid4().hex
        session=home/desktop
        session.mkdir()
        browser_path=next((p for p in (Path(sys.executable).parents[1]/"ms-playwright",
                          BASE/".venv/ms-playwright",BASE/"ms-playwright",BASE/"runtime/ms-playwright")
                          if p.is_dir()),BASE/"ms-playwright")
        keys="SYSTEMROOT WINDIR SYSTEMDRIVE COMSPEC PROGRAMFILES PROGRAMFILES(X86) PROGRAMW6432 PROCESSOR_ARCHITECTURE NUMBER_OF_PROCESSORS PATHEXT OS".split()
        env={k:v for k,v in os.environ.items() if k.upper() in keys}
        env.update({key:str(session) for key in ("TMP","TEMP","USERPROFILE","HOME","APPDATA","LOCALAPPDATA")})
        key=secrets.token_hex(32)
        env.update(PATH=env["SYSTEMROOT"]+r"\System32;"+env["SYSTEMROOT"]+r"\System32\WindowsPowerShell\v1.0",
                   PYTHONUTF8="1",PLAYWRIGHT_BROWSERS_PATH=str(browser_path),BB_SELECTED=json.dumps(list(files)),
                   BEEBRIDGE_ENV="development",BEEBRIDGE_LOCAL_ONLY="true",PUBLIC_DEMO_MODE="false",
                   BEEBRIDGE_LOCAL_NO_AUTH="false",HF_HUB_OFFLINE="1",REDIS_URL="",JIUWENSWARM_DATA_DIR=str(session/"agent"),
                   OPS_CONSOLE_API_KEY=key,OPS_APPROVER_API_KEY=secrets.token_hex(32),
                   BEEBRIDGE_LOCAL_VISION_MODEL=os.environ.get("BEEBRIDGE_LOCAL_VISION_MODEL",""))
        if review_host is not None:
            env["BB_PRIVATE_CUA"]="1"
        hp,ht=_start_worker(desktop,env,src)
        try:
            deadline=time.monotonic()+100
            while not (session/"port").is_file() or not (session/"port").stat().st_size:
                if we.WaitForSingleObject(hp,100)!=wc.WAIT_TIMEOUT or time.monotonic()>deadline:
                    raise RuntimeError("Console failed to start. See "+str(session/"host.log"))
            port=int((session/"port").read_text("ascii"))
            if review_host is None:
                visit(f"http://127.0.0.1:{port}/local-session#{key}")
            else:
                # Pin the already-created server process to its supervisor and listening socket.
                import psutil
                supervisor=psutil.Process(wp.GetProcessId(hp))
                server=_listening_child(supervisor,port)
                def verify():
                    check(supervisor.is_running() and server.is_running() and supervisor in server.parents())
                    check(server.cmdline()[-2:]==["--serve",desktop])
                    check(Path(server.exe()).resolve() in {
                        Path(sys.executable).resolve(),Path(sys._base_executable).resolve()})
                    check(any(c.status==psutil.CONN_LISTEN and c.laddr==("127.0.0.1",port)
                              for c in server.net_connections(kind="tcp4")))
                verify()
                review_host(f"http://127.0.0.1:{port}",key,verify)
        finally:
            (session/"stop").touch(exist_ok=False)
            we.WaitForSingleObject(hp,we.INFINITE)
            code=wp.GetExitCodeProcess(hp)
            ht.Close()
            hp.Close()
        check(code==0)


if __name__=="__main__":
    if len(sys.argv)==1:
        launch()
    else:
        check(len(sys.argv)==3 and sys.argv[1] in {"--desktop","--serve"} and re.fullmatch("BeeStudio_[a-f0-9]{32}",sys.argv[2]))
        session=BASE/"NoCode-State"/sys.argv[2]
        check(session.resolve()==session and Path.cwd()==session.parent/"console")
        sys.path.insert(0,str(Path.cwd()))
        broker=sys.argv[1]=="--desktop"
        with (session/("desktop.log" if broker else "host.log")).open("x",encoding="utf8",buffering=1) as stream:
            sys.stdout=sys.stderr=stream
            try:
                if broker:
                    _private_desktop(sys.argv[2])
                else:
                    serve(sys.argv[2],session)
            except Exception:
                import traceback
                traceback.print_exc()
                sys.exit(1)
