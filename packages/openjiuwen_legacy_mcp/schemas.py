"""Step 4：蜂桥 4.0 全系统强类型 Pydantic 数据契约。"""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field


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
    action: Literal["goto", "fill", "fill_secret", "click", "check", "dismiss_modal", "assert"]
    selector: str = ""
    value_key: str = ""
    fingerprint: Optional[ElementFingerprint] = None
    pre_assertion: str = ""
    post_assertion: str = ""
    origin: Literal["baseline", "L1_healed", "L2_healed"] = "baseline"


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
    latency_ms: float = 0.0
    status: str
    evidence: Dict[str, Any] = Field(default_factory=dict)
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class AuditBundle(BaseModel):
    run_id: str
    idempotency_key: str
    tool_name: str
    tier_used: str
    twin_verified: bool
    reconciliation_rate: float
    before_after_screenshots_sha256: List[str] = Field(default_factory=list)
    dom_diff: List[str] = Field(default_factory=list)
    approver_signature: str = "auto_policy_allow"
    prev_bundle_sha256: str = "GENESIS"
    bundle_sha256: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
