"""Visible Chromium must keep the OS scale while per-step evidence is collected."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import async_playwright

from packages.openjiuwen_legacy_mcp import tier1_compiled as tier
from packages.openjiuwen_legacy_mcp.ui_profile_adapter import build_profile_baseline_skill
from packages.twin_sandbox.profiles import load_target_profile


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", [None, "msedge", "chrome"])
async def test_visible_persistent_uses_native_viewport_even_after_fallback(tmp_path, channel):
    launch = AsyncMock()
    if channel == "chrome":
        launch.side_effect = [RuntimeError("channel unavailable"), object()]
    pw = SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=launch))
    await tier._launch_persistent_with_channel(pw, user_data_dir=tmp_path, channel=channel)
    assert launch.await_count == (2 if channel == "chrome" else 1)
    for call in launch.await_args_list:
        assert call.kwargs["headless"] is False
        assert call.kwargs.get("no_viewport") is True
        assert "viewport" not in call.kwargs
        assert "device_scale_factor" not in call.kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize("headless", [True, False])
async def test_only_background_browser_emulates_the_requested_viewport(headless):
    viewport = {"width": 970, "height": 660}
    session = tier.BrowserSessionManager(headless=headless, viewport=viewport)
    session.browser = SimpleNamespace(new_context=AsyncMock())
    await session._browser_new_context()
    expected = {"viewport": viewport} if headless else {"no_viewport": True}
    assert session.browser.new_context.await_args.kwargs == expected


@pytest.mark.asyncio
async def test_profile_opens_once_but_keeps_step_evidence_and_explicit_navigation():
    skill = build_profile_baseline_skill(load_target_profile("legacy-expense-portal"))
    first = skill.steps[0]
    assert first.action == "goto"
    skill = skill.model_copy(update={"steps": [first]})
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            visits = []

            async def form(route):
                visits.append(route.request.url)
                await route.fulfill(content_type="text/html", body='<body style="background:skyblue">Entry</body>')

            await page.route("**/*", form)
            executor = tier.Tier1CompiledExecutor(vault=None)
            result = await executor.execute("first", skill, page, {})
            assert visits == [skill.target_url]
            assert result["trace_count"] == 1
            assert len(result["screenshots_sha256"]) == 2
            assert result["step_timeline"][0]["action"] == "goto"
            await executor.execute("second", skill, page, {}, navigate=False)
            assert visits == [skill.target_url] * 2
        finally:
            await browser.close()
