"""Stage the packaged application without the operator's settings or business data."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys

OFFLINE = Path("docs/superpowers/handoffs/evidence/isolation/sitecustomize.py")
RUNTIME = Path("apps/ops_console/backend/.runtime")
DIST = "apps/ops_console/frontend/dist"
MODULES = ("run_order_console", "order_isolation", "erp_order_fixture", "order_answer")


def _files(root):
    # Only application modules and packaged resources. In particular, never walk
    # backend/.runtime, a working profile, a previous session or frontend_src.
    yield from (OFFLINE, Path("pyproject.toml"), Path(".env.example"), Path(DIST, "index.html"))
    for name in MODULES:
        yield Path("tests/manual", name + ".py")
    for directory in ("apps", "packages"):
        for folder, children, names in os.walk(root / directory):
            current = Path(folder)
            children[:] = [d for d in children if not d.startswith(".") and (current / d).resolve() == current / d
                           and (current / d / "__init__.py").is_file()]
            for name in names:
                if name.endswith(".py"):
                    yield (current / name).relative_to(root)
    for pattern in (DIST + "/assets/*.css", DIST + "/assets/*.js", "packages/swarm_agents/*.yaml",
                    "packages/swarm_agents/agents/*/*.md",
                    "packages/twin_sandbox/profiles/*.json", "packages/twin_sandbox/profiles/desktop/*.json",
                    "packages/swarm_agents/skills/*/SKILL.md", "apps/*/injected/*.js",
                    "packages/*/injected/*.js", "apps/legacy_expense_portal/migrations/*.sql"):
        for path in root.glob(pattern):
            yield path.relative_to(root)


def product_hashes(root):
    files = {}
    for path in _files(root):
        source = root / path
        if not source.is_file() or source.resolve() != source:
            raise ValueError(f"Missing or redirected product file: {source}")
        files[path.as_posix()] = sha256(source.read_bytes()).hexdigest()
    for name in ("apps/ops_console/backend/api.py", "packages/swarm_agents/order_batch.py"):
        if name not in files:
            raise ValueError(f"Incomplete BeeBridge package: {root / name}")
    return files


def stage_product(root, source, hashes):
    source.mkdir()
    for name in hashes:
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / name, target)
    if product_hashes(source) != hashes:
        raise ValueError("Isolated source differs from the unpacked package")


def session_source(root, full):
    """Never repair, refresh or replace a partial or foreign session."""
    work = root / ".order-demo" / ("100" if full else "10")
    source = work / "src"
    if work.resolve() != work:
        raise ValueError(f"Redirected order session: {work}")
    files = product_hashes(root)
    if not work.exists():
        work.mkdir(parents=True)
        stage_product(root, source, files)
        return source, True

    marker = work / "session.json"
    if not marker.is_file():
        raise ValueError(f"Unrecognized or incomplete order session: {work}")
    for path in work.rglob("*"):
        if path.resolve() != path or (path.is_file() and path.stat().st_nlink != 1):
            raise ValueError(f"Linked order session file: {path}")
    if ((source / ".env").exists() or (source / RUNTIME / "user_settings.json").exists()
            or product_hashes(source) != files):
        raise ValueError(f"Changed session settings or product: {work}")
    metadata = json.loads(marker.read_text(encoding="utf8"))
    db = work / "qa/sales-orders.sqlite3"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        account = conn.execute("SELECT account FROM settings").fetchone()
    workbook = work / "qa" / ("synthetic/input.xlsx" if full else "qa-orders.xlsx")
    if not account or metadata != session_identity(account[0], workbook):
        raise ValueError(f"Order session account or workbook changed: {work}")
    return source, False


def session_identity(account, workbook):
    return dict(account=account, workbook_sha256=sha256(workbook.read_bytes()).hexdigest())


def environment(work, interpreter=sys.executable):
    """Keep OS essentials only. Playwright ships its own driver and headless browser."""
    keep = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "TEMP", "TMP", "PATH", "PATHEXT",
            "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    profile = work / "profile"
    profile.mkdir(exist_ok=True)
    env.update(HOME=str(profile), USERPROFILE=str(profile), APPDATA=str(profile), LOCALAPPDATA=str(profile),
               HF_HUB_OFFLINE="1", REDIS_URL="", PUBLIC_DEMO_MODE="false", BEEBRIDGE_ENV="development",
               BEEBRIDGE_LOCAL_ONLY="true", HIGH_AMOUNT_THRESHOLD="50000", JIUWENSWARM_DATA_DIR=str(work / "agent"),
               PLAYWRIGHT_BROWSERS_PATH=str(Path(interpreter).parent.parent / "ms-playwright"))
    return env
