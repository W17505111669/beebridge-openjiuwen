"""Opaque secret-handle vault hook ensuring LLM prompts/traces never receive plaintext credentials."""
from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from typing import Callable, Dict, List


@dataclass(frozen=True)
class SecretHandle:
    alias: str
    placeholder: str
    hmac_digest: str


class InMemoryCredentialVaultHook:
    """Zero-plaintext credential injector; resolves opaque handles only inside executor sinks."""

    def __init__(self, master_key: str) -> None:
        self._key = master_key.encode("utf-8")
        self._secrets: Dict[str, str] = {}

    def put_secret(self, alias: str, plaintext: str) -> SecretHandle:
        sig = hmac.new(self._key, plaintext.encode("utf-8"), hashlib.sha256).hexdigest()[:12]
        placeholder = f"__SECRET_REF_{alias.upper()}_{sig}__"
        self._secrets[placeholder] = plaintext
        return SecretHandle(alias=alias, placeholder=placeholder, hmac_digest=sig)

    def resolve(self, handle: SecretHandle) -> str:
        if handle.placeholder not in self._secrets:
            raise KeyError(f"Unknown secret handle: {handle.placeholder}")
        return self._secrets[handle.placeholder]

    def registered_plaintexts(self) -> List[str]:
        return list(self._secrets.values())

    def scrub_text(self, text: str) -> str:
        out = text
        for sec in self._secrets.values():
            if sec:
                out = out.replace(sec, "***REDACTED***")
        return out

    async def inject_into_sink(self, handle: SecretHandle, setter: Callable[[str], object]) -> None:
        secret = self.resolve(handle)
        res = setter(secret)
        if hasattr(res, "__await__"):
            await res
