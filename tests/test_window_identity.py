import pytest
from types import SimpleNamespace as Node
from packages.openjiuwen_legacy_mcp.desktop_auto_agent import DesktopAutoAgent
from packages.openjiuwen_legacy_mcp.desktop_target import WindowLease, WindowRefused


class Desktop:
    def __init__(self):
        self.windows = [(20,"订单 B",(0,0,800,600)), (10,"订单 A",(5,5,800,600))]
        self.disabled=set()

    def matching_windows(self,pattern):
        import re
        return [win for win in self.windows if re.search(pattern,win[1])]

    def window_usable(self,hwnd):
        return hwnd not in self.disabled

    def window_process_id(self,hwnd):
        return 123


def test_ambiguous_and_disabled_do_not_bind():
    desk=Desktop()
    with pytest.raises(WindowRefused,match="多个"):WindowLease.capture(desk,"订单")
    desk.disabled.add(10)
    with pytest.raises(WindowRefused,match="禁用"):WindowLease.capture(desk,"订单 A")
    assert WindowLease.capture(desk,"订单 B").hwnd==20


def test_lease_rechecks_process_page_and_modal_before_actions():
    desk=Desktop()
    lease=WindowLease.capture(desk,"订单 A")
    lease.check()
    desk.disabled.add(10)
    with pytest.raises(WindowRefused):lease.check()
    desk.disabled.clear()
    desk.window_process_id=lambda hwnd:198
    with pytest.raises(WindowRefused):lease.check()


@pytest.mark.asyncio
async def test_auto_agent_stops_before_inspection_on_conflict(tmp_path):
    desk=Desktop()
    agent=DesktopAutoAgent(backend=desk,skills_root=tmp_path/'skills')
    for key,expected in [('订单','WINDOW_AMBIGUOUS'),('订单 A','WINDOW_BLOCKED')]:
        desk.disabled={10}
        r=await agent.auto_run(title_regex=key,params={'订单号':'123'},goal='保存',approved=True)
        assert r.status==expected and not r.fields_updated and not r.button_clicked
