"""Black-box release boundaries. Do not use real credentials or runtime databases."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import zipfile

import pytest

from scripts import build_portable_backup as pack

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def stage(tmp_path):
    root = tmp_path / "干净 Portable"
    root.mkdir()
    for src in ROOT.iterdir():
        if src.is_file() and (src.suffix in {".bat", ".toml", ".md", ".lock", ".example"} or src.name == "LICENSE"):
            shutil.copyfile(src, root / src.name)
    for name in ("scripts", "packages", "apps", "tests/manual", "docs/superpowers/handoffs/evidence/isolation"):
        for f in (ROOT / name).rglob("*"):
            rel = f.relative_to(ROOT)
            if not f.is_file() or set(rel.parts) & {".runtime", "__pycache__", "node_modules", "frontend_src", "logs"}:
                continue
            if f.suffix.lower() not in {".py", ".js", ".md", ".json", ".css", ".sql", ".yaml", ".html", ".txt", ".lock"}:
                continue
            out = root / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, out)
    for name in ("docker-compose.yml", ".gitignore", "Dockerfile", ".dockerignore",
                 "apps/ops_console/backend/approvals.jsonl", "packages/new_local.py",
                 "apps/ops_console/frontend/dist/assets/old.js", "packages/nested/.env.local",
                 "apps/ops_console/backend/identity.key", "packages/private.sqlite3-wal"):
        out = root / name
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("not a runtime file", encoding="utf8")
    return root


def test_runtime_is_reviewed_allowlist(stage):
    files = {rel for _, rel in pack._collect_source_files(stage)}
    assert "packages/new_local.py" not in files
    assert "scripts/start_real_legacy_stack.ps1" not in files
    assert not any(x.endswith(("approvals.jsonl", ".key", "-wal", "/old.js", ".env.local")) for x in files)
    assert "tests/manual/check_order_batch.py" not in files
    assert "tests/manual/run_order_console.py" in files
    assert "docs/superpowers/handoffs/evidence/isolation/sitecustomize.py" in files
    assert "scripts/cleanup_dirty_records.py" in files
    assert "Check-BeeBridge.bat" in files


def test_dangling_frontend_is_fatal(stage):
    (stage / "apps/ops_console/frontend/dist/index.html").write_text(
        '<script src="/assets/does-not-exist.js"></script>', encoding="utf8")
    with pytest.raises(ValueError, match="assets"):
        pack._collect_source_files(stage)


def test_archive_rejects_extraneous_data_and_traversal(tmp_path):
    path = tmp_path / "bad.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("beebridge-portable/../exit.txt", "bad")
        z.writestr("beebridge-portable/approvals.jsonl", "bad")
    errors = " ".join(pack.audit_portable_zip(path, host_env_path=tmp_path / ".env"))
    assert "exit.txt" in errors and "approvals.jsonl" in errors


@pytest.mark.skipif(sys.platform != "win32", reason="Windows BAT")
def test_no_setup_never_uses_system_python_or_creates_env(stage):
    env = dict(os.environ, PATH=os.path.dirname(sys.executable), PYTHONPATH=str(ROOT))
    proc = subprocess.run([os.environ["COMSPEC"], "/d", "/c", "Start-BeeBridge.bat",
                           "--no-setup", "--no-open", "--unattended"], cwd=stage, env=env,
                          input=b"\r\n", capture_output=True, timeout=30)
    assert proc.returncode != 0
    assert not (stage / ".env").exists()
    assert b"Setup-BeeBridge" in proc.stdout + proc.stderr


def test_check_without_venv_is_actionable_and_read_only(stage):
    proc = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8",
                           stage / "scripts/portable_env.py", "check"], cwd=stage.parent, capture_output=True)
    assert proc.returncode != 0
    assert b"Setup-BeeBridge" in proc.stdout + proc.stderr
    assert not (stage / ".venv").exists() and not (stage / ".env").exists()


def test_windows_lock_is_closed_and_keeps_development_constraints():
    lock = ROOT / "requirements-win311.lock"
    assert lock.is_file()
    pins = dict(line.split()[0].split("==") for line in lock.read_text().splitlines() if "==" in line)
    assert {"openpyxl", "pywin32", "comtypes", "uiautomation", "playwright", "mcp", "workswarm"} <= pins.keys()
    assert not {"pytest", "cupshelpers", "dbus-python", "uvloop", "pycups"} & pins.keys()
    for line in (ROOT / "requirements.lock").read_text().splitlines():
        if "==" in line:
            name, version = line.split("==")
            key = name.lower().replace("_", "-").replace(".", "-")
            if key in pins:
                assert pins[key] == version


def test_browser_driver_ignores_host_node_configuration(monkeypatch):
    from scripts import portable_env
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setenv("NODE_OPTIONS", "--bb-impossible-option")
    monkeypatch.setenv("NODE_PATH", "outside")
    portable_env.environment()
    driver = Path(sys.prefix) / "Lib/site-packages/playwright/driver/node.exe"
    if sys.platform == "win32":
        subprocess.run([driver, "--version"], check=True, env=os.environ)
    assert "NODE_PATH" not in os.environ


def test_allow_only_cpython_vendored_ca_bundle():
    assert not pack._should_skip_file("runtime/Lib/site-packages/pip/_vendor/certifi/cacert.pem")
    assert pack._should_skip_file("apps/ops_console/backend/cacert.pem")
    assert pack._should_skip_file("runtime/Lib/site-packages/pip/_vendor/certifi/private.pem")
