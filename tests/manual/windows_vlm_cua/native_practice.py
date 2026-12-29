"""Exercise only the known synthetic LineItems fixture on a fresh private desktop."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[3]
FIXTURE_SHA="cf428d95b9957db0d2695e0643f0fc9c8ef1c3adbbdbe5babb5bc5c2bbc9f864"


def stage(live=False, ui=False, interactive=False):
    source=ROOT.parent/"WinD1/kits/lines/LineItems.exe"
    if hashlib.sha256(source.read_bytes()).hexdigest()!=FIXTURE_SHA:
        raise RuntimeError("Unrecognized fixture")
    results=ROOT.parent/"D1-CUA-Checks"
    results.mkdir(exist_ok=True)
    run=Path(tempfile.mkdtemp(prefix="native-",dir=results))
    inbox=run/"NoCode-Inbox"
    inbox.mkdir()
    shutil.copyfile(source,inbox/"LineItems.exe")
    print("Isolated test",run,flush=True)
    files=(ROOT/"scripts/portable-files.txt").read_text("utf-8-sig").splitlines()
    for name in files+["tests/manual/windows_vlm_cua/native_practice.py","tests/manual/windows_vlm_cua/console_smoke.py"]:
        if name.startswith(("apps/","packages/","scripts/","tests/")) or name in {".env.example","pyproject.toml"}:
            p=run/name
            if not p.resolve().is_relative_to(run):
                raise ValueError("Invalid file")
            p.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(ROOT/name,p)
    env={k:v for k,v in os.environ.items() if k.upper() in
         "SYSTEMROOT SYSTEMDRIVE WINDIR COMSPEC PATH PATHEXT TEMP TMP USERPROFILE LOCALAPPDATA APPDATA PROGRAMDATA PROGRAMFILES PROGRAMFILES(X86)".split()}
    env.update(JIUWENSWARM_DATA_DIR=str(run/"qa"),HF_HUB_OFFLINE="1")
    if interactive:
        from dotenv import dotenv_values
        only=os.getenv("BEEBRIDGE_LOCAL_ONLY",dotenv_values(ROOT/".env").get("BEEBRIDGE_LOCAL_ONLY","false"))
        if (only or "").lower() not in {"0","false","off","no"}:
            raise RuntimeError("Offline policy is enabled. Use Start-NoCode.bat instead.")
        book=ROOT.parent/"WinD1/体验/orders.xlsx"
        if book.exists() and hashlib.sha256(book.read_bytes()).hexdigest()=="f0be42efd0506957ffa05f257f174b407e31011ace00b92cfbc691f52853f287":
            shutil.copyfile(book,run/"orders.xlsx")
        return subprocess.call([sys.executable,"-I","-B","-X","utf8",
                                str(run/"scripts/windows_vision_lab.py"),"isolated"],env=env,cwd=run)
    if live:
        digest=os.environ.get("APPROVED_FRAME_DIGEST","")
        if len(digest)!=64 or os.getenv("BEEBRIDGE_LOCAL_ONLY","").lower() in ("1","true","yes","on"):
            raise RuntimeError("Review the synthetic preview first and enable external testing")
        env["APPROVED_FRAME_DIGEST"]=digest
    command=[sys.executable,"-I","-B","-X","utf8",str(run/"tests/manual/windows_vlm_cua/native_practice.py"),"--worker"]
    if ui:
        env["PLAYWRIGHT_BROWSERS_PATH"]=str(Path(sys.executable).parents[1]/"ms-playwright")
    return subprocess.call(command+(["--live"] if live else ["--ui"] if ui else []),env=env,cwd=run)


def worker(live,ui):
    if not ROOT.name.startswith("native-") or ROOT.parent.name!="D1-CUA-Checks" or Path.cwd()!=ROOT:
        raise RuntimeError("Only disposable test workspaces allowed")
    sys.path.insert(0,str(ROOT))
    from fastapi.testclient import TestClient
    from scripts import nocode_console,windows_vision_lab
    import win32gui
    result={"fixture":FIXTURE_SHA,"authorized_live":live,"steps":[]}
    before=win32gui.GetForegroundWindow()

    def report(**changes):
        result.update(changes)
        (ROOT/"results.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),"utf8")
        print(json.dumps(changes,ensure_ascii=False),flush=True)

    def visit(origin,worker_key,verify):
        import secrets
        key=secrets.token_hex(32)
        if ui:
            sys.path.insert(0,str(Path(__file__).resolve().parent))
            import console_smoke
            with console_smoke.fake_provider():
                app=windows_vision_lab.isolated_app(origin,worker_key,key,verify=verify)
                with TestClient(app,base_url="http://127.0.0.1:8100",client=("127.0.0.1",30123),
                                headers={"origin":"http://127.0.0.1:8100","x-api-key":key}) as client:
                    client.post("/api/nocode/command",json={"action":"open","app":FIXTURE_SHA,
                                                           "confirmed":True}).raise_for_status()
                console_smoke.run(app,key,ROOT)
                report(browser_languages=["zh","en"],external_calls=0,provider="synthetic fixture")
                return
        app=windows_vision_lab.isolated_app(origin,worker_key,key,verify=verify)
        with TestClient(app,base_url="http://127.0.0.1:8100",client=("127.0.0.1",30123),
                        headers={"origin":"http://127.0.0.1:8100","x-api-key":key}) as local:
            def post(endpoint,body):
                r=local.post("/api/"+endpoint,json=body)
                if r.status_code!=200:
                    detail=r.json().get("detail",{})
                    diag=detail if isinstance(detail,dict) else {}
                    report(http=r.status_code,code=diag.get("error_code"),diagnostic=diag.get("diagnostic"))
                    raise RuntimeError("Operation refused")
                return r.json()

            state={}
            def cmd(action,**body):
                nonlocal state
                data=dict(action=action,confirmed=True,**body)
                if action!="open":
                    data["rev"]=state["rev"]
                if action in ("scan","preview","recheck"):
                    del data["confirmed"]
                reply=post("nocode/command",data)
                state=reply.get("state",state)
                result["steps"].append(action)
                return reply
            cmd("open",app=FIXTURE_SHA)
            assert state["stage"]=="teach" and state["app"]==FIXTURE_SHA
            controls=state["controls"]
            report(opened=True,control_types=[c["kind"] for c in controls])
            if live:
                import getpass
                if not sys.stdin.isatty():
                    raise RuntimeError("A private terminal is required")
                host="windows-vision/"
                status=post(host+"probe",dict(confirmed=True,api_key=getpass.getpass("Temporary key (hidden): "),
                         base_url="https://api.deepseek.com",model="deepseek-flash"))
                payload=dict(confirmed=True,session=status["session"],target=dict(mode="A",app=FIXTURE_SHA,rev=state["rev"]))
                preview=post(host+"preview",payload)
                import base64
                png=base64.b64decode(preview["image"])
                if (hashlib.sha256(png).hexdigest()!=os.environ.get("APPROVED_FRAME_DIGEST")
                        or preview["anchors"]!=5):
                    raise RuntimeError("The reviewed fixture image changed")
                data=post(host+"analyze",dict(payload,token=preview["token"]))
                field_ids=[c["id"] for c in controls if c["kind"]=="text"]
                matched=[r["control_id"] for r in data["fields"] if r["state"]=="bound"]
                report(model=data["model"],calls=data["calls"],tokens=data["tokens"],elapsed_ms=data["elapsed_ms"],
                       proposed=len(data["fields"]),anchors=preview["anchors"],bound=sum(r["state"]=="bound" for r in data["fields"]),
                       all_matches_in_order=matched==field_ids,
                       review=[dict(state=r["state"],role=r["role"],box=r["box"]) for r in data["fields"]],
                       observation=data["observation"],preview_sha256=hashlib.sha256(png).hexdigest())
                post(host+"close",dict(session=status["session"]))
            else:
                import asyncio
                import base64
                from packages.openjiuwen_legacy_mcp.cua_desktop import observe_bound_window
                frame=cmd("vision_frame")
                raw=base64.b64decode(frame["image"])
                (ROOT/"blank-preview.png").write_bytes(raw)
                report(observation=asyncio.run(observe_bound_window(frame["pid"],frame["hwnd"],tuple(frame["bounds"]))),
                       preview_sha256=hashlib.sha256(raw).hexdigest())

            fields=[c for c in controls if c["kind"]=="text"]
            buttons=[c for c in controls if c["kind"]=="button" and c["label"]=="Save"]
            assert len(fields)==5 and len(buttons)==1
            if live and matched==field_ids:
                fields=[next(c for c in fields if c["id"]==k) for k in matched]
            report(selection="confirmed_model" if live and matched==field_ids else "fixture_reference")
            names=["单号","明细1物料","明细1数量","明细2物料","明细2数量"]
            assert state["private_input"]
            for c,name,value in zip(fields,names,["DEMO-A","Brush","6","Valve","7"],strict=True):
                cmd("record",id=c["id"],role="field",name=name,value=value,**({"blank":True} if c.get("cell") else {"cua":True}))
                if not c.get("cell"):
                    entry=state["cua_trace"][-1]
                    assert entry["tools"]==["click","type_text"] and entry["verified"]
                    report(cua_teaching=entry)
            cmd("record",id=buttons[0]["id"],role="save",name="",value="")
            plan=state["proposal"]
            assert plan["columns"]==[0,1,2,1,2] and plan["lines"]==2
            cmd("publish",table=plan["table"],reference=plan["reference"],columns=plan["columns"],proposal=plan["proof"])
            assert state["stage"]=="ready" and not state["history"]
            row=dict(zip(names,["QA-001","Bolt","15","Tray","9"],strict=True))
            permit=cmd("preview",rows=[row])["preview"]
            assert permit["token"]
            result1,=cmd("execute",token=permit["token"])["results"]
            assert result1["verified"] and result1["readback"]==row
            assert state["cua_trace"][-1]["verified"] and state["cua_trace"][-1]["tools"]==["click","type_text"]
            report(cua_business=state["cua_trace"][-1])
            for sample,status in [(row,"DUPLICATE"),({**row,names[-1]:"10"},"CONFLICT")]:
                check=cmd("preview",rows=[sample])["preview"]
                assert check["rows"][0]["status"]==status and not check["token"]
            cmd("recheck")
            assert len(state["history"])==1 and state["history"][0]["verified"]
            report(verified=1,lines=2,duplicate_blocked=True,conflict_blocked=True,
                   foreground_unchanged=before==win32gui.GetForegroundWindow())
    nocode_console.launch(review_host=visit)


if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("--worker",action="store_true")
    choice=ap.add_mutually_exclusive_group()
    choice.add_argument("--live",action="store_true")
    choice.add_argument("--ui",action="store_true")
    choice.add_argument("--interactive",action="store_true")
    options=ap.parse_args()
    if options.worker:
        worker(options.live,options.ui)
    else:
        sys.exit(stage(options.live,options.ui,options.interactive))
