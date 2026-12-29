"""One interaction lease before recognition, one durable target after release."""
import asyncio
import json
import multiprocessing as mp
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from packages.openjiuwen_legacy_mcp import operation_store as store
from test_desktop_hold import Window, agent as agent, desktop


def make_agent(window, root):
    return desktop.DesktopAutoAgent(backend=window, skills_root=root / "skills",
                                    audit_ledger=desktop.AuditLedger(root / "audit.json"))


def save(app, ref, profile="demo"):
    return app.auto_run(profile_id=profile, title_regex="Demo", goal="Save",
                        params={"Vendor": ref, "business_ref": ref})


def offline(monkeypatch):
    monkeypatch.setattr(desktop, "extract_ocr_words_from_png", lambda _: [])
    monkeypatch.setattr(desktop.desktop_outcome, "context_business_id", lambda *_: "")
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))


def blocked_worker(root, ready, release, result, *, pause):
    """Use the real executor and database, blocking the first writer at a known boundary."""
    with pytest.MonkeyPatch.context() as patch:
        offline(patch)
        win = Window()
        original = win.click_relative if pause == "click" else win.find_window

        def block(*args):
            ready.set()
            if not release.wait(45):
                raise TimeoutError("second writer did not reach the barrier")
            return original(*args)

        patch.setattr(win, "click_relative" if pause == "click" else "find_window", block)
        out = asyncio.run(save(make_agent(win, root), "AAA"))
        result.put((out.status, win.saved))


@pytest.mark.parametrize("process,pause", [(False, "click"), (True, "recognition")])
def test_second_writer_cannot_enter_before_safe_exit(tmp_path, monkeypatch, process, pause):
    from queue import Queue
    offline(monkeypatch)
    ctx = mp.get_context("spawn")
    ready, release, result = (ctx.Event(), ctx.Event(), ctx.Queue()) if process else (Event(), Event(), Queue())
    args = tmp_path, ready, release, result
    if process:
        first = ctx.Process(target=blocked_worker, args=args, kwargs={"pause": pause})
        first.start()
    else:
        pool = ThreadPoolExecutor(1)
        first = pool.submit(blocked_worker, *args, pause=pause)
    try:
        assert ready.wait(60)
        win = Window()
        second = asyncio.run(save(make_agent(win, tmp_path), "BBB"))
        assert (win.vendor, win.saved) == ("old", [])
        assert second.status == "WINDOW_BLOCKED"
    finally:
        release.set()
        if process:
            first.join(60)
            assert first.exitcode == 0
        else:
            first.result(5)
            pool.shutdown()
    assert result.get(timeout=5) == ("UNVERIFIED", [("click", "AAA")])
    again = asyncio.run(save(make_agent(win, tmp_path), "BBB"))
    assert again.status == "REVIEW_REQUIRED" and (win.vendor, win.saved) == ("old", [])
    assert not store.inspect_operation(tmp_path / "web_requests.db", ("local", "desktop:demo", "EXECUTE", "BBB"))


async def test_cancel_before_write_releases_lease_but_uncertain_save_stays_frozen(monkeypatch, tmp_path):
    offline(monkeypatch)
    win = Window()
    one, two = make_agent(win, tmp_path), make_agent(win, tmp_path)
    ready, release = asyncio.Event(), asyncio.Event()

    async def pause(**kwargs):
        ready.set()
        await release.wait()

    monkeypatch.setattr(one, "_plan_actions_with_llm", pause)
    task = asyncio.create_task(one.auto_run(title_regex="Demo", profile_id="demo", goal="qwx",
                                            params={"Vendor": "AAA", "business_ref": "AAA"}))
    await asyncio.wait_for(ready.wait(), 5)
    try:
        assert (await save(two, "BBB")).status == "WINDOW_BLOCKED"
        assert not win.saved and win.vendor == "old"
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert (await save(two, "BBB")).status == "UNVERIFIED"
    assert (await save(one, "CCC")).status == "REVIEW_REQUIRED"
    assert win.saved == [("click", "BBB")] and win.vendor == "BBB"


async def test_cancel_after_dispatch_preserves_uncertainty(monkeypatch, tmp_path):
    offline(monkeypatch)
    win = Window()

    def interrupted(*args):
        win.saved.append(("click", win.vendor))
        raise asyncio.CancelledError()

    monkeypatch.setattr(win, "click_relative", interrupted)
    with pytest.raises(asyncio.CancelledError):
        await save(make_agent(win, tmp_path), "AAA")
    assert (await save(make_agent(win, tmp_path), "BBB")).status == "REVIEW_REQUIRED"
    assert (win.vendor, win.saved) == ("AAA", [("click", "AAA")])


async def test_profile_alias_after_verified_save_cannot_split_key(monkeypatch, tmp_path):
    offline(monkeypatch)
    win = Window()
    monkeypatch.setattr(desktop.desktop_outcome, "verify_action", lambda *_: ("COMPLETED", "ok", {}))
    first = await save(make_agent(win, tmp_path), "000013", "DeMo")
    assert first.status == "COMPLETED"
    replay = await save(make_agent(win, tmp_path), "000013", "DEMO")
    assert replay.action_id == first.action_id and replay.idempotent_replay
    rejected = await save(make_agent(win, tmp_path), "000013", "demo-old")
    assert rejected.status == "REVIEW_REQUIRED"
    assert (await save(make_agent(win, tmp_path), "000014")).status == "COMPLETED"
    assert win.saved == [("click", "000013"), ("click", "000014")]


@pytest.mark.parametrize("mode", ["unregistered", "wrong_process", "wrong_title", "registered"])
async def test_native_target_requires_registered_application(monkeypatch, tmp_path, mode):
    offline(monkeypatch)
    win = Window()
    monkeypatch.setattr(win, "_get_process_name", lambda _: "other.exe" if mode == "wrong_process" else "demo.exe",
                        raising=False)
    agent = make_agent(win, tmp_path)
    monkeypatch.setattr(agent, "_window_pid", lambda _: 7)
    profiles = tmp_path / "desktop_profiles"
    profiles.mkdir()
    if mode != "unregistered":
        (profiles / "demo.json").write_text(json.dumps({
            "profile_id": "demo", "display_name": "Demo", "executable_name": "demo.exe",
            "window_title_regex": "^Other$" if mode == "wrong_title" else "^Demo$",
        }), encoding="utf8")
    out = await save(agent, "000013", "DEMO")
    assert out.status == ("UNVERIFIED" if mode == "registered" else "REVIEW_REQUIRED")
    assert win.saved == ([("click", "000013")] if mode == "registered" else [])
    if mode != "registered":
        assert win.vendor == "old"


async def test_legacy_target_without_binding_is_never_adopted_by_an_alias(monkeypatch, tmp_path):
    offline(monkeypatch)
    key = ("local", "desktop:old", "EXECUTE", "000013")
    db = tmp_path / "web_requests.db"
    assert store.reserve(db, key, "old") == "NEW"
    win = Window()
    out = await save(make_agent(win, tmp_path), "000013", "demo")
    assert out.status == "REVIEW_REQUIRED" and not win.saved and win.vendor == "old"
