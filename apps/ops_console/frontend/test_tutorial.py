"""Smoke-test the installed console UI in a new local-only product copy."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from playwright.sync_api import sync_playwright, expect

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests/manual"))
from order_isolation import stage_product, product_hashes, environment

ROOT = Path(__file__).resolve().parents[3]

@contextmanager
def console(*, flash=False):
    with tempfile.TemporaryDirectory(prefix="bb-guide-") as folder:
        work = Path(folder)
        app = work / "src"
        stage_product(ROOT, app, product_hashes(ROOT))
        (app / "scripts").mkdir()
        launcher = "scripts/launch_beebridge.py"
        shutil.copyfile(ROOT / launcher, app / launcher)
        env = environment(work)
        env["BEEBRIDGE_LOCAL_NO_AUTH"] = "true"
        cmd = [sys.executable, "-I", "-B", "-X", "utf8", launcher]
        options = ["--port", "18749", "--no-open", "--log-level", "error"]
        if flash:
            options.append("--deepseek")
        proc = subprocess.Popen(cmd + options, cwd=app, env=env)
        try:
            probe_error = None
            for _ in range(140):
                if proc.poll() is not None:
                    raise RuntimeError("Isolated console failed to start")
                try:
                    state = (app / ".runtime/launcher.state").read_text("utf-8").split()
                    if len(state) == 2:
                        url = state[1]
                        assert url.startswith("http://127.0.0.1:")
                        with urllib.request.urlopen(url + "/api/health", timeout=.7) as response:
                            if response.status == 200:
                                break
                except OSError as exc:
                    probe_error = exc
                time.sleep(.2)
            else:
                raise TimeoutError("Startup timed out") from probe_error
            yield url
        finally:
            if proc.poll() is None:
                subprocess.run(cmd + ["--stop"], cwd=app, env=env, timeout=32)
                proc.wait(8)

def run(browser, url):
    page = browser.new_page(viewport={"width":1440,"height":900}, reduced_motion="reduce")
    page.set_default_timeout(4500)
    errors, writes = [], []
    page.on("pageerror",lambda e: (errors.append(str(e)),print("Page error:",e)))
    page.on("request",lambda r: writes.append(r.url) if r.method != "GET" else None)
    page.on("response",lambda r: print(r.status, r.url) if r.status>=400 else None)
    page.on("dialog",lambda d: d.dismiss())
    def snap(name):
        if len(sys.argv)>1:
            page.screenshot(path=str(Path(sys.argv[1]) / (name+".png")))
    def size(w,h):
        page.set_viewport_size({"width":w,"height":h})
    def check_layout():
        bad = page.locator(".bb-guide, .tg-layout, .tg-reader, .tg-content, .tg-nav, .tg-footer, .tg-task, .tg-header").evaluate_all(
            "els => els.filter(e => e.clientWidth && e.scrollWidth > e.clientWidth + 2).map(e => [e.className,e.scrollWidth,e.clientWidth])")
        assert not bad, bad
    # Exercise the copy control without touching the operator's clipboard.
    page.add_init_script("Object.defineProperty(navigator, 'clipboard', { value: {writeText: async text => { window.copied = text; }} })")
    page.goto(url)
    open_help = page.get_by_test_id("open-tutorial-btn")
    open_help.click()
    dialog = page.locator("dialog.bb-guide")
    expect(dialog).to_be_visible()
    reader = dialog.locator(".tg-reader")
    search = dialog.locator(".tg-search input")
    title = dialog.locator("#bb-help-topic")
    expect(title).to_have_text("第一次桌面预检")
    writes.clear()
    snap("tutorial-desktop")
    size(1366,768)
    snap("tutorial-laptop")
    size(390,844)
    snap("tutorial-mobile")
    size(1440,900)
    for wrong, correct in (("B","A"),("收货人","收货地"),("live","preview")):
        dialog.locator('[data-choice="'+wrong+'"]').click()
        expect(dialog.locator(".tg-feedback")).to_be_visible()
        dialog.locator('[data-choice="'+correct+'"]').click()
    expect(dialog.locator(".tg-success")).to_be_visible()
    dialog.locator(".tg-success button").click()
    dialog.locator(".tg-related button").first.click()
    expect(title).to_have_text("识别窗口与预检")
    dialog.locator("summary").click()
    snap("tutorial-lesson")
    dialog.locator(".tg-command .tg-copy").click()
    assert page.evaluate("window.copied") == dialog.locator(".tg-command code").inner_text()
    dialog.locator(".tg-data .tg-copy").click()
    assert "DO-26017" in page.evaluate("window.copied")
    dialog.locator(".tg-mark").click()
    reader.evaluate("e=>e.scrollTop=160")
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()
    expect(open_help).to_be_focused()
    open_help.click()
    expect(title).to_have_text("识别窗口与预检")
    expect(dialog.locator(".tg-mark")).to_have_attribute("aria-pressed","true")
    expect(dialog.locator("details")).to_have_attribute("open","")
    assert reader.evaluate("e=>e.scrollTop") == 160
    page.keyboard.press("/")
    expect(search).to_be_focused()
    search.fill("zzzz-no-result")
    expect(dialog.locator(".tg-empty")).to_be_visible()
    search.fill("Excel")
    search.press("Enter")
    expect(title).to_have_text("Excel 批量填报")
    page.keyboard.press("Control+k")
    search.fill("CUA")
    search.press("Enter")
    expect(title).to_have_text("添加命名文字框")
    dialog.locator(".tg-search button").click()
    dialog.locator(".tg-tools button").click()
    expect(dialog.locator(".bb-help-tools")).to_be_visible()
    expect(dialog.get_by_role("button", name="应用故障设置")).to_be_visible()
    expect(dialog.locator(".bb-help-tools fieldset")).to_have_count(1)
    expect(dialog.locator(".bb-help-tools select")).to_have_count(0)
    dialog.locator(".tg-back").click()
    expect(title).to_have_text("添加命名文字框")
    for lang in ["zh","en"]:
        if lang == "en":
            page.evaluate("localStorage.setItem('beebridge_lang','en')")
            page.reload()
            open_help.click()
            expect(title).to_have_text("Models & troubleshooting")
            expect(dialog.locator("progress")).to_have_attribute("value","1")
        for width,height in [(1280,800),(320,700),(812,600)]:
            size(width,height)
            if width <= 810:
                dialog.locator(".tg-menu").click()
                snap("tutorial-menu-"+lang)
            items = dialog.locator(".tg-list .tg-nav-item")
            assert items.count() == 24
            items.first.click()
            for i in range(items.count()):
                if i:
                    dialog.locator(".tg-next").click()
                expect(title).to_have_text(items.nth(i).locator("span").first.inner_text())
                check_layout()
                if width==1280 and i==14:
                    snap("tutorial-desktop-excel-"+lang)
                if width==1280 and i==15:
                    snap("tutorial-orders-"+lang)
                if width==1280 and i==0:
                    snap("tutorial-first-"+lang)
                    assert reader.evaluate("e=>e.scrollHeight <= e.clientHeight + 1")
                if width==1280 and i==18:
                    dialog.locator(".tg-data .tg-copy").click()
                    import json
                    steps = json.loads(page.evaluate("window.copied"))
                    assert [step["target"] for step in steps] == ["current", "child"]
                    assert steps[1]["params"]["运单号"] == "0000428901"
            dialog.locator(".tg-next").click()
            open_help.click()
            if width <= 810:
                dialog.locator(".tg-menu").click()
            dialog.locator(".tg-tools button").click()
            check_layout()
            dialog.locator(".tg-back").click()
            print("PASS",lang,width,height,items.count(),"lessons and tools")
    assert not errors, errors
    assert not writes, writes
    print("PASS simulation, search, progress, Esc, focus, navigation, no writes")
    page.close()

if __name__ == "__main__":
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".venv/ms-playwright"))
    with console() as url, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            run(browser, url)
        finally:
            browser.close()
