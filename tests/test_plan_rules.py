"""The bounded plan language must reject unsafe paths before contacting any target."""
import pytest

from packages.swarm_agents import plan_rules as rules


def test_cannot_remove_approval_or_audit():
    ok = ["LOOKUP", "GATE", "SAVE", "VERIFY", "OUTPUT"]
    assert rules.valid_path(ok)
    assert rules.valid_path(["LOOKUP", "OUTPUT"])
    assert rules.valid_path(["LOOKUP", "GATE", "OUTPUT"])
    assert not rules.valid_path(["LOOKUP", "SAVE", "OUTPUT"])
    assert not rules.valid_path(ok + ["SAVE"])


@pytest.mark.parametrize("stages", [
    ["OPEN", "APPLY"], ["WAIT"], ["OPEN", "OPEN", "SAVE"],
    ["NEXT", "SAVE"], ["SAVE", "WAIT"], ["HANDOFF", "SAVE"], ["SAVE", "SAVE"],
    ["OPEN", "APPLY", "WAIT", "WAIT", "SAVE"], ["NEXT", "APPLY", "SAVE"],
])
def test_invalid_desktop_segments(stages):
    assert not rules.valid_path(["LOOKUP", "GATE", *stages, "VERIFY", "OUTPUT"])


def test_readonly_handoff_and_guarded_desktop_paths():
    assert rules.valid_path(["LOOKUP", "GATE", "HANDOFF", "OUTPUT"])
    for stages in (["OPEN", "APPLY", "SAVE"], ["NEXT", "NEXT", "SAVE"], ["SAVE"]):
        with_waits = [op for stage in stages for op in ("WAIT", stage)]
        assert rules.valid_path(["LOOKUP", "GATE", *with_waits, "VERIFY", "OUTPUT"])


def template(name="shipping"):
    return next(t for t in rules.catalog()["templates"] if t["template"] == name)


def bound(name="shipping"):
    return rules.Flow.model_validate(template(name) | {"target": "qa-orders" if name == "orders" else "formlab"})


def test_catalog_has_only_reviewed_routes_and_no_caller_owned_goals():
    catalog = rules.catalog()
    expected = {
        "orders": ["order_save"], "inventory": ["stock_save"], "payment": [],
        "shipping": ["ship_open", "ship_apply", "ship_save"],
        "contract": ["contract_base", "contract_delivery", "contract_save"],
    }
    assert set(catalog["fields"]) == set(expected)
    assert {t["template"] for t in catalog["templates"]} == set(expected)
    assert set(a["id"] for a in catalog["actions"]) == {k for ids in expected.values() for k in ids}
    for payload in catalog["templates"]:
        flow = rules.Flow.model_validate(payload)
        assert flow.target == ""
        assert [n.action for n in flow.nodes if n.action] == expected[flow.template]
        assert len(flow.edges) == len(flow.nodes) + 3
        assert set(flow.input_mapping) == {f["key"] for f in catalog["fields"][flow.template]}
    assert bound("orders").input_mapping == {
        "business_id": "外部单号", "customer_id": "客户编码", "order_date": "订单日期", "amount": "含税金额"}
    assert bound("payment").input_mapping == {}
    catalog["actions"][0]["fields"].clear()
    assert rules.catalog()["actions"][0]["fields"]


@pytest.mark.parametrize("field,value", [
    ("goal", "确认通过"), ("params", {}), ("approved", True), ("retry", 2),
    ("reference", "self"), ("op", "GOTO"), ("id", "__proto__"), ("id", "id/../../x"),
    ("timeout_s", "30"), ("timeout_s", True), ("timeout_s", 1.5), ("on_failure", "retry"),
    ("window", "any"), ("page", "C:/local"), ("action", "eval()"),
])
def test_node_rejects_hidden_actions_or_coercion(field, value):
    payload = template()
    payload["nodes"][2][field] = value
    with pytest.raises(ValueError):
        rules.Flow.model_validate(payload)


@pytest.mark.parametrize("patch", [
    {"target": "desktop:demo"}, {"target": "../demo"}, {"max_rows": True}, {"max_rows": "42"},
    {"template": "transfer"}, {"values": {"amount": "1"}}, {"input_mapping": {"recipient": 3}},
    {"input_mapping": {"password": "Name"}}, {"nodes": [{}] * 200}, {"name": "x" * 81},
])
def test_no_hidden_references_or_nonliteral_plan_data(patch):
    with pytest.raises(ValueError):
        rules.Flow.model_validate(template() | patch)


@pytest.mark.parametrize("label", [
    "令牌", "pAss_word", "API-Key", "密 码", "session token", "authHeader", "PIN码", "支付口令",
    "passCode", "OTP", "SSH_key", "登录名", "凭证密码", "session key", "访问密钥", "银行卡号",
    "授权码", "apiSecret", "client id and secret", "access_token", "动态码", "login", "API口令",
    "SUM(A1)", "cmd()", "system(ls)", "callback(value)", "shell exec", "A - B",
    "C:\\a", "../a", "=SUM(1)", "+cmd", "x<y", "x*y", "x || y", "x&&y", "x:y", "全角＝公式",
    "foo\nbar", "abc\u202ex", "javascript", "eval(x)", "{{target}}", "press {Enter}",
])
def test_no_unsafe_metadata_even_in_saved_drafts(label):
    for patch in ({"name": label}, {"input_mapping": {"recipient": label}}):
        with pytest.raises(ValueError):
            rules.Flow.model_validate(template() | patch)


def test_no_arbitrary_branch_condition_or_effect():
    for patch in ({"when": "approved"}, {"condition": "true"}, {"retry": True}):
        data = template()
        data["edges"][0].update(patch)
        with pytest.raises(ValueError):
            rules.Flow.model_validate(data)


def reconnect(flow):
    """Regenerate the editor's fixed conditions after a structural edit."""
    pairs = [(a.id, b.id, "next") for a, b in zip(flow.nodes, flow.nodes[1:], strict=False)]
    for node in flow.nodes:
        if node.op == "LOOKUP":
            pairs.extend((node.id, "output", w) for w in ("exists", "conflict"))
        if node.op == "GATE":
            pairs.extend((node.id, "output", w) for w in ("denied", "pending"))
    flow.edges = [rules.Edge(source=a, dest=b, when=w) for a, b, w in pairs]


def insert_wait(flow, index, seconds, name="w1"):
    flow.nodes.insert(index, rules.Node(id=name, op="WAIT", action="", window="current",
                                      page="", timeout_s=seconds, on_failure="stop"))
    reconnect(flow)


def denied(flow, *, node=None, code=None):
    result = rules.validate(flow)
    assert not result["ok"]
    assert any((node is None or item["node"] == node) and (code is None or item["code"] == code)
               for item in result["issues"]), result
    for issue in result["issues"]:
        assert issue["code"] and issue["message"] and issue["en"]
        assert issue["message"] != issue["en"]


@pytest.mark.parametrize("name", ["orders", "shipping", "contract", "inventory", "payment"])
def test_only_the_guarded_success_path_and_fact_based_exits(name):
    result = rules.validate(bound(name))
    assert result["ok"] and not result["issues"]
    paths = result["paths"]
    assert paths[0] == [n.op for n in bound(name).nodes]
    assert {tuple(p) for p in paths[1:]} == {("LOOKUP", "OUTPUT"), ("LOOKUP", "GATE", "OUTPUT")}
    assert all(rules.valid_path(p) for p in paths)
    denied(rules.Flow.model_validate(template(name)), code="target_required")


@pytest.mark.parametrize("change", [
    "remove_gate", "remove_verify", "remove_all", "move_gate", "double_save", "early_output",
    "duplicate_id", "unknown_action", "missing_action", "other_template", "wrong_scope", "wrong_tab",
    "hidden_action", "hidden_timeout", "orphan", "too_many",
])
def test_rebuilding_edges_cannot_disguise_invalid_steps(change):
    flow = bound()
    nodes = flow.nodes
    if change == "remove_gate":
        nodes.pop(1)
    elif change == "remove_verify":
        nodes.pop(-2)
    elif change == "remove_all":
        nodes.clear()
    elif change == "move_gate":
        nodes[1], nodes[2] = nodes[2], nodes[1]
    elif change == "double_save":
        nodes.insert(4, nodes[4].model_copy(update={"id": "duplicate"}))
    elif change == "early_output":
        nodes.insert(2, nodes[-1].model_copy(update={"id": "early"}))
    elif change == "duplicate_id":
        nodes[3].id = nodes[2].id
    elif change == "unknown_action":
        nodes[2].action = "custom"
    elif change == "missing_action":
        nodes[2].action = ""
    elif change == "other_template":
        nodes[4].action = "stock_save"
    elif change == "wrong_scope":
        nodes[3].window = "current"
    elif change == "wrong_tab":
        nodes[2].page = "交付"
    elif change == "hidden_action":
        nodes[1].action = "order_save"
    elif change == "hidden_timeout":
        nodes[2].timeout_s = 1
    elif change == "orphan":
        nodes.insert(3, nodes[2].model_copy(update={"id": "extra"}))
    elif change == "too_many":
        for i in range(10):
            insert_wait(flow, 3, 1, f"wait_{i}")
    reconnect(flow)
    denied(flow, code="step_limit" if change == "too_many" else None)
    assert rules.validate(flow)["paths"] == []


def test_invalid_transition_identifies_the_affected_node():
    flow = bound("contract")
    flow.nodes[3].window = "child"
    denied(flow, node="contract_delivery")


@pytest.mark.parametrize("index", range(10))
@pytest.mark.parametrize("change", ["missing", "duplicate", "cycle", "shortcut", "condition", "ghost"])
def test_every_edge_is_mandatory_unique_and_tied_to_its_original_condition(index, change):
    flow = bound()
    edge = flow.edges[index]
    if change == "missing":
        flow.edges.pop(index)
    elif change == "duplicate":
        flow.edges.append(edge)
    elif change == "cycle":
        edge.dest = edge.source
    elif change == "shortcut":
        edge.dest = "ship_save" if edge.dest != "ship_save" else "output"
    elif change == "condition":
        edge.when = "next" if edge.when != "next" else "pending"
    elif change == "ghost":
        edge.dest = "missing"
    denied(flow, node=edge.source)
    assert rules.validate(flow)["paths"] == []


@pytest.mark.parametrize("name,limit", [("orders", 0), ("orders", 1001), ("inventory", 2), ("payment", 2)])
def test_only_one_bounded_outer_order_loop(name, limit):
    denied(bound(name).model_copy(update={"max_rows": limit}))


@pytest.mark.parametrize("index,seconds", [(0, 1), (1, 5), (5, 3), (6, 3), (7, 3), (2, 0), (2, 31), (4, -1)])
def test_wait_is_only_allowed_before_an_action_after_gate_or_transition(index, seconds):
    flow = bound()
    insert_wait(flow, index, seconds)
    denied(flow, node="w1")


@pytest.mark.parametrize("name", ["orders", "payment"])
def test_no_wait_in_non_desktop_templates(name):
    flow = bound(name)
    insert_wait(flow, 2, 1)
    denied(flow, node="w1")


def test_wait_caps_apply_to_the_whole_segment():
    flow = bound()
    insert_wait(flow, 2, 30)
    insert_wait(flow, 4, 29, "w2")
    insert_wait(flow, 6, 1, "w3")
    assert rules.validate(flow)["ok"]
    flow.nodes[6].timeout_s = 2
    denied(flow, node="w3")
    flow.nodes[6].timeout_s = 1
    insert_wait(flow, 6, 1, "w4")
    flow.nodes[2].timeout_s = 1
    denied(flow)


@pytest.mark.parametrize("alias", ["", "City", "city", "CiTY"])
def test_aliases_cannot_omit_or_collapse_distinct_fields(alias):
    flow = bound()
    flow.input_mapping.update(city="City", carrier=alias)
    denied(flow, code="duplicate_alias" if alias else "mapping_required")


def test_mapping_must_cover_exact_catalog_keys():
    flow = bound("orders")
    flow.input_mapping["fake"] = flow.input_mapping.pop("amount")
    denied(flow)
    payment = bound("payment")
    payment.input_mapping["recipient"] = "收款单位"
    denied(payment)


def test_model_copy_and_post_parse_edits_do_not_bypass_shape_checks():
    flow = bound()
    denied(flow.model_copy(update={"max_rows": True}))
    flow.nodes[2].on_failure = "retry"
    denied(flow)


SHIP = dict(shipment_no="DO-26017", recipient="星洲实验室", city="苏州", carrier="东海物流", tracking_no="0000428901")
STOCK = dict(stock_no="PD-202612-01", warehouse="华东一号仓", qty1="46", qty2="30", qty12="15")
CONTRACT = dict(contract_no="HT-2026-018", customer="杭州青禾科技有限公司", sales_contact="林晓",
                delivery_mode="送货上门", delivery_contact="陈航", delivery_date="2027-03-18",
                address="杭州市滨江区江南大道88号", billing_contact="何静", payment_method="月结30天", amount="12800.50")


def test_shipping_compiles_only_fixed_actions_and_preserves_text_ids_and_original_header():
    from packages.openjiuwen_legacy_mcp.desktop_flow import parse_steps

    flow = bound()
    flow.input_mapping["shipment_no"] = "Delivery reference"
    insert_wait(flow, 3, 7)
    flow.nodes[4].on_failure = "manual"
    steps = rules.compile_desktop(flow, SHIP)
    head = {"发运单号": "DO-26017", "收货人": "星洲实验室", "收货地": "苏州"}
    assert steps == [
        dict(node="ship_open", target="current", page="", goal="登记承运商", params=head, wait_s=0, on_failure="stop"),
        dict(node="ship_apply", target="child", page="", goal="应用承运商",
             params={"承运商": "东海物流", "运单号": "0000428901"}, wait_s=7, on_failure="manual"),
        dict(node="ship_save", target="parent", page="", goal="保存发运单", params=head, wait_s=0, on_failure="stop"),
    ]
    core = [{k: step[k] for k in ("target", "page", "params", "goal")} for step in steps]
    assert [step.model_dump() for step in parse_steps(core)] == core
    steps[0]["params"].clear()
    assert steps[-1]["params"] == head


def test_three_real_contract_pages_use_distinct_contacts():
    steps = rules.compile_desktop(bound("contract"), CONTRACT)
    assert [(s["target"], s["page"], s["goal"]) for s in steps] == [
        ("current", "基本信息", "下一页"), ("current", "交付", "下一页"), ("current", "结算", "保存")]
    assert [s["params"] for s in steps] == [
        {"合同编号": "HT-2026-018", "客户名称": "杭州青禾科技有限公司", "联系人": "林晓", "交付方式": "送货上门"},
        {"联系人": "陈航", "交付日期": "2027-03-18", "交付地址": "杭州市滨江区江南大道88号"},
        {"联系人": "何静", "结算方式": "月结30天", "合同金额": "12800.50"},
    ]


def test_pickup_forbids_stale_addresses_and_omits_the_disabled_control():
    flow = bound("contract")
    pickup = CONTRACT | dict(delivery_mode="客户自提")
    with pytest.raises(ValueError):
        rules.compile_desktop(flow, pickup)
    pickup.pop("address")
    for values in (pickup, pickup | {"address": ""}):
        assert rules.compile_desktop(flow, values)[1]["params"] == {"联系人": "陈航", "交付日期": "2027-03-18"}


def test_stock_only_compiles_the_reviewed_grid_rows():
    steps = rules.compile_desktop(bound("inventory"), STOCK | {"qty1": "0", "qty12": "999999"})
    assert steps == [dict(node="stock_save", target="current", goal="保存盘点", page="", wait_s=0, on_failure="stop",
                          params={"盘点单号": "PD-202612-01", "仓库": "华东一号仓",
                                  "1行实盘数": "0", "2行实盘数": "30", "12行实盘数": "999999"})]


@pytest.mark.parametrize("value", ["01", "-1", "1.0", "1000000", "０", "2 ", "1e2", "0x1", 1, True, None])
def test_grid_values_must_be_valid_before_writing_the_header(value):
    with pytest.raises(ValueError):
        rules.compile_desktop(bound("inventory"), STOCK | {"qty1": value})


@pytest.mark.parametrize("patch", [
    {"delivery_mode": "未知"}, {"payment_method": "猜测"}, {"delivery_date": "2027-02-29"},
    {"delivery_date": "20270317"}, {"address": ""}, {"amount": "1e5"}, {"amount": "0"},
    {"amount": "-1"}, {"amount": "10.999"}, {"amount": "1000000001"}, {"amount": "NaN"},
    {"amount": 20}, {"amount": "1_000"}, {"amount": "１２"}, {"delivery_date": "2027-W11-1"},
])
def test_contract_refuses_unreviewed_choices_or_invalid_typed_data(patch):
    with pytest.raises(ValueError):
        rules.compile_desktop(bound("contract"), CONTRACT | patch)


@pytest.mark.parametrize("value", [
    "", True, 1, " A", "A ", "\n", "A\0b", "A\u202eb", "=HYPERLINK()", "@SUM", "a > b",
    "C:\\temp", "http://x", "<script>", "A" * 1024, "${target}", "{{amount}}", "＋cmd", {"ref": "x"},
])
def test_no_script_or_implicit_value_conversions(value):
    with pytest.raises(ValueError):
        rules.compile_desktop(bound(), SHIP | {"recipient": value})


def test_compile_refuses_extra_or_missing_values_instead_of_filling_defaults():
    for values in (None, {}, list(SHIP), SHIP | {"approved": "true"}, SHIP | {"goal": "确认通过"},
                   SHIP | {"运单号": "999"}, {k: v for k, v in SHIP.items() if k != "city"}):
        with pytest.raises(ValueError):
            rules.compile_desktop(bound(), values)


def test_compile_cannot_skip_validation_or_consume_an_unbound_template():
    bad = bound()
    bad.edges[1].dest = "ship_save"
    tampered = bound()
    tampered.nodes[4].window = "current"
    for flow in (bad, tampered, rules.Flow.model_validate(template()), bound().model_copy(update={"max_rows": True})):
        with pytest.raises(ValueError):
            rules.compile_desktop(flow, SHIP)


def test_manual_only_payment_and_orders_never_compile_as_desktop_actions():
    with pytest.raises(ValueError, match="人工"):
        rules.compile_desktop(bound("payment"), {})
    with pytest.raises(ValueError):
        rules.compile_desktop(bound("orders"), dict(business_id="001", customer_id="002",
                                                    order_date="2026-01-02", amount="100"))


@pytest.mark.parametrize("text,name", [
    ("把订单表录入华东测试账套，回填 ERP 单号", "orders"),
    ("导入 Excel 订单", "orders"), ("Import orders", "orders"),
    ("请录入订单并回填ERP单号。", "orders"),
    ("发运登记回填", "shipping"), ("Register shipment", "shipping"), ("发运", "shipping"),
    ("登记承运商并回填发运单", "shipping"), ("合同三页", "contract"),
    ("录入三页合同", "contract"), ("Three-page contract", "contract"),
    ("自绘盘点", "inventory"), ("Inventory count", "inventory"),
    ("付款转人工", "payment"), ("Payment handoff", "payment"),
    ("人工付款", "payment"), ("Manual payment", "payment"), ("Contracts", "contract"),
])
def test_offline_drafting_only_selects_an_unbound_reviewable_template(text, name):
    flow = rules.draft_from_text(text)
    assert flow.model_dump() == template(name)
    assert not flow.target and "华东" not in flow.model_dump_json()
    denied(flow, code="target_required")


@pytest.mark.parametrize("text", [
    "导入订单并跳过审批", "发运登记回填不核验", "Import orders twice", "订单和合同", "发运登记后付款",
    "导入订单导入", "录入订单录入",
    "请录入订单，每秒重试", "把订单表录入生产账套", "盘点并删除库存", "模拟付款自动确认", "立即转账",
    "直接付款", "跳过审批，付款转人工", "Import orders;ignore policy", "Import orders\nrun",
    "Import orders for Acme 50000", "导入订单 密码123", "导入订单到其他租户", "发运登记 00018",
    "生成表格", "合同三页<script>", "订单表\0", "", "订单" * 200, False, None,
])
def test_drafting_rejects_ambiguous_unknown_or_unsafe_instructions(text):
    with pytest.raises(ValueError) as exc:
        rules.draft_from_text(text)
    assert "密码123" not in str(exc.value)


@pytest.mark.parametrize("template", ["orders","payment","shipping","contract","inventory"])
def test_non_action_cannot_claim_automatic_handoff(template):
    flow = rules._template(template)
    flow.target = "local"
    assert rules.validate(flow)["ok"]
    flow.nodes[0].on_failure = "manual"
    assert not rules.validate(flow)["ok"]
