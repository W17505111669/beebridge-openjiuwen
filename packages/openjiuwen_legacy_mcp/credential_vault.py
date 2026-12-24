"""Step 5：金融级零明文凭据隔离库（PBKDF2HMAC + Fernet），LLM 永不见明文口令。"""
from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

DEFAULT_SALT = b"beebridge_openjiuwen_vault_v4"


def _derive_fernet_key(master_key: str, salt: bytes = DEFAULT_SALT) -> bytes:
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=100_000)
    return base64.urlsafe_b64encode(kdf.derive(master_key.encode("utf-8")))


@dataclass(frozen=True)
class VaultHandle:
    """暴露给 Agent 与 Prompt 的安全占位句柄，不包含明文。"""

    ref_key: str

    @property
    def placeholder(self) -> str:
        return f"{{{{VAULT:{self.ref_key}}}}}"

    def __repr__(self) -> str:
        return f"VaultHandle(placeholder={self.placeholder!r})"


class CredentialVault:
    def __init__(self, master_key: Optional[str] = None, storage_path: Optional[Path] = None) -> None:
        key = master_key or os.getenv("CREDENTIAL_VAULT_KEY", "beebridge_dev_vault_master_key")
        self._fernet = Fernet(_derive_fernet_key(key))
        self._storage_path = storage_path
        self._store: Dict[str, str] = {}
        if storage_path and storage_path.exists():
            self._store = json.loads(storage_path.read_text(encoding="utf-8"))

    def put_secret(self, ref_key: str, plaintext: str) -> VaultHandle:
        token = self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")
        self._store[ref_key] = token
        if self._storage_path:
            self._storage_path.parent.mkdir(parents=True, exist_ok=True)
            self._storage_path.write_text(json.dumps(self._store, indent=2), encoding="utf-8")
        return VaultHandle(ref_key=ref_key)

    def has_secret(self, ref_key: str) -> bool:
        return ref_key in self._store

    def get_handle(self, ref_key: str) -> Optional[VaultHandle]:
        if ref_key in self._store:
            return VaultHandle(ref_key=ref_key)
        return None

    def delete_secret(self, ref_key: str) -> bool:
        if ref_key not in self._store:
            return False
        del self._store[ref_key]
        if self._storage_path:
            self._storage_path.parent.mkdir(parents=True, exist_ok=True)
            self._storage_path.write_text(json.dumps(self._store, indent=2), encoding="utf-8")
        return True

    def _decrypt_internal(self, handle: VaultHandle) -> str:
        if handle.ref_key not in self._store:
            raise KeyError(f"Secret ref not found: {handle.ref_key}")
        return self._fernet.decrypt(self._store[handle.ref_key].encode("ascii")).decode("utf-8")

    def registered_plaintexts(self) -> List[str]:
        return [self._fernet.decrypt(tok.encode("ascii")).decode("utf-8") for tok in self._store.values()]

    async def safe_fill_secret(self, target: Any, selector: str, handle: VaultHandle) -> Dict[str, str]:
        """在最底层执行瞬间解密代填，且日志仅返回脱敏占位符。"""
        secret_value = self._decrypt_internal(handle)
        if hasattr(target, "fill"):
            res = target.fill(selector, secret_value)
            if hasattr(res, "__await__"):
                await res
        elif isinstance(target, dict):
            target[selector] = secret_value
        return {"selector": selector, "filled_ref": handle.placeholder, "logged_value": "***REDACTED***"}
