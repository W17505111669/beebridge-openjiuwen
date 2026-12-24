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
    with pytest.raises(WindowRefused):route.advance(child,response)
    desk.owner_handle=lambda hwnd:10
    assert route.advance(child,response).hwnd==20
    with pytest.raises(WindowRefused):route.advance(Step(goal="保存",target="parent"),{"status":"FAILED"})
    assert route.advance(Step(goal="保存",target="parent"),{"status":"BACKFILLED","next_window":"订单 A"}).hwnd==10


def test_stopping_at_unverified_or_pending_action():
    desk=Desktop()
    route=Route(WindowLease.capture(desk,"订单 A"))
    for status in ("UNVERIFIED","PENDING_APPROVAL","FAILED","COMPLETED","CANCELLED","DRY_RUN"):
        with pytest.raises(WindowRefused):
            route.advance(Step(goal="提交"),dict(status=status))
