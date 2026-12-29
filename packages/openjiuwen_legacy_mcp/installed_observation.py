"""Read-only capture of a registered, running Windows test program. No launch or input."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager

from . import desktop_candidates, desktop_session, desktop_target, intent


def unique_view(windows, hwnd, title, rectangle):
    """Observe the selected, independently leased root; never dismiss a dialog.

    Some Windows input indicators add unrelated roots to the same process.
    A deliberately selected target is unambiguous only if other roots are
    disjoint. Do not extend this rule to input or the isolated recorder.
    """
    selected=[w for w in windows if w.hwnd==hwnd]
    if len(selected)!=1 or selected[0].title!=title or not selected[0].enabled or selected[0].owner:
        raise ValueError("TARGET_CHANGED")
    left,top,right,bottom=rectangle(hwnd)
    if left>=right or top>=bottom:
        raise ValueError("TARGET_CHANGED")
    for w in windows:
        if w.hwnd==hwnd:
            continue
        x,y,x2,y2=rectangle(w.hwnd)
        if (w.owner or w.title==title or w.klass=="#32770" or x>=x2 or y>=y2
                or (max(x,left)<min(x2,right) and max(y,top)<min(y2,bottom))):
            raise ValueError("TARGET_CHANGED")
    return selected[0]


def read_frame(target, observe, acquire):
    mode, pattern, profile = target["mode"], target["title_regex"], target["profile_id"]
    if mode not in ("B1", "B2"):
        raise ValueError("INVALID_TARGET")

    def inspect():
        sheet = observe(profile, pattern)
        if (sheet.profile_id != profile or sheet.fingerprint != target["fingerprint"]
                or intent.digest(["visual-instance-v1",sheet.instance,sheet.fingerprint])!=target.get("vision_instance")
                or sheet.evidence or any(sheet.values.values()) or "PROTECTED" in sheet.reasons):
            raise ValueError("FRAME_REFUSED")
        return sheet

    before = inspect()
    with acquire(before, pattern) as driver:
        scene = driver.scan()
        if before.title != scene["title"] or inspect().instance != before.instance:
            raise ValueError("TARGET_CHANGED")
        trusted_empty = bool(not before.reasons and before.document_key in before.values and not before.evidence)
        payload = desktop_candidates.snapshot(driver, scene, [target, before.instance],empty_history=trusted_empty)
        if inspect().instance != before.instance:
            raise ValueError("TARGET_CHANGED")
    # Approval and mapping use binding_window keys, never visual coordinates.
    # An unsupported target can be reviewed but never promoted by discovery.
    for c in payload["controls"]:
        # DesktopControlNode rounds its normalized Win32 geometry to four places.
        box = [round(n,4) for n in c.get("box",[])]
        peers = [item for item in before.controls if item["role"]=="input" and item["label"]==c["label"]
                 and len(box)==4 and [round(n,4) for n in item["box"]]==box and item["key"].startswith("n")]
        if len(peers)==1:
            c["id"] = peers[0]["key"]
        else:
            c["enabled"] = False
    return payload


def _attached_frame(runtime, profiles, target):
    import win32api
    import win32con
    from .binding_window import BindingWindow
    from .nocode_native import NativeDriver, _Windows

    window = BindingWindow(runtime, profiles)

    @contextmanager
    def acquire(sheet, pattern):
        lease = desktop_target.WindowLease.capture(window.backend, pattern)
        if not lease or lease.title != sheet.title:
            raise ValueError("TARGET_CHANGED")

        @contextmanager
        def attach():
            handle = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.SYNCHRONIZE,
                                          False, lease.pid)
            try:
                lease.check()
                yield lease.pid, handle
            finally:
                handle.Close()

        class BoundView(_Windows):
            def windows(self):
                lease.check()
                return [unique_view(super().windows(),lease.hwnd,lease.title,self.gui.GetWindowRect)]

        class ObservationOnly(NativeDriver):
            def _access(self, pid, handle):
                return BoundView(pid, handle)

            def perform(self, *args, **kwargs):
                raise PermissionError("READ_ONLY")

            def restart(self):
                raise PermissionError("READ_ONLY")

        driver = ObservationOnly(attach)
        try:
            lease.check()
            if driver._window().hwnd != lease.hwnd:
                raise ValueError("TARGET_CHANGED")
            yield driver
            lease.check()
        finally:
            driver.close()  # releases our query handle, never the user's process

    return read_frame(target, window.observe, acquire)


async def capture_installed(runtime, profiles, target):
    # A disconnected browser must not release the desktop lease ahead of the worker.
    async def locked():
        with desktop_session.exclusive(runtime):
            return await asyncio.to_thread(_attached_frame, runtime, profiles, target)
    return await asyncio.shield(locked())
