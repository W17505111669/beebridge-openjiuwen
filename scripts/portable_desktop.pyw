"""Windowed first-run bootstrap for the Windows x64 package."""
import ctypes as c
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from ctypes import wintypes as w

ROOT = Path(sys.argv[0]).resolve().parent / "workbench"
ENV = ROOT / ".venv"
PY = ROOT / "runtime/python.exe"
DESKTOP = ENV / "Scripts/pythonw.exe"
ENTRY = ROOT / "scripts/desktop_launcher.pyw"
LOG = ROOT / "first-run.log"
TITLE = "BeeBridge  ·  Flash-18"
OFFLINE = (ROOT / "offline/browser").is_dir()
U = c.WinDLL("user32", use_last_error=True)
U.MessageBoxW.argtypes = [w.HWND, w.LPCWSTR, w.LPCWSTR, w.UINT]


def ready():
    try:
        stamp = json.loads((ENV / "beebridge-ready.json").read_text("utf8"))
        return (DESKTOP.is_file() and (ROOT / ".env").is_file()
                and stamp["root"] == str(ROOT)
                and stamp["python"] == str(PY.resolve())
                and stamp["lock"] == hashlib.sha256((ROOT / "requirements-win311.lock").read_bytes()).hexdigest())
    except (OSError, ValueError, KeyError, TypeError):
        return False


def preparing():
    create = U.CreateWindowExW
    create.restype = w.HWND
    create.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, c.c_int, c.c_int, c.c_int, c.c_int,
                       w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
    U.PeekMessageW.argtypes = [c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT]
    U.DispatchMessageW.argtypes = [c.POINTER(w.MSG)]
    U.DestroyWindow.argtypes = [w.HWND]
    U.SetWindowTextW.argtypes = [w.HWND, w.LPCWSTR]
    width, height = 500, 118
    left = max(0, (U.GetSystemMetrics(0)-width)//2)
    top = max(0, (U.GetSystemMetrics(1)-height)//2)
    form = create(0x40000, "STATIC", TITLE + "    首次启动", 0x10C00000,
                  left, top, width, height, None, None, None, None)
    label = create(0, "STATIC", "正在核对安装文件，请稍候…", 0x50000201,
                   0, 0, width-8, 78, form, None, None, None) if form else None
    try:
        # Use the bundled installer's release verification, lock, dependency pins and readiness stamp.
        with LOG.open("wb") as out:
            child = subprocess.Popen([str(PY), "-I", "-B", "-u", "-X", "utf8",
                                     str(ROOT / "scripts/portable_env.py"), "setup", "--unattended"],
                                     cwd=ROOT, stdin=subprocess.DEVNULL, stdout=out,
                                     stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
            message = w.MSG()
            start = time.monotonic()
            last = -1
            while child.poll() is None:
                while U.PeekMessageW(c.byref(message), None, 0, 0, 1):
                    U.TranslateMessage(c.byref(message))
                    U.DispatchMessageW(c.byref(message))
                seconds = int(time.monotonic() - start)
                if label and last != seconds:
                    last = seconds
                    info = "正在安装离线运行环境" if OFFLINE else "正在安装组件并下载浏览器，请保持联网"
                    U.SetWindowTextW(label, f"{info}。已用 {seconds} 秒")
                time.sleep(0.08)
            if child.returncode or not ready():
                hint = "" if OFFLINE else "请检查网络能否下载浏览器。"
                raise RuntimeError("初始化未完成。请确认已完整解压、磁盘空间充足且目录可写。" + hint + "\n日志位于 " + str(LOG))
    finally:
        if form:
            U.DestroyWindow(form)


def main():
    os.chdir(ROOT)
    for name in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "NODE_OPTIONS", "NODE_PATH",
                 "PLAYWRIGHT_NODEJS_PATH", "PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
        os.environ.pop(name, None)
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(ENV / "ms-playwright")
    os.environ["PYTHONNOUSERSITE"] = "1"
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    if not ENTRY.is_file() or not PY.is_file():
        raise RuntimeError("未找到启动文件。请完整解压 ZIP，保留 workbench 子目录。")
    if not ready():
        preparing()
    subprocess.Popen([str(DESKTOP), "-I", "-B", "-X", "utf8", str(ENTRY)], cwd=ROOT)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        U.MessageBoxW(None, str(exc), TITLE, 0x10)
        sys.exit(1)
