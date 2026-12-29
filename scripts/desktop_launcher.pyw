"""BeeBridge desktop entry point. A windowed application, also usable as a gui_scripts entry."""
from __future__ import annotations

import os
import queue
import re
import sys
import threading
import time
from pathlib import Path

import win32api
import win32con as wc
import win32gui as gui

TITLE = "BeeBridge  ·  工作台启动中心"
OPEN, CLOSE = 101, 102
URL = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})")


def workbench():
    folder = Path(sys.argv[0]).resolve().parent
    choices = [folder / "workbench", folder]
    if folder.name == "scripts":
        choices.append(folder.parent)
    for path in choices:
        if (path / "scripts" / "launch_beebridge.py").is_file():
            return path
    raise FileNotFoundError("workbench")


def user_error(exc):
    if isinstance(exc, ModuleNotFoundError):
        return "缺少组件 " + str(exc.name)[:60] + "。请核对本机运行环境。"
    if isinstance(exc, PermissionError):
        return "工作台目录不可写。请检查应用所在目录。"
    if isinstance(exc, FileNotFoundError):
        return "未找到工作台或运行文件。请保留发布目录结构。"
    if isinstance(exc, OSError) and getattr(exc, "winerror", None):
        return "Windows 错误 " + str(exc.winerror) + "。请检查本机目录和端口。"
    return "启动未完成，错误类型为 " + type(exc).__name__ + "。请检查运行环境。"


class Console:
    """The existing launcher owns the bind, lock, settings and graceful server shutdown."""
    def __init__(self):
        self.events = queue.SimpleQueue()
        self.session = ""
        self.location = ""
        self.launcher = None
        self.ended = threading.Event()
        self.closing = threading.Event()
        self.owned = False
        self.failed = False
        self.opening = threading.Lock()

    def tell(self, title, text, address=""):
        self.events.put((title, text, address))

    def instance(self):
        try:
            s, _, address = self.launcher.locked_read_text(self.state).strip().partition(" ")
            match = URL.fullmatch(address)
            if s and match and int(match[1]) <= 65535:
                return s, address
        except (ValueError, OSError):
            pass
        return "", ""

    def watch(self, previous):
        start = time.monotonic()
        warned = False
        while not self.closing.is_set() and not self.failed:
            session, address = self.instance()
            if session and (session != previous or self.ended.is_set()):
                self.owned = session != previous and not self.ended.is_set()
                self.session, self.location = session, address
                self.tell("正在连接本机服务", "正在加载工作台组件，请保留此窗口。", address)
                while self.instance() == (session, address) and not self.closing.is_set():
                    if self.launcher.wait_for_health(address, timeout_s=1.5):
                        self.open()
                        return
                    if not warned and time.monotonic() - start > 45:
                        warned = True
                        self.tell("工作台仍在加载", "服务尚未就绪。不会启动第二个实例。", address)
                return
            if self.ended.is_set():
                self.tell("没有可连接的工作台", "请确认原实例已正常退出，再重新打开启动中心。")
                return
            time.sleep(0.2)

    def open(self):
        if not self.opening.acquire(blocking=False):
            return
        try:
            if self.closing.is_set():
                return
            if not self.location or self.instance() != (self.session, self.location):
                self.tell("实例已变更", "请重新打开启动中心核对当前工作台。")
                return
            if not self.launcher.wait_for_health(self.location, timeout_s=2):
                self.tell("本机服务未响应", "请稍后重新打开，当前任务不会被重发。", self.location)
                return
            opened = self.launcher.open_desktop_window(self.location)
            if opened:
                self.tell("工作台已就绪" if self.owned else "已连接现有工作台",
                          "可最小化此窗口。关闭网页后，可从这里再次打开。", self.location)
            else:
                self.tell("工作台已就绪", "请在浏览器打开下方本机地址。", self.location)
        except Exception as exc:
            self.tell("未能打开页面", user_error(exc), self.location)
        finally:
            self.opening.release()

    def run(self):
        try:
            root = workbench()
            sys.dont_write_bytecode = True
            sys.path.insert(0, str(root))
            self.state = root / ".runtime" / "launcher.state"
            from scripts import launch_beebridge as launcher
            self.launcher = launcher
            previous, _ = self.instance()
            threading.Thread(target=self.watch, args=(previous,), daemon=True).start()
            # Pass application options to the existing in-process entry point.
            status = launcher.main(["--deepseek", "--port", "18591", "--no-open"])
            if status:
                self.failed = True
                self.tell("启动未完成", "无法绑定本机端口或写入运行目录。请检查安装位置。")
            elif self.owned:
                self.tell("工作台已结束", "本机服务已停止。")
        except (Exception, SystemExit) as exc:
            self.failed = True
            self.tell("工作台启动失败", user_error(exc))
        finally:
            self.ended.set()

    def request_stop(self):
        if not self.owned or self.ended.is_set():
            return True
        if self.instance() != (self.session, self.location):
            return False
        try:
            self.launcher.atomic_write_text(self.state.with_name("launcher.stop"), self.session)
            self.closing.set()
        except OSError:
            self.tell("停止请求未发送", "请等待当前任务完成后再试。", self.location)
        return False


def main():
    # pythonw has no standard handles. Some libraries require a stream for formatting.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    console = Console()
    instance = win32api.GetModuleHandle(None)
    fonts = []

    def wndproc(hwnd, msg, wp, lp):
        if msg == wc.WM_COMMAND:
            if wp & 0xffff == OPEN:
                threading.Thread(target=console.open, daemon=True).start()
                return 0
            if wp & 0xffff == CLOSE:
                msg = wc.WM_CLOSE
        if msg == wc.WM_CLOSE:
            if console.closing.is_set():
                return 0
            if not console.ended.is_set() and not console.owned and not console.failed:
                gui.ShowWindow(hwnd, wc.SW_MINIMIZE)
                return 0
            if console.owned and not console.ended.is_set():
                if gui.MessageBox(hwnd, "退出会停止当前工作台。请先确认没有正在填写或保存的任务。确定退出吗？",
                                  TITLE, wc.MB_YESNO | wc.MB_ICONQUESTION | wc.MB_DEFBUTTON2) != wc.IDYES:
                    return 0
            if console.request_stop():
                gui.DestroyWindow(hwnd)
            return 0
        if msg == wc.WM_DESTROY:
            gui.PostQuitMessage(0)
            return 0
        return gui.DefWindowProc(hwnd, msg, wp, lp)

    cls = gui.WNDCLASS()
    cls.hInstance = instance
    cls.lpszClassName = "BeeBridgeConsoleWindow"
    cls.lpfnWndProc = wndproc
    cls.hCursor = gui.LoadCursor(0, wc.IDC_ARROW)
    cls.hbrBackground = wc.COLOR_BTNFACE + 1
    gui.RegisterClass(cls)
    width, height = 596, 306
    x, y = ((win32api.GetSystemMetrics(i) - dim) // 2 for i, dim in enumerate((width,height)))
    window = gui.CreateWindowEx(0, cls.lpszClassName, TITLE,
        wc.WS_CAPTION | wc.WS_SYSMENU | wc.WS_MINIMIZEBOX, max(0,x), max(0,y), width, height,
        0, 0, instance, None)

    def child(kind, content, rect, size, ident=0, style=0):
        control = gui.CreateWindowEx(0, kind, content, wc.WS_CHILD | wc.WS_VISIBLE | style,
                                      *rect, window, ident, instance, None)
        font = gui.LOGFONT()
        font.lfFaceName = "Microsoft YaHei UI"
        font.lfHeight = -size
        font.lfWeight = 600 if size > 18 else 400
        fonts.append(gui.CreateFontIndirect(font))
        gui.SendMessage(control, wc.WM_SETFONT, fonts[-1], True)
        return control

    child("STATIC", "BeeBridge    /    DeepSeek Flash", (28,19,510,26), 16)
    heading = child("STATIC", "正在启动工作台", (26,54,520,42), 27)
    detail = child("STATIC", "正在加载本机运行环境，请稍候。", (28,109,520,48), 16)
    address = child("STATIC", "", (28,156,517,28), 16)
    open_button = child("BUTTON", "打开工作台", (275,201,146,40), 16, OPEN, wc.WS_TABSTOP | wc.BS_DEFPUSHBUTTON)
    close_button = child("BUTTON", "关闭", (433,201,116,40), 16, CLOSE, wc.WS_TABSTOP)
    gui.EnableWindow(open_button,False)
    gui.ShowWindow(window,wc.SW_SHOWNORMAL)
    gui.UpdateWindow(window)
    threading.Thread(target=console.run, daemon=True).start()
    while not gui.PumpWaitingMessages():
        if console.closing.is_set():
            if console.ended.is_set():
                gui.DestroyWindow(window)
                break
            gui.SetWindowText(heading, "正在安全退出")
            gui.EnableWindow(open_button,False)
            gui.EnableWindow(close_button,False)
        else:
            while not console.events.empty():
                title, text, url = console.events.get()
                gui.SetWindowText(heading, title)
                gui.SetWindowText(detail, text)
                gui.SetWindowText(address, url)
                gui.EnableWindow(open_button,bool(url and not console.failed))
                gui.SetWindowText(close_button, "退出工作台" if console.owned and not console.ended.is_set() else "关闭")
        time.sleep(0.05)
    for font in fonts:
        gui.DeleteObject(font)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        gui.MessageBox(0, user_error(exc), TITLE, wc.MB_OK | wc.MB_ICONERROR)
