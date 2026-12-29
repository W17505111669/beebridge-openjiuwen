"""Bind conditional native inputs by observed labels and an explicit operator request."""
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


def _catalog(form, node):
    from .desktop_combo import native_options
    from .desktop_target import active
    lease = active.get()
    _require(lease and lease.backend is form.backend and lease.hwnd == form.hwnd)
    try:
        result = native_options(lease, node)
        _require(result and result == native_options(lease,node) and result[0]==node.text)
        return tuple(result[1])
    except (OSError, ValueError, AttributeError, TypeError):
        _require(False, "联动下拉选项不完整，暂时无法安全重绑。")


def _observe(form, controls, board, action):
    from .desktop_adapter import control_kind
    nodes = [n for n in controls if n.parent_id==board]
    _require(board in form.shape and nodes)
    _require(len({n.control_id for n in nodes})==len(nodes))
    frame = form.shape[board]["screen_bbox"]
    x,y,w,h = frame
    button = None
    passive = []
    slots = {}
    labels = {}
    for n in nodes:
        cid = n.control_id
        kind = control_kind(n.class_name)
        left, top, width, height = n.screen_bbox
        _require(n.visible and n.enabled and x<=left<left+width<=x+w and y<=top<top+height<=y+h)
        if kind in ("static","label"):
            _require(n.text and n.text not in labels)
            labels[n.text] = n
            continue
        switch = fields.switch_kind(n)
        if kind=="button" and not switch:
            if action is None:
                # In a draft, buttons are observations only. Never bind an invocation target.
                passive.append((n.class_name,n.text,n.native_id,n.win_style,n.read_only))
            else:
                _require(button is None and n.text==action and not n.read_only)
                button=n
            continue
        _require(kind in ("edit","combobox") or switch in ("radio","check"))
        label = _pair_neighbor_label(n,controls)
        _require(label and cid in form.expected)
        key = (label,n.text if switch=="radio" else "")
        _require(key not in slots and (not switch or not n.read_only))
        options = _catalog(form,n) if kind=="combobox" else ()
        style = n.win_style & ~0x10000 if switch=="radio" else n.win_style
        slots[key]=(kind,switch,n.read_only,style,options,form.expected[cid],cid)
    _require((action is None or button) and set(labels)=={key[0] for key in slots})
    for key, slot in slots.items():
        n = form.shape[slot[-1]]
        lx,ly,lw,lh = labels[key[0]].screen_bbox
        left,top,width,height = n["screen_bbox"]
        _require(lx+lw <= left and max(ly,top)<min(ly+lh,top+height),key[0])
    return slots,button,tuple(sorted(passive))


def _dependent_content(button, values):
    return intent.digest(["dependent-input", button.text if button else None, values])


def revealed_content(form, params, button):
    """Recognize a fully populated branch after the selector revealed its inputs."""
    from .desktop_adapter import control_kind
    if not button or not params or set(form.keys.values()) != set(params):
        return None
    editable = {cid for cid in form.original if not form.shape[cid]["read_only"]}
    if editable != form.approved.keys() or len(editable) != len(params):
        return None
    has_selector = False
    for cid in editable:
        node = form.shape[cid]
        if (node["parent_id"] != button.parent_id or form.labels.get(cid) != form.keys[cid]
                or form.original[cid] != form.approved[cid]):
            return None
        has_selector |= control_kind(node["class_name"]) == "combobox"
    return _dependent_content(button, params) if has_selector else None


@dataclass
class Plan:
    board: str
    button: object
    outside: str
    approved: dict
    deferred: set
    slots: dict
    form: object
    passive: tuple = ()

    def binding(self):
        return intent.digest([self.board,self.outside,self.approved,sorted(self.deferred),self.passive,
                              [[*k,*v] for k,v in sorted(self.slots.items())]])

    def content_digest(self):
        return _dependent_content(self.button, self.approved)

    def check_options(self,backend,controls):
        by_id = {n.control_id:n for n in controls}
        for slot in self.slots.values():
            if slot[0]=="combobox":
                _require(slot[-1] in by_id and _catalog(self.form,by_id[slot[-1]])==slot[4])

    def advance(self, previous, fresh, controls, binding, value, unresolved):
        _require(binding.key==binding.label and binding.label in self.approved)
        _require(_outside(fresh,self.board)==self.outside and set(unresolved)<=self.deferred)
        current, action, passive = _observe(fresh,controls,self.board,self.button.text if self.button else None)
        _require(passive==self.passive,"非录入按钮已变化。")
        if self.button:
            _require(action.win_style==self.button.win_style and action.class_name==self.button.class_name)
        _require(self.slots.keys()<=current.keys())
        added = current.keys()-self.slots.keys()
        _require({k[0] for k in added} == self.deferred-set(unresolved))
        if not added:
            _require((not self.button or action.control_id==self.button.control_id) and previous.shape.keys()==fresh.shape.keys())
        for key,slot in current.items():
            name,choice=key
            if key in added:
                _require(not choice and not slot[2] and slot[0] in ("edit","combobox") and slot[-2]=="",name)
                _require(not (slot[0]=="edit" and slot[3] & (0x20|0x800|0x2000)),name)
                continue
            old=self.slots[key]
            expected=old[-2]
            if name==binding.label:
                expected=str(choice==value).lower() if choice else value
            _require(old[:5]==slot[:5] and slot[-2]==expected,name)
            if not added:
                _require(old[-1]==slot[-1] and previous.shape[old[-1]]["screen_bbox"]==fresh.shape[slot[-1]]["screen_bbox"])
        self.slots,self.button,self.form,self.deferred=current,action,fresh,set(unresolved)
        if added:
            fresh.deltas.append(dict(kind="dependent_inputs",added=len(added),removed=0,changed=1,
                                     inputs=len(added),passive=0,safe=True))


def plan(controls, form, params, missing, button, *, fill_only=False):
    """Never infer hidden values. Only requested fields on one observed switching panel can appear."""
    from .desktop_adapter import control_kind
    from .desktop_tabs import _risk_field
    if not missing or not form:
        return None
    if fill_only:
        _require(button is None)
        boards={n.parent_id for n in controls if n.enabled and n.visible and not fields.protected(n)
                and (fields.switch_kind(n) or control_kind(n.class_name)=="combobox")
                and _pair_neighbor_label(n,controls) in params}
        if len(boards)!=1 or not boards.issubset(form.shape):
            return None
        board=next(iter(boards))
    else:
        if not button or button.parent_id not in form.shape:
            return None
        board=button.parent_id
    if not any(n.parent_id==board and (fields.switch_kind(n) or control_kind(n.class_name)=="combobox")
               for n in controls):
        return None
    _require(all(isinstance(k,str) and k.strip() and not _risk_field(k) and "#" not in k
                 and isinstance(params[k],str) and params[k].strip() for k in missing),
             "无法预授权未显示的风险字段、同名字段或空值。")
    slots,action,passive=_observe(form,controls,board,button.text if button else None)
    names={k[0] for k,v in slots.items() if not v[2]}
    _require(names==set(params)-set(missing) and (fill_only or action.control_id==button.control_id),
             "联动前请核对当前页面的全部可编辑字段。")
    _require(all(k in {s[-1] for s in slots.values()} or form.shape[k]["read_only"] for k in form.expected))
    return Plan(board,action,_outside(form,board),dict(params),set(missing),slots,form,passive)
