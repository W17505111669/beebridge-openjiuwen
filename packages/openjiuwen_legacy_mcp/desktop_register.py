"""Read the independent native register of an already registered desktop window.

No navigations, no editor invocation and no client-supplied coordinates or data.
"""
from __future__ import annotations

from dataclasses import replace
from contextlib import contextmanager
import hashlib
import logging
from pathlib import Path

from . import desktop_session, desktop_target, intent
from .desktop_adapter import Win32DesktopBackend, ensure_windows_dpi_awareness
from .desktop_fields import normalized
from .desktop_review import Refused, Snapshot, prepare, require

logger = logging.getLogger(__name__)


@contextmanager
def native_reader(backend, hwnd):
    """Attach the existing process-bound reader without acquiring a write handle."""
    import win32api
    import uiautomation as auto
    from .nocode_native import _Windows
    pid = backend.window_process_id(hwnd)
    require(pid)
    handle = win32api.OpenProcess(0x100000 | 0x1000, False, pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
    try:
        with auto.UIAutomationInitializerInThread():
            reader = _Windows(pid, handle)
            birth = reader.identity()
            yield reader
            require(backend.window_process_id(hwnd) == pid and reader.identity() == birth)
    finally:
        handle.Close()


def list_signature(lease):
    """A list-only entry page must preserve the exact register when revealing its inputs."""
    from . import nocode_native as native
    lease.check()
    with native_reader(lease.backend, lease.hwnd) as reader:
        gui = reader.gui
        children = []
        gui.EnumChildWindows(lease.hwnd, lambda h, _: children.append(h), None)
        require(0 < len(children) <= 256)
        lists = [h for h in children if gui.IsWindowVisible(h)
                 and native._class(gui.GetClassName(h)) in {"syslistview32", "listbox"}]
        require(len(lists) == 1)
        child, = lists
        reader._guard(lease.hwnd, child)
        node = reader.auto.ControlFromHandle(child)
        require(node and node.ProcessId == lease.pid and node.NativeWindowHandle == child
                and node.ControlTypeName == "ListControl" and not node.IsPassword and not node.IsOffscreen)
        headers, rows, complete = reader._list(node, child, native._class(gui.GetClassName(child)),
                                                gui.GetWindowRect(lease.hwnd))
        require(complete and len(headers) >= 2 and not rows)
        signature = intent.digest([child, node.AutomationId, headers, rows])
    lease.check()
    return signature


def _label(text):
    # A column synonym must still be unique on both sides of the register.
    value = normalized(text)
    return {"fullname": "name", "phonenumber": "phone", "telephone": "phone",
            "شمارهتماس": "تلفن", "شمارهتلفن": "تلفن"}.get(value, value)


def baseline(lease, profile, bindings, inputs):
    require(inputs and set(bindings) == set(inputs) and not any(b.kind for b in bindings.values()))
    labels = {_label(b.label): key for key, b in bindings.items()}
    require(len(labels) == len(inputs) and "" not in labels)
    ids = [int(b.node.control_id) for b in bindings.values()]
    original = observe(lease, profile, ids)
    require(original is not None)
    headers = [_label(h) for h in original.headers]
    require(len(headers) == len(labels) and set(headers) == set(labels))
    keys = [labels[h] for h in headers]
    edits = dict(zip(bindings, original.values, strict=True))
    values = [str(inputs[k]).replace("\r\n", "\n") for k in keys]
    if original.tabular:
        require(all(v.isprintable() and v.strip() == v for v in values))
    positions = dict(zip(bindings,original.editor_keys, strict=False)) if original.editor_keys else {}
    ordered = replace(original, values=tuple(edits[k] for k in keys),
                      editor_keys=tuple(positions[k] for k in keys) if positions else ())
    return prepare(ordered, values, [int(bindings[k].node.control_id) for k in keys])


def _snapshot(lease, ids, identity, auto, gui, process):
    from . import nocode_native as native
    lease.check()
    root, pid = lease.hwnd, lease.pid
    require(not gui.IsIconic(root))
    children = []

    def collect(hwnd, _):
        if gui.IsWindowVisible(hwnd):
            require(len(children) < 1024 and gui.IsChild(root, hwnd)
                    and process.GetWindowThreadProcessId(hwnd)[1] == pid)
            children.append(hwnd)
        return True

    gui.EnumChildWindows(root, collect, None)
    plan = ids if isinstance(ids,dict) else None
    ids = plan["ids"] if plan else ids
    editors, text_tables = {}, {}
    def editor_key(node):
        name = node.AutomationId
        if not name or name.isdecimal():
            return ""
        return intent.digest([native._class(node.ClassName),name])
    for child in children:
        if native._class(gui.GetClassName(child)) not in ("edit","richedit","richedit20a","richedit20w"):
            continue
        node = auto.ControlFromHandle(child)
        require(node and node.ProcessId == pid and node.NativeWindowHandle == child)
        style = gui.GetWindowLong(child, -16)
        if native._class(node.ClassName) == "edit" and style & 4:
            text = lease.backend._get_text(child)
            if native.tabular_candidate(node.AutomationId, style, text):
                require(not style & 0x20 and not gui.SendMessageTimeout(child, 0xD2, 0, 0, 2, 800)[1])
                lines = gui.SendMessageTimeout(child, 0xBA, 0, 0, 2, 800)[1]
                text_tables[child] = (node, native.tabular_register(node, text, lines))
                require(lease.backend._get_text(child) == text)
                continue
        key = editor_key(node)
        if key:
            editors.setdefault(key,[]).append(child)
    if plan:
        require(all(len(editors.get(k,[]))==1 for k in plan["editor_keys"]))
        ids = [editors[k][0] for k in plan["editor_keys"]]
    require(len(set(ids)) == len(ids) and set(ids) <= set(children) and not set(ids).intersection(text_tables))
    values, controls, states, tables = {}, [], [], []
    for hwnd in sorted(children):
        name = gui.GetClassName(hwnd)
        kind = native._class(name)
        if hwnd not in ids and kind not in {"window", "syslistview32", "datagridview", "datagrid"}:
            continue
        node = auto.ControlFromHandle(hwnd)
        require(node and node.ProcessId == pid and node.NativeWindowHandle == hwnd)
        if hwnd not in ids:
            if node.ControlTypeName in ("TableControl", "DataGridControl") or node.GetPattern(native._GRID):
                tables.append(node)
            continue
        require(kind in ("edit", "richedit", "richedit20a", "richedit20w")
                and node.ControlTypeName == "EditControl" and not node.IsPassword and not node.IsOffscreen
                and not gui.GetWindowLong(hwnd, -16) & 0x20 and not gui.SendMessageTimeout(hwnd, 0xD2, 0, 0, 2, 800)[1])
        pattern = node.GetPattern(native._VALUE)
        value = lease.backend._get_text(hwnd).replace("\r\n", "\n")
        require(pattern and pattern.Value.replace("\r\n", "\n") == value and len(value) < 65535)
        ancestor = hwnd
        parents = []
        enabled = True
        while ancestor != root:
            require(ancestor in children and len(parents) < 40)
            parents.append(ancestor)
            enabled = enabled and bool(gui.IsWindowEnabled(ancestor))
            ancestor = gui.GetParent(ancestor)
        controls.append((hwnd, name, node.AutomationId, parents))
        values[hwnd] = value
        states.append(enabled and node.IsEnabled and not pattern.IsReadOnly)
    require(len(tables) + len(text_tables) == 1 and states and all(s == states[0] for s in states))
    unread = []
    if text_tables:
        (table, (headers, rows)), = text_tables.values()
        require(len(headers) == len(ids))
    else:
        table, = tables
        headers, rows, complete = native._grid(table, pid, native._rect(table), excluded=unread, review_only=True)
        require(complete and headers)
    require(not table.IsPassword and not table.IsOffscreen
            and not any(gui.IsChild(table.NativeWindowHandle, e) for e in ids))
    headers, rows, id_header, row_ids=native.review_columns(headers,rows,len(ids))
    layout = intent.digest([table.NativeWindowHandle, table.ClassName, table.AutomationId, headers, unread]
                           + ([id_header] if id_header else []))
    keys = {h:k for k,hs in editors.items() if len(hs)==1 for h in hs}
    stable = tuple(keys[i] for i in ids) if set(ids)<=keys.keys() else ()
    program, profile, path, digest, _, title, *_ = identity
    source = intent.digest([program,profile["profile_id"].casefold(),path.casefold(),digest,
                            native._class(gui.GetClassName(root)),title])
    schema = intent.digest([native._class(table.ClassName),table.AutomationId,headers,unread]
                           + ([id_header] if id_header else []))
    lease.check()
    return Snapshot(intent.digest([identity, controls]), layout, tuple(headers),
                    tuple(tuple(v.replace("\r\n", "\n") for v in row) for row in rows),
                    tuple(values[i] for i in ids), bool(states[0]), tuple(unread),
                    source, schema, stable, bool(profile.get("window_binding")),id_header,tuple(row_ids),
                    tabular=bool(text_tables))


def observe(lease, profile, ids):
    if isinstance(ids, dict) and ids.get("api_source"):
        connection = getattr(lease.backend, "desktop_connection", None)
        require(connection and connection.signature == ids["api_source"] and connection.can_read)
        return connection.observe(lease, profile)
    require(lease and profile and isinstance(lease.backend, Win32DesktopBackend))
    import psutil
    import uiautomation as auto
    import win32gui
    import win32process

    lease.check()
    program = desktop_session.application(lease.backend, lease.pid, lease.title, profile)
    image = Path(lease.backend._get_process_path(lease.pid)).resolve(strict=True)
    with image.open("rb") as src:
        digest = hashlib.file_digest(src, "sha256").hexdigest()
    identity = [program, profile.model_dump(mode="json"), str(image), digest,
                lease.hwnd, lease.title, lease.pid, psutil.Process(lease.pid).create_time()]
    with auto.UIAutomationInitializerInThread():
        first = _snapshot(lease, ids, identity, auto, win32gui, win32process)
        require(first == _snapshot(lease, ids, identity, auto, win32gui, win32process))
        return first


def lookup(directory, profile_id, ids):
    try:
        ensure_windows_dpi_awareness()
        profile = desktop_session.registered_profile(directory, profile_id)
        require(profile and profile.profile_id == profile_id)
        backend = Win32DesktopBackend()
        backend.window_binding = getattr(profile,"window_binding","")
        lease = desktop_target.WindowLease.capture(backend, profile.window_title_regex)
        if isinstance(ids, dict) and ids.get("api_source"):
            from .desktop_api import connect
            backend.desktop_connection = connect(directory.parent, profile_id, lease)
        if not isinstance(ids,dict) and backend.window_binding:
            backend.observe_disabled_labels=True
            # On a legacy rediscovery only the user-selected, fully labelled
            # visible fields can be mapped. The subsequent check requires the
            # entire original baseline and the exact one-row addition.
            from .desktop_adapter import control_kind, _pair_neighbor_label
            controls = backend.inspect_controls(lease.hwnd)
            labelled = {}
            for n in controls:
                if control_kind(n.class_name)=="edit" and n.control_id.isdigit() and n.evidence_role!="tabular":
                    key = _label(_pair_neighbor_label(n,controls) or "")
                    if key:
                        labelled.setdefault(key,[]).append(int(n.control_id))
            # Rediscovery can omit disabled inputs from profile.controls. Resolve
            # against the actual window, not HWNDs from the old profile.
            record_keys={key:items[0] for key,items in labelled.items()
                         if key not in {"search","filter","find","lookup","query","搜索","筛选","查询","查找"}
                         and len(items)==1}
            require(len(record_keys)==len(ids))
            view=observe(lease,profile,list(record_keys.values()))
            order=[_label(h) for h in view.headers]
            require(len(set(order))==len(ids) and set(order)==set(record_keys))
            ids=[record_keys[h] for h in order]

        return observe(lease,profile,ids)
    except Exception as exc:
        logger.warning("Desktop review unavailable (%s)", type(exc).__name__)
        return None


def candidate(lease, profile, bindings, inputs):
    try:
        return baseline(lease, profile, bindings, inputs)
    except Refused as exc:
        if str(exc) == "ALREADY_PRESENT":
            raise desktop_target.WindowRefused("REVIEW_REQUIRED", "列表已有相同记录，已阻止重复填写。") from exc
    except Exception as exc:
        logger.info("Desktop register unavailable (%s)", type(exc).__name__)
    return None
