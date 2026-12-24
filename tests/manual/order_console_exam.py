"""Exercise the packaged console and real FastAPI routes using only a fresh test tree."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import socket
import threading
import time
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
import uvicorn

from acceptance_driver import BASE, ALIAS, require


@contextmanager
def serve(app):
    """Bind only an ephemeral loopback port. No production or shared server is contacted."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    config = uvicorn.Config(app, access_log=False, log_level="error", lifespan="off", ws="none")
    server = uvicorn.Server(config)
    runner = threading.Thread(target=server.run, kwargs={"sockets":[sock]}, daemon=True)
    runner.start()
    try:
        for _ in range(150):
            if server.started:
                break
            time.sleep(.1)
        require(server.started, "local isolated API did not start")
        yield "http://127.0.0.1:" + str(sock.getsockname()[1])
    finally:
        server.should_exit = True
        runner.join(timeout=10)
        sock.close()


@contextmanager
def console(app, language, work):
    operator = os.environ["OPS_CONSOLE_API_KEY"]
    errors, loaded = [], set()
    with serve(app) as host, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=[
            "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        ])
        page = browser.new_page(viewport={"width": 1440, "height": 960}, service_workers="block")
        page.set_default_timeout(12000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script(
            f"localStorage.setItem('beebridge_lang',{json.dumps(language)});"
            f"sessionStorage.setItem('beebridge_console_api_key',{json.dumps(operator)})")
        page.route_web_socket("**/*", lambda ws: None)

        def route(req):
            url = req.request.url
            path = urlsplit(url).path
            if not url.startswith(host + "/"):
                return req.abort()
            if path.startswith(("/assets/", "/api/order-batches", "/api/approvals")) or path in {
                    "/", "/api/health", "/api/auth/verify", "/api/profiles", "/api/runs"}:
                if path.startswith("/assets/"):
                    loaded.add(path)
                return req.continue_()
            # Exclude unrelated dashboards, browser discovery, live finance and desktop calls.
            ancillary = {
                "/api/overview":dict(active_faults=[], role_statuses={}, swarm_roles=[], audit_chain_valid=True),
                "/api/settings":dict(developer_mode=False,language=language,settings={}),
                "/api/desktop/profiles":dict(desktop_supported=False, profiles=[], mcp_tools=[]),
                "/api/skills/current":dict(skill=dict(version="1.0.0")),
                "/api/ledger/live":dict(rows=[]),
            }
            if req.request.method != "GET":
                raise RuntimeError("unrelated operation " + path)
            return req.fulfill(json=ancillary.get(path, {"items":[], "rows":[]}))
        page.route("**/*", route)
        try:
            page.goto(host)
            yield page
            require(len(loaded) >= 2 and not errors, f"browser errors {errors}")
        finally:
            page.screenshot(path=work / "review-only.png")
            browser.close()


def workspace(page, language):
    name = "操作台" if language == "zh" else "Workspace"
    page.get_by_role("button", name=name, exact=True).first.click()
    batch = page.get_by_role("button", name=re.compile("批量订单|Batch orders", re.I)).first
    batch.click()


if __name__ == "__main__":
    import sys
    require("sitecustomize" in sys.modules and not Path(".git").exists(), "isolated checkout required")
    from apps.ops_console.backend import api
    with console(api.app, "zh", Path.cwd().parent) as web:
        workspace(web, "zh")


def click_request(page, suffix, button, wait=60000):
    with page.expect_response(lambda r: r.request.method == "POST" and urlsplit(r.url).path == suffix,
                              timeout=wait) as response:
        button.click()
    r = response.value
    require(r.ok, f"UI action {suffix} failed ({r.status})")
    return r.json()


def await_snapshot(operator, page):
    deadline = time.monotonic() + 360
    while time.monotonic() < deadline:
        snapshot = operator.snapshot()
        if snapshot["state"] != "RUNNING":
            return snapshot
        page.wait_for_timeout(300)
    raise TimeoutError("Batch remained in RUNNING")


def approvals(page, language, operator, snapshot):
    from acceptance_driver import datetime_ns
    name = "审批中心" if language == "zh" else "Approval center"
    page.get_by_role("button", name=name, exact=True).first.click()
    page.get_by_label("审批令牌" if language == "zh" else "Approver token", exact=True).fill(
        os.environ["OPS_APPROVER_API_KEY"])
    pending = [row for row in snapshot["rows"] if row["business_state"] == "PENDING_APPROVAL"]
    require(len(pending) == 10, "unexpected approval count")
    for row in pending:
        code = row["order"]["business_id"]
        iid = row["interrupt_id"]
        prior = sum(r["idempotency_key"] == code for r in operator.target.requests())
        require(not prior, "high-amount order sent before decision")
        approve = row["source_row"] <= 67
        choice = (("批准" if approve else "驳回") if language == "zh" else
                  ("Approve" if approve else "Reject"))
        holder = page.locator(f'[data-order-id="{code}"]')
        result = click_request(page, f"/api/approvals/{iid}/resume",
                               holder.get_by_role("button", name=choice, exact=True))
        require(result["item"]["status"] == ("APPROVED" if approve else "REJECTED"), f"wrong decision for {code}")
        operator.decisions.append(dict(business_id=code, decision="APPROVE" if approve else "REJECT",
                                       interrupt_id=iid, prior_requests=prior,
                                       decided_ns=datetime_ns(result["item"]["resumed_at"])))
    page.reload()
    workspace(page, language)


def ui_trial(app, language, work, operator, proof):
    """Drive both the order page and the independent approval view using visible controls."""
    from order_answer import sha, write_json
    evidence = []
    zh = language == "zh"
    with console(app, language, work) as page:
        def button(cn, en):
            return page.get_by_role("button", name=(cn if zh else en), exact=True).first

        def displayed(snapshot):
            # The service may already have frozen the batch while the last visible
            # poll still shows SENDING. Never click against an obsolete revision.
            label = f"{operator.bid} · r{snapshot['revision']}"
            page.get_by_text(label, exact=True).wait_for()

        def observe(where):
            width = page.evaluate("() => document.documentElement.scrollWidth")
            require(width <= page.viewport_size["width"] + 2, f"{where}: horizontal overflow {width}")
            evidence.append(dict(stage=where, lang=language, width=width))
            page.screenshot(path=work / f"{where}.png")

        def select():
            page.locator('input[type="file"]').last.set_input_files(operator.workbook)
            target = page.get_by_label("目标账套" if zh else "Target account", exact=True)
            target.select_option(ALIAS)
            view = click_request(page, BASE + "/preview", button("预检订单", "Preview orders"))
            require(view["source_sha256"] == sha(operator.workbook), "preview file mismatch")
            return view

        workspace(page, language)
        view = select()
        operator.observe_preview(view)
        button("开始批次", "Start batch").wait_for()
        page.locator('tr[data-source-row="101"]').wait_for()
        preview_labels = (["预计新增", "需审批", "已有记录", "等待首行", "订单冲突", "输入无效"] if zh else
                          ["Expected new", "Needs approval", "Existing", "Waiting for first row", "Conflict", "Invalid input"])
        for name, count in zip(preview_labels, (70, 10, 5, 5, 5, 5), strict=True):
            label = page.get_by_role("button", name=name, exact=True).first
            require(str(count) == label.locator("b").inner_text(), f"wrong count for {name}")
        observe("preview")
        result = click_request(page, BASE, button("开始批次", "Start batch"))
        operator.bid = result["batch_id"]
        root = f"{BASE}/{operator.bid}"
        while len(operator.freezes) <= 5:
            state = await_snapshot(operator, page)
            displayed(state)
            if state["state"] == "AWAITING_APPROVAL":
                approvals(page, language, operator, state)
                continue
            if state["state"] == "COMPLETED":
                break
            require(state["state"] == "FROZEN", f"unexpected stop {state['state']}")
            current = state["current_row"]
            row = next(r for r in state["rows"] if r["source_row"] == current)
            code = row["order"]["business_id"]
            require(row["state"] == "UNVERIFIED", f"unexpected {row['state']} for {code}")
            if not operator.freezes:
                page.reload()
                workspace(page, language)
                displayed(state)
                page.locator(f'tr[data-source-row="{current}"]').wait_for()
                pending_row = page.locator('tr[data-source-row="62"]')
                require(("待审批" if zh else "Pending approval") in pending_row.inner_text(),
                        "pending item not restored after reload")
                require(("待核实" if zh else "Unverified") in page.locator(f'tr[data-source-row="{current}"]').inner_text(),
                        "unverified item not visible after reload")
                observe("frozen-after-reload")
            operator.freezes.append(code)
            before = len(operator.target.requests())
            active = page.locator(f'tr[data-source-row="{current}"]')
            require(code in active.inner_text(), "wrong source row displayed")
            lookup = active.get_by_role("button", name="只读查账" if zh else "Reconcile", exact=True)
            click_request(page, root + "/reconcile", lookup)
            require(len(operator.target.requests()) == before, "UI lookup repeated a request")
            check = operator.snapshot()
            displayed(check)
            if check["state"] == "FROZEN":
                page.get_by_label("管理员令牌" if zh else "Administrator token", exact=True).fill(
                    os.environ["OPS_APPROVER_API_KEY"])
                page.get_by_label("放行原因" if zh else "Reason for release", exact=True).fill(
                    f"Independent review of {code}. Continue unrelated rows only")
                resume = button("继续无关订单", "Continue unrelated orders")
            else:
                resume = button("继续", "Resume")
            click_request(page, root + "/resume", resume)
        snapshot = operator.snapshot()
        require(snapshot["state"] == "COMPLETED", snapshot["state"])
        page.reload()
        workspace(page, language)
        page.locator('tr[data-source-row="101"]').wait_for()
        require(page.locator("tr[data-source-row]").count() == 100, "UI did not show 100 results")
        rendered = page.locator("tr[data-source-row]").evaluate_all(
            "(rows) => rows.map(r => [r.dataset.sourceRow, r.cells[1].querySelector('span').innerText, "
            "r.cells[2].innerText, r.cells[3].innerText, r.cells[4].innerText, r.cells[6].innerText])")
        for cells, row in zip(rendered, snapshot["rows"], strict=True):
            values = [row["raw"][k] or "—" for k in ("business_id", "customer_id", "order_date", "amount")]
            expected = [str(row["source_row"]), *values, row.get("erp_id") or row.get("receipt_ref") or "—"]
            require(cells == expected, f"UI row {row['source_row']} differs from persisted data")
        observe("completed")
        first = page.locator('tr[data-source-row="2"]')
        first.get_by_role("button", name="查看证据" if zh else "Evidence", exact=True).click()
        page.get_by_text(snapshot["rows"][0]["evidence_ref"], exact=True).first.wait_for()
        page.get_by_role("button", name=re.compile("异常明细" if zh else "Exceptions")).first.click()
        page.locator('tr[data-source-row="100"]').wait_for()
        actual_errors = sorted(int(n) for n in page.locator("tr[data-source-row]").evaluate_all(
            "(rows) => rows.map(r => r.dataset.sourceRow)"))
        expected_errors = sorted(r["source_row"] for r in snapshot["rows"] if r["business_state"] != "VERIFIED")
        require(actual_errors == expected_errors and len(expected_errors) == 21, "exceptions differ from persisted rows")
        observe("exceptions")
        for name in ("results.xlsx", "results-2.xlsx"):
            before = len(operator.target.requests())
            exported = click_request(page, root + "/export", button("导出结果", "Export results"))
            displayed(exported)
            with page.expect_download() as download:
                button("下载工作簿", "Download workbook").click()
            download.value.save_as(proof / name)
            operator.exports.append(len(operator.target.requests()) - before)
        # Read the persisted view after closing and reopening the UI.
        page.reload()
        workspace(page, language)
        button("下载工作簿", "Download workbook").wait_for()
        observe("reopened")
        write_json(proof / "console.json", dict(lang=language, stages=evidence, exception_rows=actual_errors,
                   operator_actions="browser", backend="FastAPI loopback", assets="packaged dist",
                   source_and_receipt_matches=len(rendered), pending_after_reload=True, unverified_after_reload=True))
        return operator.snapshot()
