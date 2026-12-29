"""Bind a desktop approval to the complete document and each actual edit."""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import asdict
import hashlib
from io import BytesIO
import re

from PIL import Image

from . import desktop_fields as fields, desktop_money as money, desktop_outcome, desktop_tabs as tabs, intent
from .desktop_adapter import _DESKTOP_INPUT_CLASSES, _pair_neighbor_label, control_kind
from .desktop_target import WindowRefused


active = ContextVar("desktop_document", default=None)


def _refuse(message="窗口内容、字段或操作控件已变化，已停止写入。"):
    raise WindowRefused("INPUT_UNVERIFIED", message)


def canvas_signature(png, box):
    if not box:
        return None
    with Image.open(BytesIO(png)) as picture:
        x, y, w, h = box
        rect = (round(x * picture.width), round(y * picture.height),
                round((x + w) * picture.width), round((y + h) * picture.height))
        return rect, hashlib.sha256(picture.crop(rect).convert("RGB").tobytes()).hexdigest()


def native_canvas(declaration, controls, goal, box):
    """A colored area alone has neither a business action nor a safe message destination."""
    approved = [s for s in declaration.controls if s.action == "click_canvas" and s.class_name
                and s.control_type == "CanvasRegion" and s.field_key == declaration.submit_control_key
                and s.control_name == goal]
    if len(approved) != 1:
        _refuse("未登记此自绘控件的提交动作。")
    x, y, w, h = box
    matches = [n for n in controls if n.class_name == approved[0].class_name and n.control_id.isdecimal()
               and n.visible and n.enabled and not n.read_only]
    if len(matches) != 1:
        _refuse()
    left, top, width, height = matches[0].rel_bbox
    if not (left < x + w / 2 < left + width and top < y + h / 2 < top + height):
        _refuse()
    return matches[0]


def _read(backend, hwnd, controls, grid, read_uia, *, navigation_from=""):
    """UIA text is an accessible name, never a substitute for the current value."""
    shape, values, labels = {}, {}, {}
    indicator = getattr(grid.native, "indicator", None) if grid else None
    uia = {n.control_id for n in controls if n.class_name.lower() in _DESKTOP_INPUT_CLASSES
           and n.class_name.lower().startswith("uia:")}
    live = read_uia(hwnd, uia)
    if uia != live.keys():
        _refuse("无法核验全部 UIA 字段。")
    headers = tabs.passive_tab_headers(backend, hwnd, controls, navigation_from=navigation_from)
    for node in controls:
        cid = node.control_id
        if not cid or cid in shape:
            _refuse("控件标识缺失或重复。")
        if node.evidence_role == "unverified" and cid not in headers:
            _refuse(f"控件身份、标签或选项与可核验证据不一致（{node.class_name}）。")
        attributes = shape[cid] = asdict(node)
        if node.evidence_role == "tabular":
            if not (node.visible and node.read_only and control_kind(node.class_name) == "edit"
                    and node.win_style & 4 and "\t" in node.text):
                _refuse()
            # Keep the entire independent register frozen until the save boundary.
            continue
        if indicator is not None and cid == str(indicator) and node.class_name.lower() == "static":
            # The inventory editor separately checks its row, item, status and value.
            attributes.pop("text")
        if control_kind(node.class_name) in _DESKTOP_INPUT_CLASSES:
            if not node.visible:
                _refuse("存在无法核验的隐藏输入框。")
            label = _pair_neighbor_label(node, controls)
            if not label and node.win_style & 4 and control_kind(node.class_name) == "edit":
                from .desktop_candidates import message_area
                if message_area(node.text):
                    # Frozen value in the form, never a destination or an
                    # exemption from the full-record check.
                    label = "消息区（保持原值）"
            if not label or not label.strip():
                kind = control_kind(node.class_name)
                _refuse(f"无法确认{kind}控件的用途，请检查未命名输入框或下拉框（控件 {cid}）。")
            labels[cid] = label
            value = live[cid] if cid in uia else attributes.pop("text")
            values[cid] = value.replace("\r\n", "\n")
        elif fields.switch_kind(node):
            if node.evidence_role=="grep.link" and not node.enabled:
                # Observe only. The activation API still rejects inactive controls.
                from ctypes import wintypes
                handle=wintypes.HWND(int(node.control_id))
                if (not backend._user32.IsChild(wintypes.HWND(hwnd),handle)
                        or backend._user32.IsWindowEnabled(handle)):
                    _refuse()
                flag=backend._send_message(handle,0x00F0,0,0)
                flag=bool(flag) if flag in (0,1) else None
            else:
                flag = fields.checked(backend, node)
            if flag is None:
                _refuse("无法核验全部选项。")
            values[cid] = str(flag).lower()
    return shape, values, labels


def _amount_label(label):
    return tabs._risk_field(label) and not money._FREQUENCY.search(money._field(label)[2])


def _validate_amounts(values):
    for key, value in values.items():
        if _amount_label(key) and money.amount(value) is None:
            from .desktop_help import safe_field
            _refuse(f"「{safe_field(key,1)}」的金额或数量为空或无法读取，未继续写入。")


def _draft_progress(before, after, attempted):
    """Accept a single passive footer entering edit mode, never a changed data label."""
    if not attempted or before.keys() != after.keys():
        return False
    changed = [k for k in before if before[k] != after[k]]
    if len(changed) != 1:
        return False
    key, = changed
    old, new = before[key], after[key]
    if (control_kind(old["class_name"]) != "static" or not old["visible"] or old["evidence_role"]
            or old | {"text": new["text"]} != new):
        return False
    # A status line must span the edited fields, below their parent-local bounds.
    x, y, w, _ = old["rel_bbox"]
    for cid in attempted:
        field = before[cid]
        left, top, width, height = field["rel_bbox"]
        if (control_kind(field["class_name"]) != "edit" or field["parent_id"] != old["parent_id"]
                or top + height > y or not x <= left + width / 2 <= x + w):
            return False
    # Only a draft marker and a reminder that review is still required. No
    # amounts, identifiers, completion notices, choices or error messages.
    start = re.fullmatch(r"(待提交|待录入|待复核|待审核|草稿)\s*[·•]\s*([\u4e00-\u9fff]{2,32})", old["text"])
    if not start or re.search(r"金额|数量|账户|单价|付款|支付|银行|失败|拒绝|错误|已通过", start[2]):
        return False
    return bool(re.fullmatch(
        r"正在(?:录入|编辑|复核|审核)\s*[·•]\s*(?:修改后|提交后)?仍?需(?:要)?(?:重新|手动|人工)?(?:复核|审核|确认|核对)",
        new["text"]))


class Form:
    """Only edits already issued by this Runner may change the expected observation."""

    def __init__(self, agent, hwnd, controls, menus, grid, read_uia, *, navigation_from=""):
        self.backend, self.hwnd = agent.backend, hwnd
        self.deltas = getattr(agent, "deltas", [])
        self.team = getattr(agent, "team", None)
        self.menus = dict(menus)
        self.grid, self.read_uia = grid, read_uia
        self.navigation_from = navigation_from
        self.shape, self.expected, self.labels = _read(self.backend, hwnd, controls, grid, read_uia,
                                                       navigation_from=navigation_from)
        self.original = self.expected.copy()
        self.approved = {}
        self.keys = {}
        self.attempted = set()
        self.action_started = False
        self.review_plan = None
        self.review_verified = False
        self.save_control = ""
        self.notice = None
        self.page = ""
        self.parent_evidence=None
        names = {fields.normalized(s) for s in self.labels.values()}
        # A shared native column header is paired with "1行单价", "2行单价", etc.
        names |= {re.sub(r"^\d+行", "", name) for name in names}
        for node in controls:
            if control_kind(node.class_name) in {"static", "label", "tlabel"}:
                label = node.text.strip().rstrip(":：*＊")
                parts=re.split(r"[:：]",label,maxsplit=1)
                if len(parts)==2 and _amount_label(parts[0]):
                    from .desktop_flow import parent_risk_values
                    parent = parent_risk_values()
                    value = money.amount(parts[1])
                    name = money._field(parts[0])[2]
                    if (not parent or value is None or name not in parent[1]
                            or money.amount(parent[1][name])!=value or fields.normalized(parts[0]) in names
                            or (self.parent_evidence and self.parent_evidence!=parent)):
                        _refuse("摘要金额无法与同单号父窗口的独立字段核实。")
                    self.parent_evidence=parent
                elif _amount_label(label) and fields.normalized(label) not in names:
                    _refuse("风险字段缺少可核验的输入控件。")

    def project(self, bindings, edits, tab):
        """Use the actual field's name and its final value. Preserve repeated charges."""
        self.page = tab.page if tab else ""
        for key, binding in bindings.items():
            self.keys[binding.node.control_id] = key
            value = edits[key]
            if binding.kind:
                value = fields.checkbox(value) if binding.kind == "check" else True
                value = str(value).lower()
            self.approved[binding.node.control_id] = str(value).replace("\r\n", "\n")
        final = self.expected | self.approved
        policy = {}
        for cid, name in self.labels.items():
            if not tabs._risk_field(name):
                continue
            label = f"{tab.page}::{name}" if tab else name
            if label in policy:
                _refuse("存在重名风险字段，请核对明细行号。")
            policy[label] = final[cid]
        if tab:
            for key, value in tab.policy_values.items():
                if key in policy and str(value) != policy[key]:
                    _refuse("标签页和当前窗口的金额读数不一致。")
                policy[key] = value
        if self.parent_evidence:
            for key,value in self.parent_evidence[1].items():
                if any(money._field(k)[2]==key for k in policy):
                    _refuse("父子窗金额字段重复，无法唯一核对。")
                policy[key]=value
        _validate_amounts(policy)
        return policy

    def binding(self):
        grid = self.grid
        inventory = (grid.native.key, grid.native.count, grid.before, grid.target, grid.cells) if grid else None
        data = [self.shape, self.original, self.approved, self.labels, self.menus, inventory]
        if self.parent_evidence:
            data.append(self.parent_evidence)
        return intent.digest(data)

    def document_number(self):
        """Include labeled UIA values. A supplied reference cannot outrank the actual document."""
        final = self.original | self.approved
        number = desktop_outcome._document((name, final[cid].strip()) for cid, name in self.labels.items())
        if number == "":
            _refuse("窗口单号为空或存在多个候选，请核对所属单据。")
        return number

    def profile_risk(self, profile, tab):
        """Apply the registered threshold to the actual destination, regardless of request spelling."""
        if not profile or not profile.require_approval_for_high_risk or not profile.high_risk_threshold_field:
            return None
        key = profile.high_risk_threshold_field
        aliases = {fields.normalized(key)}
        aliases.update(fields.normalized(spec.control_name) for spec in profile.controls
                       if spec.field_key == key and spec.control_name)
        final = self.original | self.approved
        values = [final[cid] for cid, name in self.labels.items() if fields.normalized(name) in aliases]
        if tab:
            values.extend(value for name, value in tab.policy_values.items()
                          if not name.startswith(tab.page + "::") and fields.normalized(name.partition("::")[2]) in aliases)
        if len(values) != 1:
            _refuse("无法唯一识别应用配置指定的风险字段。")
        try:
            return money.profile_limit_reason(profile, values[0])
        except ValueError as exc:
            _refuse(str(exc))

    def content_digest(self, tab):
        """Bind replay to projected business values, excluding transient HWNDs and prior edits."""
        final = self.original | self.approved
        rows = []
        for cid in sorted(final, key=lambda key: self.shape[key]["rel_bbox"][1::-1]):
            name = self.labels.get(cid, self.shape[cid].get("text", ""))
            rows.append((name, final[cid]))
        grid = self.grid
        inventory = (grid.native.count, grid.target, grid.cells) if grid else None
        return intent.digest([rows, tab.fields_digest if tab else None, inventory])

    def matches(self, controls):
        if self.parent_evidence:
            from .desktop_flow import parent_risk_values
            if self.parent_evidence!=parent_risk_values():
                return False
        inspect = getattr(self.backend, "inspect_menu_tree", None)
        if (inspect(self.hwnd) if inspect else {}) != self.menus:
            return False
        fresh = _read(self.backend, self.hwnd, controls, self.grid, self.read_uia,
                      navigation_from=self.navigation_from)
        if self.save_control and self.attempted:
            old=self.shape.get(self.save_control)
            changed=fresh[0].get(self.save_control)
            if old and changed and not old["enabled"] and changed["enabled"]:
                # Only this exact pre-bound save may become enabled after input.
                expected=dict(old,enabled=True,win_style=old["win_style"] & ~0x08000000)
                if changed==expected:
                    self.shape[self.save_control]=changed
        from .legacy_observation import query_transition
        if query_transition(self,fresh):
            self.shape=fresh[0]
            return True
        if (not self.action_started and self.attempted and fresh[1:]==(self.expected,self.labels)
                and fresh[0].keys()==self.shape.keys()):
            changed = [cid for cid in self.shape if self.shape[cid]!=fresh[0][cid]]
            if len(changed)==1:
                cid = changed[0]
                old, now = self.shape[cid], fresh[0][cid]
                if (control_kind(old["class_name"])=="static" and old.get("text") in ("尚未保存","未保存","Unsaved")
                        and now.get("text") in ("正在编辑，修改尚未保存","正在编辑，尚未保存","Editing, unsaved")
                        and old["visible"] and not old["evidence_role"] and old|{"text":now["text"]}==now):
                    self.shape = fresh[0]
                    return True
        if (not self.action_started and fresh[1:] == (self.expected, self.labels)
                and _draft_progress(self.shape, fresh[0], self.attempted)):
            self.shape = fresh[0]
            return True
        if fresh == (self.shape, self.expected, self.labels):
            return True
        from .desktop_delta import classify
        delta = classify(self.shape, fresh[0], self.expected, self.attempted)
        drift={k for k in self.expected.keys() & fresh[1].keys() if self.expected[k]!=fresh[1][k]}
        delta["value_changes"]=len(drift)
        if drift and delta["kind"]=="changed":
            delta["kind"]="value_changed"
        delta["safe"] = bool(delta["safe"] and not self.action_started and not self.review_plan
                             and fresh[1:] == (self.expected, self.labels))
        if len(self.deltas) < 10 and (not self.deltas or self.deltas[-1] != delta):
            self.deltas.append(delta)
            if self.team and self.team.vision and not delta["safe"]:
                from .desktop_delta import diagram
                self.team.picture = diagram(self.shape, fresh[0],drift)
        if delta["safe"]:
            self.shape = fresh[0]
            return True
        return False

    def edit(self, node, value, *, restore=False):
        cid = node.control_id
        value = str(value).replace("\r\n", "\n")
        if cid not in self.approved or (self.original if restore else self.approved).get(cid) != value:
            _refuse()
        self.expected[cid] = value
        self.attempted.add(cid)

    def partial(self):
        return not self.action_started and bool(self.attempted or (self.grid and self.grid.attempts))

    def observations(self, scan):
        """Read the bound inputs without actions. Unreadable and replaced controls stay unknown."""
        rows = list(self.grid.observations()) if self.grid else []
        try:
            shape, values, labels = _read(self.backend, self.hwnd, scan(), self.grid, self.read_uia,
                                         navigation_from=self.navigation_from)
        except Exception:
            shape, values, labels = {}, {}, {}
        for cid, before in self.original.items():
            known = (shape.get(cid) == self.shape[cid] and cid in values
                     and labels.get(cid) == self.labels.get(cid))
            changed = values[cid] != before if known else None
            if cid not in self.keys and (not changed or cid not in self.labels):
                continue
            attempted = cid in self.attempted
            rows.append(dict(field=self.keys.get(cid) or self.labels[cid], attempted=attempted,
                             changed=changed, verified=values[cid] == self.approved[cid]
                             if known and attempted else None))
            if (not attempted and known and changed is False and cid in self.approved
                    and values[cid]==self.approved[cid]):
                rows[-1]["unchanged_verified"]=True
        return rows
