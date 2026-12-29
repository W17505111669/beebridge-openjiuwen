"""Offline desktop commit gates. The in-memory window records every save action."""
import io
import json

import pytest
from PIL import Image

from packages.openjiuwen_legacy_mcp import desktop_auto_agent as desktop
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode


@pytest.mark.parametrize("params,seen,want", [
    ({"Missing Panel": "TEMP888"}, {}, ["Missing Panel"]),
    ({"a": 1, "b": 2}, {"a": True}, ["b"]),
    ({"a": 1}, {"a": False}, ["a"]),
    ({"a": 1}, {"a": True}, []),
    ({}, {}, []),
])
def test_hold(params, seen, want):
    assert desktop.unconfirmed(params, seen) == want


class Window:
    def __init__(self):
        self.saved = []
        self.vendor = "old"
        self.read_only = False
        self.plan = []
        buf = io.BytesIO()
        Image.new("RGB", (320, 200), "white").save(buf, "PNG")
        self.image = buf.getvalue()

    def find_window(self, title_regex):
        return 1, "Demo", (0, 0, 320, 200)

    def inspect_controls(self, hwnd):
        return [
            DesktopControlNode("1", "Static", "Vendor", (.05, .20, .18, .07)),
            DesktopControlNode("2", "Edit", self.vendor, (.25, .20, .35, .07)),
            DesktopControlNode("3", "Button", "Save", (.45, .75, .18, .08)),
            DesktopControlNode("4", "Static", "new", (.05, .50, .20, .07)),
        ]

    def inspect_menu_tree(self, hwnd):
        return {"File > Export": 7}

    def capture_window_png(self, hwnd):
        return self.image, (0, 0, 320, 200)

    def set_control_text(self, hwnd, rx, ry, value):
        if not self.read_only:
            self.vendor = value

    def click_relative(self, hwnd, rx, ry):
        self.saved.append(("click", self.vendor))

    def post_menu_command(self, hwnd, menu_id):
        self.saved.append(("menu", self.vendor))


@pytest.fixture()
def agent(tmp_path, monkeypatch):
    window = Window()
    # The synthetic window belongs to an existing document even without a visible ID edit.
    read_document = desktop.desktop_outcome.context_business_id
    monkeypatch.setattr(desktop.desktop_outcome, "context_business_id",
                        lambda hwnd, backend: read_document(hwnd, backend) or "000013")
    agent = desktop.DesktopAutoAgent(backend=window, skills_root=tmp_path / "skills",
                                     audit_ledger=desktop.AuditLedger(tmp_path / "desktop_auto_audit.json"))

    async def plan(**kwargs):
        return window.plan

    monkeypatch.setattr(desktop, "extract_ocr_words_from_png", lambda png: [])
    monkeypatch.setattr(desktop, "_detect_canvas_regions", lambda *args: [(.2, .6, .2, .1)])
    monkeypatch.setattr(agent, "_plan_actions_with_llm", plan)
    monkeypatch.setattr(agent, "_window_pid", lambda hwnd: 0)
    monkeypatch.setattr(agent, "_visible_windows_for_pid", lambda pid: [])
    return agent


@pytest.mark.parametrize("goal", ["Save", "File > Export", "Submit"])
@pytest.mark.parametrize("params,readonly,missing", [
    ({"Missing Panel": "TEMP888"}, False, "Missing Panel"),
    ({"Vendor": "new", "Missing Panel": "TEMP888"}, False, "Missing Panel"),
    ({"Vendor": "new"}, True, "Vendor"),
])
async def test_missing_partial_or_stale_never_saves(agent, goal, params, readonly, missing):
    agent.backend.read_only = readonly
    result = await agent.auto_run(profile_id="demo", title_regex="Demo", goal=goal, params=params)
    assert agent.backend.saved == []
    assert result.status == "INPUT_UNVERIFIED"
    assert result.suggestions == [missing]
    assert result.step_timeline[-1]["status"] == "blocked"
    assert missing in result.message
    assert "TEMP888" not in json.dumps(result.to_dict())
    assert not result.fields_updated
    if goal == "File > Export":
        assert "子窗口" in result.message
    assert not agent.audit_ledger.list_bundles()


@pytest.mark.parametrize("goal,params,saved,coordinates", [
    ("Save", {}, [("click", "old")], False),
    ("Save", {"Vendor": "new"}, [("click", "new")], False),
    ("Submit", {}, [("click", "old")], True),
])
async def test_click_without_receipt_is_unverified(agent, goal, params, saved, coordinates, monkeypatch):
    # A click is not a receipt. No new visible status is exposed by this mock.
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *a: desktop.desktop_outcome.Observation(valid=False))
    result = await agent.auto_run(profile_id="demo", title_regex="Demo", goal=goal, params=params)
    assert result.status == "UNVERIFIED"
    assert agent.backend.saved == saved
    bundle, = agent.audit_ledger.list_bundles()
    assert bundle.outcome == "UNVERIFIED"
    assert bundle.idempotency_key == "DSK-" + result.run_id
    assert bundle.reconciliation_rate is None
    assert bundle.twin_verified is False
    assert bundle.evidence_v2["coordinate_verified"] is coordinates
    assert bundle.evidence_v2["twin_state"] == "NOT_RUN"


@pytest.mark.parametrize("action,target", [("click", "Save"), ("menu", "File > Export")])
@pytest.mark.parametrize("first_from_params", [True, False])
async def test_linked_input_clearing_first_edit_prevents_save(agent, monkeypatch, action, target, first_from_params):
    window = agent.backend
    window.city = ""
    original_inspect = window.inspect_controls

    def inspect(hwnd):
        return original_inspect(hwnd)[:3] + [
            DesktopControlNode("4", "Static", "City", (.05, .50, .18, .07)),
            DesktopControlNode("5", "Edit", window.city, (.25, .50, .35, .07)),
        ]

    def edit(hwnd, rx, ry, value):
        if ry < .4:
            window.vendor = value
        else:
            window.city = value
            window.vendor = ""

    monkeypatch.setattr(window, "inspect_controls", inspect)
    monkeypatch.setattr(window, "set_control_text", edit)
    actions = [
        {"action": "set_text", "target": "Vendor", "value": "new"},
        {"action": "set_text", "target": "City", "value": "Paris"},
        {"action": action, "target": target, "value": ""},
    ]
    window.plan = actions[1:] if first_from_params else actions
    params = {"Vendor": "new"} if first_from_params else {}
    result = await agent.auto_run(profile_id="demo", title_regex="Demo", goal="qwx", params=params)
    assert window.city == "Paris"
    assert window.saved == []
    assert result.status == "INPUT_UNVERIFIED"
    assert result.suggestions == ["Vendor"]
    assert result.readback_verified == {"Vendor": False, "City": True}


async def test_plan_never_executes_save_twice(agent, monkeypatch):
    receipts = iter([desktop.desktop_outcome.Observation(),
                     desktop.desktop_outcome.Observation(labels=frozenset({"保存成功"})),
                     desktop.desktop_outcome.Observation(labels=frozenset({"保存成功"}))])
    monkeypatch.setattr(desktop.desktop_outcome, "observe", lambda *a: next(receipts))
    agent.backend.plan = [{"action": "click", "target": "Save", "value": ""}] * 2
    result = await agent.auto_run(profile_id="demo", title_regex="Demo", goal="qwx", params={})
    assert result.status == "COMPLETED"
    assert agent.backend.saved == [("click", "old")]


@pytest.mark.parametrize("action,target", [("click", "Save"), ("menu", "File > Export")])
@pytest.mark.parametrize("failure", ["stale", "unmatched", "overwrite", "missing_param", "out_of_order"])
async def test_plan_cannot_commit_after_failed_edit(agent, action, target, failure):
    agent.backend.read_only = failure == "stale"
    params = {"Vendor": "original"} if failure == "overwrite" else {}
    edits = [{"action": "set_text", "target": "Vendor", "value": "new"}]
    if failure == "unmatched":
        edits.append({"action": "set_text", "target": "Missing Panel", "value": "TEMP888"})
    if failure == "missing_param":
        params = {"Missing Panel": "TEMP888"}
        edits = []
    agent.backend.plan = [*edits, {"action": action, "target": target, "value": ""}]
    if failure == "out_of_order":
        agent.backend.plan.reverse()
    result = await agent.auto_run(profile_id="demo", title_regex="Demo", goal="qwx", params=params)
    assert agent.backend.saved == []
    assert result.status == "INPUT_UNVERIFIED"
    assert result.suggestions == ["Missing Panel" if failure in {"unmatched", "missing_param"} else "Vendor"]


@pytest.mark.parametrize("resume", [False, True])
async def test_direct_and_approved_run_both_report_block_once(agent, monkeypatch, tmp_path, resume):
    from apps.ops_console.backend import api, execution_service
    from apps.ops_console.backend.event_bus import ConsoleEventBus
    from apps.ops_console.backend.routers import approvals, desktop as route
    from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer

    monkeypatch.setattr(api, "EVENT_BUS", ConsoleEventBus())
    monkeypatch.setattr(api, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(api, "CHECKPOINTER", PersistentInterruptCheckpointer(tmp_path / "cp.json", redis_url=""))
    monkeypatch.setattr(route, "DesktopAutoAgent", lambda **kwargs: agent)
    monkeypatch.setattr(desktop, "DesktopAutoAgent", lambda **kwargs: agent)
    # Missing fields are rejected before asking for approval. For the continuation
    # case expose a valid, high-value field, then fail the post-approval readback.
    if resume:
        inspect = agent.backend.inspect_controls

        def amount_form(hwnd):
            controls = inspect(hwnd)
            controls[0].text = "金额"
            return controls

        monkeypatch.setattr(agent.backend, "inspect_controls", amount_form)
        agent.backend.vendor = "10.00"
    result = await route.auto_run_desktop_app_api(route.DesktopAutoRunRequest(
        profile_id="demo", title_regex="Demo", goal="Save",
        params={"金额": "60000"} if resume else {"Missing Panel": "TEMP888"},
    ))
    if resume:
        assert result["status"] == "PENDING_APPROVAL"
        assert not agent.backend.saved and agent.backend.vendor == "10.00"
        agent.backend.read_only = True
        resumed = await approvals.resume_approval(
            result["interrupt_id"], api.ResumeRequest(decision="APPROVE"), approver_role="approver",
        )
        result = resumed["execution_result"]
    assert agent.backend.saved == []
    assert result["status"] == "INPUT_UNVERIFIED"
    events = [ev for ev in api.EVENT_BUS.history if ev["event_type"] in ("run_failed", "run_completed")]
    assert [ev["event_type"] for ev in events] == ["run_failed"]
    assert events[0]["data"]["status"] == result["status"]
    assert events[0]["data"]["run_id"] == result["run_id"]
    rows = execution_service.list_run_history("demo")
    assert [row["status"] for row in rows].count("INPUT_UNVERIFIED") == 1
    assert rows[0]["suggestions"] == result["suggestions"]
