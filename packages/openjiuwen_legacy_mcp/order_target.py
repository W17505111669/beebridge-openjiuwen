"""Playwright binding for the isolated sales-order pilot."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
import re
from threading import get_ident
import time
from typing import Callable
from urllib.parse import parse_qsl, urlencode

from playwright.sync_api import Error, sync_playwright

from .order_evidence import EvidenceRows, judge

_ORIGIN = "https://sales-orders.invalid"
_SAVE = "/orders/save"


def preflight(expected: dict, rows: list[dict], *, complete: bool) -> str:
    if complete is not True or set(expected) != {"idempotency_key", "customer_id", "order_date", "amount_minor"}:
        return "HOLD"
    for field in ("idempotency_key", "customer_id"):
        text = expected[field]
        if not isinstance(text, str) or not text or text != text.strip() or text.startswith("="):
            return "HOLD"
    try:
        if date.fromisoformat(expected["order_date"]).isoformat() != expected["order_date"]:
            return "HOLD"
    except (TypeError, ValueError):
        return "HOLD"
    minor = expected["amount_minor"]
    if type(minor) is not int or not 1 <= minor <= 100_000_000_000:
        return "HOLD"
    if not rows:
        return "REQUEST_CREATE"
    return "EXISTING" if judge(expected, rows, complete=True) == "VERIFIED" else "HOLD"


def _require(ok):
    if not ok:
        raise PermissionError("Unrecognized sales-order page or action")


def _amount(text: str) -> int:
    _require(re.fullmatch(r"(?:[0-9]{1,3}(?:,[0-9]{3})*|[0-9]+)\.[0-9]{2}", text))
    return int(text.replace(",", "").replace(".", ""))


# Read each page atomically, including visible text and controls under the pointer.
# A duplicate, hidden or overlaid control cannot be selected by accident.
_READ = """() => {
    function one(selector) {
        const nodes = document.querySelectorAll(selector);
        if (nodes.length !== 1) throw Error("ambiguous field");
        const n = nodes[0];
        // The complete, unpaginated register may extend far below the viewport.
        const r = (selector === '#register' ? n.tHead : n).getBoundingClientRect();
        const hit = document.elementFromPoint(r.x+r.width/2, r.y+r.height/2);
        if (!n.contains(hit) || !n.checkVisibility({opacityProperty:true, visibilityProperty:true}))
            throw Error("obscured field");
        return n;
    }
    const account = one('#account').textContent;
    const view = document.body.dataset.view;
    const session = {account, view, window:document.body.dataset.window};
    const field = k => one('#' + k).textContent;
    const receipt = () => document.querySelector('#receipt') ? {...one('#receipt').dataset} : null;
    if (view === 'register') {
        const list = one('#register');
        return {...session, scope:list.dataset.scope, complete:list.dataset.complete,
            count:list.dataset.count, more:!!document.querySelector('[rel=next]'),
            rows:[...list.querySelectorAll('tbody tr')].map(row =>
                [...row.cells].map(cell => cell.innerText))};
    }
    if (view === 'search') {
        const list = one('#orders');
        return {...session, scope:list.dataset.scope, complete:list.dataset.complete,
            count:list.dataset.count, query:field('query'),
            rows:[...list.querySelectorAll('tbody tr')].map(row => ({
                rowid:row.cells[0].innerText, key:row.cells[1].innerText,
                href:row.cells[0].querySelector('a').href
            })), more:!!document.querySelector('[rel=next]')};
    }
    if (view === 'detail') {
        return {...session, rowid:field('rowid'), key:field('key'), customer:field('customer'),
            date:field('date'), amount:field('amount'), status:field('status'), source:field('action-id')};
    }
    if (view === 'new') {
        const form = one('form'), button = one('button');
        const fields = [...form.elements].filter(n => n!==button);
        if (fields.some(n => one('#'+n.id)!==n || n.disabled || n.type!=='text') ||
            button.form!==form || button.type!=='submit' || button.disabled ||
            button.hasAttribute('formaction') || button.hasAttribute('formmethod') ||
            button.hasAttribute('formtarget') || button.name || !form.checkValidity())
            throw Error("unexpected form");
        return {...session, action:new URL(form.getAttribute('action'), document.baseURI).href,
            method:form.method, target:form.target,
            encoding:form.enctype, label:button.innerText, fields:fields.map(n => [n.name,n.value]),
            receipt:receipt()};
    }
    if (view === 'reply') return {...session, receipt:receipt()};
    return session;
}"""


class OrderBrowser:
    """One isolated browser per target. Only an injected local responder can receive traffic."""

    def __init__(self, account: str, serve: Callable[[str, dict], str]):
        self._account = account
        self._serve = serve
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="order-browser")
        self._owner = None
        self._driver = self._browser = self._page = None
        self._allowed = None
        self._blocked = False
        self.browser_info = {}

    def _call(self, func, *args):
        # The service invokes identify() again from the one-shot write gate.
        if get_ident() == self._owner:
            return func(*args)
        return self._pool.submit(self._run, func, args).result()

    def _run(self, func, args):
        self._owner = get_ident()
        if self._page is None:
            self._driver = sync_playwright().start()
            self._browser = self._driver.chromium.launch(headless=True)
            context = self._browser.new_context(
                offline=True, service_workers="block", java_script_enabled=False,
                viewport={"width": 1280, "height": 800}, device_scale_factor=1,
            )
            context.route("**/*", self._route)
            self._page = context.new_page()
            self._page.set_default_timeout(2500)
            self._get("/orders", "home")
            self.browser_info.update(name=self._browser.browser_type.name,
                                     viewport=self._page.viewport_size,
                                     device_scale_factor=self._page.evaluate("window.devicePixelRatio"))
        return func(*args)

    def _stop(self):
        try:
            if self._browser:
                self._browser.close()
        finally:
            if self._driver:
                self._driver.stop()
            self._owner = None

    def close(self):
        try:
            self._pool.submit(self._stop).result()
        finally:
            self._pool.shutdown()

    def _route(self, route):
        request = route.request
        allowed, self._allowed = self._allowed, None
        try:
            _require(allowed and not self._blocked and request.is_navigation_request()
                     and request.frame == self._page.main_frame
                     and self._page.context.pages == [self._page])
            url, form = allowed
            _require(request.url == url and request.method == ("GET" if form is None else "POST"))
            observed = []
            if form is not None:
                observed = parse_qsl(request.post_data or "", keep_blank_values=True, errors="strict")
                _require(request.headers.get("content-type") == "application/x-www-form-urlencoded"
                         and observed == list(form.items()))
                self._sent = True
            html = self._serve(request.url[len(_ORIGIN):], dict(observed))
        except Exception:
            self._blocked = True
            route.abort()
            return
        route.fulfill(status=200, body=html, headers={
            "Content-Type": "text/html; charset=UTF-8", "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                                       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
        })

    def _read(self, view=None):
        page = self._page
        _require(not self._blocked and page.context.pages == [page] and page.frames == [page.main_frame]
                 and page.url == self._url)
        try:
            data = page.evaluate(_READ)
        except Error as exc:
            raise PermissionError("Sales-order fields unavailable") from exc
        _require(data["account"] == self._account and data["window"] == "sales"
                 and data["view"] == (view or self._view))
        return data

    def _get(self, path, view):
        self._url, self._view = _ORIGIN + path, view
        self._allowed = (self._url, None)
        try:
            self._page.goto(self._url, wait_until="domcontentloaded")
            return self._read()
        finally:
            self._allowed = None

    def identify(self):
        return self._call(self._identify)

    def _identify(self):
        data = self._read()
        return "|".join([_ORIGIN, data["account"], data["window"]])

    def lookup(self, business_id):
        return self._call(self._lookup, business_id)

    def snapshot(self):
        return self._call(self._snapshot)

    def _snapshot(self):
        self._identify()
        result = self._get("/orders/register", "register")
        rows = result["rows"]
        if (result["scope"] != "all" or result["complete"] != "yes" or result["more"]
                or result["count"] != str(len(rows))):
            return EvidenceRows(complete=False)
        return EvidenceRows([
            dict(rowid=rid, idempotency_key=key, customer_id=customer,
                 order_date=date.fromisoformat(day.replace("/", "-")).isoformat(),
                 amount_minor=_amount(money), status=status)
            for rid, key, customer, day, money, status in rows
        ], complete=True)

    def _lookup(self, key):
        self._identify()
        result = self._get("/orders?" + urlencode({"external": key}), "search")
        rows = result["rows"]
        if (result.get("scope") != "exact-all" or result["query"] != key or result["more"]
                or result.get("complete") != "yes" or result.get("count") != str(len(rows))
                or len(rows) > 1):
            return EvidenceRows(complete=False)
        if not rows:
            return EvidenceRows(complete=True)
        row = rows[0]
        path = "/orders/detail?" + urlencode({"id": row["rowid"]})
        _require(row["key"] == key and row["rowid"].strip() and row["href"] == _ORIGIN + path)
        detail = self._get(path, "detail")
        _require(detail["rowid"] == row["rowid"] and detail["key"] == row["key"]
                 and re.fullmatch(r"[0-9]{4}/[0-9]{2}/[0-9]{2}", detail["date"]))
        observed = dict(rowid=detail["rowid"], idempotency_key=detail["key"],
                        customer_id=detail["customer"], order_date=date.fromisoformat(
                            detail["date"].replace("/", "-")).isoformat(),
                        amount_minor=_amount(detail["amount"]), status=detail["status"])
        evidence = EvidenceRows([observed], complete=True)
        evidence.source_action_id = detail["source"]
        return evidence

    def create(self, order, *, gate, binding):
        return self._call(self._create, order.copy(), gate, binding)

    def _create(self, order, gate, binding):
        key = order.pop("business_id")
        expected = dict(order, idempotency_key=key)
        _require(binding == self._identify() and preflight(expected, [], complete=True) == "REQUEST_CREATE"
                 and isinstance(gate.action_id, str) and gate.action_id.strip())
        minor = order["amount_minor"]
        fields = dict(external=key, customer=order["customer_id"], date=order["order_date"].replace("-", "/"),
                      amount=f"{minor // 100}.{minor % 100:02d}", action=gate.action_id)
        baseline = self._get("/orders/new", "new")["receipt"] or {}
        for name, text in fields.items():
            self._page.locator("#" + name).fill(text)
        data = self._read()
        _require(data["action"] == _ORIGIN + _SAVE and data["method"] == "post"
                 and not data["target"] and data["encoding"] == "application/x-www-form-urlencoded"
                 and data["label"] == "保存并提交" and data["fields"] == [list(x) for x in fields.items()]
                 and (data["receipt"] or {}) == baseline and baseline.get("action") != gate.action_id)
        result = dict(receipt_baseline=baseline.get("ref", ""), submitted_at_ns=time.time_ns())
        # Persist the pre-click facts upon consuming the permit, even if the worker dies in transit.
        if hasattr(gate, "dispatch_metadata"):
            gate.dispatch_metadata.update(result)
        gate()
        self._sent = False
        try:
            _require(self._read() == data and gate.action_id == fields["action"])
            self._allowed = (_ORIGIN + _SAVE, fields)
            self._page.locator("button").click()
            if not self._sent:
                return dict(result, status="NOT_DISPATCHED")
            self._url, self._view = _ORIGIN + _SAVE, "reply"
            receipt = self._read()["receipt"]
        except (Error, PermissionError):
            return dict(result, status="NO_RECEIPT" if self._sent else "NOT_DISPATCHED")
        finally:
            self._allowed = None
        if not receipt:
            return dict(result, status="NO_RECEIPT")
        ref = receipt.get("ref", "")
        if (receipt.get("action") == fields["action"] and receipt.get("key") == key
                and receipt != baseline):
            if receipt.get("status") == "REJECTED" and not ref:
                return dict(result, status="REJECTED")
            if receipt.get("status") == "POSTED" and ref.strip() and ref != baseline.get("ref"):
                return dict(result, status="POSTED", receipt_ref=ref)
        return dict(result, status="INVALID_RECEIPT")
