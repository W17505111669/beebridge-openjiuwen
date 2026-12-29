from types import SimpleNamespace
import pytest
from packages.openjiuwen_legacy_mcp import demonstration_native as native
from test_desktop_demonstration import child, returned


@pytest.mark.parametrize("fault",["none","same_child","foreign","missing_event","unknown_event","unsafe","replaced"])
def test_child_destroyed_during_read_requires_original_parent_and_both_events(monkeypatch,fault):
    root=SimpleNamespace(pid=42,hwnd=10,title="发运单 A",enabled=True,owner=0)
    dock=SimpleNamespace(pid=42,hwnd=20,title="承运登记 A",enabled=True,owner=10)
    obj=native.Native.__new__(native.Native)
    obj._root=root
    obj._child=dock
    obj._practice=SimpleNamespace(pid=42,pattern=r"^(发运单|承运登记) A$")
    obj._reader=SimpleNamespace(window_process_id=lambda h:42 if h in (10,20) else 41,
        windows=lambda: windows,edits={10:{1:"承运商",2:"运单号"}},buttons={20:{22:"900"}})
    obj._user=SimpleNamespace(IsWindow=lambda h:fault in ("same_child","replaced"))
    obj._active=True
    obj._last_hwnd=20
    obj._failure=False
    obj._pending=[]
    obj._refresh=0
    obj._cache=child()
    obj._foreground=lambda: fg
    obj._identity=lambda:None
    obj._pump=lambda:None
    fg=20
    windows=[root,dock]
    reads=[]
    def observe(_,h,kind):
        nonlocal fg,windows
        reads.append(kind)
        if kind=="carrier":
            fg=30 if fault=="foreign" else 10
            windows=[root] if fault!="same_child" else [root,dock]
            obj._pending.append((native._VALUE,1))
            if fault!="missing_event":
                obj._pending.append((native._VALUE,2))
            if fault=="unknown_event":
                obj._pending.append((native._INVOKED,99))
            raise native.DemoError("unsafe" if fault=="unsafe" else "target")
        return returned()
    monkeypatch.setattr(native.desktop_transition,"observe",observe)
    if fault=="none":
        assert obj.sample("carrier")== (returned(),{"shipment"})
        assert reads==["carrier","shipment"]
    else:
        with pytest.raises(native.DemoError):
            obj.sample("carrier")


@pytest.mark.parametrize("fault",["none","other","duplicate","no_event","wrong_owner","foreground"])
def test_child_created_during_scan_needs_unique_owner_and_events(monkeypatch,fault):
    from test_desktop_demonstration import blank
    root=SimpleNamespace(pid=42,hwnd=10,title="发运单 A",enabled=True,owner=0)
    dock=SimpleNamespace(pid=42,hwnd=20,title="承运登记 A",enabled=True,owner=3 if fault=="wrong_owner" else 10)
    obj=native.Native.__new__(native.Native)
    obj._root=root
    obj._child=None
    obj._practice=SimpleNamespace(pid=42,pattern=r"^(发运单|承运登记) A$")
    obj._reader=SimpleNamespace(window_process_id=lambda h:42,windows=lambda:windows,
        edits={10:{},20:{1:"承运商",2:"运单号"}},buttons={10:{22:"901"}})
    obj._active=True
    obj._last_hwnd=10
    obj._failure=False
    obj._pending=[]
    obj._refresh=0
    obj._cache=blank()
    obj._foreground=lambda: fg
    obj._identity=lambda:None
    obj._pump=lambda:None
    fg=10
    windows=[root]
    def observe(_,h,kind):
        nonlocal fg,windows
        if kind=="open":
            fg=30 if fault=="other" else 20
            windows=[root,dock]
            if fault!="no_event":
                obj._pending.append((native._SHOW,20))
            if fault=="foreground":
                obj._pending.append((native._FOREGROUND,999))
            if fault=="duplicate":
                obj._pending.extend([(native._INVOKED,22)]*2)
            return blank()
        return child()
    monkeypatch.setattr(native.desktop_transition,"observe",observe)
    if fault=="none":
        assert obj.sample("open")== (child(),{"carrier"})
    else:
        with pytest.raises(native.DemoError):
            obj.sample("open")


def test_short_lived_foreign_activation_rejected_even_after_disappearance():
    obj=native.Native.__new__(native.Native)
    obj._failure=False
    obj._pending=[(native._FOREGROUND,99)]
    obj._reader=SimpleNamespace(edits={10:{}})
    with pytest.raises(native.DemoError):
        obj._signals("open","open",10)


def test_event_delivered_during_native_read_needs_a_coherent_sample(monkeypatch):
    from dataclasses import replace
    from test_desktop_demonstration import blank
    root=native.desktop_outcome.Window(10,42,"发运单 A",0,True)
    obj=native.Native.__new__(native.Native)
    obj._root=root
    obj._child=None
    obj._practice=SimpleNamespace(pid=42,pattern="^(发运单|承运登记) A$")
    obj._reader=SimpleNamespace(window_process_id=lambda h:42,windows=lambda:[root],edits={10:{11:"发运单号"}})
    obj._active=True
    obj._last_hwnd=10
    obj._failure=False
    obj._pending=[]
    obj._refresh=0
    obj._cache=blank()
    obj._foreground=lambda:10
    obj._identity=lambda:None
    obj._pump=lambda:None
    changed=replace(blank(),fields=blank().fields|{"发运单号":"digest"})
    samples=iter([blank(),changed])
    def observe(*args):
        obj._pending.append((native._VALUE,11))
        return next(samples)
    monkeypatch.setattr(native.desktop_transition,"observe",observe)
    assert obj.sample("open")== (changed,{"发运单号"})


@pytest.mark.parametrize("case",["closed","detached","hidden","foreign","other_title","replacement"])
def test_closing_window_must_actually_be_destroyed(case):
    root=native.desktop_outcome.Window(10,42,"发运单 A",0,True)
    dock=native.desktop_outcome.Window(20,42,"承运登记 A",10,True)
    observed=native.desktop_outcome.Window(20,42,"other" if case=="other_title" else dock.title,
                                           99 if case=="foreign" else 0,True)
    obj=native.Native.__new__(native.Native)
    obj._root=root
    obj._child=dock
    obj._active=True
    obj._practice=SimpleNamespace(pattern="^(发运单|承运登记) A$")
    obj._user=SimpleNamespace(IsWindow=lambda _:case in {"detached","hidden"})
    obj._reader=SimpleNamespace(windows=lambda:[root,dock] if case=="replacement" else [root])
    if case=="closed":
        assert obj._family_snapshot("carrier",[root,observed])==([root],None)
    else:
        with pytest.raises(native.DemoError):
            obj._family_snapshot("carrier",[root] if case=="hidden" else [root,observed])
