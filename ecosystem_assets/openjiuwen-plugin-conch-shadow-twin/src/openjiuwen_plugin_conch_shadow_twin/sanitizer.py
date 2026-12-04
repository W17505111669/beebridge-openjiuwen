"""Snapshot sanitization & secret leak prevention (zero plaintext credentials/tokens in Twin snapshots)."""
from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, Iterable, List
from pydantic import BaseModel, Field

_SENSITIVE_PATTERNS = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{8,}", re.IGNORECASE),
    re.compile(r"sk-[A-Za-z0-9]{12,}"),
    re.compile(r"(password[\"'\s:=]+)[^\"'\s<&>]{3,}", re.IGNORECASE),
    re.compile(r"\b1[3-9]\d{9}\b"),
]


class SecretLeakError(RuntimeError):
    """Raised if a registered secret plaintext survives sanitization."""


class ShadowSnapshot(BaseModel):
    snapshot_id: str
    target_url: str
    entry_path: str = "/submit.html"
    sanitized_html: str
    viewport: Dict[str, int] = Field(default_factory=lambda: {"width": 1280, "height": 800})
    content_sha256: str = ""


def sanitize_text(raw: str, registered_secrets: Iterable[str] = ()) -> str:
    out = str(raw or "")
    for sec in registered_secrets:
        if sec:
            out = out.replace(sec, "***REDACTED***")
    for pat in _SENSITIVE_PATTERNS:
        if pat.groups >= 1:
            out = pat.sub(r"\g<1>***REDACTED***", out)
        else:
            out = pat.sub("***REDACTED***", out)
    return out


def verify_no_secret_leak(serialized: str, registered_secrets: Iterable[str] = ()) -> None:
    for sec in registered_secrets:
        if sec and sec in serialized:
            raise SecretLeakError("Registered secret plaintext detected in shadow twin snapshot")


def capture_sanitized_snapshot(
    snapshot_id: str,
    target_url: str,
    raw_html: str,
    *,
    entry_path: str = "/submit.html",
    registered_secrets: Iterable[str] = (),
) -> ShadowSnapshot:
    secrets = list(registered_secrets)
    clean_html = sanitize_text(raw_html, registered_secrets=secrets)
    verify_no_secret_leak(clean_html, secrets)
    digest = hashlib.sha256(clean_html.encode("utf-8")).hexdigest()
    return ShadowSnapshot(
        snapshot_id=snapshot_id,
        target_url=target_url,
        entry_path=entry_path,
        sanitized_html=clean_html,
        content_sha256=digest,
    )
