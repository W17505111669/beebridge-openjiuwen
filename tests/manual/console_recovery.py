"""Run through the packaged UI with an on-disk collision and locked worksheet.
Use the isolated test runner described in the handoff. No user configuration.
"""
import json
import os
from pathlib import Path
from contextlib import closing
from urllib.parse import urlsplit

import pytest
from openpyxl import Workbook, load_workbook

from order_console_exam import BASE, ALIAS, console, workspace, click_request
from erp_order_fixture import OrderFixture


def count_formulas(book):
    return sum(cell.data_type == "f" for sheet in book for row in sheet for cell in row)


def test_formula_count_includes_unexpected_cells(tmp_path):
    path = tmp_path / "formulas.xlsx"
    book = Workbook()
    book.active.append(["=1+2"])
    book.create_sheet("Other").append(["=2+3", "plain"])
    book.save(path)
    book.close()
    with closing(load_workbook(path, read_only=True, data_only=False)) as check:
        assert count_formulas(check) == 2


def test_busy_storage_does_not_reexecute_order(tmp_path, monkeypatch):
    assert not Path(".git").exists(), "use a fresh isolated export"
    from apps.ops_console.backend import api
    from apps.ops_console.backend.routers import order_batches
    from packages.openjiuwen_legacy_mcp import order_export

    monkeypatch.setenv("OPS_CONSOLE_API_KEY", "operator-for-isolated-console")
    monkeypatch.setenv("BEEBRIDGE_LOCAL_NO_AUTH", "false")
    monkeypatch.setenv("PUBLIC_DEMO_MODE", "false")
    target = OrderFixture(tmp_path/"target")
    target.seed([], {})
    adapter = target.target()
    monkeypatch.setattr(order_batches, "resolve_target", lambda alias: adapter if alias == ALIAS else None)
    source = tmp_path/"source.xlsx"
    book = Workbook()
    book.active.title = "订单"
    book.active.append(["外部单号", "客户编码", "订单日期", "含税金额"])
    book.active.append(["0077", "C01", "2026-12-23", "10.00"])
    book.active.append(["0088", "C02", "2026-12-23", "=2+1"])
    book.save(source)
    book.close()
    original = source.read_bytes()
    try:
        with console(api.app, "en", tmp_path) as page:
            def button(name):
                return page.get_by_role("button", name=name, exact=True).first
            workspace(page, "en")
            page.locator("input[type=file]").last.set_input_files(source)
            page.get_by_label("Target account", exact=True).select_option(ALIAS)
            click_request(page, BASE + "/preview", button("Preview orders"))
            job = click_request(page, BASE, button("Start batch"))
            page.get_by_text("COMPLETED", exact=True).first.wait_for()
            bid = job["batch_id"]
            endpoint = f"{BASE}/{bid}/export"
            saved = order_batches.service().get(bid)["rows"]
            count = len(target.queries())
            assert len(target.requests()) == 1
            directory = order_export.output_dir(api.RUNTIME_DIR)

            def failed():
                with page.expect_response(lambda r: urlsplit(r.url).path == endpoint) as event:
                    button("Export results").click()
                assert event.value.status == 503
                page.get_by_role("alert").first.wait_for()
                page.get_by_text("FAILED", exact=True).first.wait_for()
                assert order_batches.service().get(bid)["rows"] == saved
                assert len(target.requests()) == 1

            # Simulate a read-only medium at exactly the output directory boundary.
            mkdir = Path.mkdir
            def read_only(path, *a, **kw):
                if path == directory:
                    raise PermissionError("read-only test destination")
                return mkdir(path, *a, **kw)
            with monkeypatch.context() as blocked:
                blocked.setattr(Path, "mkdir", read_only)
                failed()
            assert not directory.exists()
            occupied = []
            publish = order_export.publish
            def conflict(path, *a, **kw):
                with path.open("xb") as output:
                    output.write(b"existing file")
                occupied.append(path)
                return publish(path, *a, **kw)
            with monkeypatch.context() as collision:
                collision.setattr(order_export, "publish", conflict)
                failed()
            assert len(occupied) == 1 and occupied[0].read_bytes() == b"existing file"
            first = click_request(page, endpoint, button("Export results"))
            old = directory / first["file_ref"]
            prior = old.read_bytes()
            with old.open("r+b") as stream:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, len(prior))
                    with pytest.raises(PermissionError):
                        old.read_bytes()
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                latest = click_request(page, endpoint, button("Export results"))
                assert latest["file_ref"] != first["file_ref"]
            page.reload()
            workspace(page, "en")
            with page.expect_download() as download:
                button("Download workbook").click()
            result = tmp_path/"download.xlsx"
            download.value.save_as(result)
            assert result.read_bytes() == (directory / latest["file_ref"]).read_bytes()
            with closing(load_workbook(result, read_only=True, data_only=False)) as book:
                assert book["订单结果"]["B2"].value == "0077"
                cell = book["异常明细"]["E2"]
                assert cell.value == "=2+1" and cell.data_type == "s"
                formulas = count_formulas(book)
                assert formulas == 0
            assert old.read_bytes() == prior and source.read_bytes() == original
            assert order_batches.service().get(bid)["rows"] == saved
            assert len(target.requests()) == 1 and len(target.queries()) == count
            print("UI_STORAGE", json.dumps(dict(bid=bid, statuses=[503,503,200,200],
                requests=1, extra_requests=0, extra_queries=0, original_intact=True, prior_intact=True,
                formulas=formulas, downloaded_after_reload=True, locked_prior=os.name)))
    finally:
        target.close()
