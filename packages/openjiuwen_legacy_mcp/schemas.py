"""Step 4：蜂桥 4.0 全系统强类型 Pydantic 数据契约。"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from enum import Enum
import ipaddress
import os
import re
from typing import Any, Dict, List, Literal, Optional, Tuple
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator


def public_options(options: Sequence[str]) -> list[str]:
    """Keep customer names, account identifiers and arbitrary list data out of profiles."""
    choices = {s.casefold() for s in options}
    categories = {"yes", "no", "true", "false", "是", "否", "male", "female", "other", "m", "f",
                  "男", "女", "其他", "none", "unknown", "n/a", "unspecified", "select", "请选择", ""}
    if 2 <= len(options) <= 12 and len(choices) == len(options) and choices <= categories:
        return [s for s in options if s]
    return []


class DisambiguationDecision(str, Enum):
    PROCEED = "PROCEED"
    HALT_AMBIGUOUS = "HALT_AMBIGUOUS"
    NOT_FOUND = "NOT_FOUND"


class ExecutionTier(str, Enum):
    TIER0_PROTOCOL = "Tier0_Protocol"
    TIER1_COMPILED = "Tier1_Compiled"
    TIER2_TWIN_MULTIMODAL = "Tier2_Twin_Multimodal"


class ElementFingerprint(BaseModel):
    """六维多信号元素指纹，彻底替代脆弱的单点 CSS 选择器。"""

    stable_attrs: Dict[str, str] = Field(default_factory=dict)
    text_label: str = ""
    aria_role: str = ""
    dom_path: str = ""
    neighbor_anchors: List[str] = Field(default_factory=list)
    business_intent: str = ""
    visual_bbox: Optional[Tuple[float, float, float, float]] = None
    confidence_weights: Dict[str, float] = Field(
        default_factory=lambda: {
            "stable_attrs": 0.30,
            "text_label": 0.25,
            "aria_role": 0.10,
            "dom_path": 0.10,
            "neighbor_anchors": 0.15,
            "business_intent": 0.10,
        }
    )


class CandidateMatch(BaseModel):
    selector: str
    text: str = ""
    attrs: Dict[str, str] = Field(default_factory=dict)
    total_score: float
    breakdown: Dict[str, float] = Field(default_factory=dict)
    frame_index: int = 0
    frame_selector: str = ""
    bounding_box: Optional[Tuple[float, float, float, float]] = None


class DisambiguationResult(BaseModel):
    decision: DisambiguationDecision
    top1: Optional[CandidateMatch] = None
    top2: Optional[CandidateMatch] = None
    uniqueness_margin: float = 0.0
    candidates: List[CandidateMatch] = Field(default_factory=list)
    reason: str = ""


class SOPStep(BaseModel):
    step_id: int
    intent: str
    action: Literal[
        "goto",
        "login",
        "fill",
        "fill_secret",
        "select",
        "click",
        "click_canvas",
        "check",
        "upload_file",
        "dismiss_modal",
        "confirm_dialog",
        "wait",
        "assert",
    ]
    selector: str = ""
    fallback_selector: str = ""
    frame_selector: str = ""
    visual_bbox: Optional[Tuple[float, float, float, float]] = None
    wait_for_selector: str = ""
    value_key: str = ""
    fingerprint: Optional[ElementFingerprint] = None
    pre_assertion: str = ""
    post_assertion: str = ""
    origin: Literal["baseline", "L1_healed", "L2_healed"] = "baseline"


class FormFieldSpec(BaseModel):
    """通用 Web 表单字段声明：支持除默认 4 财务字段外的任意遗留系统表单输入。"""

    key: str
    label: str = ""
    selector: str = ""
    field_type: Literal[
        "text",
        "email",
        "url",
        "tel",
        "search",
        "number",
        "range",
        "color",
        "select",
        "textarea",
        "date",
        "time",
        "datetime-local",
        "month",
        "week",
        "checkbox",
        "radio",
        "file",
        "password",
    ] = "text"
    required: bool = False
    default_value: str = ""
    aliases: List[str] = Field(default_factory=list)
    options: List[str] = Field(default_factory=list)
    multiple: bool = False
    accept: str = ""
    ledger_column: str = ""
    # Required business fields are verified unless explicitly marked non-business.
    verify_in_ledger: bool | None = None


class TargetSystemProfile(BaseModel):
    """通用老系统业务表单画像：解耦表单路径、写接口路由、字段映射与影子回放列表模板。"""

    profile_id: str
    display_name: str
    entry_path: str
    write_endpoint_paths: List[str] = Field(default_factory=list)
    list_path: str
    form_selector: str = "form"
    expand_trigger_selector: str = ""
    expand_row_selector: str = ""
    save_hidden_field_name: str = "save"
    save_hidden_field_value: str = "Submit"
    idempotency_field_aliases: List[str] = Field(default_factory=lambda: ["idempotency_key"])
    entity_field_aliases: List[str] = Field(default_factory=lambda: ["vendor"])
    amount_field_aliases: List[str] = Field(default_factory=lambda: ["amount"])
    secondary_field_aliases: List[str] = Field(default_factory=lambda: ["tax_id"])
    list_table_id: str = "twin-records-table"
    list_columns: List[str] = Field(
        default_factory=lambda: ["ID", "AliasKey", "Entity", "Amount", "SecondaryID", "Status"]
    )
    base_url: str = ""
    login_path: str = ""
    login_username: str = ""
    login_user_selector: str = "#username"
    login_password_selector: str = "#password"
    login_submit_selector: str = "button[type='submit'], input[type='submit']"
    detail_url_pattern: str = ""
    void_button_selector: str = ""
    submit_button_selector: str = ""
    submit_button_label: str = ""
    receipt_selector: str = ""
    rejection_selector: str = ""
    field_selectors: Dict[str, str] = Field(default_factory=dict)
    custom_fields: List[FormFieldSpec] = Field(default_factory=list)
    # Empty on existing profiles so their approval snapshots and operation digests stay stable.
    native_post_defaults: Dict[str, str] = Field(default_factory=dict, exclude_if=lambda value: not value)
    amount_field_key: str | None = None  # None = unconfirmed, "" = no monetary field
    skipped_fields: List[Dict[str, str]] = Field(default_factory=list)
    ai_enhancement: Dict[str, Any] = Field(default_factory=dict)
    healthcheck_path: str = ""
    reconcile_mode: Literal["ui_table", "receipt_text", "none"] = "ui_table"
    requires_auth: bool = False
    credential_ref: str = ""
    is_builtin_demo: bool = False

    @field_validator("amount_field_key")
    @classmethod
    def _check_amount_mapping(cls, key: str | None, info: Any) -> str | None:
        fields = {field.key: field for field in info.data.get("custom_fields", [])}
        if key and (key not in fields or fields[key].field_type in {"password", "file"}):
            raise ValueError("请选择有效的金额字段")
        if key == "" and "amount" in fields:
            raise ValueError("表单包含 amount，请确认金额字段")
        return key

    @staticmethod
    def _validate_safe_url(raw: str, field_name: str, *, allow_relative: bool = False) -> str:
        val = (raw or "").strip()
        if not val:
            return ""
        lower = val.lower()
        if lower.startswith(("javascript:", "data:", "vbscript:", "file:", "ftp:", "gopher:")):
            raise ValueError(f"{field_name} uses forbidden URL scheme: {val!r}")
        if allow_relative and "://" not in val:
            return val
        parsed = urlparse(val)
        if parsed.scheme.lower() not in {"http", "https"}:
            raise ValueError(f"{field_name} must use http:// or https:// scheme, got: {parsed.scheme!r}")
        host = (parsed.hostname or "").strip().lower()
        if not host:
            raise ValueError(f"{field_name} must contain a valid hostname: {val!r}")
        blocked_hosts = {
            "169.254.169.254",
            "100.100.100.200",
            "metadata.google.internal",
            "metadata.goog",
            "fd00:ec2::254",
        }
        if host in blocked_hosts or host.endswith(".metadata.google.internal"):
            raise ValueError(f"{field_name} targets blocked metadata host: {host!r}")
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
                raise ValueError(f"{field_name} targets forbidden IP range: {host!r}")
        except ValueError as exc:
            if "forbidden IP range" in str(exc):
                raise
        allowlist_raw = (os.getenv("ALLOWED_TARGET_HOSTS") or "").strip()
        if allowlist_raw:
            allowed_hosts = {h.strip().lower() for h in allowlist_raw.split(",") if h.strip()}
            if allowed_hosts and host not in allowed_hosts:
                raise ValueError(f"{field_name} host {host!r} is not in ALLOWED_TARGET_HOSTS")
        return val

    @field_validator("base_url")
    @classmethod
    def _check_base_url(cls, v: str) -> str:
        return cls._validate_safe_url(v, "base_url", allow_relative=False)

    @field_validator("entry_path", "list_path", "login_path", "detail_url_pattern", "healthcheck_path")
    @classmethod
    def _check_path_urls(cls, v: str, info: Any) -> str:
        return cls._validate_safe_url(v, str(info.field_name), allow_relative=True)

    @field_validator("write_endpoint_paths")
    @classmethod
    def _check_write_endpoints(cls, v: List[str]) -> List[str]:
        return [cls._validate_safe_url(item, "write_endpoint_paths", allow_relative=True) for item in v]


class DesktopControlSpec(BaseModel):
    """桌面遗留软件单个控件的 UIA/Win32 与相对坐标多信号描述。"""

    field_key: str
    control_type: Literal["Edit", "Button", "CheckBox", "RadioButton", "ComboBox", "CanvasRegion", "MenuItem", "Text"] = "Edit"
    automation_id: str = ""
    control_name: str = ""
    class_name: str = ""
    rel_bbox: Optional[Tuple[float, float, float, float]] = None
    action: Literal["set_text", "click", "click_canvas", "read_text"] = "set_text"
    high_risk: bool = False
    multiline: bool = False
    options: List[str] = Field(default_factory=list, exclude_if=lambda value: not value)

    @field_validator("options")
    @classmethod
    def _public_selection(cls, values: List[str]) -> List[str]:
        # Saving an edited client profile must not persist a private business list.
        return public_options(values)


class DesktopAppProfile(BaseModel):
    """Windows/桌面老软件声明式配置画像（如 SystemView / LegacySim 2004 等 Win32/MFC/Tkinter 客户端）。"""

    profile_id: str
    display_name: str
    window_title_regex: str
    window_binding: str = Field(default="", pattern=r"^(?:(?:single|multi)(?:\.[0-9a-f]{64}){3}(?:\.[0-9]{1,10})?)?$",
                                exclude_if=lambda value: not value)
    executable_name: str = ""
    controls: List[DesktopControlSpec] = Field(default_factory=list)
    menu_commands: Dict[str, int] = Field(default_factory=dict)
    submit_control_key: str = "submit"
    status_control_key: str = "status"
    high_risk_actions: List[str] = Field(default_factory=list)
    high_risk_threshold_field: str = ""
    high_risk_threshold_value: float = 0.0
    require_approval_for_high_risk: bool = True
    disabled_controls_skipped: int = 0
    ai_enhancement: Dict[str, Any] = Field(default_factory=dict)
    notes: str = ""

    @field_validator("window_title_regex")
    @classmethod
    def _check_window_regex(cls, v: str) -> str:
        val = (v or "").strip()
        if not val:
            raise ValueError("window_title_regex must not be empty")
        try:
            re.compile(val)
        except re.error as exc:
            raise ValueError(f"Invalid window_title_regex {val!r}: {exc}") from exc
        return val

    @field_validator("executable_name")
    @classmethod
    def _check_executable_name(cls, v: str) -> str:
        val = (v or "").strip()
        forbidden = (";", "|", "&", "$", "`", "<", ">", "\n", "\r")
        if any(ch in val for ch in forbidden):
            raise ValueError(f"executable_name contains forbidden shell characters: {val!r}")
        return val


class CompiledSkillSpec(BaseModel):
    skill_id: str
    version: str = "1.1.0"
    target_url: str
    steps: List[SOPStep] = Field(default_factory=list)
    evolved_from: Optional[str] = None
    zero_token_ready: bool = True


class HAREntry(BaseModel):
    method: str
    url: str
    status: int = 200
    request_headers: Dict[str, str] = Field(default_factory=dict)
    request_body: Dict[str, Any] = Field(default_factory=dict)
    response_body: Any = None


class TwinSnapshot(BaseModel):
    snapshot_id: str
    target_url: str
    failed_step_id: int
    error_code: str
    sanitized_html: str
    inline_css: str = ""
    frame_html_map: Dict[str, str] = Field(default_factory=dict)
    canvas_bitmaps: Dict[str, str] = Field(default_factory=dict)
    screenshot_b64: str = ""
    som_screenshot_b64: str = ""
    som_marks: List[Dict[str, Any]] = Field(default_factory=list)
    viewport: Dict[str, int] = Field(default_factory=lambda: {"width": 1280, "height": 800})
    accessibility_tree: List[Dict[str, Any]] = Field(default_factory=list)
    har_entries: List[HAREntry] = Field(default_factory=list)
    content_sha256: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class VirtualMCPToolSpec(BaseModel):
    tool_name: str
    description: str
    skill_id: str
    input_schema: Dict[str, Any]
    idempotency_key_field: str = "idempotency_key"
    risk_level: Literal["low", "medium", "high"] = "medium"
    saga_compensate_tool: Optional[str] = None


class ExecutionTraceEvent(BaseModel):
    run_id: str
    role: Literal["leader", "scout", "weaver", "runner", "guardian", "auditor"]
    tier: ExecutionTier
    step_index: int
    token_used: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    status: str
    fault_code: Optional[str] = None
    screenshot_b64: Optional[str] = None
    evidence: Dict[str, Any] = Field(default_factory=dict)
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class AuditBundle(BaseModel):
    run_id: str
    idempotency_key: str
    tool_name: str
    tier_used: str
    twin_verified: bool
    reconciliation_rate: float | None
    outcome: str | None = None
    evidence_v2: dict | None = Field(default=None, exclude_if=lambda value: value is None)
    before_after_screenshots_sha256: List[str] = Field(default_factory=list)
    dom_diff: List[str] = Field(default_factory=list)
    approver_signature: str = "auto_policy_allow"
    prev_bundle_sha256: str = "GENESIS"
    bundle_sha256: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
