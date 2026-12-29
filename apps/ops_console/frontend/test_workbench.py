"""Exercise the shipped workbench with a clean profile and no external service."""
import os
from playwright.sync_api import expect, sync_playwright
from test_tutorial import ROOT, console


def check_workbench():
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".venv/ms-playwright"))
    with console(flash=True) as url, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(reduced_motion="reduce")
        errors, writes = [], []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("request", lambda r: writes.append(r.url) if r.method != "GET" else None)
        page.route("**/api/settings/test-llm", lambda r: r.abort())
        get = page.get_by_test_id

        def button(title):
            return page.get_by_role("button", name=title, exact=True)

        try:
            page.goto(url)
            expect(get("task-home")).to_be_visible()
            button("新建").click()
            dialog = page.locator("dialog[open]")
            dialog.get_by_text("Excel 批量填报", exact=True).click()
            expect(get("desktop-excel")).to_be_visible()
            expect(button("接入桌面软件")).to_be_enabled()
            get("nav-orders").click()
            expect(button("预检订单")).to_be_visible()
            expect(page.get_by_role("heading", name="标准订单预检")).to_be_visible()
            page.keyboard.press("Control+k")
            dialog.locator("input").fill("Excel")
            expect(dialog.locator(".wb-chosen")).to_contain_text("Excel 批量填报")
            page.keyboard.press("Enter")
            expect(get("desktop-excel")).to_be_visible()
            get("nav-inbox").click()
            button("模型配置").click()
            expect(get("sparse-layout-remote")).to_be_visible()
            button("测试视觉模型").click()
            expect(page.get_by_text("尚未填写共用密钥")).to_be_visible()
            get("nav-inbox").click()
            button("审批门槛").click()
            expect(page.locator(".of-prefnav")).to_contain_text("安全与审批")
            for width in (320, 390, 820):
                page.set_viewport_size({"width": width, "height": 800})
                button("切换导航").click()
                get("nav-inbox").click()
                expect(get("task-home")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth") <= width
            assert not errors, errors
            assert not writes, writes
        finally:
            browser.close()


if __name__ == "__main__":
    check_workbench()
    print("PASS workbench navigation, scope, shared model key and narrow displays")
