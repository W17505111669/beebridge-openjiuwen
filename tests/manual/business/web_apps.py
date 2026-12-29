"""Two frozen, offline browser targets for the BeeBridge manual business trial.

The browser context has no network. Only exact GETs for verified files are
fulfilled from memory. All entry and ledger checks use the original UI.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import socket
import threading
import zipfile
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from playwright.sync_api import sync_playwright


_CODE = Path(__file__).resolve().parents[3]
_COPY = _CODE.name == "src" and _CODE.parents[1].name == "qa" and _CODE.parents[2].name == "Business-Checks"
_REPO = _CODE.parents[3] / "BeeBridge-Dev" if _COPY else _CODE
_CHECKS = _REPO.parent / "Business-Checks"
# Pinned after comparing every original file with its upstream Git tree blob.
_APPS = {
    "stock": (
        "Stock Journal", "Stock-Journal", "09a9de839b8c1c8b04d4ea8933cf9f63946a1e1c",
        "7d610c7831d3bb73e2828348af8f61a8a8e61788d2b7f3bbdbb002fc67c8ca74",
        {"reference": "BB-STOCK-001", "item": "Sample bolts", "quantity": "20"},
    ),
    "pos": (
        "SCBCarnivalPPPOS", "SCBCarnivalPPPOS", "956d95e0524464ae1e4c135ac71f59e40a27282d",
        "823e24b7c723a91a27031071c61478fcb776cc0d3e5f54c2ac7523fca76804e2",
        {"reference": "BB-POS-001", "clams": "2", "crab_cake": "1", "cash": "20.00"},
    ),
}
_TYPES = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".css": "text/css", ".png": "image/png", ".ico": "image/x-icon",
    ".woff2": "font/woff2", ".woff": "font/woff",
}
_CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self'; font-src 'self'; connect-src 'none'; worker-src 'none'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
_PRODUCTS = (("clams", "Clams (6)", 350), ("crab_cake", "Crab Cake", 600))
_DRIVER = threading.local()


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _assets(tag, source):
    _, name, commit, digest, _ = _APPS[tag]
    archive = Path(source) / (name + ".zip")
    _check(archive.stat().st_size < 16_000_000, "Unexpected upstream archive size")
    raw = archive.read_bytes()
    _check(hashlib.sha256(raw).hexdigest() == digest, "Upstream archive checksum mismatch")
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        _check(bundle.comment == commit.encode(), "Unexpected upstream revision")
        files = {}
        for filename in bundle.namelist():
            path = filename.removeprefix(name + "-HEAD/")
            allowed = path == "index.html" or path.startswith(("js/", "css/"))
            if tag == "pos":
                allowed |= path in ("inventory.html", "history.html", "products_pp.js")
                allowed |= path.startswith(("fonts/", "imgs/", "ico/")) and not path.endswith(".html")
            elif path == "sw.js":
                # The index includes this same local file as a plain script.
                allowed = True
            if allowed and Path(path).suffix in _TYPES:
                files[path] = bundle.read(filename)
    return files


def _isolated_paths(tag, root, source):
    source, root = Path(source).absolute(), Path(root).absolute()
    _check(_REPO.name == "BeeBridge-Dev" and source == _CHECKS / "stock-src"
           and source.resolve() == source and root.resolve() == root, "Unexpected offline trial paths")
    group = root.parent
    if _COPY:
        allowed = group == _CODE.parent
    else:
        allowed = group.parent == _CHECKS / "qa" or (group.parent == source and group.name.startswith("test-"))
    _check(allowed and root.name == tag and re.fullmatch(r"[a-zA-Z0-9_-]{1,96}", group.name)
           and group.name.casefold() != "hold", "Not an isolated trial path")
    return root, source


def _dollars(cents):
    return f"{cents // 100}.{cents % 100:02d}"


def _validate(tag, values):
    _check(type(values) is dict and values.keys() == _APPS[tag][4].keys(), "Unexpected fields")
    _check(all(type(x) is str for x in values.values()), "Expected text fields")
    _check(re.fullmatch(r"BB-" + tag.upper() + r"-[A-Z0-9]{1,16}", values["reference"]), "Invalid trial reference")
    if tag == "stock":
        _check(re.fullmatch(r"[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9_ \u4e00-\u9fff-]{0,39}", values["item"])
               and values["item"] == values["item"].strip(), "Invalid stock item")
        _check(re.fullmatch(r"[1-9][0-9]{0,3}", values["quantity"]), "Invalid inbound quantity")
        return 0
    _check(all(re.fullmatch(r"[1-9]", values[key]) for key, _, _ in _PRODUCTS), "Invalid menu quantity")
    _check(re.fullmatch(r"[1-9][0-9]?\.[0-9]{2}", values["cash"]), "Invalid simulated cash")
    total = sum(int(values[key]) * price for key, _, price in _PRODUCTS)
    _check(Decimal(values["cash"]) * 100 >= total, "Simulated tender is insufficient")
    return total


def _parse_receipt(text):
    # Read only the rendered receipt. Do not retain the local terminal fingerprint.
    lines = text.splitlines()
    _check(len(lines) == 8 and lines[2] == "" and lines[6].startswith("Term. ID: "), "Unexpected POS receipt")
    values = {}
    for line, (key, name, price) in zip(lines[:2], _PRODUCTS, strict=True):
        match = re.fullmatch(re.escape(f"{name} @ ${_dollars(price)} x") + r"([1-9])", line)
        _check(match, "Wrong receipt product or price")
        values[key] = match[1]
    total = re.fullmatch(r"TOTAL: (\d+\.\d\d)", lines[3])
    tendered = re.fullmatch(r"TENDERED:(\d{1,2}(?:\.\d{1,2})?)", lines[4])
    number = re.fullmatch(r"Recpt ID: ([1-9]\d+)", lines[7])
    _check(total and tendered and number and lines[5].startswith("ON:"), "Incomplete POS receipt")
    values["cash"] = f"{Decimal(tendered[1]):.2f}"
    _check(total[1] == _dollars(sum(int(values[k]) * p for k, _, p in _PRODUCTS)), "Inconsistent receipt total")
    _check(Decimal(values["cash"]) >= Decimal(total[1]), "Insufficient recorded tender")
    return {"id": number[1], "values": values}


class _Target:
    def __init__(self, tag, root, source):
        _check(tag in _APPS, "Unsupported application")
        self.tag = tag
        self.title, _, self._commit, self.version, sample = _APPS[tag]
        self.sample = dict(sample)
        self._root, source = _isolated_paths(tag, root, source)
        self._files = _assets(tag, source)
        self._root.mkdir(parents=True, exist_ok=True)
        _check(not any(self._root.iterdir()), "Trial root must be empty")
        self._profile = self._root / "chromium"
        self._profile.mkdir()
        self._port = socket.socket()
        self._port.bind(("127.0.0.1", 0))  # Reserve only. There is no server accepting connections.
        self._origin = f"http://127.0.0.1:{self._port.getsockname()[1]}/"
        profile_id = hashlib.sha256(str(self._profile).encode()).hexdigest()
        self.instance = self._origin + profile_id
        self._browser = None
        self._generation = 0
        self._closed = False
        self._attempted = False
        self._submitted = False
        self._bad = False
        self._sequence = 0
        self._driver = None
        try:
            if not getattr(_DRIVER, "count", 0):
                _DRIVER.driver = sync_playwright().start()
                _DRIVER.count = 0
            _DRIVER.count += 1
            self._driver = _DRIVER.driver
            self._launch()
        except BaseException:
            self.close()
            raise

    def _log(self, event, **data):
        with (self._root / "web-events.jsonl").open("a", encoding="utf8") as stream:
            print(json.dumps(dict(event=event, launch=self._generation, **data), ensure_ascii=False), file=stream)

    def _route(self, route):
        request = route.request
        path = request.url.removeprefix(self._origin)
        if request.method != "GET" or not request.url.startswith(self._origin) or path not in self._files:
            if request.method != "GET" or not request.url.startswith(self._origin):
                self._bad = True
            self._log("blocked", method=request.method)
            route.abort("blockedbyclient")
            return
        self._log("local", method="GET", asset=path)
        route.fulfill(body=self._files[path], content_type=_TYPES[Path(path).suffix],
                      headers={"Content-Security-Policy": _CSP, "Cache-Control": "no-store",
                               "X-Content-Type-Options": "nosniff"})

    def _launch(self):
        binaries = list((_REPO / ".venv/ms-playwright").glob("chromium_headless_shell-*/**/chrome-headless-shell.exe"))
        _check(len(binaries) == 1 and self._profile.resolve() == self._profile, "Unexpected browser or profile")
        self._browser = self._driver.chromium.launch_persistent_context(
            self._profile, headless=True, executable_path=binaries[0], chromium_sandbox=True,
            service_workers="block", accept_downloads=False, offline=True, locale="en-US",
            viewport={"width": 1440, "height": 1000},
            args=["--disable-background-networking", "--disable-component-update", "--disable-sync",
                  "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND"],
        )
        self._generation += 1
        self._browser.set_default_timeout(5000)
        self._browser.route("**/*", self._route)
        self._log("launch", instance=self.instance, version=self.version, commit=self._commit, offline=True)
        _check(len(self._browser.pages) == 1, "Unexpected initial pages")
        self._page = self._browser.pages[0]
        self._page.goto(self._origin + "index.html")
        self.observe()

    def _identity(self, page, path="index.html"):
        _check(not self._bad and not self._closed and page.context is self._browser
               and not page.is_closed() and page.url == self._origin + path, "Untrusted target page")
        expected = "Stock Journal: An Inventory" if self.tag == "stock" else "Pete and Larry's Place"
        _check(page.title() == expected, "Unexpected application title")

    def _shot(self, page, name):
        self._sequence += 1
        page.screenshot(path=self._root / f"{self._sequence:03d}-{name}.png")

    def validate(self, values):
        return _validate(self.tag, values)

    def key(self, values):
        self.validate(values)
        return values["reference"]

    def matches(self, record, values):
        self.validate(values)
        expected = dict(values)
        if self.tag == "pos":
            expected.pop("reference")
            if record.get("id") != "1002":
                return False
        else:
            try:
                datetime.strptime(record.get("id"), "%m/%d/%Y, %I:%M:%S %p")
            except (TypeError, ValueError):
                return False
        return record.get("values") == expected

    def _entry(self):
        self._identity(self._page)
        _check(self._browser.pages == [self._page], "Unexpected browser page")

    def observe(self):
        self._entry()
        page = self._page
        if self.tag == "stock":
            _check(page.locator("#add-entry:visible:enabled").count() == 1
                   and page.locator("[role=dialog]:visible, .overlay:visible").count() == 0
                   and page.locator(".whole-inventory:visible:enabled").count() == 1, "Stock form not idle")
            _check(self._stock_fields() == [""] * 4, "Unexpected stock draft")
            controls = ["Add stock entry", "Whole Inventory"]
        else:
            _check(page.locator("#btn_Save:visible:enabled").count() == 1, "Missing register controls")
            self._cart([0, 0], "")
            controls = ["Clams (6)", "Crab Cake", "Save"]
        return dict(instance=self.instance, version=self.version, page="index.html", controls=controls, empty=True)

    def _stock_fields(self):
        return [self._page.locator("#stock-" + suffix).input_value() for suffix in ("item", "reference", "in", "out")]

    def _cart(self, quantities, digits):
        page = self._page
        _check(page.locator(".modal:visible").count() == 0, "Unexpected register modal")
        expected = []
        total = 0
        for i, (_, name, cents) in enumerate(_PRODUCTS):
            product = page.locator(f"#tab_all #div_{i + 1}")
            _check(product.is_visible() and product.get_attribute("data-name") == name
                   and product.get_attribute("data-price") == _dollars(cents), "Unexpected menu")
            if quantities[i]:
                expected.append(f"{quantities[i]}x {name} (${_dollars(cents)})")
                total += cents * quantities[i]
        cart = page.locator("#purchasedItems .itemholder").all_inner_texts()
        _check([" ".join(item.split()) for item in cart] == expected, "Register items changed")
        amounts = [page.locator("#btn_" + key).inner_text() for key in ("total", "tendered", "change")]
        expected = ["Total: $" + (_dollars(total) if total else ""), "Tendered: $", "Change: $"]
        if digits:
            expected[1] += _dollars(int(digits))
            change = int(digits) - total
            expected[2] += ("-" if change < 0 else "") + _dollars(abs(change))
        _check(amounts == expected, "Register total, tender or change mismatch")
        return amounts

    @contextmanager
    def _view(self, path):
        page = self._browser.new_page()
        try:
            page.goto(self._origin + path)
            self._identity(page, path)
            yield page
            self._identity(page, path)
        finally:
            page.close()

    def _stock_rows(self):
        with self._view("index.html") as page:
            page.locator(".whole-inventory").click()
            page.locator("tbody tr, #display-balance:text-is('No entry in Journal')").first.wait_for()
            rows = []
            for row in page.locator("tbody tr").all():
                date, item, reference, quantity, outbound = row.locator("td").all_inner_texts()
                datetime.strptime(date, "%m/%d/%Y, %I:%M:%S %p")
                values = dict(reference=reference, item=item, quantity=quantity)
                self.validate(values)
                _check(not outbound, "Unexpected outbound stock")
                rows.append(dict(id=date, values=values))
            if rows:
                # A fresh trial contains exactly one business reference.
                _check(len(rows) == 1, "Unexpected additional stock movement")
                page.locator("#stock-ref-balance").fill(rows[0]["values"]["reference"])
                page.locator(".get-balance").click()
                page.locator("#display-balance:not(:empty)").wait_for()
                _check(page.locator("#display-balance").inner_text() == rows[0]["values"]["quantity"],
                       "Stock balance does not agree with stock journal")
                self._shot(page, "stock-ledger")
            return rows

    def _pos_rows(self):
        with self._view("inventory.html") as page:
            page.locator("#tbl_wrapper").wait_for()
            cells = [tr.locator("td").all_inner_texts() for tr in page.locator("#tbl_body tr").all()]
            self._shot(page, "sales-summary")
        with self._view("history.html") as page:
            buttons = page.locator("#divrecptlist .widebtn")
            if cells == [["No data available in table"]]:
                _check(page.locator("#divrecptlist").count() == 1 and not buttons.count(), "Empty sales mismatch")
                return []
            _check(buttons.count() == 1, "Expected one receipt for this isolated trial")
            self._shot(page, "receipt-list")
            buttons.click()
            record = _parse_receipt(page.locator("#rightside pre").inner_text())
            _check(record["id"] == "1002", "Unexpected initial receipt number")
            expected = [[name, record["values"][key], "$" + _dollars(price)] for key, name, price in _PRODUCTS]
            _check(sorted(cells) == sorted(expected), "Summary differs from receipt")
            return [record]

    def records(self):
        self._entry()
        rows = self._stock_rows() if self.tag == "stock" else self._pos_rows()
        self._entry()
        self._log("ledger", records=rows)
        return rows

    def enter(self, values, effect, ticket):
        self.validate(values)
        self.observe()
        _check(not self._attempted and not self.records(), "Nonempty or previously attempted trial")
        self._attempted = True
        plan = dict(values)
        self._log("attempt", ticket_digest=hashlib.sha256(str(ticket).encode()).hexdigest())
        self._shot(self._page, "before-entry")

        def step(action, verify, operator, save=False):
            called = False

            def perform():
                nonlocal called
                _check(not called and not self._submitted, "Repeated operator action")
                called = True
                self._entry()
                _check(values == plan, "Business document changed")
                verify()
                if save:
                    self._shot(self._page, "before-save")
                    self._entry()
                    _check(values == plan, "Business document changed")
                    verify()
                    self._submitted = True
                operator()
                self._log("operator", action=action, save=save)
            effect(action, perform, save=save)
            _check(called, "Operator action was not dispatched")

        if self.tag == "stock":
            self._stock_enter(plan, step)
        else:
            self._pos_enter(plan, step)

    def _stock_enter(self, plan, step):
        page = self._page
        fields = ["", "", "", ""]

        def verify():
            _check(page.locator(".add-modal:visible .A2I:enabled").count() == 1 and self._stock_fields() == fields,
                   "Wrong inbound stock form or changed fields")

        step("Open inbound stock form", self.observe, page.locator("#add-entry").click)
        for i, (key, selector) in enumerate((("item", "#stock-item"), ("reference", "#stock-reference"),
                                             ("quantity", "#stock-in"))):
            step("Fill " + key, verify, lambda: page.locator(selector).fill(plan[key]))
            fields[i] = plan[key]
        step("Add to Inventory", verify, page.locator(".A2I").click, save=True)
        # The original app commits its journal and balance asynchronously.
        # An immediate browser shutdown can discard the pending transactions.
        # Confirm both through a fresh view before attempting the cold restart.
        visible=self.records()
        _check(len(visible)==1 and self.matches(visible[0],plan), "Incomplete inbound stock write")

    def _pos_enter(self, plan, step):
        page = self._page
        quantities = [0, 0]
        digits = ""

        def verify():
            return self._cart(quantities, digits)

        for i, (key, name, _) in enumerate(_PRODUCTS):
            for _ in range(int(plan[key])):
                step("Select " + name, verify, page.locator(f"#tab_all #div_{i + 1}").click)
                quantities[i] += 1
        for digit in plan["cash"].replace(".", ""):
            step("Cash keypad " + digit, verify, page.locator(".num-pad").get_by_text(digit, exact=True).click)
            digits += digit

        def save():
            self._log("register", amounts=verify())
            alerts = []

            def acknowledge(dialog):
                alerts.append((dialog.type, dialog.message))
                dialog.dismiss()

            page.on("dialog", acknowledge)
            try:
                page.locator("#btn_Save").click()
            finally:
                page.remove_listener("dialog", acknowledge)
            _check(alerts == [("alert", "Saved Receipt!")], "Missing or unexpected register alert")
            self._log("alert", message="Saved Receipt!")

        step("Save receipt", verify, save, save=True)

    def restart(self):
        self._entry()
        old = self._page
        self._browser.close()
        _check(old.is_closed(), "Browser did not close")
        self._launch()
        _check(self._page is not old, "Browser was not relaunched")

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            if self._browser is not None:
                self._browser.close()
        finally:
            self._port.close()
            if self._driver is not None:
                _DRIVER.count -= 1
                if not _DRIVER.count:
                    self._driver.stop()


def make_web(tag: str, root: Path, source: Path):
    return _Target(tag, root, source)


def witness(target):
    """Separate post-run QA only. Read Chromium's persisted stores without executing page scripts."""
    target._entry()
    _check(target._generation >= 2 and target._submitted, "QA requires a completed browser restart")
    session = target._browser.new_cdp_session(target._page)
    origin = target._origin.rstrip("/")
    try:
        if target.tag == "stock":
            session.send("IndexedDB.enable")

            def single(store):
                data = session.send("IndexedDB.requestData", {
                    "securityOrigin": origin, "databaseName": "stock-tracker",
                    "objectStoreName": store, "skipCount": 0, "pageSize": 2,
                })
                _check(not data["hasMore"] and len(data["objectStoreDataEntries"]) == 1, "Unexpected stock count")
                return data["objectStoreDataEntries"][0]

            stock = single("stocks")
            balance = single("stock-balance")
            props = session.send("Runtime.getProperties", {
                "objectId": stock["value"]["objectId"], "ownProperties": True,
            })
            entry = {item["name"]: item["value"]["value"] for item in props["result"] if item["enumerable"]}
            _check(entry["date"] == stock["key"]["value"] and entry["ref"] == balance["key"]["value"]
                   and entry["out"] == "" and int(entry["in"]) == balance["value"]["value"],
                   "Inconsistent persisted stock")
            evidence = dict(store="IndexedDB", count=1, entry=entry, balance=balance["value"]["value"])
        else:
            session.send("DOMStorage.enable")
            pairs = session.send("DOMStorage.getDOMStorageItems", {
                "storageId": {"securityOrigin": origin, "isLocalStorage": True},
            })
            storage = dict(pairs["entries"])
            receipts = json.loads(storage["recptArr"])
            _check(storage["recptCount"] == "1002" and len(receipts) == 1 and receipts[0], "Unexpected POS count")
            with target._view("history.html") as page:
                button = page.locator("#divrecptlist .widebtn")
                button.wait_for()
                _check(button.count() == 1, "Ambiguous receipt")
                button.click()
                receipt = page.locator("#rightside pre").inner_text()
                _check(_parse_receipt(receipt)["id"] == storage["recptCount"], "Unexpected ticket")
                lines = receipt.splitlines()
                lines[6] = "Term. ID: [redacted]"
            evidence = dict(store="localStorage", count=1, receipt=storage["recptCount"],
                            receipt_lines=lines,
                            receipt_sha256=hashlib.sha256(receipts[0].encode()).hexdigest())
        with (target._root / "witness.json").open("x", encoding="utf8") as stream:
            json.dump(evidence, stream, ensure_ascii=False, indent=2)
        return evidence
    finally:
        session.detach()
