"""Zero-touch autonomous desktop onboarding & execution agent (no manual setup required)."""
from __future__ import annotations

import base64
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

from packages.openjiuwen_legacy_mcp.audit_ledger import AuditLedger
from packages.openjiuwen_legacy_mcp.desktop_adapter import (
    _DESKTOP_BUTTON_CLASSES,
    _DESKTOP_INPUT_CLASSES,
    _NON_INTERACTIVE_DESKTOP_CLASSES,
    DesktopControlNode,
    DesktopSnapshotTwin,
    Win32DesktopBackend,
    _detect_canvas_regions,
    _is_lazarus_container_node,
    _pair_neighbor_label,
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
        if node.class_name.lower() in _DESKTOP_BUTTON_CLASSES:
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
    message: str = ""
    snapshot_b64: str = ""
    som_screenshot_b64: str = ""
    discovered_profile: Dict[str, Any] = field(default_factory=dict)
    step_timeline: List[Dict[str, Any]] = field(default_factory=list)
    suggestions: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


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
        self.skills_root = Path(skills_root) if skills_root else Path("packages/swarm_agents/skills")
        self.audit_ledger = audit_ledger or AuditLedger(self.skills_root.parent / "desktop_auto_audit.json")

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
        return inspect_controls_hybrid(self.backend, hwnd, eff_rect)

    def _set_node_text(self, hwnd: int, node: DesktopControlNode, value: str) -> Optional[bool]:
        from ctypes import wintypes

        cls_low = node.class_name.lower()
        if cls_low.startswith("uia:"):
            aid = node.control_id[4:] if node.control_id.lower().startswith("uia:") else node.control_id
            if uia_set_text(hwnd, node.text, str(value), automation_id=aid):
                return True
            logger.debug(
                "uia_set_text returned False for %r (%s); falling back to coordinate entry",
                node.text,
                node.control_id,
            )
            rx, ry = node.center_rel()
            self.backend.set_control_text(hwnd, rx, ry, str(value))
            return False

        send_msg = getattr(self.backend, "_send_message", None)
        if send_msg is not None and node.control_id.isdigit() and cls_low in {"edit", "thunderrt6textbox"}:
            buf = ctypes.create_unicode_buffer(str(value))
            send_msg(wintypes.HWND(int(node.control_id)), 0x000C, 0, ctypes.addressof(buf))
            time.sleep(0.10)
            return None
        rx, ry = node.center_rel()
        self.backend.set_control_text(hwnd, rx, ry, str(value))
        return None

    def _click_node_async(self, hwnd: int, node: DesktopControlNode) -> str:
        from ctypes import wintypes

        cls_low = node.class_name.lower()
        clean_label = node.text.replace("&", "").strip()
        if cls_low.startswith("uia:"):
            aid = node.control_id[4:] if node.control_id.lower().startswith("uia:") else node.control_id
            ok, matched_name = uia_invoke_control(hwnd, node.text, automation_id=aid)
            if ok:
                time.sleep(0.15)
                return matched_name or clean_label
            logger.debug(
                "uia_invoke_control returned False for %r (%s); falling back to click_relative",
                node.text,
                node.control_id,
            )

        post_msg = getattr(self.backend, "_post_message", None)
        if post_msg is not None and node.control_id.isdigit() and cls_low in {"button", "thunderrt6commandbutton"}:
            post_msg(wintypes.HWND(int(node.control_id)), 0x00F5, 0, 0)  # BM_CLICK
            time.sleep(0.20)
            return clean_label
        rx, ry = node.center_rel()
        self.backend.click_relative(hwnd, rx, ry)
        return clean_label

    def _check_numeric_high_risk(self, params: Dict[str, Any]) -> Optional[str]:
        for k, v in params.items():
            kl = k.lower()
            try:
                num = float(v)
            except (TypeError, ValueError):
                continue
            if any(tok in kl for tok in ("sample_rate", "rate_hz", "freq")) and num >= 10_000_000.0:
                return f"High-risk frequency/rate parameter {k}={num} >= 10,000,000; HITL approval required."
            if any(tok in kl for tok in ("amount", "total", "price", "money")) and num >= 50_000.0:
                return f"High-risk financial parameter {k}={num} >= 50,000; HITL approval required."
        return None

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
            if not n.enabled:
                continue
            cls_low = n.class_name.lower()
            if (
                cls_low in _NON_INTERACTIVE_DESKTOP_CLASSES
                or cls_low in _DESKTOP_BUTTON_CLASSES
                or (cls_low == "button" and (n.win_style & 0x0F) == 0x07)
                or _is_lazarus_container_node(n, controls)
            ):
                continue
            _, _, rw, rh = n.rel_bbox
            is_uia = cls_low.startswith("uia:")
            is_edit = cls_low in _DESKTOP_INPUT_CLASSES or (
                not is_uia and not n.text and 0.04 <= rw <= 0.65 and 0.015 <= rh <= 0.10
            )
            if not is_edit:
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
    ) -> Tuple[Dict[str, str], Dict[str, bool]]:
        if not params:
            return {}, {}

        controls, _ = self._inspect_controls_for_hwnd(hwnd, win_rect)
        edit_nodes = self._collect_input_candidates(controls)

        updated: Dict[str, str] = {}
        verified: Dict[str, bool] = {}
        uia_verified: Dict[str, bool] = {}
        used_ids: set[str] = set()

        for p_key, p_val in params.items():
            if p_key in already_filled:
                continue
            best_node: Optional[DesktopControlNode] = None
            best_score = 0.0
            for n, lbl, enabled in edit_nodes:
                if n.control_id in used_ids:
                    continue
                score = _semantic_match_score(p_key, lbl)
                if enabled:
                    score += 0.05
                if score > best_score:
                    best_score = score
                    best_node = n
            if best_node is not None and best_score >= 0.30:
                used_ids.add(best_node.control_id)
                already_filled.add(p_key)
                uia_ok = self._set_node_text(hwnd, best_node, str(p_val))
                updated[p_key] = str(p_val)
                if uia_ok is not None:
                    uia_verified[p_key] = uia_ok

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
                    verified[p_key] = any(txt == p_val for txt in by_id.values())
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
            cls_low = n.class_name.lower()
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
            cls_low = n.class_name.lower()
            if cls_low in _DESKTOP_BUTTON_CLASSES:
                raw_lbl = n.text.replace("&", "").strip()
                if raw_lbl and not _is_sensitive_label(raw_lbl):
                    safe_lbl = sanitize_text(raw_lbl)[:80]
                    if safe_lbl.lower() not in seen_click:
                        seen_click.add(safe_lbl.lower())
                        clickable_labels.append(safe_lbl)
            elif cls_low in _DESKTOP_INPUT_CLASSES or (
                not cls_low.startswith("uia:")
                and cls_low not in _NON_INTERACTIVE_DESKTOP_CLASSES
                and not n.text
                and 0.04 <= n.rel_bbox[2] <= 0.65
                and 0.015 <= n.rel_bbox[3] <= 0.10
            ):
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
            target_dir = profiles_dir or Path("packages/twin_sandbox/profiles/desktop")
            target_dir.mkdir(parents=True, exist_ok=True)
            out_file = target_dir / f"{profile.profile_id}.json"
            out_file.write_text(json.dumps(profile.model_dump(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return profile, len(profile.controls), discovery_ms

    async def auto_run(
        self,
        *,
        title_regex: str,
        profile_id: str = "",
        goal: str = "",
        params: Optional[Dict[str, Any]] = None,
        approved: bool = False,
        dry_run_dialog_cancel: bool = False,
        save_profile: bool = False,
    ) -> AutoDesktopRunResult:
        """零配置全自动：探测窗口与菜单（Win32+UIA）→ 语义填表 → 安全门禁 → 执行菜单/按钮/UIA/LLM规划/Canvas自愈 → 审计。"""
        rid = f"dauto_{uuid.uuid4().hex[:8]}"
        t0 = time.perf_counter()
        eff_params = dict(params or {})
        step_timeline: List[Dict[str, Any]] = []

        # Step 1: Auto-discover window, neighbor-paired Win32/UIA controls, and Win32 menu tree
        profile, ctrl_count, discovery_ms = self.auto_discover(
            title_regex,
            profile_id=profile_id,
            save_profile=save_profile,
        )
        hwnd, win_title, win_rect = self.backend.find_window(title_regex)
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

        # Step 2: Numeric HITL policy gate (zero Win32/UIA writes)
        if not approved:
            num_reason = self._check_numeric_high_risk(eff_params)
            if num_reason:
                step_timeline.append({"step": "policy_gate", "status": "blocked", "detail": num_reason})
                return AutoDesktopRunResult(
                    run_id=rid,
                    status="PENDING_APPROVAL",
                    window_title=win_title,
                    profile_id=profile.profile_id,
                    discovery_ms=discovery_ms,
                    total_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    controls_discovered=ctrl_count,
                    menus_discovered=len(profile.menu_commands),
                    outbound_twin_actions=0,
                    tier_used="Tier0_PolicyGate",
                    message=num_reason,
                    discovered_profile=profile.model_dump(),
                    step_timeline=step_timeline,
                    suggestions=suggestions,
                )

        # Evaluate best goal match among menus and visible Win32/UIA buttons BEFORE firing any action
        best_menu = self._find_best_menu_command(goal, profile.menu_commands)
        best_btn = self._find_best_button_node(goal, controls)

        chosen_label = best_menu[1] if best_menu[0] >= best_btn[0] else (best_btn[1].text if best_btn[1] else "")
        if not approved and (_is_destructive_action(goal) or _is_destructive_action(chosen_label)):
            block_msg = f"Destructive desktop action '{chosen_label or goal}' blocked; HITL approval required."
            step_timeline.append({"step": "policy_gate", "status": "blocked", "detail": block_msg})
            return AutoDesktopRunResult(
                run_id=rid,
                status="PENDING_APPROVAL",
                window_title=win_title,
                profile_id=profile.profile_id,
                discovery_ms=discovery_ms,
                total_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                controls_discovered=ctrl_count,
                menus_discovered=len(profile.menu_commands),
                outbound_twin_actions=0,
                tier_used="Tier0_PolicyGate",
                message=block_msg,
                discovered_profile=profile.model_dump(),
                step_timeline=step_timeline,
                suggestions=suggestions,
            )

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
                if candidates:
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
                    # Enforce destructive & high-risk guardrails on EVERY LLM-planned step BEFORE executing
                    if not approved:
                        for planned in llm_plan:
                            target_label = planned["resolved_label"] or planned["target"]
                            if _is_destructive_action(planned["target"]) or _is_destructive_action(target_label):
                                block_msg = (
                                    f"Destructive LLM-planned desktop action '{target_label}' blocked; "
                                    "HITL approval required."
                                )
                                step_timeline.append(
                                    {"step": "llm_plan_policy_gate", "status": "blocked", "detail": block_msg}
                                )
                                return AutoDesktopRunResult(
                                    run_id=rid,
                                    status="PENDING_APPROVAL",
                                    window_title=win_title,
                                    profile_id=profile.profile_id,
                                    discovery_ms=discovery_ms,
                                    total_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                                    controls_discovered=ctrl_count,
                                    menus_discovered=len(profile.menu_commands),
                                    som_marks_count=len(twin_frame.som_marks),
                                    outbound_twin_actions=twin_frame.outbound_desktop_actions,
                                    tier_used="Tier0_PolicyGate",
                                    message=block_msg,
                                    snapshot_b64=(
                                        base64.b64encode(twin_frame.png_bytes).decode("ascii")
                                        if twin_frame.png_bytes
                                        else ""
                                    ),
                                    som_screenshot_b64=(
                                        base64.b64encode(twin_frame.som_png_bytes).decode("ascii")
                                        if twin_frame.som_png_bytes
                                        else ""
                                    ),
                                    discovered_profile=profile.model_dump(),
                                    step_timeline=step_timeline,
                                    suggestions=suggestions,
                                )
                            if planned["action"] == "set_text":
                                num_risk = self._check_numeric_high_risk({target_label: planned["value"]})
                                if num_risk:
                                    step_timeline.append(
                                        {"step": "llm_plan_policy_gate", "status": "blocked", "detail": num_risk}
                                    )
                                    return AutoDesktopRunResult(
                                        run_id=rid,
                                        status="PENDING_APPROVAL",
                                        window_title=win_title,
                                        profile_id=profile.profile_id,
                                        discovery_ms=discovery_ms,
                                        total_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                                        controls_discovered=ctrl_count,
                                        menus_discovered=len(profile.menu_commands),
                                        som_marks_count=len(twin_frame.som_marks),
                                        outbound_twin_actions=twin_frame.outbound_desktop_actions,
                                        tier_used="Tier0_PolicyGate",
                                        message=num_risk,
                                        snapshot_b64=(
                                            base64.b64encode(twin_frame.png_bytes).decode("ascii")
                                            if twin_frame.png_bytes
                                            else ""
                                        ),
                                        som_screenshot_b64=(
                                            base64.b64encode(twin_frame.som_png_bytes).decode("ascii")
                                            if twin_frame.som_png_bytes
                                            else ""
                                        ),
                                        discovered_profile=profile.model_dump(),
                                        step_timeline=step_timeline,
                                        suggestions=suggestions,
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

        # Step 4: Fill matching Win32/UIA Edit controls on main window
        filled_keys: set[str] = set()
        fields_updated, readback_verified = self._fill_matching_edits(
            hwnd,
            eff_params,
            filled_keys,
            win_rect=win_rect,
        )
        if fields_updated:
            step_timeline.append(
                {
                    "step": "fill_fields",
                    "status": "ok",
                    "fields": list(fields_updated.keys()),
                    "verified": dict(readback_verified),
                }
            )

        # Step 5: Execute goal via menu command, Win32/UIA button click, Canvas 3/3 Twin, or LLM multi-step plan
        menu_executed = ""
        button_clicked = ""
        opened_dialog_title = ""
        tier_used = "ZeroTouch_Auto"
        compiled_zero = False

        wins_before = {w[0] for w in self._visible_windows_for_pid(pid)}

        if best_menu[0] >= 0.35 and best_menu[0] >= best_btn[0]:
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
            # Wait briefly for any modal dialog / analysis window spawned by the menu command
            new_hwnd = 0
            for _ in range(12):
                time.sleep(0.22)
                for wh, wt in self._visible_windows_for_pid(pid):
                    if wh not in wins_before and "ELANIX" not in wt and "UAC" not in wt:
                        new_hwnd = wh
                        opened_dialog_title = wt
                        break
                if new_hwnd:
                    break

            if new_hwnd and len(filled_keys) < len(eff_params):
                dlg_upd, dlg_ver = self._fill_matching_edits(new_hwnd, eff_params, filled_keys)
                fields_updated.update(dlg_upd)
                readback_verified.update(dlg_ver)
                if dlg_upd:
                    step_timeline.append(
                        {
                            "step": "dialog_fill_fields",
                            "dialog": opened_dialog_title,
                            "fields": list(dlg_upd.keys()),
                            "verified": dict(dlg_ver),
                            "status": "ok",
                        }
                    )
                dlg_ctrls, _ = self._inspect_controls_for_hwnd(new_hwnd)
                close_kw = "cancel" if dry_run_dialog_cancel else "ok"
                close_btn = next(
                    (
                        n
                        for n in dlg_ctrls
                        if n.class_name.lower() in _DESKTOP_BUTTON_CLASSES
                        and n.text.replace("&", "").strip().lower() == close_kw
                    ),
                    None,
                )
                if close_btn is not None:
                    button_clicked = self._click_node_async(new_hwnd, close_btn)
                    step_timeline.append(
                        {
                            "step": "dialog_click",
                            "action": "click",
                            "dialog": opened_dialog_title,
                            "target": button_clicked,
                            "status": "executed",
                        }
                    )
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
            self.backend.click_relative(hwnd, cx, cy)
            button_clicked = f"GDI_Canvas_3of3({round(cx, 3)},{round(cy, 3)})"
            tier_used = "Tier2_Twin_AutoHeal"
            compiled_zero = True
            skill_file = self.skills_root / f"desktop-auto-{profile.profile_id}" / "compiled_auto_workflow.json"
            skill_file.parent.mkdir(parents=True, exist_ok=True)
            skill_file.write_text(
                json.dumps({"profile_id": profile.profile_id, "canvas_bbox": list(bbox)}, indent=2),
                encoding="utf-8",
            )
            step_timeline.append(
                {
                    "step": "canvas_twin_click",
                    "action": "click_canvas",
                    "target": button_clicked,
                    "status": "executed",
                }
            )
        elif llm_plan:
            tier_used = "Tier2_LLM_DesktopPlan"
            executed_menus: List[str] = []
            executed_buttons: List[str] = []
            cur_controls = controls
            for step_idx, planned in enumerate(llm_plan[:3], start=1):
                if step_idx > 1:
                    time.sleep(0.18)
                    cur_controls, _ = self._inspect_controls_for_hwnd(hwnd, win_rect)
                act = planned["action"]
                tgt = planned["target"]
                if act == "menu":
                    sc, mpath, mid = self._find_best_menu_command(tgt, profile.menu_commands)
                    if sc >= 0.45 and mid:
                        self.backend.post_menu_command(hwnd, mid)
                        entry = f"{mpath} (id={mid})"
                        executed_menus.append(entry)
                        step_timeline.append(
                            {
                                "step": f"llm_step_{step_idx}",
                                "action": "menu",
                                "target": mpath,
                                "menu_id": mid,
                                "status": "executed",
                            }
                        )
                    else:
                        step_timeline.append(
                            {
                                "step": f"llm_step_{step_idx}",
                                "action": "menu",
                                "target": tgt,
                                "status": "skipped",
                                "detail": "menu path not found",
                            }
                        )
                elif act == "click":
                    sc, node = self._find_best_button_node(tgt, cur_controls)
                    if sc >= 0.40 and node is not None:
                        clicked = self._click_node_async(hwnd, node)
                        executed_buttons.append(clicked)
                        step_timeline.append(
                            {
                                "step": f"llm_step_{step_idx}",
                                "action": "click",
                                "target": clicked,
                                "class_name": node.class_name,
                                "status": "executed",
                            }
                        )
                    else:
                        step_timeline.append(
                            {
                                "step": f"llm_step_{step_idx}",
                                "action": "click",
                                "target": tgt,
                                "status": "skipped",
                                "detail": "control not found",
                            }
                        )
                elif act == "set_text":
                    sc, node, lbl = self._find_best_input_node(tgt, cur_controls)
                    if sc >= 0.35 and node is not None:
                        val = planned["value"]
                        field_key = lbl or tgt
                        uia_ok = self._set_node_text(hwnd, node, val)
                        fields_updated[field_key] = val
                        if uia_ok is not None:
                            ver_ok = uia_ok
                        else:
                            refreshed = self.backend.inspect_controls(hwnd)
                            ver_ok = any(n.text == val for n in refreshed)
                        readback_verified[field_key] = ver_ok
                        step_timeline.append(
                            {
                                "step": f"llm_step_{step_idx}",
                                "action": "set_text",
                                "target": field_key,
                                "class_name": node.class_name,
                                "verified": ver_ok,
                                "status": "executed",
                            }
                        )
                    else:
                        step_timeline.append(
                            {
                                "step": f"llm_step_{step_idx}",
                                "action": "set_text",
                                "target": tgt,
                                "status": "skipped",
                                "detail": "input control not found",
                            }
                        )
            menu_executed = "; ".join(executed_menus)
            button_clicked = "; ".join(executed_buttons)

        time.sleep(0.15)
        after_png = b""
        try:
            after_png, _ = self.backend.capture_window_png(hwnd)
        except Exception as exc:
            logger.debug("Post-action desktop screenshot skipped: %s", exc)
        final_png = after_png or twin_frame.png_bytes
        bundle = self.audit_ledger.append(
            AuditBundle(
                run_id=rid,
                idempotency_key=f"auto-{rid}",
                tool_name=f"desktop.auto.{profile.profile_id}",
                tier_used=tier_used,
                twin_verified=True,
                reconciliation_rate=1.0,
                approver_signature="hitl_approved" if approved else "auto_policy_allow",
            )
        )
        step_timeline.append(
            {
                "step": "audit_complete",
                "status": "ok",
                "tier_used": tier_used,
                "audit_sha256": bundle.bundle_sha256,
            }
        )
        return AutoDesktopRunResult(
            run_id=rid,
            status="COMPLETED",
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
            compiled_zero_token=compiled_zero,
            audit_sha256=bundle.bundle_sha256,
            message=f"Zero-touch execution completed on '{win_title}'",
            snapshot_b64=base64.b64encode(final_png).decode("ascii") if final_png else "",
            som_screenshot_b64=base64.b64encode(twin_frame.som_png_bytes).decode("ascii") if twin_frame.som_png_bytes else "",
            discovered_profile=profile.model_dump(),
            step_timeline=step_timeline,
            suggestions=suggestions,
        )
