"""Zero-touch autonomous desktop onboarding & execution agent (no manual setup required)."""
from __future__ import annotations

import base64

from packages.swarm_agents.runtime import Run, WriteGate
from .config import get_settings, is_local_only
from . import desktop_target, desktop_tabs, desktop_grid, desktop_flow, desktop_form, desktop_session, intent
from .saga_checkpointer import InterruptRecord, PersistentInterruptCheckpointer, PolicyEngine
from contextvars import ContextVar

_write_gate = ContextVar("desktop_write_gate", default=None)
_grid_plan = ContextVar("desktop_grid_plan", default=None)
import ctypes
import json
import logging
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from packages.openjiuwen_legacy_mcp.audit_facts import evidence, projection
from packages.openjiuwen_legacy_mcp import desktop_choices, desktop_identity, desktop_fields, desktop_outcome, desktop_uia
from packages.openjiuwen_legacy_mcp.user_settings import load_user_settings
from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.openjiuwen_legacy_mcp.desktop_adapter import (
    _DESKTOP_BUTTON_CLASSES,
    is_input_candidate,
    _NON_INTERACTIVE_DESKTOP_CLASSES,
    DesktopControlNode,
    DesktopSnapshotTwin,
    Win32DesktopBackend,
    _detect_canvas_regions,
    _is_lazarus_container_node,
    _pair_neighbor_label,
    control_kind,
    inspect_controls_hybrid,
    inspect_desktop_window_to_profile,
)
from packages.openjiuwen_legacy_mcp.desktop_uia import uia_invoke_control, uia_set_text
from packages.openjiuwen_legacy_mcp.sanitizer import sanitize_text
from packages.openjiuwen_legacy_mcp.schemas import AuditBundle, DesktopAppProfile
from packages.openjiuwen_legacy_mcp.windows_ocr import extract_ocr_words_from_png

logger = logging.getLogger(__name__)

_PLACEHOLDER_LLM_KEYS: frozenset[str] = frozenset(
    {
        "",
        "your_api_key_here",
        "your_vlm_api_key_here",
        "changeme",
        "change-me",
        "placeholder",
        "sk-placeholder",
        "none",
        "null",
    }
)

_CN_EN_SYNONYMS: Tuple[Tuple[Tuple[str, ...], Tuple[str, ...]], ...] = (
    (("运行", "执行", "启动", "仿真", "模拟", "提交"), ("run", "execute", "start", "sim", "simulation", "submit")),
    (("自动出图", "出图", "画图", "波形", "绘图"), ("auto", "plot", "analysis", "chart")),
    (("选项", "设置", "偏好", "配置"), ("options", "preferences", "settings", "customize")),
    (("采样率", "采样"), ("sample", "rate", "fs")),
    (("频率", "载波"), ("freq", "frequency", "carrier")),
    (("振幅", "幅值"), ("amp", "amplitude")),
    (("随机种子", "种子"), ("random", "seed")),
    (("微图", "跨度"), ("microplot", "span")),
    (("噪声", "温度"), ("noise", "temperature", "deg")),
    (("信噪比",), ("snr", "noise", "floor")),
    (("单号", "编号", "代号"), ("id", "token", "case", "ref")),
    (("重置全部", "恢复默认"), ("reset", "all", "defaults")),
    (("删除", "清空"), ("delete", "remove", "clear")),
    (("退出", "关闭"), ("exit", "quit", "close")),
    (("文本", "正文", "内容", "文档", "编辑", "输入"), ("text", "editor", "content", "document", "body", "input", "note")),
    (("搜索", "查找", "检索", "过滤"), ("search", "find", "filter", "query")),
    (("保存", "另存为"), ("save", "save as")),
    (("确定", "确认"), ("ok", "confirm", "apply")),
    (("取消",), ("cancel",)),
)

_DESTRUCTIVE_TOKENS = (
    "delete",
    "remove",
    "format",
    "wipe",
    "reset all",
    "disconnect all",
    "uninstall",
    "exit",
    "quit",
    "清空",
    "删除",
    "重置全部",
    "格式化",
)

_SUBMIT_GOAL_TOKENS: Tuple[str, ...] = (
    "run",
    "execute",
    "start",
    "sim",
    "simulation",
    "submit",
    "运行",
    "执行",
    "启动",
    "仿真",
    "模拟",
    "提交",
)

_SENSITIVE_LABEL_TOKENS: Tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "密码",
    "口令",
    "密钥",
)


def _has_live_llm_env() -> Tuple[bool, str, str, str]:
    """检查当前环境变量是否存在真实非占位 LLM_BASE_URL 与 LLM_API_KEY。"""
    if is_local_only():
        return False, "", "", ""
    base_url = (os.getenv("LLM_BASE_URL") or "").strip().rstrip("/")
    api_key = (os.getenv("LLM_API_KEY") or "").strip()
    model = (os.getenv("LLM_MODEL_NAME") or "qwen-plus").strip() or "qwen-plus"
    key_low = api_key.lower()
    valid = (
        base_url.startswith(("http://", "https://"))
        and key_low not in _PLACEHOLDER_LLM_KEYS
        and not key_low.startswith("your_")
    )
    return valid, base_url, api_key, model


def _extract_json_array(raw_text: str) -> List[Any]:
    cleaned = (raw_text or "").strip()
    fence = re.search(r"```(?:json)?\s*(\[.*\])\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        bracket = re.search(r"\[.*\]", cleaned, re.DOTALL)
        if bracket:
            cleaned = bracket.group(0)
    parsed = json.loads(cleaned)
    if not isinstance(parsed, list):
        raise ValueError("LLM planner response is not a JSON array")
    return parsed


def _collect_action_suggestions(
    profile: DesktopAppProfile,
    controls: List[DesktopControlNode],
    *,
    limit: int = 6,
) -> List[str]:
    """从已发现 Profile 的按钮与菜单中提取最多 limit 条可用动作建议（去重保序）。"""
    buttons: List[str] = []
    seen_low: set[str] = set()
    for spec in profile.controls:
        if spec.control_type in {"Button", "MenuItem"} or spec.action == "click":
            name = spec.control_name.strip()
            if name and name.lower() not in seen_low:
                seen_low.add(name.lower())
                buttons.append(name)
    for node in controls:
        if control_kind(node.class_name) in _DESKTOP_BUTTON_CLASSES:
            name = node.text.replace("&", "").strip()
            if name and name.lower() not in seen_low:
                seen_low.add(name.lower())
                buttons.append(name)

    menus: List[str] = []
    for menu_path in profile.menu_commands:
        clean_path = menu_path.strip()
        if clean_path and clean_path.lower() not in seen_low:
            seen_low.add(clean_path.lower())
            menus.append(clean_path)

    if buttons and menus:
        btn_quota = min(len(buttons), max(1, limit // 2))
        menu_quota = min(len(menus), limit - btn_quota)
        combined = buttons[:btn_quota] + menus[:menu_quota]
        if len(combined) < limit:
            combined.extend(buttons[btn_quota : btn_quota + (limit - len(combined))])
        if len(combined) < limit:
            combined.extend(menus[menu_quota : menu_quota + (limit - len(combined))])
        return combined[:limit]
    return (buttons or menus)[:limit]


def _expand_tokens(text: str) -> set[str]:
    low = (text or "").lower().replace("&", " ")
    tokens = set(re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]+", low))
    expanded = set(tokens)
    for tok in list(tokens):
        for sub in tok.split("_"):
            if sub:
                expanded.add(sub)
    for cn_group, en_group in _CN_EN_SYNONYMS:
        hit_cn = any(term in low for term in cn_group)
        hit_en = any(term in expanded for term in en_group)
        if hit_cn or hit_en:
            expanded.update(cn_group)
            expanded.update(en_group)
    return expanded


def _semantic_match_score(query: str, candidate: str) -> float:
    q_low = (query or "").strip().lower()
    c_low = (candidate or "").strip().lower()
    if not q_low or not c_low:
        return 0.0
    if q_low == c_low:
        return 1.0
    if q_low in c_low or c_low in q_low:
        return 0.90
    q_toks = _expand_tokens(q_low)
    c_toks = _expand_tokens(c_low)
    if not q_toks or not c_toks:
        return 0.0
    overlap = len(q_toks & c_toks)
    if overlap == 0:
        return 0.0
    # Reward matching all query intent tokens while slightly preferring concise specific candidates
    recall = overlap / max(1, len(q_toks))
    precision = overlap / max(1, len(c_toks))
    return round(0.72 * recall + 0.28 * precision, 4)


def _is_destructive_action(text: str) -> bool:
    low = (text or "").lower().replace("&", "")
    return any(tok in low for tok in _DESTRUCTIVE_TOKENS)


def _is_sensitive_label(text: str) -> bool:
    low = (text or "").lower()
    return any(tok in low for tok in _SENSITIVE_LABEL_TOKENS)


@dataclass
class AutoDesktopRunResult:
    """Zero-touch autonomous desktop discovery & execution report."""

    run_id: str
    status: str
    window_title: str
    profile_id: str
    discovery_ms: float
    total_ms: float
    controls_discovered: int
    menus_discovered: int
    business_id: str = ""
    action_id: str = ""
    root_run_id: str = ""
    approval_id: str = ""
    interrupt_id: str = ""
    idempotent_replay: bool = False
    active_page: str = ""
    next_window: str = ""
    approval_context: Dict[str, Any] = field(default_factory=dict)
    fields_updated: Dict[str, str] = field(default_factory=dict)
    readback_verified: Dict[str, bool] = field(default_factory=dict)
    menu_command_executed: str = ""
    button_clicked: str = ""
    opened_dialog_title: str = ""
    som_marks_count: int = 0
    outbound_twin_actions: int = 0
    tier_used: str = "ZeroTouch_Auto"
    compiled_zero_token: bool = False
    audit_sha256: str = ""
    audit: Dict[str, Any] = field(default_factory=dict)
    message: str = ""
    snapshot_b64: str = ""
    som_screenshot_b64: str = ""
    discovered_profile: Dict[str, Any] = field(default_factory=dict)
    step_timeline: List[Dict[str, Any]] = field(default_factory=list)
    suggestions: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data.update(data.pop("audit"))
        return data


def verified_value(control_id: str, expected: str, actual: Dict[str, str]) -> bool:
    if not control_id or control_id not in actual:
        return False
    return actual[control_id].replace("\r\n", "\n") == expected.replace("\r\n", "\n")


def unconfirmed(params: Dict[str, Any], verified: Dict[str, bool]) -> List[str]:
    return [key for key in params if verified.get(key) is not True]


def _read_uia_values(hwnd: int, control_ids: set[str]) -> Dict[str, str]:
    """UIA discovery exposes accessible names. Read current values by exact AutomationId."""
    values: Dict[str, str] = {}
    if not control_ids or not desktop_uia.is_uia_available():
        return values
    with desktop_uia.auto.UIAutomationInitializerInThread():
        root = desktop_uia.auto.ControlFromHandle(hwnd)
        if root is None:
            return values
        for cid in control_ids:
            aid = cid[4:]
            node = desktop_uia._find_best_uia_control(
                root, desktop_uia._UIA_TEXT_CONTROL_TYPES, "", automation_id=aid,
            )
            if (node is not None and aid and desktop_uia._safe_automation_id(node) == aid
                    and desktop_uia._safe_is_enabled(node) and not desktop_uia._is_read_only(node)):
                value = desktop_uia._read_uia_control_value(node)
                if value is not None:
                    values[cid] = value
    return values


class DesktopAutoAgent:
    """全自动桌面软件接入与执行代理：零人工配置，自动菜单+邻近标签/UIA探测、语义填表与安全执行。"""

    def __init__(
        self,
        *,
        backend: Optional[Win32DesktopBackend] = None,
        skills_root: Optional[Path] = None,
        audit_ledger: Optional[AuditLedger] = None,
    ) -> None:
        self.backend = backend or Win32DesktopBackend(action_delay_s=0.10)
        self.twin = DesktopSnapshotTwin()
        self.profiles_dir: Optional[Path] = None
        self.continuation = ""
        self.workflow_root = ""
        self.execution = None
        self.checkpointer = None
        self.continuation_document = ""
        self.approval: tuple[PersistentInterruptCheckpointer, InterruptRecord] | None = None
        self.skills_root = Path(skills_root) if skills_root else Path("packages/swarm_agents/skills")
        runtime = get_settings().repo_root / "apps" / "ops_console" / "backend" / ".runtime"
        self.audit_ledger = audit_ledger or AuditLedger(runtime / "audit_ledger.json")
        self.high_amount_threshold = load_user_settings(self.audit_ledger.ledger_path.parent).high_amount_threshold

    def _window_title(self, hwnd: int) -> str:
        from ctypes import wintypes

        user32 = getattr(self.backend, "_user32", None)
        if user32 is None:
            return ""
        tlen = int(user32.GetWindowTextLengthW(wintypes.HWND(hwnd)))
        tbuf = ctypes.create_unicode_buffer(max(256, tlen + 2))
        user32.GetWindowTextW(wintypes.HWND(hwnd), tbuf, len(tbuf))
        return tbuf.value.strip()

    def _window_pid(self, hwnd: int) -> int:
        from ctypes import wintypes

        user32 = getattr(self.backend, "_user32", None)
        if user32 is None:
            return 0
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        return int(pid.value)

    def _visible_windows_for_pid(self, pid: int) -> List[Tuple[int, str]]:
        from ctypes import wintypes

        user32 = getattr(self.backend, "_user32", None)
        if user32 is None or pid <= 0:
            return []
        res: List[Tuple[int, str]] = []
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd: int, _lp: int) -> bool:
            if not user32.IsWindowVisible(wintypes.HWND(hwnd)):
                return True
            if self._window_pid(hwnd) != pid:
                return True
            title = self._window_title(hwnd)
            if title:
                res.append((int(hwnd), title))
            return True

        user32.EnumWindows(enum_proc(_cb), 0)
        return res

    def _inspect_controls_for_hwnd(
        self,
        hwnd: int,
        win_rect: Optional[Tuple[int, int, int, int]] = None,
    ) -> Tuple[List[DesktopControlNode], int]:
        eff_rect = win_rect
        if eff_rect is None:
            rect_fn = getattr(self.backend, "_window_rect", None)
            if callable(rect_fn):
                try:
                    eff_rect = rect_fn(hwnd)
                except Exception as exc:
                    logger.debug("_window_rect failed for hwnd=%s: %s", hwnd, exc)
                    eff_rect = (0, 0, 1, 1)
            else:
                eff_rect = (0, 0, 1, 1)
        controls, added = inspect_controls_hybrid(self.backend, hwnd, eff_rect)
        plan = _grid_plan.get()
        return (plan.filter_controls(controls) if plan else controls), added

    def check_write(self):
        self.audit_ledger.check_write()
        gate = _write_gate.get()
        if gate is None:
            raise PermissionError("Desktop action has no permit")
        gate()
        # Permit consumption or an audit check can itself take time. Re-read after it.
        if desktop_form.active.get():
            gate.check()

    def _set_node_text(self, hwnd: int, node: DesktopControlNode, value: str) -> Optional[bool]:
        from ctypes import wintypes

        self.check_write()
        if desktop_fields.protected(node):
            return False
        desktop_target.guard(self.backend, hwnd, int(node.control_id) if node.control_id.isdigit() else None)
        if form := desktop_form.active.get():
            form.edit(node, value)
        cls_low = control_kind(node.class_name)
        if cls_low == "combobox":
            return desktop_fields.set_combo(self.backend, node, value)
        if cls_low.startswith("uia:"):
            aid = node.control_id[4:] if node.control_id.lower().startswith("uia:") else node.control_id
            if uia_set_text(hwnd, node.text, str(value), automation_id=aid,
                            expected_type=node.class_name[4:] + "Control"):
                return True
            # A rejected value must not be re-sent via an unverified coordinate.
            logger.debug("UIA write declined for %s", node.control_id)
            return False

        send_msg = getattr(self.backend, "_send_message", None)
        if send_msg is not None and node.control_id.isdigit() and cls_low in {"edit", "thunderrt6textbox"}:
            if hasattr(self.backend, "_user32"):
                target = wintypes.HWND(int(node.control_id))
                user = self.backend._user32
                if (not user.IsChild(wintypes.HWND(hwnd), target) or not user.IsWindowEnabled(target)
                        or user.GetWindowLongW(target, -16) & 0x800):
                    return False
            text = str(value)
            if cls_low == "edit" and node.win_style & 4:
                text = text.replace("\r\n", "\n").replace("\n", "\r\n")
            buf = ctypes.create_unicode_buffer(text)
            send_msg(wintypes.HWND(int(node.control_id)), 0x000C, 0, ctypes.addressof(buf))
            time.sleep(0.10)
            return None
        if hasattr(self.backend, "_user32"):
            return False  # Never type into a foreground window by coordinate.
        rx, ry = node.center_rel()
        self.backend.set_control_text(hwnd, rx, ry, str(value))
        return None

    def _click_node_async(self, hwnd: int, node: DesktopControlNode) -> str:
        from ctypes import wintypes

        desktop_target.guard(self.backend, hwnd, int(node.control_id) if node.control_id.isdigit() else None, rescan=True)
        self.check_write()
        cls_low = control_kind(node.class_name)
        clean_label = node.text.replace("&", "").strip()
        if cls_low.startswith("uia:"):
            aid = node.control_id[4:] if node.control_id.lower().startswith("uia:") else node.control_id
            ok, matched_name = uia_invoke_control(hwnd, node.text, automation_id=aid,
                                                  expected_type=node.class_name[4:] + "Control")
            if ok:
                time.sleep(0.15)
                return matched_name or clean_label
            logger.debug(
                "uia_invoke_control returned False for %r (%s); outcome unknown",
                node.text,
                node.control_id,
            )
            return ""

        post_msg = getattr(self.backend, "_post_message", None)
        if post_msg is not None and node.control_id.isdigit() and cls_low in {"button", "thunderrt6commandbutton"}:
            post_msg(wintypes.HWND(int(node.control_id)), 0x00F5, 0, 0)  # BM_CLICK
            time.sleep(0.20)
            return clean_label
        if hasattr(self.backend, "_user32"):
            raise desktop_target.WindowRefused("INPUT_UNVERIFIED", "没有可绑定的按钮操作方式。")
        rx, ry = node.center_rel()
        self.backend.click_relative(hwnd, rx, ry)
        return clean_label

    def _check_numeric_high_risk(self, params: Dict[str, Any]) -> Optional[str]:
        return desktop_fields.risk_reason(params, self.high_amount_threshold)

    _input_score = staticmethod(_semantic_match_score)

    def _collect_input_candidates(
        self,
        controls: List[DesktopControlNode],
        *,
        label_pool: Optional[List[DesktopControlNode]] = None,
    ) -> List[Tuple[DesktopControlNode, str, bool]]:
        from ctypes import wintypes

        eff_labels = label_pool if label_pool is not None else controls
        user32 = getattr(self.backend, "_user32", None)
        edit_nodes: List[Tuple[DesktopControlNode, str, bool]] = []
        for n in controls:
            if desktop_fields.protected(n):
                continue
            cls_low = control_kind(n.class_name)
            if (
                cls_low in _NON_INTERACTIVE_DESKTOP_CLASSES
                or cls_low in _DESKTOP_BUTTON_CLASSES
                or (cls_low == "button" and (n.win_style & 0x0F) == 0x07)
                or _is_lazarus_container_node(n, controls)
            ):
                continue
            is_uia = cls_low.startswith("uia:")
            if not is_input_candidate(n):
                continue
            lbl = (n.text.strip() or _pair_neighbor_label(n, eff_labels)) if is_uia else _pair_neighbor_label(n, eff_labels)
            enabled = True
            if user32 is not None and n.control_id.isdigit():
                enabled = bool(user32.IsWindowEnabled(wintypes.HWND(int(n.control_id))))
            edit_nodes.append((n, lbl, enabled))
        return edit_nodes

    def _fill_matching_edits(
        self,
        hwnd: int,
        params: Dict[str, Any],
        already_filled: set[str],
        *,
        win_rect: Optional[Tuple[int, int, int, int]] = None,
        matched_ids: Optional[Dict[str, str]] = None,
    ) -> Tuple[Dict[str, str], Dict[str, bool]]:
        if not params:
            return {}, {}

        controls, _ = self._inspect_controls_for_hwnd(hwnd, win_rect)
        remaining = {k: v for k, v in params.items() if k not in already_filled}
        bindings, unresolved = desktop_fields.resolve(self, controls, remaining)
        if unresolved:
            return {}, {k: False for k in unresolved}

        updated: Dict[str, str] = {}
        verified: Dict[str, bool] = {}
        uia_verified: Dict[str, bool] = {}
        ids = matched_ids if matched_ids is not None else {}
        for p_key, binding in bindings.items():
            node = binding.node
            ids[p_key] = node.control_id
            already_filled.add(p_key)
            expected = str(remaining[p_key])
            uia_ok = self._set_node_text(hwnd, node, expected)
            updated[p_key] = expected
            if uia_ok is not None:
                uia_verified[p_key] = uia_ok
            if uia_ok is False:
                break

        if updated:
            win32_keys = [k for k in updated if k not in uia_verified]
            by_id: Dict[str, str] = {}
            if win32_keys:
                refreshed = self.backend.inspect_controls(hwnd)
                by_id = {n.control_id: n.text for n in refreshed}
            for p_key, p_val in updated.items():
                if p_key in uia_verified:
                    verified[p_key] = uia_verified[p_key]
                else:
                    verified[p_key] = verified_value(ids[p_key], p_val, by_id)
        return updated, verified

    def _find_best_button_node(
        self,
        query: str,
        controls: List[DesktopControlNode],
    ) -> Tuple[float, Optional[DesktopControlNode]]:
        best: Tuple[float, Optional[DesktopControlNode]] = (0.0, None)
        if not query.strip():
            return best
        for n in controls:
            if not n.enabled:
                continue
            cls_low = control_kind(n.class_name)
            if cls_low == "button" and (n.win_style & 0x0F) == 0x07:
                continue
            if cls_low in _DESKTOP_BUTTON_CLASSES and n.text:
                sc = _semantic_match_score(query, n.text)
                if sc > best[0]:
                    best = (sc, n)
        return best

    def _find_best_menu_command(
        self,
        query: str,
        menu_commands: Dict[str, int],
    ) -> Tuple[float, str, int]:
        best: Tuple[float, str, int] = (0.0, "", 0)
        if not query.strip():
            return best
        for path, mid in menu_commands.items():
            sc = _semantic_match_score(query, path)
            if sc > best[0]:
                best = (sc, path, mid)
        return best

    def _find_best_input_node(
        self,
        query: str,
        controls: List[DesktopControlNode],
    ) -> Tuple[float, Optional[DesktopControlNode], str]:
        best_score = 0.0
        best_node: Optional[DesktopControlNode] = None
        best_label = ""
        if not query.strip():
            return best_score, best_node, best_label
        for n, lbl, enabled in self._collect_input_candidates(controls):
            score = _semantic_match_score(query, lbl)
            if score > 0.0 and enabled:
                score += 0.05
            if score > best_score:
                best_score = score
                best_node = n
                best_label = lbl
        return best_score, best_node, best_label

    async def _plan_actions_with_llm(
        self,
        *,
        window_title: str,
        goal: str,
        controls: List[DesktopControlNode],
        menu_commands: Dict[str, int],
        timeout_s: float = 12.0,
    ) -> List[Dict[str, str]]:
        """可选 LLM 辅助多步桌面动作规划器（仅在确定性匹配未命中且配置真实 LLM 时触发，严格 12s 超时）。"""
        has_llm, base_url, api_key, model = _has_live_llm_env()
        if not has_llm:
            return []

        clickable_labels: List[str] = []
        input_labels: List[str] = []
        seen_click: set[str] = set()
        seen_input: set[str] = set()

        for n in controls:
            cls_low = control_kind(n.class_name)
            if cls_low in _DESKTOP_BUTTON_CLASSES:
                raw_lbl = n.text.replace("&", "").strip()
                if raw_lbl and not _is_sensitive_label(raw_lbl):
                    safe_lbl = sanitize_text(raw_lbl)[:80]
                    if safe_lbl.lower() not in seen_click:
                        seen_click.add(safe_lbl.lower())
                        clickable_labels.append(safe_lbl)
            elif is_input_candidate(n):
                # Never send Win32 Edit control text (user field values/passwords); only send safe labels
                raw_lbl = (
                    (n.text.strip() or _pair_neighbor_label(n, controls))
                    if cls_low.startswith("uia:")
                    else _pair_neighbor_label(n, controls)
                )
                if raw_lbl and not _is_sensitive_label(raw_lbl):
                    safe_lbl = sanitize_text(raw_lbl)[:80]
                    if safe_lbl.lower() not in seen_input:
                        seen_input.add(safe_lbl.lower())
                        input_labels.append(safe_lbl)

        menu_paths = [
            sanitize_text(p.strip())[:100]
            for p in list(menu_commands.keys())[:60]
            if p.strip() and not _is_sensitive_label(p)
        ]
        if not clickable_labels and not input_labels and not menu_paths:
            return []

        safe_goal = sanitize_text(goal.strip())[:240]
        safe_title = sanitize_text(window_title.strip())[:120]

        system_prompt = (
            "You are a safe desktop UI action planner. "
            "Given a desktop window's discovered clickable controls, text input labels, menu paths, and a user goal, "
            "return ONLY a JSON array of up to 3 steps: "
            '[{"action": "click"|"menu"|"set_text", "target": "<exact label or menu path>", "value": "<text or empty string>"}]. '
            "Rules:\n"
            "1. Only use targets from the provided lists.\n"
            "2. If the user goal is gibberish, random letters, nonsensical, ambiguous, or cannot be achieved with the listed controls/menus, return [].\n"
            "3. Never invent controls or guess unrelated buttons. Return ONLY raw JSON array."
        )
        user_payload = {
            "window_title": safe_title,
            "goal": safe_goal,
            "clickable_controls": clickable_labels[:50],
            "input_controls": input_labels[:30],
            "menu_paths": menu_paths,
        }
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
            "temperature": 0.0,
            "max_tokens": 300,
        }

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=min(5.0, timeout_s))) as client:
                resp = await client.post(
                    f"{base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()
            raw_content = str(data["choices"][0]["message"]["content"])
            raw_items = _extract_json_array(raw_content)
        except Exception as exc:
            logger.warning("LLM desktop action planner failed; falling back to NO_MATCH: %s", exc)
            return []

        steps: List[Dict[str, str]] = []
        for item in raw_items[:3]:
            if not isinstance(item, dict):
                continue
            action = str(item.get("action") or "").strip().lower()
            target = str(item.get("target") or "").strip()
            value = str(item.get("value") or "")
            if action not in {"click", "menu", "set_text"} or not target:
                continue
            steps.append({"action": action, "target": target, "value": value})
        return steps

    def _validate_llm_plan(
        self,
        raw_steps: List[Dict[str, str]],
        controls: List[DesktopControlNode],
        menu_commands: Dict[str, int],
    ) -> List[Dict[str, str]]:
        if not raw_steps:
            return []
        validated: List[Dict[str, str]] = []
        for idx, step in enumerate(raw_steps[:3]):
            action = step["action"]
            target = step["target"]
            resolved_label = ""
            if action == "menu":
                sc, path, _ = self._find_best_menu_command(target, menu_commands)
                if sc >= 0.50:
                    resolved_label = path
            elif action == "click":
                sc, node = self._find_best_button_node(target, controls)
                if sc >= 0.45 and node is not None:
                    resolved_label = node.text.replace("&", "").strip()
            elif action == "set_text":
                sc, node, lbl = self._find_best_input_node(target, controls)
                if sc >= 0.40 and node is not None:
                    resolved_label = lbl or target

            # First step must ground cleanly to an existing discovered control/menu to block hallucinations
            if idx == 0 and not resolved_label:
                logger.warning(
                    "LLM desktop plan rejected: first step %s(%r) does not match any discovered control/menu",
                    action,
                    target,
                )
                return []
            validated.append({**step, "resolved_label": resolved_label})
        return validated

    def _merge_suggestion(self, plan, controls, menus, inputs, document):
        """Ground one possible effect and all edits before invoking the ordinary form path.

        A suggested action receives no independent write capability. A second submit
        is ignored and an edit after a possible submit invalidates the entire plan.
        """
        menu = (0.0, "", 0)
        button = (0.0, None)
        for step in plan:
            target, label = step["target"], step["resolved_label"]
            if not label:
                return menu, button, target
            if step["action"] == "set_text":
                value = step["value"]
                if (menu[0] or button[0] or (label in inputs and str(inputs[label]) != value)
                        or desktop_outcome.business_id({label: value}) not in {"", document}):
                    return menu, button, label
                inputs[label] = value
            elif not (menu[0] or button[0]):
                if step["action"] == "menu":
                    menu = self._find_best_menu_command(target, menus)
                    if not menu[2] or menu[1] != label:
                        return menu, button, label
                else:
                    button = self._find_best_button_node(target, controls)
                    if not button[1] or button[1].text.replace("&", "").strip() != label:
                        return menu, button, label
        return menu, button, "" if menu[0] or button[0] else "无法确定唯一提交动作。"

    def auto_discover(
        self,
        title_regex: str,
        *,
        profile_id: str = "",
        executable_name: str = "",
        save_profile: bool = False,
        profiles_dir: Optional[Path] = None,
    ) -> Tuple[DesktopAppProfile, int, float]:
        """零人工配置：秒级扫描任意运行中桌面窗口的控件标签（Win32+UIA+OCR）与完整菜单树。"""
        t0 = time.perf_counter()
        ocr_words: List[Dict[str, Any]] = []
        try:
            hwnd, _, _ = self.backend.find_window(title_regex)
            raw_png_bytes, _ = self.backend.capture_window_png(hwnd)
            if raw_png_bytes:
                ocr_words = extract_ocr_words_from_png(raw_png_bytes)
        except Exception as exc:
            logger.debug("Optional OCR capture skipped during auto_discover: %s", exc)
        profile = inspect_desktop_window_to_profile(
            title_regex,
            profile_id=profile_id,
            executable_name=executable_name,
            backend=self.backend,
            ocr_words=ocr_words,
        )
        profile.disabled_controls_skipped = int(getattr(self.backend, "last_disabled_skipped", profile.disabled_controls_skipped))
        discovery_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if save_profile:
            if Path(profile.profile_id).name != profile.profile_id:
                raise ValueError("Invalid desktop profile name")
            target_dir = profiles_dir or Path("packages/twin_sandbox/profiles/desktop")
            target_dir.mkdir(parents=True, exist_ok=True)
            out_file = target_dir / f"{profile.profile_id}.json"
            out_file.write_text(json.dumps(profile.model_dump(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return profile, len(profile.controls), discovery_ms

    async def auto_run(
        self, *, title_regex: str, profile_id: str = "", goal: str = "",
        params: Optional[Dict[str, Any]] = None, approved: bool = False,
        dry_run_dialog_cancel: bool = False, save_profile: bool = False,
    ) -> AutoDesktopRunResult:
        self.audit_ledger.check_write()
        started = time.perf_counter()
        rec = self.approval[1] if self.approval else None
        db = self.audit_ledger.ledger_path.parent / "web_requests.db"
        execution = self.execution or Run(db, f"dauto_{uuid.uuid4().hex[:8]}",
                                          rec.run_id if rec else self.workflow_root,
                                          rec.interrupt_id if rec else "")
        self.execution = None
        if execution.db.resolve() != db.resolve():
            raise PermissionError("Desktop ledger and operation store directories differ")
        lease = None
        try:
            with desktop_session.exclusive(db.parent, step=desktop_flow.bound_step.get() is not None):
                lease = desktop_target.WindowLease.capture(self.backend, title_regex)
                expected = desktop_flow.bound_step.get()
                if expected:
                    window, page = expected
                    if not lease or (window.pid,window.hwnd,window.title)!=(lease.pid,lease.hwnd,lease.title):
                        raise desktop_target.WindowRefused("WINDOW_CHANGED","分步任务的目标窗口已更换。")
                    if page and desktop_tabs.current_page(lease.hwnd)!=page:
                        raise desktop_target.WindowRefused("WINDOW_CHANGED","执行前目标页面已更换。")
                token = desktop_target.active.set(lease)
                grid_token = _grid_plan.set(None)
                form_token = desktop_form.active.set(None)
                gate_token = _write_gate.set(None)
                try:
                    async with execution.guard():
                        result = await self._execute(
                            execution=execution,
                            title_regex=title_regex, profile_id=profile_id, goal=goal, params=params,
                            approved=approved, dry_run_dialog_cancel=dry_run_dialog_cancel, save_profile=save_profile,
                        )
                    if not result.idempotent_replay:
                        result.action_id = execution.action_id
                        result.root_run_id = execution.root_run_id
                        result.approval_id = execution.approval
                    if execution.actions:
                        if result.status == "PENDING_APPROVAL":
                            checkpoint = self.checkpointer or PersistentInterruptCheckpointer(
                                execution.db.parent / "interrupts.json")
                            if checkpoint.store_path.parent.resolve() != execution.db.parent.resolve():
                                raise PermissionError("Desktop checkpoint and operation store directories differ")
                            masked = {k: "••••••" if _is_sensitive_label(k) or "pwd" in k.casefold() else v
                                      for k, v in (params or {}).items()}
                            rec = await checkpoint.asuspend(
                                run_id=execution.root_run_id, idempotency_key=result.business_id,
                                tool_name=f"desktop.auto.{result.profile_id.casefold()}", reason=result.message,
                                risk_level="high", step_index=2, payload={
                                    "write_phase": "PRE_SUBMIT", "intent": result.approval_context,
                                    "continuation": self.continuation if self.continuation_document == result.business_id else "",
                                    "needs_input": masked != (params or {}), "business_id": result.business_id,
                                    "app_type": "desktop", "profile_id": result.profile_id, "title_regex": title_regex,
                                    "goal": goal, "params": masked, "dry_run_dialog_cancel": dry_run_dialog_cancel,
                                    "window_title": result.window_title, "idempotency_key": result.business_id,
                                },
                            )
                            result.interrupt_id = rec.interrupt_id
                        execution.finish(result.to_dict())
                    return result
                finally:
                    desktop_form.active.reset(form_token)
                    _write_gate.reset(gate_token)
                    _grid_plan.reset(grid_token)
                    desktop_target.active.reset(token)
        except desktop_target.WindowRefused as exc:
            return AutoDesktopRunResult(
                run_id=execution.run_id, root_run_id=execution.root_run_id, action_id=execution.action_id,
                status=exc.status, profile_id=profile_id or "desktop-auto",
                window_title=lease.title if lease else "", total_ms=round((time.perf_counter()-started)*1000,2),
                discovery_ms=0, controls_discovered=0, menus_discovered=0,
                business_id=desktop_outcome.business_id(params or {}), message=str(exc),
                suggestions=list(exc.titles), step_timeline=[{"step":"window_check","status":"blocked","detail":str(exc)}],
            )

    async def _execute(
        self,
        *,
        execution: Run,
        title_regex: str,
        profile_id: str = "",
        goal: str = "",
        params: Optional[Dict[str, Any]] = None,
        approved: bool = False,
        dry_run_dialog_cancel: bool = False,
        save_profile: bool = False,
    ) -> AutoDesktopRunResult:
        """零配置全自动：探测窗口与菜单（Win32+UIA）→ 语义填表 → 安全门禁 → 执行菜单/按钮/UIA/LLM规划/Canvas自愈 → 审计。"""
        rid = execution.run_id
        t0 = time.perf_counter()
        eff_params = dict(params or {})
        reference = eff_params.pop("business_ref", "")
        step_timeline: List[Dict[str, Any]] = []

        directory = self.profiles_dir or execution.db.parent / "desktop_profiles"
        previous_profile = desktop_session.registered_profile(directory, profile_id)
        if previous_profile and previous_profile.profile_id.casefold() != profile_id.casefold():
            profile_id = previous_profile.profile_id
        # Step 1: Auto-discover window, neighbor-paired Win32/UIA controls, and Win32 menu tree
        profile, ctrl_count, discovery_ms = self.auto_discover(
            title_regex,
            profile_id=profile_id,
            save_profile=save_profile,
            profiles_dir=execution.db.parent / "desktop_candidates" / execution.proposed,
        )
        hwnd, win_title, win_rect = self.backend.find_window(title_regex)
        desktop_target.guard(self.backend, hwnd, rescan=True)
        pid = self._window_pid(hwnd)
        controls, uia_added = self._inspect_controls_for_hwnd(hwnd, win_rect)
        suggestions = _collect_action_suggestions(profile, controls, limit=6)
        step_timeline.append(
            {
                "step": "discover",
                "status": "ok",
                "controls_discovered": ctrl_count,
                "disabled_controls_skipped": profile.disabled_controls_skipped,
                "uia_controls_count": uia_added,
                "menus_discovered": len(profile.menu_commands),
                "ms": discovery_ms,
            }
        )

        requested = dict(eff_params)
        best_menu = self._find_best_menu_command(goal, profile.menu_commands)
        best_btn = self._find_best_button_node(goal, controls)
        chosen_label = best_menu[1] if best_menu[0] >= best_btn[0] else (best_btn[1].text if best_btn[1] else "")
        # A request for "Next" cannot exempt "Save & Next", a canvas or an unresolved model plan.
        tab_action = chosen_label if desktop_tabs.navigation(goal) and max(best_menu[0], best_btn[0]) >= .35 else ""
        tab = desktop_tabs.plan(hwnd, self.backend, controls, requested, tab_action)
        grid = desktop_grid.plan(hwnd, self.backend, controls, requested, goal, check_write=self.check_write)
        scope_issues = []
        if tab:
            scope_issues.extend(tab.blocked)
            eff_params = dict(tab.params)
        if grid:
            _grid_plan.set(grid)
            scope_issues.extend(grid.blocked)
            controls = grid.filter_controls(controls)
            eff_params = dict(grid.params)
        document = desktop_outcome.context_business_id(hwnd, self.backend)
        business_id = (desktop_outcome.business_id(eff_params)
                       or (tab.business_id if tab else "") or document
                       or (reference if isinstance(reference, str) else "")).strip()
        policy_values = {**(tab.policy_values if tab else {}), **eff_params}

        def scope_hold(reasons):
            message = "、".join(reasons)
            return AutoDesktopRunResult(
                run_id=rid, status="INPUT_UNVERIFIED", profile_id=profile.profile_id,
                window_title=win_title, discovery_ms=discovery_ms, total_ms=round((time.perf_counter()-t0)*1000,2),
                controls_discovered=ctrl_count, menus_discovered=len(profile.menu_commands),
                business_id=business_id, active_page=tab.page if tab else "", message=message,
                suggestions=reasons, step_timeline=step_timeline+[{"step":"scope_check","status":"blocked","detail":message}])

        if dry_run_dialog_cancel:
            # All routes, including pre-approved calls, stop before any target mutation.
            planned, unresolved = desktop_fields.resolve(self, controls, eff_params)
            notes = scope_issues + list(unresolved) + desktop_fields.invalid_choices(self.backend, planned, eff_params)
            notes.extend(desktop_fields.carried_fields(self, hwnd, controls, eff_params, planned))
            profile_risk = None
            try:
                if not scope_issues:
                    preview = desktop_form.Form(self, hwnd, controls, profile.menu_commands, grid, _read_uia_values)
                    policy_values.update(preview.project(planned, eff_params, tab))
                    profile_risk = preview.profile_risk(previous_profile, tab)
            except desktop_target.WindowRefused as exc:
                notes.append(str(exc))
            risk = profile_risk or self._check_numeric_high_risk(policy_values)
            detail = "安全演练仅检查字段与审批规则。未写入、点击或提交。"
            if notes:
                detail += "请核对字段：" + "、".join(notes)
            if risk:
                detail += " " + risk
            return AutoDesktopRunResult(
                run_id=rid, status="DRY_RUN", window_title=win_title, business_id=business_id,
                profile_id=profile.profile_id, discovery_ms=discovery_ms,
                total_ms=round((time.perf_counter()-t0)*1000,2), controls_discovered=ctrl_count,
                menus_discovered=len(profile.menu_commands), tier_used="Desktop_Preview",
                message=detail, suggestions=notes,
                step_timeline=step_timeline+[{"step":"preview","status":"skipped","detail":detail}],
            )

        if scope_issues:
            return scope_hold(scope_issues)
        profile_key = profile.profile_id.casefold()
        tool = f"desktop.auto.{profile_key}"
        policy = PolicyEngine(self.high_amount_threshold)
        if approved and not self.approval:
            return scope_hold(["请通过原审批任务恢复执行。"])
        if intent.gate(policy.evaluate(tool), bound=False) == "DENY":
            return scope_hold(["当前策略拒绝此操作。"])

        # Step 3: Freeze Snapshot Shadow Twin (strict 0 outbound desktop actions)
        png_bytes, _ = self.backend.capture_window_png(hwnd)
        twin_frame = self.twin.capture_frozen_twin(
            profile_id=profile.profile_id,
            window_title=win_title,
            window_rect=win_rect,
            png_bytes=png_bytes,
            controls=controls,
        )
        step_timeline.append(
            {
                "step": "snapshot_twin",
                "status": "ok",
                "som_marks": len(twin_frame.som_marks),
                "outbound_actions": twin_frame.outbound_desktop_actions,
            }
        )

        # Validate unmatched goal BEFORE any desktop mutation (Canvas 3/3 Twin -> optional LLM planner -> NO_MATCH)
        verified_canvas_bbox: Optional[Tuple[float, float, float, float]] = None
        llm_plan: List[Dict[str, str]] = []
        if goal.strip() and best_menu[0] < 0.35 and best_btn[0] < 0.35:
            has_submit_intent = any(tok in _expand_tokens(goal) for tok in _SUBMIT_GOAL_TOKENS)
            if has_submit_intent:
                candidates = _detect_canvas_regions(png_bytes, controls)
                if len(candidates) == 1:
                    ok_3, _ = self.twin.verify_patch_3_of_3(target_bbox=candidates[0])
                    if ok_3:
                        verified_canvas_bbox = candidates[0]

            if verified_canvas_bbox is None:
                raw_plan = await self._plan_actions_with_llm(
                    window_title=win_title,
                    goal=goal,
                    controls=controls,
                    menu_commands=profile.menu_commands,
                )
                llm_plan = self._validate_llm_plan(raw_plan, controls, profile.menu_commands)
                if llm_plan:
                    step_timeline.append(
                        {
                            "step": "llm_plan",
                            "status": "ok",
                            "steps_planned": len(llm_plan),
                            "plan": [
                                {"action": s["action"], "target": s["resolved_label"] or s["target"]}
                                for s in llm_plan
                            ],
                        }
                    )

            if verified_canvas_bbox is None and not llm_plan:
                if suggestions:
                    no_match_msg = (
                        f"No matching menu or button found for goal '{goal.strip()}' on '{win_title}'. "
                        f"Available actions: {', '.join(suggestions)}"
                    )
                else:
                    no_match_msg = (
                        f"No matching menu or button found for goal '{goal.strip()}' on '{win_title}' "
                        "(no interactive buttons or menus discovered)."
                    )
                step_timeline.append({"step": "match_goal", "status": "no_match", "detail": no_match_msg})
                return AutoDesktopRunResult(
                    run_id=rid,
                    status="NO_MATCH",
                    window_title=win_title,
                    profile_id=profile.profile_id,
                    discovery_ms=discovery_ms,
                    total_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    controls_discovered=ctrl_count,
                    menus_discovered=len(profile.menu_commands),
                    som_marks_count=len(twin_frame.som_marks),
                    outbound_twin_actions=twin_frame.outbound_desktop_actions,
                    tier_used="ZeroTouch_NoMatch",
                    compiled_zero_token=False,
                    audit_sha256="",
                    message=no_match_msg,
                    snapshot_b64=base64.b64encode(twin_frame.png_bytes).decode("ascii") if twin_frame.png_bytes else "",
                    som_screenshot_b64=(
                        base64.b64encode(twin_frame.som_png_bytes).decode("ascii") if twin_frame.som_png_bytes else ""
                    ),
                    discovered_profile=profile.model_dump(),
                    step_timeline=step_timeline,
                    suggestions=suggestions,
                )

        if not profile_id.strip():
            return scope_hold(["请提供持久应用标识 profile_id，窗口标题仅用于识别。"])
        application_id = desktop_session.application(self.backend, pid, win_title, previous_profile)
        canvas_signature = desktop_form.canvas_signature(png_bytes, verified_canvas_bbox)
        canvas_child = None
        if verified_canvas_bbox and application_id.startswith("program:"):
            canvas_child = desktop_form.native_canvas(previous_profile, controls, goal, verified_canvas_bbox)
        original = desktop_fields.document(self, hwnd, controls, profile.profile_id)
        resets = desktop_identity.defaults_for(original, business_id, eff_params)
        if resets:
            eff_params.update(resets)
            step_timeline.append({"step": "restore_blank_choices", "status": "planned", "fields": list(resets)})
        if llm_plan:
            best_menu, best_btn, blocked = self._merge_suggestion(
                llm_plan, controls, profile.menu_commands, eff_params, business_id,
            )
            if blocked:
                return scope_hold([blocked])
            chosen_label = best_menu[1] if best_menu[0] else best_btn[1].text
        planned_inputs = dict(eff_params)
        all_bindings, _ = desktop_fields.resolve(self, controls, planned_inputs)
        try:
            form = desktop_form.Form(self, hwnd, controls, profile.menu_commands, grid, _read_uia_values)
            final_values = form.project(all_bindings, planned_inputs, tab)
            visible_number = form.document_number()
            profile_risk = form.profile_risk(previous_profile, tab)
        except desktop_target.WindowRefused as exc:
            return scope_hold([str(exc)])
        if visible_number:
            business_id = visible_number
            if tab and tab.business_id and tab.business_id.strip() != business_id:
                return scope_hold(["窗口单号与标签页单号不一致。"])
        if reference and (not isinstance(reference, str) or reference.strip() != business_id):
            return scope_hold(["业务引用与目标单据不一致，请核对业务单号。"])
        if not business_id:
            return scope_hold(["请补充业务单号或持久业务引用 business_ref。"])
        canonical = desktop_fields.policy_values(all_bindings, policy_values)
        reason = (profile_risk or self._check_numeric_high_risk(final_values) or self._check_numeric_high_risk(policy_values)
                  or self._check_numeric_high_risk(canonical))
        if _is_destructive_action(goal) or _is_destructive_action(chosen_label):
            reason = reason or "高风险桌面操作，请审批。"
        for step in llm_plan:
            label = step["resolved_label"] or step["target"]
            if _is_destructive_action(label) or _is_destructive_action(step["target"]):
                reason = reason or "高风险计划步骤，请审批。"
            if step["action"] == "set_text":
                canonical[label] = step["value"]
                reason = reason or self._check_numeric_high_risk(canonical)

        decision = policy.evaluate(tool, is_ambiguous=bool(reason))
        verdict = intent.gate(decision, bound=False)
        if verdict == "DENY":
            return scope_hold(["当前策略拒绝此操作。"])
        signature = "auto_policy_allow"
        continuation = self.approval[1].payload.get("continuation", "") if self.approval else self.continuation
        # Only an observed transition in the ordered workflow can start a second effect.
        if not self.approval and self.continuation_document != business_id:
            continuation = ""
        operation = "EXECUTE" if not continuation else "EXECUTE_AFTER_" + continuation
        scope = intent.scope(
            "desktop:" + profile.profile_id, "EXECUTE", business_id,
            plan=[operation, tool, title_regex, goal, params, pid, hwnd, win_title, document,
                  (tab.page, tab.fields_digest) if tab else None, policy_values, chosen_label, llm_plan,
                  verified_canvas_bbox, canvas_signature, form.binding(), application_id,
                  previous_profile.model_dump(mode="json") if previous_profile else None],
            skill={**profile.model_dump(mode="json"), "profile_id": profile_key}, threshold=self.high_amount_threshold,
        )
        key = intent.identity("local", "desktop:" + profile.profile_id, operation, business_id)
        desktop_session.bind(execution.db, key, application_id, execution.root_run_id)

        def pending_check(row):
            path = execution.db.parent / "interrupts.json"
            if not self.checkpointer and not path.is_file():
                return False
            checkpoint = self.checkpointer or PersistentInterruptCheckpointer(path)
            return (checkpoint.store_path.parent.resolve() == execution.db.parent.resolve()
                    and checkpoint.current_pending(row, scope))

        def claim():
            digest = intent.digest([goal, params, chosen_label, llm_plan, form.content_digest(tab)])
            saved = execution.claim(key, "EXPORT" if "export" in chosen_label.casefold() else "CREATE", digest,
                                    pending_check=pending_check)
            if not saved:
                return None
            conflict = saved.get("reason") == "CONFLICT"
            out = scope_hold(["单据内容已变化，请人工核对原动作。" if conflict else "仅可查询原动作，禁止重复操作。"])
            out.idempotent_replay = not conflict
            out.action_id = saved.get("action_id", "")
            out.root_run_id = saved.get("root_run_id", "")
            out.interrupt_id = saved.get("interrupt_id", "")
            out.run_id = saved["run_id"]
            out.status = saved["status"]
            out.audit = {k: saved[k] for k in ("audit_sha256", "audit_status", "business_state",
                                              "evidence_level", "approval_id") if k in saved}
            return out

        if self.approval or verdict == "PENDING_APPROVAL":
            if not self.approval:
                if saved := claim():
                    return saved
                message = reason or "此操作需要审批。"
                return AutoDesktopRunResult(
                    run_id=rid, status="PENDING_APPROVAL", business_id=business_id,
                    approval_context=scope, window_title=win_title, profile_id=profile.profile_id,
                    discovery_ms=discovery_ms, total_ms=round((time.perf_counter() - t0) * 1000, 2),
                    controls_discovered=ctrl_count, menus_discovered=len(profile.menu_commands),
                    tier_used="Tier0_PolicyGate", message=message, discovered_profile=profile.model_dump(),
                    step_timeline=step_timeline + [{"step": "policy_gate", "status": "blocked", "detail": message}],
                    suggestions=suggestions,
                )
            checkpoint, rec = self.approval
            claimed = await checkpoint.claim_approval(
                rec.interrupt_id, tool=tool, key=business_id, scope=scope, attempt=rid, root=rec.run_id,
            )
            if not claimed or intent.gate(decision, bound=True) != "ALLOW":
                return scope_hold(["审批无效或单据、窗口、执行计划已变化，请重新提交审批。"])
            signature = claimed.approver_signature

        # Step 4: Fill matching Win32/UIA Edit controls on main window
        filled_keys: set[str] = set()
        matched_ids: Dict[str, str] = {}
        fields_updated: Dict[str, str] = {}
        readback_verified: Dict[str, bool] = {}
        switch_bindings = {}
        use_menu = best_menu[0] >= 0.35 and best_menu[0] >= best_btn[0]

        draft = None

        def hold(keys: List[str], *, menu: bool = False) -> AutoDesktopRunResult:
            # Report field names only. The window may contain partially edited or sensitive values.
            message = "未核验字段：" + "、".join(keys) + "。已停止保存。"
            if draft is not None and draft.journal:
                restored = draft.restore()
                message += "已恢复本次切换的选项。" if restored else "未能确认选项已恢复，请手动核对。"
                step_timeline.append({"step":"restore_choices","status":"ok" if restored else "unverified"})
            if menu:
                message += "请先手动打开包含这些字段的子窗口。"
            return AutoDesktopRunResult(
                run_id=rid, status="INPUT_UNVERIFIED", window_title=win_title, business_id=business_id,
                profile_id=profile.profile_id, discovery_ms=discovery_ms,
                total_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                controls_discovered=ctrl_count, menus_discovered=len(profile.menu_commands),
                readback_verified=dict(readback_verified), suggestions=keys, message=message,
                step_timeline=step_timeline + [{"step": "before_commit", "status": "blocked", "keys": keys}],
            )

        # Plan all target edits first. Only an explicit toggle may reveal a missing field.
        def carryover(keys):
            result = hold(keys)
            result.message = "原窗口含未提供的旧值，请新建单据，或明确填写、清空这些字段：" + "、".join(keys)
            return result

        def scan_inputs():
            return self._inspect_controls_for_hwnd(hwnd, win_rect)[0]

        drift = desktop_fields.changed_duplicates(previous_profile, profile, eff_params)
        if drift:
            result = hold(drift)
            result.message = "同名控件的顺序或实例已变化，请重新识别并核对字段用途：" + "、".join(drift)
            return result

        invalid = desktop_fields.invalid_choices(self.backend, all_bindings, planned_inputs)
        if invalid:
            return hold(invalid)
        stale = desktop_fields.carried_fields(self, hwnd, controls, planned_inputs, all_bindings)
        if stale:
            return carryover(stale)

        def scope_current() -> bool:
            desktop_target.guard(self.backend, hwnd, rescan=True)
            if self.backend.find_window(title_regex) != (hwnd, win_title, win_rect):
                return False
            if self._window_pid(hwnd) != pid:
                return False
            declaration = desktop_session.registered_profile(directory, profile_id)
            if (declaration != previous_profile
                    or desktop_session.application(self.backend, pid, win_title, declaration) != application_id):
                return False
            live = scan_inputs()
            fresh = desktop_tabs.plan(hwnd, self.backend, live, requested, tab_action)
            if fresh != tab or not form.matches(live):
                return False
            if verified_canvas_bbox:
                png, _ = self.backend.capture_window_png(hwnd)
                if desktop_form.canvas_signature(png, verified_canvas_bbox) != canvas_signature:
                    return False
            expected = desktop_outcome.business_id(eff_params)
            current = desktop_outcome.context_business_id(hwnd, self.backend)
            if current != document and not (expected and current == expected):
                return False
            threshold = load_user_settings(execution.db.parent).high_amount_threshold
            if threshold != self.high_amount_threshold:
                return False
            if not self.approval:
                ordinary = PolicyEngine(threshold).evaluate(tool, is_ambiguous=bool(reason))
                return intent.gate(ordinary, bound=False) == "ALLOW"
            decision_now = PolicyEngine(threshold).evaluate(tool, is_ambiguous=bool(reason))
            return (threshold == self.high_amount_threshold and intent.gate(decision_now, bound=True) == "ALLOW"
                    and bool(checkpoint.current_claim(
                        rec.interrupt_id, tool=tool, key=business_id, scope=scope, attempt=rid, root=rec.run_id,
                    )))

        if not scope_current():
            return scope_hold(["执行前审批、单据或字段已变化，请重新检查整单。"])

        if saved := claim():
            return saved
        execution.snapshot_version = scope["skill_version"]
        execution.current.authorize(scope, execution.deadline)

        def recheck():
            if not scope_current():
                raise desktop_target.WindowRefused("INPUT_UNVERIFIED", "审批、窗口或单据已变化，已停止写入。")

        desktop_form.active.set(form)
        _write_gate.set(WriteGate(execution.current, recheck))

        # Resolve option-driven changes before binding text edits. Native applications
        # can replace every child HWND when changing the payment method or a switch.
        draft = desktop_choices.ChoiceDraft(self, scan_inputs, eff_params)
        desktop_target.guard(self.backend, hwnd, rescan=True)
        grid_values = {}
        if grid:
            grid_values = grid.apply()
            if grid.blocked or not all(grid_values.values()):
                return scope_hold(grid.blocked or ["未核实全部网格单元格。"])
            step_timeline.append({"step":"grid_readback","status":"ok","fields":list(grid_values)})
        try:
            rejected = draft.prepare(controls)
        except Exception:
            draft.restore()
            raise
        if rejected:
            result = hold(rejected, menu=use_menu or any(s["action"] == "menu" for s in llm_plan))
            if draft.revealed_missing:
                result.status = "FAILED"
                result.message = "缺少联动字段，请补充后重试。" + result.message
            return result
        if draft.journal:
            controls = scan_inputs()
            if not use_menu and not verified_canvas_bbox and best_btn[0] < .35:
                return hold([goal])
        for key, binding in draft.bindings.items():
            if not desktop_choices.is_choice(binding):
                continue
            if binding.kind:
                switch_bindings[key] = binding
            else:
                matched_ids[key] = binding.node.control_id
            fields_updated[key] = str(eff_params[key])
            readback_verified[key] = True
            filled_keys.add(key)
        if draft.journal:
            final_bindings, unresolved = desktop_fields.resolve(self, controls, planned_inputs)
            if unresolved:
                return hold(unresolved)
            stale = desktop_fields.carried_fields(self, hwnd, controls, planned_inputs, final_bindings)
            if stale:
                return carryover(stale)

        updates, verified = self._fill_matching_edits(
            hwnd, eff_params, filled_keys, win_rect=win_rect, matched_ids=matched_ids
        )
        fields_updated.update(updates)
        readback_verified.update(verified)
        if fields_updated:
            step_timeline.append({
                "step": "fill_fields", "status": "ok" if not unconfirmed(eff_params, readback_verified) else "incomplete",
                "fields": list(fields_updated), "verified": dict(readback_verified),
            })

        def missing_fields() -> List[str]:
            # Editing a dependent field can clear another control after its first readback.
            # Never promote a failed initial edit to a success during this final check.
            ids = set(matched_ids.values())
            uia_ids = {cid for cid in ids if cid.lower().startswith("uia:")}
            current: Dict[str, str] = {}
            try:
                if switch_bindings:
                    live, unmatched = desktop_fields.resolve(self, scan_inputs(), eff_params)
                    if unmatched:
                        return unmatched
                    for k, previous in switch_bindings.items():
                        if live[k].kind != previous.kind or live[k].node.control_id != previous.node.control_id:
                            return [k]
                if ids - uia_ids:
                    current = {n.control_id: n.text for n in self.backend.inspect_controls(hwnd)
                               if n.control_id not in uia_ids and not desktop_fields.protected(n)}
                current.update(_read_uia_values(hwnd, uia_ids))
            except Exception:
                logger.warning("Could not re-read desktop inputs before commit")
            for key, expected in fields_updated.items():
                if key in switch_bindings:
                    b = switch_bindings[key]
                    state = desktop_fields.checkbox(expected) if b.kind == "check" else True
                    readback_verified[key] = desktop_fields.checked(self.backend, b.node) is state
                    continue
                cid = matched_ids.get(key, "")
                matches = (desktop_uia._readback_matches(expected, current.get(cid)) if cid in uia_ids
                           else verified_value(cid, expected, current))
                readback_verified[key] = readback_verified.get(key) is True and matches
            missing = unconfirmed(eff_params, readback_verified)
            missing.extend(k for k, ok in readback_verified.items() if not ok and k not in eff_params)
            return missing

        # No menu is declared navigation-only. Gate every action, including menus that may open dialogs.
        if missing := missing_fields():
            return hold(missing, menu=use_menu or any(s["action"] == "menu" for s in llm_plan))

        if grid:
            desktop_target.guard(self.backend, hwnd, rescan=True)
            if not grid.verify():
                return scope_hold(grid.blocked or ["网格内容发生变化。"])
            readback_verified.update(grid_values)

        # Step 5: Execute goal via menu command, Win32/UIA button click, Canvas 3/3 Twin, or LLM multi-step plan
        menu_executed = ""
        button_clicked = ""
        opened_dialog_title = ""
        tier_used = "Tier2_LLM_DesktopPlan" if llm_plan else "ZeroTouch_Auto"

        baseline = desktop_outcome.observe(hwnd, self.backend)
        desktop_target.guard(self.backend, hwnd, rescan=True)
        if not scope_current():
            return scope_hold(["保存前审批、单据或字段已变化，请重新检查整单。"])

        if use_menu:
            self.check_write()
            self.backend.post_menu_command(hwnd, best_menu[2])
            menu_executed = f"{best_menu[1]} (id={best_menu[2]})"
            step_timeline.append(
                {
                    "step": "menu_command",
                    "action": "menu",
                    "target": best_menu[1],
                    "menu_id": best_menu[2],
                    "status": "executed",
                }
            )
            # Preserve confirmation dialogs for a human. Never infer approval from a menu click.
        elif best_btn[0] >= 0.35 and best_btn[1] is not None:
            button_clicked = self._click_node_async(hwnd, best_btn[1])
            step_timeline.append(
                {
                    "step": "click_control",
                    "action": "click",
                    "target": button_clicked,
                    "class_name": best_btn[1].class_name,
                    "status": "executed",
                }
            )
        elif verified_canvas_bbox is not None:
            # Fallback: GDI/Canvas drifted submit button verified in Shadow Twin (3/3)
            bbox = verified_canvas_bbox
            cx = bbox[0] + bbox[2] / 2.0
            cy = bbox[1] + bbox[3] / 2.0
            self.check_write()
            if canvas_child:
                self.backend.invoke_canvas(hwnd, canvas_child)
            else:
                self.backend.click_relative(hwnd, cx, cy)
            button_clicked = f"GDI_Canvas_3of3({round(cx, 3)},{round(cy, 3)})"
            tier_used = "Tier2_Twin_AutoHeal"
            step_timeline.append(
                {
                    "step": "canvas_twin_click",
                    "action": "click_canvas",
                    "target": button_clicked,
                    "status": "executed",
                }
            )
        details = {}
        if button_clicked or menu_executed:
            status, reason, details = desktop_outcome.verify_action(
                hwnd, self.backend, baseline, menu_executed or button_clicked or goal, business_id)
            business_id = business_id or details.get("business_id","")
            if grid and status=="COMPLETED":
                grid.committed()
                fields_updated.update({key:str(requested[key]) for key in grid_values})
        else:
            status, reason = "UNVERIFIED", "未触发目标动作，未确认写入。"
        if original and status=="COMPLETED":
            try:
                final = desktop_fields.document(self, hwnd, scan_inputs(), profile.profile_id)
                desktop_identity.remember(original, final)
            except Exception:
                logger.warning("Could not retain option defaults for this desktop window", exc_info=True)
        step_timeline.append({"step": "verify_target", "status": status, "detail": reason})
        after_png = b""
        try:
            after_png, _ = self.backend.capture_window_png(hwnd)
        except Exception as exc:
            logger.debug("Post-action desktop screenshot skipped: %s", exc)
        final_png = after_png or twin_frame.png_bytes
        bundle = self.audit_ledger.seal(
            AuditBundle(
                run_id=rid,
                idempotency_key=f"DSK-{rid}",
                tool_name=f"desktop.auto.{profile.profile_id}",
                tier_used=tier_used,
                twin_verified=False,
                evidence_v2={**evidence(rid, profile.profile_id, status, reason=reason, app_type="desktop",
                                     level="DESKTOP_READBACK" if status == "COMPLETED" else "NONE",
                                     coordinate_verified=verified_canvas_bbox is not None,
                                     refs={"business_id": business_id} if business_id else {}),
                             "action_id": execution.action_id},
                reconciliation_rate=None,
                outcome=status,
                approver_signature=signature,
            )
        )
        step_timeline.append(
            {
                "step": "audit_complete" if bundle.bundle_sha256 else "audit_pending",
                "status": "ok" if bundle.bundle_sha256 else "pending",
                "tier_used": tier_used,
                "audit_sha256": bundle.bundle_sha256,
            }
        )
        return AutoDesktopRunResult(
            run_id=rid,
            status=status,
            business_id=business_id,
            active_page=details.get("active_page") or (tab.page if tab else ""),
            next_window=details.get("next_window",""),
            window_title=win_title,
            profile_id=profile.profile_id,
            discovery_ms=discovery_ms,
            total_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            controls_discovered=ctrl_count,
            menus_discovered=len(profile.menu_commands),
            fields_updated=fields_updated,
            readback_verified=readback_verified,
            menu_command_executed=menu_executed,
            button_clicked=button_clicked,
            opened_dialog_title=opened_dialog_title,
            som_marks_count=len(twin_frame.som_marks),
            outbound_twin_actions=twin_frame.outbound_desktop_actions,
            tier_used=tier_used,
            compiled_zero_token=False,
            audit_sha256=bundle.bundle_sha256, audit=projection(bundle),
            message=reason,
            snapshot_b64=base64.b64encode(final_png).decode("ascii") if final_png else "",
            som_screenshot_b64=base64.b64encode(twin_frame.som_png_bytes).decode("ascii") if twin_frame.som_png_bytes else "",
            discovered_profile=profile.model_dump(),
            step_timeline=step_timeline,
            suggestions=suggestions,
        )
