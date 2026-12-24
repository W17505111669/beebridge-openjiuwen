"""Run-private locator trials. Neither the journal nor a twin report grants write access."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from uuid import uuid4

from .audit_facts import bind_report, evidence
from .errors import InvariantViolationError
from .intent import digest
from .schemas import CompiledSkillSpec


def can_trial(phase: str, twin: str, attempts: int, approved: bool) -> bool:
    return (phase == "PRE_SUBMIT" and twin == "VERIFIED" and type(attempts) is int
            and attempts == 0 and approved is True)


def _version(version):
    return version if re.fullmatch(r"v?\d{1,8}\.\d{1,8}\.\d{1,8}", version) else digest(version)


class SkillStage:
    """Keep executable content in this run only. Archive non-executable fingerprints exclusively."""

    def __init__(self, run: str, profile: str, runtime: Path | None, skills: Path):
        self.run, self.profile = run, profile
        self.runtime, self.skills = runtime, skills
        self.path = None
        self.attempts = 0
        self.reason = ""
        self.twin = "NOT_RUN"
        self.base = ""
        self.candidate = ""
        self.status = ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, kind, exc, tb):
        self.finish("CANCELLED" if isinstance(exc, asyncio.CancelledError) else "FAILED")

    def _write(self, name, data):
        if self.path:
            with (self.path / name).open("x", encoding="utf8") as stream:
                json.dump(data, stream, sort_keys=True)

    def stage(self, base: CompiledSkillSpec, candidate: CompiledSkillSpec, locator_only: bool):
        if self.candidate:
            raise PermissionError("A candidate already exists in this run")
        self.base = digest(base.model_dump(mode="json"))
        self.candidate = digest(candidate.model_dump(mode="json"))
        if not locator_only or base.skill_id != self.profile or candidate.skill_id != self.profile:
            self.reason = "PLAN_CHANGED"
        summary = "LOCATOR_ONLY" if not self.reason else "PLAN_CHANGED"
        if self.runtime:
            root = self.runtime.resolve()
            path = root / "skill_stage" / (digest(self.run)[:16] + "-" + uuid4().hex[:16])
            if path.resolve() != path or path.is_relative_to(self.skills.resolve()):
                raise PermissionError("Candidate directory is not isolated")
            path.mkdir(parents=True, exist_ok=False)
            self.path = path
            self._write("candidate.json", dict(
                run_sha256=digest(self.run), profile_sha256=digest(self.profile), changes=summary,
                base_version=_version(base.version), base_sha256=self.base, version=_version(candidate.version),
                candidate_sha256=bind_report({}, self.run, self.profile, candidate)["candidate_sha256"],
                steps=[dict(action=s.action, selector_sha256=digest(s.selector)) for s in candidate.steps],
            ))
        return [summary]

    async def verify(self, twin, snapshot, candidate, cases):
        probe = candidate.model_copy(deep=True)
        try:
            report = await twin.verify_patch_in_twin(snapshot, probe, cases)
            raw = report.model_dump()
        except InvariantViolationError as exc:
            raw = dict(exc.details, status="REJECTED")
        bound = bind_report(raw, self.run, self.profile, candidate)
        state = evidence(self.run, self.profile, "", skill=candidate, report=bound)["twin_state"]
        if self.reason or state != "VERIFIED" or probe != candidate or not self.matches(candidate):
            self.twin = "FAILED"
            self.reason = self.reason or "TWIN_FAILED"
        else:
            self.twin = state
        # Keep only counters and our own binding. Never copy intercepted requests,
        # user-controlled stale scope values, selectors, DOM or screenshots.
        counts = {key: raw[key] if type(raw.get(key)) is int else -1
                  for key in ("passed_count", "total_count", "outbound_prod_calls")}
        facts = dict(counts, status="VERIFIED_READY_FOR_APPROVAL" if self.twin == "VERIFIED" else "REJECTED")
        self._write("verification.json", facts)
        return bind_report(facts, self.run, self.profile, candidate)

    def matches(self, skill):
        return self.candidate == digest(skill.model_dump(mode="json"))

    def current(self, base, skill):
        return self.base == digest(base.model_dump(mode="json")) and self.matches(skill)

    def allow(self, phase, base, skill):
        if not self.reason and self.path and can_trial(phase, self.twin, self.attempts, self.current(base, skill)):
            return True
        self.reason = self.reason or "SCOPE_CHANGED"
        return False

    def begin(self):
        if self.attempts or self.reason or self.twin != "VERIFIED":
            raise PermissionError("Candidate trial unavailable")
        self.attempts += 1

    def settle(self, result):
        status = result["status"]
        if status == "POSTED" and not (
            result.get("business_state") == "VERIFIED" and result.get("evidence_level") == "LEDGER"
            and result.get("audit_status") == "SEALED" and result.get("audit_sha256")
            and result.get("twin_state") == "VERIFIED"
        ):
            status = "UNVERIFIED"
            self.reason = "AUDIT_PENDING" if result.get("audit_status") == "PENDING" else "INCOMPLETE_EVIDENCE"
        self.finish(status)

    def finish(self, status):
        if not self.path or self.status:
            return
        self.status = status if status in {"POSTED", "UNVERIFIED", "REVIEW_REQUIRED", "CANCELLED",
                                         "FAILED", "BUDGET_EXHAUSTED", "ROLLED_BACK"} else "FAILED"
        try:
            self._write("outcome.json", dict(
                status=self.status, attempts=self.attempts, quarantined=self.status != "POSTED",
                reason=self.reason or ("" if self.status == "POSTED" else self.status),
            ))
        except OSError:
            # The operation ledger and audit must still settle after a possible write.
            logging.getLogger(__name__).exception("Candidate outcome unavailable")
