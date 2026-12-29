"""Start a fresh isolated acceptance trial from Git or an unpacked portable build.
No orders are submitted to an external service. The worker is a separate process.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
from hashlib import sha256
import importlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile

if __name__ == "__main__":
    # -I ignores the caller's PYTHONPATH and does not add the script directory.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from acceptance_driver import (
    ALIAS, BASE, EXIT, VICTIM, Operator, check_stop, interruption_info, record_trial, require,
)
from check_order_batch import examine
from order_answer import freeze, sha, write_json
from order_isolation import OFFLINE, environment, product_hashes, stage_product

CASES = ("baseline", "before", "sent", "verified", "ui-zh", "ui-en")


def _install(worker, case, stage):
    """Faults exist only in this launcher, never in the service or Runner."""
    from erp_order_fixture import OrderFixture
    from apps.ops_console.backend.routers import order_batches

    def after_commit(request):
        if stage == "start" and case == "sent" and request["idempotency_key"] == VICTIM:
            os._exit(EXIT["sent"])

    fixture = OrderFixture(worker / "target", after_commit=after_commit)
    if stage == "start":
        history = json.loads((worker / "frozen/history.json").read_text(encoding="utf8"))
        faults = json.loads((worker / "frozen/faults.json").read_text(encoding="utf8"))
        fixture.seed(history, faults)
    target = fixture.target()
    original = target.create

    def before_send(order, *, gate, binding):
        if stage == "start" and case == "before" and order["business_id"] == VICTIM:
            os._exit(EXIT["before"])
        return original(order, gate=gate, binding=binding)

    configured = replace(target, create=before_send)
    order_batches.resolve_target = lambda key: configured if key == ALIAS else None
    return fixture


def _save_result(operator, snapshot, proof):
    from apps.ops_console.backend.routers import order_batches

    def forbidden(*args):
        raise AssertionError("result generation accessed the adapter")

    order_batches.resolve_target = forbidden
    first = None
    for _ in range(2):
        before = len(operator.target.requests())
        result = operator.act(snapshot, "export")
        snapshot = operator.snapshot()
        token = result["file_ref"]
        require(token != first and snapshot["export_state"] == "EXPORTED", "not a new copy")
        response = operator.client.get(f"{BASE}/{operator.bid}/files/{token}")
        require(response.status_code == 200, "result download failed")
        filename = "results.xlsx" if first is None else "results-2.xlsx"
        with (proof / filename).open("xb") as stream:
            stream.write(response.content)
        operator.exports.append(len(operator.target.requests()) - before)
        if first is None:
            first = token
    again = operator.client.get(f"{BASE}/{operator.bid}/files/{first}")
    require(again.content == (proof / "results.xlsx").read_bytes(), "old version changed")
    return snapshot


def _worker(args):
    base = Path.cwd()
    work = base.parent
    require(not (base / ".git").exists() and (base / ".env").read_bytes() == (base / ".env.example").read_bytes(),
            "only a fresh isolated export can run the worker")
    require(Path(__file__).resolve() == base / "tests/manual/run_order_acceptance.py", "wrong worker source")
    sys.path[:0] = [str((base / OFFLINE).parent), str(base)]
    offline = importlib.import_module("sitecustomize")
    require(Path(offline.__file__).resolve() == base / OFFLINE, "missing network isolation")
    if args.portable:
        require(Path(sys.executable) == args.portable / ".venv/Scripts/python.exe", "wrong interpreter")
        require(Path(os.environ["PLAYWRIGHT_BROWSERS_PATH"]) == args.portable / ".venv/ms-playwright",
                "wrong browser directory")
        require(_build_id(product_hashes(base)) == args.revision, "wrong product or fixture")
    from fastapi.testclient import TestClient
    from apps.ops_console.backend import api
    from packages.openjiuwen_legacy_mcp.tier2_multimodal import Tier2MultimodalHealer

    require(api.RUNTIME_DIR.resolve() == base / "apps/ops_console/backend/.runtime", "invalid runtime")
    if args.portable:
        for name in ("apps", "packages", "erp_order_fixture", "order_answer", "order_isolation"):
            module = importlib.import_module(name)
            require(Path(module.__file__).resolve().is_relative_to(base), f"external module {name}")
        write_json(args.evidence / f"worker-{args.worker}.json",
                   dict(source=str(base), python=sys.executable, package=str(args.portable),
                        browsers=os.environ["PLAYWRIGHT_BROWSERS_PATH"], build=args.revision))
    calls = []

    async def disabled(*a, **kw):
        calls.append(True)
        raise AssertionError("stable order template attempted model work")

    Tier2MultimodalHealer.call_live_llm_or_vlm = disabled
    proof = args.evidence
    fixture = _install(work, args.case, args.worker)
    try:
        if args.worker == "start":
            write_json(proof / "ledger-before.json", fixture.ledger())
        else:
            stop = interruption_info(api.RUNTIME_DIR, fixture.requests(), fixture.ledger())
            check_stop(args.case, args.exit_code, stop)
            write_json(proof / "interruption.json", dict(stop, exit_code=args.exit_code))

        with TestClient(api.app, headers={"X-API-Key": os.environ["OPS_CONSOLE_API_KEY"]}) as client:
            operator = Operator(client, fixture, work / "frozen/input.xlsx", os.environ["OPS_APPROVER_API_KEY"])
            if args.case.startswith("ui-"):
                from order_console_exam import ui_trial
                snapshot = ui_trial(api.app, args.case[-2:], work, operator, proof)
            else:
                snapshot = operator.process()
            if args.case == "verified":
                if args.worker == "start":
                    write_json(work / "operator.json", dict(freezes=operator.freezes, decisions=operator.decisions,
                                                            browser=fixture.browser_info))
                    require(not calls, "model calls before export")
                    require(len(fixture.requests()) == 76, "not at final checkpoint")
                    os._exit(EXIT["verified"])
                saved = json.loads((work / "operator.json").read_text(encoding="utf8"))
                operator.freezes, operator.decisions = saved["freezes"], saved["decisions"]
            reimport = operator.reimport()
            require(reimport == 0, "identical import submitted an order")
            if not args.preexport and not args.case.startswith("ui-"):
                snapshot = _save_result(operator, snapshot, proof)
            browser = saved["browser"] if args.case == "verified" else fixture.browser_info
            extra = dict(build=args.revision, case=args.case, reimport_requests=reimport,
                         os_exit_code=args.exit_code, redis="disabled",
                         browser=browser["name"], dpi=browser["device_scale_factor"],
                         resolution=browser["viewport"],
                         elapsed_seconds=round(time.time()-args.started, 3))
            manifest = record_trial(proof, operator, api, snapshot, model_calls=len(calls), extra=extra)
            print(json.dumps(manifest["controls"]), flush=True)
    finally:
        fixture.close()


def _build_id(files):
    return "portable-" + sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def _relocate(work, proof, original, resumed, files):
    """Copy a stopped session, including sidecars, before restarting in a new location."""
    def hashes(directory):
        return {p.relative_to(directory).as_posix(): sha(p) for p in directory.rglob("*") if p.is_file()}

    def copy_file(src, dest):
        # Resume with the second installation's code. Retain all mutable
        # state, frozen input and examiner files from the stopped process.
        path = Path(src)
        if path.is_relative_to(work / "src"):
            relative = path.relative_to(work / "src")
            if relative.as_posix() in files:
                path = resumed / relative
        return shutil.copyfile(path, dest)

    before = hashes(work)
    new = Path(tempfile.mkdtemp(prefix="BeeBridge-resumed-", dir=work.parent))
    shutil.copytree(work, new, dirs_exist_ok=True, copy_function=copy_file)
    require(before == hashes(new) == hashes(work), "session files changed during relocation")
    write_json(proof / "relocation.json", dict(original=str(work), resumed=str(new), sha256=before,
                                               original_package=str(original), resumed_package=str(resumed)))
    print("Relocated stopped session:", new, flush=True)
    return new


def _package(root):
    interpreter = root / ".venv/Scripts/python.exe"
    require(interpreter.is_file(), f"Missing packaged interpreter: {interpreter}")
    require((root / ".venv/ms-playwright").is_dir(), "Missing packaged Chromium directory")
    require(not (root / ".git").exists(), "Use an unpacked portable build")
    return interpreter, product_hashes(root)


def _supervise(args):
    root = args.portable or Path.cwd().resolve()
    if args.portable:
        interpreter, files = _package(root)
        version = _build_id(files)
        if args.resume_portable:
            resume_python, other_files = _package(args.resume_portable)
            require(files == other_files, "Cannot resume with a different build")
    else:
        require((root / ".git").exists() and (root / "docs/superpowers/STATUS.md").is_file(),
                "run from the BeeBridge development repository root")
        version = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        interpreter = Path(sys.executable)
    args.evidence.mkdir(parents=True, exist_ok=False)
    work = Path(tempfile.mkdtemp(prefix="BeeBridge-order-", dir=args.evidence.parent if args.portable else None))
    print("Isolated worker:", work, flush=True)
    source = work / "src"
    if args.portable:
        stage_product(root, source, files)
        write_json(args.evidence / "package-files.json", files)
        # Only the independent examiner comes from the dev tree. Product code,
        # the synthetic ERP, offline hook and both UI assets come from the ZIP.
        for script in ("acceptance_driver.py", "check_order_batch.py", "order_console_exam.py",
                       "run_order_acceptance.py"):
            shutil.copyfile(Path(__file__).with_name(script), source / "tests/manual" / script)
    else:
        subprocess.run(["git", "archive", "--format=zip", f"--output={work/'src.zip'}", version], check=True)
        with ZipFile(work / "src.zip") as archive:
            archive.extractall(source)
    shutil.copyfile(source / ".env.example", source / ".env")
    if args.frozen:
        directory = work / "frozen"
        directory.mkdir()
        for name in ("input.xlsx", "history.json", "faults.json", "expected.csv", "freeze.json"):
            shutil.copyfile(args.frozen / name, directory / name)
    else:
        freeze(work / "frozen")
    hashes = json.loads((work / "frozen/freeze.json").read_text(encoding="utf8"))
    for name in ("input.xlsx", "history.json", "faults.json", "expected.csv"):
        require(sha(work / "frozen" / name) == hashes[name], f"changed input {name}")
    keys = dict(OPS_CONSOLE_API_KEY=secrets.token_hex(20), OPS_APPROVER_API_KEY=secrets.token_hex(20))
    started = time.time()
    code = 0
    for stage in (("start",) if args.case not in EXIT else ("start", "resume")):
        if args.portable and args.case == "verified" and stage == "resume":
            work = _relocate(work, args.evidence, root, args.resume_portable or root, files)
            source = work / "src"
            if args.resume_portable:
                root, interpreter = args.resume_portable, resume_python
        env = environment(work, interpreter)
        env.update(keys, BEEBRIDGE_LOCAL_NO_AUTH="false")
        launcher = source / "tests/manual/run_order_acceptance.py"
        require(launcher.is_file(), "Commit the acceptance tools before running the selected build")
        cmd = [str(interpreter), "-I", "-B", "-X", "utf8", str(launcher), "--worker", stage, "--case", args.case,
               "--revision", version, "--evidence", str(args.evidence), "--exit-code", str(code),
               "--started", str(started)]
        if args.portable:
            cmd.extend(["--portable", str(root)])
        if args.preexport:
            cmd.append("--preexport")
        with (work / f"{stage}.log").open("wb") as log:
            code = subprocess.run(cmd, cwd=source, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
        expected = EXIT.get(args.case, 0) if stage == "start" else 0
        print(f"{args.case} {stage} returned {code}", flush=True)
        require(code == expected, f"unexpected worker exit, inspect {work / (stage+'.log')}")
    if args.preexport:
        return
    errors = examine(args.evidence)
    require(not errors, "\n".join(errors[:15]))
    report(args.evidence)
    print("Independent check passed", flush=True)


def report(root):
    """Keep a compact human-readable conclusion with each verified pack."""
    data = json.loads((root / "manifest.json").read_text(encoding="utf8"))
    stop = root / "interruption.json"
    if stop.exists():
        event = json.loads(stop.read_text(encoding="utf8"))
        stage = (f"进程在 {event['phase']} 时以 {event['exit_code']} 退出，目标已收到 "
                 f"{event['total_requests']} 次请求。新进程读取同一批次及登记库，未重复发送。")
    else:
        stage = "本轮不强制终止进程。"
    if (root / "relocation.json").exists():
        moved = json.loads((root / "relocation.json").read_text(encoding="utf8"))
        stage += (f" 核账后、首次导出前将完整会话从 `{moved['original']}` 复制至 `{moved['resumed']}`。"
                  f"重启前逐一核对了 [全部 {len(moved['sha256'])} 个文件的摘要](relocation.json)，"
                  "在新路径复用原账套、登记库与冻结原件，恢复后两次导出。")
        if moved["original_package"] != moved["resumed_package"]:
            stage += (f" 程序和解释器由 `{moved['original_package']}` 切换到 `{moved['resumed_package']}`。"
                      "可核对[首次启动](worker-start.json)和[恢复进程](worker-resume.json)的路径。")
    count = data["controls"]
    text = f"""# 隔离模拟订单验收 · {data['case']}

构建 {data['build']}，批次 {data['batch_id']}。自动化运行耗时 {data['elapsed_seconds']} 秒，包含浏览器与进程启动时间，不能代替业务人员操作时长。

{stage}

独立核对通过。100 行数据各出现一次，两份工作簿均包含 21 行异常。目标收到 {count['requests']} 次创建，新增 {data['counts']['CREATED']} 笔，最终 {count['final_rows']} 条，原有 10 条逐字段未变。{count['verified_lines']} 行已核验，{data['counts']['UNVERIFIED']} 行保留待核实。高额 6 笔获批后创建，4 笔驳回。源文件摘要未变，重导增加 {data['reimport_requests']} 次请求，两次导出各增加 {data['export_requests'][0]}、{data['export_requests'][1]} 次。模型调用 {data['model_calls']}，冲销 {data['voids']}。

[结果副本](results.xlsx) · [第二份副本](results-2.xlsx) · [预期](expected.csv) · [实际](observed.csv) · [独立目标](ledger-after.json) · [请求](requests.json) · [审批](decisions.json) · [事件](events.jsonl) · [批次清单](manifest.json)

仅验证合成账套和程序流程。真实 ERP、生产账套、认证与业务代表签认均未验收。
"""
    with (root / "review.md").open("x", encoding="utf8", newline="\n") as stream:
        stream.write(text)


def main():
    parser = argparse.ArgumentParser(description="Isolated synthetic order acceptance, not a live ERP")
    parser.add_argument("--case", choices=CASES, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--frozen", type=Path)
    parser.add_argument("--portable", type=lambda path: Path(path).resolve(), help="Unpacked portable package root")
    parser.add_argument("--resume-portable", type=lambda path: Path(path).resolve(),
                        help="Second unpacked installation for the verified checkpoint")
    parser.add_argument("--preexport", action="store_true", help="test ingestion only before C4")
    parser.add_argument("--worker", choices=("start", "resume"), help=argparse.SUPPRESS)
    parser.add_argument("--exit-code", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--started", type=float, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--revision", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.resume_portable and (not args.portable or args.portable == args.resume_portable or args.case != "verified"):
        parser.error("--resume-portable requires --case verified and a distinct --portable installation")
    args.evidence = args.evidence.resolve()
    if args.worker:
        _worker(args)
    else:
        _supervise(args)


if __name__ == "__main__":
    main()
