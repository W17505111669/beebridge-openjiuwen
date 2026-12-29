"""Exercise the portable copy in a fresh Python interpreter, without a user .env or live services."""
from pathlib import Path
import os
import shutil
import socket
import subprocess
import sys
import time
from types import SimpleNamespace

import httpx
import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def portable(tmp_path):
    root = tmp_path / "蜂桥 copy"
    for folder in ("apps/ops_console/backend", "apps/legacy_expense_portal", "apps/chaos_proxy", "packages"):
        shutil.copytree(ROOT / folder, root / folder,
                        ignore=shutil.ignore_patterns(".runtime", "__pycache__", "archive", "node_modules", "*.zip"))
    (root / "scripts").mkdir()
    for name in ("scripts/launch_beebridge.py", "scripts/cleanup_dirty_records.py", "pyproject.toml"):
        shutil.copyfile(ROOT / name, root / name)
    (tmp_path / ".env").write_text("OPS_CONSOLE_PORT=not-the-installation\n", "utf8")
    return root


def _env(root, **values):
    keep = {"SYSTEMROOT", "PATH", "PATHEXT", "TEMP", "TMP", "WINDIR", "COMSPEC"}
    profile = root.parent / "profile"
    profile.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k in keep}
    env.update(dict.fromkeys(["USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA"], str(profile)))
    return {**env, **values}


def _command(root, *args, setup=""):
    return [sys.executable, "-I", "-X", "utf8", "-c",
            "import sys,runpy,os\n" + setup + "\nsys.argv.pop(0); runpy.run_path(sys.argv[0],run_name='__main__')",
            str(root / "scripts/launch_beebridge.py"), "--no-setup", "--no-open", *args]


def _run(root, *args, **env):
    # Stop before serving in CLI-only tests, including the regression case where a second server starts.
    setup = """
import uvicorn
from types import SimpleNamespace
sys.modules["apps.ops_console.backend.api"] = SimpleNamespace(app=object())
def report(server, *args, **kwargs):
    print('serving', os.getcwd(), server.config.port, os.getenv('BEEBRIDGE_BROWSER_MODE'),
          os.getenv('BEEBRIDGE_LOCAL_NO_AUTH'), flush=True)
    print('expense_db', os.getenv('EXPENSE_DB_PATH'))
    if os.getenv("REENTER"):
        del os.environ["REENTER"]
        runpy.run_path(sys.argv[0], run_name="retry")["main"](["--no-open", "--port", "41002"])
uvicorn.Server.run = report
"""
    return subprocess.run(_command(root, *args, setup=setup), cwd=root.parent, env=_env(root, **env),
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf8", timeout=35)


@pytest.mark.parametrize("value", ["0", "-1", "65536", "not-a-port"])
def test_reject_invalid_ports_without_traceback(portable, value):
    result = _run(portable, "--port", value)
    assert result.returncode == 2 and "1..65535" in result.stdout, result.stdout
    assert "Traceback" not in result.stdout


def test_duplicate_before_readiness_and_stop_when_inactive(portable):
    result = _run(portable, "--port", "41001", REENTER="1")
    assert result.returncode == 0 and result.stdout.count("serving ") == 1, result.stdout
    assert _run(portable, "--stop").returncode == 0


def test_install_root_dotenv_and_cli_precedence(portable):
    (portable / ".env").write_text(
        "OPS_CONSOLE_PORT=invalid\nBEEBRIDGE_LOCAL_NO_AUTH=false\nBEEBRIDGE_BROWSER_MODE=headless\n",
        encoding="utf-8-sig",
    )
    error = _run(portable)
    assert error.returncode == 2 and "OPS_CONSOLE_PORT" in error.stdout, error.stdout
    assert "Traceback" not in error.stdout
    with _bound() as reservation:
        port = str(reservation.getsockname()[1])
    result = _run(portable, "--port", port, OPS_CONSOLE_PORT="also-invalid")
    assert f"serving {portable} {port} headless false" in result.stdout, result.stdout
    result = _run(portable, OPS_CONSOLE_PORT=port, BEEBRIDGE_BROWSER_MODE="resident")
    assert f"serving {portable} {port} resident false" in result.stdout, result.stdout


def test_local_database_ignores_inherited_path_and_rejects_dotenv_escape(portable):
    inherited = str(portable.parent / "previous-install.db")
    result = _run(portable, EXPENSE_DB_PATH=inherited)
    assert result.returncode == 0 and inherited not in result.stdout, result.stdout
    for path in ("../other.db", inherited):
        (portable / ".env").write_text(f"EXPENSE_DB_PATH={path}\n", "utf8")
        result = _run(portable)
        assert result.returncode == 2 and "EXPENSE_DB_PATH" in result.stdout, result.stdout
    result = _run(portable, BEEBRIDGE_LOCAL_ONLY="false", EXPENSE_DB_PATH=inherited)
    assert result.returncode == 0 and f"expense_db {inherited}" in result.stdout


def test_desktop_window_uses_its_own_browser_data(monkeypatch, tmp_path):
    from scripts import launch_beebridge as launcher

    commands = []
    monkeypatch.setattr(launcher, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(launcher, "detect_installed_browsers", lambda: [
        dict(channel="msedge", installed=True, name="Edge", executable_path="msedge.exe")
    ])
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda cmd, **kw:
                        commands.append(cmd) or SimpleNamespace(poll=lambda: None))
    launcher.open_desktop_window("http://127.0.0.1:8100")
    assert any(arg.startswith(f"--user-data-dir={tmp_path}") for arg in commands[0])


def _bound():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    return sock


def test_local_mode_skips_stack_before_any_probe(monkeypatch, tmp_path):
    monkeypatch.setenv("BEEBRIDGE_LOCAL_ONLY", "true")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    from packages.openjiuwen_legacy_mcp import dolibarr_adapter as adapter

    monkeypatch.setattr(adapter, "_is_stack_listening", lambda: pytest.fail("unexpected stack probe"))
    monkeypatch.setattr(adapter, "_build_container_start_cmd", lambda: pytest.fail("unexpected Docker or WSL"))
    with pytest.raises(RuntimeError, match="BEEBRIDGE_LOCAL_ONLY"):
        adapter.ensure_legacy_stack_ready()
    monkeypatch.setenv("BEEBRIDGE_LOCAL_ONLY", "false")
    monkeypatch.setattr(adapter, "_is_stack_listening", lambda: True)
    assert adapter.ensure_legacy_stack_ready() is None


def test_no_model_calls_in_local_mode_with_inherited_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BEEBRIDGE_LOCAL_ONLY", "true")
    for prefix in ("LLM", "VLM"):
        monkeypatch.setenv(prefix + "_API_KEY", "fake-test-key")
        monkeypatch.setenv(prefix + "_BASE_URL", "https://model.invalid")
    from packages.openjiuwen_legacy_mcp.ai_discovery_enhancer import resolve_active_vlm_config
    from packages.openjiuwen_legacy_mcp.desktop_auto_agent import _has_live_llm_env
    from packages.openjiuwen_legacy_mcp.tier2_multimodal import Tier2MultimodalHealer

    healer = Tier2MultimodalHealer()
    assert not healer.has_live_llm() and not healer.has_live_vlm()
    assert not resolve_active_vlm_config()["endpoint"]
    assert not _has_live_llm_env()[0]


def test_local_portal_rejects_unowned_services_before_probe(monkeypatch, tmp_path):
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BEEBRIDGE_LOCAL_ONLY", "true")
    from apps.ops_console.backend import execution_service as service

    monkeypatch.setattr(service, "_probe_http_ok", lambda *a, **kw: pytest.fail("unexpected portal probe"))
    with _bound() as taken:
        for url in ("http://portal.invalid:8104", f"http://127.0.0.1:{taken.getsockname()[1]}"):
            monkeypatch.setenv("LEGACY_EXPENSE_PORTAL_URL", url)
            result = service.ensure_local_expense_portal_running()
            assert not result["available"] and result["error"]


def _wait_for_console(process, log):
    deadline = time.monotonic() + 35
    while process.poll() is None and time.monotonic() < deadline:
        for line in log.read_text("utf8", errors="replace").splitlines():
            if "(Local URL): " in line:
                url = line.split()[-1]
                try:
                    if httpx.get(url + "/api/health", trust_env=False, timeout=1).status_code == 200:
                        return url
                except httpx.HTTPError:
                    pass
        time.sleep(0.15)
    pytest.fail(log.read_text("utf8", errors="replace"))


# The guard runs only inside the disposable server process. Deny DNS and connection attempts
# before any data can leave. Windows asyncio may use an ephemeral loopback socket pair.
_GUARD = """
from pathlib import Path
import threading
root = Path(sys.argv[1]).parents[1]
def guard(event, args):
    if event == 'socket.getaddrinfo':
        host, port = args[:2]
    elif event == 'socket.connect' and isinstance(args[1], tuple):
        host, port = args[1][:2]
    elif event == 'subprocess.Popen':
        if not any(s in str(args[:2]).lower() for s in ('docker', 'wsl')):
            return
        host, port = str(args[0]), 0
    else:
        return
    if host in ('127.0.0.1', '::1') and isinstance(port, int) and port > 10000:
        return
    with open(root / 'attempts.txt', 'a') as f:
        print(event, host, port, file=f)
    raise OSError('outbound access prohibited')
sys.addaudithook(guard)
def watchdog():
    for _ in range(600):
        if (root / 'timeout').exists():
            break
        threading.Event().wait(0.1)
    os._exit(124)
threading.Thread(target=watchdog, daemon=True).start()
"""


def test_local_only_console_and_expense_portal_lifecycle(portable):
    with _bound() as reservation:
        portal_port = reservation.getsockname()[1]
        portal = f"http://127.0.0.1:{portal_port}"
    with _bound() as taken:
        preferred = taken.getsockname()[1]
        (portable / ".env").write_text(
            f"OPS_CONSOLE_PORT={preferred}\nLEGACY_EXPENSE_PORTAL_URL={portal}\n"
            "REDIS_URL=redis://127.0.0.1:6379/0\nMARIADB_HOST=database.invalid\n"
            "DOLIBARR_ERP_URL=http://erp.invalid\nLLM_BASE_URL=https://model.invalid\n"
            "LLM_API_KEY=fake-test-key\nEXPENSE_DB_PATH=.runtime/local.db\n", "utf8")
        log = portable / "console.log"
        outside = portable.parent / "unexpected.db"
        with log.open("wb") as output:
            process = subprocess.Popen(_command(portable, setup=_GUARD), cwd=portable.parent,
                                       env=_env(portable, EXPENSE_DB_PATH=str(outside)),
                                       stdout=output, stderr=subprocess.STDOUT)
        try:
            url = _wait_for_console(process, log)
            assert url != f"http://127.0.0.1:{preferred}"
            with httpx.Client(base_url=url, timeout=6, trust_env=False) as http:
                for endpoint in ("overview", "ledger/live", "ecosystem/telemetry", "settings", "settings/diagnostics"):
                    assert http.get(f"/api/{endpoint}").status_code == 200, endpoint
                assert not outside.exists(), "overview opened the inherited database outside the portable copy"
                assert (portable / ".runtime/local.db").is_file()
                assert not http.get("/api/tutorial/status").json()["dolibarr"]["available"]
                assert not http.post("/api/settings/test-llm", json={}).json()["ok"]
                start = http.post("/api/tutorial/start-local-sandbox").json()
                assert start["available"] and start["started_by_console"], start
                assert http.get(portal + "/health").json()["system"] == "legacy_expense_portal"
                assert http.get("/api/tutorial/status").json()["expense_portal"]["available"]
                reset = http.post("/api/demo/reset").json()
                assert reset["cleanup"]["skipped"] and not reset["mariadb_cleaned"], reset
            attempts = portable / "attempts.txt"
            assert not attempts.exists(), attempts.read_text()
            assert not (portable.parent / "profile/.jiuwenswarm").exists()
            assert str(preferred) in log.read_text("utf8")
            duplicate = _run(portable, "--port", "41980")
            assert duplicate.returncode == 0 and url in duplicate.stdout and "serving " not in duplicate.stdout
        finally:
            stop = _run(portable, "--stop")
            if stop.returncode != 0 and process.poll() is None:
                (portable / "timeout").touch()
            process.wait(timeout=15)
        assert process.returncode == stop.returncode == 0, stop.stdout
        for port in (portal_port, int(url.rsplit(":", 1)[1])):
            with socket.socket() as client:
                client.settimeout(0.4)
                assert client.connect_ex(("127.0.0.1", port)) != 0
        restarted = _run(portable)
        assert restarted.returncode == 0 and "serving " in restarted.stdout


def test_console_leaves_the_configured_portal_port_free(portable):
    with _bound() as taken:
        preferred = taken.getsockname()[1]
        if preferred == 65535:
            preferred = 65534
        portal = preferred + 1
        env = {"LEGACY_EXPENSE_PORTAL_URL": f"http://127.0.0.1:{portal}"}
        for port in (portal, preferred):
            result = _run(portable, "--port", str(port), **env)
            assert result.returncode == 0, result.stdout
            assert f"serving {portable} {portal} " not in result.stdout
