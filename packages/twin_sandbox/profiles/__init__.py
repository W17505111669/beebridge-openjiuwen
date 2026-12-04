"""目标业务系统 Profile 注册与加载器（解耦单一 Dolibarr 表单硬编码 + 运行时热注册）。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from packages.openjiuwen_legacy_mcp.schemas import TargetSystemProfile

_PROFILES_DIR = Path(__file__).resolve().parent
_CACHE: Dict[str, TargetSystemProfile] = {}
_PREFERRED_ORDER = ("dolibarr-erp-sync", "legacy-expense-portal", "internal-expense-ticket")


def load_target_profile(profile_id: str = "dolibarr-erp-sync") -> TargetSystemProfile:
    if profile_id in _CACHE:
        return _CACHE[profile_id]
    fname = profile_id.replace("-", "_") + ".json"
    path = _PROFILES_DIR / fname
    if not path.exists():
        raise FileNotFoundError(f"TargetSystemProfile not found for {profile_id!r} at {path}")
    prof = TargetSystemProfile.model_validate_json(path.read_text(encoding="utf-8"))
    _CACHE[profile_id] = prof
    return prof


def list_target_profiles(extra_dir: Optional[Path] = None) -> List[TargetSystemProfile]:
    """扫描内置及运行时目录中的所有声明式老系统 Profile 并按优先级排序返回。"""
    search_dirs = [_PROFILES_DIR]
    if extra_dir is not None and extra_dir.exists():
        search_dirs.append(extra_dir)
    for directory in search_dirs:
        for path in sorted(directory.glob("*.json")):
            try:
                prof = TargetSystemProfile.model_validate_json(path.read_text(encoding="utf-8"))
                _CACHE.setdefault(prof.profile_id, prof)
            except Exception:
                continue

    def _sort_key(p: TargetSystemProfile) -> tuple[int, str]:
        idx = _PREFERRED_ORDER.index(p.profile_id) if p.profile_id in _PREFERRED_ORDER else 99
        return (idx, p.profile_id)

    return sorted(_CACHE.values(), key=_sort_key)


def register_target_profile(
    profile: TargetSystemProfile | Dict[str, Any],
    *,
    persist_dir: Optional[Path] = None,
) -> TargetSystemProfile:
    """校验并热注册新的老系统 TargetSystemProfile（支持运行期持久化至指定目录）。"""
    prof = (
        profile
        if isinstance(profile, TargetSystemProfile)
        else TargetSystemProfile.model_validate(profile)
    )
    _CACHE[prof.profile_id] = prof
    if persist_dir is not None:
        persist_dir.mkdir(parents=True, exist_ok=True)
        fname = prof.profile_id.replace("-", "_") + ".json"
        (persist_dir / fname).write_text(prof.model_dump_json(indent=2), encoding="utf-8")
    return prof


def generate_mcp_tool_schema(profile: TargetSystemProfile) -> Dict[str, Any]:
    """根据声明式 TargetSystemProfile 生成标准 FastMCP Tool InputSchema 契约。"""
    prefix = profile.profile_id.replace("-", "_")
    tool_name = f"{prefix}.submit_entry"
    idem_alias = profile.idempotency_field_aliases[0] if profile.idempotency_field_aliases else "idempotency_key"
    entity_alias = profile.entity_field_aliases[0] if profile.entity_field_aliases else "vendor"
    amount_alias = profile.amount_field_aliases[0] if profile.amount_field_aliases else "amount"
    sec_alias = profile.secondary_field_aliases[0] if profile.secondary_field_aliases else "tax_id"
    return {
        "tool_name": tool_name,
        "skill_id": profile.profile_id,
        "description": f"Zero-trial MCP tool virtualized from TargetSystemProfile '{profile.display_name}' ({profile.entry_path})",
        "target_url": f"{profile.base_url.rstrip('/')}{profile.entry_path}" if profile.base_url else profile.entry_path,
        "compensation_tool": f"{prefix}.void_entry" if profile.void_button_selector else "",
        "inputSchema": {
            "type": "object",
            "required": ["idempotency_key", "vendor", "amount", "tax_id"],
            "properties": {
                "idempotency_key": {"type": "string", "description": f"Maps to DOM field '{idem_alias}'"},
                "vendor": {"type": "string", "description": f"Maps to DOM field '{entity_alias}'"},
                "amount": {"type": "number", "description": f"Maps to DOM field '{amount_alias}'"},
                "tax_id": {"type": "string", "description": f"Maps to DOM field '{sec_alias}'"},
            },
            "additionalProperties": False,
        },
        "shadow_twin_write_paths": list(profile.write_endpoint_paths or [profile.entry_path]),
    }
