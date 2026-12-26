"""Narrow, locally registered exercise. No generic commands or target database access."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import wraps
from hashlib import sha256
import re

KEYS = ("shipment_no", "recipient", "city", "carrier", "tracking_no")
SOURCE_LABELS = ("出库关联号", "收件单位", "目的地", "物流公司", "面单号")
CITIES = ("苏州", "宁波", "杭州", "上海", "南京")
CARRIERS = ("东海物流", "晨星运输")


def require(ok):
    if not ok:
        raise ValueError("Unverified transfer exercise")


def field(key, value):
    require(key in KEYS and type(value) is str and 1 <= len(value) <= 256
            and value == value.strip() and re.fullmatch(r"[a-zA-Z0-9一-鿿][a-zA-Z0-9一-鿿 _·,，（）-]*", value))
    if key == "city":
        require(value in CITIES)
    if key == "carrier":
        require(value in CARRIERS)
    return value


def record(parts):
    return {key: field(key, value) for key, value in zip(KEYS, parts, strict=True)}


def ticket(value):
    require(re.fullmatch("[0-9a-f]{32}", value))
    return value


def history(text):
    count, *lines = text.split("\r\n")
    require(count == str(len(lines)))
    result = []
    for line in lines:
        number, *parts = line.split("\t")
        result.append(dict(ticket=ticket(number), values=record(parts)))
    require(len({item["ticket"] for item in result}) == len(lines)
            and len({item["values"]["shipment_no"].casefold() for item in result}) == len(lines))
    return result


class WebSource:
    """One private Chromium page on its own thread. The launcher pins one static, script-free document."""

    def __init__(self, url, digest):
        require(re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}/[a-f0-9]{32}", url))
        self._url, self._digest = url, digest
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="transfer-read")
        self._driver = self._page = None

    def _route(self, route):
        req = route.request
        if (req.url == self._url and req.method == "GET" and req.is_navigation_request()
                and req.frame == self._page.main_frame and not req.redirected_from):
            route.continue_()
        else:
            route.abort()

    def _read(self):
        if self._driver is None:
            from playwright.sync_api import sync_playwright
            self._driver = sync_playwright().start()
            self._browser = self._driver.chromium.launch(
                headless=True, chromium_sandbox=True, timeout=8000,
                args=["--disable-background-networking", "--no-proxy-server",
                      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
            context = self._browser.new_context(java_script_enabled=False, service_workers="block",
                                                accept_downloads=False)
            context.route("**/*", self._route)
            self._page = context.new_page()
            self._page.set_default_timeout(2000)
        page = self._page
        response = page.goto(self._url, wait_until="load", timeout=3000)
        require(response and response.status == 200 and response.url == page.url == self._url
                and sha256(response.body()).hexdigest() == self._digest and page.context.pages == [page]
                and page.frames == [page.main_frame])
        account = page.locator("main h1").inner_text()
        revision = page.locator("main output").inner_text()
        labels = page.locator("thead th").all_inner_texts()
        cells = page.locator("tbody tr td").all_inner_texts()
        require(account == "网页出库练习账套" and revision == "1" and labels == list(SOURCE_LABELS)
                and page.locator("tbody tr").count() == 10 and len(cells) == 50)
        rows = [record(cells[i:i+5]) for i in range(0, 50, 5)]
        require(len({row["shipment_no"] for row in rows}) == 10)
        return dict(account=account, instance=sha256(self._url.encode()).hexdigest(), revision=revision, rows=rows)

    def read(self):
        return self._worker.submit(self._read).result(timeout=15)

    def _stop(self):
        if self._driver is not None:
            try:
                if self._page is not None:
                    self._browser.close()
            finally:
                self._driver.stop()

    def close(self):
        try:
            self._worker.submit(self._stop).result(timeout=15)
        finally:
            self._worker.shutdown()


def _checked(operation):
    @wraps(operation)
    def call(self, *args, **kwargs):
        try:
            require(self.active)
            return operation(self, *args, **kwargs)
        except TimeoutError:
            raise
        except Exception as exc:
            raise ValueError("Unverified transfer exercise") from exc
    return call


class Lab:
    application = "program:transferdesk.exe"

    @property
    def dispatched_ticket(self):
        return getattr(self._desk,"dispatched_ticket",None)

    def __init__(self, source, desk, web, version):
        self._source, self._desk, self._web = source, desk, web
        self.version = version
        self.active = True

    @_checked
    def read(self, kind):
        read = {"desktop": self._source.source, "web": self._web}[kind]
        data = read()
        require(data == read())
        return data

    @_checked
    def observe(self):
        return self._desk.observe()[0]

    @_checked
    def edit(self, key, value, expected=None):
        self._desk.edit(key, value, expected)

    @_checked
    def click(self, action, expected=None):
        prior=self.dispatched_ticket
        try:
            self._desk.click(action, expected)
        except Exception as exc:
            if (action=="ship_save" and expected and self.dispatched_ticket!=prior
                    and self.dispatched_ticket==expected["ticket"]):
                raise TimeoutError("Save sent; register check required") from exc
            raise
