"""Launch fresh teaching and replay copies. Do not import the original application."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parents[2]
MANUAL=Path(__file__).resolve().parent
OFFLINE=Path("docs/superpowers/handoffs/evidence/isolation/sitecustomize.py")


def restrict(app,host,*,transfer=False):
    from starlette.requests import Request
    from starlette.responses import Response,JSONResponse
    read={"/","/ws/events","/api/health","/api/auth/verify","/api/settings","/api/profiles",
          "/api/desktop/profiles","/api/overview","/api/runs","/api/approvals","/api/audit/bundles",
          "/api/audit/verify","/api/ledger/live","/api/skills/current","/api/benchmarks","/api/bench/results",
          "/api/plans","/api/plans/catalog","/api/plans/demo","/api/order-batches","/api/order-batches/targets"}
    post={"/api/plans/"+op for op in ("save","validate","publish","draft","preview","run",
                                      "demo/start","demo/status","demo/command","demo/draft")}
    if transfer:
        read.add("/api/transfers")
        post={"/api/plans/"+op for op in ("save","validate","publish","draft")}
        post.update({"/api/transfers/preview","/api/transfers/run"})
    async def guarded(scope,receive,send):
        if scope["type"] not in ("http","websocket"):
            return await app(scope,receive,send)
        from starlette.datastructures import Headers
        headers=Headers(scope=scope)
        path=scope["path"]
        local=(headers.get("host")==host and headers.get("origin","http://"+host)=="http://"+host)
        method=scope.get("method","GET")
        if local and method=="GET" and path=="/api/ecosystem/telemetry":
            return await JSONResponse({"isolated":True,"redis_connected":False})(scope,receive,send)
        batch=transfer and re.fullmatch(r"/api/transfers/[a-f0-9]{32}(/export)?",path)
        if local and method=="GET" and (path in read or batch or path.startswith(("/assets/","/static/"))):
            return await app(scope,receive,send)
        if scope["type"]=="websocket":
            return await send({"type":"websocket.close","code":1008})
        if (transfer and local and method=="POST" and path=="/api/transfers/excel"
                and headers.get("content-type","").startswith("multipart/form-data;")):
            return await app(scope,receive,send)
        action=transfer and re.fullmatch(r"/api/transfers/[a-f0-9]{32}/(pause|resume|reconcile)",path)
        if (local and method=="POST" and (path in post or action)
                and headers.get("content-type","").split(";")[0].strip()=="application/json"):
            if path!="/api/plans/save":
                return await app(scope,receive,send)
            data=await Request(scope,receive).body()
            try:
                allowed=json.loads(data)["flow"]["target"] in ("","dispatch-lab" if transfer else "replay")
            except (ValueError,TypeError,KeyError,RecursionError):
                allowed=False
            if allowed:
                consumed=False
                async def replay():
                    nonlocal consumed
                    if consumed:
                        return await receive()
                    consumed=True
                    return dict(type="http.request",body=data,more_body=False)
                return await app(scope,replay,send)
        return await Response(status_code=403)(scope,receive,send)
    return guarded


def stage(check):
    sys.path.insert(0,str(MANUAL))
    from order_isolation import environment
    if not (ROOT/".git").exists():
        raise RuntimeError("Run in BeeBridge-Dev")
    work=Path(tempfile.mkdtemp(prefix="BeeBridge-Teaching-",dir=None if check else ROOT.parent))
    archive=work/"source.zip"
    subprocess.run(["git","archive","--format=zip","--output",archive,"HEAD","apps","packages",
                    "tests/manual/run_studio_practice.py",OFFLINE,"pyproject.toml",".env.example"],
                    cwd=ROOT,check=True)
    source=work/"src"
    with ZipFile(archive) as z:
        if any({".runtime",".env","node_modules","logs"} & set(Path(n).parts) for n in z.namelist()):
            raise RuntimeError("Unexpected runtime files")
        z.extractall(source)
    shutil.copyfile(source/".env.example",source/".env")
    shutil.copyfile(ROOT.parent/"FormLab-Pro/FormLabPro.exe",work/"FormLabPro.exe")
    env=environment(work)
    env["BEEBRIDGE_LOCAL_NO_AUTH"]="true"
    print("新建独立练习目录",work,flush=True)
    cmd=[sys.executable,"-I","-B","-X","utf8",source/"tests/manual/run_studio_practice.py","--worker"]
    return subprocess.call(cmd+(["--check"] if check else []),cwd=source,env=env)


def worker(check):
    work=ROOT.parent
    if (not work.name.startswith("BeeBridge-Teaching-") or ROOT!=Path.cwd() or ROOT.name!="src"
            or (ROOT/".git").exists() or (ROOT/"apps/ops_console/backend/.runtime").exists()
            or (ROOT/".env").read_bytes()!=(ROOT/".env.example").read_bytes()):
        raise RuntimeError("Use a new practice export only")
    sys.path[:0]=[str((ROOT/OFFLINE).parent),str(ROOT)]
    import sitecustomize
    if Path(sitecustomize.__file__).resolve()!=ROOT/OFFLINE:
        raise RuntimeError("Practice network isolation unavailable")
    import psutil
    import win32gui
    import win32process
    import uvicorn
    from apps.ops_console.backend import api
    from apps.ops_console.backend.routers import demonstrations as demo
    from packages.openjiuwen_legacy_mcp.control_snapshot import _REVIEWED_BUILD
    from packages.openjiuwen_legacy_mcp.desktop_demonstration import Practice
    from packages.openjiuwen_legacy_mcp.desktop_adapter import Win32DesktopBackend,inspect_desktop_window_to_profile
    from packages.openjiuwen_legacy_mcp.user_settings import save_user_settings
    from packages.twin_sandbox.profiles import register_desktop_profile

    exe=work/"FormLabPro.exe"
    if (exe.resolve()!=exe or hashlib.sha256(exe.read_bytes()).hexdigest()!=_REVIEWED_BUILD or
            api.RUNTIME_DIR.resolve()!=ROOT/"apps/ops_console/backend/.runtime"):
        raise RuntimeError("Unreviewed target or runtime")
    save_user_settings(api.RUNTIME_DIR,api.load_user_settings(api.RUNTIME_DIR).model_copy(update={"developer_mode":True}))
    children=[]
    try:
        for key in ("replay","teach"):
            tag=key.upper()+"-"+secrets.token_hex(4)
            title="FormLab Pro · 发运单 A ["+tag+"]"
            child=title.replace("发运单 A","承运登记 A")
            pattern="^(?:"+re.escape(title)+"|"+re.escape(child)+")$"
            proc=subprocess.Popen([exe,"--flow","windows","--data",work/key,"--tag",tag],cwd=work)
            children.append(proc)
            pin=proc.pid,psutil.Process(proc.pid).create_time()
            Win32DesktopBackend.practice_process=pin
            for _ in range(160):
                handle=win32gui.FindWindow(None,title)
                if handle and win32process.GetWindowThreadProcessId(handle)[1]==proc.pid:
                    time.sleep(.4)
                    break
                time.sleep(.1)
            else:
                raise RuntimeError("Could not verify "+key+" window")
            backend=Win32DesktopBackend()
            if [h for h,*_ in backend.matching_windows(pattern)]!=[handle]:
                raise RuntimeError("Ambiguous practice target")
            profile=inspect_desktop_window_to_profile(pattern,profile_id=key,executable_name=exe.name,backend=backend)
            if proc.poll() is not None or [h for h,*_ in backend.matching_windows(pattern)]!=[handle]:
                raise RuntimeError("Practice target changed during registration")
            profile.display_name=tag
            register_desktop_profile(profile,persist_dir=api.get_desktop_profiles_dir())
            if key=="teach":
                demo.install(api.RUNTIME_DIR,Practice(key,pattern,*pin,str(exe)))
            else:
                replay_pin=pin
        Win32DesktopBackend.practice_process=replay_pin
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            host="127.0.0.1:"+str(sock.getsockname()[1])
            limited=restrict(api.app,host)
            if check:
                from fastapi.testclient import TestClient
                with TestClient(limited,base_url="http://"+host) as client:
                    cap=client.get("/api/plans/demo").json()
                    assert cap==dict(available=True,target="teach"),cap
                    assert {"teach","replay"} <= {r["id"] for r in client.get("/api/plans/catalog").json()["targets"]}
                    assert client.post("/api/desktop/auto-run",json={}).status_code==403
                    assert client.get("/").status_code==200
                    print("PASS isolated TEACH and REPLAY")
                return 0
            print("打开 http://"+host+" → 流程 → 操作录制。仅用 TEACH 示范，不点保存。",flush=True)
            print("生成草稿后绑定 REPLAY，使用另一组合成值。Ctrl+C 停止服务，两个窗口请自行核对后关闭。",flush=True)
            uvicorn.Server(uvicorn.Config(limited,host="127.0.0.1",log_level="warning")).run(sockets=[sock])
            return 0
    finally:
        demo.uninstall()
        if check:
            for child in children:
                if child.poll() is None:
                    child.terminate()
                    child.wait(10)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--check",action="store_true")
    p.add_argument("--worker",action="store_true",help=argparse.SUPPRESS)
    args=p.parse_args()
    sys.exit(worker(args.check) if args.worker else stage(args.check))
