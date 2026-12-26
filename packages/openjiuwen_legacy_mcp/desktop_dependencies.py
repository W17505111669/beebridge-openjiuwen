"""Reviewed, bounded field dependencies for native FormLab Pro sheets.

The frozen contract contains labels, choices and visibility predicates only.
No template file, database, answer sheet, OCR text or title is trusted at run time.
"""
from __future__ import annotations

from ctypes import wintypes
from dataclasses import asdict, dataclass

from . import desktop_fields as fields, intent
from .desktop_adapter import _pair_neighbor_label
from .desktop_target import WindowRefused


@dataclass(frozen=True)
class Field:
    label: str
    kind: str = "text"
    options: tuple[str, ...] = ()
    when: tuple[str, str] | None = None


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
RETURN = (
    Field("退货类型", "radio", ("退货", "换货", "返修")), Field("订单号"), Field("经办人"),
    Field("维修工单", when=("退货类型", "返修")), Field("换货编码", when=("退货类型", "换货")),
    Field("加急", "check"), Field("说明", "memo"),
)
_LAYOUTS = (EMPLOYEE, TRANSFER, RETURN)


def _require(ok, detail="请核对字段、选项、窗口及单据"):
    if not ok:
        raise WindowRefused("INPUT_UNVERIFIED", "未核实联动表单，已停止保存。" + detail)


def _visible(layout, values):
    return [f for f in layout if not f.when or values.get(f.when[0]) == f.when[1]]


def validate_request(layout, params):
    values = {}
    for field in layout:
        name = field.label
        if name not in params:
            continue
        val = params[name]
        if field.kind == "check":
            flag = fields.checkbox(val)
            _require(flag is not None, name)
            val = str(flag).lower()
        _require(type(val) is str and "\0" not in val, name)
        if field.options:
            _require(val in field.options, name)
        if field.when:
            _require(val.strip(), name)
        values[name] = val
    expected = {f.label for f in _visible(layout, values) if f.kind != "readonly"}
    # A partial document, hidden branch, duplicate alias or unknown key has no
    # authorization. Include both controller choices even when the value is false.
    _require(expected == params.keys(), "请核对必填项和当前分支：" + "、".join(sorted(expected ^ params.keys())))
    return values


def next_values(layout, old, name, value):
    """Predict exactly one selection and newly visible, initially empty fields."""
    updated = old | {name: value}
    visible = {f.label for f in _visible(layout, updated)}
    _require(updated.keys() <= visible, "联动会隐藏已有字段。")
    return {label: updated.get(label, "") for label in visible}


def _verify_combo(backend, node, spec, current):
    send = backend._send_message
    handle = wintypes.HWND(int(node.control_id))
    _require(send(handle, 0x146, 0, 0) == len(spec.options), spec.label)
    for i, option in enumerate(spec.options):
        _require(fields.combo_index(backend, node, option) == i, spec.label)
    selected = send(handle, 0x147, 0, 0)
    _require((selected == -1 and current == "") or
             (0 <= selected < len(spec.options) and spec.options[selected] == current), spec.label)


def _check_field_rect(frame, button, caption, node, spec, part):
    """Corroborate the reviewed label→input relationship, never click by position."""
    x, y, width, height = frame
    left, top, w, h = node.screen_bbox
    lx, ly, lw, lh = caption.screen_bbox
    _require(x <= left < left+w <= x+width and y <= top < top+h <= y+height)
    _require(x <= lx < lx+lw <= x+width and y <= ly < ly+lh <= y+height)
    scale = button.screen_bbox[3] / 40
    _require(scale > 0 and abs(button.screen_bbox[2] - 148*scale) <= 3)
    # Text boxes have a native inset. Radio parts are contiguous, same-width peers.
    inset = spec.kind in {"text","memo","readonly"}
    _require(abs((left - part*w) - (lx+lw) - scale*(14 if inset else 6)) <= 2
             and abs((top-ly) - scale*(2 if inset else -4)) <= 2, spec.label)


def _read_sheet(controls, form, board, layout):
    """Resolve independently by panel, typed native slot, paired label and full group."""
    children = [n for n in controls if n.parent_id == board]
    by_id = {n.native_id:n for n in children}
    _require(len(by_id) == len(children))
    used = set()

    def take(number, kind, text=None):
        node = by_id.get(str(number))
        _require(node and node.visible and node.enabled and node.class_name.casefold() == kind
                 and (text is None or text == node.text) and node.control_id not in used)
        used.add(node.control_id)
        return node

    button = take(900, "button", "保存单据")
    _require(button.win_style & 15 == 11)
    _require(board in form.shape)
    frame = form.shape[board]["screen_bbox"]
    x, y, w, h = frame
    bx, by, bw, bh = button.screen_bbox
    _require(x <= bx < bx+bw <= x+w and y <= by < by+bh <= y+h)
    visible_labels = {n.text for n in children if n.class_name.casefold() == "static"}
    ordered = [f for f in layout if f.label in visible_labels]
    values, links = {}, {}
    slot = 0
    for i, spec in enumerate(ordered):
        name = spec.label
        caption = take(30000 + slot, "static", name)
        slot += 1
        selected = []
        for j, option in enumerate(spec.options if spec.kind=="radio" else ("",)):
            kind = {"radio":"button","check":"button","combo":"combobox"}.get(spec.kind,"edit")
            node = take(1000+i if j == 0 else 20000+slot, kind)
            slot += 1
            cid = node.control_id
            _check_field_rect(frame, button, caption, node, spec, j)
            _require(_pair_neighbor_label(node, controls) == name and cid in form.expected, name)
            _require(node.read_only == (spec.kind == "readonly"), name)
            val = form.expected[cid]
            links[name,option] = cid
            if spec.kind == "radio":
                _require(node.text == option and node.win_style & 0xffff == 4, name)
                if val == "true":
                    selected.append(option)
            elif spec.kind == "check":
                _require(node.text == "是" and node.win_style & 0xffff == 3, name)
            elif spec.kind == "combo":
                _require(node.win_style & 0xffff == 0x0203, name)
                _verify_combo(form.backend,node,spec,val)
            else:
                _require(node.win_style & 0xffff == {"readonly":0x0880,"memo":0x1044}.get(spec.kind,0x80), name)
            values[name] = val
        if spec.kind == "radio":
            _require(len(selected) == 1, name)
            values[name] = selected[0]
    _require(len(used) == len(children) and ordered == _visible(layout, values))
    return values, links, button


def _outside(form, board):
    """The panel can grow downwards. Every other external node stays pinned."""
    shape = {}
    for cid, node in form.shape.items():
        if node["parent_id"] == board:
            continue
        row = node.copy()
        if cid == board:
            for box in ("rel_bbox","screen_bbox"):
                row[box] = row[box][:3]
        shape[cid] = row
    _require(board in shape)
    return intent.digest([shape, {k:v for k,v in form.expected.items() if k in shape}])


@dataclass
class Plan:
    layout: tuple[Field,...]
    board: str
    values: dict
    links: dict
    button: object
    outside: str
    approved: dict
    deferred: set

    def binding(self):
        return intent.digest([[asdict(f) for f in self.layout], self.board, self.approved,
                              sorted(self.deferred), self.outside, self.button.control_id])

    def content_digest(self):
        """Bind duplicate requests to the complete intended document.

        Initial and expanded panels have different HWNDs and input counts.
        Only the permission, never the business content, depends on these.
        """
        return intent.digest(["dependent-sheet-v1", [asdict(f) for f in self.layout],
                              self.values | self.approved])

    def check_options(self, backend, controls):
        # A Win32 ComboBox can keep the same handle, text and style while
        # changing the meaning or order of its other entries.
        indexed = {n.control_id:n for n in controls}
        for spec in self.layout:
            if spec.kind == "combo" and spec.label in self.values:
                node = indexed.get(self.links[spec.label, ""])
                _require(node is not None)
                _verify_combo(backend, node, spec, self.values[spec.label])

    def advance(self, previous, fresh, controls, binding, value, unresolved):
        """The application may replace field and submit HWNDs only on a planned reveal."""
        name = binding.label
        _require(self.approved.get(name) == value and binding.key == name)
        expected = next_values(self.layout, self.values, name, value)
        actual, links, button = _read_sheet(controls, fresh, self.board, self.layout)
        _require(actual == expected and _outside(fresh,self.board) == self.outside)
        _require(set(unresolved) == self.approved.keys() - actual.keys())
        old_frame = previous.shape[self.board]["screen_bbox"]
        new_frame = fresh.shape[self.board]["screen_bbox"]
        old_btn, new_btn = self.button.screen_bbox, button.screen_bbox
        _require(self.button.win_style == button.win_style)
        _require(old_btn[0] == new_btn[0] and old_btn[2:] == new_btn[2:]
                 and new_btn[1]-old_btn[1] == new_frame[3]-old_frame[3])
        if expected.keys() == self.values.keys():
            # Without a reveal no instances may change. A radio selection moves
            # the OS tab stop from the old option to the new one.
            _require(self.links == links and previous.shape.keys() == fresh.shape.keys())
            for cid, old in previous.shape.items():
                current = fresh.shape[cid]
                if binding.kind == "radio" and cid in {v for (k,_),v in links.items() if k == name}:
                    old = old | {"win_style":old["win_style"] & ~0x10000}
                    current = current | {"win_style":current["win_style"] & ~0x10000}
                _require(old == current)
        stationary = []
        for field, new_field in zip(_visible(self.layout,self.values), _visible(self.layout,actual)):
            if field != new_field:
                break
            stationary.append(field.label)
        for key, prior in self.links.items():
            cid = links[key]
            before, after = previous.shape[prior], fresh.shape[cid]
            mask = ~0x10000 if key[1] else -1
            _require(before["class_name"] == after["class_name"]
                     and (before["win_style"] & mask) == (after["win_style"] & mask))
            if key[0] in stationary:
                _require(before["screen_bbox"] == after["screen_bbox"]
                         and before["rel_bbox"] == after["rel_bbox"])
            fresh.original[cid] = previous.original[prior]
            if prior in previous.attempted:
                fresh.attempted.add(cid)
        self.links, self.values, self.button = links, actual, button


def plan(controls, form, params, missing, button):
    env = [n for n in controls if n.evidence_role == "environment"]
    if not env:
        return None
    labels = {n.text for n in controls if n.class_name.casefold() == "static"}
    matches = [layout for layout in _LAYOUTS if any(f.when and f.when[0] in labels for f in layout)]
    if not matches:
        return None
    _require(len(env)==1 and len(matches)==1 and button is not None and button.native_id == "900")
    layout = matches[0]
    _require(env[0].text in {"基准 · 逐格标签", "调整次序"})
    if env[0].text == "调整次序":
        layout = layout[::-1]
    board = button.parent_id
    _require(board and env[0].parent_id != board)
    current, links, save = _read_sheet(controls, form, board, layout)
    _require(save.control_id == button.control_id)
    approved = validate_request(layout, params)
    _require(set(missing) == approved.keys() - current.keys())
    _require(current.keys() <= {f.label for f in _visible(layout,approved)})
    _require(all(k in links.values() or k == env[0].control_id for k in form.expected))
    return Plan(layout, board, current, links, save, _outside(form,board), approved, set(missing))
