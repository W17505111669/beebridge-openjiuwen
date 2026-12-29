"""蜂桥 BeeBridge 一键本机桌面启动器（零手动密钥、可见持久化浏览器、Edge 独立应用窗口）。"""
from __future__ import annotations

import argparse
from contextlib import chdir
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import uuid
from urllib.parse import urlsplit
import webbrowser

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import httpx
import uvicorn
from dotenv import dotenv_values, load_dotenv
from filelock import FileLock, Timeout

from packages.openjiuwen_legacy_mcp.version import RELEASE
from packages.openjiuwen_legacy_mcp.config import is_local_only
from packages.openjiuwen_legacy_mcp.storage_utils import atomic_write_text, locked_read_text
from packages.openjiuwen_legacy_mcp.user_settings import detect_installed_browsers

logger = logging.getLogger("beebridge.launcher")


def _bind_local_port(preferred: int, span: int = 50, *, reserved: int | None = None) -> socket.socket:
    """Keep ownership from selection through Uvicorn startup, even during slow imports."""
    if not 1 <= preferred <= 65535:
        raise ValueError("Port must be in 1..65535")
    candidates = range(preferred, min(65536, preferred + max(1, span)))
    for candidate in (*candidates, 0, 0):
        if candidate and candidate == reserved:
            continue
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", candidate))
            if sock.getsockname()[1] == reserved:
                sock.close()
                continue
            return sock
        except OSError as exc:
            sock.close()
            if candidate == 0:
                raise
            logger.debug("Local port %d is unavailable: %s", candidate, exc)
    raise OSError("No available local port")


def pick_local_port(preferred: int = 8100, span: int = 50) -> int:
    """Return an available port for callers that only need a probe."""
    with _bind_local_port(preferred, span) as sock:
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
    """Use a separate profile for the console. Never reuse a personal browser session in local mode."""
    browsers = {str(b["channel"]): b for b in detect_installed_browsers()}
    for channel in ("msedge", "chrome", "chromium"):
        info = browsers.get(channel)
        if not info or not info.get("installed"):
            continue
        exe_path = str(info.get("executable_path") or "")
        if not exe_path:
            continue
        cmd = [
            exe_path,
            f"--app={url}",
            f"--user-data-dir={REPO_ROOT / '.runtime' / 'console_browser' / channel}",
            "--disable-background-networking",
            "--disable-sync",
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

    if is_local_only():
        return ""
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

    parser = argparse.ArgumentParser(description=f"Launch BeeBridge {RELEASE} Local Desktop Ops Console")
    parser.add_argument("--port", help="Preferred local port, 1..65535 (default: OPS_CONSOLE_PORT or 8100)")
    parser.add_argument("--deepseek", action="store_true", help="Use the official DeepSeek Flash model for the desktop team")
    parser.add_argument("--stop", action="store_true", help="Gracefully stop this installation's console")
    parser.add_argument("--no-open", action="store_true", help="Do not automatically open the desktop window")
    # Start-BeeBridge.bat consumes this option and forwards all arguments.
    parser.add_argument("--no-setup", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--log-level", type=str.lower, default="info", choices=uvicorn.config.LOG_LEVELS)
    args = parser.parse_args(argv)

    runtime = REPO_ROOT / ".runtime"
    instance = runtime / "launcher.state"
    stop = runtime / "launcher.stop"
    lock = FileLock(runtime / "launcher.lock")
    try:
        with chdir(REPO_ROOT):
            try:
                lock.acquire(timeout=0.2)
            except Timeout:
                session, _, url = locked_read_text(instance).partition(" ")
                if not args.stop:
                    print(f"[BeeBridge] 本目录已有实例正在运行或启动中 (already running): {url}")
                    return 0
                if not session:
                    print("[BeeBridge] 启动信息尚未就绪，请稍后重试 --stop。", file=sys.stderr)
                    return 1
                atomic_write_text(stop, session)
                try:
                    with lock.acquire(timeout=25):
                        print("[BeeBridge] 本目录的控制台已停止。")
                        return 0
                except Timeout:
                    print("[BeeBridge] 已请求安全退出，等待超时。请检查原控制台。", file=sys.stderr)
                    return 1
            try:
                if args.stop:
                    print("[BeeBridge] 本目录没有正在运行的控制台。")
                    return 0
                return _launch(args, parser, instance, stop)
            finally:
                lock.release()
    except KeyboardInterrupt:
        return 0
    except OSError as exc:
        print(f"[BeeBridge] 本机启动器读写或端口绑定失败: {exc}", file=sys.stderr)
        return 1


def _launch(args: argparse.Namespace, parser: argparse.ArgumentParser, instance: Path, stop: Path) -> int:
    load_dotenv(REPO_ROOT / ".env", override=False, encoding="utf-8-sig")
    raw = args.port if args.port is not None else os.getenv("OPS_CONSOLE_PORT", "8100")
    try:
        preferred = int(raw)
        if not 1 <= preferred <= 65535:
            raise ValueError
    except ValueError:
        parser.error("--port / OPS_CONSOLE_PORT 必须是 1..65535 的整数。")

    if args.deepseek:
        # Opt-in launcher. No inherited model keys or local aliases in this instance.
        for name in ("LLM_API_KEY", "VLM_API_KEY", "BEEBRIDGE_LOCAL_VISION_MODEL"):
            os.environ.pop(name, None)
        os.environ.update(BEEBRIDGE_DESKTOP_FLASH="1", BEEBRIDGE_LOCAL_ONLY="false",
                          LLM_BASE_URL="https://api.deepseek.com", VLM_BASE_URL="https://api.deepseek.com",
                          LLM_MODEL_NAME="deepseek-flash", VLM_MODEL_NAME="deepseek-flash",
                          REDIS_URL="", DB_ORACLE_MODE="false", HF_HUB_OFFLINE="1")
    os.environ.setdefault("BEEBRIDGE_LOCAL_ONLY", "true")
    os.environ["BEEBRIDGE_DESKTOP_BATCHES"] = "1"
    production = os.getenv("BEEBRIDGE_ENV", "").strip().lower() == "production"
    os.environ.setdefault("BEEBRIDGE_LOCAL_NO_AUTH", "false" if production else "true")
    os.environ.setdefault("BEEBRIDGE_BROWSER_MODE", "resident")
    os.environ.setdefault("JIUWENSWARM_DATA_DIR", str(instance.parent / "jiuwenswarm"))
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(REPO_ROOT / ".venv" / "ms-playwright"))
    if is_local_only():
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["REDIS_URL"] = ""
        os.environ["DB_ORACLE_MODE"] = "false"
        # Overview opens SQLite even before the portal starts. Never inherit another installation's DB.
        local = dotenv_values(REPO_ROOT / ".env", encoding="utf-8-sig", interpolate=False)
        raw_db = (local.get("EXPENSE_DB_PATH") or "").strip()
        relative = Path(raw_db or "apps/legacy_expense_portal/.runtime/expense_portal.db")
        if relative.anchor or ".." in relative.parts or "${" in raw_db:
            parser.error("本地模式的 EXPENSE_DB_PATH 必须是本目录内的相对路径。")
        database = (REPO_ROOT / relative).resolve()
        if not database.is_relative_to(REPO_ROOT) or database.is_dir():
            parser.error("EXPENSE_DB_PATH 必须指向本目录内的文件。")
        os.environ["EXPENSE_DB_PATH"] = str(database)

    # A busy console port must not displace the on-demand local expense portal.
    portal = os.getenv("LEGACY_EXPENSE_PORTAL_URL") or "http://127.0.0.1:8104"
    try:
        endpoint = urlsplit(portal)
        reserved = endpoint.port if endpoint.hostname in {"127.0.0.1", "localhost"} else None
    except ValueError:
        parser.error("LEGACY_EXPENSE_PORTAL_URL 的端口或地址无效。")
    with _bind_local_port(preferred, reserved=reserved) as listener:
        port = listener.getsockname()[1]
        if port != preferred:
            print(f"[BeeBridge] 端口 {preferred} 已占用或不可用，已改用 {port}。", file=sys.stderr)
        os.environ["OPS_CONSOLE_PORT"] = str(port)
        session = uuid.uuid4().hex
        url = f"http://127.0.0.1:{port}"
        atomic_write_text(instance, f"{session} {url}")
        try:
            return _serve(args, url, listener, session, stop)
        finally:
            atomic_write_text(instance, "")


def _serve(args: argparse.Namespace, url: str, listener: socket.socket, session: str, stop: Path) -> int:
    print("=" * 68)
    print(f"  BeeBridge {RELEASE} 本机桌面控制台正在启动...")
    print(f"  访问地址 (Local URL): {url}")
    print(f"  本机零密钥模式:       {os.environ.get('BEEBRIDGE_LOCAL_NO_AUTH')}")
    print(f"  默认浏览器模式:       {os.environ.get('BEEBRIDGE_BROWSER_MODE')}")
    print(f"  仅本地服务模式:       {is_local_only()}")
    print("  按 Ctrl+C 或运行 Start-BeeBridge.bat --stop 可安全关闭服务。")
    print("=" * 68, flush=True)

    from apps.ops_console.backend.api import app as console_app

    if not args.no_open:
        def _open_when_ready() -> None:
            if wait_for_health(url, timeout_s=45.0):
                launcher = open_desktop_window(url)
                if launcher:
                    print(f"[BeeBridge] 控制台已就绪，已通过 {launcher} 打开: {url}", flush=True)
                else:
                    print(f"[BeeBridge] 未找到可用的独立浏览器，请手动打开: {url}", flush=True)
            else:
                print(f"[BeeBridge] 等待服务健康检查超时，请手动在浏览器打开: {url}", flush=True)

        opener = threading.Thread(target=_open_when_ready, name="beebridge-window-opener", daemon=True)
        opener.start()

    class DesktopServer(uvicorn.Server):
        async def serve(self, sockets=None) -> None:
            await super().serve(sockets=[listener])

    async def check_stop() -> None:
        if locked_read_text(stop) == session:
            server.should_exit = True

    config = uvicorn.Config(
        console_app,
        host="127.0.0.1",
        port=listener.getsockname()[1],
        log_level=args.log_level,
        access_log=False,
        callback_notify=check_stop,
        timeout_notify=0,
    )
    server = DesktopServer(config)
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
