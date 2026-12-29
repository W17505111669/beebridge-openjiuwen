"""Optional, one-use acknowledgement of an owned success notification.

Only the independent register can establish a save. No startup dialog, generic
question, dialog with multiple choices or unrecognised message is actionable.
"""
from __future__ import annotations

from ctypes import wintypes
import re
import time

from . import intent
from .audit_facts import evidence
from .schemas import AuditBundle


def success(message, headers):
    if not message or len(message) > 160 or not message.isprintable():
        return False
    text = " ".join(message.casefold().split())
    if re.fullmatch(r"(?:(?:record|entry|data|changes) )?saved(?: successfully)?[.!]?"
                    r"|(?:记录|数据)?(?:已保存|保存成功)[。！!]?", text):
        return True
    # Some languages prefix the completed action with a field caption.
    match = re.fullmatch(r"(?:(.{1,40}) )?با موفقیت ذخیره (?:شد|گردید)[.!]?", text)
    return bool(match and (not match[1] or match[1] in headers))


def notice_button(title, children, headers):
    if title.casefold() not in {"", "information", "success", "提示", "成功", "信息"}:
        return None
    buttons, messages, icons = [], [], 0
    for child, kind, style, text in children:
        if kind == "Button" and style & 15 in (0, 1) and text.casefold() in {"ok", "确定", "確認"}:
            buttons.append(child)
        elif kind == "Static" and style & 31 == 3 and not text:
            icons += 1
        elif kind == "Static" and style & 31 in (0, 1, 2) and success(text, headers):
            messages.append(child)
        else:
            return None
    if len(buttons) == len(messages) == 1 and icons <= 1:
        return buttons[0]
    return None


def observe(lease, headers):
    """Require a single modal dialog on the original window's thread and process."""
    import uiautomation as auto
    import win32gui as gui
    import win32process as proc
    be, root = lease.backend, lease.hwnd
    thread = proc.GetWindowThreadProcessId(root)
    if thread[1] != lease.pid or gui.IsWindowEnabled(root) or not gui.IsWindowVisible(root):
        return None
    dialogs = []

    def visit(h, _):
        if h != root and gui.IsWindowVisible(h) and proc.GetWindowThreadProcessId(h)[1] == lease.pid:
            dialogs.append(h)
        return True

    gui.EnumWindows(visit, None)
    if len(dialogs) != 1:
        return None
    dialog, = dialogs
    if (be.owner_handle(dialog) != root or gui.GetClassName(dialog) != "#32770"
            or not be.window_usable(dialog) or proc.GetWindowThreadProcessId(dialog) != thread):
        return None
    title = be._get_text(dialog)
    handles = []
    gui.EnumChildWindows(dialog, lambda h, _: handles.append(h), None)
    if not 2 <= len(handles) <= 3:
        return None
    children = []
    with auto.UIAutomationInitializerInThread():
        for child in handles:
            if (gui.GetParent(child) != dialog or not gui.IsWindowVisible(child)
                    or proc.GetWindowThreadProcessId(child) != thread):
                return None
            kind, text = gui.GetClassName(child), be._get_text(child)
            style = gui.GetWindowLong(child, -16)
            children.append((child, kind, style, text))
            if kind == "Static" and style & 31 == 3 and not text:
                continue
            node = auto.ControlFromHandle(child)
            if (not node or node.NativeWindowHandle != child or node.ProcessId != lease.pid
                    or node.IsOffscreen or node.IsPassword or node.Name != text
                    or node.ControlTypeName != {"Button": "ButtonControl", "Static": "TextControl"}.get(kind)
                    or (kind == "Button" and (not node.IsEnabled or not be.writable_child(dialog, child)))):
                return None
    button = notice_button("" if title == lease.title else title, children, headers)
    if button:
        return dialog, button, intent.digest([thread, title, children])
    return None


def dismiss(agent, form, lease, headers, result):
    if not (result.save_attempted and form.action_started and form.review_verified
            and form.review_plan.get("dismiss_save_notice") and form.notice is None):
        return
    deadline = time.monotonic() + 1.2
    while lease.backend.window_usable(lease.hwnd) and time.monotonic() < deadline:
        time.sleep(.06)
    if lease.backend.window_usable(lease.hwnd):
        return
    time.sleep(.15)
    notice = observe(lease, headers)
    if not notice:
        return
    dialog, button, signature = notice
    form.notice = notice, headers
    try:
        agent.check_write()
        rid = "notice_" + result.run_id
        facts = evidence(rid, result.profile_id, "UNVERIFIED", app_type="desktop",
                         refs={"source": result.audit_sha256, "notice": signature})
        sealed = agent.audit_ledger.seal(AuditBundle(
            run_id=rid, idempotency_key=rid, tool_name="desktop.notice." + result.profile_id,
            tier_used="NoticeIntent", twin_verified=False, reconciliation_rate=None,
            outcome="UNVERIFIED", evidence_v2=facts))
        if not sealed.bundle_sha256:
            return
        agent.check_write()
        if observe(lease, headers) != notice:
            return
        result.step_timeline.append({"step": "dismiss_save_notice", "status": "attempted"})
        if not lease.backend._post_message(wintypes.HWND(button), 0xF5, 0, 0):
            return
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if lease.backend.window_usable(lease.hwnd):
                lease.check()
                result.step_timeline.append({"step": "dismiss_save_notice", "status": "closed"})
                return
            time.sleep(.08)
    finally:
        form.notice = None
