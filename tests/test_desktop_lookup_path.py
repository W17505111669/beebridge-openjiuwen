"""Bound read-only drill-down and pagination on an isolated desktop."""
import pytest
from tests.test_cold_lookup import routed
from tests.test_nocode import Surface,control


def multi(tmp_path,monkeypatch,defect=""):
    c=routed(tmp_path,monkeypatch)
    before=Surface.scan
    restart=Surface.restart
    press=Surface.perform_button
    def restore(self):
        restart(self)
        self.page=0
    def go(self,key,role,**options):
        if key=="view":
            press(self,key,role,**options)
            self.page=1
        else:
            assert key in ("details","next") and role in ("lookup","page")
            assert options["gate"].started and not options["stopped"]()
            options["trace"].append("click")
            self.events.append((key,""))
            self.page+=1
    def scan(self):
        screen=before(self)
        if not self.viewing:
            return screen
        if self.page==1:
            buttons=[control("details","View register","button")]
            if defect=="duplicate":
                buttons.append(control("also","Show records","button"))
            if defect=="dirty":
                buttons.append(control("f","Filter",value="old"))
            if defect=="unsafe":
                buttons=[control("s","Save","button")]
            return dict(title="Lists",controls=buttons,tables=[])
        table=screen["tables"][0]
        table["rows"]=[["A01" if self.page==2 or defect=="repeat" else "B02","Test"]]
        if defect=="changed" and self.page==3:
            table["headers"]=["Other","City"]
        button=control("next","Next page","button")
        button["enabled"]=self.page==2
        return dict(screen,controls=[] if defect=="missing_stop" and self.page>2 else [button])
    monkeypatch.setattr(Surface,"restart",restore)
    monkeypatch.setattr(Surface,"perform_button",go)
    monkeypatch.setattr(Surface,"scan",scan)
    return c


def test_opted_in_route_corroborates_pages_twice_and_returns_to_origin(tmp_path,monkeypatch):
    c=multi(tmp_path,monkeypatch)
    out=c.cmd("lookup",id="view",confirmed=True,follow=True)["state"]
    assert out["tables"][0]["rows"]==[["A01","Test"],["B02","Test"]]
    assert c.s.driver.events==[("view",""),("details",""),("next","")]*2
    assert not c.s.driver.viewing


@pytest.mark.parametrize("defect",["no_consent","repeat","duplicate","changed","unsafe","dirty","missing_stop"])
def test_never_promotes_partial_or_changed_pages(tmp_path,monkeypatch,defect):
    c=multi(tmp_path,monkeypatch,defect)
    flags={} if defect=="no_consent" else {"follow":True}
    with pytest.raises(ValueError):
        c.cmd("lookup",id="view",confirmed=True,**flags)
    assert not c.s.book and ("s","") not in c.s.driver.events
    if defect in ("no_consent","duplicate","dirty","unsafe"):
        assert ("details","") not in c.s.driver.events
