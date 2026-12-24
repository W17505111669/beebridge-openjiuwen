"""Evidence collected for one form submission, independent of field readback."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from urllib.parse import SplitResult, urljoin, urlsplit

from playwright.async_api import Page, Request, Response


@asynccontextmanager
async def action_tab(page: Page, *, protected_paths: frozenset[str] = frozenset()):
    """A popup's first navigation is not routed through its opener's page handlers."""
    context = getattr(page, "context", None)
    if context is None:
        yield
        return
    if context.service_workers:
        raise PermissionError("Cannot observe Web writes handled by a service worker")
    existing = set(context.pages) - {page}

    async def limit_to_action(route):
        req = route.request
        read = req.method in {"GET", "HEAD", "OPTIONS"}
        if read and urlsplit(req.url).path not in protected_paths:
            await route.fallback()
            return
        try:
            owner = req.frame.page
        except Exception:
            owner = None
        if (owner in existing or (read and owner is page)
                or getattr(owner, "_beebridge_allowed_request", None) is req):
            await route.fallback()
        else:
            await route.abort()

    await context.route("**/*", limit_to_action)
    try:
        yield
    finally:
        await context.unroute("**/*", limit_to_action)


def classify(mode: str, http: int | None, rejected: bool, receipt: bool,
             table_ok: bool | None) -> tuple[str, float | None]:
    if rejected:
        return "FAILED", 0.0
    if http is not None and http >= 400:
        return "UNVERIFIED", None
    if mode == "ui_table" and table_ok is not None:
        return ("POSTED", 1.0) if table_ok else ("FAILED", 0.0)
    if mode == "receipt_text" and receipt:
        return "POSTED", 1.0
    return "UNVERIFIED", None


async def visible_text(page: Page, selector: str) -> str:
    if not selector:
        return ""
    matches = page.locator(selector)
    for index in range(await matches.count()):
        loc = matches.nth(index)
        if await loc.is_visible():
            text = (await loc.inner_text(timeout=500)).strip()
            if text:
                return text
    return ""


def _origin(url: SplitResult) -> tuple[str, str | None, int | None]:
    port = url.port if url.port is not None else {"https": 443, "http": 80}.get(url.scheme)
    return url.scheme, url.hostname, port


class WriteObservation:
    """Watch only requests started during this click. Never read request or response bodies."""

    def __init__(self, page: Page, target_url: str, paths: tuple[str, ...]):
        self.page = page
        target = urlsplit(target_url)
        self.origin = _origin(target)
        self.paths = {
            endpoint.path for path in paths
            if _origin(endpoint := urlsplit(urljoin(target_url, path))) == self.origin
        } if paths else None
        self.started = False
        self.pending: set[Request] = set()
        self.finished = asyncio.Event()
        self.http: int | None = None
        self.failed = False
        self.listeners = {
            "request": self._start,
            "response": self._response,
            "requestfinished": self._end,
            "requestfailed": self._error,
        }

    def matches(self, request: Request) -> bool:
        url = urlsplit(request.url)
        return (request.method in {"POST", "PUT", "PATCH", "DELETE"}
                and _origin(url) == self.origin and (self.paths is None or url.path in self.paths))

    def _start(self, request: Request) -> None:
        if self.matches(request):
            self.started = True
            self.pending.add(request)
            self.finished.clear()

    def _response(self, response: Response) -> None:
        if response.request in self.pending:
            self.http = max(self.http or 0, response.status)

    def _end(self, request: Request) -> None:
        if request in self.pending:
            self.pending.remove(request)
            if not self.pending:
                self.finished.set()

    def _error(self, request: Request) -> None:
        if request in self.pending:
            self.failed = True
            self._end(request)

    def attach(self) -> None:
        for event, listener in self.listeners.items():
            self.page.on(event, listener)

    def detach(self) -> None:
        for event, listener in self.listeners.items():
            self.page.remove_listener(event, listener)

    async def wait(self, seconds: float) -> None:
        # A debounced write may start after networkidle. Keep watching through the click budget.
        if not self.finished.is_set():
            try:
                await asyncio.wait_for(self.finished.wait(), timeout=seconds)
            except TimeoutError:
                # A client-side receipt need not have a configured network endpoint.
                self.failed = self.paths is not None or self.started
