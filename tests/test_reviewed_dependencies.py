"""Conditional updates must be planned before a click and proven after it."""
from types import SimpleNamespace
import ctypes
import pytest

from packages.openjiuwen_legacy_mcp import desktop_dependencies as deps
from packages.openjiuwen_legacy_mcp import desktop_fields, desktop_outcome
from packages.openjiuwen_legacy_mcp.desktop_adapter import DesktopControlNode as Node
from packages.openjiuwen_legacy_mcp.desktop_target import WindowRefused
from test_desktop_hold import agent as agent
from packages.openjiuwen_legacy_mcp.desktop_dependencies import Field


EMPLOYEE = (
    Field("调入部门", "combo", ("研发中心", "质检部", "生产一部")),
    Field("姓名"), Field("工作模式", "radio", ("驻场", "混合", "远程")),
    Field("员工编号"), Field("领用设备", "check"), Field("生效日期"),
    Field("资产编号", when=("领用设备", "true")), Field("开通门禁", "check"),
    Field("门禁区域", "combo", ("研发区", "工厂区", "全园区"), ("开通门禁", "true")),
    Field("调动说明", "memo"), Field("来源", "readonly"),
)
TRANSFER = (
    Field("单据编号"), Field("支付渠道", "combo", ("银行", "电子券", "线下")), Field("对方单位"),
    Field("银行流水", when=("支付渠道", "银行")), Field("券编号", when=("支付渠道", "电子券")),
    Field("金额"),
)


def test_missing_or_unrelated_never_inherits_permission():
    layout = TRANSFER
    base = {"单据编号":"X", "支付渠道":"银行", "对方单位":"样例", "金额":"24.00"}
    for extra in ({},{"银行流水":""},{"券编号":"wrong"},{"银行流水":"1","附加费":"2"},
                  {"银行流水":"1","券编号":"3"},{"银行流水":"1","支付渠道":"BANK"}):
        with pytest.raises(WindowRefused):
            deps.validate_request(layout, base | extra)
    deps.validate_request(layout, base | {"银行流水":"0001"})


@pytest.mark.parametrize("first,second",[("领用设备","开通门禁"),("开通门禁","领用设备")])
def test_two_separate_approved_reveals(first,second):
    old = {"调入部门":"","姓名":"","工作模式":"驻场","员工编号":"","领用设备":"false",
           "生效日期":"","开通门禁":"false","调动说明":"","来源":"调配中心"}
    one = deps.next_values(EMPLOYEE,old,first,"true")
    assert len(one) == len(old)+1
    two = deps.next_values(EMPLOYEE,one,second,"true")
    assert two == old | {"开通门禁":"true","领用设备":"true","资产编号":"","门禁区域":""}
    assert deps.next_values(EMPLOYEE,two,"工作模式","混合")==two | {"工作模式":"混合"}
    assert old["工作模式"]=="驻场" and "资产编号" not in old


@pytest.mark.parametrize("value",["未登记","",False])
def test_invalid_future_combo_is_rejected_before_reveal(value):
    request = {"调入部门":"生产一部","姓名":"样例","工作模式":"混合","员工编号":"004","领用设备":True,
               "生效日期":"2026-12-23","开通门禁":True,"调动说明":"练习","资产编号":"LT","门禁区域":value}
    with pytest.raises(WindowRefused):
        deps.validate_request(EMPLOYEE,request)


def test_hiding_provided_or_old_inputs_is_not_allowed():
    old = {"单据编号":"","支付渠道":"银行","对方单位":"","金额":"","银行流水":"0001"}
    with pytest.raises(WindowRefused):
        deps.next_values(TRANSFER,old,"支付渠道","电子券")


def test_only_approved_environments_can_rebind():
    # No trusted native environment, even when a caller claims the right caption.
    controls=[SimpleNamespace(evidence_role="",text="基准 · 逐格标签",native_id="",class_name="Static")]
    assert deps.plan(controls,None,{},[],None) is None


class Channel:
    """Synthetic app that replaces its controls when the channel changes."""
    def __init__(self, fault):
        self.fault = fault
        self.form = {"单据编号":"", "支付渠道":"线下", "对方单位":"", "金额":""}
        self.writes = []
        self.options = ["银行","电子券","线下"]
        self.controls = {}
        self.generation = 0

    def inspect(self, _):
        changed = bool(self.generation)
        board = "8" if changed and self.fault=="parent" else "7"
        selector = "调整次序" if changed and self.fault=="scene" else "基准 · 逐格标签"
        nodes = [
            Node("6","ComboBox",selector,(.5,.01,.2,.05),parent_id="5",read_only=True,
                 evidence_role="" if self.fault=="unreviewed" else "environment"),
            Node(board,"WindowsForms10.Window.8","",(.01,.08,.9,.91),parent_id="1"),
        ]
        for i,name in enumerate(self.form):
            handle = str(100+self.generation*20+2*i)
            value = self.form[name]
            combo = name=="支付渠道"
            shown = "金额" if changed and name=="银行流水" and self.fault=="rename" else name
            if changed and name=="金额" and self.fault=="amount":
                value="9999999"
            if changed and name=="银行流水" and self.fault=="carried":
                value="1234"
            y = .12+i*.135
            nodes.extend([
                Node(handle,"Static",shown,(.08,y,.18,.06),parent_id=board,native_id=str(30000+2*i)),
                Node(str(int(handle)+1),"ComboBox" if combo else "Edit",value,(.3,y,.35,.06),
                     win_style=3 if combo else 0x80,parent_id=board,native_id=str(1000+i),
                     read_only=changed and self.fault=="locked" and name=="银行流水")])
        nodes.append(Node("990"+str(self.generation),"Button","保存单据",(.5,.84,.19,.08),
                          parent_id=board,native_id="900",win_style=11))
        # Native panel and field bounds from two isolated 150% layouts. The
        # amount moves from the right column to the bottom row on reveal.
        height = 456 if changed else 384
        nodes[1].screen_bbox=(0,0,1404,height)
        nodes[-1].screen_bbox=(1152,height-109,222,60)
        for i, name in enumerate(self.form):
            label, node = nodes[2+i*2:4+i*2]
            left, top = 46+684*(i%2), 81+72*(i//2)
            width = 86 if name=="金额" else 92
            label.screen_bbox=(left,top,width,39)
            is_combo=name=="支付渠道"
            start=left+width+(9 if is_combo else 21)
            end=(1374 if i%2 or i==4 else 690)-(0 if is_combo else 12)
            node.screen_bbox=(start,top+(-6 if is_combo else 3),end-start,48 if is_combo else 36)
            node.win_style=0x50010203 if is_combo else 0x50010080
            if changed and self.fault=="moved" and name=="对方单位":
                node.screen_bbox=(start+750,top+3,end-start,36)
            if changed and self.fault=="new_style" and name=="银行流水":
                node.win_style |= 0x2000
        if self.fault=="duplicate" and changed:
            nodes.append(Node("555","Button","保存单据",(.7,.84,.1,.08),parent_id=board,native_id="900"))
        if self.fault=="hidden" and changed:
            nodes.append(Node("556","Edit","",(.7,.3,.1,.08),visible=False,parent_id=board,native_id="1018"))
        self.controls={int(n.control_id):n for n in nodes}
        return nodes

    def change(self, _, node, value):
        self.writes.append("选择")
        self.generation += 1
        self.form = {"单据编号":"","支付渠道":value,"对方单位":"","银行流水":"","金额":""}
        if self.fault == "extra":
            self.form["附加费"] = "8"
        return True

    def send(self, handle, message, w, message_lparam):
        if message == 0x146:
            return len(self.options)
        if message == 0x147:
            return self.options.index(self.form["支付渠道"])
        if message == 0x000c:
            key = list(self.form)[int(self.controls[handle.value].native_id)-1000]
            self.form[key]=ctypes.wstring_at(message_lparam)
            self.writes.append(key)
            if self.fault=="changed_option":
                self.options[1]="新渠道"
            return 1
        raise AssertionError(message)


@pytest.mark.parametrize("fault", ["ok","unreviewed","missing","unknown","bad_channel","locked","extra","duplicate",
                                   "hidden","rename","amount","parent","scene","carried","changed_option","high","dry",
                                   "moved","new_style"])
async def test_whole_document_is_rechecked_before_each_effect(agent,monkeypatch,fault):
    ui=Channel(fault)
    window=agent.backend
    monkeypatch.setattr(window,"inspect_controls",ui.inspect)
    monkeypatch.setattr(window,"_send_message",ui.send,raising=False)
    # The synthetic window has no Windows lease. Its changing catalog is the
    # provider input, while plan binding and option drift checks stay real.
    monkeypatch.setattr(deps,"_catalog",lambda _form, _node:tuple(ui.options))
    monkeypatch.setattr(desktop_fields,"set_combo",ui.change)
    monkeypatch.setattr(desktop_fields,"combo_index",
                        lambda _,n,s:ui.options.index(s) if s in ui.options else -1)
    monkeypatch.setattr(desktop_outcome,"observe",lambda *_:desktop_outcome.Observation(valid=False))
    monkeypatch.setattr(desktop_outcome,"verify_action",lambda *_:("UNVERIFIED","no business evidence",{}))
    params={"单据编号":"000013","支付渠道":"银行","对方单位":"合成客户","银行流水":"000052","金额":"99.15"}
    if fault=="missing":
        params.pop("银行流水")
    if fault=="unknown":
        params["其他字段"]="xyz"
    if fault=="bad_channel":
        params["支付渠道"]="未审核"
    if fault=="high":
        params["金额"]="80000"
    async def submit():
        return await agent.auto_run(profile_id="demo",title_regex="Demo",goal="保存单据",
                                    params=params,dry_run_dialog_cancel=fault=="dry")
    result=await submit()
    if fault=="ok":
        assert ui.form==params and len(window.saved)==1 and ui.writes.count("选择")==1
        assert all(result.readback_verified.values()) and result.status=="UNVERIFIED"
    elif fault in {"missing","unknown"}:
        # The branch is dynamic: only selecting the channel reveals the final
        # inputs. Never write a business value or save a mismatched form.
        assert ui.writes == ["选择"] and not window.saved
        assert result.status == ("FAILED" if fault == "missing" else "INPUT_UNVERIFIED")
        assert ("银行流水" if fault == "missing" else "其他字段") in result.message
        assert not result.save_attempted
    elif fault in {"dry","high","unreviewed","bad_channel"}:
        assert not ui.writes and not window.saved
        if fault=="high":
            assert result.status=="PENDING_APPROVAL"
        if fault=="dry":
            assert result.status=="DRY_RUN" and not result.suggestions
            assert "银行流水" in result.message
    else:
        assert result.status=="INPUT_UNVERIFIED" and not window.saved, (fault,result.message)
        assert ui.writes==(["选择","单据编号"] if fault=="changed_option" else ["选择"])
    before=list(ui.writes)
    again=await submit()
    assert before==ui.writes and len(window.saved)==int(fault=="ok")
    if fault=="ok":
        # This is a different visible form and the first save has no receipt.
        # It must go to review without replaying a write or claiming success.
        assert again.status == "REVIEW_REQUIRED" and not again.idempotent_replay
        # On the original shape the same request must return the existing
        # unresolved action rather than dispatching another save.
        ui.generation = 0
        ui.form = Channel("ok").form
        same = await submit()
        assert same.idempotent_replay and same.action_id == result.action_id
        assert same.status == "UNVERIFIED"
        assert ui.writes == before and len(window.saved) == 1
        params["金额"] = "99.16"
        conflict=await submit()
        assert conflict.status=="REVIEW_REQUIRED" and not conflict.idempotent_replay
        assert ui.writes==before and len(window.saved)==1
