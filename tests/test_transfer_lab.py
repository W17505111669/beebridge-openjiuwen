"""The real exercise is opt-in, on a disposable desktop and source export only."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import pytest

FIRST = dict(shipment_no="DO-26017", recipient="星洲实验室", city="苏州", carrier="东海物流", tracking_no="0000428901")
EMPTY = dict.fromkeys(FIRST, "")
TICKET = "f" * 32


def test_readable_ledger_is_counted_and_complete():
    from packages.openjiuwen_legacy_mcp import transfer_lab
    line = "\t".join((TICKET, *FIRST.values()))
    assert transfer_lab.history("0") == []
    assert transfer_lab.history("1\r\n" + line) == [dict(ticket=TICKET, values=FIRST)]
    for bad in ("", "1", "0\r\n" + line, "1\r\n" + line + "\t", "1\r\n" + line + "\r\n",
                "1\r\nunknown", "1\r\n" + line.replace("苏州", "未知"),
                "2\r\n" + line + "\r\n" + line.replace("26017", "26018"),
                "2\r\n" + line + "\r\n" + line.replace(TICKET, "b" * 32),
                "2\r\n" + line + "\r\n" + line.replace(TICKET, "b" * 32).replace("DO-", "do-")):
        with pytest.raises(ValueError):
            transfer_lab.history(bad)


@pytest.fixture(scope="module")
def exercise(tmp_path_factory):
    name = os.environ.get("QA_TRANSFER_DESKTOP", "")
    if sys.platform != "win32" or not re.fullmatch("D16Adapter[a-f0-9]{32}", name):
        pytest.skip("Requires the isolated Transfer desktop runner")
    import ctypes
    import win32api
    import win32service
    import win32con

    desk = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
    buf, size = ctypes.create_unicode_buffer(128), ctypes.c_ulong()
    assert ctypes.windll.user32.GetUserObjectInformationW(
        int(desk), win32con.UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(size))
    assert buf.value == name and not (Path.cwd() / ".git").exists()

    from tests.manual.transfer_fixture import open_lab
    root = tmp_path_factory.mktemp("transfer")
    work = root / "合成练习"
    work.mkdir()
    runtime = root / "runtime"
    with open_lab(work, runtime, check=True) as lab:
        yield lab, work, runtime


def _ledger(path):
    return [line.split("\t") for line in path.read_text("utf-8-sig").splitlines()] if path.exists() else []


def test_real_desktop_read_and_switch(exercise):
    lab, work, _ = exercise
    initial = lab.read("desktop")
    assert initial["rows"][0] == FIRST
    assert len({row["shipment_no"] for row in initial["rows"]}) == 10
    assert lab.read("desktop") == initial
    assert _ledger(work / "source.tsv") == []
    lab.switch_source()
    changed = lab.read("desktop")
    assert changed["instance"] == initial["instance"]
    assert changed["account"] == initial["account"]
    assert int(changed["revision"]) == int(initial["revision"]) + 1
    assert changed["rows"] == initial["rows"][1:] + [FIRST]
    assert _ledger(work / "source.tsv") == [["next"]]


def test_real_desktop_roundtrip(exercise):
    lab, work, _ = exercise
    before = lab.observe()
    assert before["values"] == EMPTY and before["history"] == [] and before["page"] == "main"
    assert lab.application == "program:transferdesk.exe" and lab.version
    with pytest.raises(ValueError):
        lab.edit("carrier", FIRST["carrier"])
    with pytest.raises(ValueError):
        lab.click("ship_save")
    with pytest.raises(ValueError):
        lab.edit("shipment_no", FIRST["shipment_no"], {**before, "ticket": TICKET})
    current = EMPTY.copy()
    for n, (key, value) in enumerate(FIRST.items()):
        if n == 3:
            with pytest.raises(ValueError):
                lab.click("ship_open", before)
            lab.click("ship_open", lab.observe())
            assert lab.observe() == {**before, "page": "child", "values": current}
            with pytest.raises(ValueError):
                lab.edit("city", "上海")
        lab.edit(key, value, lab.observe())
        current[key] = value
        assert lab.observe()["values"] == current
    lab.click("ship_apply")
    assert lab.observe() == {**before, "values": FIRST}
    assert _ledger(work / "ledger.tsv") == []
    assert [r[0] for r in _ledger(work / "attempts.tsv")] == ["ship_open", "ship_apply"]
    import win32gui
    old={k:win32gui.GetDlgItem(lab._desk.root,k) for k in (101,102,103,104,105,401,402,403)}
    lab.click("ship_save")
    after = lab.observe()
    assert after["ticket"] != before["ticket"]
    for key,handle in old.items():
        assert not win32gui.IsWindow(handle)
        assert win32gui.GetDlgItem(lab._desk.root,key)!=handle
    assert after == {**before, "ticket": after["ticket"], "history": [dict(ticket=before["ticket"], values=FIRST)]}
    assert _ledger(work / "ledger.tsv") == [[before["ticket"], *FIRST.values()]]
    assert [r[0] for r in _ledger(work / "attempts.tsv")] == ["ship_open", "ship_apply", "ship_save"]
    with pytest.raises(ValueError):
        lab.edit("shipment_no", "do-26017", after)
    assert _ledger(work / "edits.tsv") == [[before["ticket"], str(101+i), v] for i, v in enumerate(FIRST.values())]


def test_real_web_read_is_thread_safe_and_separate(exercise):
    lab, work, _ = exercise
    initial = lab.read("web")
    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(lab.read, "web").result(timeout=10) == initial
    assert len(initial["rows"]) == 10
    assert initial["rows"][0] == {**FIRST, "shipment_no": "WEB-26017", "recipient": "江湾实验室",
                                   "tracking_no": "0000528901"}
    assert initial["instance"] != lab.read("desktop")["instance"]
    assert initial["instance"] != lab.observe()["instance"]


def test_registered_windows_are_excluded_from_generic_desktop(exercise):
    from packages.openjiuwen_legacy_mcp.desktop_session import require_generic_access
    from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused
    _, work, runtime = exercise
    for name in ("TransferSource.exe", "TransferDesk.exe"):
        with pytest.raises(WindowRefused):
            require_generic_access(runtime, "program:" + name.lower())
        with pytest.raises(WindowRefused):
            require_generic_access(runtime, "program:alias", work / name)


@pytest.mark.parametrize("program", ["TransferSource.exe", "TransferDesk.exe"])
def test_second_same_title_window_blocks_before_edit(exercise, program):
    import win32gui
    import win32process
    lab, work, _ = exercise
    before = lab.observe()
    issued = _ledger(work / "edits.tsv")
    source = program == "TransferSource.exe"
    expected = "出库查询 A · 隔离练习" if source else "发运工作台 B · 隔离练习"
    duplicate = subprocess.Popen([work / program], cwd=work)
    try:
        for _ in range(120):
            windows = []
            win32gui.EnumWindows(lambda h, _: windows.append(h) or True, None)
            if any(win32gui.IsWindowVisible(h) and win32process.GetWindowThreadProcessId(h)[1] == duplicate.pid
                   and win32gui.GetWindowText(h) == expected for h in windows):
                break
            time.sleep(.05)
        else:
            pytest.fail("Second instance unavailable")
        with pytest.raises(ValueError):
            if source:
                lab.read("desktop")
            else:
                lab.edit("shipment_no", "DO-26018", before)
    finally:
        if duplicate.poll() is None:
            duplicate.terminate()
            duplicate.wait(timeout=10)
    assert lab.observe() == before and _ledger(work / "edits.tsv") == issued


def test_unreviewed_control_move_blocks_before_edit(exercise):
    import win32gui
    lab, work, _ = exercise
    before = lab.observe()
    issued = _ledger(work / "edits.tsv")
    header = win32gui.GetDlgItem(lab._desk.root, 201)
    try:
        win32gui.MoveWindow(header, 20, 72, 128, 34, True)
        with pytest.raises(ValueError):
            lab.edit("shipment_no", "DO-26018", before)
    finally:
        win32gui.MoveWindow(header, 20, 60, 128, 34, True)
    assert lab.observe() == before and _ledger(work / "edits.tsv") == issued


def test_discard_retires_edits_and_cannot_authorize_a_replacement_ticket(exercise):
    import win32gui
    import win32con
    lab,work,_=exercise
    before=lab.observe()
    assert not any(before["values"].values())
    root=lab._desk.root
    handles={k:win32gui.GetDlgItem(root,k) for k in (101,102,103,104,105,401,402,403)}
    issued=_ledger(work/"edits.tsv")
    attempts=_ledger(work/"attempts.tsv")
    win32gui.SendMessageTimeout(handles[403],win32con.BM_CLICK,0,0,win32con.SMTO_ABORTIFHUNG,1500)
    assert all(not win32gui.IsWindow(h) for h in handles.values())
    assert win32gui.GetDlgItem(root,101)!=handles[101]
    with pytest.raises(ValueError):
        lab.edit("shipment_no","DO-NEW",before)
    assert _ledger(work/"edits.tsv")==issued and _ledger(work/"attempts.tsv")==attempts
