import json
import tomllib
from pathlib import Path
from apps.ops_console.backend.api import app
from packages.openjiuwen_legacy_mcp.version import VERSION

def test_release_labels():
    base = Path("apps/ops_console/frontend_src")
    js = json.loads((base/"package.json").read_text("utf8"))
    lock = json.loads((base/"package-lock.json").read_text("utf8"))
    py = tomllib.loads(Path("pyproject.toml").read_text("utf8"))["project"]
    assert py["version"] == VERSION == app.version == js["version"]
    assert lock["version"] == lock["packages"][""]["version"] == VERSION
    assert "BeeBridge 4.0" not in (base/"src/App.tsx").read_text("utf8")
    assert "BeeBridge 4.0" not in (base/"index.html").read_text("utf8")


def test_batch_can_forward_no_setup(monkeypatch):
    from scripts import launch_beebridge as launcher
    # The desktop launcher sets process-wide defaults. Keep them local to this test.
    monkeypatch.setattr(launcher.os, "environ", launcher.os.environ.copy())
    servers = []
    monkeypatch.setattr(launcher.uvicorn.Server, "run", lambda server: servers.append(server))
    assert launcher.main(["--no-setup", "--no-open", "--port", "39170"]) == 0
    assert len(servers) == 1


def test_portable_excludes_local_incremental_build_state():
    from scripts.build_portable_backup import _should_skip_file
    assert _should_skip_file("apps/ops_console/frontend_src/tsconfig.tsbuildinfo")
