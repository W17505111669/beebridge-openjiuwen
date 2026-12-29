"""Regression checks for console-only app removal. No changes to installed profiles."""
import os
from pathlib import Path
import sys
from playwright.sync_api import sync_playwright, expect

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tutorial import ROOT, console


def check(browser, url, with_apps, lang):
    page = browser.new_page(viewport={"width": 1440, "height": 920})
    page.set_default_timeout(5000)
    errors, writes, retired, retired_names = [], [], set(), set()
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.add_init_script("Object.defineProperty(navigator, 'clipboard', {value: {writeText: async text => { window.report = JSON.parse(text); }}})")
    page.on("request", lambda req: writes.append(req.url) if req.method != "GET" else None)
    page.add_init_script("localStorage.setItem('beebridge_lang', '" + lang + "')")

    def catalog(route):
        response = route.fetch()
        data = response.json()
        original = data["profiles"]
        assert original
        for app in original:
            retired.add(app["profile_id"])
            retired_names.add(app["display_name"])
        if with_apps:
            desktop = "desktop_supported" in data
            uid = "test-window" if desktop else "test-web"
            app = dict(original[0], profile_id=uid, is_builtin_demo=False, display_name=uid,
                       notes="", entry_path="/entry", base_url="http://127.0.0.1",
                       executable_name="sample.exe", window_title_regex="Sample")
            if not desktop:
                app.update(custom_fields=[{"key":"test","label":"Test","field_type":"text","selector":"#test"}],
                           amount_field_key="", reconcile_mode="none", login_path="")
            original.append(app)
            data["mcp_tools"].append({"skill_id":uid, "tool_name":"test." + uid})
        route.fulfill(response=response, json=data)

    def settings(route):
        response = route.fetch()
        data = response.json()
        data["settings"]["developer_mode"] = True
        route.fulfill(response=response, json=data)

    def check_visible():
        content = page.locator("body").inner_text()
        for name in retired | retired_names:
            assert name not in content, (name, content[:200])
        assert not errors, errors

    def snap(name):
        if len(sys.argv)>1:
            page.screenshot(path=str(Path(sys.argv[1]) / ("catalog-" + name + ".png")))

    page.route("**/api/profiles", catalog)
    page.route("**/api/desktop/profiles", catalog)
    page.route("**/api/settings", settings)
    def diagnostics(route):
        response = route.fetch()
        data = response.json()
        data["recent_run_statuses"] = [{"profile_id":id} for id in retired] + [{"profile_id":"custom"}]
        route.fulfill(response=response, json=data)
    page.route("**/api/settings/diagnostics", diagnostics)
    page.goto(url)
    page.get_by_test_id("nav-apps").click()
    view = page.locator(".of-catalog")
    meta = view.locator(".of-catalog-meta")
    expect(meta).to_be_visible()
    assert len(retired) >= 4, retired
    expect(view.locator("section")).to_have_count(2)
    expect(view.locator("section .group")).to_have_count(2 if with_apps else 0)
    check_visible()
    if lang == "zh":
        snap("custom" if with_apps else "empty")
    page.keyboard.press("Control+k")
    expect(page.get_by_text("搜索工作区" if lang=="zh" else "Search workspace", exact=True)).to_be_visible()
    check_visible()
    page.keyboard.press("Escape")
    page.get_by_test_id("nav-workspace").click()
    picker = page.locator(".ws-picker select")
    expect(picker).to_be_visible()
    options = picker.locator("option").evaluate_all("items=>items.map(o=>o.value)")
    assert options == (["", "web:test-web", "desktop:test-window"] if with_apps else [""]), options
    check_visible()
    if with_apps:
        picker.select_option("web:test-web")
        expect(page.locator(".ws-heading h1")).to_have_text("test-web")
        expect(page.locator(".ws-office form")).to_be_visible()
        check_visible()
    page.get_by_test_id("nav-insights").click()
    expect(page.locator(".of-audit")).to_be_visible()
    page.get_by_text("openJiuwen 生态遥测" if lang=="zh" else "openJiuwen Telemetry",exact=True).click()
    expect(page.get_by_text("agent-core · EvolutionStore + SkillRail", exact=True)).to_be_visible()
    check_visible()
    page.get_by_test_id("nav-settings").click()
    page.locator(".of-prefnav button").last.click()
    page.get_by_role("button",name="复制 JSON" if lang=="zh" else "Copy JSON").click()
    page.wait_for_function("window.report !== undefined")
    report = page.evaluate("window.report")
    assert report["recent_run_statuses"] == [{"profile_id":"custom"}]
    assert report["profiles_count"] == len(options) - 1
    check_visible()
    page.get_by_test_id("nav-apps").click()
    view.locator(".of-actions .of-primary").click()
    target = page.locator('input[type=url]').first
    expect(target).to_be_visible()
    expect(target).to_have_value("")
    check_visible()
    assert not writes, writes
    print("PASS", lang, len(retired), "server profiles excluded,", len(options)-1, "custom apps left.", meta.inner_text())
    page.unroute_all(behavior="wait")
    page.close()


if __name__ == "__main__":
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".venv/ms-playwright"))
    with console() as url, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            for lang in ("zh", "en"):
                for with_apps in (False,True):
                    check(browser, url, with_apps, lang)
        finally:
            browser.close()
