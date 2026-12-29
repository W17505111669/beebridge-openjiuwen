"""A click, an old banner and a successful HTTP request are not receipts."""
from __future__ import annotations

import pytest

@pytest.mark.parametrize("mode,http,bad,receipt,rows,expected", [
    ("none", 200, True, False, None, ("FAILED", 0.0)),
    ("none", 500, False, False, None, ("UNVERIFIED", None)),
    ("none", 200, False, False, None, ("UNVERIFIED", None)),
    ("receipt_text", 200, False, False, None, ("UNVERIFIED", None)),
    ("receipt_text", 200, False, True, None, ("POSTED", 1.0)),
    ("ui_table", 200, False, False, True, ("POSTED", 1.0)),
    ("ui_table", 200, False, False, False, ("FAILED", 0.0)),
    ("receipt_text", 500, False, True, None, ("UNVERIFIED", None)),
    ("receipt_text", 500, True, True, None, ("FAILED", 0.0)),
    ("ui_table", 409, False, False, True, ("UNVERIFIED", None)),
])
def test_business_verdict(mode, http, bad, receipt, rows, expected):
    from packages.openjiuwen_legacy_mcp.submission import classify

    assert classify(mode, http, bad, receipt, rows) == expected


@pytest.mark.parametrize("case,expected,code", [
    ("stale", "UNVERIFIED", 200),
    ("fresh", "POSTED", 200),
    ("conflict", "UNVERIFIED", 500),
    ("reject", "FAILED", 200),
    ("post_timeout", "UNVERIFIED", 200),
    ("default_paths", "UNVERIFIED", 500),
    ("delayed_default", "UNVERIFIED", 500),
    ("mixed_case", "UNVERIFIED", 200),
])
async def test_profile_evidence_is_specific_to_this_click(case, expected, code, tmp_path, monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager

    from packages.openjiuwen_legacy_mcp import ui_profile_adapter as adapter
    from packages.openjiuwen_legacy_mcp.credential_vault import CredentialVault
    from packages.openjiuwen_legacy_mcp.errors import LocatorNotFoundError
    from packages.openjiuwen_legacy_mcp.schemas import TargetSystemProfile
    from packages.openjiuwen_legacy_mcp.submission import WriteObservation, classify
    from packages.openjiuwen_legacy_mcp.tier1_compiled import managed_playwright_browser
    from web_permits import permit

    writes = []
    default_paths = case in {"default_paths", "delayed_default"}
    html = """
    <form><input id="item"><button id="send" type="button">Submit</button></form>
    <b id="ok">old receipt</b><b id="bad"></b><p>Failure policy</p>
    <script>
      send.onclick = async () => {
        if (document.body.dataset.track) fetch('/unrelated', {method:'POST'});
        if (document.body.dataset.delay) await new Promise(resolve => setTimeout(resolve, 1600));
        const result = await fetch('/save?batch=1', {method:'POST',body:new URLSearchParams({item:item.value})});
        const mode = await result.text();
        if (mode === 'reject') bad.textContent = 'rejected';
        if (mode !== 'stale') ok.textContent = 'new receipt';
        if (mode === 'conflict') fetch('/save?batch=2', {method:'PATCH'});
      };
    </script>"""

    async def route_request(route):
        url = route.request.url
        if url.endswith("/form"):
            page_html = html if default_paths or guarded else '<body data-track="1">' + html
            if case == "delayed_default":
                page_html = '<body data-delay="1">' + html
            await route.fulfill(content_type="text/html", body=page_html)
        elif "/save?" in url:
            writes.append(route.request.method)
            if url.endswith("batch=2"):
                await asyncio.sleep(1.7)
                await route.fulfill(status=500, body="conflict")
            else:
                await route.fulfill(status=500 if default_paths else 200, body=case)
        else:
            await route.fulfill(status=503, body="irrelevant")

    @asynccontextmanager
    async def local_browser(**kwargs):
        async with managed_playwright_browser(headless=True) as (_, _, page):
            await page.route("**/*", route_request)
            yield page

    async def timeout_after_submit(*args, **kwargs):
        await asyncio.sleep(0.15)
        raise LocatorNotFoundError("timed out after click", {"failed_step": 3})

    monkeypatch.setattr(adapter, "BrowserSessionManager", local_browser)
    if case == "post_timeout":
        monkeypatch.setattr(adapter.Tier1CompiledExecutor, "_wait_post_submit_outcome", timeout_after_submit)
    profile = TargetSystemProfile(
        profile_id="qa-local", display_name="QA", base_url="http://127.0.0.1:39171",
        entry_path="/form", list_path="", write_endpoint_paths=[] if default_paths else ["/save?batch=1"],
        reconcile_mode="receipt_text", receipt_selector="#ok", rejection_selector="#bad",
        submit_button_selector="#send", custom_fields=[{"key": "item", "selector": "#item"}],
    )
    # Keep the original observation-only negative controls, including the delayed
    # 500, unrelated traffic and second PATCH, on an entirely intercepted page.
    guarded = False
    if default_paths or case == "conflict":
        async with local_browser() as page:
            await page.goto(profile.base_url + profile.entry_path)
            await page.fill("#item", "qa")
            assert await page.input_value("#item") == "qa"
            observer = WriteObservation(page, page.url, tuple(profile.write_endpoint_paths))
            observer.attach()
            await page.click("#send")
            await page.wait_for_function("document.getElementById('ok').innerText === 'new receipt'")
            await page.wait_for_load_state("networkidle")
            await observer.wait(5)
            observer.detach()
            assert writes == (["POST", "PATCH"] if case == "conflict" else ["POST"])
            assert observer.started and observer.http == code
            assert classify("receipt_text", observer.http, False, True, None) == (expected, None)
        writes.clear()
    guarded = True
    skill = adapter.build_profile_baseline_skill(profile)
    if case == "mixed_case":
        skill.steps[-1] = skill.steps[-1].model_copy(update={"intent": "Submit", "fingerprint": None})
        skill.steps.append(adapter.SOPStep(step_id=4, action="assert", intent="check", selector="#missing"))

        async def no_replay(*args, **kwargs):
            assert writes == ["POST"]
            pytest.fail("post-submit failure must not trigger healing and replay")

        monkeypatch.setattr(adapter, "capture_live_twin_snapshot", no_replay)
    request = adapter.execute_profile_order_with_twin(
        profile, {"item": "qa", "idempotency_key": case}, vault=CredentialVault(master_key="test-submission-vault-key-2026"),
        skills_root=tmp_path, capture_screenshots=False, skill=skill, check_write=permit(tmp_path, profile, case),
    )
    if default_paths:
        with pytest.raises(PermissionError):
            await request
        assert not writes
        return
    result = await request
    assert writes == ["POST"]
    assert result["status"] == ("REVIEW_REQUIRED" if case == "conflict" else expected)
    assert result["reconcile_checks"]["response_status"] == (200 if case == "conflict" else code)
    assert result["reconcile_checks"]["submission_verified"] is (expected == "POSTED")
    assert result["field_readbacks"][0]["matched"]
    assert result["reconcile_checks"]["submitted"]
