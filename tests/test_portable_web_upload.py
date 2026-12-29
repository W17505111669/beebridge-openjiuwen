"""Browser multipart form regression tests for local submission."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from packages.openjiuwen_legacy_mcp.web_submission import FormSubmission, Upload


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.files = [Upload("样本-a.txt", b"data-a"), Upload("样本-b.txt", b"data-b")]
        self.action = FormSubmission("http://127.0.0.1:8356/save", "SUBMIT", "qa", "0002",
                                     tuple(("attach", item) for item in self.files))

    def accepts(self, files, extra=b""):
        raw = b""
        for item in files:
            raw += (b'--example\r\nContent-Disposition: form-data; name="attach"; filename="'
                    + item.name.encode("utf-8") + b'"' + extra
                    + b'\r\nContent-Type: application/octet-stream\r\n\r\n' + item.content + b'\r\n')
        return self.action.accepts(SimpleNamespace(
            method="POST", url=self.action.endpoint, post_data_buffer=raw + b"--example--\r\n",
            headers={"content-type":"multipart/form-data; boundary=example"}))

    def test_browser_utf8_filenames(self):
        self.assertTrue(self.accepts(self.files))

    def test_exact_files_and_order_required(self):
        self.assertFalse(self.accepts(list(reversed(self.files))))
        self.assertFalse(self.accepts(self.files[:1]))
        self.assertFalse(self.accepts([Upload("样本-a.txt", b"modified"), self.files[1]]))
        self.assertFalse(self.accepts([Upload("异名.txt", b"data-a"), self.files[1]]))

    def test_ambiguous_disposition_stays_blocked(self):
        for extra in (b'; filename="x.txt"', b'; name="wrong"', b'; filename*=utf-8\'\'other',
                      b'\r\nContent-Disposition: form-data; name="attach"', b'\xff'):
            with self.subTest(extra=extra):
                self.assertFalse(self.accepts(self.files, extra))


if __name__ == "__main__":
    unittest.main()
