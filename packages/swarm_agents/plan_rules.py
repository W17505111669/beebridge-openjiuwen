"""Closed, offline plan language. Validation and compilation never contact a target."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import date
from itertools import zip_longest
import re
from typing import Annotated, Literal
import unicodedata

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError


# Drafts can have incomplete graphs, but even a draft must be inert and must
# not carry credentials, command text, machine paths or runtime options.
_RESERVED = re.compile(
    r"password|passwd|passphrase|passcode|pwd|token|secret|credential|apikey|privatekey|accesskey|sshkey|"
    r"authorization|authheader|cookie|session(?:id|key)|bearer|^pin(?:码|code|$)|login|^otp|"
    r"密码|密钥|口令|令牌|凭据|验证码|登录|登陆|私钥|密文|银行卡号|授权码|动态码|"
    r"javascript|vbscript|powershell|shellexec|^cmd$|^eval|^exec|^constructor$|^prototype$"
)


def _safe_metadata(value: str) -> str:
    compact = re.sub(r"[- _·()（）]", "", value.casefold())
    expression = re.search(r"[a-zA-Z0-9_]\(|\(\)| - ", unicodedata.normalize("NFKC", value))
    if value != value.strip() or _RESERVED.search(compact) or expression:
        raise ValueError("名称或字段不安全 / Unsafe name or field")
    return value


_Id = Annotated[str, Field(max_length=48, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$"), AfterValidator(_safe_metadata)]
_Label = Annotated[str, Field(max_length=80, pattern=r"^([a-zA-Z0-9一-鿿][a-zA-Z0-9一-鿿 _·()（）-]*)?$"),
                   AfterValidator(_safe_metadata)]
_Target = Annotated[str, Field(max_length=80, pattern=r"^([a-zA-Z0-9一-鿿][a-zA-Z0-9一-鿿_-]*)?$"),
                    AfterValidator(_safe_metadata)]


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", revalidate_instances="always")


class Node(_Strict):
    id: _Id
    op: Literal["LOOKUP", "GATE", "OPEN", "APPLY", "NEXT", "SAVE", "WAIT", "VERIFY", "OUTPUT", "HANDOFF"]
    action: _Target
    window: Literal["current", "child", "parent"]
    page: _Label
    timeout_s: int
    on_failure: Literal["stop", "manual"]


class Edge(_Strict):
    source: _Id
    dest: _Id
    when: Literal["next", "exists", "conflict", "denied", "pending"]


class Flow(_Strict):
    name: _Label
    template: Literal["orders", "shipping", "contract", "inventory", "payment"]
    target: _Target
    max_rows: int
    input_mapping: dict[_Id, _Label] = Field(max_length=32)
    nodes: list[Node] = Field(max_length=32)
    edges: list[Edge] = Field(max_length=64)


def _field(key, label, en, kind="text", *options):
    return dict(key=key, label=label, en=en, kind=kind, options=list(options))


_NAMES = {"orders": "订单录入", "shipping": "发运登记回填", "contract": "合同三页",
          "inventory": "自绘盘点", "payment": "付款转人工"}
_FIELDS = {
    "orders": [
        _field("business_id", "外部单号", "External order ID"),
        _field("customer_id", "客户编码", "Customer ID"),
        _field("order_date", "订单日期", "Order date", "date"),
        _field("amount", "含税金额", "Amount including tax", "amount"),
    ],
    "shipping": [
        _field("shipment_no", "发运单号", "Shipment number"),
        _field("recipient", "收货人", "Recipient"),
        _field("city", "收货地", "Destination"),
        _field("carrier", "承运商", "Carrier"),
        _field("tracking_no", "运单号", "Tracking number"),
    ],
    "contract": [
        _field("contract_no", "合同编号", "Contract number"),
        _field("customer", "客户名称", "Customer"),
        _field("sales_contact", "销售联系人", "Sales contact"),
        _field("delivery_mode", "交付方式", "Delivery method", "choice", "送货上门", "客户自提"),
        _field("delivery_contact", "交付联系人", "Delivery contact"),
        _field("delivery_date", "交付日期", "Delivery date", "date"),
        _field("address", "交付地址", "Delivery address"),
        _field("billing_contact", "结算联系人", "Billing contact"),
        _field("payment_method", "结算方式", "Payment terms", "choice", "月结30天"),
        _field("amount", "合同金额", "Contract amount", "amount"),
    ],
    "inventory": [
        _field("stock_no", "盘点单号", "Stocktake number"),
        _field("warehouse", "仓库", "Warehouse"),
        _field("qty1", "1行实盘数", "Count on row 1", "integer"),
        _field("qty2", "2行实盘数", "Count on row 2", "integer"),
        _field("qty12", "12行实盘数", "Count on row 12", "integer"),
    ],
    "payment": [],
}


def _action(key, template, op, goal, fields, window="current", page=""):
    return dict(id=key, template=template, op=op, goal=goal, fields=fields, window=window, page=page)


_SHIP_HEAD = {"shipment_no": "发运单号", "recipient": "收货人", "city": "收货地"}
# This ordered catalog is the only source of executable goals, controls and
# window transitions. Labels in input_mapping are strictly source names.
_ACTIONS = (
    _action("order_save", "orders", "SAVE", "创建订单", {f["key"]: f["label"] for f in _FIELDS["orders"]}),
    _action("ship_open", "shipping", "OPEN", "登记承运商", _SHIP_HEAD),
    _action("ship_apply", "shipping", "APPLY", "应用承运商",
            {"carrier": "承运商", "tracking_no": "运单号"}, window="child"),
    _action("ship_save", "shipping", "SAVE", "保存发运单", _SHIP_HEAD, window="parent"),
    _action("contract_base", "contract", "NEXT", "下一页",
            {"contract_no": "合同编号", "customer": "客户名称", "sales_contact": "联系人",
             "delivery_mode": "交付方式"}, page="基本信息"),
    _action("contract_delivery", "contract", "NEXT", "下一页",
            {"delivery_contact": "联系人", "delivery_date": "交付日期", "address": "交付地址"}, page="交付"),
    _action("contract_save", "contract", "SAVE", "保存",
            {"billing_contact": "联系人", "payment_method": "结算方式", "amount": "合同金额"}, page="结算"),
    _action("stock_save", "inventory", "SAVE", "保存盘点", {f["key"]: f["label"] for f in _FIELDS["inventory"]}),
)


def _steps(template):
    return [action for action in _ACTIONS if action["template"] == template]


def _edges(nodes):
    edges = [Edge(source=a.id, dest=b.id, when="next") for a, b in zip(nodes, nodes[1:], strict=False)]
    for op, conditions in (("LOOKUP", ("exists", "conflict")), ("GATE", ("denied", "pending"))):
        for node in nodes:
            if node.op == op:
                edges.extend(Edge(source=node.id, dest=nodes[-1].id, when=w) for w in conditions)
    return edges


def _control(op):
    return Node(id=op.lower(), op=op, action="", window="current", page="", timeout_s=0, on_failure="stop")


def _template(template: str) -> Flow:
    nodes = [_control("LOOKUP"), _control("GATE")]
    for step in _steps(template):
        nodes.append(Node(id=step["id"], op=step["op"], action=step["id"], window=step["window"],
                          page=step["page"], timeout_s=0, on_failure="stop"))
    nodes.extend([_control("HANDOFF" if template == "payment" else "VERIFY"), _control("OUTPUT")])
    return Flow(name=_NAMES[template], template=template, target="", max_rows=1000 if template == "orders" else 1,
                input_mapping={f["key"]: f["label"] for f in _FIELDS[template]}, nodes=nodes, edges=_edges(nodes))


def catalog() -> dict:
    return {"templates": [_template(t).model_dump() for t in _NAMES],
            "actions": deepcopy(list(_ACTIONS)), "fields": deepcopy(_FIELDS)}


def valid_path(nodes: list[str]) -> bool:
    """Check op grammar only. The graph must separately prove each exit condition."""
    if nodes in (["LOOKUP", "OUTPUT"], ["LOOKUP", "GATE", "OUTPUT"],
                 ["LOOKUP", "GATE", "HANDOFF", "OUTPUT"]):
        return True
    if nodes[:2] != ["LOOKUP", "GATE"] or nodes[-2:] != ["VERIFY", "OUTPUT"]:
        return False
    stages = nodes[2:-2]
    if len(stages) > 12 or stages[-1:] == ["WAIT"]:
        return False
    if any(a == b == "WAIT" for a, b in zip(stages, stages[1:], strict=False)):
        return False
    actions = [op for op in stages if op != "WAIT"]
    return actions in (["SAVE"], ["OPEN", "APPLY", "SAVE"], ["NEXT", "NEXT", "SAVE"])


def _issue(node, code, message, en):
    return dict(node=node, code=code, message=message, en=en)


def _bindings(flow: Flow):
    if not flow.name:
        yield _issue("", "name_required", "请填写流程名。", "Enter a plan name.")
    if not flow.target:
        yield _issue("", "target_required", "请选择已登记的本机目标。", "Select a registered local target.")
    if flow.template == "orders":
        if not 1 <= flow.max_rows <= 1000:
            yield _issue("", "row_limit", "每批订单限 1 至 1000 行。", "Choose 1 to 1,000 rows per batch.")
    elif flow.max_rows != 1:
        yield _issue("", "row_limit", "此模板一次只处理一张单。", "This template handles one record at a time.")

    mapping = flow.input_mapping
    keys = {f["key"] for f in _FIELDS[flow.template]}
    if mapping.keys() != keys or not all(mapping.values()):
        yield _issue("", "mapping_required", "请逐项绑定模板字段，不可额外添加字段。",
                     "Bind all template fields and remove any extra fields.")
    seen = set()
    for label in mapping.values():
        key = " ".join(unicodedata.normalize("NFKC", label).casefold().split())
        if key and key in seen:
            yield _issue("", "duplicate_alias", "不同字段不能共用同一来源名称。",
                         "Use a distinct source name for each field.")
            break
        seen.add(key)


def _step_checks(flow: Flow):
    nodes = flow.nodes
    stages = [n for n in nodes if n.op in {"OPEN", "APPLY", "NEXT", "WAIT", "SAVE"}]
    if len(stages) > 12:
        yield _issue(stages[12].id, "step_limit", "含等待最多 12 个桌面步骤。",
                     "Use up to 12 desktop steps including waits.")
    ids = set()
    total = 0
    for i, node in enumerate(nodes):
        if node.id in ids:
            yield _issue(node.id, "duplicate_id", "步骤标识重复。", "Step IDs must be unique.")
        ids.add(node.id)
        if node.on_failure != "stop" and (not node.action or flow.template in {"orders","payment"}):
            yield _issue(node.id, "failure_scope", "仅桌面操作步骤可指定失败后转人工。",
                         "Only desktop actions can specify manual review on failure.")
        if node.op != "WAIT":
            if node.timeout_s != 0:
                yield _issue(node.id, "timeout", "仅等待步骤可设置时限。", "Only waits can have a timeout.")
            continue
        if (flow.template in {"orders", "payment"} or not 0 < i < len(nodes) - 1
                or nodes[i-1].op not in {"GATE", "OPEN", "APPLY", "NEXT"}
                or nodes[i+1].op not in {"OPEN", "APPLY", "NEXT", "SAVE"}
                or node.action or node.window != "current" or node.page):
            yield _issue(node.id, "wait_scope", "等待只能放在桌面动作前一次，沿用下一动作的窗口与页签。",
                         "Place one wait before a desktop action. Its window and page follow that action.")
        total += node.timeout_s
        if not 1 <= node.timeout_s <= 30 or total > 60:
            yield _issue(node.id, "wait_limit", "每次等待限 1 至 30 秒，合计最多 60 秒。",
                         "Each wait must last 1–30 seconds, up to 60 seconds in total.")

    actual = [n for n in nodes if n.op != "WAIT"]
    for node, required in zip_longest(actual, _template(flow.template).nodes):
        if required is None:
            yield _issue(node.id, "extra_step", "请移除模板之外的步骤。", "Remove the extra step.")
        elif node is None or node.op != required.op:
            near = node.id if node else (nodes[-1].id if nodes else "")
            yield _issue(near, "sequence", f"此处需要 {required.op} 步骤。", f"Expected {required.op} here.")
        elif (node.action, node.window, node.page) != (required.action, required.window, required.page):
            yield _issue(node.id, "action_scope", "请按模板核对动作、窗口及页签。",
                         "Match the action, window and page to the template.")


def _graph_issues(flow: Flow):
    yield from _step_checks(flow)
    # With unique IDs and the exact edge multiset there is only one primary
    # path, plus direct LOOKUP/GATE exits to OUTPUT. No recursion or general
    # path enumeration on untrusted input, even for cyclic or dense drafts.
    def counts(edges):
        return Counter((e.source, e.dest, e.when) for e in edges)

    required, actual = counts(_edges(flow.nodes)), counts(flow.edges)
    ids = {n.id for n in flow.nodes}
    for source, _, when in (required - actual) | (actual - required):
        yield _issue(source if source in ids else "", "edge", f"请核对分支 {when} 的连线和条件。",
                     f"Check the destination and condition of the {when} edge.")


def validate(flow: Flow) -> dict:
    """Structural proof only. The route still checks live target compatibility."""
    try:
        flow = Flow.model_validate(flow)
    except ValidationError:
        issue = _issue("", "shape", "请核对字段、类型及步骤参数。", "Check the fields, types and step options.")
        return dict(ok=False, issues=[issue], paths=[])
    issues = list(_graph_issues(flow))
    paths = []
    if not issues:
        paths = [[n.op for n in flow.nodes], ["LOOKUP", "OUTPUT"], ["LOOKUP", "GATE", "OUTPUT"]]
        if not all(valid_path(p) for p in paths):
            issues.append(_issue("", "path", "存在未批准路径。", "One or more paths are unsupported."))
            paths = []
    issues.extend(_bindings(flow))
    return dict(ok=not issues, issues=issues, paths=paths)


def _value_allowed(field: dict, value: str) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= 256 or value != value.strip():
        return False
    kind = field["kind"]
    if kind == "text":
        return re.fullmatch(r"[a-zA-Z0-9一-鿿][a-zA-Z0-9一-鿿 _·,，（）-]*", value) is not None
    if kind == "integer":
        # The inventory grid has a six-digit, canonical, non-negative format.
        return re.fullmatch(r"0|[1-9][0-9]{0,5}", value) is not None
    if kind == "choice":
        return value in field["options"]
    try:
        if kind == "date":
            return date.fromisoformat(value).isoformat() == value
        if kind == "amount" and re.fullmatch(r"(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,2})?", value):
            from packages.openjiuwen_legacy_mcp.amounts import as_money

            as_money(value)
            return True
    except ValueError:
        return False
    return False


def _inputs(template: str, values: dict[str, str]) -> dict[str, str]:
    if not isinstance(values, dict):
        raise ValueError("需要字段和值 / Expected a field mapping")
    data = dict(values)
    if template == "contract" and data.get("delivery_mode") == "客户自提":
        if data.pop("address", "") != "":
            raise ValueError("自提时请清空交付地址 / Clear the address for pickup")
    if data.keys() - {f["key"] for f in _FIELDS[template]}:
        raise ValueError("包含模板外字段 / Unexpected input fields")
    for field in _FIELDS[template]:
        key = field["key"]
        if key == "address" and data.get("delivery_mode") == "客户自提":
            continue
        if not _value_allowed(field, data.get(key)):
            raise ValueError(f"请核对{field['label']} / Check {field['en']}")
    return data


def compile_desktop(flow: Flow, values: dict[str, str]) -> list[dict]:
    """Compile one validated snapshot. No labels or caller goals become controls."""
    flow = Flow.model_validate(flow)
    if not validate(flow)["ok"]:
        raise ValueError("流程未通过校验 / Invalid plan")
    if flow.template == "payment":
        raise ValueError("付款仅限人工处理 / Payments require manual handling")
    if flow.template == "orders":
        raise ValueError("订单仅支持订单批次 / Use the order batch workflow")
    data = _inputs(flow.template, values)
    actions = {a["id"]: a for a in _steps(flow.template)}
    compiled = []
    wait = 0
    for node in flow.nodes:
        if node.op == "WAIT":
            wait = node.timeout_s
        elif node.action:
            action = actions[node.action]
            params = {name: data[key] for key, name in action["fields"].items() if key in data}
            compiled.append(dict(node=node.id, target=action["window"], page=action["page"],
                                 goal=action["goal"], params=params, wait_s=wait, on_failure=node.on_failure))
            wait = 0
    return compiled


# Match the whole request, including any clauses after the intended template.
# The documented example is a phrase, never an account lookup or a binding.
_INTENTS = {
    "orders": (
        r"把订单表录入华东测试账套[，,]回填erp单号|"
        r"(?:(?:导入|录入)(?:excel)?订单表?|(?:excel)?订单表?(?:录入|导入)?)(?:[，,并]回填erp单号)?|"
        r"(?:import )?(?:excel )?orders"
    ),
    "shipping": (
        r"发运(?:登记(?:回填)?|单)?|登记承运商(?:并回填发运单)?|录入发运单|"
        r"shipping|register (?:a )?shipment"
    ),
    "contract": r"(?:录入)?(?:三页合同|合同三页|合同)|(?:enter )?(?:three-page )?contracts?",
    "inventory": r"(?:录入)?(?:自绘|库存)?盘点单?|inventory(?: count)?",
    "payment": r"(?:模拟)?付款(?:转人工|人工交接)|人工付款|payment handoff|manual payment",
}


def draft_from_text(text: str) -> Flow:
    """Return a fresh unbound template. Never extract or store request data."""
    if isinstance(text, str) and 0 < len(text) <= 160 and text.isprintable():
        phrase = " ".join(text.lower().split())
        if not phrase.isascii():
            phrase = phrase.replace(" ", "").removeprefix("请").removesuffix("。")
        else:
            phrase = phrase.removeprefix("please ").removesuffix(".")
        matches = [name for name, pattern in _INTENTS.items() if re.fullmatch(pattern, phrase)]
        if len(matches) == 1:
            return _template(matches[0])
    raise ValueError("无法匹配单个受支持的流程，请手动选择模板。 / Choose one supported template manually.")
