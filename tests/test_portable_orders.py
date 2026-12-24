"""Exercise the order launcher outside Git with no system Node or inherited product state."""
from contextlib import closing
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys

from openpyxl import load_workbook
from filelock import FileLock
import pytest

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = Path("tests/manual/run_order_console.py")
DRIVER = ROOT / "tests/manual/run_order_acceptance.py"
SESSION = Path(".order-demo/100")
RUNTIME = Path("apps/ops_console/backend/.runtime")


def test_trials_force_local_mode_and_ignore_operator_configuration(tmp_path, monkeypatch):
    from tests.manual.order_isolation import environment

    monkeypatch.setenv("BEEBRIDGE_LOCAL_ONLY", "false")
    monkeypatch.setenv("DOLIBARR_ERP_URL", "https://outside.invalid")
    monkeypatch.setenv("PLAYWRIGHT_NODEJS_PATH", "missing")
    clean = environment(tmp_path)
    assert clean["BEEBRIDGE_LOCAL_ONLY"] == "true"
    assert clean["REDIS_URL"] == ""
    assert "DOLIBARR_ERP_URL" not in clean and "PLAYWRIGHT_NODEJS_PATH" not in clean
    assert Path(clean["USERPROFILE"]).is_relative_to(tmp_path)


@pytest.fixture
def portable(tmp_path):
    root = tmp_path / "portable copy"
    files = [CONSOLE, Path("tests/manual/order_answer.py"), Path("tests/manual/erp_order_fixture.py"),
             Path("docs/superpowers/handoffs/evidence/isolation/sitecustomize.py"),
             Path("pyproject.toml"), Path(".env.example")]
    for pattern in ("tests/manual/order_isolation.py", "apps/**/*.py", "packages/**/*.py",
                    "apps/ops_console/frontend/dist/**/*", "packages/swarm_agents/*.yaml",
                    "packages/twin_sandbox/profiles/**/*.json"):
        files.extend(file.relative_to(ROOT) for file in ROOT.glob(pattern)
                     if file.is_file() and not any(p.startswith(".") or p == "node_modules"
                                                  for p in file.relative_to(ROOT).parts))
    for name in files:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, root / name)
    (root / ".env").write_text("HIGH_AMOUNT_THRESHOLD=broken", encoding="utf8")
    (root / RUNTIME).mkdir()
    (root / RUNTIME / "user_settings.json").write_bytes(b"do not load")
    return root


def launch(root, *flags):
    env = dict(os.environ, PATH="", HIGH_AMOUNT_THRESHOLD="broken", PLAYWRIGHT_NODEJS_PATH="missing",
               BEEBRIDGE_ENV="production", PYTHONPATH=str(ROOT))
    return subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", root / CONSOLE,
                           "--portable", "--trial-100", *(flags or ["--check"])],
                          cwd=root.parent, env=env, capture_output=True, encoding="utf8", timeout=120)


def account(root):
    db = root / SESSION / "qa/sales-orders.sqlite3"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        assert conn.execute("SELECT count(*) FROM requests").fetchone() == (0,)
        return conn.execute("SELECT account FROM settings").fetchone()[0], conn.execute(
            "SELECT * FROM orders ORDER BY rowid").fetchall()


def test_demo_without_git_or_node_preserves_account_and_input_across_relocation(portable):
    result = launch(portable)
    assert result.returncode == 0, result.stderr
    assert "Isolated Chromium" in result.stdout
    tenant, history = account(portable)
    assert tenant.startswith("QA-") and len(history) == 10
    workbook = SESSION / "qa/synthetic/input.xlsx"
    with closing(load_workbook(portable / workbook, read_only=True)) as book:
        assert book["订单"].max_row == 101
    assert (portable / ".env").read_bytes() == b"HIGH_AMOUNT_THRESHOLD=broken"
    assert [p.name for p in (portable / RUNTIME).iterdir()] == ["user_settings.json"]
    assert (portable / RUNTIME / "user_settings.json").read_bytes() == b"do not load"
    assert not (portable / SESSION / "src" / RUNTIME / "user_settings.json").exists()
    moved = shutil.copytree(portable, portable.parent / "moved copy")
    again = launch(moved)
    assert again.returncode == 0, again.stderr
    assert str(moved / workbook) in again.stdout
    assert account(moved) == (tenant, history)
    assert (moved / workbook).read_bytes() == (portable / workbook).read_bytes()
    (moved / workbook).write_bytes(b"edited sample")
    assert launch(moved).returncode != 0
    assert (moved / workbook).read_bytes() == b"edited sample"
    assert account(moved) == (tenant, history)


def test_demo_never_claims_an_existing_unmarked_directory(portable):
    session = portable / SESSION
    session.mkdir(parents=True)
    (session / "keep").write_bytes(b"existing state")
    result = launch(portable)
    assert result.returncode != 0 and str(session) in result.stderr
    assert list(session.iterdir()) == [session / "keep"]
    assert (session / "keep").read_bytes() == b"existing state"


def test_second_launcher_cannot_enter_the_same_session_on_another_port(portable):
    lock = portable / ".order-demo/100.lock"
    lock.parent.mkdir()
    with FileLock(str(lock)):
        result = launch(portable, "--port", "8778", "--check")
        assert result.returncode != 0 and "已在运行" in result.stderr
        assert not (portable / SESSION).exists()


def test_busy_port_does_not_advertise_or_create_an_order_session(portable):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = str(other.getsockname()[1])
        result = launch(portable, "--port", port)
        assert result.returncode != 0 and port in result.stderr and "--port" in result.stderr
        assert "Isolated qa-orders" not in result.stdout
        assert not (portable / SESSION).exists()


def test_portable_acceptance_requires_the_unpacked_interpreter_without_fallback(portable):
    proof = portable.parent / "proof"
    result = subprocess.run([sys.executable, "-B", "-X", "utf8", DRIVER, "--case", "verified",
                             "--portable", portable, "--evidence", proof], cwd=portable.parent,
                            capture_output=True, encoding="utf8", timeout=20)
    assert result.returncode != 0
    assert str(portable / ".venv/Scripts/python.exe") in result.stderr
    assert not proof.exists()


def test_migration_rejects_a_different_packaged_fixture_before_start(portable):
    proof = portable.parent / "proof"
    (portable / ".venv/Scripts").mkdir(parents=True)
    (portable / ".venv/Scripts/python.exe").touch()
    (portable / ".venv/ms-playwright").mkdir()
    other = shutil.copytree(portable, portable.parent / "other package")
    (other / "tests/manual/erp_order_fixture.py").write_bytes(b"changed simulator")
    result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", DRIVER, "--case", "verified",
                             "--portable", portable, "--resume-portable", other, "--evidence", proof],
                            cwd=portable.parent, capture_output=True, encoding="utf8", timeout=20)
    assert result.returncode != 0 and "different build" in result.stderr.lower()
    assert not proof.exists()
