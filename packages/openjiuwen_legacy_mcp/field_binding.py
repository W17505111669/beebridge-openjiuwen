"""Versioned desktop field aliases. A saved name never adds a write capability."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from . import desktop_tabs, intent
from .desktop_fields import normalized


class Refused(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass
class Sheet:
    profile_id: str
    pattern: str
    title: str
    application: str
    instance: str
    profile_hash: str
    controls: list[dict]
    values: dict[str, str]
    document_key: str
    evidence: list[tuple[str, dict]]
    reasons: list[str]
    handles: dict = field(default_factory=dict, repr=False)

    @property
    def fingerprint(self):
        # Do not store the HWND, PID, current values, or user-specific window title.
        return intent.digest([self.profile_id, self.application, self.profile_hash, self.document_key,
                              sorted(({k: v for k, v in c.items() if k != "box"} for c in self.controls),
                                     key=lambda c: c["key"])])

    @property
    def editable(self):
        return {c["key"] for c in self.controls if c["role"] in ("input", "unknown")}


def sensitive_label(name):
    key = normalized(name)
    return bool(desktop_tabs._risk_field(key) or re.search(
        r"收款|支付|付款|银行|金额|密码|登录|授权|审批|账号|账户|验证码|password|credential|bank|"
        r"payee|approval|payment|secret|account|passcode|token|otp|amount|currency",key))


def validate_names(sheet, mapping):
    if not mapping or set(mapping) != sheet.editable:
        raise Refused("INVALID_BINDING")
    seen = set()
    for name in mapping.values():
        if not isinstance(name, str) or not name.isprintable() or not re.fullmatch(r"[\w .()（）/·-]{1,40}", name):
            raise Refused("INVALID_BINDING")
        key = normalized(name)
        if not key or name != name.strip() or key in seen:
            raise Refused("INVALID_BINDING")
        seen.add(key)


class Bindings:
    """The desktop session lease serializes editors. Only the head is replaced."""
    def __init__(self, directory: Path):
        self.directory = directory / "field_bindings"

    def _folder(self, s):
        return self.directory / intent.digest(s.profile_id.casefold())

    def read(self, s):
        folder = self._folder(s)
        head = folder / "current"
        if not head.exists():
            return "", {}
        version = head.read_text("ascii")
        if not re.fullmatch("[a-f0-9]{64}", version):
            raise Refused("STORE_UNAVAILABLE")
        data = json.loads((folder / (version + ".json")).read_text("utf8"))
        if intent.digest(data) != version:
            raise Refused("STORE_UNAVAILABLE")
        return version, data

    def present(self, s):
        version, stored = self.read(s)
        reasons = list(s.reasons)
        aligned = stored.get("fingerprint") == s.fingerprint
        if not aligned:
            reasons.append("TEMPLATE_CHANGED" if version else "NEED_MAPPING")
        aliases = stored.get("mapping", {})
        if aligned:
            validate_names(s, aliases)
        controls = []
        for c in s.controls:
            key = c["key"]
            alias = aliases.get(key) if aligned else None
            controls.append(dict(c, field=alias or c["label"], required=key in s.editable,
                                 previous_field=aliases.get(key, "")))
        return dict(window_title=s.title, application=s.application, controls=controls, document_key=s.document_key,
                    vision_instance=intent.digest(["visual-instance-v1",s.instance,s.fingerprint]),
                    fingerprint=s.fingerprint, version=version, eligible=not reasons, reasons=reasons)

    def save(self, s, fingerprint, version, mapping):
        if s.fingerprint != fingerprint or self.read(s)[0] != version:
            raise Refused("BINDING_CONFLICT")
        validate_names(s, mapping)
        data = dict(fingerprint=fingerprint, mapping=mapping, parent=version)
        revision = intent.digest(data)
        folder = self._folder(s)
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / (revision + ".json")
        if not target.exists():
            with target.open("x", encoding="utf8") as out:
                json.dump(data, out, ensure_ascii=False, sort_keys=True)
                out.flush()
                os.fsync(out.fileno())
        if json.loads(target.read_text("utf8")) != data:
            raise Refused("STORE_UNAVAILABLE")
        temp = folder / uuid4().hex
        with temp.open("x", encoding="ascii") as out:
            out.write(revision)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, folder / "current")
        return self.present(s)
