"""Step 5：DOM / HAR / 日志自动脱敏中间件与零泄露强断言。"""
from __future__ import annotations

import re
from typing import Dict, Iterable, List

from bs4 import BeautifulSoup

from packages.openjiuwen_legacy_mcp.errors import SecretLeakError

SENSITIVE_HEADER_KEYS = {"authorization", "cookie", "set-cookie", "x-api-key", "x-auth-token"}
PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")
ID_CARD_RE = re.compile(r"(?<!\d)(\d{6})\d{8}(\d{3}[\dXx])(?!\d)")
BANK_CARD_RE = re.compile(r"(?<!\d)(\d{4})\d{8,12}(\d{4})(?!\d)")
API_KEY_RE = re.compile(r"(sk-[A-Za-z0-9]{12,})")


def sanitize_text(text: str, registered_secrets: Iterable[str] = ()) -> str:
    out = text
    for sec in registered_secrets:
        if sec and len(sec) >= 4:
            out = out.replace(sec, "***SECRET_REDACTED***")
    out = API_KEY_RE.sub("sk-***REDACTED***", out)
    out = ID_CARD_RE.sub(r"\1********\2", out)
    out = BANK_CARD_RE.sub(r"\1********\2", out)
    out = PHONE_RE.sub(r"\1****\2", out)
    return out


def sanitize_html(html: str, registered_secrets: Iterable[str] = ()) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for inp in soup.find_all("input"):
        input_type = str(inp.get("type") or "").lower()
        name = str(inp.get("name") or "").lower()
        if input_type == "password" or "secret" in name or "token" in name:
            if inp.has_attr("value"):
                inp["value"] = "***REDACTED***"
    return sanitize_text(str(soup), registered_secrets=registered_secrets)


def sanitize_headers(headers: Dict[str, str], registered_secrets: Iterable[str] = ()) -> Dict[str, str]:
    clean: Dict[str, str] = {}
    for k, v in headers.items():
        if k.lower() in SENSITIVE_HEADER_KEYS:
            clean[k] = "***HEADER_REDACTED***"
        else:
            clean[k] = sanitize_text(str(v), registered_secrets=registered_secrets)
    return clean


def verify_no_secret_leak(text: str, registered_secrets: Iterable[str]) -> bool:
    leaked: List[str] = [s for s in registered_secrets if s and s in text]
    if leaked:
        raise SecretLeakError(f"Blocked secret leak ({len(leaked)} secret(s) detected in outbound payload)")
    return True
