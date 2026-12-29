import pytest
from types import SimpleNamespace as NS
from packages.openjiuwen_legacy_mcp.desktop_target import WindowLease, WindowRefused
from packages.openjiuwen_legacy_mcp.desktop_flow import Route, Step, parse_steps
from test_window_identity import Desktop


def test_workflow_requires_explicit_order_and_scope():
    for bad in ([],[{"target":"child","goal":"显示"}],[{"target":"current","goal":""}],
                [{"goal":"付款","approved":True}],[{"goal":"提交","params":{"ID":123}}]):
        with pytest.raises(ValueError):
            parse_steps(bad)
    assert parse_steps([{"goal":"保存","params":{"ID":"0012"}}])[0].params["ID"]=="0012"


def test_route_requires_verified_transition_and_owner():
    desk=Desktop()
    lease=WindowLease.capture(desk,'订单 A')
    route=Route(lease)
    response={"status":"WINDOW_OPENED","next_window":"订单 B"}
    child=Step(goal="填写",target="child")
    desk.owner_handle=lambda hwnd:1234
    with pytest.raises(WindowRefused):
        route.advance(child,response)
    desk.owner_handle=lambda hwnd:10
    assert route.advance(child,response).hwnd==20
    with pytest.raises(WindowRefused):
        route.advance(Step(goal="保存",target="parent"),{"status":"FAILED"})
    assert route.advance(Step(goal="保存",target="parent"),{"status":"BACKFILLED","next_window":"订单 A"}).hwnd==10


def test_stopping_at_unverified_or_pending_action():
    desk=Desktop()
    route=Route(WindowLease.capture(desk,"订单 A"))
    for status in ("UNVERIFIED","PENDING_APPROVAL","FAILED","COMPLETED","CANCELLED","DRY_RUN"):
        with pytest.raises(WindowRefused):
            route.advance(Step(goal="提交"),dict(status=status))


def test_nested_steps_require_the_live_registered_root_and_every_ownership_edge():
    from packages.openjiuwen_legacy_mcp import desktop_flow as flow, desktop_session
    desk = Desktop()
    desk.windows.append((30, "明细", (0, 0, 800, 600)))
    desk._get_process_name = lambda _: "example.exe"
    owners = {30:20, 20:10}
    desk.owner_handle = lambda h: owners.get(h, 0)
    profile = NS(executable_name="example.exe", window_title_regex="^订单 A$", window_binding="")
    route = Route(WindowLease.capture(desk, profile.window_title_regex))
    for name in ("订单 B", "明细"):
        route.advance(Step(goal="查看", target="child"), {"status":"WINDOW_OPENED", "next_window": name})
    desk.disabled = {10, 20}
    def identity():
        return desktop_session.application(desk, 123, "明细", profile)
    with pytest.raises(WindowRefused):
        identity()
    token = flow.bound_step.set((route.stack[-1], ""))
    try:
        with flow.verified_owners(route):
            assert identity() == "program:example.exe"
            owners[20] = 99
            with pytest.raises(WindowRefused):
                identity()
            owners[20] = 10
            desk.windows = [w for w in desk.windows if w[0] != 10]
            with pytest.raises(WindowRefused):
                identity()
    finally:
        flow.bound_step.reset(token)
    with pytest.raises(WindowRefused):
        identity()
