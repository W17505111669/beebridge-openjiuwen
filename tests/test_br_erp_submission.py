"""Wire-level checks for the ERP and treasury create actions, using isolated Chromium pages."""
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlsplit

import pytest

from packages.openjiuwen_legacy_mcp.tier1_compiled import managed_playwright_browser
from test_br_erp import execute_compiled, operation
from test_compensation_proof import ENTRIES, ERP, FIN, ORDER, books as books, row, swarm, wf, workflow


CARD = "/societe/card.php"
ENTRY = CARD + "?leftmenu=thirdparties&action=create"
FORM = """<form name="formsoc" method="post" action="/societe/card.php">
  <input type="hidden" name="action" value="add">
  <input type="text" name="name" id="name">
  <input type="text" name="name_alias" id="name_alias_input">
  <input type="text" name="idprof1" id="idprof1">
  <input type="text" name="capital" id="capital">
  <input type="submit" class="button-save" name="save" value="Create third party">
</form>"""


def form(mode):
    if mode in ("capital", "name", "name_alias", "idprof1"):
        return FORM.replace("<form ", f"""<form onsubmit="this.elements.{mode}.value='83000'" """)
    if mode in ("draft", "create", "query"):
        return FORM.replace(CARD, CARD + "?action=add" if mode == "query" else "/" + mode)
    if mode == "action":
        return FORM.replace('value="add"', 'value="update"')
    if mode == "duplicate":
        return FORM.replace("</form>", '<input type="hidden" name="capital" value="83000"></form>')
    if mode == "popup":
        return FORM.replace("<form ", '<form target="_blank" ').replace(CARD, "/draft")
    if mode == "get":
        return FORM.replace('method="post"', 'method="get"')
    return FORM


@pytest.fixture
def erp_browser(books, monkeypatch):
    @asynccontextmanager
    async def browser(**kwargs):
        target = kwargs["dolibarr_login"]["base_url"]
        mode = books.mode if target == books.changed_target else "same"
        rid = 7 if target == ERP else 9
        receipt = f"{CARD}?socid={rid}"

        async def serve(route):
            req = route.request
            if req.method == "GET" and req.url == target + ENTRY:
                return await route.fulfill(content_type="text/html", body=form(mode))
            if not (req.method == "GET" and req.url == target + receipt):
                data = parse_qs(req.post_data or urlsplit(req.url).query, keep_blank_values=True)
                state = operation(books, target)["state"]
                books.attempts.append((target, req.url, req.method, data, state))
                if mode == "redirect" and req.url == target + CARD:
                    return await route.fulfill(status=307, headers={"Location": target + "/draft"})
                if mode in {"same", "redirect_ok"}:
                    books.rows[target].append(row(target, **books.order))
                if mode == "redirect_ok":
                    return await route.fulfill(status=303, headers={"Location": target + receipt})
            await route.fulfill(content_type="text/html", body=f"""
                <script>history.replaceState(null,'','{receipt}')</script><div id="id-right">Saved</div>""")

        async with managed_playwright_browser(headless=True) as (_, context, page):
            await context.route("**/*", serve)
            context.on("request", lambda req: books.redirects.append(req.url)
                       if req.redirected_from and req.method == "POST" else None)
            yield page
            if mode not in {"same", "redirect_ok"}:
                # A second writer is never evidence that this action reached the intended record.
                books.rows[target].append(row(target, **books.order))

    async def no_model(*args, **kwargs):
        pytest.fail("A rejected submission must not enter automatic repair")

    books.redirects = []
    for module in (wf, swarm):
        monkeypatch.setattr(module, "BrowserSessionManager", browser)
    monkeypatch.setattr(wf.Tier1CompiledExecutor, "execute", execute_compiled)
    monkeypatch.setattr(wf.ShadowTwinSandbox, "run_offline_healing", no_model)
    return books


@pytest.mark.parametrize("entry, target, mode", [
    (ENTRIES[0], ERP, "same"), (ENTRIES[1], FIN, "same"),
    (ENTRIES[0], ERP, "capital"), (ENTRIES[1], ERP, "capital"),
    (ENTRIES[0], ERP, "draft"), (ENTRIES[1], ERP, "draft"),
    (ENTRIES[1], FIN, "capital"), (ENTRIES[0], FIN, "draft"),
    (ENTRIES[0], ERP, "get"), (ENTRIES[0], ERP, "create"), (ENTRIES[0], ERP, "action"),
    (ENTRIES[0], ERP, "duplicate"), (ENTRIES[0], ERP, "query"), (ENTRIES[0], ERP, "popup"),
    (ENTRIES[0], ERP, "name"), (ENTRIES[0], ERP, "name_alias"), (ENTRIES[0], ERP, "idprof1"),
    (ENTRIES[0], ERP, "redirect"), (ENTRIES[0], ERP, "redirect_ok"),
])
async def test_erp_form(erp_browser, entry, target, mode):
    b = erp_browser
    b.changed_target, b.mode = target, mode
    b.order = dict(ORDER, amount=63000.0)
    app = workflow(b, entry)
    pending = await app.execute_order(b.order, capture_screenshots=False)
    assert pending["status"] == "PENDING_APPROVAL" and not b.attempts
    iid = pending["interrupt_id"]
    await app.checkpointer.aresume_from_interrupt(iid, "APPROVE", "offline")
    result = await app.execute_order(b.order, approved_interrupt_id=iid, capture_screenshots=False)
    valid = mode in {"same", "redirect_ok"}
    expected = [ERP, FIN] if valid else ([ERP] if target == FIN or mode == "redirect" else [])
    data = {"name_alias": ["SIM-A"], "name": ["Vendor-A"], "idprof1": ["T01"], "capital": ["63000.0"],
            "action": ["add"], "save": ["Create third party"]}
    assert b.attempts == [(book, book + CARD, "POST", data, "SENDING") for book in expected]
    assert not b.redirects and not b.voids
    if valid:
        assert result["status"] == "POSTED" and result["business_state"] == "VERIFIED"
        assert all(operation(b, t)["state"] == "VERIFIED" for t in [ERP, FIN])
    else:
        assert result["status"] not in {"POSTED", "RECONCILED"} and result["business_state"] != "VERIFIED"
        assert operation(b, target)["state"] != "VERIFIED"
    again = await workflow(b, entry).execute_order(b.order, capture_screenshots=False)
    assert (again["status"] == "POSTED") == valid
    assert len(b.attempts) == len(expected) and not b.voids


@pytest.mark.parametrize("entry", ENTRIES)
async def test_request_mutating_interceptor_cannot_rewrite_an_approved_submission(books, entry):
    app = workflow(books, entry)
    out = await app.execute_order(ORDER, chaos_faults=[wf.FaultId.F12])
    assert out["status"] == "REVIEW_REQUIRED" and not books.attempts and not books.voids
    assert operation(books, ERP)["state"] == "HOLD" and not operation(books, FIN)
