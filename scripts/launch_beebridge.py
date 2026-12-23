"""蜂桥 BeeBridge 4.0 一键本机桌面启动器（零手动密钥、可见持久化浏览器、Edge 独立应用窗口）。"""
from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import webbrowser

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import httpx
import uvicorn

from packages.openjiuwen_legacy_mcp.user_settings import detect_installed_browsers

logger = logging.getLogger("beebridge.launcher")


def pick_local_port(preferred: int = 8100, span: int = 50) -> int:
    """优先绑定 127.0.0.1:preferred，若被占用则顺延寻找下一个可用本地端口。"""
    for candidate in range(preferred, preferred + max(1, span)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", candidate))
                return candidate
            except OSError as exc:
                logger.debug("Local port %d is unavailable: %s", candidate, exc)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_health(url: str, timeout_s: float = 25.0) -> bool:
    """轮询本机 /api/health 直至控制面就绪。"""
    health_url = f"{url.rstrip('/')}/api/health"
    deadline = time.perf_counter() + max(1.0, timeout_s)
    with httpx.Client(timeout=1.0, trust_env=False) as client:
        while time.perf_counter() < deadline:
            try:
                resp = client.get(health_url)
                if resp.status_code == 200:
                    return True
            except (httpx.HTTPError, OSError) as exc:
                logger.debug("Waiting for BeeBridge health endpoint %s: %s", health_url, exc)
            time.sleep(0.2)
    return False


def open_desktop_window(url: str) -> str:
    """优先使用 Microsoft Edge 独立应用窗口 (--app) 打开控制台，失败时自动回退 Chrome 或系统默认浏览器。"""
    browsers = {str(b["channel"]): b for b in detect_installed_browsers()}
    for channel in ("msedge", "chrome"):
        info = browsers.get(channel)
        if not info or not info.get("installed"):
            continue
        exe_path = str(info.get("executable_path") or "")
        if not exe_path:
            continue
        cmd = [
            exe_path,
            f"--app={url}",
            "--window-size=1440,920",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        try:
            if sys.platform == "win32":
                creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    creationflags=creationflags,
                )
            else:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            time.sleep(0.35)
            rc = proc.poll()
            if rc is not None and rc != 0:
                logger.warning("%s exited immediately with code %s; trying next browser", channel, rc)
                continue
            return f"{info['name']} (--app)"
        except OSError as exc:
            logger.warning("Failed to launch %s app window: %s", channel, exc)

    if sys.platform == "win32" and hasattr(os, "startfile"):
        try:
            os.startfile(url)
            return "Windows default browser (startfile)"
        except OSError as exc:
            logger.warning("os.startfile failed for %s: %s", url, exc)

    webbrowser.open(url)
    return "default_browser"


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception as exc:
                logger.debug("Stream utf-8 reconfigure skipped: %s", exc)

    parser = argparse.ArgumentParser(description="Launch BeeBridge 4.0 Local Desktop Ops Console")
    parser.add_argument("--port", type=int, default=8100, help="Preferred local port (default: 8100)")
    parser.add_argument("--no-open", action="store_true", help="Do not automatically open the desktop window")
    parser.add_argument("--log-level", default="info", help="Uvicorn log level (default: info)")
    args = parser.parse_args(argv)

    os.environ.setdefault("BEEBRIDGE_LOCAL_NO_AUTH", "true")
    os.environ.setdefault("BEEBRIDGE_BROWSER_MODE", "resident")

    port = pick_local_port(preferred=args.port)
    url = f"http://127.0.0.1:{port}"

    print("=" * 68)
    print("  BeeBridge 4.0 本机桌面控制台正在启动...")
    print(f"  访问地址 (Local URL): {url}")
    print(f"  本机零密钥模式:       {os.environ.get('BEEBRIDGE_LOCAL_NO_AUTH')}")
    print(f"  默认浏览器模式:       {os.environ.get('BEEBRIDGE_BROWSER_MODE')}")
    print("  按 Ctrl+C 可安全关闭服务。")
    print("=" * 68, flush=True)

    print("[BeeBridge] [1/2] 正在加载核心运行引擎（首次冷启动约需 10-25 秒）...", flush=True)
    from apps.ops_console.backend.api import app as console_app

    print(f"[BeeBridge] [2/2] 引擎加载完成，正在绑定 {url} 并打开桌面窗口...", flush=True)

    if not args.no_open:
        def _open_when_ready() -> None:
            if wait_for_health(url, timeout_s=60.0):
                launcher = open_desktop_window(url)
                print(f"[BeeBridge] 控制台已就绪，已通过 {launcher} 打开: {url}", flush=True)
            else:
                print(f"[BeeBridge] 等待服务健康检查超时，请手动在浏览器打开: {url}", flush=True)

        opener = threading.Thread(target=_open_when_ready, name="beebridge-window-opener", daemon=True)
        opener.start()

    config = uvicorn.Config(
        console_app,
        host="127.0.0.1",
        port=port,
        log_level=args.log_level,
        access_log=False,
    )
    server = uvicorn.Server(config)
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
