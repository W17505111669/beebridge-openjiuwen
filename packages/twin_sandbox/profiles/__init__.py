"""目标业务系统 Profile 注册与加载器（解耦单一 Dolibarr 表单硬编码 + 运行时热注册）。"""
from __future__ import annotations

import logging
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, List, Optional

from packages.openjiuwen_legacy_mcp.intent import canonical_profile
from packages.openjiuwen_legacy_mcp.schemas import DesktopAppProfile, TargetSystemProfile
from packages.openjiuwen_legacy_mcp.storage_utils import atomic_write_text

logger = logging.getLogger(__name__)

_PROFILES_DIR = Path(__file__).resolve().parent
_DESKTOP_PROFILES_DIR = _PROFILES_DIR / "desktop"
_CACHE: Dict[str, TargetSystemProfile] = {}
_DESKTOP_CACHE: Dict[str, DesktopAppProfile] = {}
_PREFERRED_ORDER = ("dolibarr-erp-sync", "legacy-expense-portal", "internal-expense-ticket")
BUILTIN_WEB_PROFILE_IDS = frozenset(_PREFERRED_ORDER)
_BUILTIN_DESKTOP_PROFILE_IDS = {"legacy-desktop-engineering", "systemview-5-0"}


def load_target_profile(profile_id: str = "dolibarr-erp-sync") -> TargetSystemProfile:
    profile_id = canonical_profile(profile_id)
    if profile_id in _CACHE:
        return _CACHE[profile_id]
    if profile_id not in BUILTIN_WEB_PROFILE_IDS:
        raise FileNotFoundError(f"No registered Web profile {profile_id!r}")
    fname = profile_id.replace("-", "_") + ".json"
    path = _PROFILES_DIR / fname
    if not path.exists():
        raise FileNotFoundError(f"TargetSystemProfile not found for {profile_id!r} at {path}")
    prof = TargetSystemProfile.model_validate_json(path.read_text(encoding="utf-8"))
    if prof.profile_id != profile_id:
        raise ValueError("Unexpected built-in Web profile identity")
    if prof.profile_id in BUILTIN_WEB_PROFILE_IDS:
        prof = prof.model_copy(update={"is_builtin_demo": True})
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
                if directory == _PROFILES_DIR and prof.profile_id in BUILTIN_WEB_PROFILE_IDS:
                    prof = prof.model_copy(update={"is_builtin_demo": True})
                if directory != _PROFILES_DIR:
                    if canonical_profile(prof.profile_id) in BUILTIN_WEB_PROFILE_IDS:
                        continue
                    _CACHE[prof.profile_id] = prof
                else:
                    _CACHE.setdefault(prof.profile_id, prof)
            except Exception as exc:
                logger.debug("Skipping invalid Web profile %s: %s", path, exc)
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
    if canonical_profile(prof.profile_id) in BUILTIN_WEB_PROFILE_IDS:
        raise ValueError("Built-in Web profile names are reserved")
    if persist_dir is not None:
        persist_dir.mkdir(parents=True, exist_ok=True)
        fname = prof.profile_id.replace("-", "_") + ".json"
        (persist_dir / fname).write_text(prof.model_dump_json(indent=2), encoding="utf-8")
    _CACHE[prof.profile_id] = prof
    return prof


def delete_target_profile(profile_id: str, *, persist_dir: Path) -> bool:
    """删除运行期持久化的自定义 Web Profile（保护内置示范 Profile 不可删）。"""
    if profile_id in BUILTIN_WEB_PROFILE_IDS:
        raise ValueError(f"Built-in profile {profile_id!r} cannot be deleted")
    removed = False
    for fname in (profile_id.replace("-", "_") + ".json", f"{profile_id}.json"):
        path = persist_dir / fname
        if path.exists():
            path.unlink()
            removed = True
    if profile_id in _CACHE:
        del _CACHE[profile_id]
        removed = True
    return removed


def generate_mcp_tool_schema(profile: TargetSystemProfile) -> Dict[str, Any]:
    """根据声明式 TargetSystemProfile 生成标准 FastMCP Tool InputSchema 契约。"""
    prefix = profile.profile_id.replace("-", "_")
    tool_name = f"{prefix}.submit_entry"
    if profile.custom_fields:
        properties: Dict[str, Any] = {
            "idempotency_key": {"type": "string", "minLength": 1, "description": "Business ID for deduplication"},
        }
        required_keys = {"idempotency_key"}
        for field in profile.custom_fields:
            json_type = (
                "number"
                if field.field_type == "number"
                else ("boolean" if field.field_type == "checkbox" else "string")
            )
            properties[field.key] = {
                "type": json_type,
                "description": f"{field.label or field.key} ({field.selector})",
            }
            if field.multiple and field.field_type in {"file", "select"}:
                properties[field.key].update(type="array", items={"type": "string"})
            if field.required or field.key == profile.amount_field_key:
                required_keys.add(field.key)
        return {
            "tool_name": tool_name,
            "skill_id": profile.profile_id,
            "description": f"Zero-trial MCP tool virtualized from TargetSystemProfile '{profile.display_name}' ({profile.entry_path})",
            "target_url": f"{profile.base_url.rstrip('/')}{profile.entry_path}" if profile.base_url else profile.entry_path,
            "compensation_tool": f"{prefix}.void_entry" if profile.void_button_selector else "",
            "inputSchema": {
                "type": "object",
                "required": sorted(required_keys),
                "properties": properties,
                "additionalProperties": False,
            },
            "shadow_twin_write_paths": list(profile.write_endpoint_paths or [profile.entry_path]),
        }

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


def generate_desktop_mcp_tool_schema(profile: DesktopAppProfile) -> Dict[str, Any]:
    """根据 DesktopAppProfile 生成桌面应用 FastMCP 工具契约摘要。"""
    prefix = profile.profile_id.replace("-", "_")
    props: Dict[str, Any] = {
        "goal": {"type": "string", "description": "Natural language desktop task goal (CN/EN)"},
    }
    for ctrl in profile.controls:
        if ctrl.action == "set_text":
            props[ctrl.field_key] = {
                "type": "string",
                "description": f"Desktop control '{ctrl.control_name or ctrl.field_key}' ({ctrl.class_name})",
            }
    return {
        "tool_name": f"desktop.{prefix}.auto_run",
        "skill_id": profile.profile_id,
        "description": f"Windows Desktop MCP tool for '{profile.display_name}' ({profile.window_title_regex})",
        "window_title_regex": profile.window_title_regex,
        "controls_count": len(profile.controls),
        "menus_count": len(profile.menu_commands),
        "inputSchema": {
            "type": "object",
            "properties": props,
            "additionalProperties": True,
        },
    }


def load_desktop_profile(
    profile_id: str = "legacy-desktop-engineering",
    *,
    extra_dir: Optional[Path] = None,
) -> DesktopAppProfile:
    """加载内置或运行时 Windows 桌面应用声明式 Profile（位于 profiles/desktop/）。"""
    validate_desktop_profile_id(profile_id)
    if profile_id in _DESKTOP_CACHE:
        return _DESKTOP_CACHE[profile_id]
    search_dirs = [_DESKTOP_PROFILES_DIR]
    if extra_dir is not None and extra_dir.exists():
        search_dirs.insert(0, extra_dir)
    for directory in search_dirs:
        if not directory.exists():
            continue
        for fname in (profile_id.replace("-", "_") + ".json", f"{profile_id}.json"):
            path = directory / fname
            if path.exists():
                prof = DesktopAppProfile.model_validate_json(path.read_text(encoding="utf-8"))
                validate_desktop_profile_id(prof.profile_id)
                _DESKTOP_CACHE[prof.profile_id] = prof
                return prof
        for cand in sorted(directory.glob("*.json")):
            prof = DesktopAppProfile.model_validate_json(cand.read_text(encoding="utf-8"))
            if prof.profile_id == profile_id:
                validate_desktop_profile_id(prof.profile_id)
                _DESKTOP_CACHE[prof.profile_id] = prof
                return prof
    raise FileNotFoundError(f"DesktopAppProfile not found for {profile_id!r}")


def list_desktop_profiles(extra_dir: Optional[Path] = None) -> List[DesktopAppProfile]:
    """列出全部内置及运行时持久化的 Windows 桌面老软件 Profile。"""
    merged: Dict[str, DesktopAppProfile] = {}
    search_dirs = [_DESKTOP_PROFILES_DIR]
    if extra_dir is not None and extra_dir.exists():
        search_dirs.append(extra_dir)
    for directory in search_dirs:
        if not directory.exists():
            continue
        for path in sorted(directory.glob("*.json")):
            try:
                prof = DesktopAppProfile.model_validate_json(path.read_text(encoding="utf-8"))
                validate_desktop_profile_id(prof.profile_id)
                merged[prof.profile_id] = prof
                _DESKTOP_CACHE[prof.profile_id] = prof
            except Exception as exc:
                logger.debug("Skipping invalid Desktop profile %s: %s", path, exc)
                continue
    return sorted(merged.values(), key=lambda p: p.profile_id)


def validate_desktop_profile_id(value: str) -> None:
    """Accept one portable Windows filename stem, including existing Unicode names."""
    if (not isinstance(value, str) or not value or len(value) > 200 or value != value.strip()
            or value.startswith(".") or value.endswith(".") or not value.isprintable()
            or any(c in '<>:"/\\|?*' for c in value) or PureWindowsPath(value + ".json").is_reserved()):
        raise ValueError("Invalid desktop profile ID")


def register_desktop_profile(
    profile: DesktopAppProfile | Dict[str, Any],
    *,
    persist_dir: Optional[Path] = None,
) -> DesktopAppProfile:
    """校验并热注册新的 Windows 桌面应用 DesktopAppProfile。"""
    prof = (
        profile
        if isinstance(profile, DesktopAppProfile)
        else DesktopAppProfile.model_validate(profile)
    )
    validate_desktop_profile_id(prof.profile_id)
    if persist_dir is not None:
        directory = persist_dir.absolute()
        dest = directory / (prof.profile_id.replace("-", "_") + ".json")
        if directory.resolve() != directory or dest.resolve() != dest:
            raise ValueError("Invalid desktop profile destination")
        atomic_write_text(dest, prof.model_dump_json(indent=2))
    _DESKTOP_CACHE[prof.profile_id] = prof
    return prof


def delete_desktop_profile(profile_id: str, *, persist_dir: Path) -> bool:
    """删除运行期持久化的自定义桌面 Profile（保护内置模板不可删）。"""
    validate_desktop_profile_id(profile_id)
    if profile_id in _BUILTIN_DESKTOP_PROFILE_IDS:
        raise ValueError(f"Built-in desktop profile {profile_id!r} cannot be deleted")
    removed = False
    for fname in (profile_id.replace("-", "_") + ".json", f"{profile_id}.json"):
        path = persist_dir / fname
        if path.exists():
            path.unlink()
            removed = True
    if profile_id in _DESKTOP_CACHE:
        del _DESKTOP_CACHE[profile_id]
        removed = True
    return removed
