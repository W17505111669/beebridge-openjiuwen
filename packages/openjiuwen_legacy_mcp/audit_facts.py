"""Small, non-secret facts shared by the workflow, adapters and console."""
from __future__ import annotations

import hashlib
import json
from uuid import uuid4

from packages.openjiuwen_legacy_mcp.schemas import AuditBundle, CompiledSkillSpec


def twin_state(report: dict | None) -> str:
    if report is None:
        return "NOT_RUN"
    checks = {"passed_count": 3, "total_count": 3, "outbound_prod_calls": 0}
    ok = (isinstance(report, dict) and report.get("status") == "VERIFIED_READY_FOR_APPROVAL"
          and all(type(report.get(k)) is int and report[k] == v for k, v in checks.items()))
    return "VERIFIED" if ok else "FAILED"


def _scope(run_id, profile_id, skill, app_type="web"):
    scope = dict(run_id=run_id, profile_id=profile_id, app_type=app_type)
    if isinstance(skill, CompiledSkillSpec):
        raw = json.dumps(skill.model_dump(mode="json"), sort_keys=True).encode()
        scope.update(skill_id=skill.skill_id, skill_version=skill.version,
                     candidate_sha256="sha256:" + hashlib.sha256(raw).hexdigest())
    return scope


def bind_report(report: dict, run_id: str, profile_id: str, skill: CompiledSkillSpec) -> dict:
    """Stamp only at the verification boundary. Never rebind a stale report."""
    return {**_scope(run_id, profile_id, skill), **report}


def evidence(run_id: str, profile_id: str, outcome: str, *, reason="", level="NONE",
             refs=None, skill=None, report=None, app_type="web", coordinate_verified=None) -> dict:
    scope = _scope(run_id, profile_id, skill, app_type)
    twin = twin_state(report)
    if twin == "VERIFIED" and (
        app_type != "web" or "candidate_sha256" not in scope
        or any(not v or report.get(k) != v for k, v in scope.items())
    ):
        twin = "FAILED"
    business = "UNVERIFIED"
    if outcome in {"POSTED", "RECONCILED"} and level == "LEDGER":
        business = "VERIFIED"
    elif outcome == "COMPLETED" and level == "DESKTOP_READBACK":
        business = "COMPLETED"
    elif outcome in {"FAILED", "REVIEW_REQUIRED", "ROLLED_BACK", "REJECTED_BLOCKED",
                     "APPROVED_NOT_EXECUTED", "BUDGET_EXHAUSTED"}:
        business = outcome
    references = dict(refs or {})
    if report and isinstance(report, dict):
        references["twin"] = {k: report[k] for k in (*scope, "status", "passed_count", "total_count",
                                                      "outbound_prod_calls") if k in report}
    facts = dict(scope=scope, action_id=uuid4().hex, business_state=business, reason=reason or outcome,
                 evidence_level=level, twin_state=twin, evidence_refs=references)
    if coordinate_verified is not None:
        facts["coordinate_verified"] = coordinate_verified
    return facts


def projection(bundle: AuditBundle) -> dict:
    facts = bundle.evidence_v2 or {}
    return dict(business_state=facts.get("business_state", "UNKNOWN"),
                evidence_level=facts.get("evidence_level", "UNKNOWN"),
                twin_state=facts.get("twin_state", "UNKNOWN"), evidence_v2=facts,
                audit_status="SEALED" if bundle.bundle_sha256 else "PENDING",
                audit_sha256=bundle.bundle_sha256)


def frozen_result(run_id: str, key: str) -> dict:
    return dict(run_id=run_id, idempotency_key=key, status="REVIEW_REQUIRED", audit_status="PENDING", audit_blocked=True,
                business_state="REVIEW_REQUIRED", twin_state="NOT_RUN", audit_sha256="",
                reason="Audit recovery required. Writes frozen.")
