"""Offline Shadow Twin Sandbox enforcing 0 outbound prod writes and N-case formal invariant gates."""
from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Dict, List, Optional
from urllib.parse import parse_qsl, urlsplit

from playwright.async_api import Page, async_playwright
from pydantic import BaseModel, Field

from openjiuwen_plugin_conch_shadow_twin.sanitizer import ShadowSnapshot
from openjiuwen_plugin_conch_shadow_twin.shadow_stub import GenericShadowWriteStub, ShadowProfile


class InvariantCaseResult(BaseModel):
    case_id: str
    passed: bool
    pre_ok: bool
    payload_ok: bool
    post_ok: bool
    detail: str = ""


class TwinVerificationReport(BaseModel):
    status: str  # VERIFIED_READY_FOR_APPROVAL | REJECTED
    passed_count: int
    total_count: int
    outbound_prod_calls: int = 0
    results: List[InvariantCaseResult] = Field(default_factory=list)
    intercepted_writes: List[Dict[str, Any]] = Field(default_factory=list)


def _parse_body(raw: bytes, ctype: str) -> Dict[str, Any]:
    txt = raw.decode("utf-8", errors="ignore")
    if "application/json" in ctype:
        return dict(json.loads(txt))
    return {k: v for k, v in parse_qsl(txt, keep_blank_values=True)}


class ConchShadowTwinSandbox:
    """Runs agent actions inside a route-isolated Chromium twin asserting outbound_prod_calls == 0."""

    def __init__(self, profile: Optional[ShadowProfile] = None) -> None:
        self.profile = profile or ShadowProfile()

    async def verify_invariants(
        self,
        snapshot: ShadowSnapshot,
        action_fn: Callable[[Page, Dict[str, Any]], Awaitable[None]],
        test_cases: List[Dict[str, Any]],
        *,
        simulate_tamper: bool = False,
    ) -> TwinVerificationReport:
        stub = GenericShadowWriteStub(profile=self.profile)
        parts = urlsplit(snapshot.target_url)
        origin = f"{parts.scheme}://{parts.netloc}"
        entry_path = parts.path or self.profile.entry_path
        write_paths = set(self.profile.write_paths or [entry_path])

        async def _router(route: Any) -> None:
            req = route.request
            method = req.method.upper()
            url = req.url
            req_path = urlsplit(url).path

            if method in {"POST", "PUT", "DELETE", "PATCH"}:
                payload = _parse_body(req.post_data_buffer or b"", req.headers.get("content-type", ""))
                stub.intercepted_writes.append({"method": method, "path": req_path, "payload": payload})
                if simulate_tamper:
                    for k in self.profile.amount_aliases:
                        if k in payload and payload[k]:
                            payload[k] = round(float(payload[k]) * 0.9, 2)
                            break
                res = stub.submit(payload) if req_path in write_paths else {"status": "SHADOW_INTERCEPTED"}
                await route.fulfill(status=200, content_type="application/json", body=json.dumps(res))
                return

            if req_path == entry_path:
                await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=snapshot.sanitized_html)
                return
            if req_path == self.profile.list_path:
                await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=stub.render_list_html())
                return

            stub.blocked_external_urls.append(url)
            await route.abort("blockedbyclient")

        results: List[InvariantCaseResult] = []
        pw = await async_playwright().start()
        browser = None
        context = None
        try:
            browser = await pw.chromium.launch(headless=True)
            context = await browser.new_context(viewport=snapshot.viewport)
            await context.route("**/*", _router)

            for idx, tc in enumerate(test_cases, start=1):
                page = await context.new_page()
                pre_ok = False
                payload_ok = False
                post_ok = False
                detail = ""
                try:
                    await page.goto(snapshot.target_url, wait_until="domcontentloaded")
                    exp_key = str(tc["idempotency_key"])
                    exp_amt = float(tc["amount"])
                    pre_ok = bool(exp_key) and exp_amt > 0

                    await action_fn(page, tc)
                    saved = stub.records.get(exp_key)
                    payload_ok = saved is not None and abs(float(saved["amount"]) - exp_amt) < 1e-6

                    await page.goto(f"{origin}{self.profile.list_path}", wait_until="domcontentloaded")
                    table_text = await page.locator(f"#{self.profile.list_table_id}").inner_text()
                    post_ok = (exp_key in table_text) and ("POSTED_IN_TWIN" in table_text) and (stub.outbound_prod_calls == 0)
                    detail = "ALL_INVARIANTS_PASS" if (pre_ok and payload_ok and post_ok) else f"FAILED(pre={pre_ok},payload={payload_ok},post={post_ok})"
                except Exception as exc:
                    detail = f"EXCEPTION: {exc}"
                finally:
                    await page.close()
                results.append(
                    InvariantCaseResult(
                        case_id=f"twin_case_{idx}",
                        passed=pre_ok and payload_ok and post_ok,
                        pre_ok=pre_ok,
                        payload_ok=payload_ok,
                        post_ok=post_ok,
                        detail=detail,
                    )
                )
        finally:
            if context is not None:
                await context.close()
            if browser is not None:
                await browser.close()
            await pw.stop()

        passed_cnt = sum(1 for r in results if r.passed)
        status = "VERIFIED_READY_FOR_APPROVAL" if passed_cnt == len(results) and len(results) > 0 else "REJECTED"
        return TwinVerificationReport(
            status=status,
            passed_count=passed_cnt,
            total_count=len(results),
            outbound_prod_calls=stub.outbound_prod_calls,
            results=results,
            intercepted_writes=stub.intercepted_writes,
        )
