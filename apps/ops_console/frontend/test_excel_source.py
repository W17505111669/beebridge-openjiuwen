"""Check that a stale set of Excel headings cannot be used after navigation or replacement."""
import io
import os
import unittest

from openpyxl import Workbook
from playwright.sync_api import expect, sync_playwright

from test_tutorial import ROOT, console


class ExcelSourceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".venv/ms-playwright"))
        cls.url = cls.enterClassContext(console(flash=True))
        manager = cls.enterClassContext(sync_playwright())
        cls.browser = manager.chromium.launch(headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(reduced_motion="reduce")
        self.addCleanup(self.page.close)
        self.nav = self.page.get_by_test_id
        self.page.goto(self.url)
        expect(self.nav("task-home")).to_be_visible()
        self.nav("nav-excel").click()
        self.file = self.page.get_by_label("Excel 工作簿", exact=True)
        self.read = self.page.get_by_role("button", name="读取列名")
        self.head = self.page.get_by_label("标题行", exact=True)
        self.sheet = self.page.get_by_label("工作表", exact=True)
        book = Workbook()
        book.active.title = "发运"
        book.active.append(["发运单号", "收货地"])
        book.active.append(["000001", "上海"])
        out = io.BytesIO()
        book.save(out)
        book.close()
        self.good = {"name": "有效单据.xlsx", "mimeType": "application/octet-stream", "buffer": out.getvalue()}
        self.file.set_input_files(self.good)
        expect(self.sheet).to_be_enabled()
        expect(self.sheet).to_have_value("发运")

    def navigate_back(self):
        self.nav("nav-inbox").click()
        expect(self.nav("task-home")).to_be_visible()
        self.nav("nav-excel").click()
        expect(self.sheet).to_be_visible()

    def test_heading_change_needs_a_new_inspection_after_navigation(self):
        self.head.fill("2")
        warning = self.page.get_by_text("标题行已修改", exact=False)
        expect(warning).to_be_visible()
        self.navigate_back()
        expect(self.head).to_have_value("2")
        expect(warning).to_be_visible(timeout=1500)
        self.head.fill("1")
        self.read.click()
        expect(self.sheet).to_be_enabled()
        expect(warning).not_to_be_visible()

    def test_rejected_file_cannot_reuse_an_earlier_workbook(self):
        self.file.set_input_files({"name": "错误.csv", "mimeType": "text/csv", "buffer": b"x,y\n"})
        expect(self.page.locator(".dx-error")).to_be_visible()
        expect(self.read).to_be_disabled(timeout=1500)
        self.navigate_back()
        expect(self.read).to_be_disabled()
        self.file.set_input_files(self.good)
        expect(self.sheet).to_be_enabled()

    def test_empty_header_is_not_silently_replaced_with_one(self):
        self.head.fill("")
        self.navigate_back()
        expect(self.head).to_have_value("", timeout=1500)
        expect(self.read).to_be_disabled()


if __name__ == "__main__":
    unittest.main(verbosity=2)
