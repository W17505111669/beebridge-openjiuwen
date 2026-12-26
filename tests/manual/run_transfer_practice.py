"""Create a fresh, offline A → BeeBridge → B exercise (developer copy only)."""
import argparse
from pathlib import Path
import socket
import sys
import shutil
import subprocess
import tempfile
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(Path(__file__).resolve().parent))
from order_isolation import environment,OFFLINE
from run_studio_practice import restrict


def stage(check):
    if not (ROOT/".git").exists():
        raise RuntimeError("Run from BeeBridge-Dev")
    work=Path(tempfile.mkdtemp(prefix="BeeBridge-Transfer-",dir=None if check else ROOT.parent))
    archive=work/"source.zip"
    subprocess.run(["git","archive","--format=zip","--output",archive,"HEAD","apps","packages",
                    "tests/manual/run_transfer_practice.py","tests/manual/run_studio_practice.py",
                    "tests/manual/order_isolation.py","tests/manual/transfer_fixture.py",
                    "tests/manual/TransferDesk.cs","tests/manual/TransferSource.cs",
                    OFFLINE,"pyproject.toml",".env.example"],cwd=ROOT,check=True)
    source=work/"src"
    with ZipFile(archive) as z:
        if any({".env",".runtime","node_modules","logs"} & set(Path(n).parts) for n in z.namelist()):
            raise RuntimeError("Unexpected runtime files")
        z.extractall(source)
    shutil.copyfile(source/".env.example",source/".env")
    env=environment(work)
    env["BEEBRIDGE_LOCAL_NO_AUTH"]="true"
    cmd=[sys.executable,"-I","-B","-X","utf8",source/"tests/manual/run_transfer_practice.py","--worker"]
    return subprocess.call(cmd+(["--check"] if check else []),cwd=source,env=env)


def worker(check):
    work=ROOT.parent
    if (not work.name.startswith("BeeBridge-Transfer-") or ROOT!=Path.cwd() or ROOT.name!="src"
            or (ROOT/".git").exists() or (ROOT/"apps/ops_console/backend/.runtime").exists()
            or (ROOT/".env").read_bytes()!=(ROOT/".env.example").read_bytes()):
        raise RuntimeError("Use a new practice export only")
    sys.path[:0]=[str((ROOT/OFFLINE).parent),str(ROOT)]
    import sitecustomize
    if Path(sitecustomize.__file__).resolve()!=ROOT/OFFLINE:
        raise RuntimeError("Isolation unavailable")
    import uvicorn
    from openpyxl import Workbook
    from apps.ops_console.backend import api
    from apps.ops_console.backend.routers import transfers
    from packages.openjiuwen_legacy_mcp.user_settings import save_user_settings
    from tests.manual.transfer_fixture import open_lab
    if api.RUNTIME_DIR.resolve()!=ROOT/"apps/ops_console/backend/.runtime":
        raise RuntimeError("Unexpected runtime")
    save_user_settings(api.RUNTIME_DIR,api.load_user_settings(api.RUNTIME_DIR).model_copy(update={"developer_mode":True}))
    sample=work/"Shipments.xlsx"
    book=Workbook()
    book.active.title="发运"
    book.active.append(["发运单号","收货人","收货地","承运商","运单号"])
    for i in range(10):
        book.active.append([f"XLS-{200+i}","海棠实验室","苏州","东海物流",f"{6001+i:010d}"])
    book.save(sample)
    temp=work/"programs"
    temp.mkdir()
    with open_lab(temp,api.RUNTIME_DIR,check=check) as lab,socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        host="127.0.0.1:"+str(sock.getsockname()[1])
        limited=restrict(api.app,host,transfer=True)
        transfers.install(api.RUNTIME_DIR,lab)
        try:
            if check:
                from fastapi.testclient import TestClient
                with TestClient(limited,base_url="http://"+host) as client:
                    assert client.get("/").status_code==200
                    assert "dispatch-lab" in {r["id"] for r in client.get("/api/plans/catalog").json()["targets"]}
                    assert client.get("/api/transfers").json()=={"items":[]}
                    assert client.post("/api/desktop/auto-run",json={}).status_code==403
                    assert len(lab.read("desktop")["rows"])==len(lab.read("web")["rows"])==10
                    assert not lab.observe()["history"]
                print("PASS isolated sources, blank target, no dispatch")
                return 0
            print("打开 http://"+host+" → 流程 → 发运登记回填。目标选择发运工作台 B。",flush=True)
            print("练习工作簿",sample,"工作表 发运。业务界面只使用本轮模拟数据。",flush=True)
            print("请保留窗口，待核对结束后用 Ctrl+C 停止服务并自行关闭两个练习程序。",flush=True)
            uvicorn.Server(uvicorn.Config(limited,host="127.0.0.1",log_level="warning")).run(sockets=[sock])
            return 0
        finally:
            transfers.uninstall()


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--check",action="store_true")
    p.add_argument("--worker",action="store_true",help=argparse.SUPPRESS)
    args=p.parse_args()
    sys.exit(worker(args.check) if args.worker else stage(args.check))
