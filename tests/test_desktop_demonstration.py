"""Shipping demonstrations only produce a redacted, unbound D1.4 draft."""
from dataclasses import replace
import json

import pytest

from packages.openjiuwen_legacy_mcp.desktop_transition import View
from packages.swarm_agents import plan_rules


HEAD = {"发运单号": "DEMO-0000137", "收货人": "仅供测试敏感标记", "收货地": "合成地址甲"}
CARRIER = {"承运商": "模拟物流", "运单号": "000000980712"}
FIELDS = {**HEAD, **CARRIER}
KEYS = ["shipment_no", "recipient", "city", "ship_open", "carrier", "tracking_no", "ship_apply"]


def blank():
    return View("open", "parent-id", "", "layout", dict.fromkeys(FIELDS, ""), {}, {},
                "button-id", "", "等待录入", "")


def child():
    return View("carrier", "child-id", "parent-id", "child-layout", dict.fromkeys(CARRIER, ""), {},
                blank().fields | HEAD, "apply-button", "layout", "等待录入", "等待录入")


def returned():
    return replace(blank(), kind="shipment", action="save-button", fields=FIELDS, notice="承运信息已带回，等待保存")


class Driver:
    """Substitute only the Win32 event source. Every sample goes through the recorder."""

    def __init__(self):
        self.view = self.initial = blank()
        self.active = True
        self.events = set()
        self.closed = False

    def start(self, tick):
        self.tick = tick

    def sample(self, kind):
        if not self.active:
            return None
        signals, self.events = self.events, set()
        return self.view, signals

    def close(self):
        self.closed = True

    def focus(self, active):
        self.active = active
        self.tick()

    def edit(self, name, value=None, *, event=True):
        value = FIELDS[name] if value is None else value
        self.view = replace(self.view, fields=self.view.fields | {name: value})
        if event:
            self.events.add(name)
        self.tick()

    def move(self, view, *, event=True):
        self.view = view
        if event:
            self.events.add(view.kind)
        self.tick()

    def advance(self, action):
        if action == "ship_open":
            self.move(child())
        elif action == "ship_apply":
            self.move(returned())
        else:
            self.edit(dict(zip(KEYS[:3] + KEYS[4:6], FIELDS, strict=False))[action])


@pytest.fixture
def demo(monkeypatch):
    from packages.openjiuwen_legacy_mcp import desktop_demonstration as d

    driver = Driver()
    monkeypatch.setattr(d, "Native", lambda _: driver)
    practice = d.Practice("qa-ship", "reviewed", 17301, 39111.12, "FormLabPro.exe")

    def start(mode="continuous"):
        r = d.Recorder(practice, mode=mode)
        driver.tick()
        return r

    return d, driver, start


def complete(demo):
    _, driver, start = demo
    r = start()
    for action in KEYS:
        driver.advance(action)
    assert r.status()["state"] == "review"
    return r


def test_continuous_requires_manual_save_declaration_and_new_input(demo, caplog):
    d, driver, start = demo
    r = start()
    driver.edit("发运单号", "TEMP-MARKER")
    for i, action in enumerate(KEYS):
        driver.advance(action)
        assert r.status()["expected"] == (KEYS[i + 1] if i < 6 else "")
    assert len(r.status()["steps"]) == 7
    assert [s["action"] for s in r.status()["steps"]] == [
        "fill", "fill", "fill", "ship_open", "fill", "fill", "ship_apply"
    ]
    for reviewed, save in [(True, False), (False, True), (1, True), (True, "yes")]:
        with pytest.raises(d.DemoError, match="review"):
            r.flow(reviewed=reviewed, declare_save=save)
    for wait in (0, 5, 30):
        flow = r.flow(reviewed=True, declare_save=True, wait_s=wait)
        assert flow.target == "" and flow.max_rows == 1
        assert [e.dest for e in flow.edges if e.when == "next"] == [n.id for n in flow.nodes[1:]]
        assert [i["code"] for i in plan_rules.validate(flow)["issues"]] == ["target_required"]
        report = json.dumps([r.status(), flow.model_dump()], ensure_ascii=False) + caplog.text
        for private in [*FIELDS.values(), "TEMP-MARKER", "parent-id", "child-id", "button-id", "qa-ship"]:
            assert private not in report
        flow.target = "rebound"
        assert plan_rules.validate(flow)["ok"]
        data = dict(shipment_no="000888", recipient="乙", city="南区", carrier="新物流", tracking_no="00123")
        steps = plan_rules.compile_desktop(flow, data)
        assert [s["wait_s"] for s in steps] == [0, wait, wait]
        assert [s["target"] for s in steps] == ["current", "child", "parent"]
        assert steps[0]["params"] == {"发运单号": "000888", "收货人": "乙", "收货地": "南区"}
        assert steps[1]["params"] == {"承运商": "新物流", "运单号": "00123"}
        assert steps[2]["params"] == steps[0]["params"]
    for invalid in (-1, 31, True, 2.5):
        with pytest.raises(d.DemoError):
            r.flow(reviewed=True, declare_save=True, wait_s=invalid)


def test_step_mode_requires_one_declaration_change_and_confirmation_at_a_time(demo):
    d, driver, start = demo
    driver.active = False
    r = start("step")
    for i, action in enumerate(KEYS):
        assert r.status()["state"] == "ready"
        assert r.status()["expected"] == action
        with pytest.raises(d.DemoError):
            r.command("arm", action="ship_save")
        assert r.command("arm", action=action)["state"] == "armed"
        driver.focus(True)
        assert r.status()["state"] == "recording"
        with pytest.raises(d.DemoError):
            r.command("confirm")
        driver.advance(action)
        assert not r.status()["steps"][-1]["confirmed"]
        driver.focus(False)
        assert r.status()["state"] == "confirm"
        assert len(r.status()["steps"]) == i + 1
        with pytest.raises(d.DemoError):
            r.flow(reviewed=True, declare_save=True)
        assert r.command("confirm")["steps"][-1]["confirmed"]
    assert r.status()["state"] == "review"
    assert r.flow(reviewed=True, declare_save=True).template == "shipping"


def test_step_cannot_skip_next_declaration(demo):
    _, driver, start = demo
    r = start("step")
    r.command("arm", action="shipment_no")
    driver.tick()
    driver.advance("shipment_no")
    driver.advance("recipient")
    assert r.status()["state"] == "blocked"


def test_focus_loss_requires_explicit_resume_and_identical_reacquisition(demo):
    _, driver, start = demo
    r = start()
    driver.advance("shipment_no")
    driver.focus(False)
    paused = r.status()
    assert paused["state"] == "paused" and paused["can_resume"]
    driver.focus(True)
    assert r.status() == paused
    r.command("resume")
    driver.tick()
    assert r.status()["state"] == "recording"
    assert r.command("pause")["state"] == "paused"
    driver.advance("recipient")
    r.command("resume")
    driver.tick()
    assert r.status()["state"] == "blocked"
    assert len(r.status()["steps"]) == 1


@pytest.mark.parametrize("at", [0, 1, 2, 3, 4, 5, 6])
def test_no_completion_after_missing_evidence(demo, at):
    d, driver, start = demo
    r = start()
    for action in KEYS[:at]:
        driver.advance(action)
    assert r.command("finish")["state"] == "blocked"
    for action in KEYS[at:]:
        driver.advance(action)
    assert len(r.status()["steps"]) == at
    with pytest.raises(d.DemoError):
        r.command("resume")
    with pytest.raises(d.DemoError):
        r.flow(reviewed=True, declare_save=True)


@pytest.mark.parametrize("issue", [
    "wrong-field", "missed-edit", "two-at-once", "secret", "owner", "child-content", "receipt",
    "different-order", "wrong-carrier", "missing-child", "missing-open-event", "missing-return-event",
])
def test_untrusted_samples_cannot_be_repaired_or_turned_into_a_flow(demo, issue):
    d, driver, start = demo
    r = start()
    if issue == "wrong-field":
        driver.advance("recipient")
    elif issue == "missed-edit":
        driver.edit("发运单号", event=False)
    elif issue == "two-at-once":
        driver.move(replace(blank(), fields=blank().fields | HEAD))
    elif issue == "secret":
        driver.move(replace(blank(), notice="密码和验证码-SECRET"))
    else:
        for action in KEYS[:3]:
            driver.advance(action)
        if issue == "owner":
            driver.move(replace(child(), owner="peer"))
        elif issue == "child-content":
            driver.move(replace(child(), fields=CARRIER))
        elif issue == "missing-child":
            driver.move(returned())
        elif issue == "missing-open-event":
            driver.move(child(), event=False)
        else:
            for action in KEYS[3:6]:
                driver.advance(action)
            if issue == "receipt":
                driver.move(replace(returned(), notice="已保存"))
            elif issue == "different-order":
                driver.move(replace(returned(), fields=FIELDS | {"发运单号": "同名另一单"}))
            elif issue == "missing-return-event":
                driver.move(returned(), event=False)
            else:
                driver.move(replace(returned(), fields=FIELDS | {"运单号": "980712"}))
    assert r.status()["state"] == "blocked" and "SECRET" not in str(r.status())
    for op in ("undo", "resume", "confirm", "arm", "split", "merge"):
        with pytest.raises(d.DemoError):
            r.command(op)
    with pytest.raises(d.DemoError):
        r.flow(reviewed=True, declare_save=True)


def test_grouping_is_lossless_and_never_crosses_actions_or_accepts_stale_edits(demo):
    d, _, _ = demo
    r = complete(demo)
    initial = r.status()
    initial["steps"][0]["fields"].clear()
    merged = r.command("merge", index=0, revision=initial["revision"])
    assert merged["steps"][0]["fields"] == ["shipment_no", "recipient"]
    assert merged["can_undo"] and merged["revision"] > initial["revision"]
    with pytest.raises(d.DemoError, match="stale"):
        r.command("split", index=0, revision=initial["revision"])
    with pytest.raises(d.DemoError, match="stale"):
        r.flow(reviewed=True, declare_save=True, revision=initial["revision"])
    for index in (1, 2, -1, True, 7):
        with pytest.raises(d.DemoError):
            r.command("merge", index=index)
    assert len(r.command("split", index=0)["steps"]) == 7
    assert r.command("undo")["steps"] == merged["steps"]
    assert len(r.command("undo")["steps"]) == 7
    assert r.command("discard")["steps"] == []
    assert r.status()["state"] == "discarded"
    with pytest.raises(d.DemoError):
        r.flow(reviewed=True, declare_save=True)


def test_expiry_clears_evidence_and_worker_failure_never_emits_details(demo, monkeypatch, caplog):
    d, driver, start = demo
    r = start()
    driver.advance("shipment_no")
    monkeypatch.setattr(d, "monotonic", lambda: 10**12)
    driver.tick()
    assert r.status()["reason"] == "timeout"
    assert r.status()["steps"] == []
    r.close()
    assert driver.closed


def test_native_failure_never_emits_details(demo, caplog):
    _, driver, start = demo
    r = start()

    def fail(kind):
        raise RuntimeError("SECRET-MARKER")

    driver.sample = fail
    driver.tick()
    assert r.status()["state"] == "blocked"
    assert "SECRET-MARKER" not in caplog.text + str(r.status())



def panel():
    from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode

    labels = {}
    nodes = []

    def add(number, cls, text, x, y, style):
        labels[number] = text
        nodes.append(DesktopControlNode(str(number + 80000), cls, "", (x, y, .15, .04), win_style=style,
                                       parent_id="199", native_id=str(number)))

    for i, label in enumerate(FIELDS):
        add(30000+2*i, "Static", label, .1, .12*i, 1342194304)
        add(1000+i, "Edit", FIELDS[label], .3, .12*i, 1342242944 if i < 3 else 1342179456)
    add(901, "Button", "登记承运商", .1, .8, 1342242827)
    add(902, "Button", "打开并行单", .3, .8, 1342242827)
    add(950, "Static", "等待录入", .1, .7, 1342177920)
    add(903, "Button", "验收记录", .5, .8, 1342242827)
    add(900, "Button", "保存发运单", .7, .8, 1342242827)
    return nodes, labels


@pytest.mark.parametrize("problem", [
    "password", "wrong-button", "unexpected-input", "hidden", "disabled", "unlabelled", "wrong-id",
    "wrong-role", "unknown-status", "same-label", "swapped-label", "unexpected-owner",
])
def test_complete_native_roles_are_checked_before_any_edit_is_read(problem):
    from packages.openjiuwen_legacy_mcp import demonstration_native as source

    nodes, labels = panel()
    if problem == "password":
        nodes[5].win_style |= 0x20
    elif problem == "wrong-button":
        labels[900] = "批准付款"
    elif problem == "unexpected-input":
        nodes.append(replace(nodes[1], native_id="1099"))
    elif problem == "hidden":
        nodes[3].visible = False
    elif problem == "disabled":
        nodes[5].enabled = False
    elif problem == "unlabelled":
        labels[30002] = "验证码"
    elif problem == "wrong-id":
        nodes[1].native_id = "1001"
    elif problem == "wrong-role":
        nodes[3].class_name = "ComboBox"
    elif problem == "unknown-status":
        labels[950] = "已自动保存"
    elif problem == "same-label":
        labels[30002] = "发运单号"
    elif problem == "swapped-label":
        nodes[0].rel_bbox, nodes[2].rel_bbox = nodes[2].rel_bbox, nodes[0].rel_bbox
    else:
        nodes[3].parent_id = "peer"

    def read(node):
        assert node.class_name != "Edit", "Accessed an unclassified field"
        return labels[int(node.native_id)]

    with pytest.raises(source.DemoError, match="unsafe"):
        source._mask_panel(nodes, False, read, b"test-id")


def test_only_ephemeral_field_comparisons_survive_a_native_sample():
    from packages.openjiuwen_legacy_mcp import demonstration_native as source

    def collect(salt):
        nodes, labels = panel()
        labels[1004] = ""
        source._mask_panel(nodes, False, lambda n: labels[int(n.native_id)], salt)
        for value in FIELDS.values():
            assert value not in repr(nodes)
        return [n.text for n in nodes if n.class_name == "Edit"]

    a = collect(b"same-session")
    assert a == collect(b"same-session")
    assert a[:-1] != collect(b"new-session")[:-1] and a[-1] == ""


def test_native_window_identity_requires_fresh_unique_root_and_matching_owner():
    from packages.openjiuwen_legacy_mcp import demonstration_native as source
    from packages.openjiuwen_legacy_mcp.desktop_outcome import Window

    root = Window(128, 991, "FormLab Pro · 发运单 A [W-unit]", 0, True)
    child_win = Window(129, 991, "FormLab Pro · 承运登记 A [W-unit]", 128, True)
    pattern = r"^FormLab Pro · (?:发运单|承运登记) A \[W-unit\]$"
    assert source._family([root, child_win], root, pattern) == child_win
    for windows in (
        [], [root, root], [replace(root, hwnd=500)], [replace(root, enabled=False)],
        [root, replace(child_win, owner=444)], [root, replace(child_win, pid=992)],
        [root, child_win, replace(root, hwnd=500)], [root, replace(child_win, title="登录")],
    ):
        with pytest.raises(source.DemoError):
            source._family(windows, root, pattern)
    with pytest.raises(source.DemoError):
        source._family([root], root, "^FormLab Pro · 发运单")


def test_untrusted_process_identity_stops_before_reading_native_controls(monkeypatch):
    from packages.openjiuwen_legacy_mcp import demonstration_native as source

    class Process:
        def create_time(self):
            return 39001.01

        def exe(self):
            return "FormLabPro.exe"

    monkeypatch.setattr(source.psutil, "Process", lambda _: Process())
    with pytest.raises(source.DemoError, match="target"):
        source.Native(source.Practice("qa-ship", "reviewed", 991, 39001.02, "FormLabPro.exe"))



def test_process_scoped_window_scan_pins_the_two_nonactivating_windows_input_indicators(monkeypatch):
    from types import SimpleNamespace
    from packages.openjiuwen_legacy_mcp import demonstration_native as source
    from packages.openjiuwen_legacy_mcp.desktop_outcome import Window

    app = Window(9, 221, "FormLab Pro · 发运单 A [W-unit]", 0, True)
    windows = {9: app, 10: Window(10, 221, "", 0, True), 11: Window(11, 221, "", 0, True)}
    names = {9: "WindowsForms10.Window.8", 10: "UAC_InputIndicatorOverlayWnd", 11: "UAC Input Indicator"}
    styles = {10: 136314888, 11: 134742056}
    monkeypatch.setattr(source.desktop_outcome, "_window", lambda h, _: windows[h])
    monkeypatch.setattr(source, "_enum", lambda _: list(windows))
    reader = object.__new__(source._Reader)
    reader.pid = 221
    reader._user32 = SimpleNamespace(IsIconic=lambda _: False, GetWindowLongW=lambda h, _: styles[h])
    reader._get_class_name = names.get
    reader.window_process_id = lambda _: 221
    assert reader.windows() == [app]
    for replaced in [replace(windows[11], title="登录"), replace(windows[11], owner=9)]:
        with monkeypatch.context() as patch:
            patch.setitem(windows, 11, replaced)
            with pytest.raises(source.DemoError):
                reader.windows()
    styles[11] = 0
    with pytest.raises(source.DemoError):
        reader.windows()
    styles[11] = 134742056
    del windows[10]
    with pytest.raises(source.DemoError):
        reader.windows()
