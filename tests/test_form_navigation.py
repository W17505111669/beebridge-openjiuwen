"""Self-posting forms. Chromium uses an in-memory target, never the public site."""
from urllib.parse import parse_qsl

import pytest

from packages.openjiuwen_legacy_mcp.profile_generator import build_profile_from_dom_info
from packages.openjiuwen_legacy_mcp.web_submission import _fields
from test_br_web import portal  # noqa: F401
from test_web_transactions import site  # noqa: F401

QUICKER = "https://quickerconnectortests.getquicker.cn/FormTest"
FIELDS = (("textInput", "text"), ("numberInput", "number"), ("telInput", "tel"))
VALUES = {"textinput": "demo", "numberinput": "15", "telinput": "5550100"}


def profile(url=QUICKER, action="", *, receipt=True):
    inputs = [dict(tag="input", type=t, name=k, id=k, css_selector="#" + k) for k, t in FIELDS]
    info = dict(forms=[dict(id="testForm", method="POST", action=action)],
                elements=inputs + [dict(tag="button", type="submit", id="btnSubmit",
                                        css_selector="#btnSubmit", text="提交")])
    draft = build_profile_from_dom_info(target_url=url, dom_info=info)
    return draft.model_copy(update=dict(amount_field_key="", reconcile_mode="receipt_text" if receipt else "none",
                                        receipt_selector="#ok" if receipt else ""))


def form(action="", *, encoding="multipart/form-data", attrs="", extra="", script=""):
    fields = "".join(f'<input name="{k}" type="{t}" id="{k}">' for k, t in FIELDS)
    return (f'<form id="testForm" method="post" enctype="{encoding}" action="{action}" {attrs}>'
            f'{fields}{extra}<button type="submit" id="btnSubmit">提交</button></form>{script}')


def target(portal, config, html):
    requests = []
    portal.profile = config

    async def serve(route):
        req = route.request
        if req.resource_type == "image" and req.url.endswith("/favicon.ico"):
            return await route.fulfill(status=204)
        if req.method == "POST":
            content = req.headers["content-type"]
            data = (parse_qsl(req.post_data, keep_blank_values=True) if "urlencoded" in content
                    else _fields(content, req.post_data_buffer))
            requests.append(("POST", req.url, dict(data)))
            body = '<p id="ok">Saved QA</p>'
        else:
            requests.append((req.method, req.url, None))
            body = html
        await route.fulfill(content_type="text/html; charset=utf-8", body=body)

    portal.serve = serve
    return requests


@pytest.mark.parametrize("url,action,encoding", [
    (QUICKER, "", "multipart/form-data"),
    ("https://forms.invalid/dir/new", "./new", "application/x-www-form-urlencoded"),
    ("https://forms.invalid/dir/new", "/dir/new", "multipart/form-data"),
    ("https://forms.invalid/edit?dept=a&dept=b", "", "multipart/form-data"),
    ("https://forms.invalid/entry;v=2", "", "application/x-www-form-urlencoded"),
    ("https://forms.invalid/dir/new", "/save", "application/x-www-form-urlencoded"),
])
def test_approved_self_post_once_and_replay(portal, url, action, encoding):
    p = profile(url, action)
    p.amount_field_key = "numberinput"
    seen = target(portal, p, form(action, encoding=encoding))
    request = dict(payload={**VALUES, "numberinput": "63000"})
    pending = portal.trigger(**request).json()
    assert pending["status"] == "PENDING_APPROVAL" and seen == []
    response = portal.decide(pending["interrupt_id"])
    assert response.status_code == 200, response.text[:450]
    assert response.json()["execution_result"]["status"] == "POSTED"
    if p.entry_path in p.write_endpoint_paths:
        assert not portal.health, "the health probe must not double as a second GET on a write path"
    else:
        assert portal.health == [url]
    assert seen == [("GET", url, None), ("POST", p.base_url + p.write_endpoint_paths[0],
                      {"textInput": "demo", "numberInput": "63000", "telInput": "5550100"})]
    assert portal.decide(pending["interrupt_id"]).status_code == 409
    assert portal.trigger(**request).json()["idempotent_replay"]
    assert len(seen) == 2


def test_no_receipt_does_not_claim_success_or_resend(portal):
    seen = target(portal, profile(receipt=False), form())
    result = portal.trigger(payload=VALUES)
    assert result.status_code == 200, result.text[:450]
    assert result.json()["status"] == "UNVERIFIED"
    assert [event[0] for event in seen] == ["GET", "POST"]
    assert portal.trigger(payload=VALUES).status_code == 409
    assert len(seen) == 2


@pytest.mark.parametrize("case", ["get", "amount", "extra", "query", "other-origin", "popup"])
def test_self_post_does_not_license_any_other_request(portal, case):
    html = {
        "get": form().replace('method="post"', 'method="get"'),
        "amount": form(attrs='onsubmit="numberInput.value=83000"'),
        "extra": form(extra='<input name="numberInput" type="hidden" value="83000">'),
        "query": form("/FormTest?unapproved=1"),
        "other-origin": form("https://forms.invalid/FormTest"),
        "popup": form(attrs='target="_blank"'),
    }[case]
    seen = target(portal, profile(), html)
    result = portal.trigger(payload=VALUES)
    assert seen == [("GET", QUICKER, None)], (case, result.text[:300])
    assert result.json().get("status") != "POSTED"


def test_changed_mapping_after_approval_request_cannot_navigate(portal):
    p = profile()
    p.amount_field_key = "numberinput"
    seen = target(portal, p, form())
    pending = portal.trigger(payload={**VALUES, "numberinput": "63000"}).json()
    assert pending["status"] == "PENDING_APPROVAL"
    p.entry_path = "/other"
    response = portal.decide(pending["interrupt_id"])
    assert response.status_code == 409 and not seen


def test_discovery_keeps_only_the_exact_self_post_query():
    url = "https://forms.invalid/edit?dept=a&dept=b"
    assert profile(url).write_endpoint_paths == ["/edit?dept=a&dept=b"]
    assert profile(url, "/edit").write_endpoint_paths == ["/edit"]
    assert profile(url, "/other").write_endpoint_paths == ["/other"]


@pytest.mark.parametrize("endpoint", ["/expense/submit", "/expense/void", "/expense/api/submit"])
def test_reserved_financial_paths_do_not_get_a_navigation_exception(portal, endpoint):
    seen = target(portal, profile("https://forms.invalid" + endpoint), form())
    response = portal.trigger(payload=VALUES)
    assert not seen and response.status_code in (409, 422) and not portal.health


# Synthetic, not a copy of the site. Include the browser-supplied entries that
# aren't in the three user inputs. Never persist a real browser or form token.
NATIVE = """
<input type="email" id="emailInput" name="emailInput">
<input type="password" id="passwordInput" name="passwordInput">
<input type="color" id="colorInput" name="colorInput" value="#234567">
<input type="checkbox" id="check1" name="check1">
<input type="radio" id="radio1" name="radioGroup" value="one" checked>
<input type="radio" id="radio2" name="radioGroup" value="two">
<select id="selectInput" name="selectInput"><option selected>Choose</option></select>
<select id="multiSelectInput" name="multiSelectInput" multiple><option>QA</option></select>
<input type="range" id="rangeInput" name="rangeInput">
<input type="date" id="dateInput" name="dateInput">
<input type="file" id="fileInput" name="fileInput">
<input type="file" multiple id="multiFileInput" name="multiFileInput">
<textarea id="textareaInput" name="textareaInput"></textarea>
<input type="hidden" name="hiddenInput" value="fixed-demo">
<input type="text" id="disabledInput" name="disabledInput" disabled>
<input type="text" id="readonlyInput" name="readonlyInput" value="read-only-demo" readonly>
<input type="hidden" name="__RequestVerificationToken" value="synthetic-initial">
"""


async def discover_native(html):
    from packages.openjiuwen_legacy_mcp.profile_generator import _extract_interactive_elements
    from packages.openjiuwen_legacy_mcp.tier1_compiled import managed_playwright_browser

    async with managed_playwright_browser(headless=True) as (_, context, page):
        async def local(route):
            await route.fulfill(content_type="text/html; charset=utf-8", body=html)
        await context.route("**/*", local)
        await page.goto(QUICKER)
        info = await _extract_interactive_elements(page)
    assert "synthetic-initial" not in str(info)
    draft = build_profile_from_dom_info(target_url=QUICKER, dom_info=info)
    draft.amount_field_key = ""
    draft.reconcile_mode = "receipt_text"
    draft.receipt_selector = "#ok"
    return draft


@pytest.mark.parametrize("case", ["intact", "unexpected", "changed", "changed-during-submit", "duplicate", "token-change"])
def test_native_same_url_uses_only_registered_defaults(portal, case):
    import asyncio
    from packages.openjiuwen_legacy_mcp.web_submission import Upload

    config = asyncio.run(discover_native(form(extra=NATIVE)))
    assert "fixed-demo" not in config.model_dump_json()
    html = form(extra=NATIVE.replace("synthetic-initial", "synthetic-current"))
    if case == "changed":
        html = html.replace("fixed-demo", "different")
    if case == "changed-during-submit":
        html = html.replace("<form ", """<form onsubmit="rangeInput.value=90" """)
    if case == "token-change":
        html = html.replace("<form ", """<form onsubmit="this.elements.__RequestVerificationToken.value='changed'" """)
    if case in ("unexpected", "duplicate"):
        name = "unregistered" if case == "unexpected" else "hiddenInput"
        html = html.replace("</form>", f'<input type=hidden name={name} value=fixed-demo></form>')
    seen = target(portal, config, html)
    response = portal.trigger(payload=VALUES)
    assert "synthetic-current" not in response.text
    assert seen[0] == ("GET", QUICKER, None)
    if case == "intact":
        assert response.status_code == 200, response.text[:420]
        assert [event[:2] for event in seen] == [("GET", QUICKER), ("POST", QUICKER)], response.text[:450]
        actual = seen[1][2]
        assert actual["fileInput"] == Upload("", b"")
        assert actual["hiddenInput"] == "fixed-demo" and actual["rangeInput"] == "50"
        assert actual["radioGroup"] == "one" and actual["readonlyInput"] == "read-only-demo"
        assert "disabledInput" not in actual
        assert response.json()["status"] == "POSTED"
    else:
        assert len(seen) == 1 and response.json().get("status") != "POSTED"


@pytest.mark.parametrize("mode", ["fetch", "head", "frame", "second-navigation", "popup"])
def test_once_only_entry_get(portal, mode):
    scripts = {
        "fetch": "await fetch(location.href)",
        "head": "await fetch(location.href,{method:'HEAD'})",
        "frame": "let f=document.createElement('iframe');f.src=location.href;document.body.append(f)",
        "second-navigation": "location.assign(location.href)",
        "popup": "window.open(location.href)",
    }
    html = form().replace('type="submit"', 'type="button"').replace(
        'id="btnSubmit"', 'id="btnSubmit" onclick="probe()"')
    html += f"<script>async function probe(){{try{{{scripts[mode]}}}catch(e){{}}}}</script>"
    seen = target(portal, profile(), html)
    portal.trigger(payload=VALUES)
    assert seen == [("GET", QUICKER, None)]


def test_two_submissions_during_one_click_send_once(portal):
    html = form().replace('type="submit"', 'type="button"') + """
        <script>btnSubmit.onclick = async () => {
          const body = new FormData(testForm);
          await Promise.allSettled([1,2].map(() => fetch(location.href, {method:'POST', body})));
        }</script>"""
    seen = target(portal, profile(), html)
    portal.trigger(payload=VALUES)
    assert [item[0] for item in seen] == ["GET", "POST"]


async def _blocked_popup(page):
    async with page.context.expect_event("requestfailed", predicate=lambda req: req.url.endswith("/secondary"),
                                         timeout=3000):
        await page.evaluate("""() => {
            const f = document.createElement('form');
            Object.assign(f, {target:'_blank', method:'post', action:'/secondary'});
            document.body.append(f);
            f.submit();
        }""")


async def test_popup_conflicts_stay_with_the_action_in_a_shared_context():
    from packages.openjiuwen_legacy_mcp.submission import action_tab
    from packages.openjiuwen_legacy_mcp.tier1_compiled import (
        Tier1CompiledExecutor, _retire_action_page, managed_playwright_browser,
    )

    received = []

    async def serve(route):
        received.append(route.request.method)
        await route.fulfill(content_type="text/html", body="<p>QA</p>")

    async with managed_playwright_browser(headless=True) as (_, context, existing):
        await context.route("**/*", serve)
        entry = "https://forms.invalid/entry"
        await existing.goto(entry)
        action = await context.new_page()
        async with action_tab(action):
            await action.goto(entry)
            await existing.evaluate("fetch('/ordinary', {method:'POST'}).then(r => r.text())")
            async with existing.expect_popup() as other:
                await _blocked_popup(existing)
            assert not Tier1CompiledExecutor.write_blocked(action)
            async with action.expect_popup() as child:
                await action.evaluate("window.open('/read'); true")
            popup = await child.value
            await popup.wait_for_load_state()
            async with popup.expect_popup() as nested:
                await popup.evaluate("window.open('/detail'); true")
            detail = await nested.value
            await detail.wait_for_load_state()
            async with context.expect_event("requestfailed", predicate=lambda req: req.method == "POST"):
                await detail.evaluate("fetch('/secondary', {method:'POST'}).catch(() => {})")
            assert Tier1CompiledExecutor.write_blocked(action)
            await _retire_action_page(action)
        assert action.is_closed() and popup.is_closed() and detail.is_closed()
        assert not (await other.value).is_closed()
        successor = await context.new_page()
        async with action_tab(successor):
            async with existing.expect_popup() as unrelated:
                await _blocked_popup(existing)
            await _retire_action_page(successor)
        assert not Tier1CompiledExecutor.write_blocked(successor)
        assert not existing.is_closed() and not (await unrelated.value).is_closed()
        assert received == ["GET", "GET", "POST", "GET", "GET"]


@pytest.mark.parametrize("phase", ["receipt", "closing", "receipt_popup", "closing_popup", "rejected"])
def test_late_blocked_write_overrides_receipt_until_page_closes(portal, monkeypatch, phase):
    """Release a delayed write after Tier 1 returns, without relying on a timer."""
    from contextlib import asynccontextmanager

    from packages.openjiuwen_legacy_mcp import ui_profile_adapter as ui

    config = profile("https://forms.invalid/entry")
    config.rejection_selector = "#bad"
    seen = target(portal, config, form())
    session, read_text = ui.BrowserSessionManager, ui.visible_text
    events = []

    async def late_write(page):
        if phase.endswith("_popup"):
            await _blocked_popup(page)
        else:
            async with page.expect_event("requestfailed", predicate=lambda req: req.method == "PATCH"):
                await page.evaluate("fetch(location.href, {method:'PATCH'}).catch(() => {})")
        events.append("blocked")

    async def read_receipt(page, selector):
        if phase == "rejected" and selector == "#bad":
            await page.evaluate("document.body.insertAdjacentHTML('beforeend','<b id=bad>Rejected</b>')")
            events.append("rejected")
            await late_write(page)
        text = await read_text(page, selector)
        if selector == "#ok" and text == "Saved QA":
            events.append("receipt")
            if phase.startswith("receipt"):
                await late_write(page)
        return text

    @asynccontextmanager
    async def browser(**kwargs):
        async with session(**kwargs) as page:
            if phase == "closing_popup":
                await page.context.new_page()  # Keep another tab open through teardown.
            page.on("close", lambda _: events.append("closed"))
            yield page
            events.append("closing")
            if phase.startswith("closing"):
                await late_write(page)

    monkeypatch.setattr(ui, "visible_text", read_receipt)
    monkeypatch.setattr(ui, "BrowserSessionManager", browser)
    response = portal.trigger(payload=VALUES)
    result = response.json()
    assert [item[0] for item in seen] == ["GET", "POST"]
    assert response.status_code == 200, response.text[:450]
    if phase.startswith("closing"):
        assert events == ["receipt", "closing", "blocked", "closed"]
    else:
        assert events == [phase.split("_")[0], "blocked", "closing", "closed"]
    assert result["status"] == "REVIEW_REQUIRED"
    assert result["business_state"] == "REVIEW_REQUIRED"
    assert result["evidence_level"] == ("NONE" if phase == "rejected" else "RECEIPT_ONLY")
    assert result["audit_status"] == "SEALED"
    checks = result["reconcile_checks"]
    assert checks["submitted"] and checks["response_status"] == 200
    assert checks["receipt_visible"] is (phase != "rejected")
    assert checks["rejected"] is (phase == "rejected")
    assert checks["observation_failed"] is True
    assert checks["submission_verified"] is False
    assert "勿重复提交" in result["reason"]
    assert result["reconciliation_rate"] is None
    assert portal.trigger(payload=VALUES).status_code == 409
    assert [item[0] for item in seen] == ["GET", "POST"]


async def test_login_cannot_share_a_write_path_with_another_query():
    from packages.openjiuwen_legacy_mcp.ui_profile_adapter import login_profile_page
    p = profile("https://forms.invalid/edit?dept=1")
    p.login_path = "/edit"
    class LoginPage:
        async def goto(self, *args, **kwargs):
            pytest.fail("Ambiguous login attempted navigation")
    with pytest.raises(PermissionError):
        await login_profile_page(LoginPage(), p, p.base_url, None, object())


@pytest.mark.parametrize("name", ["amount", "ToTalAmount", "payment_amount", "金额", "vendor", "tax_id", "IdempotencyKey", "account_id"])
def test_defaults_cannot_supply_protected_business_fields(name):
    from packages.openjiuwen_legacy_mcp.web_submission import FormSubmission
    from hashlib import sha256

    p = profile()
    p.native_post_defaults = {name: "hidden:" + sha256(b"99000").hexdigest()}
    with pytest.raises(PermissionError):
        FormSubmission.create(p, p.base_url, VALUES, {})


def test_cannot_implicitly_supply_the_configured_amount():
    from packages.openjiuwen_legacy_mcp.web_submission import FormSubmission
    from hashlib import sha256

    p = profile()
    p.amount_field_key = "numberinput"
    p.native_post_defaults = {"numberInput": "range:" + sha256(b"99000").hexdigest()}
    with pytest.raises(PermissionError):
        FormSubmission.create(p, p.base_url, {"textinput": "test"}, {})


def test_no_implicit_profile_expansion():
    from packages.openjiuwen_legacy_mcp.web_submission import FormSubmission
    p = profile()
    assert "native_post_defaults" not in p.model_dump()
    assert not FormSubmission.create(p, p.base_url, VALUES, {}).defaults


def test_distinct_query_action_cannot_turn_into_self_post():
    p = profile("https://forms.invalid/edit?team=a", "?")
    assert p.write_endpoint_paths == ["/edit"]
    assert not p.native_post_defaults


def test_unapproved_default_changes_block_approval(portal):
    import asyncio
    p = asyncio.run(discover_native(form(extra=NATIVE)))
    p.amount_field_key = "numberinput"
    seen = target(portal, p, form(extra=NATIVE))
    pending = portal.trigger(payload={**VALUES, "numberinput": "63000"}).json()
    assert pending["status"] == "PENDING_APPROVAL" and not seen
    p.native_post_defaults.pop("hiddenInput")
    assert portal.decide(pending["interrupt_id"]).status_code == 409
    assert not seen


def test_standard_urlencoding_empty_file(portal):
    import asyncio
    html = form(extra=NATIVE, encoding="application/x-www-form-urlencoded")
    p = asyncio.run(discover_native(html))
    seen = target(portal, p, html)
    result = portal.trigger(payload=VALUES)
    assert result.json()["status"] == "POSTED"
    assert len(seen) == 2 and seen[-1][2]["fileInput"] == ""


@pytest.mark.parametrize("code", [307, 308, 303])
def test_redirect_cannot_resend_the_body(site, monkeypatch, code):
    """Use a loopback receiver. Browser routing alone does not see every redirect hop."""
    from contextlib import asynccontextmanager
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from apps.ops_console.backend import execution_service as svc
    from packages.openjiuwen_legacy_mcp import ui_profile_adapter as ui
    from packages.openjiuwen_legacy_mcp.tier1_compiled import managed_playwright_browser

    received = []

    class LocalForm(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_GET(self):
            if self.path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            received.append((self.command, self.path))
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(form().encode() if self.path == "/entry" else b'<p id="ok">Accepted</p>')

        def do_POST(self):
            received.append((self.command, self.path))
            self.rfile.read(int(self.headers["Content-Length"]))
            if self.path == "/entry":
                self.send_response(code)
                self.send_header("Location", "/receipt")
            else:
                self.send_response(200)
            self.end_headers()

    @asynccontextmanager
    async def browser(**kw):
        async with managed_playwright_browser(headless=True) as (_, _, page):
            yield page

    monkeypatch.setattr(ui, "BrowserSessionManager", browser)
    monkeypatch.setattr(svc, "execute_profile_order_with_twin", ui.execute_profile_order_with_twin)
    with ThreadingHTTPServer(("127.0.0.1", 0), LocalForm) as http:
        Thread(target=http.serve_forever, daemon=True).start()
        try:
            site.profile = profile(f"http://127.0.0.1:{http.server_port}/entry")
            result = site.trigger(payload=VALUES)
        finally:
            http.shutdown()
    assert received[:2] == [("GET", "/entry"), ("POST", "/entry")]
    if code == 303:
        assert received[2:] == [("GET", "/receipt")]
        assert result.json()["status"] == "POSTED"
    else:
        assert not received[2:]
        assert result.json().get("status") != "POSTED"
