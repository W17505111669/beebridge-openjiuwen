"""Reproduce B-04/05 against a synthetic document, real policy and approval endpoints."""
import pytest

from test_desktop_hold import DesktopControlNode as Node
from test_audit_facts import cli_desktop as cli_desktop
from test_intent import agent as agent, site as site, desktop_router, desktop, api


@pytest.fixture
def document(monkeypatch, agent):
    monkeypatch.setattr(desktop_router, "DesktopAutoAgent", lambda **kw: agent)
    monkeypatch.setattr(desktop, "DesktopAutoAgent", lambda **kw: agent)
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    win = agent.backend
    win.number, win.amount, win.button, win.command = "00707", "200", "Save", 7
    win.extra, win.edits = [], []
    win.linked = False
    before = win.inspect_controls

    def inspect(hwnd):
        controls = before(hwnd)
        controls[2].text = win.button
        return controls + [
            Node("5", "Static", "Amount", (.05, .38, .18, .07)),
            Node("6", "Edit", win.amount, (.25, .38, .35, .07)),
            Node("7", "Static", "Order No", (.05, .07, .18, .07)),
            Node("8", "Edit", win.number, (.25, .07, .35, .07)),
            *win.extra,
        ]

    def edit(hwnd, rx, ry, value):
        win.edits.append(value)
        if ry < .32:
            win.vendor = value
        else:
            win.amount = value
        if win.linked:
            win.vendor = "B"

    monkeypatch.setattr(win, "inspect_controls", inspect)
    monkeypatch.setattr(win, "inspect_menu_tree", lambda _: {"File > Export": win.command})
    monkeypatch.setattr(win, "set_control_text", edit)
    monkeypatch.setattr(win, "click_relative", lambda *_: win.saved.append((win.button, win.vendor, win.amount)))
    return win


def submit(site, params, goal="Save", profile="demo"):
    return site.client.post("/api/desktop/auto-run", json={
        "title_regex": "Demo", "profile_id": profile, "goal": goal, "params": params,
    }).json()


@pytest.mark.parametrize("params", [{}, {"Vendor": "new"}])
@pytest.mark.parametrize("amount,expected", [
    ("49999.99", "UNVERIFIED"), ("50000", "PENDING_APPROVAL"), ("50000.01", "PENDING_APPROVAL"),
    ("63,000.00", "PENDING_APPROVAL"), ("unknown", "INPUT_UNVERIFIED"), ("", "INPUT_UNVERIFIED"),
])
def test_whole_visible_form_before_any_write(site, document, params, amount, expected):
    document.amount = amount
    out = submit(site, params)
    assert out["business_id"] == "00707"
    assert out["status"] == expected
    assert document.edits == (list(params.values()) if expected == "UNVERIFIED" else [])
    assert len(document.saved) == int(expected == "UNVERIFIED")


@pytest.mark.parametrize("change", ["vendor", "number", "amount", "button", "menu", "linked", "same"])
def test_each_effect_bound_after_approval(site, document, monkeypatch, change):
    if change == "amount":
        document.amount = "63000"
    params = {"Vendor": "new"} if change == "amount" else {"Amount": "63000"}
    out = submit(site, params, goal="File > Export" if change == "menu" else "Save")
    assert out["status"] == "PENDING_APPROVAL" and not document.edits and not document.saved
    claim = api.CHECKPOINTER.claim_approval

    async def after_claim(*a, **kw):
        record = await claim(*a, **kw)
        if change != "same":
            setattr(document, "command" if change == "menu" else change, {
                "vendor": "B", "number": "00708", "amount": "83000",
                "button": "Delete", "menu": 9, "linked": True,
            }[change])
        return record

    monkeypatch.setattr(api.CHECKPOINTER, "claim_approval", after_claim)
    result = site.decide(out["interrupt_id"])
    assert result.status_code in (200, 409)
    assert document.saved == ([("Save", "old", "63000")] if change == "same" else [])
    assert document.edits == (["63000"] if change in {"same", "linked"} else [])
    assert site.decide(out["interrupt_id"]).status_code == 409


@pytest.mark.parametrize("label,value", [("Freight", "20000"), ("Amount", "40000")])
def test_existing_and_planned_charges_checked_together(site, document, label, value):
    document.extra = [
        Node("9", "Static", label, (.05, .61, .18, .07)),
        Node("10", "Edit", value, (.25, .61, .35, .07), read_only=True),
    ]
    out = submit(site, {"Amount": "30000"})
    assert not document.edits and not document.saved
    assert out["status"] in {"INPUT_UNVERIFIED", "PENDING_APPROVAL"}


def test_readonly_incomplete_hidden_amount_cannot_be_signed_off(site, document, monkeypatch):
    from packages.openjiuwen_legacy_mcp import desktop_tabs

    pages = {"Main": {"Vendor": "old", "Amount": "200"}, "Other": {"Total": ""}}
    monkeypatch.setattr(desktop_tabs, "plan",
                        lambda h, b, c, p, goal: desktop_tabs._plan(pages, "Main", 2, p, goal))
    out = submit(site, {})
    assert not document.saved and not document.edits
    assert out["status"] == "INPUT_UNVERIFIED"


def test_second_edit_stops_on_first_unexpected_change(site, document):
    document.linked = True
    out = submit(site, {"Amount": "120", "Vendor": "new"})
    assert document.edits == ["120"] and not document.saved
    assert out["status"] == "INPUT_UNVERIFIED"


def test_exact_normal_replacement_preserves_low_risk(site, document):
    document.amount = "30000"
    out = submit(site, {"Amount": "35000"})
    assert out["status"] == "UNVERIFIED"
    assert document.edits == ["35000"]
    assert document.saved == [("Save", "old", "35000")]


def test_legacy_simulator_registered_high_and_low_paths_offline(site, monkeypatch, tmp_path):
    """Same request contract as the Win32 release test, only the target OS is replaced."""
    from test_desktop_hold import Window
    from packages.openjiuwen_legacy_mcp import operation_store as store

    class Simulator(Window):
        def __init__(self):
            super().__init__()
            self.values = ["SIM-2004-001", "QPSK", "2400.0", "18.5"]
            self.edits = []

        def _get_process_name(self, pid):
            return "python.exe" if pid == 7 else ""

        def find_window(self, title_regex):
            return 1, "LegacySim Studio 2004 — DSP Parameter Workbench [Standard Win32 UI]", (0, 0, 320, 200)

        def inspect_menu_tree(self, hwnd):
            return {}

        def inspect_controls(self, hwnd):
            controls = [Node("20", "Button", "Run & Save Simulation", (.05, .75, .30, .08))]
            for i, label in enumerate(["Simulation ID", "Signal Module", "Carrier Freq (MHz)", "SNR Threshold (dB)"]):
                y = .1 + i * .14
                controls.extend([Node(str(2*i), "Static", label, (.05, y, .18, .07)),
                                 Node(str(2*i+1), "Edit", self.values[i], (.25, y, .35, .07))])
            return controls

        def set_control_text(self, hwnd, rx, ry, value):
            self.edits.append(value)
            self.values[round((ry-.135)/.14)] = value

        def click_relative(self, hwnd, rx, ry):
            self.saved.append(tuple(self.values))

    win = Simulator()
    ledger = desktop.AuditLedger(tmp_path / "simulator_audit.json")
    app = desktop.DesktopAutoAgent(backend=win, audit_ledger=ledger, skills_root=tmp_path / "skills")
    monkeypatch.setattr(app, "_window_pid", lambda _: 7)
    monkeypatch.setattr(desktop, "extract_ocr_words_from_png", lambda _: [])
    monkeypatch.setattr(desktop_router, "DesktopAutoAgent", lambda **kw: app)
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(
        labels=frozenset({"POSTED AUTO-ZERO-01 | QPSK"}) if win.saved else frozenset()))

    def post(profile_id, params):
        return site.client.post("/api/desktop/auto-run", json={
            "title_regex": ".*LegacySim Studio 2004.*", "profile_id": profile_id,
            "goal": "运行仿真", "params": params,
        }).json()

    high = {"carrier_freq": "25000000", "business_ref": "SIM-2004-001"}
    assert post("", high)["status"] == "INPUT_UNVERIFIED"
    assert post("unregistered", high)["status"] == "REVIEW_REQUIRED"
    profile = "legacy-desktop-engineering"
    pending = post(profile, high)
    assert pending["status"] == "PENDING_APPROVAL" and pending["interrupt_id"]
    assert post("LEGACY_DESKTOP_ENGINEERING", high)["interrupt_id"] == pending["interrupt_id"]
    assert not win.edits and not win.saved
    low = {"case_token": "AUTO-ZERO-01", "carrier_freq": "3800.0", "snr": "26.0"}
    result = post(profile, low)
    assert result["status"] == "COMPLETED" and result["audit_sha256"]
    assert post("LEGACY_DESKTOP_ENGINEERING", low)["action_id"] == result["action_id"]
    assert win.saved == [("AUTO-ZERO-01", "QPSK", "3800.0", "26.0")]
    assert len(win.edits) == 3 and len(ledger.list_bundles()) == 1 and ledger.verify_audit_chain()
    db = tmp_path / "web_requests.db"
    key = ("local", "desktop:legacy-desktop-engineering", "EXECUTE", "AUTO-ZERO-01")
    assert store.inspect_operation(db, key)["state"] == "VERIFIED"


def test_prefilled_high_value_has_one_save_only_after_unchanged_approval(site, document):
    document.amount = "63000"
    result = submit(site, {})
    assert result["status"] == "PENDING_APPROVAL" and not document.edits and not document.saved
    assert site.decide(result["interrupt_id"]).json()["status"] == "UNVERIFIED"
    assert site.decide(result["interrupt_id"]).status_code == 409
    assert not document.edits and document.saved == [("Save", "old", "63000")]


async def test_unresolved_model_input_does_not_allow_partial_edits(agent, monkeypatch):
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *_: desktop.desktop_outcome.Observation(valid=False))
    agent.backend.plan = [
        {"action": "set_text", "target": "Vendor", "value": "B"},
        {"action": "set_text", "target": "Unknown", "value": "C"},
        {"action": "click", "target": "Save", "value": ""},
    ]
    result = await agent.auto_run(title_regex="Demo", profile_id="demo", goal="qwx", params={})
    assert result.status == "INPUT_UNVERIFIED" and "Unknown" in result.suggestions
    assert agent.backend.vendor == "old" and not agent.backend.saved


def test_document_and_explicit_business_reference_must_agree(site, document):
    result = submit(site, {"Vendor": "new", "business_ref": "000008"})
    assert result["status"] == "INPUT_UNVERIFIED"
    assert not document.edits and not document.saved


async def test_visible_grid_totals_reach_approval_including_multiple_rows(agent, monkeypatch):
    win = agent.backend
    controls = [
        Node("1", "Static", "数量", (.2, .1, .15, .03)),
        Node("2", "Static", "单价", (.4, .1, .15, .03)),
        Node("3", "Edit", "2", (.2, .16, .15, .03)),
        Node("4", "Edit", "15000", (.4, .16, .15, .03)),
        Node("5", "Edit", "1", (.2, .23, .15, .03)),
        Node("6", "Edit", "20000", (.4, .23, .15, .03)),
        Node("7", "Button", "Save", (.3, .75, .18, .08)),
    ]
    monkeypatch.setattr(win, "inspect_controls", lambda _: controls)
    result = await agent.auto_run(title_regex="Demo", profile_id="demo", goal="Save", params={})
    assert not win.saved and result.status == "PENDING_APPROVAL"


def test_cli_mcp_and_console_share_registered_target_and_action(site, cli_desktop, monkeypatch):
    import asyncio
    from contextlib import redirect_stdout
    from io import StringIO
    import json

    from packages.openjiuwen_legacy_mcp import mcp_server, operation_store
    from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer

    cli, win, _ = cli_desktop
    runtime = api.LEDGER.ledger_path.parent
    monkeypatch.setattr(api, "RUNTIME_DIR", runtime)
    monkeypatch.setattr(api, "CHECKPOINTER", PersistentInterruptCheckpointer(runtime / "interrupts.json", redis_url=""))
    monkeypatch.setattr(desktop.desktop_outcome, "context_business_id", lambda *_: "000013")
    folder = runtime / "desktop_profiles"
    folder.mkdir(parents=True)
    (folder / "demo_app.json").write_text(json.dumps({
        "profile_id": "demo-app", "display_name": "Demo", "window_title_regex": "^Demo$",
    }), encoding="utf8")
    params = {"Vendor": "A", "business_ref": "000013"}
    output = StringIO()
    with redirect_stdout(output):
        cli.main(["desktop-auto", "--profile-id", "demo-app", "--title-regex", "Demo",
                  "--goal", "Save", "--params", json.dumps(params)])
    first = json.loads(output.getvalue())
    assert first["status"] == "UNVERIFIED"
    server = mcp_server.create_official_mcp_server(gateway=mcp_server.BeeBridgeMCPGateway(
        runtime_dir=runtime, skills_root=api.SKILLS_ROOT, redis_url=""))
    body = dict(profile_id="DEMO_APP", title_regex="Demo", goal="Save", params=params)
    reply = asyncio.run(server.call_tool("desktop.auto_run", body))
    second = json.loads((reply[0] if isinstance(reply, tuple) else reply)[0].text)
    third = submit(site, params, profile="DeMo-ApP")
    assert first["action_id"] == second["action_id"] == third["action_id"]
    assert submit(site, params, profile="demo-old")["status"] == "REVIEW_REQUIRED"
    assert win.saved == [("click", "A")]
    with operation_store.transaction(runtime / "web_requests.db") as db:
        rows = db.execute("SELECT k,action_id FROM operations").fetchall()
    assert [(json.loads(k), action) for k, action in rows] == [
        (["local", "desktop:demo-app", "EXECUTE", "000013"], first["action_id"])]
