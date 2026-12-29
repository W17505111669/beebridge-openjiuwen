"""Windows portable bootstrap. Only stdlib is needed before creating the environment."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".venv"
PYTHON = ENV / "Scripts/python.exe"
BROWSERS = ENV / "ms-playwright"
LOCK = ROOT / "requirements-win311.lock"
READY = ENV / "beebridge-ready.json"
INDEX = ROOT / "apps/ops_console/frontend/dist/index.html"
SETUP = "请运行 Setup-BeeBridge.bat，修复损坏文件可加 --repair。"
FLAGS = ["-I", "-B", "-X", "utf8"]


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def validate_files():
    if not INDEX.is_file() or not LOCK.is_file():
        raise ValueError("缺少控制台或依赖锁，请将完整 ZIP 解压到新目录。")
    assets = re.findall(r'(?:src|href)="/(assets/[^"]+)"', INDEX.read_text("utf8"))
    if not assets or not all((INDEX.parent / name).is_file() for name in assets):
        raise ValueError("控制台静态文件不全，请重新解压。")
    with tempfile.NamedTemporaryFile(dir=ROOT, prefix=".bb-write-"):
        pass


def environment():
    for key in ("PYTHONHOME", "PYTHONPATH", "NODE_OPTIONS", "NODE_PATH", "PLAYWRIGHT_NODEJS_PATH", "VIRTUAL_ENV",
                "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD", "PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
        os.environ.pop(key, None)
    os.environ.update(PYTHONUTF8="1", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
                      PLAYWRIGHT_BROWSERS_PATH=str(BROWSERS), PIP_CONFIG_FILE=os.devnull,
                      JIUWENSWARM_DATA_DIR=str(ROOT / ".runtime/jiuwenswarm"), HF_HUB_OFFLINE="1")


def stamp():
    return {"root": str(ROOT), "python": str(Path(sys._base_executable).resolve()),
            "lock": digest(LOCK)}


def ready():
    try:
        return PYTHON.is_file() and json.loads(READY.read_text("utf8")) == stamp()
    except (OSError, ValueError):
        return False


def run(*args):
    subprocess.run([str(PYTHON), *FLAGS, *args], cwd=ROOT, check=True)


def browser_files():
    return (BROWSERS / "chromium-1255/chrome-win64/chrome.exe",
            BROWSERS / "chromium_headless_shell-1255/chrome-headless-shell-win64/chrome-headless-shell.exe")


def probe(deep=False):
    from importlib import metadata
    if Path(sys.prefix).resolve() != ENV:
        raise ValueError("虚拟环境路径错误。")
    installed = {re.sub("[-_.]+", "-", d.name.lower()): d.version for d in metadata.distributions() if d.name}
    missing = []
    for line in LOCK.read_text("ascii").splitlines():
        if "==" in line:
            pin = line.split()[0]
            name, version = pin.split("==")
            if installed.get(name) != version:
                missing.append(pin)
    if missing:
        raise ValueError("缺失或版本不符 " + ", ".join(missing[:8]))
    for exe in browser_files():
        if not exe.is_file() or exe.stat().st_size == 0:
            raise ValueError(f"缺少 Chromium {exe}")
    import fastapi, openpyxl, playwright.sync_api, uvicorn, win32api, PIL, sqlite3, uiautomation
    if deep:
        with playwright.sync_api.sync_playwright() as pw:
            if Path(pw.chromium.executable_path).resolve() != browser_files()[0]:
                raise ValueError("Chromium 目录与 Playwright 不一致")
            for channel in (None, "chromium"):
                browser = pw.chromium.launch(headless=True, channel=channel)
                try:
                    page = browser.new_page()
                    page.set_content("<title>BeeBridge</title>")
                    if page.title() != "BeeBridge":
                        raise ValueError("Chromium 页面验证失败")
                    print(f"[OK] Chromium {browser.version} ({channel or 'shell'})")
                finally:
                    browser.close()
        print(f"[OK] Python {sys.version.split()[0]} x64 / Win32 / UIA / SQLite / Excel / Web")
        print(f"[OK] {BROWSERS}")


def check():
    if not PYTHON.is_file():
        raise ValueError("缺少 .venv 或首次安装未完成。")
    run("-m", "pip", "--isolated", "--disable-pip-version-check", "check")
    run(__file__, "_deep")
    if not ready() and not (ROOT / ".git").is_dir():
        raise ValueError("尚未完成安装或已迁移到新位置。")
    print("[OK] 检查通过。Redis、Docker、WSL、模型及外部数据库均非本机演示必需。")


@contextmanager
def install_lock():
    import msvcrt
    with (ROOT / ".beebridge-install.lock").open("a+b") as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise ValueError("另一个安装进程正在运行，请稍后重试。") from exc
        yield


def verify_bundle():
    manifest = ROOT / "SHA256SUMS.txt"
    if not manifest.is_file():
        if (ROOT / ".git").exists():
            return
        raise ValueError("缺少 SHA256SUMS.txt，请重新解压。")
    for line in manifest.read_text("utf8").splitlines():
        expected, name = line.split("  ", 1)
        path = ROOT / name
        if not path.resolve().is_relative_to(ROOT) or not path.is_file() or digest(path) != expected:
            raise ValueError(f"发布文件缺失或已更改 {name}，请核验 ZIP 后重新解压到新目录。")


def setup(repair):
    with install_lock():
        if ready() and not repair and (ROOT / ".env").exists():
            try:
                check()
                return
            except (ValueError, subprocess.CalledProcessError):
                print("检查失败，尝试按锁恢复环境。", flush=True)
                repair = True
        verify_bundle()
        if READY.exists():
            READY.unlink()
        offline = ROOT / "offline"
        mode = "离线" if offline.is_dir() else "联网"
        print(f"[1/3] {mode}安装 Python 3.11 x64 环境 {ENV}", flush=True)
        if not PYTHON.is_file() or (ROOT / "runtime/python.exe").is_file():
            subprocess.run([sys.executable, *FLAGS, "-m", "venv", "--without-pip", str(ENV)], check=True)
        if not (ENV / "Lib/site-packages/pip/__main__.py").is_file():
            run("-m", "ensurepip", "--default-pip")
        print("[2/3] 校验并安装已锁定的 Windows 依赖", flush=True)
        opts = ["--no-index"] if (ROOT / "wheels").is_dir() else [
            "--index-url", os.getenv("BEEBRIDGE_INDEX_URL") or "https://pypi.org/simple",
            "--retries", "2", "--timeout", "45"]
        vendor = ROOT / "wheels"
        if vendor.is_dir():
            opts.extend(["--find-links", str(vendor)])
        if repair:
            opts.append("--force-reinstall")
        run("-m", "pip", "--isolated", "--disable-pip-version-check", "--no-cache-dir", "install",
            "--no-compile", "--only-binary=:all:", "--require-hashes", "--no-input",
            *opts, "-r", str(LOCK))
        run("-m", "pip", "--isolated", "--disable-pip-version-check", "check")
        print("[3/3] 安装并实际启动 Chromium 与无头内核", flush=True)
        if offline.is_dir():
            shutil.copytree(offline / "browser", BROWSERS, dirs_exist_ok=True)
        else:
            run("-m", "playwright", "install", *(["--force"] if repair else []), "chromium")
        run(__file__, "_deep")
        if not (ROOT / ".env").exists():
            with (ROOT / ".env").open("xb") as f:
                f.write((ROOT / ".env.example").read_bytes())
        READY.write_text(json.dumps(stamp()), encoding="utf8")
        print("[OK] 安装完成，后续启动无需联网。")


def main(action, *args):
    if sys.platform != "win32" or sys.version_info[:2] != (3, 11) or struct.calcsize("P") != 8:
        raise ValueError("需要 Windows x64 与 Python 3.11 x64，请使用完整发布包。")
    os.chdir(ROOT)
    environment()
    if action in ("_probe", "_deep"):
        probe(action == "_deep")
        return 0
    args = [a for a in args if a.lower() != "--unattended"]
    if action == "start" and "--stop" in args:
        if not PYTHON.exists():
            raise ValueError("当前目录尚未安装，无法请求停止。")
    else:
        validate_files()
        if action == "setup":
            setup("--repair" in args)
            return 0
        if action == "check":
            check()
            return 0
        if not ready() and not (ROOT / ".git").is_dir():
            if "--no-setup" in args:
                raise ValueError("未完成安装或目录已迁移。")
            setup(False)
        run(__file__, "_probe")
    if action == "orders":
        cmd = ["tests/manual/run_order_console.py", "--trial-100"]
        if not (ROOT / ".git").exists():
            cmd.append("--portable")
        args = [a for a in args if a != "--no-setup"]
    else:
        cmd = ["scripts/launch_beebridge.py"]
    return subprocess.call([str(PYTHON), *FLAGS, *cmd, *args], cwd=ROOT)


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as error:
        reason = ("子进程失败，退出码 " + str(error.returncode)
                  if isinstance(error, subprocess.CalledProcessError) else str(error))
        print(f"[ERROR] {reason}\n{SETUP} 请检查目录写权限、磁盘空间、网络或离线资源。", file=sys.stderr)
        sys.exit(1)
