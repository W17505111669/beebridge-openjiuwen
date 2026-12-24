"""Run only against a new, disposable extraction prepared by verify_portable.py.

The synthetic HTTP form and the console are both loopback-only. This driver never
opens the public test service, consumes a user profile or replays an existing task.
"""
from __future__ import annotations

import argparse
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import sys
from threading import Thread
from uuid import uuid4

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_portable import bat, clean_environment, wait_for_server


def form(default: str, *, tamper=False):
    controls = "".join(f'<input id="{k}Input" name="{k}Input" type="{k}">' for k in
                       ("text", "number", "tel", "email", "password", "url", "search", "date",
                        "time", "month", "week", "file"))
    handler = 'onsubmit="this.elements.numberInput.value=83000"' if tamper else ""
    return f"""<!doctype html><title>Local Quicker FormTest fixture</title>
    <form id="testForm" method="post" enctype="multipart/form-data" {handler}>
    {controls}
    <input type="datetime-local" id="dateTimeInput" name="dateTimeInput">
    <input type="file" multiple id="multiFileInput" name="multiFileInput">
    <input type="color" id="colorInput" name="colorInput" value="#345678">
    <input type="range" id="rangeInput" name="rangeInput" min=0 max=100>
    <input type="radio" id="radio1" name="radioGroup" value="a" checked>
    <input type="radio" id="radio2" name="radioGroup" value="b">
    <input type="radio" id="radio3" name="radioGroup" value="c">
    <input type="checkbox" id="check1" name="check1">
    <input type="checkbox" id="check2" name="check2">
    <input type="checkbox" id="check3" name="check3">
    <select id="selectInput" name="selectInput"><option selected>Pick</option></select>
    <select multiple id="multiSelectInput" name="multiSelectInput"><option>QA</option></select>
    <textarea id="textareaInput" name="textareaInput"></textarea>
    <input type="hidden" id="hiddenInput" name="hiddenInput" value="qa-fixed">
    <input type="text" id="readonlyInput" name="readonlyInput" value="qa-fixed-ro" readonly>
    <input type="text" id="disabledInput" name="disabledInput" value="ignored" disabled>
    <input type="hidden" name="__RequestVerificationToken" value="{default}">
    <button type="submit" id="btnSubmit">Submit</button></form>"""


def verify(root, edition, proof):
    root = root.resolve()
    if (root.name != "beebridge-portable" or not (root.parent / "qa-profile").is_dir()
            or (root / ".git").exists() or not (root / "release.json").is_file()
            or (root / "apps/ops_console/backend/.runtime/profiles").exists()):
        raise RuntimeError("Expected an unused test installation with no registered profiles")
    metadata = json.loads((root / "release.json").read_text("utf8"))
    assert metadata["edition"] == edition
    proof.mkdir(parents=True, exist_ok=False)
    env = clean_environment(root.parent)
    env.update(BEEBRIDGE_LOCAL_ONLY="true", BEEBRIDGE_LOCAL_NO_AUTH="true", BEEBRIDGE_BROWSER_MODE="headless")
    events = []
    token = ""
    tamper = False

    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def html(self, body, status=200):
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            nonlocal token
            if self.path == "/favicon.ico":
                return self.html("", 204)
            events.append(("GET", self.path))
            token = "synthetic-" + uuid4().hex
            self.html(form(token, tamper=tamper))

        def do_POST(self):
            events.append(("POST", self.path))
            body = self.rfile.read(int(self.headers["content-length"]))
            msg = BytesParser(policy=policy.strict).parsebytes(
                b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + body)
            pairs = [(p.get_param("name", header="content-disposition"), p.get_payload(decode=True).decode())
                     for p in msg.iter_parts()]
            fields = dict(pairs)
            ok = (self.path == "/FormTest" and len(pairs) == len(fields)
                  and fields["textInput"] == "QA" and fields["numberInput"] == "63000"
                  and fields["telInput"] == "5550100" and fields["__RequestVerificationToken"] == token
                  and fields["readonlyInput"] == "qa-fixed-ro" and fields["hiddenInput"] == "qa-fixed"
                  and fields["fileInput"] == fields["multiFileInput"] == "" and "disabledInput" not in fields)
            self.html('<p id="receipt">Accepted QA</p>' if ok else "Rejected", 200 if ok else 422)

    with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as target:
        Thread(target=target.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{target.server_port}/FormTest"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            preferred = str(probe.getsockname()[1])
        log = proof / "console.log"
        process = bat(root, env, "Start-BeeBridge", "--no-open", "--no-setup", "--port", preferred,
                      log=log, wait=False)
        try:
            console = wait_for_server(process, log)
            with httpx.Client(base_url=console, timeout=90, trust_env=False) as http:
                def post(path, data, code=200):
                    r = http.post("/api/" + path, json=data)
                    assert r.status_code == code, (path, r.status_code, r.text[:400])
                    return r.json()

                config = post("profiles/discover", dict(url=url, capture_screenshot=False,
                              enable_ai_enhance=False, profile_id="synthetic-self-post"))["profile"]
                assert config["write_endpoint_paths"] == ["/FormTest"] and config["entry_path"] == "/FormTest"
                assert config["native_post_defaults"]["__RequestVerificationToken"] == "per-page"
                assert token not in json.dumps(config)
                config.update(reconcile_mode="receipt_text", receipt_selector="#receipt",
                              amount_field_key="numberinput")
                post("profiles/import", {"profile": config})
                assert events == [("GET", "/FormTest")]
                events.clear()
                order = dict(profile_id=config["profile_id"], idempotency_key="LOCAL-" + uuid4().hex,
                             vendor="QA", sync_treasury=False,
                             payload={"numberinput": "63000", "textinput": "QA", "telinput": "5550100"})
                pending = post("mcp/trigger", order)
                assert pending["status"] == "PENDING_APPROVAL" and not events
                decision = f"approvals/{pending['interrupt_id']}/resume"
                sent = post(decision, {"decision": "APPROVE"})["execution_result"]
                assert sent["status"] == "POSTED", (sent["status"], sent.get("reason"), events)
                post(decision, {"decision": "APPROVE"}, 409)
                assert post("mcp/trigger", order)["idempotent_replay"]
                assert events == [("GET", "/FormTest"), ("POST", "/FormTest")]
                success = events.copy()
                events.clear()
                tamper = True
                changed = post("mcp/trigger", {**order, "idempotency_key": "LOCAL-" + uuid4().hex})
                assert changed["status"] == "PENDING_APPROVAL" and not events
                rejected = post(f"approvals/{changed['interrupt_id']}/resume",
                                {"decision": "APPROVE"})["execution_result"]
                assert rejected["status"] != "POSTED" and events == [("GET", "/FormTest")]
                result = dict(build=metadata["commit"], edition=edition, simulation="loopback",
                              inputs=len(config["custom_fields"]), approved=success,
                              replay_posts=0, before_approval_requests=0, changed=events,
                              changed_status=rejected["status"], receipt_status=sent["status"])
                (proof / "results.json").write_text(json.dumps(result, indent=2), encoding="utf8")
                print(json.dumps(result), flush=True)
        finally:
            target.shutdown()
            if process.poll() is None:
                bat(root, env, "Start-BeeBridge", "--stop", log=proof / "stop.log")
            assert process.wait(timeout=35) == 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("edition", choices=["Offline", "Online"])
    parser.add_argument("proof", type=Path)
    args = parser.parse_args()
    verify(args.root, args.edition, args.proof)
