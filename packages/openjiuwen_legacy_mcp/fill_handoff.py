"""One inspected, revalidated, non-submitting edit action per business key."""
from __future__ import annotations

import hmac
from copy import deepcopy
from pathlib import Path
import re
import secrets
import time
from uuid import uuid4

from packages.swarm_agents.runtime import Run, WriteGate
from . import desktop_session, intent, operation_store, step_observation as journal
from .field_binding import Bindings, Refused, sensitive_label
from .audit_facts import evidence
from .audit_ledger import AuditLedger
from .schemas import AuditBundle
from .saga_checkpointer import PolicyEngine

# Losing the process expires previews, never registration or evidence.
_SECRET = secrets.token_bytes(32)


def _signature(expires, scope):
    return hmac.digest(_SECRET, intent.digest([expires, scope]).encode(), "sha256").hex()


def _current(token, scope):
    expires, _, signature = token.partition(".")
    if (not re.fullmatch(r"\d{1,12}", expires) or time.time() >= int(expires)
            or not re.fullmatch("[a-f0-9]{64}", signature)
            or not hmac.compare_digest(_signature(expires, scope), signature)):
        raise Refused("PREVIEW_EXPIRED")


def _policy(directory, sheet, mapping):
    threshold = PolicyEngine(runtime_dir=directory).high_amount_threshold
    protected = any(sensitive_label(name) for name in mapping.values())
    decision = PolicyEngine(threshold).evaluate(
        "desktop.auto." + sheet.profile_id.casefold(), is_ambiguous=protected)
    if intent.gate(decision, bound=False) != "ALLOW":
        raise Refused("POLICY")
    return threshold


class FillService:
    def __init__(self, directory: Path, windows):
        self.directory = directory
        self.db = directory / "web_requests.db"
        self.bindings = Bindings(directory)
        self.windows = windows

    def _audit_gate(self):
        try:
            ledger = AuditLedger(self.directory / "audit_ledger.json")
            ledger.check_write()
            return ledger
        except (PermissionError, ValueError, OSError) as exc:
            raise Refused("STORE_UNAVAILABLE") from exc

    def inspect(self, profile_id, title_regex):
        return self.bindings.present(self.windows.observe(profile_id, title_regex))

    def save(self, profile_id, title_regex, fingerprint, version, mapping):
        sheet = self.windows.observe(profile_id, title_regex)
        return self.bindings.save(sheet, fingerprint, version, mapping)

    def _plan(self, profile_id, title_regex, fingerprint, version, values):
        self._audit_gate()
        s = deepcopy(self.windows.observe(profile_id, title_regex))
        view = self.bindings.present(s)
        if not view["eligible"]:
            raise Refused("NOT_ELIGIBLE")
        if (not version or s.fingerprint != fingerprint or view["version"] != version
                or s.profile_id != profile_id):
            raise Refused("BINDING_CONFLICT")
        aliases = {c["key"]: c["field"] for c in view["controls"] if c["required"]}
        if (s.document_key not in values or set(values) != s.editable or set(values) != s.values.keys()
                or any(not isinstance(v, str) or not (1 <= len(v) <= 80) or not v.isprintable()
                       or v.strip() != v or "|" in v for v in values.values())):
            raise Refused("INVALID_BINDING")
        reference = values[s.document_key]
        if not re.fullmatch("[A-Za-z0-9_-]{1,48}", reference):
            raise Refused("INVALID_BINDING")
        threshold = _policy(self.directory, s, aliases)
        key = intent.identity("local", "desktop:" + profile_id, "EXECUTE", reference)
        reasons = []
        if any(s.values.values()):
            reasons.append("OCCUPIED")
        if (operation_store.inspect_operation(self.db, key)
                or any(row[s.document_key] == reference for _, row in s.evidence)):
            reasons.append("PENDING")
        changes = [dict(key=k, field=aliases[k], before="", after=values[k]) for k in aliases]
        scope = intent.scope(key[1], key[2], reference,
                             plan=["FILL_ONLY", s.title, title_regex, s.instance, s.values,
                                   s.evidence, changes, s.fingerprint, version],
                             skill=[s.profile_hash, version], threshold=threshold)
        return s, key, scope, changes, reasons

    def preview(self, **request):
        s, key, scope, changes, reasons = self._plan(**request)
        expires = str(int(time.time()) + 120)
        return dict(token="" if reasons else expires + "." + _signature(expires, scope),
                    window_title=s.title, business_id=key[3], changes=changes if not reasons else [],
                    allowed=not reasons, reasons=reasons)

    def fill(self, token, **request):
        s, key, scope, changes, reasons = self._plan(**request)
        if reasons:
            raise Refused("RECHECK_REQUIRED")
        _current(token, scope)
        values = request["values"]
        execution = Run(self.db, "fill_" + uuid4().hex)
        desktop_session.bind(self.db, key, s.application, execution.root_run_id, fill_only=True)
        digest = intent.digest(["FILL_ONLY", request["version"], values])
        if execution.claim(key, "CREATE", digest):
            raise Refused("RECHECK_REQUIRED")
        record = dict(digest=digest, identity=list(key), instance=s.instance, pattern=s.pattern,
                      run_id=execution.run_id,
                      fingerprint=s.fingerprint, version=request["version"], scope=scope, trace=[],
                      original_evidence=intent.digest(s.evidence), expected=intent.digest(values),
                      public=dict(action_id=execution.action_id, profile_id=s.profile_id,
                                  window_title=s.title, business_id=key[3]),
                      fields=[dict(field=c["field"], state="NOT_STARTED") for c in changes])
        expected = s.values.copy()
        mapping = {c["key"]:c["field"] for c in changes}

        def observe():
            live = self.windows.observe(s.profile_id, s.pattern)
            if (live.reasons or live.instance != s.instance or live.fingerprint != s.fingerprint
                    or live.title != s.title or live.evidence != s.evidence
                    or self.bindings.read(live)[0] != record["version"]):
                raise Refused("TARGET_CHANGED")
            return live

        def guard():
            _current(token, scope)
            self._audit_gate()
            live = observe()
            threshold = _policy(self.directory, live, mapping)
            if (live.values != expected or intent.digest(["policy-v1", float(threshold)]) != scope["policy_version"]
                    or time.time() >= execution.deadline):
                raise Refused("TARGET_CHANGED")

        journal.persist(self.db, record, "SENDING")
        gate = WriteGate(execution.current, guard)
        try:
            execution.current.authorize(scope, execution.deadline)
            for c, item in zip(changes, record["fields"], strict=True):
                gate()
                item["state"] = "ATTEMPTED"
                journal.persist(self.db, record, "SENDING")
                gate()
                self.windows.write(s, c["key"], c["after"])
                expected[c["key"]] = c["after"]
                live = observe()
                item["state"] = "MATCH" if live.values[c["key"]] == c["after"] else "DIFFERENT"
                journal.persist(self.db, record, "SENDING")
                if live.values != expected:
                    raise Refused("TARGET_CHANGED")
            guard()
        except Exception:
            # Never repeat, clear, click, or restore a possibly issued edit.
            try:
                seen = observe().values
            except Exception:
                seen = None
            for c, item in zip(changes, record["fields"], strict=True):
                if item["state"] == "NOT_STARTED":
                    if seen is not None and seen[c["key"]] != s.values[c["key"]]:
                        item["state"] = "DIFFERENT"
                elif seen is None:
                    if item["state"] == "ATTEMPTED":
                        item["state"] = "UNKNOWN"
                else:
                    item["state"] = "MATCH" if seen[c["key"]] == c["after"] else "DIFFERENT"
            if not gate.started:
                operation_store.close_unsent(self.db, key, execution.action_id,
                                             {**record, "status": "NOT_SENT"})
                raise Refused("TARGET_CHANGED")
            status = "INPUT_UNVERIFIED"
        else:
            status = "HANDOFF"
        # An edit is not a submitted order. Only seal the observed action.
        facts = evidence(execution.run_id, s.profile_id, "UNVERIFIED", app_type="desktop",
                         reason=status, refs={"mode":"FILL_ONLY", "binding":record["version"],
                                              "plan":scope["plan_version"],
                                              "observations":intent.digest(record["trace"])})
        facts["action_id"] = execution.action_id
        bundle = AuditLedger(self.directory / "audit_ledger.json").seal(AuditBundle(
            run_id=execution.run_id, idempotency_key="DSK-"+execution.run_id,
            tool_name="desktop.auto."+s.profile_id, tier_used="Win32_FillOnly",
            twin_verified=False, evidence_v2=facts, reconciliation_rate=None, outcome="UNVERIFIED"))
        record["audit_sha256"] = bundle.bundle_sha256
        journal.persist(self.db, record, status)
        if not bundle.bundle_sha256:
            raise Refused("STORE_UNAVAILABLE")
        return journal.view(record)

    def history(self):
        return {"items": [journal.view(item) for item in journal.records(self.db)]}

    def check(self, action_id):
        rows = journal.records(self.db, action_id)
        if len(rows) != 1:
            raise Refused("RECHECK_REQUIRED")
        record, = rows
        if record["status"] in journal.CLOSED:
            return journal.view(record)
        info = record["public"]
        sheet = self.windows.observe(info["profile_id"], record["pattern"])
        if (sheet.reasons or sheet.fingerprint != record["fingerprint"]
                or sheet.instance != record["instance"] or sheet.title != info["window_title"]):
            raise Refused("TARGET_CHANGED")
        # Only a new, unique and complete row in the independently read journal
        # of this target may close a handoff. Missing or partial proof stays frozen.
        rows = [(state, values) for state, values in sheet.evidence
                if values[sheet.document_key] == info["business_id"]]
        if (len(rows) == 1 and sheet.evidence[-1] == rows[0]
                and intent.digest(sheet.evidence[:-1]) == record["original_evidence"]
                and intent.digest(rows[0][1]) == record["expected"]):
            result = rows[0][0]
            if (result == "SAVED" or (result == "DISCARDED" and not any(sheet.values.values()))):
                sealed = self._audit_gate().list_bundles()
                if not any((b.evidence_v2 or {}).get("action_id") == action_id and
                           b.run_id == record["run_id"] and b.bundle_sha256 for b in sealed):
                    raise Refused("RECHECK_REQUIRED")
                record["proof"] = intent.digest([sheet.instance, sheet.evidence])
                journal.persist(self.db, record, "MANUAL_" + result)
        return journal.view(record)
