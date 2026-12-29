"""Verify the Flash layout permission in a clean temporary console, with no cloud requests."""
import os
from playwright.sync_api import expect, sync_playwright
from test_tutorial import ROOT, console


def check_vision_settings():
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".venv/ms-playwright"))
    with console(flash=True) as url, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_default_timeout(9000)
            setting = "desktop_sparse_layout_remote"
            api = url + "/api/settings"
            switch = page.get_by_test_id("sparse-layout-remote")

            def open_models():
                page.goto(url)
                page.get_by_test_id("nav-settings").click()
                page.get_by_role("button", name="模型配置", exact=True).click()
                expect(switch).to_be_visible()

            open_models()
            expect(switch).not_to_be_checked()
            for enabled in (True, False):
                switch.set_checked(enabled)
                assert page.request.get(api).json()["settings"][setting] != enabled
                with page.expect_response(lambda r: r.url == api and r.request.method == "PUT") as result:
                    page.get_by_test_id("save-settings-btn").click()
                assert result.value.ok
                assert result.value.request.post_data_json == {setting: enabled}
                open_models()
                expect(switch).to_be_checked(checked=enabled)

            # Capture the synthetic challenge request before it reaches the server.
            page.route("**/settings/test-llm", lambda r: r.fulfill(json={"ok": True, "target": "vlm"}))
            page.locator("input[type=password]:visible").first.fill("test-key-only")
            with page.expect_request("**/settings/test-llm") as test:
                page.get_by_role("button", name="测试视觉模型", exact=True).click()
            data = test.value.post_data_json
            assert data["target"] == "vlm" and data["api_key"] == "test-key-only"
            assert data["base_url"].rstrip("/") == "https://api.deepseek.com"
            assert page.request.get(api).json()["settings"][setting] is False
        finally:
            browser.close()


if __name__ == "__main__":
    check_vision_settings()
    print("PASS automatic desktop vision consent and shared Flash test key")
