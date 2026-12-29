"""Receipt evidence must change after the click and survive a second read."""
from types import SimpleNamespace

import pytest

from packages.openjiuwen_legacy_mcp import desktop_auto_agent
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode


@pytest.mark.parametrize("status,event", [
    ("COMPLETED", "run_completed"), ("FAILED", "run_failed"),
    ("DRY_RUN", "run_unverified"), ("UNVERIFIED", "run_unverified"),
    ("AWAITING_CONFIRMATION", "run_unverified"),
])
@pytest.mark.parametrize("resume", [False, True])
async def test_status_and_business_reference_across_approval(monkeypatch, tmp_path, status, event, resume):
    from apps.ops_console.backend import api, execution_service
    from apps.ops_console.backend.event_bus import ConsoleEventBus
    from apps.ops_console.backend.routers import approvals, desktop
    from packages.openjiuwen_legacy_mcp.saga_checkpointer import PersistentInterruptCheckpointer

    monkeypatch.setattr(api, "RUNTIME_DIR", tmp_path)
    monkeypatch.setattr(api, "EVENT_BUS", ConsoleEventBus())
    monkeypatch.setattr(api, "CHECKPOINTER", PersistentInterruptCheckpointer(tmp_path / "cp.json", redis_url=""))
    monkeypatch.setenv("HIGH_AMOUNT_THRESHOLD", "925")
    thresholds = []

    async def run(**kw):
        thresholds.append(agent.high_amount_threshold)
        approved = kw["approved"]
        result = desktop_auto_agent.AutoDesktopRunResult(
            "child" if approved else "root", "PENDING_APPROVAL" if resume and not approved else status,
            "Window", "demo", 1, 2, 3, 0, button_clicked="Save", message="result",
            approval_context=dict(identity=["local", "desktop:demo", "EXECUTE", "000042"],
                                  plan_version="save", skill_version="demo", policy_version="test"),
        )

        if result.status == "PENDING_APPROVAL":
            from packages.openjiuwen_legacy_mcp import operation_store as store
            db = tmp_path / "web_requests.db"
            key = tuple(result.approval_context["identity"])
            assert store.reserve(db, key, "demo", root_run_id="root", action_id="pending") == "NEW"
            rec = await api.CHECKPOINTER.asuspend(
                run_id="root", idempotency_key="000042", tool_name="desktop.auto.demo",
                reason="test", risk_level="high", step_index=2, payload={
                    "app_type": "desktop", "intent": result.approval_context, "profile_id": "demo",
                    "business_id": "000042", "params": kw["params"], "write_phase": "PRE_SUBMIT",
                })
            result.interrupt_id = rec.interrupt_id
            result.action_id = "pending"
            store.suspend(db, key, "pending", {"status": result.status, "interrupt_id": rec.interrupt_id})
        return result

    agent = SimpleNamespace(auto_run=run, high_amount_threshold=None)
    monkeypatch.setattr(desktop, "DesktopAutoAgent", lambda **kw: agent)
    monkeypatch.setattr(desktop_auto_agent, "DesktopAutoAgent", lambda **kw: agent)
    out = await desktop.auto_run_desktop_app_api(desktop.DesktopAutoRunRequest(
        title_regex="Window", profile_id="demo", params={"申请单号": "000042"},
    ))
    if resume:
        assert out.get("save_verified") is False
        assert out.get("business_id") == "000042"
        resumed = await approvals.resume_approval(
            out["interrupt_id"], api.ResumeRequest(decision="APPROVE"), approver_role="approver",
        )
        assert resumed["status"] == status
        out = resumed["execution_result"]
    row, = execution_service.list_run_history("demo")
    terminal = api.EVENT_BUS.history[-1]
    assert terminal["event_type"] == event
    for item in (row, terminal["data"], out):
        assert item["status"] == status
        assert item.get("business_id") == "000042"
        assert item.get("idempotency_key") == ("DSK-child" if resume else "DSK-root")
        assert item.get("save_verified") is (status == "COMPLETED")
        assert item["button_clicked"] == "Save"
    assert row["root_run_id"] == "root"
    assert thresholds == ([925, 925] if resume else [925])


@pytest.mark.parametrize("before,after,want", [
    ("", ["提交中", "已保存 #1 订单"], "COMPLETED"),
    ("", ["保存成功", "校验失败"], "FAILED"),
    ("", ["同一单号已保存，重复写入已拦截。"], "FAILED"),
    ("", ["已拒绝保存，本次未写入。"], "FAILED"),
    ("", ["请确认提交？"], "AWAITING_CONFIRMATION"),
    ("", ["已保存 0 笔"], "UNVERIFIED"),
    ("", ["已1呆存#19876543210123456780行明细"], "UNVERIFIED"),
    ("", ["已提交，正在处理"], "UNVERIFIED"),
    ("", ["已保存 #0"], "UNVERIFIED"),
    ("", ["已保存 #2，等待审核"], "UNVERIFIED"),
    ("", ["已保存 #4，正在提交"], "UNVERIFIED"),
    ("", ["保存成功？"], "UNVERIFIED"),
    ("", ["保存成功，但校验未通过"], "FAILED"),
    ("", ["保存成功", ""], "UNVERIFIED"),
    ("已保存 #1", ["已保存 #1"], "UNVERIFIED"),
    ("", ["未保存成功"], "UNVERIFIED"),
    ("", ["Saved successfully"], "COMPLETED"),
    ("Ready", ["POSTED AUTO-ZERO-01 | base | 3800.0 MHz | SNR=26dB"], "COMPLETED"),
    ("POSTED OLD | previous", ["POSTED OLD | previous"], "UNVERIFIED"),
    ("POSTED OLD | previous", ["POSTED OLD | different details"], "UNVERIFIED"),
    ("", ["NOT POSTED X | test"], "UNVERIFIED"),
])
def test_only_stable_new_receipts(monkeypatch, before, after, want):
    from packages.openjiuwen_legacy_mcp import desktop_outcome as receipts

    def inspect(hwnd):
        text = sequence.pop(0) if sequence else after[-1]
        return [
            DesktopControlNode("1", "Static", text, (.1, .9, .3, .05)),
            DesktopControlNode("2", "Edit", "保存成功" if text else "", (.1, .1, .3, .05)),
        ]

    sequence = [before, *after]
    clock = iter(x / 10 for x in range(100))
    monkeypatch.setattr(receipts, "time", SimpleNamespace(monotonic=clock.__next__, sleep=lambda _: None))
    backend = SimpleNamespace(inspect_controls=inspect)
    baseline = receipts.observe(1, backend)
    state, reason = receipts.verify(1, backend, baseline)
    assert state == want
    assert reason


@pytest.mark.parametrize("params,reference", [
    ({"Code": "000042", "Vendor": "X"}, "000042"),
    ({"1行物料编码": "A", "业务编号": "B"}, "B"),
    ({"1行物料编码": "A"}, ""),
    ({"Document ID": "00001923456789123456789"}, "00001923456789123456789"),
    ({"Order_No": "00000000", "Code": "X"}, "00000000"),
    ({"发票号码": "001055"}, "001055"),
    ({"case_token": "AUTO-ZERO-01"}, "AUTO-ZERO-01"),
])
def test_preserve_reference_text(params, reference):
    from packages.openjiuwen_legacy_mcp.desktop_outcome import business_id

    assert business_id(params) == reference


def test_uia_reads_visible_status_not_editable_text_or_hidden_receipts(monkeypatch):
    from packages.openjiuwen_legacy_mcp import desktop_outcome, desktop_uia
    from contextlib import nullcontext

    def node(kind, name, children=(), hidden=False):
        return SimpleNamespace(ControlTypeName=kind, Name=name, GetChildren=lambda: children, IsOffscreen=hidden)

    root = node("WindowControl", "Window", [
        node("EditControl", "", [node("TextControl", "保存成功")]),
        node("TextControl", "已保存 #4", hidden=True),
        node("StatusBarControl", "", [node("TextControl", "校验失败")]),
    ])
    monkeypatch.setattr(desktop_uia, "auto", SimpleNamespace(
        UIAutomationInitializerInThread=nullcontext, ControlFromHandle=lambda hwnd: root,
    ))
    assert desktop_outcome._uia_labels(1) == {"校验失败"}


@pytest.mark.parametrize("ref", ["987654321012345678", "01E944A1F0FD"])
def test_small_status_glyphs_readable_after_input_masking(monkeypatch, ref):
    import io
    from PIL import Image, ImageDraw
    from packages.openjiuwen_legacy_mcp import desktop_outcome as receipts

    # Model the 20px glyphs on a 1807x1184 window with an editable field to the right.
    image = Image.new("RGB", (1807, 1184), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((330, 1090, 390, 1109), fill="black")
    draw.rectangle((1550, 1090, 1660, 1109), fill="black")
    data = io.BytesIO()
    image.save(data, "PNG")
    backend = SimpleNamespace(capture_window_png=lambda _: (data.getvalue(), None))
    nodes = [DesktopControlNode("1", "Edit", "保存成功", (.85, .91, .08, .04))]

    def read_footer(png, timeout_s):
        strip = Image.open(io.BytesIO(png))
        left, top, right, bottom = strip.convert("L").point(lambda p: 255 if p < 128 else 0).getbbox()
        assert right < strip.width / 2  # An editable value must not reach the reader.
        # Native recognition split 保 into two glyphs on the small masked strip.
        prefix = "已保存" if bottom - top >= 30 else "已1呆存"
        return [
            {"text": f"{prefix}#1{ref}", "rel_bbox": (.18, .33, .2, .14)},
            {"text": "已保存1笔", "rel_bbox": (.18, .62, .05, .14)},
        ]

    monkeypatch.setattr(receipts, "extract_ocr_words_from_png", read_footer)
    after = receipts.Observation(footer=receipts._footer(1, backend, nodes))
    before = receipts.Observation(footer=frozenset({"正在录入", "已保存0笔"}))
    assert receipts._classify(before, after) == ("COMPLETED", f"已保存#1{ref}".casefold())
    assert receipts._classify(after, after) is None
    assert receipts._classify(receipts.Observation(), after) is None
