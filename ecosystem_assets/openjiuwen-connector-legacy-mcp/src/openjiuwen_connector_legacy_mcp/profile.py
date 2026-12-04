"""Declarative target profile contract and MCP InputSchema generator (zero hardcoded app logic)."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List
from pydantic import BaseModel, Field


class LegacySystemProfile(BaseModel):
    """Generic profile describing any API-less web system form, selectors, and idempotency mapping."""

    profile_id: str
    display_name: str
    base_url: str = ""
    login_path: str = ""
    entry_path: str
    write_endpoint_paths: List[str] = Field(default_factory=list)
    list_path: str
    form_selector: str = "form"
    submit_button_selector: str = "button[type='submit'], input[type='submit']"
    void_button_selector: str = ""
    field_selectors: Dict[str, str] = Field(default_factory=dict)
    idempotency_field_aliases: List[str] = Field(default_factory=lambda: ["idempotency_key"])
    entity_field_aliases: List[str] = Field(default_factory=lambda: ["entity_name"])
    amount_field_aliases: List[str] = Field(default_factory=lambda: ["amount"])
    secondary_field_aliases: List[str] = Field(default_factory=lambda: ["reference_code"])
    list_table_id: str = "records-table"
    list_columns: List[str] = Field(default_factory=lambda: ["IdempotencyKey", "Entity", "Amount", "Ref", "Status"])


def load_profile(path: Path | str) -> LegacySystemProfile:
    p = Path(path)
    return LegacySystemProfile.model_validate_json(p.read_text(encoding="utf-8"))


def generate_mcp_tool_schema(profile: LegacySystemProfile) -> Dict[str, Any]:
    prefix = profile.profile_id.replace("-", "_")
    tool_name = f"{prefix}.submit_entry"
    idem_field = profile.idempotency_field_aliases[0] if profile.idempotency_field_aliases else "idempotency_key"
    entity_field = profile.entity_field_aliases[0] if profile.entity_field_aliases else "entity_name"
    amount_field = profile.amount_field_aliases[0] if profile.amount_field_aliases else "amount"
    sec_field = profile.secondary_field_aliases[0] if profile.secondary_field_aliases else "reference_code"
    return {
        "tool_name": tool_name,
        "profile_id": profile.profile_id,
        "description": f"Idempotent virtual MCP tool for '{profile.display_name}' ({profile.entry_path})",
        "compensation_tool": f"{prefix}.void_entry" if profile.void_button_selector else "",
        "idempotency_key_field": "idempotency_key",
        "inputSchema": {
            "type": "object",
            "required": ["idempotency_key", "entity_name", "amount"],
            "properties": {
                "idempotency_key": {"type": "string", "description": f"DOM field alias '{idem_field}'"},
                "entity_name": {"type": "string", "description": f"DOM field alias '{entity_field}'"},
                "amount": {"type": "number", "description": f"DOM field alias '{amount_field}'"},
                "reference_code": {"type": "string", "description": f"DOM field alias '{sec_field}'"},
            },
            "additionalProperties": True,
        },
        "target_url": f"{profile.base_url.rstrip('/')}{profile.entry_path}" if profile.base_url else profile.entry_path,
    }
