"""Compile and launch the two standalone practice programs in a fresh export only."""
from contextlib import contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from secrets import token_hex
import subprocess
from threading import Thread
import time

import psutil
import win32con
import win32gui
import win32process

from packages.openjiuwen_legacy_mcp import transfer_lab, transfer_native
from packages.openjiuwen_legacy_mcp.transfer_lab import require

MANUAL = Path(__file__).resolve().parent


def _document():
    rows = []
    cities = ("苏州", "宁波", "杭州", "上海", "南京")
    for i in range(10):
        values = (f"WEB-{26017+i}", "江湾实验室", cities[i % 5], ("东海物流", "晨星运输")[i % 2], f"{528901+i:010d}")
        rows.append("<tr>" + "".join(f"<td>{v}</td>" for v in values) + "</tr>")
    return ("""<!DOCTYPE html><html lang="zh"><meta charset="utf-8"><title>出库查询 Web A</title>
        <main><h1>网页出库练习账套</h1>修订 <output>1</output><table>
        <thead><tr><th>出库关联号</th><th>收件单位</th><th>目的地</th><th>物流公司</th><th>面单号</th></tr></thead>
        <tbody>""" + "".join(rows) + "</tbody></table></main></html>").encode("utf8")


@contextmanager
def _website():
    page = _document()
    path = "/" + token_hex(16)

    class ReadOnly(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != path or self.headers.get("Host") != host:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *args):
            pass  # Never expose the capability URL in logs.

    with ThreadingHTTPServer(("127.0.0.1", 0), ReadOnly) as server:
        host = "127.0.0.1:" + str(server.server_port)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            reader = transfer_lab.WebSource("http://" + host + path, sha256(page).hexdigest())
            try:
                yield reader.read
            finally:
                reader.close()
        finally:
            server.shutdown()
            worker.join()


class _Exercise(transfer_lab.Lab):
    def switch_source(self):
        """Simulate the operator pressing Next. Only in the QA fixture."""
        before = self.read("desktop")
        win32gui.SendMessageTimeout(self._source._parent[401], win32con.BM_CLICK, 0, 0, win32con.SMTO_ABORTIFHUNG, 1500)
        require(int(self.read("desktop")["revision"]) == int(before["revision"]) + 1)


def _launch(work, runtime, processes, name, title):
    csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    exe = work / (name + ".exe")
    src = MANUAL / (name + ".cs")
    require(src.resolve(strict=True) == src and not exe.exists())
    subprocess.run([csc, "/nologo", "/codepage:65001", "/target:winexe", "/out:" + str(exe), src],
                   cwd=work, check=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    digest = sha256(exe.read_bytes()).hexdigest()
    rule = runtime / "desktop_fill_trust" / (digest + ".json")
    rule.parent.mkdir(parents=True, exist_ok=True)
    require(rule.parent.resolve() == rule.parent)
    with rule.open("x", encoding="utf8") as out:
        json.dump(dict(executable=str(exe), adapter="restricted-transfer-only"), out)
    process = subprocess.Popen([exe], cwd=work)
    processes.append(process)
    created = psutil.Process(process.pid).create_time()
    for _ in range(200):
        require(process.poll() is None)
        hwnd = win32gui.FindWindow(None, title)
        if hwnd and win32gui.IsWindowVisible(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == process.pid:
            return transfer_native.Window(runtime, exe, process.pid, created, digest, hwnd)
        time.sleep(0.05)
    raise ValueError("Practice window missing")


@contextmanager
def open_lab(work: Path, runtime: Path, check=False):
    require(MANUAL.parents[1] == Path.cwd() and not (Path.cwd() / ".git").exists())
    work, runtime = work.absolute(), runtime.absolute()
    require(work.resolve(strict=True) == work and not any(work.iterdir()) and runtime.resolve() == runtime)
    files = (MANUAL / "TransferSource.cs", MANUAL / "TransferDesk.cs", Path(__file__),
             Path(transfer_native.__file__), Path(transfer_lab.__file__))
    version = sha256(b"".join(sha256(f.read_bytes()).digest() for f in files)).hexdigest()
    processes = []
    lab = None
    try:
        source = _launch(work, runtime, processes, "TransferSource", transfer_native.SOURCE)
        desk = _launch(work, runtime, processes, "TransferDesk", transfer_native.MAIN)
        require(source.pid != desk.pid)
        with _website() as read:
            lab = _Exercise(source, desk, read, version)
            yield lab
    finally:
        if lab:
            lab.active = False
        if check or lab is None:
            for process in reversed(processes):
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
