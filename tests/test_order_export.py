"""Rebuild files from persisted rows without contacting an order target."""
import hashlib
import io
import json
import os
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from packages.openjiuwen_legacy_mcp.order_export import export_rows
from packages.openjiuwen_legacy_mcp import operation_store as store
from test_order_batch import BASE, act, pilot, start  # noqa: F401


def test_export_keeps_input(tmp_path):
    src, dst = tmp_path / "in.xlsx", tmp_path / "out.xlsx"
    Workbook().save(src)
    before = src.read_bytes()
    rows = [dict(source_row=2, business_id="001", business_state="UNVERIFIED")]
    assert export_rows(src, dst, rows) == dst
    wb = load_workbook(dst, read_only=True)
    assert wb["订单结果"]["B2"].value == "001"
    assert wb["异常明细"].max_row == 2
    wb.close()
    assert src.read_bytes() == before
    for existing in (src, dst):
        old = existing.read_bytes()
        with pytest.raises(FileExistsError):
            export_rows(src, existing, rows)
        assert old == existing.read_bytes()


def test_atomic_no_replace_when_file_appears_during_save(tmp_path, monkeypatch):
    dst = tmp_path / "copy.xlsx"
    save = Workbook.save

    def race(book, stream):
        save(book, stream)
        dst.write_bytes(b"other process")

    monkeypatch.setattr(Workbook, "save", race)
    with pytest.raises(FileExistsError):
        export_rows(tmp_path / "source.xlsx", dst, [])
    assert dst.read_bytes() == b"other process"
    assert list(tmp_path.iterdir()) == [dst]


def test_rows_unique_sorted_and_all_text_inert(tmp_path):
    rows = [
        dict(source_row=9, business_state="INVALID", raw={
            "amount": "=1+2", "business_id": "@123", "customer_id": "+234", "order_date": "-123",
        }, error="=4", advice="=5", reason_code="#REF!"),
        dict(source_row=3, business_state="VERIFIED", business_id="0007", erp_id="=6"),
    ]
    src, dst = tmp_path / "source.xlsx", tmp_path / "copy.xlsx"
    with pytest.raises(ValueError):
        export_rows(src, dst, rows * 2)
    assert not dst.exists()
    book = load_workbook(export_rows(src, dst, rows))
    sheet, errors = book["订单结果"], book["异常明细"]
    assert sheet.auto_filter.ref and sheet.freeze_panes == "B2"
    assert [cell.value for cell in sheet["B"]] == ["business_id", "0007", "@123"]
    assert [cell.value for cell in errors[2][:5]] == [9, "@123", "+234", "-123", "=1+2"]
    assert errors["I2"].value == "#REF!"
    for page in book:
        assert all(cell.data_type not in ("e", "f") for row in page for cell in row)


def url(snapshot):
    return BASE + "/" + snapshot["batch_id"] + "/files/" + snapshot["file_ref"]


def test_permitted_versions_download_and_revalidate(pilot, monkeypatch):
    report = start(pilot, (" 001 ", "11.20"), ("001", "11.20"), ("002", "=3"))
    other = start(pilot, ("OTHER", "1.00"))
    calls, reads = list(pilot.calls), list(pilot.reads)
    from apps.ops_console.backend.routers import order_batches
    monkeypatch.setattr(order_batches, "resolve_target", lambda alias: pytest.fail("Export contacted target"))
    act(pilot, report, "export", code=422, dest="foo.xlsx")
    first = act(pilot, report, "export")
    second = act(pilot, first, "export")
    assert first["file_ref"] != second["file_ref"]
    assert first["export_state"] == second["export_state"] == "EXPORTED"
    assert (pilot.calls, pilot.reads) == (calls, reads)
    assert report["rows"] == first["rows"] == second["rows"]
    with store.transaction(pilot.db) as con:
        permits = [dict(row) for row in con.execute("""
            SELECT o.k, o.state, o.evidence_ref, p.consumed_at FROM operations o
            JOIN operation_permits p USING(k,action_id)""") if json.loads(row["k"])[2] == "EXPORT"]
    assert len(permits) == 2
    for snap in (first, second):
        assert pilot.client.get(url(snap), headers={"X-API-Key": "unknown"}).status_code == 401
        assert pilot.client.get(url(dict(other, file_ref=snap["file_ref"]))).status_code == 404
        response = pilot.client.get(url(snap))
        assert response.status_code == 200 and "attachment" in response.headers["content-disposition"]
        assert "no-store" in response.headers["cache-control"]
        assert any(p["consumed_at"] and p["state"] == "VERIFIED" and
                   p["evidence_ref"] == hashlib.sha256(response.content).hexdigest() for p in permits)
        book = load_workbook(io.BytesIO(response.content))
        rows = list(book["订单结果"].values)
        assert len(rows) == 4 and book["异常明细"].max_row == 2
        assert rows[1][1:5] == ("001", "C1", "2026-12-24", "11.20")
        assert rows[1][rows[0].index("raw_business_id")] == " 001 "
        assert rows[1][rows[0].index("amount_minor")] == 1120
        for row, saved in zip(rows[1:], report["rows"], strict=True):
            for key in ("business_state", "disposition", "run_id", "reason_code", "receipt_ref",
                        "erp_id", "evidence_ref", "verified_at"):
                assert (row[rows[0].index(key)] or "") == saved[key]
        assert book["异常明细"]["E2"].value == "=3"
        assert dict(list(book["批次信息"].values)[1:])["snapshot_at"] == snap["snapshot_at"]
    path = next(pilot.db.parent.rglob(first["file_ref"]))
    path.write_bytes(b"replaced")
    assert pilot.client.get(url(first)).status_code == 404
    assert pilot.client.get(url(second)).status_code == 200


@pytest.mark.parametrize("fault", [OSError(28, "no space"), PermissionError("locked")])
def test_rebuild_after_export_failure(pilot, monkeypatch, fault):
    pilot.faults["A"] = "LOST_NOT_SAVED"
    report = start(pilot, ("A", 1), ("B", 1))
    assert report["state"] == "FROZEN"
    saved = act(pilot, report, "export")

    def fail(*args, **kwargs):
        raise fault

    with monkeypatch.context() as patch:
        patch.setattr(Workbook, "save", fail)
        failed = act(pilot, saved, "export", code=503)
    assert failed["export_state"] == "FAILED"
    assert failed["file_ref"] == saved["file_ref"]
    assert pilot.client.get(url(failed)).status_code == 200
    assert len(list(pilot.db.parent.rglob("*.xlsx"))) == 1
    again = act(pilot, failed, "export")
    assert again["file_ref"] != saved["file_ref"]
    assert again["rows"] == failed["rows"] == saved["rows"] == report["rows"]
    assert pilot.calls == ["A"] and again["state"] == "FROZEN"


def test_missing_permit_blocks_publication(pilot, monkeypatch):
    report = start(pilot, ("A", 1))

    def deny(*args):
        raise PermissionError("denied")

    monkeypatch.setattr(store, "consume", deny)
    failed = act(pilot, report, "export", code=503)
    assert failed["export_state"] == "FAILED" and not failed["file_ref"]
    assert not list(pilot.db.parent.rglob("*.xlsx"))
    assert failed["rows"] == report["rows"] and pilot.calls == ["A"]


def test_rebuild_when_prior_version_is_locked(pilot):
    report = start(pilot, ("A", 1))
    saved = act(pilot, report, "export")
    path = next(pilot.db.parent.rglob(saved["file_ref"]))
    original = path.read_bytes()
    with path.open("r+b") as stream:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, len(original))
            with pytest.raises(PermissionError):
                path.read_bytes()
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        again = act(pilot, saved, "export")
    assert path.read_bytes() == original and again["file_ref"] != saved["file_ref"]
    assert again["rows"] == report["rows"] and pilot.calls == ["A"]


def test_output_directory_not_writable(pilot, monkeypatch):
    report = start(pilot, ("A", 1))
    mkdir = Path.mkdir

    def reject_export(directory, *args, **kwargs):
        if directory.name == "order-exports":
            raise PermissionError("read-only media")
        return mkdir(directory, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "mkdir", reject_export)
        failed = act(pilot, report, "export", code=503)
    assert failed["export_state"] == "FAILED" and failed["rows"] == report["rows"]
    assert act(pilot, failed, "export")["export_state"] == "EXPORTED" and pilot.calls == ["A"]


def test_export_rejects_incomplete_snapshot_and_unrelated_proof(tmp_path):
    from packages.openjiuwen_legacy_mcp.order_export import publish
    with pytest.raises(ValueError, match="source rows"):
        publish(tmp_path / "partial.xlsx", [], snapshot={"source_count": 1})
    assert not list(tmp_path.iterdir())
    digest = "a" * 64
    assert not store._proven({"row": 1}, "EXPORT", digest)
    assert not store._proven({"file_sha256": digest}, "EXPORT", "b" * 64)
    assert not store._proven({"file_sha256": digest}, "CREATE", digest)
