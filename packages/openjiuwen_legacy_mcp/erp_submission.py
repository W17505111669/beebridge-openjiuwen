"""The Dolibarr creation contract is fixed independently of the live document."""
from __future__ import annotations

from dataclasses import dataclass
import re
from urllib.parse import urljoin, urlsplit

from .web_submission import FormSubmission


@dataclass(frozen=True)
class DolibarrSubmission(FormSubmission):
    """One approved third-party card on exactly one ledger."""

    @classmethod
    def for_order(cls, action, order: dict, scope: tuple):
        if action.kind not in {"CREATE", "SYNC_TREASURY"}:
            raise PermissionError("Unrecognized Dolibarr write")
        treasury = action.kind == "SYNC_TREASURY"
        endpoint = scope[1 if treasury else 0] + "/societe/card.php"
        fields = (
            ("action", "add"), ("name", order["vendor"]), ("name_alias", order["idempotency_key"]),
            ("idprof1", order["tax_id"]), ("capital", str(order["amount"])), ("save", "Create third party"),
        )
        form = cls(endpoint, action.kind, scope[4 if treasury else 3], order["idempotency_key"], fields)
        if not form.bound(action):
            raise PermissionError("Dolibarr permit identifies a different ledger or order")
        return form

    @property
    def entry(self):
        return self.endpoint + "?leftmenu=thirdparties&action=create"

    def bound(self, action):
        return (action.kind == self.operation
                and action.key == (self.target, "dolibarr-erp-sync", self.operation, self.reference))

    def receipt(self, url):
        return bool(re.fullmatch(re.escape(self.endpoint) + r"\?socid=[1-9][0-9]*", url))

    def allows_source(self, request, page, sent):
        if request.method != "GET":
            # The common form gate also compares the final serialized fields, including hidden controls.
            return (request.method == "POST" and request.is_navigation_request() and not request.redirected_from
                    and request.frame == page.main_frame and page.url.split("#", 1)[0] == self.entry
                    and request.headers.get("content-type", "").lower() == "application/x-www-form-urlencoded")
        if request.resource_type == "document":
            return self.receipt(request.url) if sent else request.url == self.entry
        parsed, target = urlsplit(request.url), urlsplit(self.endpoint)
        return (parsed.netloc == target.netloc and parsed.scheme == target.scheme
                and request.resource_type in {"script", "stylesheet", "image", "font"}
                and parsed.path.lower().endswith((".css", ".js", ".png", ".gif", ".jpg", ".svg", ".ico", ".woff", ".woff2")))

    async def protect(self, page, gate):
        """Retain the popup and redirect guards until this isolated browser is closed."""
        context = page.context
        if context.service_workers or context.pages != [page]:
            raise PermissionError("ERP submission requires an isolated action page")

        async def guard_context(route):
            request = route.request
            try:
                allowed = request.frame.page == page and (
                    request.method == "GET" or request is getattr(page, "_beebridge_allowed_request", None)
                )
            except Exception:
                allowed = False
            if allowed:
                await route.fallback()
            else:
                gate.blocked = True
                await route.abort()

        await context.route("**/*", guard_context)
        # Page routing sees just the first hop. Do not let Chromium resend a
        # body on a 307/308 or follow an unrelated post-save navigation.
        session = await context.new_cdp_session(page)

        async def redirect(event):
            request = event["request"]
            code = event.get("responseStatusCode", 0)
            allowed = True
            if 300 <= code < 400:
                locations = [h["value"] for h in event.get("responseHeaders", []) if h["name"].lower() == "location"]
                try:
                    allowed = (request["method"] == "POST" and request["url"] == self.endpoint
                               and code in (302, 303) and len(locations) == 1
                               and self.receipt(urljoin(request["url"], locations[0])))
                except ValueError:
                    allowed = False
            if allowed:
                await session.send("Fetch.continueRequest", {"requestId": event["requestId"]})
            else:
                gate.blocked = True
                await session.send("Fetch.failRequest", {"requestId": event["requestId"], "errorReason": "BlockedByClient"})

        session.on("Fetch.requestPaused", redirect)
        await session.send("Fetch.enable", {"patterns": [
            {"urlPattern": "*", "resourceType": "Document", "requestStage": "Response"},
        ]})
