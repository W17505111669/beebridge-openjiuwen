"""多模态 VLM 增强发现模块：利用视觉语言模型优化 Web/桌面 Profile 命名、去噪与任务建议。"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple
from urllib.parse import urlparse

import httpx

from packages.openjiuwen_legacy_mcp.config import is_local_only
from packages.openjiuwen_legacy_mcp.sanitizer import sanitize_text
from packages.openjiuwen_legacy_mcp.schemas import DesktopAppProfile, TargetSystemProfile
from packages.openjiuwen_legacy_mcp.user_settings import load_user_settings, read_vault_secret_text

logger = logging.getLogger(__name__)

_PLACEHOLDER_KEYS: frozenset[str] = frozenset(
    {
        "",
        "your_api_key_here",
        "your_vlm_api_key_here",
        "changeme",
        "change-me",
        "placeholder",
        "sk-placeholder",
        "none",
        "null",
    }
)

_ALLOWED_DESKTOP_TYPES: frozenset[str] = frozenset(
    {"Edit", "Button", "CheckBox", "RadioButton", "ComboBox"}
)

_INPUT_DESKTOP_TYPES: frozenset[str] = frozenset({"Edit", "ComboBox"})

_LOCAL_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


def _is_real_api_key(key: str) -> bool:
    clean = (key or "").strip()
    low = clean.lower()
    return low not in _PLACEHOLDER_KEYS and not low.startswith("your_")


def _is_local_endpoint(base_url: str) -> bool:
    try:
        host = (urlparse(base_url).hostname or "").strip().lower()
    except ValueError as exc:
        logger.debug("Failed to parse VLM base_url %r: %s", base_url, exc)
        return False
    return host in _LOCAL_HOSTS


def _safe_read_vault_key(vault: Optional[Any], ref_key: str) -> str:
    if vault is None:
        return ""
    try:
        val = read_vault_secret_text(vault, ref_key)
        return val.strip() if _is_real_api_key(val) else ""
    except Exception as exc:
        logger.debug("Unable to read vault key %r for VLM discovery: %s", ref_key, exc)
        return ""


def _strip_data_uri_prefix(b64: str) -> str:
    raw = (b64 or "").strip()
    if raw.startswith("data:") and "," in raw:
        return raw.split(",", 1)[1].strip()
    return raw


def _fix_trailing_commas(text: str) -> str:
    return re.sub(r",\s*([}\]])", r"\1", text)


def _escape_inner_quotes(text: str) -> str:
    """Best-effort repair for unescaped ASCII double quotes inside JSON string values."""
    out: List[str] = []
    in_str = False
    escaped = False
    n = len(text)
    for idx, ch in enumerate(text):
        if not in_str:
            out.append(ch)
            if ch == '"':
                in_str = True
            continue
        if escaped:
            out.append(ch)
            escaped = False
            continue
        if ch == "\\":
            out.append(ch)
            escaped = True
            continue
        if ch == '"':
            j = idx + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            next_ch = text[j] if j < n else ""
            if next_ch in {"", ":", ",", "}", "]"}:
                out.append(ch)
                in_str = False
            else:
                out.append('\\"')
            continue
        out.append(ch)
    return "".join(out)


def _close_open_json(s: str) -> str:
    """Append missing closing quote/brackets to a JSON prefix without discarding complete keys."""
    stack: List[str] = []
    in_str = False
    escaped = False
    for ch in s:
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack and stack[-1] == ch:
            stack.pop()
    out = s + ('"' if in_str else "")
    out = out.rstrip().rstrip(",")
    return _fix_trailing_commas(out + "".join(reversed(stack)))


def _repair_truncated_json(text: str) -> str:
    """Close unterminated strings, trim incomplete tail element, and balance open brackets/braces."""
    s = text.strip()
    if not s:
        return s

    # Walk to collect safe prefix boundaries (end of array object element, or comma at top/array level)
    stack: List[str] = []
    in_str = False
    escaped = False
    last_item_end = -1
    for idx, ch in enumerate(s):
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if stack and stack[-1] == ch:
                stack.pop()
            if ch == "}" and len(stack) == 2 and stack[-1] == "]":
                last_item_end = idx
            elif ch == "]" and len(stack) == 1:
                last_item_end = idx
        elif ch == "," and (len(stack) == 1 or (len(stack) == 2 and stack[-1] == "]")):
            last_item_end = idx - 1

    # Prefer simple closure first when the tail already ends cleanly (no partial key/value)
    if not in_str:
        simple = _close_open_json(s)
        try:
            if isinstance(json.loads(simple, strict=False), dict):
                return simple
        except json.JSONDecodeError as exc:
            logger.debug("Simple JSON closure did not parse; falling back to tail trim: %s", exc)

    if last_item_end > 0:
        return _close_open_json(s[: last_item_end + 1].rstrip().rstrip(","))
    return _close_open_json(s)


def _parse_json_object(raw_text: str) -> Dict[str, Any]:
    """Parse a JSON object robustly (handles markdown fences, trailing commas, inner quotes, and truncation)."""
    cleaned = (raw_text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)(?:```|$)", cleaned, re.DOTALL | re.IGNORECASE)
    if fence and "{" in fence.group(1):
        cleaned = fence.group(1).strip()

    first_brace = cleaned.find("{")
    if first_brace < 0:
        raise ValueError(f"VLM response contains no JSON object (len={len(raw_text or '')})")
    full_tail = cleaned[first_brace:]
    last_brace = cleaned.rfind("}")
    candidate = cleaned[first_brace : last_brace + 1] if last_brace > first_brace else full_tail

    attempts: List[str] = [
        candidate,
        _fix_trailing_commas(candidate),
        _fix_trailing_commas(_escape_inner_quotes(candidate)),
        _repair_truncated_json(full_tail),
        _repair_truncated_json(_escape_inner_quotes(full_tail)),
        _repair_truncated_json(candidate),
        _repair_truncated_json(_escape_inner_quotes(candidate)),
    ]
    seen: set[str] = set()
    last_err: Optional[Exception] = None
    for attempt in attempts:
        if not attempt or attempt in seen:
            continue
        seen.add(attempt)
        try:
            parsed = json.loads(attempt, strict=False)
            if isinstance(parsed, dict):
                return parsed
            last_err = ValueError("VLM response JSON is not an object")
        except json.JSONDecodeError as exc:
            last_err = exc
            continue
    raise ValueError(f"VLM JSON parse failed (len={len(raw_text or '')}): {last_err}")


_extract_json_dict = _parse_json_object


def _sanitize_snake_key(raw_key: str, fallback: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "_", (raw_key or "").strip().lower()).strip("_")
    if not clean:
        return fallback
    if clean[0].isdigit():
        clean = f"f_{clean}"
    return clean[:48]


def _deduplicate_key(base_key: str, used: set[str]) -> str:
    key = base_key
    suffix = 2
    while key in used:
        key = f"{base_key}_{suffix}"
        suffix += 1
    used.add(key)
    return key


def _clean_suggestions(raw_suggestions: Any, *, limit: int = 5) -> List[str]:
    if not isinstance(raw_suggestions, list):
        return []
    out: List[str] = []
    seen: set[str] = set()
    for item in raw_suggestions:
        txt = sanitize_text(str(item or "").strip())[:120]
        if txt and txt.lower() not in seen:
            seen.add(txt.lower())
            out.append(txt)
            if len(out) >= limit:
                break
    return out


def _heuristic_desktop_suggestions(profile: DesktopAppProfile, *, limit: int = 4) -> List[str]:
    suggestions: List[str] = []
    seen: set[str] = set()
    for ctrl in profile.controls:
        label = (ctrl.control_name or ctrl.field_key).strip()
        if ctrl.control_type in {"Button", "CheckBox", "RadioButton"} and label:
            text = f"点击「{label}」"
            if text not in seen:
                seen.add(text)
                suggestions.append(text)
                if len(suggestions) >= limit:
                    return suggestions
    for path in profile.menu_commands:
        clean = path.strip()
        if clean and not clean.endswith(("> -", ">-", "> _", ">_")):
            text = f"执行菜单：{clean}"
            if text not in seen:
                seen.add(text)
                suggestions.append(text)
                if len(suggestions) >= limit:
                    return suggestions
    return suggestions


def _heuristic_web_suggestions(profile: TargetSystemProfile, *, limit: int = 4) -> List[str]:
    labels = [
        (f.label or f.key).strip()
        for f in profile.custom_fields[:4]
        if (f.label or f.key).strip()
    ]
    if not labels:
        return []
    return [f"自动填写 {', '.join(labels[:3])} 并核验回读"][:limit]


def resolve_active_vlm_config(
    runtime_dir: Optional[Path] = None,
    vault: Optional[Any] = None,
) -> Dict[str, str]:
    """从已保存用户配置、CredentialVault 与环境变量解析当前可用的 VLM 端点配置。"""
    if is_local_only():
        return {"base_url": "", "model_name": "", "api_key": "", "endpoint": ""}
    settings_vlm_url = ""
    settings_llm_url = ""
    settings_vlm_model = ""
    settings_llm_model = ""

    if runtime_dir is not None:
        try:
            settings = load_user_settings(Path(runtime_dir))
            settings_vlm_url = (settings.vlm_base_url or "").strip()
            settings_llm_url = (settings.llm_base_url or "").strip()
            settings_vlm_model = (settings.vlm_model_name or "").strip()
            settings_llm_model = (settings.llm_model_name or "").strip()
        except Exception as exc:
            logger.debug("Failed to load user_settings for VLM config: %s", exc)

    env_vlm_url = (os.getenv("VLM_BASE_URL") or "").strip()
    env_llm_url = (os.getenv("LLM_BASE_URL") or "").strip()
    env_vlm_model = (os.getenv("VLM_MODEL_NAME") or "").strip()
    env_llm_model = (os.getenv("LLM_MODEL_NAME") or "").strip()

    base_url = (
        settings_vlm_url
        or settings_llm_url
        or env_vlm_url
        or env_llm_url
        or ""
    ).rstrip("/")
    model_name = (
        settings_vlm_model
        or settings_llm_model
        or env_vlm_model
        or env_llm_model
        or ""
    ).strip()
    if not model_name and "deepseek" in base_url.lower():
        model_name = "deepseek-flash"

    vault_vlm_key = _safe_read_vault_key(vault, "vlm_api_key")
    vault_llm_key = _safe_read_vault_key(vault, "llm_api_key")
    env_vlm_key = (os.getenv("VLM_API_KEY") or "").strip()
    env_llm_key = (os.getenv("LLM_API_KEY") or "").strip()

    api_key = ""
    for candidate in (vault_vlm_key, vault_llm_key, env_vlm_key, env_llm_key):
        if _is_real_api_key(candidate):
            api_key = candidate
            break

    endpoint = f"{base_url}/chat/completions" if base_url else ""
    return {
        "base_url": base_url,
        "model_name": model_name,
        "api_key": api_key,
        "endpoint": endpoint,
    }


async def _post_vlm_json(
    config: Dict[str, str],
    system_prompt: str,
    user_text: str,
    image_b64: str,
    *,
    timeout_s: float = 15.0,
    capture=None,
) -> Dict[str, Any]:
    content: List[Dict[str, Any]] = [{"type": "text", "text": user_text}]
    clean_img = _strip_data_uri_prefix(image_b64)
    if clean_img:
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{clean_img}"},
            }
        )

    headers: Dict[str, str] = {"Content-Type": "application/json"}
    if config.get("api_key"):
        headers["Authorization"] = f"Bearer {config['api_key']}"

    payload: Dict[str, Any] = {
        "model": config["model_name"],
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": content},
        ],
        "temperature": 0.0,
        "max_tokens": 3000,
        "response_format": {"type": "json_object"},
    }

    eff_timeout = max(2.0, float(timeout_s))
    async with httpx.AsyncClient(timeout=httpx.Timeout(eff_timeout, connect=min(5.0, eff_timeout))) as client:
        resp = await client.post(config["endpoint"], headers=headers, json=payload)
        if resp.status_code == 400 and "response_format" in (resp.text or "").lower():
            logger.debug("VLM endpoint rejected response_format; retrying once without it")
            retry_payload = {k: v for k, v in payload.items() if k != "response_format"}
            resp = await client.post(config["endpoint"], headers=headers, json=retry_payload)
        resp.raise_for_status()
        data = resp.json()

    choice = data["choices"][0]
    finish_reason = str(choice.get("finish_reason") or "")
    msg_content = choice["message"]["content"]
    if isinstance(msg_content, list):
        raw_content = "".join(
            str(part.get("text") or "") for part in msg_content if isinstance(part, dict)
        )
    else:
        raw_content = str(msg_content or "")
    if capture is not None:
        usage=data.get("usage") or {}
        capture(raw_content,status="received",finish=finish_reason,
                tokens=usage.get("total_tokens") if isinstance(usage,dict) else None)
    if finish_reason == "length":
        logger.debug("VLM response hit max_tokens (len=%d); attempting JSON salvage", len(raw_content))
    try:
        return _parse_json_object(raw_content)
    except Exception as exc:
        logger.debug(
            "VLM JSON parse error (len=%d, finish_reason=%s): %s",
            len(raw_content),
            finish_reason or "unknown",
            exc,
        )
        raise


def _has_usable_vlm_config(config: Dict[str, str]) -> bool:
    base_url = config.get("base_url") or ""
    endpoint = config.get("endpoint") or ""
    model_name = config.get("model_name") or ""
    api_key = config.get("api_key") or ""
    if not base_url.startswith(("http://", "https://")) or not endpoint or not model_name:
        return False
    return bool(api_key) or _is_local_endpoint(base_url)


async def enhance_web_profile_with_vlm(
    profile: TargetSystemProfile,
    screenshot_b64: str,
    dom_elements: List[Dict[str, Any]],
    *,
    runtime_dir: Optional[Path] = None,
    vault: Optional[Any] = None,
    timeout_s: float = 15.0,
) -> Tuple[TargetSystemProfile, Dict[str, Any]]:
    """使用多模态 VLM 优化 Web 表单字段的语义 key/label 与系统名称，严格保留 DOM selector 等校验元数据。"""
    t0 = time.perf_counter()
    config = resolve_active_vlm_config(runtime_dir=runtime_dir, vault=vault)
    fallback_suggestions = _heuristic_web_suggestions(profile)

    if not _has_usable_vlm_config(config):
        meta: Dict[str, Any] = {
            "enhanced": False,
            "mode": "dom_heuristic_fallback",
            "model_name": config.get("model_name") or "",
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "renamed_count": 0,
            "pruned_count": 0,
            "suggestions": fallback_suggestions,
            "summary": "未检测到可用 VLM 视觉模型配置，已保留 DOM 启发式识别结果。",
        }
        return profile.model_copy(update={"ai_enhancement": meta}), meta

    if not profile.custom_fields:
        meta = {
            "enhanced": False,
            "mode": "dom_heuristic_fallback",
            "model_name": config["model_name"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "renamed_count": 0,
            "pruned_count": 0,
            "suggestions": fallback_suggestions,
            "summary": "未发现可增强的表单字段，已跳过多模态优化。",
        }
        return profile.model_copy(update={"ai_enhancement": meta}), meta

    compact_fields = [
        {
            "index": idx,
            "key": sanitize_text(f.key)[:48],
            "label": sanitize_text(f.label)[:80],
            "field_type": f.field_type,
            "selector": sanitize_text(f.selector)[:120],
            "multiple": bool(f.multiple),
            "accept": sanitize_text(f.accept)[:60],
            "options": [sanitize_text(opt)[:40] for opt in f.options[:8]],
        }
        for idx, f in enumerate(profile.custom_fields)
    ]
    compact_dom: List[Dict[str, Any]] = []
    for elem in (dom_elements or [])[:35]:
        if not isinstance(elem, dict):
            continue
        elem_type = str(elem.get("type") or elem.get("field_type") or "").lower()
        compact_dom.append(
            {
                "tag": sanitize_text(str(elem.get("tag") or ""))[:20],
                "type": sanitize_text(elem_type)[:20],
                "name": sanitize_text(str(elem.get("name") or ""))[:48],
                "label": sanitize_text(str(elem.get("label") or elem.get("text") or ""))[:60],
                "placeholder": "" if elem_type == "password" else sanitize_text(str(elem.get("placeholder") or ""))[:48],
            }
        )

    system_prompt = (
        "You are a multimodal web form schema refiner for BeeBridge. "
        "Given a webpage screenshot and its extracted form fields, refine generic or unclear field keys "
        "into clean semantic snake_case English keys and natural concise Chinese labels. "
        "NEVER invent or remove fields, and do NOT modify selectors or field types. "
        "Emit ONLY compact valid single-object JSON with no markdown fences, escape quotes properly "
        "(prefer 「」 instead of inner double quotes), and keep summary and suggestions very concise:\n"
        '{"display_name": "<optional refined Chinese/readable system title>", '
        '"fields": [{"index": 0, "key": "semantic_snake_case", "label": "自然中文标签"}], '
        '"suggestions": ["建议1", "建议2"], "summary": "<一句话总结>"}'
    )
    user_text = json.dumps(
        {
            "display_name": sanitize_text(profile.display_name)[:80],
            "entry_path": sanitize_text(profile.entry_path)[:120],
            "fields": compact_fields,
            "dom_context": compact_dom,
        },
        ensure_ascii=False,
    )

    try:
        parsed = await _post_vlm_json(
            config,
            system_prompt,
            user_text,
            screenshot_b64,
            timeout_s=timeout_s,
        )
    except Exception as exc:
        secrets_to_scrub = [config["api_key"]] if config.get("api_key") else ()
        safe_err = sanitize_text(str(exc), secrets_to_scrub)[:180]
        logger.warning("Web VLM discovery enhancement failed (%s); falling back to DOM heuristics", safe_err)
        meta = {
            "enhanced": False,
            "mode": "dom_heuristic_fallback",
            "model_name": config["model_name"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "renamed_count": 0,
            "pruned_count": 0,
            "suggestions": fallback_suggestions,
            "summary": f"VLM 视觉增强不可用，已回退 DOM 启发式结果：{safe_err}",
        }
        return profile.model_copy(update={"ai_enhancement": meta}), meta

    updates_by_idx: Dict[int, Dict[str, Any]] = {}
    raw_fields = parsed.get("fields")
    if isinstance(raw_fields, list):
        for item in raw_fields:
            if not isinstance(item, dict):
                continue
            try:
                idx = int(item["index"])
            except (KeyError, TypeError, ValueError):
                continue
            if 0 <= idx < len(profile.custom_fields):
                updates_by_idx[idx] = item

    used_keys: set[str] = set()
    new_fields = []
    new_field_selectors = dict(profile.field_selectors)
    renamed_count = 0

    for idx, field in enumerate(profile.custom_fields):
        patch = updates_by_idx.get(idx)
        cand_key = field.key
        cand_label = field.label
        if patch is not None:
            raw_key = str(patch.get("key") or "").strip()
            if raw_key:
                cand_key = _sanitize_snake_key(raw_key, field.key)
            raw_label = sanitize_text(str(patch.get("label") or "").strip())[:80]
            if raw_label:
                cand_label = raw_label
        final_key = _deduplicate_key(_sanitize_snake_key(cand_key, field.key), used_keys)
        aliases = list(field.aliases)
        if final_key != field.key and field.key and field.key not in aliases:
            aliases.append(field.key)
        if final_key != field.key or cand_label != field.label:
            renamed_count += 1
        if field.selector and final_key in new_field_selectors:
            new_field_selectors[final_key] = field.selector
        elif field.selector and field.key in new_field_selectors and final_key != field.key:
            new_field_selectors[final_key] = new_field_selectors.pop(field.key)

        new_fields.append(
            field.model_copy(
                update={
                    "key": final_key,
                    "label": cand_label,
                    "aliases": aliases,
                }
            )
        )

    new_display_name = profile.display_name
    raw_title = sanitize_text(str(parsed.get("display_name") or "").strip())[:80]
    if raw_title:
        new_display_name = raw_title

    suggestions = _clean_suggestions(parsed.get("suggestions"), limit=5) or fallback_suggestions
    summary = sanitize_text(str(parsed.get("summary") or "").strip())[:200]
    if not summary:
        summary = f"已由 {config['model_name']} 完成视觉字段增强，优化 {renamed_count} 项命名。"

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    meta = {
        "enhanced": True,
        "mode": "vlm_multimodal",
        "model_name": config["model_name"],
        "latency_ms": latency_ms,
        "renamed_count": renamed_count,
        "pruned_count": 0,
        "suggestions": suggestions,
        "summary": summary,
    }
    updated = profile.model_copy(
        update={
            "display_name": new_display_name,
            "custom_fields": new_fields,
            "field_selectors": new_field_selectors,
            "ai_enhancement": meta,
        }
    )
    return updated, meta


async def enhance_desktop_profile_with_vlm(
    profile: DesktopAppProfile,
    som_screenshot_b64: str,
    raw_screenshot_b64: str = "",
    *,
    runtime_dir: Optional[Path] = None,
    vault: Optional[Any] = None,
    timeout_s: float = 15.0,
) -> Tuple[DesktopAppProfile, Dict[str, Any]]:
    """使用多模态 VLM 优化桌面控件命名、类型与去噪，保留 rel_bbox/automation_id/class_name 并生成任务建议。"""
    t0 = time.perf_counter()
    config = resolve_active_vlm_config(runtime_dir=runtime_dir, vault=vault)
    fallback_suggestions = _heuristic_desktop_suggestions(profile)
    chosen_image = som_screenshot_b64 if _strip_data_uri_prefix(som_screenshot_b64) else raw_screenshot_b64

    if not _has_usable_vlm_config(config):
        meta: Dict[str, Any] = {
            "enhanced": False,
            "mode": "dom_heuristic_fallback",
            "model_name": config.get("model_name") or "",
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "renamed_count": 0,
            "pruned_count": 0,
            "suggestions": fallback_suggestions,
            "summary": "未检测到可用 VLM 视觉模型配置，已保留 Win32/UIA/OCR 启发式识别结果。",
        }
        return profile.model_copy(update={"ai_enhancement": meta}), meta

    compact_controls = [
        {
            "index": idx,
            "field_key": sanitize_text(ctrl.field_key)[:48],
            "control_type": ctrl.control_type,
            "control_name": sanitize_text(ctrl.control_name)[:80],
            "class_name": sanitize_text(ctrl.class_name)[:48],
            "rel_bbox": [round(float(v), 4) for v in ctrl.rel_bbox] if ctrl.rel_bbox else None,
            "action": ctrl.action,
        }
        for idx, ctrl in enumerate(profile.controls)
    ]
    sample_menus = [
        sanitize_text(k)[:80]
        for k in profile.menu_commands
        if k.strip() and not k.strip().endswith(("> -", ">-", "> _", ">_"))
    ][:40]

    system_prompt = (
        "You are a multimodal Windows desktop UI discovery assistant for BeeBridge. "
        "Given a desktop window screenshot (with red numbered Set-of-Mark boxes when available), "
        "its extracted interactive controls, and menu paths:\n"
        "1. Rename generic field_N/btn_N keys to semantic snake_case English field_key and clear control_name "
        "using the visual text labels printed next to each control box.\n"
        "2. Refine control_type when visually obvious (Edit, Button, CheckBox, RadioButton, ComboBox).\n"
        "3. Set keep=false ONLY for non-interactive container/list/header/frame noise that slipped through.\n"
        "4. Generate 3 to 5 concise, actionable Chinese task goal suggestions for this window.\n"
        "Emit ONLY compact valid single-object JSON with no markdown fences, escape quotes properly "
        "(prefer 「」 instead of inner double quotes), and keep summary and suggestions very concise:\n"
        '{"controls": [{"index": 0, "keep": true, "field_key": "semantic_key", '
        '"control_name": "可读标签", "control_type": "Edit"}], '
        '"suggestions": ["建议1", "建议2", "建议3"], "summary": "<一句话总结>"}'
    )
    user_text = json.dumps(
        {
            "display_name": sanitize_text(profile.display_name)[:80],
            "controls": compact_controls,
            "menu_commands": sample_menus,
        },
        ensure_ascii=False,
    )

    archive=None
    capture=None
    if runtime_dir:
        import base64
        from .desktop_scan_archive import ScanArchive
        archive=ScanArchive(runtime_dir,profile.profile_id,"explicit")
        for filename,encoded in (("original.png",raw_screenshot_b64),("annotated.png",som_screenshot_b64)):
            try:
                blob=base64.b64decode(_strip_data_uri_prefix(encoded),validate=True)
                if blob.startswith(b"\x89PNG\r\n\x1a\n"):
                    archive.file(filename,blob)
            except (TypeError,ValueError):
                continue
        archive.update(controls_input=compact_controls)
        capture=archive.call("explicit-vlm",config["model_name"])
    try:
        parsed = await _post_vlm_json(
            config,
            system_prompt,
            user_text,
            chosen_image,
            timeout_s=timeout_s,
            **({"capture":capture} if capture else {}),
        )
        if capture:
            capture(status="ok")
            archive.publish(status="complete",parsed=parsed)
    except Exception as exc:
        if capture:
            capture(status="failed")
            archive.publish(status="failed")
        secrets_to_scrub = [config["api_key"]] if config.get("api_key") else ()
        safe_err = sanitize_text(str(exc), secrets_to_scrub)[:180]
        logger.warning("Desktop VLM discovery enhancement failed (%s); falling back to heuristics", safe_err)
        meta = {
            "enhanced": False,
            "mode": "dom_heuristic_fallback",
            "model_name": config["model_name"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "renamed_count": 0,
            "pruned_count": 0,
            "suggestions": fallback_suggestions,
            "summary": f"VLM 视觉增强不可用，已回退本地启发式结果：{safe_err}",
        }
        return profile.model_copy(update={"ai_enhancement": meta}), meta

    updates_by_idx: Dict[int, Dict[str, Any]] = {}
    raw_ctrls = parsed.get("controls")
    if isinstance(raw_ctrls, list):
        for item in raw_ctrls:
            if not isinstance(item, dict):
                continue
            try:
                idx = int(item["index"])
            except (KeyError, TypeError, ValueError):
                continue
            if 0 <= idx < len(profile.controls):
                updates_by_idx[idx] = item

    used_keys: set[str] = set()
    new_controls = []
    renamed_count = 0
    pruned_count = 0
    new_submit_key = profile.submit_control_key

    for idx, ctrl in enumerate(profile.controls):
        patch = updates_by_idx.get(idx)
        if patch is not None and patch.get("keep") is False:
            pruned_count += 1
            continue

        cand_key = ctrl.field_key
        cand_name = ctrl.control_name
        cand_type: Literal["Edit", "Button", "CheckBox", "RadioButton", "ComboBox", "CanvasRegion", "MenuItem", "Text"] = (
            ctrl.control_type
        )
        cand_action: Literal["set_text", "click", "click_canvas", "read_text"] = ctrl.action

        if patch is not None:
            raw_key = str(patch.get("field_key") or "").strip()
            if raw_key:
                cand_key = _sanitize_snake_key(raw_key, ctrl.field_key)
            raw_name = sanitize_text(str(patch.get("control_name") or "").strip())[:80]
            if raw_name:
                cand_name = raw_name
            raw_type = str(patch.get("control_type") or "").strip()
            if raw_type in _ALLOWED_DESKTOP_TYPES:
                cand_type = raw_type  # type: ignore[assignment]
                if cand_action in {"set_text", "click"}:
                    cand_action = "set_text" if cand_type in _INPUT_DESKTOP_TYPES else "click"

        final_key = _deduplicate_key(_sanitize_snake_key(cand_key, ctrl.field_key), used_keys)
        if final_key != ctrl.field_key or cand_name != ctrl.control_name or cand_type != ctrl.control_type:
            renamed_count += 1
        if ctrl.field_key == profile.submit_control_key:
            new_submit_key = final_key

        new_controls.append(
            ctrl.model_copy(
                update={
                    "field_key": final_key,
                    "control_name": cand_name,
                    "control_type": cand_type,
                    "action": cand_action,
                }
            )
        )

    suggestions = _clean_suggestions(parsed.get("suggestions"), limit=5) or fallback_suggestions
    summary = sanitize_text(str(parsed.get("summary") or "").strip())[:200]
    if not summary:
        summary = (
            f"已由 {config['model_name']} 完成桌面视觉增强，"
            f"优化 {renamed_count} 项命名，剔除 {pruned_count} 项噪音。"
        )

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    meta = {
        "enhanced": True,
        "mode": "vlm_multimodal",
        "model_name": config["model_name"],
        "latency_ms": latency_ms,
        "renamed_count": renamed_count,
        "pruned_count": pruned_count,
        "suggestions": suggestions,
        "summary": summary,
    }
    updated = profile.model_copy(
        update={
            "controls": new_controls,
            "submit_control_key": new_submit_key,
            "ai_enhancement": meta,
        }
    )
    return updated, meta
