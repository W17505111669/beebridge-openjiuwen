"""Run with the project interpreter and -I -B. No live ERP configuration is accepted."""
from contextlib import contextmanager, ExitStack
from pathlib import Path
import argparse
import json
import os
import runpy
import shutil
import socket
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
OFFLINE = "docs/superpowers/handoffs/evidence/isolation/sitecustomize.py"


def _copy():
    """Copy tracked sources only, without importing the application from the working tree."""
    work = Path(tempfile.mkdtemp(prefix="BeeBridge-Orders-"))
    source = work / "src"
    names = subprocess.check_output([
        "git", "ls-files", "-z", "--", "apps", "packages", "tests/manual/erp_order_fixture.py",
        "tests/manual/run_order_console.py", "tests/manual/order_answer.py", "tests/manual/order_isolation.py",
        OFFLINE, "pyproject.toml", ".env.example",
    ], cwd=ROOT).decode("utf8").split("\0")
    for name in names:
        path = Path(name)
        if not name or {".env", ".runtime", "node_modules", "__pycache__", "logs"}.intersection(path.parts):
            continue
        if not (ROOT / path).resolve().is_relative_to(ROOT):
            raise ValueError("Outside the development copy")
        dest = source / path
        dest.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(ROOT / path, dest)
    (work / ".qa-orders").write_text("isolated sales orders", encoding="utf8")
    return source


def _disconnected(*args):
    return dict(available=False, rows=[], error="Isolated order console")


def prepare_trial(erp, directory):
    """Seed the examiner's synthetic trial once. Never reset a resumed target."""
    from tests.manual.order_answer import freeze

    inputs = directory / "synthetic"
    if not inputs.exists():
        if erp.seeded:
            raise ValueError("Cannot change the dataset of an existing account")
        freeze(inputs)
    if not erp.seeded:
        erp.seed(json.loads((inputs / "history.json").read_text(encoding="utf8")),
                 json.loads((inputs / "faults.json").read_text(encoding="utf8")))
    return inputs / "input.xlsx"


@contextmanager
def demo(directory, *, full=False):
    from apps.ops_console.backend import execution_service
    from apps.ops_console.backend.routers import order_batches
    from openpyxl import Workbook
    from tests.manual.erp_order_fixture import OrderFixture

    erp = OrderFixture(directory)
    try:
        workbook = prepare_trial(erp, directory) if full else directory / "qa-orders.xlsx"
        if not erp.seeded:
            erp.seed([dict(rowid=f"H-{i:05d}", idempotency_key=f"H{i:04d}", customer_id="C017",
                           order_date="2026-12-23", amount_minor=1280050, status="POSTED")
                      for i in range(1, 11)], {})
        if not workbook.exists():
            book = Workbook()
            book.active.title = "订单"
            book.active.append(["外部单号", "客户编码", "订单日期", "含税金额"])
            for key in ["H0001", "H0002", "00001", "00001", "00002", "00003", "00004", "00005", "00006", "00007"]:
                book.active.append([key, "C017", "2026-12-23", 12800.50])
            book.save(workbook)
        target = erp.target()
        with (patch.object(order_batches, "resolve_target", lambda key: target if key == "qa-orders" else None),
              patch.object(execution_service, "_safe_query_rows_sync", _disconnected),
              patch.object(execution_service, "_safe_query_expense_sync", _disconnected)):
            yield erp, workbook
    finally:
        erp.close()


def guard(app, port, *, plans=False):
    """Limit this temporary demonstration server to local reads and order actions."""
    from starlette.datastructures import Headers
    from starlette.responses import JSONResponse, Response

    host = f"127.0.0.1:{port}"
    reads = {
        "/", "/ws/events", "/api/health", "/api/auth/verify", "/api/settings", "/api/profiles",
        "/api/desktop/profiles", "/api/overview", "/api/runs", "/api/approvals", "/api/audit/bundles",
        "/api/audit/verify", "/api/ledger/live", "/api/skills/current", "/api/benchmarks",
        "/api/bench/results",
    }

    async def restricted(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            headers = Headers(scope=scope)
            local = headers.get("host") == host and headers.get("origin", "http://" + host) == "http://" + host
            path = scope["path"]
            if local and scope.get("method") == "GET" and path == "/api/ecosystem/telemetry":
                return await JSONResponse({"isolated": True, "redis_connected": False})(scope, receive, send)
            orders = path == "/api/order-batches" or path.startswith("/api/order-batches/")
            read = orders or path in reads or path.startswith(("/assets/", "/static/"))
            write = orders or (path.startswith("/api/approvals/") and path.endswith("/resume"))
            if plans:
                read = read or path in ("/api/plans", "/api/plans/catalog")
                write = write or path in {"/api/plans/"+name for name in
                                         ("save","validate","publish","draft","order-preview","run")}
            allowed = (scope.get("method", "GET") == "GET" and read) or (scope.get("method") == "POST" and write)
            if not local or not allowed:
                if scope["type"] == "websocket":
                    return await send({"type": "websocket.close", "code": 1008})
                return await Response(status_code=403)(scope, receive, send)
            if path == "/api/health":
                scope = {**scope, "state": {**scope.get("state", {}), "plans_enabled": plans,
                                             "console_scope": "order-plans" if plans else "orders"}}
        await app(scope, receive, send)

    return restricted


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8777)
    parser.add_argument("--trial-100", action="store_true", help="Use the 100-row synthetic approval and failure trial")
    parser.add_argument("--portable", action="store_true", help="Reopen this package's isolated .order-demo session")
    parser.add_argument("--check", action="store_true", help="In-process smoke test only")
    parser.add_argument("--plans",action="store_true",help="Enable the isolated Excel workflow editor")
    args = parser.parse_args()
    if args.plans and args.portable:
        parser.error("Workflow practice requires a new development copy")
    if (ROOT / ".git").exists():
        if args.portable:
            parser.error("--portable requires an unpacked package")
        source = _copy()
        script = source / "tests/manual/run_order_console.py"
        (source.parent / ".fixture-size").write_text("100" if args.trial_100 else "10", encoding="ascii")
        print("Restart the same isolated session:", script, flush=True)
        return subprocess.call([sys.executable, "-I", "-B", str(script), *sys.argv[1:]], cwd=source)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    with ExitStack() as stack:
        if args.portable:
            from filelock import FileLock, Timeout

            lock = ROOT / ".order-demo" / ("100.lock" if args.trial_100 else "10.lock")
            if lock.resolve() != lock:
                raise SystemExit(f"Redirected session lock: {lock}")
            try:
                stack.enter_context(FileLock(lock, timeout=0, preserve_lock_file=True))
            except Timeout:
                raise SystemExit("此订单演示已在运行。请先关闭原窗口，再重新启动。") from None
        listener = None
        if not args.check:
            listener = stack.enter_context(socket.socket())
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                listener.bind(("127.0.0.1", args.port))
            except OSError as exc:
                raise SystemExit(f"订单演示端口 {args.port} 不可用，请通过 --port 指定其他端口。{exc}") from None
        return _serve(args, listener)


def _serve(args, listener):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from order_isolation import environment, session_identity, session_source

    if args.portable:
        full = args.trial_100
        source, fresh = session_source(ROOT, full)
    else:
        source, fresh = ROOT, False
        if not (source.parent / ".qa-orders").is_file() or (source / ".env").exists():
            raise SystemExit("Use a fresh QA copy created by this launcher")
        full = (source.parent / ".fixture-size").read_text(encoding="ascii") == "100"
        if args.trial_100 and not full:
            raise SystemExit("Use the repository launcher for a new 100-order session")
    os.chdir(source)
    env = environment(source.parent)
    os.environ.clear()
    os.environ.update(env, BEEBRIDGE_LOCAL_NO_AUTH="true")
    runpy.run_path(str(source / OFFLINE))
    sys.path.insert(0, str(source))
    from apps.ops_console.backend import api
    import uvicorn

    if api.RUNTIME_DIR.resolve() != source / "apps/ops_console/backend/.runtime":
        raise SystemExit("Refusing to use an external runtime")
    if args.plans:
        from packages.openjiuwen_legacy_mcp.user_settings import save_user_settings
        settings = api.load_user_settings(api.RUNTIME_DIR)
        save_user_settings(api.RUNTIME_DIR,settings.model_copy(update={"developer_mode":True}))
    server = guard(api.app, args.port, plans=args.plans)
    url = f"http://127.0.0.1:{args.port}"
    with demo(source.parent / "qa", full=full) as (erp, workbook):
        if fresh:
            with (source.parent / "session.json").open("x", encoding="utf8") as stream:
                json.dump(session_identity(erp.target().tenant, workbook), stream)
        print("Isolated qa-orders:", url, "\nWorkbook:", workbook, flush=True)
        if args.check:
            from fastapi.testclient import TestClient
            with TestClient(server, base_url=url) as client:
                assert client.get("/").status_code == 200
                assert client.get("/api/order-batches/targets").json()["items"][0]["target"] == "qa-orders"
                assert not erp.browser_info
                assert erp.target().identify()
                print("Isolated Chromium:", erp.browser_info, flush=True)
        else:
            # The application already records HTTP status and duration with redaction.
            config = uvicorn.Config(server, host="127.0.0.1", port=args.port, access_log=False)
            uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    sys.exit(main())
