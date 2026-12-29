"""External QA driver. Operate only on a new extraction made by this invocation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import time
from zipfile import ZipFile

import httpx


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def extract(archive, dest):
    dest.mkdir(parents=True, exist_ok=False)
    root = dest / "beebridge-portable"
    with ZipFile(archive) as z:
        for name in z.namelist():
            assert (dest / name).resolve().is_relative_to(root)
        z.extractall(dest)
    expected = {}
    for line in (root / "SHA256SUMS.txt").read_text("utf8").splitlines():
        checksum, name = line.split("  ", 1)
        expected[name] = checksum
    actual = {f.relative_to(root).as_posix(): digest(f) for f in root.rglob("*") if f.is_file()}
    actual.pop("SHA256SUMS.txt")
    assert expected == actual
    print("ZIP", digest(archive), len(actual) + 1, root, flush=True)
    return root


def clean_environment(dest):
    keep = {"SYSTEMROOT", "PROGRAMDATA", "SYSTEMDRIVE", "PATHEXT", "WINDIR", "COMSPEC",
            "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS"}
    env = {k: v for k, v in os.environ.items() if k in keep}
    profile = dest / "qa-profile"
    profile.mkdir(exist_ok=True)
    env.update(dict.fromkeys(["APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME", "TEMP", "TMP"], str(profile)))
    env.update(PATH=str(Path(os.environ["SYSTEMROOT"]) / "System32"), PYTHONHOME="invalid",
               PYTHONPATH="invalid", NODE_OPTIONS="--bb-impossible-option", PLAYWRIGHT_NODEJS_PATH="missing", PLAYWRIGHT_BROWSERS_PATH="missing",
               EXPENSE_DB_PATH=str(profile / "must-not-open.sqlite"))
    for name in ("git", "node", "npm", "python", "py", "docker"):
        assert not shutil.which(name, path=env["PATH"]), name
    return env


def bat(root, env, name, *args, log, expect=0, wait=True):
    with log.open("xb") as out:
        process = subprocess.Popen([env["COMSPEC"], "/d", "/c", name + ".bat", "--unattended", *args],
                                   cwd=root, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env)
    if not wait:
        return process
    code = process.wait(timeout=900)
    print(name, *args, "exit", code, log.name, flush=True)
    assert (code != 0 if expect else code == 0), log
    return log.read_text("utf8", errors="replace")


def wait_for_server(process, log):
    deadline = time.monotonic() + 900
    with httpx.Client(timeout=1, trust_env=False) as http:
        while time.monotonic() < deadline:
            assert process.poll() is None, log
            text = log.read_text("utf8", errors="replace")
            m = re.search(r"Local URL\): (http://127.0.0.1:\d+)", text)
            if m:
                try:
                    if http.get(m[1] + "/api/health").status_code == 200:
                        return m[1]
                except httpx.HTTPError:
                    pass
            time.sleep(.5)
    raise TimeoutError(log)


def console(root, env, label, expense):
    dest = root.parent
    with socket.socket() as other, socket.socket() as free:
        other.bind(("127.0.0.1", 0))
        other.listen()
        preferred = str(other.getsockname()[1])
        free.bind(("127.0.0.1", 0))
        portal = f"http://127.0.0.1:{free.getsockname()[1]}"
        free.close()
        secret = secrets.token_hex(20)
        env = dict(env, LEGACY_EXPENSE_PORTAL_URL=portal, EXPENSE_PORTAL_PASSWORD=secret,
                   EXPENSE_PORTAL_USER="TEST", BEEBRIDGE_BROWSER_MODE="headless")
        log = dest / (label + ".log")
        process = bat(root, env, "Start-BeeBridge", "--port", preferred, "--no-open", log=log, wait=False)
        try:
            url = wait_for_server(process, log)
            assert not url.endswith(":" + preferred)
            print("BUSY", preferred, "READY", url, flush=True)
            duplicate = bat(root, env, "Start-BeeBridge", "--no-open", log=dest / (label + "-duplicate.log"))
            assert "already running" in duplicate and url in duplicate
            with httpx.Client(base_url=url, trust_env=False, timeout=12) as http:
                assert http.get("/api/health").json()["version"] == "4.1.0"
                assert http.get("/api/overview").status_code == 200
                assert not Path(env["EXPENSE_DB_PATH"]).exists()
                assert not http.get("/api/tutorial/status").json()["dolibarr"]["available"]
                if expense:
                    info = http.post("/api/tutorial/start-local-sandbox").json()
                    assert info["started_by_console"] and info["url"] == portal
                    assert http.post(portal + "/login", data=dict(username="TEST", password=secret)).status_code == 303
                    result = http.post(portal + "/expense/submit", data=dict(ticket_no="SYNTH-1",
                                       vendor_name="MOCK", expense_amount="1.00", cost_center="TEST"))
                    assert result.status_code == 303
                    rows = http.get("/api/ledger/live?profile_id=legacy-expense-portal").json()["rows"]
                    assert len(rows) == 1 and rows[0]["idempotency_key"] == "SYNTH-1" and rows[0]["amount"] == 1
                    print("EXPENSE one simulated POST / independent SQLite readback", flush=True)
            code = """
from playwright.sync_api import sync_playwright
import sys
with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="chromium",headless=True)
    page = browser.new_page()
    assets, errors = {}, []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("response",lambda r: assets.update({r.url:r.status}) if "/assets/" in r.url else None)
    page.goto(sys.argv[1],wait_until="domcontentloaded")
    page.wait_for_function("document.querySelector('#root').innerText.length > 30")
    page.reload()
    page.wait_for_function("document.querySelector('#root').innerText.length > 30")
    print("BROWSER", browser.version, page.title(), assets, "pageerrors", errors)
    assert not errors and len(assets)>=2 and set(assets.values())=={200}
    browser.close()
"""
            browser_env = dict(env, PLAYWRIGHT_BROWSERS_PATH=str(root / ".venv/ms-playwright"))
            browser_env.pop("PLAYWRIGHT_NODEJS_PATH")
            browser_env.pop("NODE_OPTIONS")
            subprocess.run([root / ".venv/Scripts/python.exe", "-I", "-B", "-X", "utf8", "-c", code, url],
                           cwd=root, env=browser_env, check=True, timeout=90)
        finally:
            if process.poll() is None:
                bat(root, env, "Start-BeeBridge", "--stop", log=dest / (label + "-stop.log"))
                assert process.wait(timeout=40) == 0
        for address in ([url, portal] if expense else [url]):
            with socket.socket() as client:
                client.settimeout(.5)
                assert client.connect_ex(("127.0.0.1", int(address.rsplit(":", 1)[1]))) != 0
        print("STOPPED released ports", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("zip", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--case", choices=["first", "online", "second"], required=True)
    args = parser.parse_args()
    dest = args.destination.resolve()
    root = extract(args.zip, dest)
    env = clean_environment(dest)
    print("PATH", env["PATH"], "no system Python/Git/Node/Docker", flush=True)
    if args.case != "online":
        env.update(PLAYWRIGHT_DOWNLOAD_HOST="http://127.0.0.1:1", HTTPS_PROXY="http://127.0.0.1:1",
                   PIP_INDEX_URL="http://127.0.0.1:1")
    if args.case == "first":
        assert "Setup-BeeBridge" in bat(root, env, "Start-BeeBridge", "--no-setup", "--no-open",
                                        log=dest / "no-setup.log", expect=1)
        assert not (root / ".env").exists()
        console(root, env, "first-auto", True)
    elif args.case == "online":
        blocked = dict(env, PLAYWRIGHT_DOWNLOAD_HOST="http://127.0.0.1:1")
        bad = bat(root, blocked, "Start-BeeBridge", "--no-open", log=dest / "blocked.log", expect=1)
        assert "Failed to install browsers" in bad and "Local URL" not in bad
        assert not (root / ".venv/beebridge-ready.json").exists()
        assert not (root / ".env").exists()
        bat(root, env, "Setup-BeeBridge", log=dest / "retry.log")
    else:
        bat(root, env, "Setup-BeeBridge", log=dest / "install.log")
    with (root / ".env").open("ab") as f:
        f.write(b"\n# preserve this test setting\n")
    before = digest(root / ".env")
    bat(root, env, "Setup-BeeBridge", log=dest / "repeat.log")
    assert digest(root / ".env") == before
    bat(root, env, "Check-BeeBridge", log=dest / "check.log")
    console(root, env, "restart", False)
    if args.case == "first":
        bat(root, env, "Start-Orders", "--check", log=dest / "demo.log")
    print("PASS", args.case, json.loads((root / "release.json").read_text()), flush=True)


if __name__ == "__main__":
    main()
