"""Desktop re-review. Only the window is synthetic, including UIA value reads."""
import pytest

from test_br_desktop import Node, agent as agent, desktop, document as document, site as site, submit


@pytest.mark.parametrize("kind,label,value,expected", [
    ("winforms", "Amount", "63000", "PENDING_APPROVAL"),
    ("winforms", "Amount", "49999.99", "UNVERIFIED"),
    ("winforms", "Amount", "?", "INPUT_UNVERIFIED"),
    ("winforms", "Amount (incl. VAT)", "63000", "PENDING_APPROVAL"),
    ("normal", "Amount after tax", "50000", "PENDING_APPROVAL"),
    ("normal", "Invoice Amount (incl. VAT)", "50000", "PENDING_APPROVAL"),
    ("normal", "付款金额（增值税另计）", "50000", "PENDING_APPROVAL"),
])
def test_visible_risk_aliases_before_edits(site, document, monkeypatch, kind, label, value, expected):
    original = document.inspect_controls
    document.amount = value

    def controls(h):
        nodes = original(h)
        nodes[4].text = label
        if kind == "winforms":
            nodes[4].class_name = "WindowsForms10.STATIC.app.0.foo"
            nodes[5].class_name = "WindowsForms10.EDIT.app.0.foo"
        return nodes

    monkeypatch.setattr(document, "inspect_controls", controls)
    result = submit(site, {"Vendor": "new"})
    assert result["status"] == expected
    allowed = expected == "UNVERIFIED"
    assert document.saved == ([("Save", "new", value)] if allowed else [])
    assert document.edits == (["new"] if allowed else [])


@pytest.mark.parametrize("button,expected", [
    ("Next", "UNVERIFIED"), ("Save & Next", "PENDING_APPROVAL"),
    ("Next and Submit", "PENDING_APPROVAL"),
])
def test_hidden_risk_depends_on_matched_action(site, document, monkeypatch, button, expected):
    from packages.openjiuwen_legacy_mcp import desktop_tabs
    pages = {"Main": {"Amount": "200", "Vendor": "old"}, "Other": {"Amount": "63000"}}
    monkeypatch.setattr(desktop_tabs, "plan", lambda h, b, c, p, goal: desktop_tabs._plan(pages, "Main", 2, p, goal))
    document.button = button
    out = submit(site, {}, goal="Next")
    assert out["status"] == expected
    assert document.saved == ([(button, "old", "200")] if button == "Next" else [])


@pytest.mark.parametrize("ref", ["00708", "00707", ""])
def test_uia_document_uses_real_value_as_identity(site, document, monkeypatch, ref):
    original = document.inspect_controls
    monkeypatch.setattr(document, "inspect_controls", lambda h: original(h)[:6] + [
        Node("uia:id", "uia:Edit", "Order No", (.25, .07, .35, .07))])
    monkeypatch.setattr(desktop, "_read_uia_values", lambda h, ids: {"uia:id": "00707"} if ids else {})
    monkeypatch.setattr(desktop.desktop_outcome, "context_business_id", lambda *_: "")
    out = submit(site, {"business_ref": ref} if ref else {})
    assert out["business_id"] == "00707"
    assert out["status"] == ("INPUT_UNVERIFIED" if ref == "00708" else "UNVERIFIED")
    assert len(document.saved) == int(ref != "00708")


@pytest.mark.parametrize("params,change", [
    ({}, "amount"), ({"Vendor": "new"}, "amount"), ({"Amount": "250"}, "vendor"), ({}, "hidden"),
])
def test_replay_binds_projected_fields_not_first_snapshot(site, document, monkeypatch, params, change):
    from packages.openjiuwen_legacy_mcp import desktop_tabs
    pages = {"Main": {"Amount": "200", "Vendor": "old"}, "Other": {"客户": "甲"}}
    if change == "hidden":
        monkeypatch.setattr(desktop_tabs, "plan",
                            lambda h, b, c, p, goal: desktop_tabs._plan(pages, "Main", 2, p, goal))
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(
        labels=frozenset({"POSTED 00707 | ok"}) if document.saved else frozenset()))
    first = submit(site, params)
    repeat = submit(site, params)
    assert first["save_verified"] and repeat["idempotent_replay"] and repeat["save_verified"]
    assert first["action_id"] == repeat["action_id"]
    if change == "hidden":
        pages["Other"]["客户"] = "乙"
    else:
        setattr(document, change, "83000" if change == "amount" else "B")
    conflict = submit(site, params)
    assert conflict["status"] == "REVIEW_REQUIRED" and not conflict["save_verified"]
    assert not conflict.get("audit_sha256") and not conflict["idempotent_replay"]
    assert len(document.saved) == 1 and document.edits == list(params.values())


@pytest.fixture
def frequency_window(agent, document, monkeypatch):
    before = document.inspect_controls

    def controls(hwnd):
        nodes = before(hwnd)
        nodes[4].text = "Carrier Freq (MHz)"
        return nodes

    monkeypatch.setattr(document, "inspect_controls", controls)
    monkeypatch.setattr(document, "_get_process_name", lambda pid: "python.exe", raising=False)
    monkeypatch.setattr(document, "find_window", lambda *_: (1, "LegacySim Studio 2004", (0, 0, 320, 200)))
    monkeypatch.setattr(agent, "_window_pid", lambda _: 7)
    return document


@pytest.mark.parametrize("field", ["carrier_freq", "carrier_freq_mhz", "Carrier Freq (MHz)"])
@pytest.mark.parametrize("value,needs_approval", [
    ("9999.99", False), ("10000", True), ("-10000", True), ("24000", True),
])
def test_registered_limit_follows_resolved_control(site, frequency_window, field, value, needs_approval):
    win = frequency_window
    out = submit(site, {field: value}, profile="legacy-desktop-engineering")
    if needs_approval:
        assert out["status"] == "PENDING_APPROVAL" and out["interrupt_id"]
        assert not win.edits and not win.saved
        assert site.decide(out["interrupt_id"]).json()["status"] == "UNVERIFIED"
        assert site.decide(out["interrupt_id"]).status_code == 409
    else:
        assert out["status"] == "UNVERIFIED"
    assert win.edits == [value] and win.saved == [("Save", "old", value)]


def test_existing_profile_limit_is_checked_even_without_parameters(site, frequency_window):
    win = frequency_window
    win.amount = "24000"
    out = submit(site, {}, profile="legacy-desktop-engineering")
    assert out["status"] == "PENDING_APPROVAL" and not win.edits and not win.saved


def test_non_numeric_profile_field_cannot_be_approved(site, frequency_window):
    win = frequency_window
    result = submit(site, {"carrier_freq": "unknown"}, profile="legacy-desktop-engineering")
    assert result["status"] == "INPUT_UNVERIFIED" and not win.saved and not win.edits


@pytest.mark.parametrize("receipts,release", [
    ({"POSTED 00707 | A"}, True),
    ({"已保存 #12 · 00707 · 终审通过"}, True),
    ({"POSTED OTHER | B"}, False),
    ({"已保存 #12 · OTHER · 终审通过"}, False),
    ({"POSTED OTHER | B", "保存成功", "POSTED 00707 | A"}, False),
    ({"POSTED 707 | A"}, False),
])
def test_wrong_receipt_cannot_release_next_order(site, document, monkeypatch, tmp_path, receipts, release):
    from types import SimpleNamespace
    from packages.openjiuwen_legacy_mcp import operation_store

    ticks = iter(range(1000))
    monkeypatch.setattr(desktop.desktop_outcome, "time",
                        SimpleNamespace(monotonic=lambda: next(ticks) / 10, sleep=lambda _: None))

    def observe(*args):
        # The authoritative document is in the scanned form. This receipt reader
        # only reports labels, so it cannot independently supply the expected ID.
        labels = [set(), receipts, {"POSTED 00708 | B"}][len(document.saved)]
        return desktop.desktop_outcome.Observation(labels=frozenset(labels))

    monkeypatch.setattr(desktop.desktop_outcome, "observe", observe)
    first = submit(site, {"Vendor": "A"})
    key = ("local", "desktop:demo", "EXECUTE", "00707")
    state = operation_store.inspect_operation(tmp_path / "web_requests.db", key)["state"]
    document.number = "00708"
    second = submit(site, {"Vendor": "B"})
    if release:
        assert first["save_verified"] and second["save_verified"] and state == "VERIFIED"
        assert document.edits == ["A", "B"] and len(document.saved) == 2
    else:
        assert not first["save_verified"] and state == "UNVERIFIED"
        assert second["status"] == "REVIEW_REQUIRED" and not second["save_verified"]
        assert document.edits == ["A"] and document.saved == [("Save", "A", "200")]
